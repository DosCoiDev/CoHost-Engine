"""Minimal bridge into the existing radio loop; disabled mode has no devices/workers."""
from dataclasses import replace
from pathlib import Path
from datetime import datetime
from difflib import SequenceMatcher
from concurrent.futures import CancelledError
import json,re,threading,time
from intervention import GenerationGate,LatestGenerationPool,SessionMetrics,InterruptiblePlayback,StaleGeneration
from microphone import MicrophoneConfig,MicrophoneService,HumanEvent,addressed_speaker,resolve_device
from conversation_policy import topic_policy


def human_id_for_history(history):
    for index in range(len(history)-1,-1,-1):
        if history[index]['speaker']=='host':
            if sum(item['speaker'] in ('host_a','host_b') for item in history[index+1:])<2:
                return history[index].get('human_id')
            break
    return None


class MicrophoneBridge:
    def __init__(self,root,config,controls,store,voicevox,agent=None,output_device=None,service_factory=None):
        self.root=Path(root);self.config=config;self.controls=controls;self.store=store
        self.voicevox=voicevox;self.agent=agent;self.service_factory=service_factory or MicrophoneService
        self.metrics=SessionMetrics(root,store.path.stem);self.gate=GenerationGate()
        self.playback=InterruptiblePlayback(self.gate,self.metrics,output_device)
        self.service=None;self.pool=None;self.used=False;self.preferred=None;self.next_speaker=None
        self.local=threading.local();self.forks=[];self.fork_lock=threading.Lock()
        self.human_observations={};self.suppressed_observations=set()
        if agent is not None:agent.session_metrics=self.metrics
        if voicevox is not None:voicevox.session_metrics=self.metrics
        if config.enabled:self.set_enabled(True)

    @property
    def enabled(self):return self.service is not None and self.service.enabled

    def set_enabled(self,value):
        if not value:
            self.gate.advance(True)
            if self.service is not None:self.service.stop();self.service=None
            self.playback.duck.clear();self.metrics.record('microphone_disabled');return False
        if self.enabled:return True
        if self.service is not None:self.service.stop();self.service=None
        self.used=True;self.metrics.enabled=True
        if not self.config.log_transcripts:
            self.metrics.content_logging=False;self.store.content_logging=False
        self.gate.advance(True)
        if self.pool is None:self.pool=LatestGenerationPool(self.gate,self.metrics)
        self.service=self.service_factory(self.root,self.config,self.metrics,self._on_human,self._on_recording)
        return self.service.start()

    def _on_recording(self,active):
        if active:
            search=vars(self.controls).get('web_search')
            if search is not None:search.cancel('ptt_recording_started')
            if self.config.mute_output_while_recording:self.playback.duck.set()
            if self.config.interrupt_on_recording_start:
                self.gate.advance(True);self.metrics.record('intervention_recording_start')
        else:self.playback.duck.clear()

    def _on_human(self,event):
        if not self.enabled:return
        normalize=lambda text:re.sub(r'\W','',text).casefold()
        explicit_correction=bool(topic_policy([{'speaker':'host','text':event.text}]).blocked)
        if self.config.echo_guard and not explicit_correction:
            target=normalize(event.text)
            for when,text in list(self.playback.recent):
                reference=normalize(text)
                if time.monotonic()-when<40 and len(target)>=8 and reference and (
                    SequenceMatcher(None,target,reference).ratio()>.86 or target in reference):
                    self.metrics.record('asr_echo_ignored',characters=len(target));return
        event_box=[]
        def enqueue(generation):
            item=replace(event,generation=generation);event_box.append(item)
            self.metrics.human(item);self.controls.pending.put(item)
        generation=self.gate.publish(enqueue,self.config.interrupt_on_transcription)
        from subtitles import safe_call
        safe_call(vars(self.store).get('subtitles'), 'human', event)
        self.metrics.record('human_available',human_id=event.event_id,generation=generation,
                            target=event.target,source=event.source)

    def apply_human(self,event):
        self.preferred=event.target;self.human_observations.clear();self.suppressed_observations.clear()
        self.metrics.record('human_context_applied',human_id=event.event_id,generation=self.gate.current())

    def console_changed(self,text=None):
        if self.used:
            self.gate.advance(True)
            if text:self.preferred=addressed_speaker(text)
            self.human_observations.clear();self.suppressed_observations.clear()

    def choose_speaker(self,default):
        if not self.used:return default
        if self.preferred:
            speaker=self.preferred;self.preferred=None;return speaker
        return self.next_speaker or default

    def mark_spoken(self,speaker):
        if self.used:self.next_speaker='host_b' if speaker=='host_a' else 'host_a'

    def observation(self,vision,index,history):
        if vision is None:return None
        human_id=human_id_for_history(history)
        if not human_id:return vision.for_turn(index)
        if human_id in self.suppressed_observations:return None
        if human_id not in self.human_observations:
            service=getattr(vision,'service',None)
            self.human_observations[human_id]=(service.store.get() if service is not None and service.enabled else vision.for_turn(index))
        return self.human_observations[human_id]

    def expire_human_observation(self,human_id):
        self.suppressed_observations.add(human_id);self.gate.advance(False)
        self.metrics.record('human_observation_expired',human_id=human_id)

    def _voice_for_worker(self):
        if self.voicevox is None:return None
        voice=getattr(self.local,'voice',None)
        if voice is None:
            voice=self.voicevox.fork() if hasattr(self.voicevox,'fork') else self.voicevox
            voice.session_metrics=self.metrics
            self.local.voice=voice
            with self.fork_lock:self.forks.append(voice)
        return voice

    def holding_for_recording(self):
        if not self.enabled or not self.config.interrupt_on_recording_start:return False
        state=self.service.status()
        return state['recording'] or state['asr_busy'] or state['pending_audio']>0

    def submit(self,agent,speaker,history,topic,voicevox,observation,viewer_comment=None,search_speech=None):
        if self.holding_for_recording():return None
        from main import generate_turn
        human_id=human_id_for_history(history)
        def generate(generation):
            voice=self._voice_for_worker() if voicevox is not None else None
            return generate_turn(agent,speaker,history,topic,voice,observation,
                generation_gate=self.gate,generation=generation,human_event_id=human_id,
                **({'viewer_comment':viewer_comment} if viewer_comment else {}),
                **({'search_speech':search_speech} if search_speech else {}))
        return self.pool.submit(generate,speaker)

    def valid_future(self,future,speaker):
        return (self.enabled and getattr(future,'generation',None)==self.gate.current()
                and getattr(future,'speaker',None)==speaker)

    def discard(self,future,reason):
        if self.pool is not None:self.pool.discard(future,reason)
        elif future is not None:future.cancel()

    def tick(self,history):
        self.controls.consume(history)
        if self.controls.stopped or self.controls.paused:self.gate.advance(True)

    def wait(self,future,history):
        if future is None:
            while self.enabled and self.holding_for_recording() and not self.controls.stopped:
                self.tick(history);time.sleep(.015)
            return None
        while True:
            self.tick(history)
            if self.controls.stopped or not self.valid_future(future,future.speaker):
                self.discard(future,'intervened_while_waiting');return None
            if future.done():
                try:return future.result()
                except (StaleGeneration,CancelledError):return None
            time.sleep(.015)

    def status(self):
        state=self.service.status() if self.service is not None else {'enabled':False,'recording':False,'asr_ready':False}
        return {**state,'generation':self.gate.current(),'log_transcripts':self.config.log_transcripts}

    def stop(self):
        self.set_enabled(False)
        if self.pool is not None:self.pool.close()
        with self.fork_lock:
            for voice in self.forks:
                if voice is not self.voicevox:
                    try:voice.session.close()
                    except Exception:pass
        self.metrics.record('session_end',counts=dict(self.metrics.counts))


def setup_microphone(args,config,controls,store,voicevox,agent):
    raw=dict(config.get('microphone',{}))
    if getattr(args,'microphone',None) is not None:raw['enabled']=args.microphone
    if getattr(args,'input_device',None) is not None:raw['input_device']=args.input_device
    if getattr(args,'input_hostapi',None) is not None:raw['input_hostapi']=args.input_hostapi
    if getattr(args,'asr_device',None):raw['asr_device']=args.asr_device
    if getattr(args,'ptt_key',None):raw['hotkey']=args.ptt_key
    cfg=MicrophoneConfig.from_dict(raw)
    output=getattr(args,'output_device',None) or config.get('audio_output_device','default')
    device=resolve_device(output,'output')
    if device is not None:
        import sounddevice as sd
        sd.default.device=(sd.default.device[0],device)
    return MicrophoneBridge(store.path.parent.parent,cfg,controls,store,voicevox,agent,device)

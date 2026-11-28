"""Small independent building blocks for generation cancellation and PTT playback."""
from concurrent.futures import Future, CancelledError
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import io,json,os,re,threading,time
from collections import deque


class StaleGeneration(CancelledError):
    pass


class SessionMetrics:
    def __init__(self,root,session):
        self.path=Path(root)/'logs'/f'{session}_microphone_metrics.jsonl'
        self.enabled=False;self.content_logging=True;self.lock=threading.RLock()
        self.local=threading.local();self.counts={};self.last_audio_end=None
        self.humans={};self.response_seen=set()

    def error_text(self,error):
        if not self.content_logging:return type(error).__name__
        value=str(error);key=os.environ.get('OPENAI_API_KEY','')
        if key:value=value.replace(key,'[API key redacted]')
        return re.sub(r'sk-[A-Za-z0-9_.*-]+','[API key redacted]',value)[:800]

    def record(self,event,**values):
        if not self.enabled:return
        # Audio buffers are never a permitted telemetry value.
        if any(isinstance(v,(bytes,bytearray,memoryview)) for v in values.values()):
            raise TypeError('Audio must not be written to metrics')
        item={'time':datetime.now().astimezone().isoformat(timespec='milliseconds'),
            'monotonic':round(time.monotonic(),6),'event':event,**values}
        generation=getattr(self.local,'generation',None)
        if generation is not None:item.setdefault('generation',generation)
        with self.lock:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with self.path.open('a',encoding='utf-8') as f:f.write(json.dumps(item,ensure_ascii=False)+'\n')
            self.counts[event]=self.counts.get(event,0)+1

    def api_usage(self,model,usage,elapsed):
        if hasattr(usage,'model_dump'):usage=usage.model_dump()
        self.record('dialogue_api',model=model,usage=usage if isinstance(usage,dict) else None,
                    elapsed_seconds=round(elapsed,4))

    def human(self,event):
        with self.lock:self.humans[event.event_id]=event

    def audio_start(self,speaker,human_id=None):
        now=time.monotonic()
        with self.lock:
            gap=None if self.last_audio_end is None else max(0.,now-self.last_audio_end)
            human=self.humans.get(human_id)
            delay=None
            if human and human_id not in self.response_seen:
                delay=now-human.asr_finished_monotonic;self.response_seen.add(human_id)
        self.record('ai_audio_start',speaker=speaker,human_id=human_id,
            gap_seconds=None if gap is None else round(gap,4),
            response_delay_seconds=None if delay is None else round(delay,4),
            input_to_response_seconds=None if human is None else round(now-human.recording_started_monotonic,4))

    def audio_end(self,speaker,interrupted,played_seconds):
        with self.lock:self.last_audio_end=time.monotonic()
        self.record('ai_audio_end',speaker=speaker,interrupted=interrupted,played_seconds=round(played_seconds,4))


class GenerationGate:
    def __init__(self):
        self.lock=threading.Lock();self.value=0;self.stop_event=None

    def current(self):
        with self.lock:return self.value

    def accepts(self,value):
        with self.lock:return value==self.value

    def advance(self,stop_playback=True):
        with self.lock:
            self.value+=1
            if stop_playback and self.stop_event is not None:self.stop_event.set()
            return self.value

    def begin(self,generation):
        with self.lock:
            if generation!=self.value:return None
            self.stop_event=threading.Event();return self.stop_event

    def publish(self,enqueue,stop_playback=True):
        with self.lock:
            self.value+=1;enqueue(self.value)
            if stop_playback and self.stop_event is not None:self.stop_event.set()
            return self.value

    def end(self,stop):
        with self.lock:
            if self.stop_event is stop:self.stop_event=None


class LatestGenerationPool:
    """Two daemon workers, one pending latest job. No old FIFO backlog."""
    def __init__(self,gate,metrics,workers=2):
        self.gate=gate;self.metrics=metrics;self.condition=threading.Condition()
        self.pending=None;self.closed=False;self.serial=0
        self.threads=[threading.Thread(target=self._work,name=f'intervention-generation-{i}',daemon=True) for i in range(workers)]
        for t in self.threads:t.start()

    def discard(self,future,reason):
        if future is None:return
        if not getattr(future,'discard_logged',False):
            future.discard_logged=True
            self.metrics.record('prefetch_discarded',job_id=getattr(future,'job_id',None),
                generation=getattr(future,'generation',None),reason=reason)
        future.cancel()

    def submit(self,fn,speaker,generation=None):
        generation=self.gate.current() if generation is None else generation
        future=Future();future.generation=generation;future.speaker=speaker
        with self.condition:
            self.serial+=1;future.job_id=self.serial
            if self.closed:future.cancel();return future
            if self.pending is not None:self.discard(self.pending[0],'newer_pending_job')
            self.pending=(future,fn);self.condition.notify()
        return future

    def _work(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda:self.closed or self.pending is not None)
                if self.closed:return
                future,fn=self.pending;self.pending=None
            if not future.set_running_or_notify_cancel():continue
            try:
                if not self.gate.accepts(future.generation):raise StaleGeneration()
                self.metrics.local.generation=future.generation
                result=fn(future.generation)
                if not self.gate.accepts(future.generation):raise StaleGeneration()
                future.set_result(result)
            except StaleGeneration as e:
                self.discard(future,'stale_generation_finished');future.set_exception(e)
            except BaseException as e:
                future.set_exception(e)
            finally:self.metrics.local.generation=None

    def close(self):
        with self.condition:
            self.closed=True
            if self.pending is not None:self.discard(self.pending[0],'session_closed')
            self.pending=None;self.condition.notify_all()


@dataclass(frozen=True)
class PlaybackResult:
    stale: bool=False
    interrupted: bool=False
    played_seconds: float=0.


class InterruptiblePlayback:
    def __init__(self,gate,metrics,output_device=None,sd_module=None):
        self.gate=gate;self.metrics=metrics;self.output_device=output_device
        self.sd=sd_module;self.duck=threading.Event()
        self.recent=deque(maxlen=3)

    def play(self,wav,generation,speaker,human_id=None,on_tick=None,text=''):
        import numpy as np
        import soundfile as sf
        sd=self.sd
        if sd is None:import sounddevice as sd
        stop=self.gate.begin(generation)
        if stop is None:return PlaybackResult(stale=True)
        cursor=0;sr=1;done=threading.Event();started=False;completed=False
        from subtitles import audio_started, audio_ended
        try:
            audio,sr=sf.read(io.BytesIO(wav),dtype='float32',always_2d=True)
            if stop.is_set():return PlaybackResult(stale=True)
            def callback(outdata,frames,timing,status):
                nonlocal cursor
                outdata.fill(0)
                if stop.is_set():raise sd.CallbackAbort
                count=min(frames,len(audio)-cursor)
                if count>0 and not self.duck.is_set():outdata[:count]=audio[cursor:cursor+count]
                cursor+=count
                if cursor>=len(audio):raise sd.CallbackStop
            with sd.OutputStream(samplerate=sr,channels=audio.shape[1],dtype='float32',
                    device=self.output_device,callback=callback,finished_callback=done.set) as stream:
                started=True
                caption_started=not self.duck.is_set()
                if caption_started:audio_started()
                self.recent.append((time.monotonic(),text))
                self.metrics.audio_start(speaker,human_id)
                while not done.wait(.01):
                    if on_tick:on_tick()
                    # Caption-only handling of the existing PTT output duck.
                    # Muted audio is never represented as a continuously spoken cue.
                    if self.duck.is_set() and caption_started:
                        audio_ended(interrupted=True,played_seconds=cursor/sr)
                        caption_started=False
                    elif not self.duck.is_set() and not caption_started and not stop.is_set():
                        audio_started(offset_seconds=cursor/sr)
                        caption_started=True
                    if stop.is_set():stream.abort();done.set()
            interrupted=stop.is_set()
            if on_tick:on_tick()
            completed=not interrupted
            return PlaybackResult(interrupted=interrupted,played_seconds=cursor/sr)
        finally:
            if started:
                audio_ended(interrupted=not completed,played_seconds=cursor/sr)
                self.metrics.audio_end(speaker,stop.is_set(),cursor/sr)
            self.gate.end(stop)

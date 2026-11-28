"""Opt-in push-to-talk capture and asynchronous local transcription."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import ctypes,math,re,threading,time,queue
import numpy as np
from local_asr import LocalASRClient


@dataclass(frozen=True)
class MicrophoneConfig:
    enabled: bool=False
    mode: str='push_to_talk'
    hotkey: str='F8'
    input_device: str|int='default'
    input_hostapi: str|None=None
    reuse_stream: bool=True
    reconnect_interval_seconds: float=1.
    language: str='ja'
    asr_backend: str='faster_whisper'
    asr_model: str='medium'
    asr_python: str='.venv-asr/Scripts/python.exe'
    asr_device: str='auto'
    asr_cpu_fallback: bool=True
    asr_cpu_threads: int=4
    asr_dll_directories: tuple=()
    asr_startup_timeout_seconds: float=120.
    asr_timeout_seconds: float=60.
    min_recording_seconds: float=.3
    max_recording_seconds: float=20.
    min_rms: float=.004
    min_transcript_characters: int=2
    interrupt_on_recording_start: bool=False
    interrupt_on_transcription: bool=True
    mute_output_while_recording: bool=True
    echo_guard: bool=True
    save_audio: bool=False
    log_transcripts: bool=True

    @classmethod
    def from_dict(cls,value):
        if not isinstance(value,dict) or set(value)-set(cls.__dataclass_fields__):raise ValueError('Invalid microphone config fields')
        value=dict(value)
        if 'asr_dll_directories' in value:value['asr_dll_directories']=tuple(value['asr_dll_directories'])
        c=cls(**value)
        for name in ('enabled','reuse_stream','asr_cpu_fallback','interrupt_on_recording_start','interrupt_on_transcription',
                     'mute_output_while_recording','echo_guard','save_audio','log_transcripts'):
            if type(getattr(c,name)) is not bool:raise ValueError('microphone.'+name+' must be boolean')
        if c.mode!='push_to_talk' or c.asr_backend!='faster_whisper':raise ValueError('Only local faster-whisper push-to-talk is supported')
        if c.asr_device not in ('auto','cuda','cpu'):raise ValueError('Invalid ASR device')
        for name,low,high in (('min_recording_seconds',.1,5),('max_recording_seconds',.3,60),
            ('min_rms',0,.3),('reconnect_interval_seconds',.1,30),('asr_timeout_seconds',1,300),('asr_startup_timeout_seconds',1,300)):
            n=getattr(c,name)
            if isinstance(n,bool) or not isinstance(n,(int,float)) or not math.isfinite(n) or not low<=n<=high:raise ValueError('Invalid microphone.'+name)
        if c.min_recording_seconds>=c.max_recording_seconds:raise ValueError('Invalid recording duration bounds')
        for name,low,high in (('asr_cpu_threads',1,16),('min_transcript_characters',1,20)):
            n=getattr(c,name)
            if type(n) is not int or not low<=n<=high:raise ValueError('Invalid microphone.'+name)
        if not isinstance(c.input_device,(str,int)) or isinstance(c.input_device,bool):raise ValueError('Invalid microphone input device')
        if c.input_hostapi is not None and (not isinstance(c.input_hostapi,str) or not c.input_hostapi.strip()):raise ValueError('Invalid input host API')
        for name in ('language','asr_model','asr_python'):
            if not isinstance(getattr(c,name),str) or not getattr(c,name).strip():raise ValueError('Invalid microphone.'+name)
        if not all(isinstance(p,str) for p in c.asr_dll_directories):raise ValueError('Invalid ASR DLL paths')
        hotkey_codes(c.hotkey)
        return c


def hotkey_codes(value):
    if not isinstance(value,str):raise ValueError('Invalid PTT hotkey')
    parts=[p.strip().upper() for p in value.split('+')]
    modifiers={'CTRL':0x11,'CONTROL':0x11,'SHIFT':0x10,'ALT':0x12}
    if not parts or any(p not in modifiers for p in parts[:-1]):raise ValueError('Use F8 or e.g. CTRL+F9')
    key=parts[-1]
    if re.fullmatch(r'F(?:[1-9]|1[0-9]|2[0-4])',key):code=0x70+int(key[1:])-1
    elif re.fullmatch(r'[A-Z0-9]',key):code=ord(key)
    else:raise ValueError('Unsupported PTT hotkey')
    return tuple(modifiers[p] for p in parts[:-1])+(code,)


class WindowsKeyState:
    def __init__(self,hotkey):
        if not hasattr(ctypes,'WinDLL'):raise RuntimeError('Global PTT requires Windows')
        self.codes=hotkey_codes(hotkey)
        self.api=ctypes.WinDLL('user32').GetAsyncKeyState
        self.api.argtypes=[ctypes.c_int];self.api.restype=ctypes.c_short
    def __call__(self):return all(bool(self.api(k)&0x8000) for k in self.codes)


BLOCKED_INPUT=('stereo mix','what u hear','ステレオ','ループバック','loopback','virtual','cable',
    'voicemeeter','streaming','sound mapper','サウンド マッパー','プライマリ')


def list_audio_devices(sd_module=None):
    if sd_module is None:import sounddevice as sd_module
    apis=sd_module.query_hostapis();result=[]
    for i,d in enumerate(sd_module.query_devices()):
        result.append({'index':i,'name':d['name'],'hostapi':apis[d['hostapi']]['name'],
            'input_channels':d['max_input_channels'],'output_channels':d['max_output_channels'],
            'default_sample_rate':d['default_samplerate'],
            'blocked_as_microphone':any(x in d['name'].casefold() for x in BLOCKED_INPUT)})
    return result


def resolve_device(selector,kind='input',sd_module=None,hostapi=None):
    if selector=='default' and kind=='output':return None
    if sd_module is None:import sounddevice as sd_module
    devices=list_audio_devices(sd_module)
    if isinstance(selector,str) and selector.isdecimal():selector=int(selector)
    if selector=='default':selector=int(sd_module.default.device[0])
    field='input_channels' if kind=='input' else 'output_channels'
    candidates=[d for d in devices if d[field]>0]
    choices=[d for d in candidates if
        (d['index']==selector if type(selector) is int else str(selector).casefold() in d['name'].casefold())]
    api_key=lambda value:value.casefold().replace('windows ','').strip()
    if kind=='input':
        # Numeric/default selectors are resolved to a physical identity first.
        # Prefer its shared WASAPI endpoint, never a different default device.
        named=choices
        if len(choices)==1 and type(selector) is int:
            identity=choices[0]['name'].casefold()
            named=[d for d in candidates if d['name'].casefold().startswith(identity) or identity.startswith(d['name'].casefold())]
        preferred=[d for d in named if api_key(d['hostapi'])==api_key(hostapi or 'WASAPI')]
        if hostapi is not None:choices=preferred
        elif preferred:choices=preferred
    if len(choices)!=1:raise RuntimeError('音声デバイスが未接続または候補が複数です。--list-microphonesで番号を指定してください')
    d=choices[0]
    if kind=='input' and d['blocked_as_microphone']:
        raise RuntimeError('仮想入力・Stereo Mix・ループバックはマイクとして選択できません')
    return d['index'] if kind=='output' else d


@dataclass(frozen=True)
class AudioClip:
    clip_id: int
    audio: np.ndarray
    sample_rate: int
    started_monotonic: float
    ended_monotonic: float
    started_at: str
    ended_at: str


@dataclass(frozen=True)
class HumanEvent:
    event_id: str
    text: str
    recording_started_monotonic: float
    recording_ended_monotonic: float
    asr_finished_monotonic: float
    recording_started_at: str
    asr_finished_at: str
    target: str|None=None
    source: str='player_microphone'
    generation: int|None=None


def addressed_speaker(text):
    from public_settings import labels
    a=labels.get('host_a','Host A');b=labels.get('host_b','Host B')
    found_a=bool(re.search(re.escape(a)+r'|host_a',text,re.I))
    found_b=bool(re.search(re.escape(b)+r'|host_b',text,re.I))
    if found_a and not found_b:return 'host_a'
    if found_b and not found_a:return 'host_b'
    return None


class PushToTalkRecorder:
    def __init__(self,device,config,allowed=lambda:True,sd_module=None,clock=time.monotonic):
        self.device=device;self.config=config;self.allowed=allowed;self.sd=sd_module;self.clock=clock
        self.lock=threading.Lock();self.stream=None;self.recording=False;self.chunks=[];self.samples=0
        self.limit=threading.Event();self.sample_rate=int(device['default_sample_rate']);self.serial=0

    def start(self):
        with self.lock:
            if self.recording or not self.allowed():return False
            self.serial+=1;self.recording=True;self.chunks=[];self.samples=0;self.limit.clear()
            self.started=self.clock();self.started_at=datetime.now().astimezone().isoformat(timespec='milliseconds')
        sd=self.sd
        if sd is None:import sounddevice as sd
        def callback(indata,frames,timing,status):
            with self.lock:
                if not self.recording or not self.allowed():return
                remaining=int(self.config.max_recording_seconds*self.sample_rate)-self.samples
                count=min(frames,remaining)
                if count>0:self.chunks.append(indata[:count,0].copy());self.samples+=count
                if self.samples>=int(self.config.max_recording_seconds*self.sample_rate):self.limit.set()
        try:
            stream=self.stream
            if stream is None:
                extra={}
                if 'wasapi' in self.device['hostapi'].casefold():
                    extra['extra_settings']=sd.WasapiSettings(exclusive=False,auto_convert=True)
                stream=sd.InputStream(device=self.device['index'],samplerate=self.sample_rate,channels=1,
                    dtype='float32',callback=callback,**extra)
            self.stream=stream
            if not self.allowed():self.finish(False);return False
            stream.start();return True
        except Exception:
            try:self.finish(False)
            except Exception:pass
            raise

    def finish(self,send=True):
        with self.lock:
            if not self.recording and self.stream is None:return None
            self.recording=False;stream=self.stream
            keep=send and self.config.reuse_stream and 'wasapi' in self.device['hostapi'].casefold()
            if not keep:self.stream=None
            chunks=self.chunks;self.chunks=[]
            serial=self.serial;started=self.started;started_at=self.started_at
        if stream is not None:
            try:stream.abort()
            finally:
                if not keep:stream.close()
        if not send or not chunks:return None
        audio=np.concatenate(chunks).astype('float32',copy=False)
        return AudioClip(serial,audio,self.sample_rate,started,self.clock(),started_at,
            datetime.now().astimezone().isoformat(timespec='milliseconds'))


class MicrophoneService:
    def __init__(self,root,config,metrics,on_human,on_recording,*,key_state=None,
                 recorder_factory=None,asr_factory=None,sd_module=None):
        self.root=Path(root);self.config=config;self.metrics=metrics;self.on_human=on_human;self.on_recording=on_recording
        self.key_state=key_state;self.recorder_factory=recorder_factory;self.asr_factory=asr_factory
        self.sd=sd_module;self.enabled=False;self.stop_event=threading.Event();self.lock=threading.RLock()
        self.pending=queue.Queue(maxsize=1);self.latest_clip=0;self.last_error=None
        self.recorder=None;self.asr=None;self.asr_ready=False;self.asr_busy=False;self.epoch=0;self.threads=[]
        self.device_identity=None;self.reconnecting=False;self.next_clip_id=0

    def _make_recorder(self):
        selector,hostapi=(self.device_identity if self.device_identity else (self.config.input_device,self.config.input_hostapi))
        device=resolve_device(selector,'input',self.sd,hostapi)
        stable_name=self.config.input_device
        if not isinstance(stable_name,str) or stable_name=='default' or stable_name.isdecimal():stable_name=device['name']
        self.device_identity=(stable_name,device['hostapi'])
        recorder=(self.recorder_factory(device,self.config,lambda:self.enabled) if self.recorder_factory else
            PushToTalkRecorder(device,self.config,lambda:self.enabled,self.sd))
        recorder.serial=self.next_clip_id
        self.recorder=recorder
        return device

    def start(self):
        try:
            device=self._make_recorder()
            self.enabled=True;self.epoch+=1
            self.key_state=self.key_state or WindowsKeyState(self.config.hotkey)
            self.asr=self.asr_factory() if self.asr_factory else LocalASRClient(self.root,self.config,self.metrics)
            self.threads=[threading.Thread(target=self._poll,name='ptt-hotkey',daemon=True),
                threading.Thread(target=self._transcribe,name='ptt-asr',daemon=True)]
            for thread in self.threads:thread.start()
            self.metrics.record('microphone_enabled',device=device['name'],hostapi=device['hostapi'],device_index=device['index'],hotkey=self.config.hotkey)
            print(f"[マイクON：{device['name']} / {self.config.hotkey}を押している間だけ録音]",flush=True)
            return True
        except Exception as e:
            self.last_error=self.metrics.error_text(e);self.enabled=False
            self.metrics.record('microphone_error',stage='enable',error=self.last_error)
            print('[マイクを使用できません。ラジオは継続: '+self.last_error+']',flush=True);return False

    def _poll(self):
        from windows_audio import CaptureCOM
        try:
            with CaptureCOM(self.metrics):self._capture_loop()
        except Exception as e:
            self.enabled=False;self.on_recording(False)
            self.last_error=self.metrics.error_text(e)
            self.metrics.record('microphone_error',stage='capture_thread',error=self.last_error)
            if self.asr is not None:self.asr.close()

    def _capture_loop(self):
        armed=False;last=False
        retry_at=0.;attempt=0
        try:
            while self.enabled and not self.stop_event.wait(.015):
                down=self.key_state()
                if not down:armed=True
                if self.recorder is None:
                    if time.monotonic()>=retry_at:
                        try:
                            device=self._make_recorder();self.reconnecting=False;attempt=0
                            self.metrics.record('microphone_reconnected',device=device['name'],hostapi=device['hostapi'],device_index=device['index'])
                            print('[マイク再接続。キーを離してから再度PTTしてください]',flush=True)
                            armed=False
                        except Exception as e:
                            attempt+=1;retry_at=time.monotonic()+self.config.reconnect_interval_seconds*min(attempt,5)
                            self.metrics.record('microphone_reconnect_failed',attempt=attempt,error=self.metrics.error_text(e))
                    last=down;continue
                try:
                    if down and not last and armed:
                        armed=False
                        if self.recorder.start():
                            self.next_clip_id=self.recorder.serial;self.on_recording(True)
                            self.metrics.record('ptt_down',clip_id=self.recorder.serial)
                            print('[● PTT録音中 / キーを離すと認識]',flush=True)
                    if self.recorder.recording and (not down or self.recorder.limit.is_set() or self.recorder.clock()-self.recorder.started>=self.config.max_recording_seconds):
                        limited=down;clip=self.recorder.finish();self.on_recording(False)
                        self.metrics.record('ptt_up',limited=limited)
                        if limited:print('[録音時間の上限で終了。キーを離してください]',flush=True)
                        if clip is not None:self.accept_clip(clip)
                except Exception as e:
                    self.last_error=self.metrics.error_text(e);self.reconnecting=True;armed=False
                    self.next_clip_id=max(self.next_clip_id,self.recorder.serial)
                    self.metrics.record('microphone_error',stage='capture',error=self.last_error)
                    try:self.recorder.finish(False)
                    except Exception:pass
                    self.recorder=None;self.on_recording(False)
                    retry_at=time.monotonic()+self.config.reconnect_interval_seconds
                    print('[録音エラー。ラジオを続けながらマイク再接続を待ちます]',flush=True)
                last=down
        except Exception as e:
            self.last_error=self.metrics.error_text(e)
            self.metrics.record('microphone_error',stage='capture',error=self.last_error)
            self.enabled=False;print('[録音エラー。マイクを停止しラジオを継続します]',flush=True)
        finally:
            if self.recorder is not None:
                try:self.recorder.finish(False)
                except Exception as e:self.metrics.record('microphone_error',stage='capture_close',error=self.metrics.error_text(e))
            self.on_recording(False)
            if not self.enabled and self.asr is not None:self.asr.close()

    def accept_clip(self,clip):
        duration=len(clip.audio)/clip.sample_rate
        rms=float(np.sqrt(np.mean(np.square(clip.audio)))) if len(clip.audio) else 0.
        if duration<self.config.min_recording_seconds or not math.isfinite(rms) or rms<self.config.min_rms:
            self.metrics.record('audio_ignored',reason='short_or_silent',duration_seconds=duration,rms=rms);return False
        with self.lock:
            if not self.enabled:return False
            self.latest_clip=clip.clip_id;epoch=self.epoch
        if self.config.save_audio:
            import soundfile as sf
            p=self.root/'recordings';p.mkdir(exist_ok=True)
            sf.write(p/f'ptt_{time.time_ns()}.wav',clip.audio,clip.sample_rate)
        try:self.pending.put_nowait((epoch,clip))
        except queue.Full:
            try:self.pending.get_nowait()
            except queue.Empty:pass
            self.pending.put_nowait((epoch,clip));self.metrics.record('asr_pending_discarded',reason='newer_clip')
        self.metrics.record('audio_accepted',clip_id=clip.clip_id,duration_seconds=round(duration,4),rms=round(rms,6))
        return True

    def _transcribe(self):
        try:
            self.asr.warm_up();self.asr_ready=True
        except Exception as e:
            self.last_error=self.metrics.error_text(e);self.metrics.record('microphone_error',stage='asr_init',error=self.last_error)
            print('[ASRを初期化できません。ラジオは継続: '+self.last_error+']',flush=True)
            self.enabled=False;self.asr.close();return
        while self.enabled and not self.stop_event.is_set():
            try:epoch,clip=self.pending.get(timeout=.1)
            except queue.Empty:continue
            if not self.enabled or epoch!=self.epoch or clip.clip_id!=self.latest_clip:continue
            self.asr_busy=True
            try:
                result=self.asr.transcribe(clip.audio,clip.sample_rate,clip.clip_id)
                finished=time.monotonic()
                text=re.sub(r'\s+',' ',str(result.get('text',''))).strip()[:2000]
                if not self.enabled or epoch!=self.epoch or clip.clip_id!=self.latest_clip:
                    self.metrics.record('asr_result_discarded',clip_id=clip.clip_id,reason='newer_clip_or_disabled');continue
                if len(re.sub(r'\W','',text))<self.config.min_transcript_characters:
                    self.metrics.record('asr_empty',clip_id=clip.clip_id);continue
                print('[認識 / Player] '+text,flush=True)
                event=HumanEvent(f'ptt-{time.time_ns()}',text,clip.started_monotonic,clip.ended_monotonic,finished,
                    clip.started_at,datetime.now().astimezone().isoformat(timespec='milliseconds'),addressed_speaker(text))
                values={'clip_id':clip.clip_id,'human_id':event.event_id,'device':result.get('device'),
                    'asr_seconds':result.get('elapsed_seconds'),'release_to_asr_seconds':round(finished-clip.ended_monotonic,4),
                    'recording_started_at':clip.started_at,'target':event.target}
                if self.config.log_transcripts:values['text']=text
                self.metrics.record('asr_complete',**values)
                self.on_human(event)
            except Exception as e:
                self.last_error=self.metrics.error_text(e);self.metrics.record('microphone_error',stage='asr',error=self.last_error)
                print('[音声認識失敗。ラジオは継続します]',flush=True)
            finally:self.asr_busy=False

    def status(self):
        return {'enabled':self.enabled,'recording':bool(self.recorder and self.recorder.recording),
            'asr_ready':self.asr_ready,'asr_busy':self.asr_busy,'pending_audio':self.pending.qsize(),
            'hotkey':self.config.hotkey,'input_device':self.config.input_device,'input_hostapi':self.config.input_hostapi,
            'resolved_identity':self.device_identity,'reconnecting':self.reconnecting,'last_error':self.last_error}

    def stop(self):
        self.enabled=False;self.asr_ready=False;self.epoch+=1;self.stop_event.set()
        while True:
            try:self.pending.get_nowait()
            except queue.Empty:break
        capture=self.threads[0] if self.threads else None
        if capture is not None and capture is not threading.current_thread():capture.join(timeout=.5)
        if self.recorder is not None and (capture is None or not capture.is_alive()):
            try:self.recorder.finish(False)
            except Exception as e:self.metrics.record('microphone_error',stage='capture_close',error=self.metrics.error_text(e))
        self.on_recording(False)
        if self.asr is not None:self.asr.close()
        for t in self.threads:t.join(timeout=.05)

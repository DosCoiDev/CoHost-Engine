from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import sys,tempfile,time,threading,json,queue,io
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
from microphone import (MicrophoneConfig,PushToTalkRecorder,MicrophoneService,AudioClip,
    HumanEvent,resolve_device,hotkey_codes,addressed_speaker)
from intervention import GenerationGate,LatestGenerationPool,SessionMetrics,StaleGeneration
from local_asr import LocalASRClient,ASRError


class FakeStream:
    def __init__(self,callback):self.callback=callback;self.started=False;self.closed=False
    def start(self):self.started=True
    def abort(self):pass
    def close(self):self.closed=True
    def feed(self,count,value=.1):self.callback(np.full((count,1),value,np.float32),count,None,None)


class FakeSD:
    default=SimpleNamespace(device=(0,1))
    def __init__(self):self.streams=[]
    def query_hostapis(self):return [{'name':'Mock physical API'}]
    def query_devices(self):return [dict(name='Microphone physical',hostapi=0,max_input_channels=1,max_output_channels=0,default_samplerate=16000),
        dict(name='Speaker',hostapi=0,max_input_channels=0,max_output_channels=2,default_samplerate=16000),
        dict(name='Stereo Mix virtual',hostapi=0,max_input_channels=2,max_output_channels=0,default_samplerate=16000)]
    def InputStream(self,**kw):
        stream=FakeStream(kw['callback']);self.streams.append(stream);return stream


def human(text='Host B、ゲーム見てる？'):
    now=time.monotonic()
    return HumanEvent('human-test',text,now-2,now-1,now,'2026-11-26T12:00:00+09:00','2026-11-26T12:00:02+09:00',addressed_speaker(text))


class PTTTests(TestCase):
    def test_config_off_and_only_ptt_supported(self):
        self.assertFalse(MicrophoneConfig.from_dict({}).enabled)
        for value in ({'enabled':'yes'},{'mode':'always'},{'asr_backend':'remote'},
            {'min_recording_seconds':2,'max_recording_seconds':1},{'max_recording_seconds':1000},{'hotkey':'unknown'}):
            with self.assertRaises(ValueError):MicrophoneConfig.from_dict(value)

    def test_configurable_global_key_codes_do_not_inject_keys(self):
        self.assertEqual(hotkey_codes('F8'),(0x77,))
        self.assertEqual(hotkey_codes('CTRL+F9'),(0x11,0x78))

    def test_input_output_are_separate_and_virtual_capture_is_rejected(self):
        sd=FakeSD()
        self.assertEqual(resolve_device('default','input',sd)['index'],0)
        self.assertEqual(resolve_device(1,'output',sd),1)
        with self.assertRaises(RuntimeError):resolve_device(2,'input',sd)
        with self.assertRaises(RuntimeError):resolve_device(99,'input',sd)

    def test_only_press_opens_stream_release_closes_and_no_wav_written(self):
        sd=FakeSD();cfg=MicrophoneConfig();device=resolve_device(0,'input',sd)
        recorder=PushToTalkRecorder(device,cfg,sd_module=sd)
        self.assertFalse(sd.streams);self.assertTrue(recorder.start());self.assertFalse(recorder.start())
        sd.streams[0].feed(8000)
        clip=recorder.finish();self.assertEqual(len(clip.audio),8000)
        self.assertFalse(recorder.recording);self.assertTrue(sd.streams[0].closed)

    def test_off_means_no_stream_even_if_key_is_pressed(self):
        sd=FakeSD();r=PushToTalkRecorder(resolve_device(0,'input',sd),MicrophoneConfig(),allowed=lambda:False,sd_module=sd)
        self.assertFalse(r.start());self.assertEqual(sd.streams,[])

    def test_maximum_samples_caps_long_hold(self):
        sd=FakeSD();cfg=MicrophoneConfig(max_recording_seconds=1)
        r=PushToTalkRecorder(resolve_device(0,'input',sd),cfg,sd_module=sd);r.start()
        sd.streams[0].feed(40000)
        self.assertTrue(r.limit.is_set());self.assertEqual(len(r.finish().audio),16000)

    def test_addressed_person_gets_priority(self):
        self.assertEqual(addressed_speaker('Host B、今のどう思う？'),'host_b')
        self.assertEqual(addressed_speaker('Host A、今日の晩飯は？'),'host_a')
        self.assertIsNone(addressed_speaker('お前らゲーム見てるか？'))


class ServiceTests(TestCase):
    def make(self,root,config=None,asr=None,key=None):
        metrics=SessionMetrics(root,'test');metrics.enabled=True;sd=FakeSD();events=[];recording=[]
        if asr is None:asr=SimpleNamespace(warm_up=lambda:None,transcribe=lambda a,r,i:{'text':'Host B、ゲーム見てる？','device':'cpu'},close=lambda:None)
        service=MicrophoneService(root,config or MicrophoneConfig(input_device=0),metrics,events.append,recording.append,
            key_state=key or (lambda:False),asr_factory=lambda:asr,sd_module=sd)
        self.addCleanup(service.stop);return service,events,recording,sd,metrics

    def wait(self,predicate,timeout=1):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if predicate():return
            time.sleep(.005)
        self.fail('Timed out')

    def test_silence_and_short_noise_do_not_register_human(self):
        with tempfile.TemporaryDirectory() as tmp:
            s,events,_,_,m=self.make(Path(tmp));s.enabled=True
            for wave in (np.zeros(16000,np.float32),np.ones(1000,np.float32)):
                c=AudioClip(1,wave,16000,0,1,'start','end')
                self.assertFalse(s.accept_clip(c))
            self.assertEqual(events,[]);self.assertEqual(s.pending.qsize(),0)
            self.assertFalse(list(Path(tmp).rglob('*.wav')))

    def test_press_release_transcribes_and_displays_one_human_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=[False];s,events,rec,sd,m=self.make(Path(tmp),key=lambda:state[0]);s.start()
            time.sleep(.04);state[0]=True;self.wait(lambda:len(sd.streams)==1)
            sd.streams[0].feed(8000);state[0]=False
            self.wait(lambda:len(events)==1)
            self.assertEqual(events[0].source,'player_microphone');self.assertEqual(events[0].target,'host_b')
            self.assertEqual(rec[:2],[True,False]);self.assertFalse(sd.streams[0].started and not sd.streams[0].closed)

    def test_key_held_at_enable_requires_release_before_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=[True];s,events,rec,sd,m=self.make(Path(tmp),key=lambda:state[0]);s.start();time.sleep(.05)
            self.assertEqual(sd.streams,[])
            state[0]=False;time.sleep(.03);state[0]=True;self.wait(lambda:len(sd.streams)==1)

    def test_newer_clip_supersedes_slow_inflight_asr(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered=threading.Event();release=threading.Event()
            def transcribe(a,r,i):
                if i==1:entered.set();release.wait(1)
                return {'text':'発言'+str(i),'device':'cpu'}
            asr=SimpleNamespace(warm_up=lambda:None,transcribe=transcribe,close=release.set)
            s,events,_,_,m=self.make(Path(tmp),asr=asr);s.start()
            for i in (1,2):
                s.accept_clip(AudioClip(i,np.full(8000,.1,np.float32),16000,0,1,'start','end'))
                if i==1:self.assertTrue(entered.wait(1))
            release.set();self.wait(lambda:len(events)==1)
            self.assertEqual(events[0].text,'発言2')

    def test_missing_device_is_safe_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            s,events,_,sd,m=self.make(Path(tmp),MicrophoneConfig(input_device=999))
            self.assertFalse(s.start());self.assertFalse(s.enabled);self.assertEqual(sd.streams,[])

    def test_device_close_error_does_not_escape_mic_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            s,events,_,sd,m=self.make(Path(tmp));s.start()
            s.recorder.finish=MagicMock(side_effect=RuntimeError('device unplugged'))
            s.stop();self.assertFalse(s.enabled)

    def test_wall_clock_caps_hold_even_when_device_has_no_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=[False];cfg=MicrophoneConfig(min_recording_seconds=.1,max_recording_seconds=.3)
            s,events,rec,sd,m=self.make(Path(tmp),cfg,key=lambda:state[0]);s.start()
            time.sleep(.04);state[0]=True;self.wait(lambda:len(sd.streams)==1)
            self.wait(lambda:sd.streams[0].closed)
            time.sleep(.04);self.assertEqual(len(sd.streams),1);self.assertEqual(events,[]);s.stop()

    def test_asr_exception_continues_to_accept_next_press(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[0]
            def transcribe(a,r,i):
                calls[0]+=1
                if calls[0]==1:raise RuntimeError('mock ASR failure')
                return {'text':'次の発言は成功'}
            asr=SimpleNamespace(warm_up=lambda:None,transcribe=transcribe,close=lambda:None)
            s,events,_,_,m=self.make(Path(tmp),asr=asr);s.start()
            s.accept_clip(AudioClip(1,np.ones(8000,np.float32),16000,0,1,'start','end'))
            self.wait(lambda:s.last_error is not None)
            s.accept_clip(AudioClip(2,np.ones(8000,np.float32),16000,0,1,'start','end'))
            self.wait(lambda:len(events)==1);self.assertTrue(s.enabled);s.stop()

    def test_asr_error_and_off_never_deliver_late_human(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered=threading.Event();release=threading.Event()
            def transcribe(a,r,i):entered.set();release.wait(1);return {'text':'遅い発言'}
            asr=SimpleNamespace(warm_up=lambda:None,transcribe=transcribe,close=release.set)
            s,events,_,sd,m=self.make(Path(tmp),asr=asr);s.start()
            s.accept_clip(AudioClip(1,np.full(8000,.1,np.float32),16000,0,1,'start','end'))
            self.assertTrue(entered.wait(1));s.stop();release.set();time.sleep(.03)
            self.assertEqual(events,[])


class GenerationTests(TestCase):
    def test_human_epoch_rejects_old_future_and_stops_current_playback(self):
        gate=GenerationGate();stop=gate.begin(0);observed=[]
        gate.publish(lambda value:observed.append(value),True)
        self.assertTrue(stop.is_set());self.assertFalse(gate.accepts(0));self.assertEqual(observed,[1])

    def test_new_generation_does_not_queue_behind_one_slow_old_llm(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate=GenerationGate();metrics=SessionMetrics(tmp,'test');metrics.enabled=True
            pool=LatestGenerationPool(gate,metrics);release=threading.Event();entered=threading.Event()
            self.addCleanup(pool.close);self.addCleanup(release.set)
            def old(g):entered.set();release.wait(1);return 'old audio'
            first=pool.submit(old,'host_a');self.assertTrue(entered.wait(1));gate.advance()
            new=pool.submit(lambda g:'new audio','host_b')
            self.assertEqual(new.result(timeout=.3),'new audio');release.set()
            with self.assertRaises(StaleGeneration):first.result(timeout=1)

    def test_only_latest_pending_generation_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate=GenerationGate();m=SessionMetrics(tmp,'test');m.enabled=True
            p=LatestGenerationPool(gate,m,workers=1);release=threading.Event();entered=threading.Event()
            self.addCleanup(p.close);self.addCleanup(release.set)
            def old(g):entered.set();release.wait(1);return 'old'
            first=p.submit(old,'host_a');entered.wait(1);gate.advance()
            second=p.submit(lambda g:'should not run','host_b');third=p.submit(lambda g:'latest','host_a')
            release.set();self.assertEqual(third.result(timeout=1),'latest');self.assertTrue(second.cancelled())

    def test_metrics_reject_audio_and_disabled_mode_creates_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            m=SessionMetrics(tmp,'test');m.record('off');self.assertFalse(m.path.exists())
            m.enabled=True
            with self.assertRaises(TypeError):m.record('audio',buffer=b'secret audio')


class ASRClientTests(TestCase):
    def test_gpu_startup_failure_can_fall_back_to_cpu(self):
        c=LocalASRClient(Path('.'),MicrophoneConfig())
        with patch.object(c,'_start',side_effect=[RuntimeError('CUDA failed'),{'kind':'ready','device':'cpu'}]) as start,patch.object(c,'_kill'):
            self.assertEqual(c.warm_up()['device'],'cpu')
            self.assertEqual(start.call_args.kwargs,{'force_cpu':True})

    def test_cpu_setting_never_attempts_gpu_retry(self):
        c=LocalASRClient(Path('.'),MicrophoneConfig(asr_device='cpu'))
        with patch.object(c,'_start',side_effect=RuntimeError('failed')) as start,patch.object(c,'_kill'):
            with self.assertRaises(RuntimeError):c.warm_up()
            self.assertEqual(start.call_count,1)

    def test_timeout_kills_only_owned_asr_worker(self):
        c=LocalASRClient(Path('.'),MicrophoneConfig())
        with patch.object(c,'_kill') as kill:
            with self.assertRaises(ASRError):c._receive(.01)
            kill.assert_called_once()

    def test_binary_audio_pipe_not_http_or_disk(self):
        c=LocalASRClient(Path('.'),MicrophoneConfig(asr_device='cpu',asr_cpu_fallback=False))
        c.process=MagicMock();c.ready={'kind':'ready'}
        c.responses.put({'kind':'result','clip_id':1,'text':'テスト'})
        result=c.transcribe(np.full(100,.1,np.float32),16000,1)
        self.assertEqual(result['text'],'テスト')
        header=json.loads(c.process.stdin.write.call_args_list[0].args[0]);self.assertEqual(header['byte_count'],400)
        self.assertIsInstance(c.process.stdin.write.call_args_list[1].args[0],bytes)

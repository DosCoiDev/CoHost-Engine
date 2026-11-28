from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import sys,tempfile,time,threading,json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from microphone import MicrophoneConfig,MicrophoneService,resolve_device
from windows_audio import CaptureCOM
from intervention import SessionMetrics,InterruptiblePlayback,PlaybackResult
from test_microphone import FakeSD,FakeStream


class WasapiSD(FakeSD):
    def __init__(self,fail_at=0):
        super().__init__();self.starts=0;self.fail_at=fail_at;self.available=True;self.offset=0;self.settings=[];self.opened=[]
        self._terminate=MagicMock()
    def query_hostapis(self):return [{'name':'Windows WASAPI'}]
    def query_devices(self):
        if not self.available:raise RuntimeError('microphone disconnected')
        data=super().query_devices()
        for _ in range(self.offset):data.insert(0,dict(name='unrelated output',hostapi=0,max_input_channels=0,max_output_channels=2,default_samplerate=16000))
        return data
    def WasapiSettings(self,**kw):self.settings.append(kw);return kw
    def InputStream(self,**kw):
        sd=self
        class Stream(FakeStream):
            def start(self):
                sd.starts+=1
                if sd.starts==sd.fail_at:raise RuntimeError('PaErrorCode -9999 Windows WDM-KS error')
                super().start()
        stream=Stream(kw['callback']);self.streams.append(stream);self.opened.append(kw['device']);return stream


class RecoveryTests(TestCase):
    def wait(self,condition,timeout=2):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if condition():return
            time.sleep(.005)
        self.fail('Timed out')

    def service(self,root,sd,state):
        metrics=SessionMetrics(root,'recovery');metrics.enabled=True;events=[]
        asr=SimpleNamespace(warm_up=lambda:None,transcribe=lambda *a:{'text':'次の発言やで','device':'cpu'},close=MagicMock())
        cfg=MicrophoneConfig(input_device='Microphone physical',input_hostapi='Windows WASAPI',reconnect_interval_seconds=.1)
        service=MicrophoneService(root,cfg,metrics,events.append,lambda active:None,key_state=lambda:state[0],sd_module=sd,asr_factory=lambda:asr)
        return service,events,asr,metrics

    def press(self,s,sd,state,events):
        before=len(events);state[0]=True;self.wait(lambda:s.recorder is not None and s.recorder.recording)
        sd.streams[-1].feed(8000);state[0]=False;self.wait(lambda:len(events)>before);time.sleep(.025)

    def test_twenty_ptt_uses_one_stopped_shared_stream_and_closes_on_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            sd=WasapiSD();state=[False];s,events,asr,m=self.service(tmp,sd,state)
            try:
                self.assertTrue(s.start());time.sleep(.04)
                for _ in range(20):self.press(s,sd,state,events)
                self.assertEqual(len(sd.streams),1);self.assertEqual(sd.starts,20)
                self.assertEqual(sd.settings,[{'exclusive':False,'auto_convert':True}])
                self.assertFalse(sd.streams[0].closed)
                self.assertEqual(len({e.event_id for e in events}),20)
            finally:s.stop()
            self.assertTrue(sd.streams[0].closed);sd._terminate.assert_not_called()

    def test_sixth_start_failure_recovers_with_new_index_without_disabling_asr(self):
        with tempfile.TemporaryDirectory() as tmp:
            sd=WasapiSD(fail_at=6);state=[False];s,events,asr,m=self.service(tmp,sd,state)
            try:
                s.start();time.sleep(.04)
                for _ in range(5):self.press(s,sd,state,events)
                state[0]=True;self.wait(lambda:s.reconnecting)
                self.assertTrue(s.enabled);asr.close.assert_not_called()
                sd.offset=3
                self.wait(lambda:s.recorder is not None and not s.reconnecting)
                time.sleep(.06);self.assertEqual(sd.starts,6) # held key must not resume recording
                state[0]=False;time.sleep(.04)
                self.press(s,sd,state,events)
                self.assertEqual(sd.opened,[0,3]);self.assertEqual(len(events),6)
                self.assertTrue(s.enabled);self.assertFalse(s.reconnecting)
            finally:s.stop()

    def test_unplugged_device_retries_with_backoff_and_can_recover_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            sd=WasapiSD(fail_at=1);state=[False];s,events,asr,m=self.service(tmp,sd,state)
            try:
                s.start();time.sleep(.04);state[0]=True;self.wait(lambda:s.reconnecting)
                sd.available=False;time.sleep(.4)
                self.assertTrue(s.enabled);self.assertIsNone(s.recorder);asr.close.assert_not_called()
                sd.available=True;state[0]=False;self.wait(lambda:s.recorder is not None)
                time.sleep(.03);self.press(s,sd,state,events)
                self.assertEqual(len(events),1)
            finally:s.stop()

    def test_name_plus_api_is_stable_when_indices_change_and_never_falls_back(self):
        sd=WasapiSD();sd.offset=4
        self.assertEqual(resolve_device('Microphone physical','input',sd,'Windows WASAPI')['index'],4)
        with self.assertRaises(RuntimeError):resolve_device('Microphone physical','input',sd,'Windows WDM-KS')

    def test_reconnect_error_does_not_stop_radio_or_vision(self):
        import main
        from test_vision_integration import runtime,FakeVision,obs
        state=[False];sd=WasapiSD(fail_at=1);services=[];vision=FakeVision(obs(1));calls=[]
        with runtime(vision,turns=6) as (root,args,agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg['microphone']={'enabled':True}
            (root/'config.json').write_text(json.dumps(cfg),'utf-8');voice.fork.return_value=voice
            agent.reply.return_value='画面の根拠を確かめつつ相方としゃべるで。'
            def factory(*a):
                service=MicrophoneService(*a,key_state=lambda:state[0],sd_module=sd,
                    asr_factory=lambda:SimpleNamespace(warm_up=lambda:None,close=lambda:None))
                services.append(service);return service
            def play(*a,**kw):
                calls.append(1)
                if len(calls)==1:
                    time.sleep(.04);state[0]=True;self.wait(lambda:services[0].reconnecting)
                return PlaybackResult()
            with patch('microphone_integration.MicrophoneService',side_effect=factory),patch.object(InterruptiblePlayback,'play',side_effect=play):
                self.assertEqual(main.run(args),0)
            self.assertEqual(len(calls),6);self.assertEqual(agent.reply.call_count,6)


class COMTests(TestCase):
    def test_balances_success_and_already_initialized_on_same_thread(self):
        for result in (0,1):
            ole=SimpleNamespace(CoGetApartmentType=lambda *a:0x800401f0,CoInitializeEx=lambda *a:result,CoUninitialize=MagicMock())
            with CaptureCOM(ole32=ole):ole.CoUninitialize.assert_not_called()
            ole.CoUninitialize.assert_called_once()

    def test_existing_other_apartment_is_not_uninitialized(self):
        ole=SimpleNamespace(CoGetApartmentType=lambda *a:0,CoInitializeEx=lambda *a:0x80010106,CoUninitialize=MagicMock())
        with CaptureCOM(ole32=ole):pass
        ole.CoUninitialize.assert_not_called()

    def test_com_is_initialized_and_ended_on_capture_worker(self):
        ids=[]
        ole=SimpleNamespace(CoGetApartmentType=lambda *a:0x800401f0,
            CoInitializeEx=lambda *a:ids.append(threading.get_ident()) or 0,
            CoUninitialize=lambda:ids.append(threading.get_ident()))
        def work():
            with CaptureCOM(ole32=ole):pass
        thread=threading.Thread(target=work);thread.start();thread.join()
        self.assertEqual(ids,[thread.ident,thread.ident]);self.assertNotEqual(thread.ident,threading.get_ident())

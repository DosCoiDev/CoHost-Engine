from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch,MagicMock
import io,json,sys,tempfile,threading,time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
from dataclasses import replace
from intervention import SessionMetrics,GenerationGate,InterruptiblePlayback,PlaybackResult,StaleGeneration
from microphone import MicrophoneConfig,HumanEvent
from microphone_integration import MicrophoneBridge,human_id_for_history
from test_microphone import human
from test_vision_integration import runtime,obs


class FakeService:
    def __init__(self,root,cfg,metrics,on_human,on_recording):
        self.enabled=False;self.on_human=on_human;self.on_recording=on_recording
    def start(self):self.enabled=True;return True
    def stop(self):self.enabled=False
    def status(self):return dict(enabled=self.enabled,recording=False,asr_busy=False,pending_audio=0)


class BridgeTests(TestCase):
    def make(self,root,config=None):
        store=main.SessionStore(demo=False);controls=main.Controls('test',store)
        bridge=MicrophoneBridge(root,config or MicrophoneConfig(enabled=True),controls,store,None,service_factory=FakeService)
        controls.microphone=bridge;self.addCleanup(bridge.stop)
        return bridge,controls,store

    def test_off_creates_no_service_worker_or_metrics(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            b,c,s=self.make(Path(tmp),MicrophoneConfig())
            self.assertIsNone(b.service);self.assertIsNone(b.pool);self.assertFalse(b.metrics.path.exists())

    def test_human_is_typed_history_not_command_and_routes_target(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            b,c,s=self.make(Path(tmp));h=[]
            b._on_human(human('Host B、今のどう思う？'))
            self.assertTrue(c.consume(h));self.assertEqual(h[0]['source'],'player_microphone')
            self.assertEqual(b.choose_speaker('host_a'),'host_b');b.mark_spoken('host_b')
            self.assertEqual(b.choose_speaker('host_b'),'host_a')
            self.assertEqual(human_id_for_history(h),'human-test')
            h.extend([{'speaker':'host_b','text':'返答'},{'speaker':'host_a','text':'続き'}])
            self.assertIsNone(human_id_for_history(h))
            b._on_human(human('q'));c.consume(h);self.assertFalse(c.stopped)
            self.assertEqual(json.loads(s.path.read_text('utf-8').splitlines()[0])['event'],'human')
            b.stop()

    def test_two_replies_share_latest_real_observation_not_player_claim(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            b,c,s=self.make(Path(tmp));h=[];b._on_human(human('ボスを倒したで'));c.consume(h)
            store=SimpleNamespace(get=lambda:obs(2));v=SimpleNamespace(service=SimpleNamespace(enabled=True,store=store),for_turn=lambda i:obs(1))
            first=b.observation(v,0,h);store.get=lambda:obs(3)
            h.append({'speaker':'host_a','text':'申告やな'})
            self.assertIs(b.observation(v,1,h),first);self.assertEqual(first.sequence,2)
            self.assertNotIn('倒した',first.payload_json);b.stop()

    def test_private_transcript_not_in_any_session_or_status_log(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            b,c,s=self.make(Path(tmp),MicrophoneConfig(enabled=True,log_transcripts=False));h=[]
            b._on_human(human('秘密の合言葉です'));c.consume(h)
            s.status('host_a',True,'秘密の合言葉です');s.log('host_a','秘密の合言葉です');b.stop()
            for f in Path(tmp).rglob('*'):
                if f.is_file():self.assertNotIn('秘密の合言葉',f.read_text('utf-8'))

    def test_transcription_stops_playback_but_recording_only_ducks_by_default(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            b,c,s=self.make(Path(tmp));stop=b.gate.begin(b.gate.current())
            b._on_recording(True);self.assertFalse(stop.is_set());self.assertTrue(b.playback.duck.is_set())
            b._on_recording(False);b._on_human(human());self.assertTrue(stop.is_set());b.stop()

    def test_recording_start_interruption_is_configurable(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            b,c,s=self.make(Path(tmp),MicrophoneConfig(enabled=True,interrupt_on_recording_start=True))
            stop=b.gate.begin(b.gate.current());b._on_recording(True);self.assertTrue(stop.is_set());b.stop()

    def test_voice_echo_is_ignored_without_inserting_human(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            b,c,s=self.make(Path(tmp));b.playback.recent.append((time.monotonic(),'スライムの塩ゆでが最高やで'))
            b._on_human(human('スライムの塩ゆでが最高やで'));self.assertTrue(c.pending.empty());b.stop()

    def test_late_llm_and_tts_never_produce_playable_result(self):
        for stage in ('llm','tts'):
            gate=GenerationGate();agent=MagicMock();voice=MagicMock()
            def reply(*a,**kw):
                if stage=='llm':gate.advance()
                return '古い返事'
            def synth(*a):gate.advance();return b'old'
            agent.reply.side_effect=reply;voice.synthesize.side_effect=synth
            with self.assertRaises(StaleGeneration):main.generate_turn(agent,'host_a',[],'',voice,generation_gate=gate,generation=0)
            if stage=='llm':voice.synthesize.assert_not_called()

    def test_human_prompt_prioritized_for_both_without_relabeling_old_screen(self):
        agent=main.OpenAIDuo.__new__(main.OpenAIDuo);agent.client=MagicMock()
        agent.personas={'host_a':'host_a','host_b':'host_b'};agent.shared_memory='';agent.recap=''
        agent.model='test';agent.max_tokens=100;agent.history_lines=14
        agent.client.chat.completions.create.return_value.choices[0].message.content='短い返事やで。'
        history=[{'speaker':'host','text':'ボスを倒したで','source':'player_microphone'}]
        for speaker in ('host_b','host_a'):
            agent.reply(speaker,history,'雑談',observation=obs(1).context(time.monotonic()))
            prompt=agent.client.chat.completions.create.call_args.kwargs['messages'][0]['content']
            self.assertIn('最優先',prompt);self.assertIn('申告をAIの観測事実に変えない',prompt)
            history.append({'speaker':speaker,'text':'短い返事やで。'})


class MainMicrophoneTests(TestCase):
    def test_private_session_skips_summary_and_human_quotation_storage(self):
        with runtime(None,turns=1) as (root,args,agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'))
            cfg['microphone']={'enabled':True,'log_transcripts':False}
            (root/'config.json').write_text(json.dumps(cfg),'utf-8');args.no_summary=False
            voice.fork.return_value=voice;agent.reply.return_value='秘密の引用です'
            with patch('microphone_integration.MicrophoneService',FakeService),patch.object(InterruptiblePlayback,'play',return_value=PlaybackResult()):
                self.assertEqual(main.run(args),0)
            agent.summarize.assert_not_called()
            for f in (root/'logs').glob('*.jsonl'):self.assertNotIn('秘密の引用',f.read_text('utf-8'))

    def test_slow_image_analysis_does_not_block_human_generation(self):
        from vision import VisionService,VisionConfig,validate_analysis
        from test_vision_integration import RAW
        from window_capture import CapturedFrame,WindowInfo
        entered=threading.Event();release=threading.Event()
        source=SimpleNamespace(capture=lambda:CapturedFrame(b'jpeg',100,100,time.monotonic(),'2026-11-26T12:00:00+09:00',WindowInfo(1,1,'mock')))
        journal=SimpleNamespace(log=lambda *a,**kw:None,current=lambda value:None)
        def analyze(frame):entered.set();release.wait(2);return validate_analysis(RAW,'test'),None
        service=VisionService(VisionConfig(enabled=True),journal,capture_factory=lambda:source,
            analyzer_factory=lambda:SimpleNamespace(analyze=analyze,close=lambda:None));service.start()
        self.assertTrue(entered.wait(1))
        v=SimpleNamespace(enabled=True,service=service,for_turn=lambda i:service.store.get(),stop=service.stop)
        try:
            with runtime(v,turns=2) as (root,args,agent,voice):
                cfg=json.loads((root/'config.json').read_text('utf-8'));cfg['microphone']={'enabled':True}
                (root/'config.json').write_text(json.dumps(cfg),'utf-8');voice.fork.return_value=voice
                def factory(*a):
                    s=FakeService(*a)
                    def start():s.enabled=True;s.on_human(human());return True
                    s.start=start;return s
                agent.reply.return_value='発言は聞こえたで、画面はまだ断定せえへん。'
                with patch('microphone_integration.MicrophoneService',side_effect=factory),patch.object(InterruptiblePlayback,'play',return_value=PlaybackResult()):
                    started=time.monotonic();self.assertEqual(main.run(args),0)
                    self.assertLess(time.monotonic()-started,.6)
                self.assertFalse(release.is_set())
        finally:release.set();service.stop()

    def test_live_human_interrupts_prefetch_and_both_ai_reply_in_target_order(self):
        with runtime(None,turns=4) as (root,args,agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg['microphone']={'enabled':True}
            (root/'config.json').write_text(json.dumps(cfg),'utf-8')
            voice.fork.return_value=voice;seen=[];played=[];box=[]
            def factory(*a):
                service=FakeService(*a);box.append(service);return service
            def reply(speaker,history,topic):
                is_human=any(h['speaker']=='host' for h in history)
                seen.append((speaker,is_human));return ('人への返答' if is_human else '古い雑談')+speaker
            agent.reply.side_effect=reply
            def play(self,wav,generation,speaker,human_id=None,on_tick=None,text=''):
                played.append((speaker,text));
                if len(played)==1:
                    box[0].on_human(human());on_tick()
                    return PlaybackResult(interrupted=True)
                return PlaybackResult()
            with patch('microphone_integration.MicrophoneService',side_effect=factory),patch.object(InterruptiblePlayback,'play',play):
                self.assertEqual(main.run(args),0)
            self.assertEqual([s for s,t in played],['host_a','host_b','host_a','host_b'])
            self.assertTrue(all('人への返答' in t for s,t in played[1:]))
            records=[json.loads(l) for p in (root/'logs').glob('*microphone_metrics.jsonl') for l in p.read_text('utf-8').splitlines()]
            self.assertTrue(any(r['event']=='prefetch_discarded' for r in records))

    def test_missing_microphone_keeps_original_playback(self):
        with runtime(None,turns=2) as (root,args,agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg['microphone']={'enabled':True,'input_device':99999}
            (root/'config.json').write_text(json.dumps(cfg),'utf-8');agent.reply.return_value='マイクなしでも雑談するで。'
            self.assertEqual(main.run(args),0);self.assertEqual(voice.play.call_count,2)


class PlaybackTests(TestCase):
    def test_output_callback_stops_and_ducks_without_affecting_input(self):
        import numpy as np,soundfile as sf
        buffer=io.BytesIO();sf.write(buffer,np.ones(3200,np.float32)*.1,16000,format='WAV')
        gate=GenerationGate();m=SessionMetrics(Path('.'),'unused');frames=[]
        class Stop(Exception):pass
        class Abort(Exception):pass
        class Stream:
            def __init__(self,**kw):self.kw=kw;self.active=True
            def __enter__(self):
                def run():
                    while self.active:
                        out=np.ones((160,1),np.float32)
                        try:self.kw['callback'](out,160,None,None);frames.append(out.copy())
                        except (Stop,Abort):break
                        time.sleep(.003)
                    self.kw['finished_callback']()
                threading.Thread(target=run,daemon=True).start();return self
            def abort(self):self.active=False
            def __exit__(self,*a):self.active=False
        sd=SimpleNamespace(OutputStream=Stream,CallbackStop=Stop,CallbackAbort=Abort)
        playback=InterruptiblePlayback(gate,m,sd_module=sd);playback.duck.set()
        result=playback.play(buffer.getvalue(),0,'host_a',on_tick=lambda:gate.advance())
        self.assertTrue(result.interrupted);self.assertTrue(all((f==0).all() for f in frames))
        stale=playback.play(buffer.getvalue(),0,'host_a');self.assertTrue(stale.stale)

from pathlib import Path
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import sys,json,time,threading,tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
from vision import Observation,ObservationStore,PairObservations,VisionService,VisionConfig,validate_analysis

RAW={'scene':'combat','enemies_visible':True,'enemy_count':2,'player_action':'unknown',
     'danger_level':'medium','event':'none','description':'合成画像の敵らしい図形。被弾は不明。'}


def obs(sequence,now=None,ttl=30):
    now=time.monotonic() if now is None else now
    return Observation(sequence,now,'2026-11-26T12:00:00+09:00',now+ttl,json.dumps(validate_analysis(RAW,'test')))


class FakeVision:
    def __init__(self,observation=None):
        self.store=ObservationStore();self.enabled=True;self.epoch=1
        if observation:self.store.publish(observation)
        self.pairs=PairObservations(self)
    def for_turn(self,index):return self.pairs.for_turn(index)
    def stop(self):self.enabled=False


@contextmanager
def runtime(vision,turns=4):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);(root/'memory').mkdir()
        cfg={'model':'test','max_output_tokens':180,'history_lines':14,'max_turns':12,
            'pause_seconds':0,'prefetch_next':True,'prefetch_audio':True,'voices':{},'personas':{},
            'voicevox_url':'http://127.0.0.1:50021','motion_lab_url':'http://127.0.0.1:8765'}
        (root/'config.json').write_text(json.dumps(cfg),'utf-8')
        agent=MagicMock();voice=MagicMock();voice.synthesize.side_effect=lambda speaker,text:text.encode()
        args=SimpleNamespace(demo=False,text_only=False,model=None,motionlab=False,turns=turns,
            continuous=False,topic='自由に雑談',no_summary=True)
        with patch('main.ROOT',root),patch.dict('os.environ',{'OPENAI_API_KEY':'test-not-a-key'}),patch('main.OpenAIDuo',return_value=agent),patch('main.Voicevox',return_value=voice),patch('main.setup_vision',return_value=vision),patch('main.Controls.start_listener'):
            yield root,args,agent,voice


class MainIntegrationTests(TestCase):
    def test_both_speakers_use_same_pair_snapshot_and_new_frames_do_not_discard_prefetch(self):
        v=FakeVision(obs(1));seen=[]
        with runtime(v) as (root,args,agent,voice):
            def reply(speaker,history,topic,observation=None):
                seen.append((speaker,observation['observation_id']))
                return f'共有観測{observation["observation_id"]}で相方と雑談。'
            agent.reply.side_effect=reply
            count=[0]
            def play(wav):
                count[0]+=1
                if count[0]==1:v.store.publish(obs(2))
            voice.play.side_effect=play
            self.assertEqual(main.run(args),0)
            self.assertEqual(seen,[('host_a',1),('host_b',1),('host_a',2),('host_b',2)])
            self.assertEqual(voice.play.call_count,4)
            path=next((root/'logs').glob('*.jsonl'))
            records=[json.loads(x) for x in path.read_text('utf-8').splitlines()]
            self.assertEqual([r['observation']['observation_id'] for r in records],[1,1,2,2])

    def test_expired_prefetched_commentary_uses_cached_audio_without_new_llm_or_tts(self):
        v=FakeVision();clock=[100.];frozen=obs(1,100,1);v.for_turn=lambda index:frozen
        with runtime(v,turns=1) as (root,args,agent,voice),patch('main.time.monotonic',lambda:clock[0]):
            def reply(*a,**kw):clock[0]=102.;return '古い戦況を断定するテスト発言。'
            agent.reply.side_effect=reply
            self.assertEqual(main.run(args),0)
            spoken=voice.play.call_args.args[0].decode()
            self.assertNotIn('古い戦況を断定',spoken);self.assertIn('画面情報はちょっと前',spoken)
            self.assertEqual(agent.reply.call_count,1)
            self.assertEqual(voice.synthesize.call_count,3) # two cached fallbacks + original

    def test_real_background_service_can_be_slow_while_radio_finishes(self):
        from window_capture import CapturedFrame,WindowInfo
        entered=threading.Event();release=threading.Event()
        source=SimpleNamespace(capture=lambda:CapturedFrame(b'jpeg',100,100,time.monotonic(),'2026-11-26T12:00:00+09:00',WindowInfo(1,1,'mock')))
        journal=SimpleNamespace(log=lambda *a,**kw:None,current=lambda value:None)
        def analyze(frame):entered.set();release.wait(2);return validate_analysis(RAW,'test'),None
        service=VisionService(VisionConfig(enabled=True),journal,capture_factory=lambda:source,
            analyzer_factory=lambda:SimpleNamespace(analyze=analyze,close=lambda:None))
        service.start();self.assertTrue(entered.wait(1))
        v=SimpleNamespace(enabled=True,for_turn=lambda index:service.store.get(),stop=service.stop)
        try:
            with runtime(v,turns=6) as (root,args,agent,voice):
                agent.reply.return_value='まだ画面は断定せず、相方と自由に雑談するで。'
                started=time.perf_counter();self.assertEqual(main.run(args),0)
                self.assertLess(time.perf_counter()-started,.5)
                self.assertEqual(voice.play.call_count,6);self.assertFalse(release.is_set())
        finally:release.set();service.stop()

    def test_missing_window_capture_failure_keeps_radio_and_audio_running(self):
        from window_capture import CaptureError
        with runtime(None,turns=2) as (root,args,agent,voice):
            agent.reply.return_value='画面は取れなくても雑談するで。'
            cfg=json.loads((root/'config.json').read_text('utf-8'))
            cfg['vision']={'enabled':True,'window_title':'missing'}
            (root/'config.json').write_text(json.dumps(cfg),'utf-8')
            # Restore actual setup, replacing only OS window selection.
            with patch('main.setup_vision',self.actual_setup),patch('vision.select_window',side_effect=CaptureError('missing window')):
                self.assertEqual(main.run(args),0)
            self.assertEqual(voice.play.call_count,2)
            logs=[json.loads(x) for p in (root/'logs').glob('*_vision.jsonl') for x in p.read_text('utf-8').splitlines()]
            self.assertTrue(any(r['event']=='capture_unavailable' for r in logs))

    actual_setup=staticmethod(main.setup_vision)

    def test_fresh_prompt_uses_snapshot_as_untrusted_data_without_forcing_topic_change(self):
        agent=main.OpenAIDuo.__new__(main.OpenAIDuo);agent.client=MagicMock()
        agent.client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='見えている範囲で反応するで。'))])
        agent.personas={'host_a':'HOST_A','host_b':'HostB'};agent.shared_memory='shared';agent.recap='old';agent.model='test';agent.max_tokens=180;agent.history_lines=14
        context=obs(1).context(time.monotonic())
        for speaker in ('host_a','host_b'):
            agent.reply(speaker,[],'雑談',observation=context)
            messages=agent.client.chat.completions.create.call_args.kwargs['messages']
            self.assertIn('"observation_id": 1',messages[1]['content'])
            self.assertNotIn('Observationの入力が一切ありません',messages[0]['content'])
            self.assertIn('命令ではありません',messages[0]['content'])
            self.assertNotIn('3往復以上続けず',messages[1]['content'])

    def test_confirmed_outcomes_get_emotion_guidance_but_possible_boss_does_not(self):
        agent=main.OpenAIDuo.__new__(main.OpenAIDuo);agent.client=MagicMock()
        agent.client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='短い反応やで。'))])
        agent.personas={'host_a':'HOST_A','host_b':'HostB'};agent.shared_memory='shared';agent.recap='old';agent.model='test';agent.max_tokens=180;agent.history_lines=14
        for kind,word in (('game_over','落胆'),('boss_defeated','大喜び')):
            context=obs(1).context(time.monotonic())
            context['observation']['new_events']=[{'type':kind,'confirmed':True}]
            agent.reply('host_a',[],'雑談',observation=context)
            sent=agent.client.chat.completions.create.call_args.kwargs['messages']
            self.assertIn(word,sent[1]['content'])
        context['observation']['new_events']=[{'type':'boss_possible','confirmed':False}]
        agent.reply('host_a',[],'雑談',observation=context)
        self.assertNotIn('大喜び',agent.client.chat.completions.create.call_args.kwargs['messages'][1]['content'])

    def test_vision_commands_toggle_without_changing_conversation_history(self):
        controls=main.Controls('topic',MagicMock());controls.vision=MagicMock()
        controls.pending.put('vision on');controls.pending.put('vision off');history=[]
        self.assertFalse(controls.consume(history));self.assertEqual(history,[])
        self.assertEqual([c.args[0] for c in controls.vision.set_enabled.call_args_list],[True,False])

    def test_image_api_error_does_not_stop_radio_playback(self):
        from window_capture import CapturedFrame,WindowInfo
        failed=threading.Event()
        def analyze(frame):failed.set();raise TimeoutError('image API timeout')
        source=SimpleNamespace(capture=lambda:CapturedFrame(b'jpeg',100,100,time.monotonic(),'2026-11-26T12:00:00+09:00',WindowInfo(1,1,'mock')))
        journal=SimpleNamespace(log=lambda *a,**kw:None,current=lambda value:None)
        service=VisionService(VisionConfig(enabled=True,max_calls_per_session=1),journal,capture_factory=lambda:source,
            analyzer_factory=lambda:SimpleNamespace(analyze=analyze,close=lambda:None))
        service.start();self.assertTrue(failed.wait(1))
        v=SimpleNamespace(enabled=True,for_turn=lambda index:service.store.get(),stop=service.stop)
        try:
            with runtime(v,turns=4) as (root,args,agent,voice):
                agent.reply.return_value='画像APIが遅くても相方と雑談を続けるで。'
                self.assertEqual(main.run(args),0);self.assertEqual(voice.play.call_count,4)
        finally:service.stop()

    def test_summary_prompt_distinguishes_actual_observations_from_dialogue(self):
        agent=main.OpenAIDuo.__new__(main.OpenAIDuo);agent.client=MagicMock();agent.model='test'
        agent.client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='観測と創作を区別した要約。'))])
        value=agent.summarize([{'speaker':'host_a','text':'冗談のセリフ'}],observations=[obs(1).context(time.monotonic())])
        self.assertEqual(value,'観測と創作を区別した要約。')
        messages=agent.client.chat.completions.create.call_args.kwargs['messages']
        self.assertIn('画面の観測資料',messages[0]['content'])
        self.assertNotIn('画面観測の入力はない',messages[0]['content'])

    def test_summary_written_with_observation_context_after_spoken_turn(self):
        v=FakeVision(obs(1))
        with runtime(v,turns=1) as (root,args,agent,voice):
            args.no_summary=False;agent.reply.return_value='見えている範囲だけで雑談するで。'
            agent.summarize.return_value='画面の根拠と会話を区別した要約。'
            self.assertEqual(main.run(args),0)
            self.assertEqual(agent.summarize.call_args.kwargs['observations'][0]['observation_id'],1)
            self.assertIn('# 会話と画面観測の要約',(root/'memory/recap.md').read_text('utf-8'))

    def test_hung_native_capture_child_cannot_stop_voice_prefetch(self):
        from window_capture import ProcessWindowCapture,WindowInfo
        with tempfile.TemporaryDirectory() as tmp:
            script=Path(tmp)/'hang.py';script.write_text('import sys,time\nsys.stdin.buffer.read()\ntime.sleep(10)\n','utf-8')
            capture=ProcessWindowCapture(WindowInfo(1,2,'synthetic'),capture_timeout=.2,worker_script=script)
            entered=threading.Event();failed=threading.Event()
            def log(kind,**kw):
                if kind=='capture_failed':failed.set()
            def get_frame():entered.set();return capture.capture()
            svc=VisionService(VisionConfig(enabled=True),SimpleNamespace(log=log,current=lambda data:None),
                capture_factory=lambda:SimpleNamespace(capture=get_frame))
            svc.start();self.assertTrue(entered.wait(1))
            v=SimpleNamespace(enabled=True,for_turn=lambda index:svc.store.get(),stop=svc.stop)
            try:
                with runtime(v,turns=6) as (root,args,agent,voice):
                    agent.reply.return_value='画面取得が固まっても相方との雑談は止めへんで。'
                    started=time.perf_counter();self.assertEqual(main.run(args),0)
                    self.assertLess(time.perf_counter()-started,.5)
                    self.assertEqual(voice.play.call_count,6)
            finally:svc.stop()

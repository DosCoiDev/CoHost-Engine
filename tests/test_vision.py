from pathlib import Path
import sys,json,time,queue,threading,tempfile,io,ssl
import subprocess,dataclasses
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PIL import Image
from vision import (VisionConfig,OpenAIVision,Observation,ObservationStore,EventTracker,
    PairObservations,VisionJournal,VisionService,VisionSwitch,put_latest,validate_analysis)
from window_capture import WindowInfo,CapturedFrame,select_window,CaptureError,encode_frame,ProcessWindowCapture

ROOT=Path(__file__).resolve().parents[1]
FIXTURE=ROOT/'tests/fixtures/vision_mock_scene.png'
RAW={'scene':'combat','enemies_visible':True,'enemy_count':2,'player_action':'attacking_possible',
     'danger_level':'medium','boss_possible':None,'event':'none','confidence':.7,
     'description':'合成テスト画像。赤い敵らしい図形が2つ。動作や被弾は不明。',
     'on_screen_text':'MOCK TEST','visual_evidence':['赤い図形2個']}


def frame(clock=time.monotonic):
    jpeg,w,h=encode_frame(Image.open(FIXTURE))
    return CapturedFrame(jpeg,w,h,clock(),'2026-11-26T12:00:00+09:00',WindowInfo(123,456,'test game'))


def observation(seq,now=None,ttl=30):
    now=time.monotonic() if now is None else now
    return Observation(seq,now,'2026-11-26T12:00:00+09:00',now+ttl,json.dumps(validate_analysis(RAW,'SampleGame')))


class CaptureTests(TestCase):
    def test_only_explicit_unique_window_is_selected(self):
        windows=[WindowInfo(1,10,'SampleGame'),WindowInfo(2,20,'SampleGame settings')]
        self.assertEqual(select_window('SampleGame',windows=windows).handle,1)
        self.assertEqual(select_window(handle=2,windows=windows).pid,20)
        for title in ('','missing','Sample'):
            with self.assertRaises(CaptureError):select_window(title,windows=windows)

    def test_same_titles_require_handle_and_no_desktop_fallback(self):
        windows=[WindowInfo(1,10,'game'),WindowInfo(2,20,'game')]
        with self.assertRaises(CaptureError):select_window('game',windows=windows)
        self.assertEqual(select_window('game',2,windows).handle,2)

    def test_downsized_jpeg_stays_in_memory_and_blank_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            jpeg,w,h=encode_frame(Image.open(FIXTURE),320,180)
            self.assertTrue(jpeg.startswith(b'\xff\xd8'));self.assertLessEqual(w,320);self.assertLessEqual(h,180)
            self.assertEqual(list(Path(tmp).iterdir()),[])
        with self.assertRaises(CaptureError):encode_frame(Image.new('RGB',(640,360),'black'))

    def test_capture_child_gets_no_api_key_and_returns_only_explicit_window(self):
        f=frame();meta={'window':dataclasses.asdict(f.window),'width':f.width,'height':f.height,
            'captured_monotonic':f.captured_monotonic,'captured_at':f.captured_at}
        child=MagicMock();child.returncode=0;child.communicate.return_value=(json.dumps(meta).encode()+b'\n'+f.jpeg,b'')
        with patch('window_capture.subprocess.Popen',return_value=child) as launch,patch.dict('os.environ',{'OPENAI_API_KEY':'test-key-not-real'}):
            captured=ProcessWindowCapture(f.window).capture()
            self.assertEqual(captured.window,f.window)
            self.assertNotIn('OPENAI_API_KEY',launch.call_args.kwargs['env'])
            request=json.loads(child.communicate.call_args.args[0])
            self.assertEqual(request['window']['handle'],123)

    def test_native_capture_hang_is_killed_without_waiting_for_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            script=Path(tmp)/'hang.py';script.write_text('import sys,time\nsys.stdin.buffer.read()\ntime.sleep(10)\n','utf-8')
            started=time.perf_counter()
            with self.assertRaises(CaptureError):
                ProcessWindowCapture(WindowInfo(1,2,'synthetic'),capture_timeout=.2,worker_script=script).capture()
            self.assertLess(time.perf_counter()-started,1.)

    def test_disabled_capture_never_starts_a_child(self):
        capture=ProcessWindowCapture(WindowInfo(1,2,'test'));capture.cancel()
        with patch('window_capture.subprocess.Popen') as launch:
            with self.assertRaises(CaptureError):capture.capture()
            launch.assert_not_called()

    def test_cancel_terminates_only_the_owned_capture_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            script=Path(tmp)/'hang.py';script.write_text('import sys,time\nsys.stdin.buffer.read()\ntime.sleep(10)\n','utf-8')
            capture=ProcessWindowCapture(WindowInfo(1,2,'synthetic'),capture_timeout=5,worker_script=script)
            errors=[]
            def run():
                try:capture.capture()
                except CaptureError as e:errors.append(str(e))
            thread=threading.Thread(target=run);thread.start()
            end=time.monotonic()+1
            while capture._active_process is None and time.monotonic()<end:time.sleep(.005)
            self.assertIsNotNone(capture._active_process)
            capture.cancel();thread.join(1)
            self.assertFalse(thread.is_alive());self.assertTrue(errors)


class AnalysisTests(TestCase):
    def test_configuration_limits(self):
        self.assertFalse(VisionConfig.from_dict({}).enabled)
        for data in ({'interval_seconds':0},{'timeout_seconds':float('nan')},{'max_concurrency':3},
                     {'max_calls_per_session':True},{'enabled':'yes'},{'max_width':10000},{'capture_backend':'desktop'},{'oops':1}):
            with self.assertRaises(ValueError):VisionConfig.from_dict(data)

    def test_image_request_contains_only_supplied_jpeg_and_logs_token_usage(self):
        client=MagicMock();client.chat.completions.create.return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(RAW)),finish_reason='stop')],
            usage=SimpleNamespace(model_dump=lambda:{'prompt_tokens':100,'completion_tokens':40,'total_tokens':140}))
        f=frame();data,usage=OpenAIVision(VisionConfig(),client).analyze(f)
        kwargs=client.chat.completions.create.call_args.kwargs
        self.assertNotIn('tools',kwargs);self.assertEqual(kwargs['model'],'gpt-4o-mini')
        self.assertEqual(kwargs['messages'][1]['content'][1]['image_url']['detail'],'low')
        self.assertTrue(kwargs['messages'][1]['content'][1]['image_url']['url'].startswith('data:image/jpeg;base64,'))
        self.assertEqual(usage['total_tokens'],140);self.assertEqual(data['confidence_kind'],'uncalibrated_model_self_report')

    def test_vision_has_timeout_no_automatic_retries_and_verified_tls(self):
        with patch('openai.OpenAI') as client,patch('openai.DefaultHttpxClient') as transport:
            OpenAIVision(VisionConfig(timeout_seconds=4))
            self.assertEqual(client.call_args.kwargs['timeout'],4);self.assertEqual(client.call_args.kwargs['max_retries'],0)
            self.assertEqual(transport.call_args.kwargs['verify'].verify_mode,ssl.CERT_REQUIRED)

    def test_uncertain_values_remain_unknown_and_confidence_not_probability(self):
        data=validate_analysis(RAW|{'player_action':'killed boss','confidence':float('inf'),'enemy_count':True,'enemies_visible':'yes'},'test')
        self.assertEqual(data['player_action'],'unknown');self.assertIsNone(data['confidence'])
        self.assertIsNone(data['enemy_count']);self.assertIsNone(data['enemies_visible'])

    def test_discrete_events_require_explicit_matching_text_and_evidence(self):
        for payload in ({'event':'boss_defeated','on_screen_text':'STAGE CLEAR','visual_evidence':['STAGE CLEAR']},
                        {'event':'game_over','on_screen_text':'GAME OVER','visual_evidence':[]}):
            self.assertEqual(validate_analysis(RAW|payload,'test')['event'],'none')
        d=validate_analysis(RAW|{'event':'game_over','event_text_clear':True,'scene':'game_over','on_screen_text':'GAME OVER','visual_evidence':['GAME OVER と表示']},'test')
        self.assertTrue(d['event_confirmed'])

    def test_invalid_or_truncated_api_json_is_rejected(self):
        client=MagicMock();a=OpenAIVision(VisionConfig(),client)
        for text,finish in (('not json','stop'),('[]','stop'),('{"description":"x","confidence":NaN}','stop'),(json.dumps(RAW),'length')):
            client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text),finish_reason=finish)],usage=None)
            with self.assertRaises(ValueError):a.analyze(frame())


class ObservationTests(TestCase):
    def test_ttl_out_of_order_results_and_immutable_payload(self):
        now=[100.];store=ObservationStore(lambda:now[0])
        self.assertTrue(store.publish(observation(2,100,5)))
        self.assertFalse(store.publish(observation(1,100,5)))
        c=store.get().context(101);c['observation']['description']='mutated'
        self.assertNotEqual(store.get().context(101)['observation']['description'],'mutated')
        now[0]=105;self.assertIsNone(store.get())

    def test_two_speakers_share_snapshot_despite_new_frames(self):
        store=ObservationStore();store.publish(observation(1))
        svc=SimpleNamespace(store=store,enabled=True,epoch=1)
        pairs=PairObservations(svc);self.assertEqual(pairs.for_turn(0).sequence,1)
        store.publish(observation(2));self.assertEqual(pairs.for_turn(1).sequence,1)
        self.assertEqual(pairs.for_turn(2).sequence,2)
        svc.enabled=False;self.assertIsNone(pairs.for_turn(3))
        svc.enabled=True;svc.epoch=2;store.clear();self.assertIsNone(pairs.for_turn(3))

    def test_pending_queue_keeps_only_newest_image(self):
        q=queue.Queue(maxsize=1);put_latest(q,b'old');self.assertTrue(put_latest(q,b'new'))
        self.assertEqual(q.qsize(),1);self.assertEqual(q.get(),b'new')

    def test_events_deduplicate_and_enemy_growth_is_only_candidate(self):
        tracker=EventTracker();d=validate_analysis(RAW|{'event':'game_over','event_text_clear':True,'scene':'game_over','on_screen_text':'GAME OVER','visual_evidence':['GAME OVER']},'test')
        self.assertIn('game_over',[e['type'] for e in tracker.update(d)])
        self.assertEqual(tracker.update(d),[])
        normal=validate_analysis(RAW,'test');tracker.update(normal)
        growth=tracker.update(normal|{'enemy_count':3})
        self.assertEqual(growth[0]['type'],'enemy_increase_possible');self.assertFalse(growth[0]['confirmed'])

    def test_scene_changes_are_structured_estimates_not_confirmed_outcomes(self):
        tracker=EventTracker();menu=validate_analysis(RAW|{'scene':'menu'},'test')
        self.assertEqual(tracker.update(menu)[0]['type'],'scene_available')
        change=tracker.update(validate_analysis(RAW,'test'))
        self.assertEqual(change[0]['type'],'scene_changed');self.assertFalse(change[0]['confirmed'])
        self.assertEqual(tracker.update(validate_analysis(RAW,'test')),[])


class MemoryJournal:
    def __init__(self):self.records=[];self.latest=None
    def log(self,kind,**values):self.records.append({'event':kind,**values})
    def current(self,value):self.latest=value


class ServiceTests(TestCase):
    def wait(self,predicate,seconds=2):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            if predicate():return
            time.sleep(.005)
        self.fail('Asynchronous condition did not complete')

    def make_service(self,analyze,max_calls=2,source=None):
        journal=MemoryJournal();analyzer=SimpleNamespace(analyze=analyze,close=lambda:None)
        source=source or SimpleNamespace(capture=lambda:frame())
        svc=VisionService(VisionConfig(enabled=True,interval_seconds=.03,max_calls_per_session=max_calls),journal,
            capture_factory=lambda:source,analyzer_factory=lambda:analyzer)
        self.addCleanup(svc.stop);svc.start();return svc,journal

    def test_slow_recognition_never_blocks_caller_or_shutdown(self):
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def analyze(f):entered.set();release.wait(2);return validate_analysis(RAW,'test'),None
        start=time.perf_counter();svc,_=self.make_service(analyze)
        self.assertLess(time.perf_counter()-start,.3);self.assertTrue(entered.wait(1))
        self.assertIsNone(svc.store.get())
        start=time.perf_counter();svc.stop();self.assertLess(time.perf_counter()-start,.3)
        release.set()

    def test_budget_includes_failed_attempts_and_images_not_logged(self):
        def analyze(f):raise TimeoutError('simulated timeout')
        svc,journal=self.make_service(analyze,max_calls=2)
        self.wait(lambda:len([r for r in journal.records if r['event']=='vision_error'])==2)
        time.sleep(.08);self.assertEqual(svc.calls,2);self.assertIsNone(svc.store.get())
        serialized=json.dumps(journal.records)
        self.assertNotIn('base64',serialized);self.assertNotIn('data:image',serialized)

    def test_api_failure_retains_latest_normal_observation(self):
        n=[0]
        def analyze(f):
            n[0]+=1
            if n[0]>1:raise RuntimeError('API failed')
            return validate_analysis(RAW,'test'),{'total_tokens':10}
        svc,journal=self.make_service(analyze)
        self.wait(lambda:any(r['event']=='vision_error' for r in journal.records))
        self.assertEqual(svc.store.get().sequence,1)

    def test_disable_discards_late_inflight_response(self):
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def analyze(f):entered.set();release.wait(2);return validate_analysis(RAW,'test'),None
        svc,journal=self.make_service(analyze);self.assertTrue(entered.wait(1))
        svc.set_enabled(False);release.set()
        self.wait(lambda:any(r['event']=='vision_result' for r in journal.records))
        self.assertIsNone(svc.store.get());self.assertFalse(journal.records[-1].get('accepted',False))

    def test_missing_window_disables_capture_without_any_analysis(self):
        analyzer=MagicMock();journal=MemoryJournal()
        def missing():raise CaptureError('missing window')
        svc=VisionService(VisionConfig(enabled=True),journal,capture_factory=missing,analyzer_factory=analyzer)
        self.addCleanup(svc.stop);svc.start();self.assertFalse(svc.enabled);analyzer.assert_not_called()

    def test_disabled_switch_starts_no_threads_or_clients(self):
        with patch('vision.VisionService') as factory:
            switch=VisionSwitch(VisionConfig(enabled=False),Path('.'),'test')
            self.assertIsNone(switch.for_turn(0));self.assertFalse(switch.enabled);switch.stop()
            factory.assert_not_called()

    def test_journal_keeps_only_structured_data_and_separate_event_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal=VisionJournal(Path(tmp),'test')
            journal.log('game_event',type='game_over',confirmed=True,evidence=['GAME OVER'])
            journal.current({'status':'fresh','observation':RAW})
            self.assertTrue((Path(tmp)/'events/game_events.jsonl').is_file())
            self.assertEqual(list(Path(tmp).rglob('*.png')),[])

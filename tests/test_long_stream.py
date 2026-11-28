from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import io,json,sys,tempfile,threading,time
from contextlib import redirect_stderr
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main,director
from vision import VisionConfig,VisionService,OpenAIVision,VisionAnalysisError,validate_analysis
from session_memory import SessionMemory
from tools.long_stream_probe import FakeClock,Journal,run_simulation
from window_capture import CapturedFrame,WindowInfo,CaptureError


def harness(max_calls=0,analyze=None,factory=None):
    clock=FakeClock();journal=Journal(SessionMemory())
    def capture():return CapturedFrame(b'jpeg',100,100,clock(),clock.iso(),WindowInfo(1,2,'MOCK'))
    source=SimpleNamespace(capture=capture,cancel=lambda:None)
    result=validate_analysis({'scene':'combat','event':'none','description':'MOCK'},'MOCK')
    service=VisionService(VisionConfig(max_calls_per_session=max_calls),journal,clock=clock,
        capture_factory=factory or (lambda:source),analyzer_factory=lambda:SimpleNamespace(
            analyze=analyze or (lambda frame:(result,{'total_tokens':9})),close=lambda:None))
    service.set_enabled(True)
    return service,clock,journal


class LongVisionTests(TestCase):
    def test_zero_is_unlimited_and_negative_bool_or_parallel_two_rejected(self):
        self.assertEqual(VisionConfig.from_dict({}).max_calls_per_session,0)
        self.assertEqual(VisionConfig.from_dict({'max_calls_per_session':0}).max_calls_per_session,0)
        for raw in ({'max_calls_per_session':-1},{'max_calls_per_session':True},{'max_concurrency':2}):
            with self.assertRaises(ValueError):VisionConfig.from_dict(raw)

    def test_cli_zero_and_positive_caps(self):
        for limit in (0,2):
            with patch('sys.argv',['main.py','--vision','--vision-max-calls',str(limit),'--continuous']):
                args=main.cli();self.assertEqual(args.vision_max_calls,limit);self.assertTrue(args.continuous)
        with patch('sys.argv',['main.py','--vision-max-calls','-1']),redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):main.cli()

    def test_cli_zero_overrides_a_positive_config(self):
        args=SimpleNamespace(vision=True,window_title=None,window_handle=None,vision_max_calls=0)
        store=SimpleNamespace(path=Path('session.jsonl'),session_memory=None)
        with patch('vision.VisionSwitch') as switch:
            main.setup_vision(args,{'vision':{'max_calls_per_session':60}},store)
            self.assertEqual(switch.call_args.args[0].max_calls_per_session,0)

    def test_more_than_one_hundred_analysis_calls_continue(self):
        service,clock,_=harness()
        for i in range(130):
            clock.now=1000+i*10;service.capture_step();service.analysis_step()
        self.assertEqual(service.calls,130);self.assertTrue(service.enabled)
        self.assertFalse(service.status()['budget_exhausted']);service.stop()

    def test_positive_budget_includes_errors_and_is_not_reset_by_toggles(self):
        def fail(frame):raise TimeoutError('MOCK')
        service,clock,_=harness(3,analyze=fail)
        for i in range(20):clock.now=1000+i*10;service.capture_step();service.analysis_step()
        self.assertEqual(service.calls,3);self.assertEqual(service.analysis_failures,3)
        service.set_enabled(False);service.set_enabled(True)
        clock.now+=100;service.capture_step();service.analysis_step();self.assertEqual(service.calls,3)
        service.stop()

    def test_pause_resume_and_vision_on_during_pause(self):
        service,clock,_=harness()
        service.capture_step();service.analysis_step();service.set_paused(True)
        service.set_enabled(True)
        for _ in range(12):clock.now+=10;service.capture_step();service.analysis_step()
        self.assertEqual(service.calls,1)
        service.set_paused(False);service.capture_step();service.analysis_step()
        self.assertEqual(service.calls,2);service.set_enabled(False);service.set_paused(True);service.set_paused(False)
        clock.now+=10;service.capture_step();service.analysis_step();self.assertEqual(service.calls,2)
        service.stop()

    def test_missing_selected_window_is_retried_without_desktop_fallback(self):
        source=SimpleNamespace(capture=lambda:None)
        with patch('vision.select_window',side_effect=[CaptureError('missing'),WindowInfo(7,8,'SampleGame')]) as select,\
             patch('vision.ProcessWindowCapture',return_value=source):
            clock=FakeClock();service=VisionService(VisionConfig(),Journal(SessionMemory()),clock=clock)
            service.set_enabled(True);self.assertFalse(service.enabled);self.assertTrue(service.requested)
            clock.now+=2;self.assertTrue(service._connect(service.epoch));self.assertTrue(service.enabled)
            self.assertEqual([c.args for c in select.call_args_list],[('SampleGame',None),('SampleGame',None)])
            service.stop()

    def test_timeouts_and_retry_after_back_off_then_recover(self):
        n=[0]
        def analyze(frame):
            n[0]+=1
            if n[0]<=2:
                error=TimeoutError('MOCK');error.response=SimpleNamespace(headers={'Retry-After':'25'}) if n[0]==2 else None
                raise error
            return validate_analysis({'description':'MOCK recovered'},'MOCK'),{'prompt_tokens':5,'total_tokens':5}
        service,clock,journal=harness(analyze=analyze)
        service.capture_step();service.analysis_step();self.assertEqual(service.status()['backoff_remaining_seconds'],2)
        clock.now+=1;self.assertFalse(service.analysis_step())
        clock.now+=9;service.capture_step();service.analysis_step()
        self.assertEqual(service.status()['backoff_remaining_seconds'],25)
        clock.now+=24;self.assertFalse(service.capture_step());self.assertFalse(service.analysis_step())
        clock.now+=1;service.capture_step();service.analysis_step()
        self.assertEqual(service.successes,1);self.assertEqual(service.api_streak,0)
        self.assertEqual(service.status()['usage_totals']['total_tokens'],5);service.stop()

    def test_late_response_after_pause_is_discarded_but_usage_counted(self):
        entered=threading.Event();release=threading.Event()
        def analyze(frame):entered.set();release.wait(2);return validate_analysis({'description':'MOCK'},'MOCK'),{'total_tokens':7}
        service,clock,_=harness(analyze=analyze);service.capture_step()
        worker=threading.Thread(target=service.analysis_step);worker.start();self.assertTrue(entered.wait(1))
        service.set_paused(True);release.set();worker.join(1)
        self.assertIsNone(service.store.get());self.assertEqual(service.usage_totals['total_tokens'],7);service.stop()

    def test_single_analysis_guard_and_latest_pending_frame(self):
        entered=threading.Event();release=threading.Event()
        def analyze(frame):entered.set();release.wait(2);return validate_analysis({'description':'MOCK'},'MOCK'),None
        service,clock,_=harness(analyze=analyze);service.capture_step()
        worker=threading.Thread(target=service.analysis_step);worker.start();self.assertTrue(entered.wait(1))
        for _ in range(5):clock.now+=10;service.capture_step()
        self.assertEqual(service.pending.qsize(),1);self.assertFalse(service.analysis_step())
        self.assertEqual(service.calls,1);release.set();worker.join(1);service.stop()

    def test_stage_clear_is_not_promoted_to_boss_defeat(self):
        raw={'description':'MOCK','event_text_clear':True,'on_screen_text':'STAGE CLEAR','visual_evidence':['STAGE CLEAR']}
        self.assertEqual(validate_analysis(raw|{'event':'stage_clear'},'MOCK')['event'],'stage_clear')
        self.assertEqual(validate_analysis(raw|{'event':'boss_defeated'},'MOCK')['event'],'none')
        self.assertEqual(validate_analysis(raw|{'event':'stage_clear','event_text_clear':False},'MOCK')['event'],'none')

    def test_invalid_json_keeps_available_api_usage(self):
        client=MagicMock();client.chat.completions.create.return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='not json'),finish_reason='stop')],usage={'total_tokens':17})
        with self.assertRaises(VisionAnalysisError) as caught:
            OpenAIVision(VisionConfig(),client).analyze(SimpleNamespace(jpeg=b'jpeg'))
        self.assertEqual(caught.exception.usage['total_tokens'],17)

    def test_two_hour_production_scheduler_simulation(self):
        report=run_simulation()
        self.assertGreater(report['status']['calls_used'],600)
        self.assertEqual(report['max_parallel_analyses'],1);self.assertEqual(report['max_pending_images'],1)
        self.assertGreater(report['pause_or_off_ticks_without_requests'],400)
        self.assertTrue(report['observation_expired_after_ttl']);self.assertEqual(report['actual_external_api_calls'],0)


class SessionMemoryTests(TestCase):
    def visual(self,sequence=1,kind='stage_clear',confirmed=True):
        return {'type':kind,'confirmed':confirmed,'basis':'explicit_on_screen_text','evidence':['STAGE CLEAR'],
                'captured_at':'2026-11-27T00:00:00+09:00','observation_id':sequence}

    def test_only_confirmed_visual_events_are_kept_and_duplicates_are_ignored(self):
        memory=SessionMemory();self.assertFalse(memory.remember_visual(self.visual(confirmed=False)))
        self.assertTrue(memory.remember_visual(self.visual()));self.assertFalse(memory.remember_visual(self.visual()))
        self.assertEqual(len(memory.snapshot()['events']),1)
        self.assertFalse(memory.remember_visual(self.visual(2,'enemy_increase_possible')))

    def test_personal_reports_stay_reports_and_do_not_become_game_events(self):
        memory=SessionMemory();memory.remember_human('ボスを倒した！',event_id='h1')
        event=memory.snapshot()['events'][0]
        self.assertEqual(event['source_kind'],'player_report');self.assertEqual(event['text'],'ボスを倒した！')
        self.assertNotIn('confirmed',event)

    def test_record_count_byte_and_prompt_limits_under_thousand_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'memory.json';memory=SessionMemory({'max_events':24,'max_bytes':6000,'context_events':5,'context_bytes':2000},path=path)
            memory.remember_visual(self.visual())
            for i in range(1000):memory.remember_human('ステージの進捗申告'+str(i)+'。'+'説明'*200,event_id=str(i))
            snapshot=memory.snapshot()
            self.assertLessEqual(len(snapshot['events']),24);self.assertLessEqual(path.stat().st_size,6000)
            self.assertLessEqual(SessionMemory._size(memory.context()),2000)
            self.assertTrue(any(e['type']=='stage_clear' for e in snapshot['events']))
            self.assertGreater(snapshot['dropped_records'],0)

    def test_no_content_logging_keeps_reports_only_in_ram(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            store=main.SessionStore(demo=True);store.content_logging=False
            store.log('host','private-report-only-in-ram')
            self.assertIn('private-report-only-in-ram',json.dumps(store.session_memory.context()))
            self.assertFalse(store.session_memory.path.exists())
            self.assertNotIn('private-report-only-in-ram',store.path.read_text('utf-8'))

    def test_ai_banter_is_not_automatically_durable_memory(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            store=main.SessionStore(demo=True);store.log('host_a','ボス撃破や！')
            self.assertIsNone(store.session_memory.context())

    def test_expired_observation_does_not_remove_reference_or_refire_event(self):
        memory=SessionMemory();memory.remember_visual(self.visual())
        memory.remember_human('Playerの申告：ボスを倒した。',event_id='h1')
        messages=director.build_messages('host_a','人格','共通設定','過去要約',[],'振り返り',None,14,main.format_history,
                                         session_memory=memory.context())
        text=messages[1]['content']
        self.assertIn('visual_confirmed',text);self.assertIn('player_report',text)
        self.assertIn('2026-11-27T00:00:00',text);self.assertIn('現在の画面ではない',text)
        self.assertIsNone(director.prepare_decision([],None)['selected'])

    def test_console_pause_resume_calls_vision_without_resetting_off_intent(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            controls=main.Controls('話題',main.SessionStore(demo=True));controls.vision=MagicMock()
            for command in ('p','r','q'):controls.pending.put(command)
            controls.consume([])
            self.assertEqual([call.args[0] for call in controls.vision.set_paused.call_args_list],[True,False,True])

    def test_both_real_reply_paths_receive_old_evidence_without_current_event(self):
        memory=SessionMemory();memory.remember_visual(self.visual())
        memory.remember_human('ボスを倒したという本人の報告。',event_id='h1')
        agent=main.OpenAIDuo.__new__(main.OpenAIDuo)
        agent.model='mock';agent.max_tokens=180;agent.history_lines=14
        agent.personas={'host_a':'軍事担当の人格','host_b':'技術担当の人格'}
        agent.director_prompt=director.SYSTEM_PROMPT;agent.shared_memory='共通';agent.recap=''
        agent.client=MagicMock();agent.session_memory=memory
        agent.client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content='前の記録も参考に、相棒と話を続けるで。'))])
        for speaker in ('host_a','host_b'):
            prepared=main.generate_turn(agent,speaker,[],'振り返り',None)
            messages=agent.client.chat.completions.create.call_args.kwargs['messages']
            self.assertIn('visual_confirmed',messages[1]['content']);self.assertIn('player_report',messages[1]['content'])
            self.assertIsNone(prepared.observation_id)
            self.assertIsNone(json.loads(prepared.director_json)['selected'])

    def test_empty_session_memory_leaves_previous_prompt_unchanged(self):
        kwargs=dict(speaker='host_a',persona='人格',shared_memory='設定',recap='',history=[],topic='雑談',
                    observation=None,history_lines=14,format_history=main.format_history)
        self.assertEqual(director.build_messages(**kwargs),director.build_messages(**kwargs,session_memory=SessionMemory().context()))

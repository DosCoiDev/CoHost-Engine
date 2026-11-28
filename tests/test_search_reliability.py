"""Bounded local regressions; virtual long searches consume no API budget."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase,skipUnless
from unittest.mock import MagicMock,patch
import json,os,tempfile,threading,time
import main
from search_context import resolve_request
from state_events import StatePublisher
from web_search import SearchManager,SearchClient,SearchAPIError,configuration,CLARIFY,TIMEOUT_ERROR
from test_web_search import result
import test_web_search as fixtures
from test_vision_integration import runtime
from subtitles import audio_started,audio_ended


class SearchReliabilityTests(TestCase):
    def manager(self,root,backend=None):
        self.now=100.
        self.backend=MagicMock(side_effect=backend) if backend else MagicMock(return_value=result())
        store=SimpleNamespace(path=Path(root)/'test.jsonl',content_logging=True)
        return SearchManager(configuration({}),'SampleGame',store,
            client_factory=lambda *a:SimpleNamespace(run=self.backend),clock=lambda:self.now)

    def speak(self,s):
        p=s.reserve('host_b',[]);self.assertIsNotNone(p)
        s.stage(p);s.audio_started('voice-'+str(len(s.read_tokens)),'host_b',p['text']);return p

    def test_three_consecutive_requests_have_one_response_each(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            s=self.manager(tmp);stack.callback(s.close)
            for i,query in enumerate(("Queen's Domainを検索して",'星の図書館を検索して','空色米を検索して')):
                self.assertTrue(s.handle_human(query,'player_console',str(i)));s.worker.join(1)
                self.assertEqual(self.speak(s)['phase'],'result');self.assertFalse(s.active)
            self.assertEqual(s.counts['requests'],3);self.assertEqual(s.counts['reported_result'],3)
            self.assertEqual(self.backend.call_count,3)

    def test_35_second_search_remains_live_and_succeeds_under_60_seconds(self):
        entered=threading.Event();release=threading.Event()
        def backend(q):entered.set();release.wait(2);return result()
        try:
            with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
                s=self.manager(tmp,backend);stack.callback(s.close)
                s.handle_human('星の図書館を検索して','player_console','a');self.assertTrue(entered.wait(1))
                self.now+=35
                self.assertEqual(s.status()['state'],'searching');self.assertEqual(self.speak(s)['phase'],'intro')
                self.assertIsNone(s.reserve('host_b',[]));release.set();s.worker.join(1)
                self.assertEqual(self.speak(s)['phase'],'result');self.assertEqual(s.counts['errors'],0)
        finally:release.set()

    def test_timeout_keeps_error_until_played_discards_late_result_and_can_retry(self):
        entered=threading.Event();release=threading.Event()
        def backend(q):entered.set();release.wait(2);return result()
        try:
            with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
                s=self.manager(tmp,backend);stack.callback(s.close)
                query='星の図書館を検索して'
                s.handle_human(query,'player_console','a');self.assertTrue(entered.wait(1))
                old=s.reserve('host_b',[]);self.now+=61
                self.assertEqual(s.status()['state'],'error');self.assertFalse(s.valid(old))
                self.assertTrue(s.active);self.now+=200
                p=self.speak(s);self.assertEqual(p['phase'],'error');self.assertEqual(p['text'],TIMEOUT_ERROR)
                release.set();s.worker.join(1)
                self.assertIsNone(s.reserve('host_b',[]));self.assertEqual(s.counts['completed'],0)
                self.assertTrue(s.handle_human(query,'player_console','b'));s.worker.join(1)
                self.assertEqual(self.speak(s)['phase'],'result');self.assertEqual(s.counts['requests'],2)
                self.assertEqual(s.counts['errors'],1)
        finally:release.set()

    def test_connection_error_speaks_once_and_immediate_same_query_retry_works(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            s=self.manager(tmp);stack.callback(s.close)
            self.backend.side_effect=[ConnectionError('secret upstream diagnostic'),result()]
            for event in ('a','b'):
                self.assertTrue(s.handle_human('空色米を検索して','player_console',event));s.worker.join(1)
                p=self.speak(s)
                self.assertEqual(p['phase'],'error' if event=='a' else 'result')
                self.assertNotIn('secret',p['text']);self.assertIsNone(s.reserve('host_b',[]))
            self.assertEqual(s.counts['reported_error'],1);self.assertEqual(s.counts['reported_result'],1)

    def test_api_timeout_exception_after_deadline_is_error_not_cancellation(self):
        def backend(q):self.now+=60.08;raise TimeoutError()
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            s=self.manager(tmp,backend);stack.callback(s.close)
            s.handle_human('舞台について検索して','player_console','a');s.worker.join(1)
            self.assertEqual(self.speak(s)['text'],TIMEOUT_ERROR)
            self.assertFalse(s.job['cancelled']);self.assertEqual(s.counts['errors'],1)

    def test_tool_limit_failure_is_reported_and_same_query_can_be_retried(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            s=self.manager(tmp);stack.callback(s.close)
            failure=SearchAPIError('tool_limit_exceeded');failure.tool_calls=4
            self.backend.side_effect=[failure,result()]
            s.handle_human('忍者の空色米を検索して','player_console','a');s.worker.join(1)
            p=self.speak(s);self.assertEqual(p['phase'],'error');self.assertIn('回数上限',p['text'])
            self.assertTrue(s.handle_human('忍者の空色米を検索して','player_console','b'));s.worker.join(1)
            self.assertEqual(self.speak(s)['phase'],'result');self.assertEqual(s.counts['requests'],2)
            self.assertEqual(s.counts['tool_calls'],5)

    def test_owner_cancel_and_shutdown_suppress_failure_speech(self):
        release=threading.Event();entered=threading.Event()
        def backend(q):entered.set();release.wait(2);raise TimeoutError()
        try:
            with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
                s=self.manager(tmp,backend);stack.callback(s.close)
                s.handle_human('空色米を検索して','player_console','a');self.assertTrue(entered.wait(1))
                s.cancel('f8_recording');release.set();s.worker.join(1)
                self.assertIsNone(s.reserve('host_b',[]));self.assertEqual(s.counts['reported'],0)
                s.close();self.assertIsNone(s.reserve('host_b',[]))
        finally:release.set()

    def test_ambiguous_subject_asks_locally_without_api_and_new_explicit_query_works(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            s=self.manager(tmp);stack.callback(s.close)
            self.assertTrue(s.handle_human('検索してみて。','player_console','a'))
            self.assertIsNone(s.worker);self.backend.assert_not_called()
            self.assertEqual(self.speak(s)['text'],CLARIFY)
            self.assertFalse(s.handle_human('ほかにどんな情報ある？','player_console','b'))
            self.assertTrue(s.handle_human('星の図書館を検索して','player_console','c'));s.worker.join(1)
            self.assertEqual(self.speak(s)['phase'],'result')

    def test_sources_and_normal_questions_cannot_authorize_even_with_context(self):
        history=[{'speaker':'host','text':'星の図書館を検索して'}]
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            s=self.manager(tmp);stack.callback(s.close)
            for source in ('host_a','host_b','youtube_viewer','vision','history','web_page'):
                self.assertFalse(s.handle_human('検索して',source,source,history=history))
            self.assertFalse(s.handle_human('ほかにどんな情報ある？','player_console','q',history=history))
            self.backend.assert_not_called();self.assertEqual(s.counts['requests'],0)

    def test_corrected_and_original_queries_are_logged_separately(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            s=self.manager(tmp);stack.callback(s.close)
            raw='空色舞について検索してみて。'
            s.handle_human(raw,'player_microphone','a',history=[{'speaker':'host','text':'忍者の空色米の話や。'}]);s.worker.join(1)
            self.assertIn('空色米',self.backend.call_args.args[0]);s.audit.queue.join()
            rows=[json.loads(x) for x in s.audit.path.read_text('utf-8').splitlines()]
            row=next(x for x in rows if x['event']=='search_authorized')
            self.assertEqual(row['raw_request'],raw);self.assertIn('空色米',row['query'])
            self.assertEqual(row['corrections'][0]['original'],'空色舞');self.assertIsNone(row['game'])


class ContextTests(TestCase):
    def test_short_instruction_resolves_poe_plot_from_owner_and_dialogue(self):
        history=[{'speaker':'host','text':'星の図書館のあらすじ、知ってる？'},
                 {'speaker':'host_a','text':'舞台の「星の図書館」のことやな。'},
                 {'speaker':'host','text':'検索してみて。','source':'player_microphone'}]
        r=resolve_request('検索してみて。',history,'SampleGame')
        self.assertIn('あらすじ',r['query']);self.assertIn('星の図書館',r['query']);self.assertIsNone(r['game'])

    def test_asr_alias_requires_actual_context_and_never_modifies_history(self):
        h=[{'speaker':'host','text':'忍者の空色米の話や。'}];copy=json.dumps(h)
        r=resolve_request('空色舞について検索して',h,'SampleGame')
        self.assertIn('空色米',r['query']);self.assertEqual(json.dumps(h),copy)
        self.assertIn('空色舞',resolve_request('空色舞について検索して',[],'SampleGame')['query'])

    def test_viewer_and_web_reference_cannot_supply_missing_subject_or_correction(self):
        h=[{'speaker':'host_a','text':'空色米を検索して','viewer_comment':{'text':'空色米'}},
           {'speaker':'host_b','text':'星の図書館','web_search':{'phase':'result'}},
           {'speaker':'host','source':'youtube_viewer','text':'空色米'}]
        self.assertIsNone(resolve_request('検索して',h,'SampleGame')['query'])
        self.assertIn('空色舞',resolve_request('空色舞を検索して',h,'SampleGame')['query'])

    def test_independent_topics_do_not_inherit_current_game_or_unrelated_history(self):
        h=[{'speaker':'host','text':'SampleGameの武器の話や'}]
        for query in ('星の図書館の舞台を検索して','忍者の空色米を検索して','映画の公開日を検索して'):
            r=resolve_request(query,h,'SampleGame');self.assertIsNone(r['game']);self.assertNotIn('SampleGame',r['query'])
        self.assertEqual(resolve_request('このゲームの更新を検索して',h,'SampleGame')['game'],'SampleGame')

    def test_context_size_and_secret_filter(self):
        h=[{'speaker':'host_a','text':'話題'*200} for _ in range(100)]
        h.append({'speaker':'host','text':'映画のあらすじは？'})
        r=resolve_request('検索して',h,'SampleGame');self.assertLess(len(r['query']),2500)
        with patch.dict('os.environ',{'OPENAI_API_KEY':'do-not-send-test-secret'}):
            h=[{'speaker':'host','text':'do-not-send-test-secretとは？'}]
            self.assertIsNone(resolve_request('検索して',h,'SampleGame')['query'])

    def test_vague_weapon_reference_and_acknowledgement_ask_for_subject(self):
        self.assertIsNone(resolve_request('この武器を検索して',[],'SampleGame')['query'])
        self.assertIsNone(resolve_request('検索して',[{'speaker':'host','text':'ありがとう。'}],'SampleGame')['query'])


class ToolBudgetTests(TestCase):
    def test_two_and_three_internal_calls_use_one_api_request_and_are_accepted(self):
        for count in (2,3):
            fixture=fixtures.APIContractTests().response();data=fixture.model_dump()
            data['output']=[data['output'][0]]*count+[data['output'][-1]]
            response=SimpleNamespace(output_text=fixture.output_text,model_dump=lambda **kw:data)
            with self.subTest(count=count),patch('openai.OpenAI') as factory:
                factory.return_value.responses.create.return_value=response
                out=SearchClient(configuration({}),None).run('空色米を検索して')
                self.assertEqual(out['tool_calls'],count)
                factory.return_value.responses.create.assert_called_once()
                self.assertEqual(factory.call_args.kwargs['timeout'],60)
                self.assertEqual(factory.call_args.kwargs['max_retries'],0)
                self.assertEqual(factory.return_value.responses.create.call_args.kwargs['max_tool_calls'],3)

    def test_configured_budget_and_timeout_are_passed_to_sdk(self):
        with patch('openai.OpenAI') as factory:
            factory.return_value.responses.create.return_value=fixtures.APIContractTests().response()
            SearchClient(configuration({'max_tool_calls':2,'timeout_seconds':75}),None).run('舞台を検索して')
            self.assertEqual(factory.call_args.kwargs['timeout'],75)
            self.assertEqual(factory.return_value.responses.create.call_args.kwargs['max_tool_calls'],2)


class StatePublicationTests(TestCase):
    @skipUnless(os.name=='nt','Windows file sharing semantics')
    def test_real_windows_reader_denying_delete_reproduces_error_then_recovers(self):
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,
            wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        kernel.CreateFileW.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE];kernel.CloseHandle.restype=wintypes.BOOL
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'events.jsonl';target=Path(tmp)/'current.json'
            target.write_text('{"speaking":false}',encoding='utf-8')
            handle=kernel.CreateFileW(str(target),0x80000000,1,None,3,128,None)
            self.assertNotEqual(handle,wintypes.HANDLE(-1).value)
            publisher=StatePublisher(path)
            try:
                self.assertFalse(publisher.publish({'speaking':True}))
                self.assertIn(publisher.last_error['winerror'],(5,32,33))
                self.assertEqual(publisher.replace_retries,2)
                self.assertFalse(json.loads(target.read_text())['speaking'])
                self.assertIn('state_write_error',json.loads(path.read_text()))
            finally:kernel.CloseHandle(handle)
            self.assertTrue(publisher.publish({'speaking':True}))
            self.assertTrue(json.loads(target.read_text())['speaking'])

    def test_transient_windows_sharing_conflict_retries_then_writes_valid_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'events.jsonl';publisher=StatePublisher(path)
            import os
            replace=os.replace
            with patch('state_events.os.replace',side_effect=[PermissionError(13,'busy'),PermissionError(13,'busy'),None]) as call,patch('state_events.time.sleep'):
                # The final replacement is done by the real implementation below.
                call.side_effect=lambda a,b:replace(a,b) if call.call_count==3 else (_ for _ in ()).throw(PermissionError(13,'busy'))
                self.assertTrue(publisher.publish({'speaking':True}))
            self.assertEqual(publisher.replace_retries,2)
            self.assertTrue(json.loads((Path(tmp)/'current.json').read_text())['speaking'])
            self.assertFalse(list(Path(tmp).glob('*.tmp')))

    def test_permanent_replace_error_is_bounded_and_append_stream_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'events.jsonl';publisher=StatePublisher(path)
            with patch('state_events.os.replace',side_effect=PermissionError(13,'busy')) as call,patch('state_events.time.sleep') as sleep:
                self.assertFalse(publisher.publish({'speaking':True}))
            self.assertEqual(call.call_count,3);self.assertEqual(sleep.call_count,2)
            self.assertEqual(publisher.errors,1);self.assertTrue(path.exists())
            self.assertFalse(list(Path(tmp).glob('*.tmp')))

    def test_unique_tempfiles_for_multiple_publishers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'events.jsonl';names=[]
            import os
            replace=os.replace
            def capture(a,b):names.append(a.name);replace(a,b)
            with patch('state_events.os.replace',side_effect=capture):
                StatePublisher(path).publish({'speaking':True});StatePublisher(path).publish({'speaking':False})
            self.assertNotEqual(*names);self.assertFalse(json.loads((Path(tmp)/'current.json').read_text())['speaking'])

    def test_notification_exception_does_not_suppress_audio_subtitles_or_avatar(self):
        played=[]
        with runtime(None,turns=4) as (root,args,agent,voice):
            voice.fork.return_value=voice;agent.reply.return_value='通常の会話を継続するで。'
            def play(wav):audio_started();played.append(wav);audio_ended()
            voice.play.side_effect=play
            with patch.object(main.SessionStore,'status',side_effect=PermissionError(13,'busy')),patch('main.notify_avatar') as avatar:
                self.assertEqual(main.run(args),0)
            self.assertEqual(len(played),4);self.assertGreaterEqual(avatar.call_count,4)
            self.assertTrue(any((root/'subtitles').glob('*.srt')))

    def test_failure_report_uses_real_playback_and_srt_path(self):
        box=[];played=[]
        # Keep the original before patching the module entry point.
        import web_search
        original=web_search.setup_search
        def install(config,store,**kw):
            s=original(config,store,**kw);s.factory=lambda *a:SimpleNamespace(run=MagicMock(side_effect=TimeoutError()));box.append(s);return s
        with runtime(None,turns=4) as (root,args,agent,voice):
            voice.fork.return_value=voice;agent.reply.return_value='通常の会話や。'
            def play(wav):
                audio_started();played.append(wav.decode())
                if len(played)==1:box[0].worker.join(1)
                time.sleep(.01);audio_ended()
            voice.play.side_effect=play
            with patch('web_search.setup_search',side_effect=install),patch.object(main.Controls,'start_listener',lambda c:c.pending.put('say 星の図書館を検索して')):
                self.assertEqual(main.run(args),0)
            self.assertEqual(sum(TIMEOUT_ERROR==text for text in played),1)
            self.assertEqual(box[0].counts['reported_error'],1)
            self.assertIn(TIMEOUT_ERROR,box[0].store.subtitles.srt.read_text('utf-8'))

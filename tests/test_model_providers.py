from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
from concurrent.futures import CancelledError
import io,json,os,sys,tempfile,threading,time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import main
from model_providers import (SpeakerRouter,ProviderMetrics,PlaybackObserver,ProviderRequestError,
    ProviderConfigurationError,plans_from_config,anthropic_messages,required_keys)
from provider_report import summarize,stats


def config():
    terra=dict(provider='openai',model='gpt-6.1-terra',max_tokens=180,reasoning_effort='none')
    return dict(model='gpt-6.1-terra',max_output_tokens=180,reasoning_effort='none',
        speaker_models=dict(enabled=True,host_a=dict(provider='anthropic',model='claude-sonnet-5-5',
            max_tokens=300,thinking={'type':'between_tools'},output_config={'effort':'low'},
            timeout_seconds=8.,fallback=terra|dict(timeout_seconds=12.,sdk_max_retries=0)),host_b=terra))


def clients():
    a,o=MagicMock(),MagicMock()
    a.with_options.return_value=a;o.with_options.return_value=o
    a.messages.create.return_value=SimpleNamespace(content=[SimpleNamespace(type='thinking',thinking='内部推論'),
        SimpleNamespace(type='text',text='退路を確保するのだ！')],stop_reason='end_turn',
        usage=SimpleNamespace(model_dump=lambda:dict(input_tokens=123,output_tokens=20,cache_read_input_tokens=50)))
    o.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content='操作の再現性も大事やな。'),finish_reason='stop')],
        usage=dict(prompt_tokens=100,completion_tokens=15,total_tokens=115))
    return a,o


def metrics():
    m=MagicMock();m.rows=[]
    m.record.side_effect=lambda event,**values:m.rows.append(dict(event=event,**values))
    return m


def api_error(status=None,kind=None):
    import anthropic,httpx2
    request=httpx2.Request('POST','https://api.anthropic.com/v1/messages')
    if kind=='timeout':return anthropic.APITimeoutError(request=request)
    if kind=='network':return anthropic.APIConnectionError(request=request)
    cls={400:anthropic.BadRequestError,401:anthropic.AuthenticationError,
         403:anthropic.PermissionDeniedError,404:anthropic.NotFoundError,
         422:anthropic.UnprocessableEntityError,429:anthropic.RateLimitError}.get(status,anthropic.InternalServerError)
    response=httpx2.Response(status,request=request,json={'error':{'message':'test error'}})
    return cls('test error',response=response,body={'error':'test'})


class SpeakerRoutingTests(TestCase):
    def make(self):
        a,o=clients();m=metrics();r=SpeakerRouter(plans_from_config(config()),o,m,anthropic_client=a)
        return r,a,o,m

    def test_sonnet_exact_parameters_and_text_blocks_only(self):
        r,a,o,m=self.make();messages=[{'role':'system','content':'HOST_Aの人格'},{'role':'user','content':'Host B: 相方の発言'}]
        self.assertEqual(r.complete('host_a',messages),'退路を確保するのだ！')
        request=a.messages.create.call_args.kwargs
        self.assertEqual(request,dict(model='claude-sonnet-5-5',system='HOST_Aの人格',messages=messages[1:],
            max_tokens=300,thinking={'type':'between_tools'},output_config={'effort':'low'}))
        o.chat.completions.create.assert_not_called();a.with_options.assert_called_with(timeout=8.,max_retries=0)
        result=next(row for row in m.rows if row['event']=='request_result')
        self.assertEqual(result['usage']['input_tokens'],123);self.assertEqual(result['usage']['cache_read_input_tokens'],50)
        self.assertIsNone(result['ttft_seconds']);self.assertFalse(result['streaming'])

    def test_host_b_keeps_terra_and_does_not_call_anthropic(self):
        r,a,o,m=self.make();r.complete('host_b',[{'role':'user','content':'雑談'}])
        kwargs=o.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs['model'],'gpt-6.1-terra');self.assertEqual(kwargs['reasoning_effort'],'none')
        self.assertEqual(kwargs['max_completion_tokens'],180)
        self.assertNotIn('thinking',kwargs);self.assertNotIn('temperature',kwargs)
        a.messages.create.assert_not_called()

    def test_transient_failures_fallback_once_with_same_prompt(self):
        for error in [api_error(status=s) for s in (408,429,500,503,529)]+[api_error(kind='timeout'),api_error(kind='network')]:
            with self.subTest(error=type(error).__name__,status=getattr(error,'status_code',None)):
                r,a,o,m=self.make();a.messages.create.side_effect=error
                prompt=[{'role':'system','content':'同じ人格'},{'role':'user','content':'同じ履歴'}]
                self.assertEqual(r.complete('host_a',prompt),'操作の再現性も大事やな。')
                a.messages.create.assert_called_once();o.chat.completions.create.assert_called_once()
                self.assertEqual(o.chat.completions.create.call_args.kwargs['messages'],prompt)
                self.assertEqual(sum(row['event']=='fallback' for row in m.rows),1)
                self.assertEqual(r.local.last_result['provider'],'openai')

    def test_nontransient_4xx_and_local_errors_are_visible_and_not_hidden(self):
        for error in [api_error(status=s) for s in (400,401,403,404,422)]+[TypeError('bad parameter')]:
            with self.subTest(error=type(error).__name__):
                r,a,o,m=self.make();a.messages.create.side_effect=error
                with self.assertRaises(ProviderRequestError):r.complete('host_a',[{'role':'user','content':'test'}])
                o.chat.completions.create.assert_not_called()
                self.assertFalse(any(row['event']=='fallback' for row in m.rows))

    def test_fallback_failure_is_bounded_and_does_not_recurse(self):
        r,a,o,m=self.make();a.messages.create.side_effect=api_error(status=429)
        o.chat.completions.create.side_effect=RuntimeError('OpenAI failed')
        with self.assertRaises(ProviderRequestError):r.complete('host_a',[{'role':'user','content':'test'}])
        self.assertEqual(a.messages.create.call_count,1);self.assertEqual(o.chat.completions.create.call_count,1)

    def test_stale_generation_before_request_never_spends_api_call(self):
        r,a,o,m=self.make();r.generation_current=lambda:False
        with self.assertRaises(CancelledError):r.complete('host_a',[])
        a.messages.create.assert_not_called();o.chat.completions.create.assert_not_called()

    def test_late_stale_result_is_logged_but_never_returned(self):
        r,a,o,m=self.make();current=[True]
        response=a.messages.create.return_value
        def finish(**kwargs):current[0]=False;return response
        a.messages.create.side_effect=finish;r.generation_current=lambda:current[0]
        with self.assertRaises(CancelledError):r.complete('host_a',[{'role':'user','content':'test'}])
        self.assertTrue(any(row['event']=='request_result' for row in m.rows))
        o.chat.completions.create.assert_not_called()

    def test_stale_generation_after_failure_does_not_start_fallback(self):
        r,a,o,m=self.make();current=[True]
        def fail(**kwargs):current[0]=False;raise api_error(kind='timeout')
        a.messages.create.side_effect=fail;r.generation_current=lambda:current[0]
        with self.assertRaises(CancelledError):r.complete('host_a',[{'role':'user','content':'test'}])
        o.chat.completions.create.assert_not_called()

    def test_no_text_or_refusal_does_not_speak_thinking_and_no_fallback(self):
        r,a,o,m=self.make();a.messages.create.return_value.content=[dict(type='thinking',thinking='非公開')]
        with self.assertRaises(ProviderRequestError):r.complete('host_a',[{'role':'user','content':'test'}])
        o.chat.completions.create.assert_not_called()

    def test_max_tokens_stop_is_measured_without_automatic_extra_requests(self):
        r,a,o,m=self.make();a.messages.create.return_value.stop_reason='max_tokens'
        r.complete('host_a',[{'role':'user','content':'test'}])
        self.assertTrue(next(row for row in m.rows if row['event']=='request_result')['truncated'])
        self.assertEqual(a.messages.create.call_count,1)

    def test_rollback_and_cli_override_need_no_anthropic_key(self):
        cfg=config();cfg['speaker_models']['enabled']=False
        for plans in (plans_from_config(cfg),plans_from_config(config(),'gpt-6.1-terra')):
            self.assertTrue(all(p['provider']=='openai' and p['model']=='gpt-6.1-terra' for p in plans.values()))
            with patch.dict(os.environ,{'OPENAI_API_KEY':'mock'},clear=True):self.assertEqual(required_keys(plans),[])

    def test_configuration_errors_are_rejected_before_client_call(self):
        changes=[dict(thinking={'type':'disabled'}),dict(output_config={'effort':'max'}),dict(temperature=.5),
                 dict(api_key='not-permitted'),dict(max_tokens=0),dict(max_tokens=True),
                 dict(timeout_seconds=float('nan')),dict(provider='typo')]
        for changeset in changes:
            cfg=config();cfg['speaker_models']['host_a'].update(changeset)
            with self.subTest(changeset=list(changeset)),self.assertRaises(ProviderConfigurationError):plans_from_config(cfg)

    def test_both_speakers_can_independently_choose_provider(self):
        cfg=config();cfg['speaker_models']['host_b']=dict(cfg['speaker_models']['host_a'])
        cfg['speaker_models']['host_a']=dict(provider='openai',model='gpt-6.1-terra',max_tokens=180)
        plans=plans_from_config(cfg)
        self.assertEqual(plans['host_a']['provider'],'openai');self.assertEqual(plans['host_b']['provider'],'anthropic')

    def test_unchanged_director_context_preserves_all_speakers_and_memory(self):
        from test_model_config import make_agent
        agent=make_agent();r,a,o,m=self.make();agent.provider_router=r
        agent.shared_memory='Player。対等な相棒。';agent.recap='過去の申告'
        agent.session_memory=SimpleNamespace(context=lambda:{'source_kind':'player_report','text':'前のステージを終えた'})
        history=[dict(speaker='host_a',text='退路を考えるのだ！'),dict(speaker='host_b',text='技術面も確認しよか。'),dict(speaker='host',text='次は映画の話や')]
        from test_vision_integration import obs
        agent.reply('host_a',history,'自由な雑談',observation=obs(7).context(time.monotonic()))
        sent=a.messages.create.call_args.kwargs
        self.assertIn(main.HOST_A_SYSTEM_PROMPT,sent['system'])
        self.assertIn('Host A: 退路',sent['messages'][0]['content'])
        self.assertIn('Host B: 技術',sent['messages'][0]['content'])
        self.assertIn('Player: 次は映画',sent['messages'][0]['content'])
        self.assertIn('player_report',sent['messages'][0]['content'])
        self.assertIn('"observation_id": 7',sent['messages'][0]['content'])
        self.assertNotIn(main.HOST_B_SYSTEM_PROMPT,sent['system'])

    def test_summary_stays_openai_and_is_measured_separately(self):
        r,a,o,m=self.make()
        r.summary([dict(role='system',content='以前の要約方針'),dict(role='user',content='本人の申告')],
                  'gpt-6.1-terra','none')
        request=o.chat.completions.create.call_args.kwargs
        self.assertEqual(request['max_completion_tokens'],650)
        self.assertEqual(request['reasoning_effort'],'none');a.messages.create.assert_not_called()
        self.assertEqual(next(row for row in m.rows if row['event']=='request_start')['speaker'],'summary')

    def test_general_message_roles_are_preserved_and_system_is_separate(self):
        messages=[dict(role='system',content='system'),dict(role='user',content='Player'),
                  dict(role='assistant',content='HOST_A'),dict(role='user',content='Host B')]
        system,turns=anthropic_messages(messages)
        self.assertEqual(system,'system');self.assertEqual(turns,messages[1:])

    def test_actual_sdk_serialization_uses_in_memory_transport_only(self):
        from provider_smoke import mock_clients
        o,a,requests=mock_clients();r=SpeakerRouter(plans_from_config(config()),o,metrics(),anthropic_client=a)
        try:
            r.complete('host_a',[{'role':'system','content':'persona'},{'role':'user','content':'test'}])
            r.complete('host_b',[{'role':'user','content':'test'}])
            self.assertEqual([provider for provider,body in requests],['anthropic','openai'])
        finally:o.close();a.close()

    def test_close_does_not_block_on_pending_request_or_start_fallback(self):
        r,a,o,m=self.make();entered=threading.Event();release=threading.Event();result=[]
        response=a.messages.create.return_value
        def pending(**kwargs):entered.set();release.wait(2);return response
        a.messages.create.side_effect=pending
        def request():
            try:r.complete('host_a',[{'role':'user','content':'test'}])
            except CancelledError:result.append('cancelled')
        worker=threading.Thread(target=request);worker.start();self.assertTrue(entered.wait(1))
        try:
            r.close();m.close.assert_not_called()
            with self.assertRaises(CancelledError):r.complete('host_b',[])
        finally:release.set();worker.join(2)
        self.assertEqual(result,['cancelled']);m.close.assert_called_once()
        o.chat.completions.create.assert_not_called()


class IntegrationAndMetricsTests(TestCase):
    def test_twenty_four_turn_pipeline_prefetches_without_repeating_tts_and_keeps_subtitles(self):
        from test_vision_integration import runtime
        from test_model_config import make_agent
        from subtitles import audio_started,audio_ended
        agent=make_agent()
        with runtime(None,turns=24) as (root,args,unused,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg.update(config());cfg['subtitles']={'enabled':True,'live_enabled':False}
            (root/'config.json').write_text(json.dumps(cfg),'utf-8')
            a,o=clients();agent.client=o
            ready=threading.Event();played=[]
            def synth(speaker,text):
                if speaker=='host_b':ready.set()
                return b'precomputed audio'
            def play(data):
                audio_started()
                if not played:self.assertTrue(ready.wait(2),'Next TTS did not prefetch during playback')
                time.sleep(.001);played.append(data);audio_ended()
            voice.synthesize.side_effect=synth;voice.play.side_effect=play
            with patch('main.OpenAIDuo',return_value=agent),patch('anthropic.Anthropic',return_value=a),patch.dict(os.environ,{'ANTHROPIC_API_KEY':'mock'}):
                self.assertEqual(main.run(args),0)
            self.assertEqual(a.messages.create.call_count,12);self.assertEqual(o.chat.completions.create.call_count,12)
            self.assertEqual(voice.synthesize.call_count,24);self.assertEqual(len(played),24)
            log=next((root/'logs').glob('*_providers.jsonl'));summary=summarize([log])
            self.assertEqual(summary['audio_starts'],24);self.assertEqual(summary['audio_ends'],24)
            self.assertEqual(len(summary['models']),2)
            subtitle=next((root/'subtitles').glob('*.srt')).read_text('utf-8')
            self.assertIn('Host A',subtitle);self.assertIn('Host B',subtitle)

    def test_missing_anthropic_key_fails_before_audio_or_openai_call(self):
        from test_vision_integration import runtime
        with runtime(None,turns=1) as (root,args,agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg.update(config())
            (root/'config.json').write_text(json.dumps(cfg),'utf-8')
            with patch.dict(os.environ,{'OPENAI_API_KEY':'mock'},clear=True),patch('main.OpenAIDuo') as factory:
                self.assertEqual(main.run(args),2);factory.assert_not_called();voice.play.assert_not_called()

    def test_api_keys_are_redacted_and_not_written_in_error_telemetry(self):
        a,o=clients();m=metrics();r=SpeakerRouter(plans_from_config(config()),o,m,anthropic_client=a)
        secret='unusual-private-key-value'
        with patch.dict(os.environ,{'ANTHROPIC_API_KEY':secret}):
            self.assertNotIn(secret,main.safe_error(Exception(secret)))
            a.messages.create.side_effect=RuntimeError(secret)
            with self.assertRaises(ProviderRequestError) as raised:r.complete('host_a',[{'role':'user','content':'private prompt'}])
            self.assertNotIn(secret,str(raised.exception));self.assertNotIn(secret,json.dumps(m.rows))
            self.assertNotIn('private prompt',json.dumps(m.rows))

    def test_audio_observer_failure_does_not_stop_subtitles_or_measurement(self):
        m=metrics();captions=MagicMock();captions.start.side_effect=RuntimeError('display failed')
        observer=PlaybackObserver(captions,m)
        observer.start('uid','host_a','本文');observer.end('uid')
        observer.start('uid2','host_b','返事');observer.end('uid2')
        self.assertEqual([r['event'] for r in m.rows],['audio_start','audio_end','audio_start','audio_end'])
        self.assertGreaterEqual(m.rows[2]['gap_seconds'],0);self.assertFalse(observer.active)
        captions.end.assert_called()

    def test_statistics_include_median_p95_usage_errors_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            a,o=clients();m=ProviderMetrics(Path(tmp)/'metrics.jsonl')
            r=SpeakerRouter(plans_from_config(config()),o,m,anthropic_client=a)
            a.messages.create.side_effect=api_error(status=429)
            r.complete('host_a',[{'role':'user','content':'test'}]);r.close()
            report=summarize([m.path])
            self.assertEqual(report['fallbacks'],1)
            self.assertEqual(sum(x['logical_requests'] for x in report['models']),2)
            self.assertEqual(report['models'][1]['usage']['prompt_tokens'],100)
            self.assertEqual(stats(list(range(1,101))),dict(count=100,median=50.5,p95=95))

    def test_metrics_disk_failure_is_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            m=ProviderMetrics(Path(tmp)/'bad.jsonl')
            with patch('pathlib.Path.open',side_effect=OSError('disk full')):
                m.record('request_start',provider='anthropic',model='test');m.queue.join()
            self.assertEqual(m.errors,1);m.close()

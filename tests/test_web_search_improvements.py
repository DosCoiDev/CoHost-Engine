"""Synthetic Sample Arena reply and async scheduling regressions; no live API."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import json,tempfile,threading,time
import main,director
from web_search import SearchManager,SearchClient,configuration,spoken,speech_sentences,setup_search,INTRO
from test_web_search import result
from test_vision_integration import runtime
from subtitles import audio_started,audio_ended

SAMPLE_ARENA=('架空テスト資料: v0.9で練習モードが追加されます。'
    '([example.com](https://example.com/sample)) '
    'MeadowとWorkshopはウェーブ制で、Workshopは5ウェーブごとに特殊ウェーブが来るという設定です。'
    '([example.org](https://example.org/sample))')


class SpeechTests(TestCase):
    def test_synthetic_answer_keeps_all_three_points(self):
        text=spoken(SAMPLE_ARENA,180,3)
        for fact in ('v0.9','Meadow','Workshop','ウェーブ制','5ウェーブごと','特殊ウェーブ'):
            self.assertIn(fact,text)
        for syntax in ('https','example.com','example.org','()','[]'):self.assertNotIn(syntax,text)
        self.assertEqual(len(speech_sentences(text)),2);self.assertLessEqual(len(text),180)

    def test_three_complete_sentences_are_not_stopped_at_half_budget(self):
        text='公式更新でモードが追加されたとの設定です。Meadowはウェーブ制や。Workshopは5ウェーブごとに特殊ウェーブがあるで。'
        self.assertEqual(spoken(text,100,3),text.replace('。','。 ').strip())

    def test_over_budget_drops_only_whole_sentences(self):
        text='最初の答えはこれや。'+'非常に長い条件'*20+'。最後の補足や。'
        self.assertEqual(spoken(text,40,3),'最初の答えはこれや。')

    def test_linked_names_and_versions_are_preserved(self):
        text='[Meadow](https://example.com/wiki/Meadow_(map))はウェーブ制や。[Workshop](https://example.com/a)は5ウェーブごとや。'
        out=spoken(text,180)
        self.assertIn('Meadowは',out);self.assertIn('Workshopは5ウェーブ',out);self.assertNotIn('https',out)
        self.assertEqual(len(speech_sentences('v0.9で追加されたとの設定です。次の情報や。')),2)

    def test_short_answer_stays_short_and_citation_tokens_are_removed(self):
        self.assertEqual(spoken('不明や。citeturn0search0',180),'不明や。')

    def test_quote_punctuation_does_not_cut_in_the_middle(self):
        out=spoken('名称は「Dead?」や。次は確認できてへん。',180)
        self.assertIn('「Dead?」や。',out);self.assertEqual(len(speech_sentences(out)),2)


class SchedulingTests(TestCase):
    def make(self,root,backend):
        store=SimpleNamespace(path=Path(root)/'test.jsonl',content_logging=True)
        return SearchManager(configuration({}),'SAMPLE_ARENA',store,client_factory=lambda *a:SimpleNamespace(run=backend))

    def test_fast_result_skips_intro_and_records_dispatch_latency(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            backend=MagicMock(return_value=result());s=self.make(tmp,backend);stack.callback(s.close)
            s.handle_human('SAMPLE_ARENAを検索して','player_console','id');s.worker.join(1)
            p=s.reserve('host_b',[]);self.assertEqual(p['phase'],'result')
            s.stage(p);s.audio_started('result','host_b',p['text'])
            self.assertIsNone(s.reserve('host_b',[]));self.assertEqual(s.counts['requests'],1)
            s.audit.queue.join();rows=[json.loads(x) for x in s.audit.path.read_text('utf-8').splitlines()]
            event=next(x for x in rows if x['event']=='search_api_start')
            self.assertLess(event['authorization_to_api_seconds'],.5)
            self.assertFalse(any(x.get('phase')=='intro' for x in rows if x['event']=='search_speech_start'))

    def test_result_while_intro_prepares_invalidates_old_intro(self):
        entered=threading.Event();release=threading.Event()
        def backend(q):entered.set();release.wait(2);return result()
        try:
            with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
                s=self.make(tmp,backend);stack.callback(s.close)
                s.handle_human('SAMPLE_ARENAを検索して','player_microphone','id');self.assertTrue(entered.wait(1))
                intro=s.reserve('host_b',[]);self.assertEqual(intro['phase'],'intro')
                release.set();s.worker.join(1)
                self.assertFalse(s.valid(intro));p=s.reserve('host_b',[]);self.assertEqual(p['phase'],'result')
                self.assertEqual(s.counts['requests'],1)
        finally:release.set()

    def test_fast_result_uses_existing_audio_and_subtitle_path_once(self):
        box=[];played=[];backend=MagicMock(return_value=result(spoken(SAMPLE_ARENA,180)))
        def setup(cfg,store,**kw):
            s=setup_search(cfg,store,**kw);s.factory=lambda *a:SimpleNamespace(run=backend);box.append(s);return s
        def listen(controls):
            controls.pending.put('say SAMPLE_ARENAを検索して')
        with runtime(None,turns=4) as (root,args,agent,voice):
            voice.fork.return_value=voice;agent.reply.return_value='相方の話を聞いて返すで。'
            def play(wav):
                audio_started();played.append(wav.decode())
                if len(played)==1:box[0].worker.join(1)
                time.sleep(.01);audio_ended()
            voice.play.side_effect=play
            with patch('web_search.setup_search',side_effect=setup),patch.object(main.Controls,'start_listener',listen):self.assertEqual(main.run(args),0)
            self.assertEqual(len(played),4);self.assertNotIn(INTRO,played)
            self.assertEqual(sum('5ウェーブ' in s for s in played),1)
            self.assertEqual(backend.call_count,1);self.assertEqual(box[0].counts['reported'],1)
            self.assertIn('5ウェーブ',box[0].store.subtitles.srt.read_text('utf-8'))

    def test_result_arriving_during_intro_tts_is_reported_without_stale_intro(self):
        box=[];played=[];release=threading.Event()
        backend=MagicMock(side_effect=lambda q:(release.wait(2),result(spoken(SAMPLE_ARENA,180)))[1])
        def setup(cfg,store,**kw):
            s=setup_search(cfg,store,**kw);s.factory=lambda *a:SimpleNamespace(run=backend);box.append(s);return s
        try:
            with runtime(None,turns=4) as (root,args,agent,voice):
                voice.fork.return_value=voice;agent.reply.return_value='通常の会話や。'
                def synth(speaker,text):
                    if text==INTRO:release.set();box[0].worker.join(1)
                    return text.encode()
                voice.synthesize.side_effect=synth
                def play(wav):audio_started();played.append(wav.decode());time.sleep(.01);audio_ended()
                voice.play.side_effect=play
                with patch('web_search.setup_search',side_effect=setup),patch.object(main.Controls,'start_listener',lambda c:c.pending.put('say SAMPLE_ARENAを検索して')):
                    self.assertEqual(main.run(args),0)
                self.assertNotIn(INTRO,played);self.assertEqual(sum('5ウェーブ' in s for s in played),1)
                self.assertEqual(len(played),4);self.assertEqual(backend.call_count,1)
        finally:
            release.set()
            if box and box[0].worker:box[0].worker.join(1)


class FollowupTests(TestCase):
    def messages(self,speaker,history):
        return director.build_messages(speaker,'人格','設定','記憶',history,'SAMPLE_ARENA',None,14,main.format_history)

    def test_host_a_followup_uses_specific_report_once(self):
        history=[{'speaker':'host_b','text':spoken(SAMPLE_ARENA,180),'web_search':{'phase':'result','search_id':'one'}}]
        messages=self.messages('host_a',history);user=messages[-1]['content']
        self.assertIn('5ウェーブ',user);self.assertIn('具体名・数値・条件',user)
        self.assertIn('定型句に戻さない',user);self.assertIn('補完しない',user)
        history.append({'speaker':'host_a','text':'5ウェーブごとの節目が大事そうやな。'})
        self.assertNotIn('一度だけの返し',self.messages('host_b',history)[-1]['content'])

    def test_unrelated_conversation_does_not_get_search_followup_instruction(self):
        history=[{'speaker':'host_b','text':'普通の会話や。'}]
        self.assertNotIn('一度だけの返し',self.messages('host_a',history)[-1]['content'])

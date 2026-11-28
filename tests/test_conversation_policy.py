from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import sys,json,time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
OpenAIDuoClass=main.OpenAIDuo
from conversation_policy import topic_policy,repetition_hint


def agent():
    a=OpenAIDuoClass.__new__(OpenAIDuoClass);a.client=MagicMock();a.model='mock';a.max_tokens=180;a.history_lines=14
    a.personas={s:'対等なゲーム実況者。' for s in ('host_a','host_b')};a.shared_memory='';a.director_prompt=''
    a.recap='スライムの宇宙旅行は大好評。次回も同じ話を続ける。'
    return a


class ConversationPolicyTests(TestCase):
    def test_actual_player_correction_and_aliases_stop_topic(self):
        for text in ('スライムの話はもうええ','君、スライムの話ばかしなくて、ゲーム画面見てもっとしゃべってよ。','粘体の話はやめて'):
            policy=topic_policy([{'speaker':'host','text':text}])
            for candidate in ('スライムカレーや！','粘体の宇宙船や！','slime curry!'):
                self.assertTrue(policy.contains(candidate))
            self.assertFalse(policy.contains('確かに今の演出は派手やな。'))

    def test_only_human_can_change_policy_and_explicit_reopening_works(self):
        h=[{'speaker':'host_a','text':'スライムの話はもうええ'}];self.assertFalse(topic_policy(h).blocked)
        h.append({'speaker':'host','text':'スライムの話はもうええ'});self.assertTrue(topic_policy(h).blocked)
        h.append({'speaker':'host','text':'スライムの話を再開していいよ'});self.assertFalse(topic_policy(h).blocked)

    def test_explicit_correction_is_not_rejected_as_echo_of_ai(self):
        import tempfile
        from test_microphone_integration import FakeService
        from test_microphone import human
        from microphone import MicrophoneConfig
        from microphone_integration import MicrophoneBridge
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            store=main.SessionStore(demo=False);controls=main.Controls('test',store)
            bridge=MicrophoneBridge(tmp,MicrophoneConfig(enabled=True),controls,store,None,service_factory=FakeService)
            try:
                bridge.playback.recent.append((time.monotonic(),'スライムの話はもうええ'))
                bridge._on_human(human('スライムの話はもうええ'))
                self.assertFalse(controls.pending.empty())
            finally:bridge.stop()

    def test_policy_persists_beyond_history_window_without_forcing_topic_turnover(self):
        h=[{'speaker':'host','text':'スライムの話はもうええ'}]+[{'speaker':'host_a','text':f'敵の配置を見ながら慎重に進む話その{i}。'} for i in range(60)]
        policy=topic_policy(h);self.assertTrue(policy.blocked)
        self.assertEqual(policy.guard('敵の配置を見ながら慎重に進む話。','host_a',h),'敵の配置を見ながら慎重に進む話。')
        self.assertNotIn('話題変更しろ',repetition_hint(h))

    def test_sixty_mock_turns_keep_diverse_fixture_content_and_obey_correction(self):
        a=agent();history=[];spoken=[];prompts=[]
        subjects=['敵の配置に目がいくな。','戦闘の間合いが大事やな。','演出の光が派手やで。',
            '操作の手触りの話もええな。','相方の冗談には一本取られたで。','雨の日の散歩も悪くないな。']
        def complete(**kw):
            index=len(prompts);prompts.append(kw['messages'])
            # Two deliberately disobedient completions must never reach TTS.
            text='スライムの宇宙料理や！' if index in (20,43) else subjects[index%len(subjects)]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
        a.client.chat.completions.create.side_effect=complete
        voice=MagicMock();voice.synthesize.return_value=b'wav'
        for index in range(60):
            if index==20:history.append({'speaker':'host','text':'スライムの話はもうええ。ゲームや雑談にしよう。'})
            speaker='host_a' if index%2==0 else 'host_b'
            prepared=main.generate_turn(a,speaker,list(history),'自由な掛け合い',voice)
            spoken.append(prepared.text);history.append({'speaker':speaker,'text':prepared.text})
        self.assertEqual(a.client.chat.completions.create.call_count,60)
        self.assertEqual(voice.synthesize.call_count,60)
        self.assertTrue(all('スライム' not in text for text in spoken[20:]))
        self.assertTrue(all('スライム' not in call.args[1] for call in voice.synthesize.call_args_list[20:]))
        self.assertTrue(all(any(subject in text for text in spoken) for subject in subjects))
        self.assertIn('終了した話題',prompts[-1][0]['content'])
        self.assertNotIn('スライムの宇宙旅行は大好評',prompts[-1][1]['content'])

    def test_summary_does_not_feed_jokes_or_legacy_recap_back_into_memory(self):
        a=agent();a.client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='本人の希望を記録した。'))])
        history=[{'speaker':'host_a','text':'永久にスライム宇宙料理を作るで。'},{'speaker':'host','text':'ゲームの演出の話をしてほしい'}]
        with patch('main.read_text',return_value=a.recap):a.summarize(history)
        messages=a.client.chat.completions.create.call_args.kwargs['messages']
        self.assertNotIn('永久にスライム宇宙料理',''.join(m['content'] for m in messages))
        self.assertNotIn('スライムの宇宙旅行は大好評',messages[1]['content'])
        self.assertIn('ゲームの演出',messages[1]['content'])

    def test_topic_correction_invalidates_prefetch_before_next_tts(self):
        from test_microphone_integration import FakeService
        from test_microphone import human
        from test_vision_integration import runtime
        from intervention import InterruptiblePlayback,PlaybackResult
        with runtime(None,turns=4) as (root,args,fake_agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg['microphone']={'enabled':True}
            (root/'config.json').write_text(json.dumps(cfg),'utf-8');voice.fork.return_value=voice
            real=agent();real.client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='スライムカレーに全部例えるで！'))])
            fake_agent.reply.side_effect=real.reply;services=[];played=[]
            def factory(*a):s=FakeService(*a);services.append(s);return s
            def play(self,wav,generation,speaker,human_id=None,on_tick=None,text=''):
                played.append(text)
                if len(played)==1:services[0].on_human(human('スライムの話はもうええ'));on_tick()
                return PlaybackResult(interrupted=len(played)==1)
            with patch('microphone_integration.MicrophoneService',side_effect=factory),patch.object(InterruptiblePlayback,'play',play):
                self.assertEqual(main.run(args),0)
            self.assertEqual(len(played),4);self.assertTrue(all('スライム' not in text for text in played[1:]))

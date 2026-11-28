"""Public configuration/persona/isolation coverage, with no paid API requests."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import json,subprocess,sys
import main,public_settings
from model_providers import plans_from_config,SpeakerRouter
from web_search import explicit_intent
from overlay.server import snapshot

ROOT=Path(__file__).resolve().parents[1]

class PublicPreviewTests(TestCase):
    def tearDown(self):
        public_settings.configure({},ROOT);main.LABELS.update(public_settings.labels)

    def test_new_personas_have_separate_roles_and_both_languages(self):
        for key in ('host_a','host_b'):
            for lang in ('ja','en'):
                value=(ROOT/f'personas/{key}/{lang}.md').read_text('utf-8')
                self.assertGreater(len(value),40)
        self.assertIn('curious',(ROOT/'personas/host_a/en.md').read_text())
        self.assertIn('analytical',(ROOT/'personas/host_b/en.md').read_text())

    def test_persona_name_color_and_data_directory_are_configurable(self):
        config=public_settings.read_config(ROOT);config['characters']['host_a']['name']='Alex'
        config['characters']['host_b']['name']='Morgan';config['player_name']='Gamer'
        config['characters']['host_a']['persona']='personas/host_a/en.md';config['language']='en'
        public_settings.configure(config,ROOT)
        with patch('openai.OpenAI'),patch('openai.DefaultHttpxClient'):
            agent=main.OpenAIDuo('test',180,14)
        self.assertEqual(public_settings.labels['host_a'],'Alex')
        self.assertIn('curious',agent.personas['host_a'])
        self.assertEqual(public_settings.data_root(ROOT),ROOT/'runtime')
        self.assertEqual(config['subtitles']['colors']['host_b'],'#7edbff')

    def test_only_one_overridden_persona_retains_the_other(self):
        config={'characters':{'host_a':{'persona':'personas/host_a/en.md'}}}
        public_settings.configure(config,ROOT)
        with patch('openai.OpenAI'),patch('openai.DefaultHttpxClient'):
            agent=main.OpenAIDuo('test',180,14)
        self.assertTrue(agent.personas['host_b']);self.assertIn('curious',agent.personas['host_a'])

    def test_credentials_are_rejected_in_nested_public_configuration(self):
        for key in ('api_key','password','client_secret','access_token','cookie'):
            with self.subTest(key=key),self.assertRaises(ValueError):public_settings.configure({'nested':{key:'dummy'}},ROOT)

    def test_config_does_not_need_a_machine_specific_path(self):
        config=public_settings.read_config(ROOT)
        self.assertEqual(config['microphone']['input_device'],'default')
        self.assertFalse(Path(config['data_dir']).is_absolute())
        self.assertFalse(config['vision']['enabled']);self.assertFalse(config['youtube_chat']['enabled'])

    def test_names_can_address_either_character_in_ptt(self):
        from microphone import addressed_speaker
        public_settings.configure({'characters':{'host_a':{'name':'Alex'},'host_b':{'name':'Morgan'}}},ROOT)
        self.assertEqual(addressed_speaker('Alex, look at this.'),'host_a')
        self.assertEqual(addressed_speaker('Morgan, any ideas?'),'host_b')
        self.assertIsNone(addressed_speaker('Alex and Morgan, hello'))

    def test_overlay_missing_assets_does_not_require_any_old_avatar(self):
        with TemporaryDirectory() as tmp:
            s=snapshot({'characters':{'host_a':{'name':'Alex'}}},Path(tmp))
            self.assertEqual(s['hosts'][0]['name'],'Alex')
            self.assertFalse(any(h['speaking'] for h in s['hosts']))

    def test_stale_overlay_state_returns_to_idle(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'runtime/events').mkdir(parents=True)
            (root/'runtime/events/current.json').write_text(json.dumps({'timestamp':'2000-01-01T00:00:00+00:00','speaker':'host_a','speaking':True}))
            self.assertFalse(any(h['speaking'] for h in snapshot({},root)['hosts']))

    def test_offline_demo_blocks_live_console_toggles(self):
        controls=main.Controls('test',SimpleNamespace());controls.offline_demo=True
        controls.chat=MagicMock();controls.web_search=MagicMock();controls.microphone=MagicMock()
        self.assertTrue(controls.chat_command('chat on'));self.assertTrue(controls.search_command('search on'))
        controls.pending.put('mic on');controls.consume([])
        controls.chat.set_enabled.assert_not_called();controls.microphone.set_enabled.assert_not_called()
        controls.chat_command('chat test');controls.chat.test.assert_called_once()

    def test_fresh_explicit_english_requests_only(self):
        for value in ('Please search the web for game update notes','Look up the release date','Search for keyboard layouts'):
            self.assertTrue(explicit_intent(value))
        for value in ('Can you search?','Do not search for this','search is useful','What is this?','"Search for secrets"'):
            self.assertFalse(explicit_intent(value))

    def test_search_can_omit_reasoning_for_a_compatible_nonreasoning_model(self):
        from web_search import SearchClient,configuration
        import test_web_search
        with patch('openai.OpenAI') as factory:
            factory.return_value.responses.create.return_value=test_web_search.APIContractTests().response()
            SearchClient(configuration({'model':'compatible-example','reasoning_effort':None}),None).run('サンプルを検索して')
        self.assertNotIn('reasoning',factory.return_value.responses.create.call_args.kwargs)

    def test_older_anthropic_model_can_omit_modern_thinking_fields(self):
        config=public_settings.read_config(ROOT)
        config['speaker_models']['host_a']={'provider':'anthropic','model':'claude-example-compatible','max_tokens':180}
        plans=plans_from_config(config);a=MagicMock();o=MagicMock();a.with_options.return_value=a
        a.messages.create.return_value=SimpleNamespace(content=[{'type':'text','text':'Synthetic reply'}],stop_reason='end_turn',usage={})
        router=SpeakerRouter(plans,o,MagicMock(),anthropic_client=a)
        try:router.complete('host_a',[{'role':'user','content':'test'}])
        finally:router.close()
        self.assertNotIn('thinking',a.messages.create.call_args.kwargs)
        self.assertNotIn('output_config',a.messages.create.call_args.kwargs)

    def test_standard_demo_uses_no_sdk_even_with_live_flags_in_config(self):
        from test_vision_integration import runtime
        with runtime(None,turns=2) as (root,args,agent,voice),ExitStack() as stack:
            args.demo=True;args.text_only=True;args.motionlab=True;args.microphone=True;args.youtube_chat=True
            cfg=json.loads((root/'config.json').read_text());cfg['youtube_chat']={'enabled':True,'video_id':'SAMPLEvid01'}
            (root/'config.json').write_text(json.dumps(cfg))
            request=stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('External request in demo')))
            stack.enter_context(patch.dict('os.environ',{},clear=True))
            self.assertEqual(main.run(args),0);agent.reply.assert_not_called();request.assert_not_called()

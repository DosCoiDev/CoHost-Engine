from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
import json,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main


def make_agent(effort='none',model='gpt-6.1-terra'):
    with patch('openai.OpenAI'),patch('openai.DefaultHttpxClient'):
        agent=main.OpenAIDuo(model,180,14,reasoning_effort=effort)
    agent.client.chat.completions.create.return_value=SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='相棒の話を短く拾うで。'))])
    return agent


class DialogueModelConfigTests(TestCase):
    def test_both_personas_request_terra_none_with_current_token_parameter(self):
        agent=make_agent()
        for speaker in ('host_a','host_b'):
            agent.reply(speaker,[],'自由な掛け合い')
            request=agent.client.chat.completions.create.call_args.kwargs
            self.assertEqual(request['model'],'gpt-6.1-terra')
            self.assertEqual(request['reasoning_effort'],'none')
            self.assertEqual(request['max_completion_tokens'],180)
            self.assertNotIn('max_tokens',request)
            self.assertNotIn('temperature',request)
            self.assertIn(agent.personas[speaker],request['messages'][0]['content'])

    def test_summary_uses_the_same_compatible_request_shape(self):
        agent=make_agent();agent.summarize([{'speaker':'host','text':'相棒の専門性を活かして話してね'}])
        request=agent.client.chat.completions.create.call_args.kwargs
        self.assertEqual(request['model'],'gpt-6.1-terra');self.assertEqual(request['reasoning_effort'],'none')
        self.assertEqual(request['max_completion_tokens'],650);self.assertNotIn('max_tokens',request)

    def test_rollback_model_can_omit_reasoning_parameter(self):
        agent=make_agent(None,'gpt-4o-mini');agent.reply('host_a',[],'雑談')
        request=agent.client.chat.completions.create.call_args.kwargs
        self.assertEqual(request['model'],'gpt-4o-mini');self.assertNotIn('reasoning_effort',request)
        self.assertEqual(request['max_completion_tokens'],180)

    def test_main_reads_effort_from_config(self):
        from test_vision_integration import runtime
        with runtime(None,turns=2) as (root,args,agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg.update(model='gpt-6.1-terra',reasoning_effort='none')
            (root/'config.json').write_text(json.dumps(cfg),'utf-8');agent.reply.return_value='検証用の短い発言や。'
            with patch('main.OpenAIDuo',return_value=agent) as constructor:
                self.assertEqual(main.run(args),0)
                self.assertEqual(constructor.call_args.args[0],'gpt-6.1-terra')
                self.assertEqual(constructor.call_args.kwargs['reasoning_effort'],'none')
            self.assertEqual(voice.play.call_count,2)

    def test_invalid_effort_is_rejected_before_client_creation(self):
        with patch('openai.OpenAI') as client:
            for value in ('fastest',True,4):
                with self.assertRaises(ValueError):main.OpenAIDuo('gpt-6.1-terra',180,14,reasoning_effort=value)
            client.assert_not_called()

    def test_cli_model_rollback_does_not_inherit_terra_reasoning_parameter(self):
        from test_vision_integration import runtime
        with runtime(None,turns=1) as (root,args,agent,voice):
            cfg=json.loads((root/'config.json').read_text('utf-8'));cfg.update(model='gpt-6.1-terra',reasoning_effort='none')
            (root/'config.json').write_text(json.dumps(cfg),'utf-8');args.model='gpt-4o-mini';agent.reply.return_value='元のモデルへ戻すで。'
            with patch('main.OpenAIDuo',return_value=agent) as constructor:
                self.assertEqual(main.run(args),0)
                self.assertEqual(constructor.call_args.args[0],'gpt-4o-mini')
                self.assertIsNone(constructor.call_args.kwargs['reasoning_effort'])

    def test_vision_model_is_independent_of_dialogue_model(self):
        from vision import VisionConfig
        cfg={'model':'gpt-6.1-terra','reasoning_effort':'none','vision':{'model':'gpt-4o-mini'}}
        self.assertEqual(VisionConfig.from_dict(cfg['vision']).model,'gpt-4o-mini')

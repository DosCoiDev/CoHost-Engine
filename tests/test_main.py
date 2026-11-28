from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
import json
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import Controls, OpenAIDuo, SessionStore, Voicevox, format_history, sanitize_utterance
from tools.import_legacy_persona import extract_prompt


class BasicTests(TestCase):
    def test_sanitize(self):
        self.assertEqual(sanitize_utterance('Host A：こんにちは！\n'), 'こんにちは！')
        self.assertEqual(sanitize_utterance('Host B: なんやねん！'), 'なんやねん！')

    def test_history(self):
        self.assertEqual(format_history([{"speaker": "host_a", "text": "ハロー"},
                                         {"speaker": "host_b", "text": "なんや"}], 1),
                         'Host B: なんや')

    def test_controls_and_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch('main.ROOT', Path(tmp)):
                store = SessionStore(demo=True)
                controls = Controls('初回', store)
                history = []
                controls.pending.put('say あついなあ')
                controls.pending.put('topic ボス戦')
                self.assertTrue(controls.consume(history))
                self.assertEqual(history[-1]['text'], 'あついなあ')
                self.assertEqual(controls.topic, 'ボス戦')
                controls.pending.put('q')
                controls.consume(history)
                self.assertTrue(controls.stopped)
                self.assertEqual(json.loads(store.path.read_text(encoding='utf-8').splitlines()[0])['speaker'], 'host')
                store.status('host_a', True, '話すで')
                self.assertTrue(json.loads((Path(tmp) / 'events/current.json').read_text(encoding='utf-8'))['speaking'])

    def test_legacy_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'sample_legacy.py'
            source.write_text('SYSTEM_PROMPT = "hello"\n', encoding='utf-8')
            self.assertEqual(extract_prompt(source), 'hello')

    def test_two_personas_and_history(self):
        agent = OpenAIDuo.__new__(OpenAIDuo)
        agent.client = MagicMock()
        agent.client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='Host B：なんでやねん！'))]
        )
        agent.model = 'gpt-4o-mini'
        agent.max_tokens = 180
        agent.history_lines = 4
        agent.personas = {'host_a': 'ボケ', 'host_b': 'ツッコミ'}
        agent.shared_memory = '人物画像は静止'
        agent.recap = '昨日も漫才'
        result = agent.reply('host_b', [{'speaker': 'host_a', 'text': 'スライムやな！'}], 'ゲーム前')
        self.assertEqual(result, 'なんでやねん！')
        sent = agent.client.chat.completions.create.call_args.kwargs['messages']
        self.assertIn('ツッコミ', sent[0]['content'])
        self.assertIn('Host A: スライムやな！', sent[1]['content'])
        self.assertIn('昨日も漫才', sent[1]['content'])

    def test_voicevox_two_step(self):
        voice = Voicevox('http://127.0.0.1:50021', {'host_a': {'speaker': 3, 'speedScale': 1.18}})
        voice.session = MagicMock()
        voice.session.post.side_effect = [
            SimpleNamespace(json=lambda: {'speedScale': 1.0}, raise_for_status=lambda: None),
            SimpleNamespace(content=b'fake-wav-bytes', raise_for_status=lambda: None)
        ]
        result = voice.synthesize('host_a', 'こんにちは！')
        self.assertEqual(result, b'fake-wav-bytes')
        second = voice.session.post.call_args_list[1]
        self.assertEqual(second.kwargs['json']['speedScale'], 1.18)
        self.assertEqual(second.kwargs['params']['speaker'], 3)

import json
import random
import time
from collections import Counter
from unittest import TestCase
from main import PreparedTurn
from avatar_link import MotionLab, notify
from speech_gestures import GestureChooser
from unittest.mock import MagicMock
from unittest.mock import patch


class GestureChoiceTests(TestCase):
    def test_long_normal_sequence_is_varied_and_never_three_identical(self):
        chooser=GestureChooser(rng=random.Random(11))
        sequence=[chooser.choose('遮蔽物の配置から考えるで。') or 'talking' for _ in range(48)]
        self.assertEqual(set(sequence),{'talking','wave','banzai'})
        self.assertFalse(any(a==b==c for a,b,c in zip(sequence,sequence[1:],sequence[2:])))

    def test_base_weights_without_repeat_limit_are_close_to_requested_mix(self):
        chooser=GestureChooser({'max_same_in_a_row':10000},rng=random.Random(27))
        counts=Counter(chooser.choose('普段の雑談や。') or 'talking' for _ in range(5000))
        for motion,expected in [('talking',.5),('wave',.3),('banzai',.2)]:
            self.assertAlmostEqual(counts[motion]/5000,expected,delta=.025)

    def test_sad_or_defeat_content_never_celebrates_across_many_seeds(self):
        for seed in range(25):
            chooser=GestureChooser(rng=random.Random(seed))
            for text in ('負けた！悔しいな。','悲しい話やな。','囲まれたなら退路を探そう。',
                         '失敗したら立て直すで。','危険な場所へ突っ込むのはやめよう。'):
                self.assertNotEqual(chooser.choose(text),'banzai')

    def test_fresh_game_over_scene_blocks_random_celebration(self):
        turn=PreparedTurn('画面の話',observation_json=json.dumps({'status':'fresh','observation':{'scene':'game_over'}}))
        chooser=GestureChooser(rng=random.Random(1))
        for _ in range(24):self.assertIsNone(chooser.choose('立て直そう。',turn))

    def test_high_danger_observation_uses_quiet_talking(self):
        turn=PreparedTurn('配置を考えよう。',observation_json=json.dumps({'status':'fresh','observation':{'scene':'combat','danger_level':'high'}}))
        self.assertIsNone(GestureChooser().choose(turn.text,turn))

    def test_invalid_motion_configuration_falls_back_without_breaking_radio(self):
        with patch('speech_gestures.Path.read_text',return_value='{"weights": []}'):
            chooser=GestureChooser.from_file()
        self.assertEqual(chooser.weights,{'talking':50,'wave':30,'banzai':20})

    def test_confirmed_loss_and_greeting_take_priority_over_random(self):
        chooser=GestureChooser(rng=random.Random(2))
        self.assertEqual(chooser.choose('了解。',contextual='shonbori'),'shonbori')
        self.assertEqual(chooser.choose('こんにちは！',contextual='wave'),'wave')
        self.assertEqual(chooser.choose('よっしゃ！作戦成功や！'),'banzai')

    def test_explicit_greeting_is_not_suppressed_by_previous_random_waves(self):
        chooser=GestureChooser(rng=random.Random(3))
        chooser.history.extend(['wave','wave'])
        self.assertEqual(chooser.choose('こんにちは！',contextual='wave'),'wave')

    def test_text_emotion_is_avatar_only_and_does_not_modify_observation(self):
        raw={'status':'fresh','observation':{'scene':'combat','event':'none'}}
        turn=PreparedTurn('負けた！',observation_json=json.dumps(raw))
        before=turn.observation_json
        self.assertEqual(GestureChooser().choose('負けた！',turn),'shonbori')
        self.assertEqual(turn.observation_json,before)

    def test_disabling_random_keeps_contextual_events(self):
        chooser=GestureChooser({'enabled':False})
        self.assertIsNone(chooser.choose('遮蔽物の配置を考えるで。'))
        self.assertEqual(chooser.choose('こんにちは！',contextual='wave'),'wave')

    def test_adapter_selects_only_when_notified_at_playback_start(self):
        chooser=GestureChooser(rng=random.Random(5));link=MotionLab('http://127.0.0.1:8765',chooser=chooser,post=MagicMock())
        self.assertFalse(chooser.decisions)
        notify(link,True,'短い雑談や。');self.assertEqual(len(chooser.decisions),1)
        notify(link,False);self.assertEqual(len(chooser.decisions),1)
        link.close()

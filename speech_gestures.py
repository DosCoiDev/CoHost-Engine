"""Local avatar-only decisions at playback start. No generation or ASR calls."""
from collections import deque
import json
from pathlib import Path
import random
import re


NEGATIVE = re.compile(r'負け|敗北|ゲームオーバー|失敗|やられ|死ん|死亡|残念|悲し|つら|辛い|悔し|落ち込|しょんぼり|ごめん|危険|ピンチ|被弾|撤退|怖|囲ま|痛い')
SAD = re.compile(r'負けた|負けて|敗北|ゲームオーバーや|失敗した|残念や|悲しい|悔しい|落ち込|しょんぼり')
CONDITIONAL = re.compile(r'もし|たら|なら|かもしれ|かも|とは限|じゃない|ではない|なかった')
JOY = re.compile(r'やった[！!ー〜]|よっしゃ|おめでとう|大勝利|作戦成功|クリアした|勝った[！!。や]|勝利や')
GREETING = re.compile(r'^(?:こんにちは|こんばんは|おはよう|やっほ[ー〜～]|どうも[！!、。\s])')


class GestureChooser:
    def __init__(self, config=None, *, rng=None):
        config = config or {}
        self.enabled = config.get('enabled', True)
        raw = config.get('weights', {'talking':50, 'wave':30, 'banzai':20})
        self.weights = {name: max(0.,float(raw.get(name,0))) for name in ('talking','wave','banzai')}
        self.limit = max(1,int(config.get('max_same_in_a_row',2)))
        self.rng = rng or random.Random()
        self.history = deque(maxlen=self.limit)
        self.decisions = deque(maxlen=200)

    @classmethod
    def from_file(cls):
        try:
            config = json.loads(Path(__file__).with_name('avatar_motion.json').read_text('utf-8-sig'))
            return cls(config)
        except (OSError,ValueError,TypeError,OverflowError,AttributeError):
            return cls()

    def choose(self, text, prepared=None, *, contextual=None):
        result,reason = contextual,'context_event' if contextual else 'random'
        negative = bool(NEGATIVE.search(text))
        try:
            observation = json.loads(prepared.observation_json) if prepared and prepared.observation_json else {}
            payload = observation.get('observation') or {}
            negative |= observation.get('status') == 'fresh' and (
                payload.get('scene') == 'game_over' or payload.get('danger_level') == 'high')
        except (ValueError,TypeError,AttributeError):
            pass
        if result == 'shonbori':
            pass
        elif negative:
            result = 'shonbori' if SAD.search(text) and not CONDITIONAL.search(text) else None
            reason = 'sad_or_danger_guard'
        elif not result and GREETING.search(text.strip()):
            result,reason = 'wave','explicit_greeting'
        elif not result and JOY.search(text) and not CONDITIONAL.search(text):
            result,reason = 'banzai','explicit_joy'
        elif not result and not self.enabled:
            reason = 'random_disabled'
        elif not result:
            choices = list(self.weights)
            if len(self.history) == self.limit and len(set(self.history)) == 1:
                choices = [c for c in choices if c != self.history[-1]]
            weights = [self.weights[c] for c in choices]
            result = self.rng.choices(choices, weights=weights)[0] if sum(weights)>0 else 'talking'
        result = result or 'talking'
        # Explicit greeting/outcome/sadness overrides random repetition limits.
        self.history.append(result)
        self.decisions.append({'motion':result,'reason':reason})
        return None if result == 'talking' else result

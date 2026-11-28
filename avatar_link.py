"""Optional playback side channel. No prompts, vision, or audio work lives here."""
import json
import re
import threading
import time

import requests
from speech_gestures import GestureChooser


def motion_for_turn(text, prepared=None, now=None):
    """Only an adopted, unexpired confirmed outcome or an explicit greeting."""
    now = time.monotonic() if now is None else now
    try:
        plan = json.loads(prepared.director_json) if prepared and prepared.director_json else {}
        selected = plan.get('selected') or {}
        expiry = getattr(prepared, 'observation_expires', None)
        if (plan.get('mode') == 'event_reaction' and selected.get('confirmed') is True
                and expiry is not None and now < expiry):
            return {'game_over': 'shonbori', 'boss_defeated': 'banzai',
                    'game_clear': 'banzai', 'stage_clear': 'banzai'}.get(selected.get('type'))
    except (ValueError, TypeError, AttributeError):
        pass
    if re.match(r'^こんにちは[ー〜～]*(?:[！!。、\s]|$)', text.strip()):
        return 'wave'
    return None


class MotionLab:
    """One daemon worker; bounded latest state, leases, no audio-thread HTTP.

    set_speaking keeps the existing public interface. Failed requests retry the
    latest state only. A late start is always followed by the newer idle.
    """
    def __init__(self, url, *, post=None, clock=time.monotonic, chooser=None):
        self.url = url.rstrip('/')
        self.post = post or requests.post
        self.clock = clock
        self.chooser = chooser or GestureChooser.from_file()
        self.condition = threading.Condition()
        self.speaking = False
        self.expression = None
        self.expression_until = 0.
        self.revision = 0
        self.applied = -1
        self.closed = False
        self.sent_idle = False
        self.last_error = None
        self.thread = threading.Thread(target=self._worker, name='avatar-http', daemon=True)
        self.thread.start()

    def choose_motion(self, text, prepared=None):
        return self.chooser.choose(text, prepared, contextual=motion_for_turn(text, prepared))

    def set_speaking(self, speaking):
        with self.condition:
            if self.closed:
                return
            self.speaking = bool(speaking)
            self.expression = None
            self.revision += 1
            self.condition.notify_all()

    def set_expression(self, state):
        if state not in ('wave', 'banzai', 'shonbori'):
            return
        with self.condition:
            if self.closed or not self.speaking:
                return
            self.expression = state
            self.expression_until = self.clock() + {'wave': 2., 'banzai': 2.2, 'shonbori': 2.5}[state]
            self.revision += 1
            self.condition.notify_all()

    def _worker(self):
        due = 0.
        expression_sent = None
        while True:
            with self.condition:
                now = self.clock()
                if self.closed and self.sent_idle:
                    return
                if self.revision == self.applied and now < due:
                    self.condition.wait(min(.1, due-now))
                    continue
                revision, speaking = self.revision, self.speaking
                expression = self.expression if now < self.expression_until and speaking else None
                if expression and expression_sent == (revision, expression):
                    # Keep the independent speech lease alive; receivers retain
                    # the active gesture instead of restarting it on talking.
                    payload = {'event': 'speech_start', 'duration': 2.}
                elif expression:
                    payload = {'state': expression, 'duration': max(.01, self.expression_until-now), 'speaking': True}
                elif speaking:
                    payload = {'event': 'speech_start', 'duration': 2.}
                else:
                    payload = {'event': 'speech_end'}
            success = False
            try:
                self.post(self.url+'/state', json=payload, timeout=(.15, .25)).raise_for_status()
                success = True
                self.last_error = None
            except Exception as error:
                # Avatar failure must never escape into the audio path.
                name = type(error).__name__
                if self.last_error != name:
                    print('[Motion Lab通知失敗・音声は継続: '+name+']', flush=True)
                self.last_error = name
            with self.condition:
                self.applied = revision
                self.sent_idle = success and not speaking
                if success and expression:
                    expression_sent = (revision, expression)
                due = self.clock() + (.6 if speaking or not success else 3600.)
                if self.closed and not speaking:
                    # One bounded final attempt; the remote talking lease is 2s.
                    return

    def close(self):
        with self.condition:
            self.speaking = False
            self.expression = None
            self.revision += 1
            self.sent_idle = False
            self.closed = True
            self.condition.notify_all()
        self.thread.join(timeout=.5)


def notify(motion_lab, speaking, text='', prepared=None):
    """Never let a faulty optional adapter suppress or interrupt speech."""
    if motion_lab is None:
        return
    try:
        motion_lab.set_speaking(speaking)
        if speaking:
            chooser = getattr(type(motion_lab), 'choose_motion', None)
            motion = chooser(motion_lab, text, prepared) if chooser else motion_for_turn(text, prepared)
            if motion:
                motion_lab.set_expression(motion)
    except Exception:
        pass

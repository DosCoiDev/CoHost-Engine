import json
import threading
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock

import requests
from avatar_link import MotionLab, motion_for_turn, notify
from main import PreparedTurn, emit_one


def eventually(predicate, timeout=1.5):
    until = time.monotonic()+timeout
    while time.monotonic() < until:
        if predicate(): return True
        time.sleep(.005)
    return False


class MotionTransportTests(TestCase):
    def test_hung_http_does_not_wait_on_audio_and_latest_idle_wins(self):
        entered=threading.Event();release=threading.Event();calls=[]
        def post(url, **kwargs):
            calls.append(kwargs['json']);entered.set();release.wait(2)
            return MagicMock()
        link=MotionLab('http://127.0.0.1:8765',post=post)
        self.assertTrue(entered.wait(1))
        start=time.monotonic()
        link.set_speaking(True);link.set_expression('banzai');link.set_speaking(False)
        voice=MagicMock();store=MagicMock()
        emit_one('host_a','同期試験',store,voice,link,PreparedTurn('同期試験',b'wav'))
        self.assertLess(time.monotonic()-start,.15)
        voice.play.assert_called_once_with(b'wav')
        release.set()
        self.assertTrue(eventually(lambda:len(calls)>=2))
        link.close()
        self.assertEqual(calls[-1],{'event':'speech_end'})
        self.assertFalse(any(c.get('state')=='banzai' for c in calls))

    def test_offline_adapter_and_led_side_channel_cannot_suppress_audio(self):
        broken=MagicMock();broken.set_speaking.side_effect=RuntimeError('avatar down')
        voice=MagicMock();store=MagicMock()
        emit_one('host_a','こんにちは！',store,voice,broken,PreparedTurn('hello',b'wav'))
        voice.play.assert_called_once_with(b'wav')
        self.assertFalse(store.status.call_args.args[1])

    def test_failed_end_retries_latest_idle_after_reconnect(self):
        calls=[];failed=threading.Event();healthy=threading.Event()
        def post(url, **kwargs):
            calls.append(kwargs['json'])
            if not healthy.is_set():
                failed.set();raise requests.ConnectionError('offline')
            return MagicMock()
        link=MotionLab('http://127.0.0.1:8765',post=post)
        self.assertTrue(failed.wait(1))
        link.set_speaking(True);link.set_speaking(False);healthy.set()
        self.assertTrue(eventually(lambda:link.sent_idle))
        self.assertEqual(calls[-1],{'event':'speech_end'})
        link.close()

    def test_close_during_inflight_start_sends_end(self):
        started=threading.Event();release=threading.Event();calls=[]
        def post(url, **kwargs):
            calls.append(kwargs['json'])
            if kwargs['json'].get('event')=='speech_start':
                started.set();release.wait(1)
            return MagicMock()
        link=MotionLab('http://127.0.0.1:8765',post=post)
        link.set_speaking(True)
        self.assertTrue(started.wait(1))
        closer=threading.Thread(target=link.close);closer.start()
        release.set();closer.join(1)
        self.assertTrue(eventually(lambda:not link.thread.is_alive()))
        self.assertEqual(calls[-1],{'event':'speech_end'})

    def test_gesture_resumes_talking_without_restarting_gesture(self):
        calls=[]
        def post(url, **kwargs):calls.append(kwargs['json']);return MagicMock()
        link=MotionLab('http://127.0.0.1:8765',post=post)
        link.set_speaking(True);link.set_expression('wave')
        self.assertTrue(eventually(lambda:any(x.get('state')=='wave' for x in calls)))
        with link.condition:
            link.expression_until=time.monotonic()+.01;link.condition.notify_all()
        self.assertTrue(eventually(lambda:calls[-1].get('event')=='speech_start'))
        self.assertEqual(sum(c.get('state')=='wave' for c in calls),1)
        self.assertLessEqual(calls[-1]['duration'],2.)
        link.close()

    def test_expression_after_end_is_ignored(self):
        link=MotionLab('http://127.0.0.1:8765',post=MagicMock())
        link.set_speaking(False);link.set_expression('banzai')
        self.assertIsNone(link.expression);link.close()


class PlaybackMappingTests(TestCase):
    def prepared(self, kind, confirmed=True, expires=100, mode='event_reaction'):
        return PreparedTurn('result',b'wav',observation_expires=expires,
            director_json=json.dumps({'mode':mode,'selected':{'type':kind,'confirmed':confirmed}}))

    def test_confirmed_adopted_outcomes_only(self):
        for event,motion in [('game_over','shonbori'),('boss_defeated','banzai'),('game_clear','banzai')]:
            self.assertEqual(motion_for_turn('結果',self.prepared(event),now=50),motion)
            self.assertIsNone(motion_for_turn('結果',self.prepared(event,False),now=50))
            self.assertIsNone(motion_for_turn('結果',self.prepared(event,expires=40),now=50))
            self.assertIsNone(motion_for_turn('結果',self.prepared(event,mode='human_response'),now=50))

    def test_no_unconfirmed_text_emotions(self):
        for text in ('ボスを倒したら喜ぶで','ゲームオーバーかもしれへん','やった！'):
            self.assertIsNone(motion_for_turn(text))
        self.assertEqual(motion_for_turn('こんにちは！出動や！'),'wave')
        self.assertIsNone(motion_for_turn('「こんにちは」って言うんや'))

    def test_host_b_never_notifies_host_a_or_runs_host_a_greeting(self):
        motion=MagicMock();voice=MagicMock();store=MagicMock()
        emit_one('host_b','こんにちは！',store,voice,motion,PreparedTurn('greet',b'wav'))
        motion.set_speaking.assert_not_called();motion.set_expression.assert_not_called()

    def test_interrupt_resets_avatar_in_finally(self):
        motion=MagicMock();playback=MagicMock();playback.gate.accepts.return_value=True
        playback.play.side_effect=KeyboardInterrupt
        store=MagicMock()
        with self.assertRaises(KeyboardInterrupt):
            emit_one('host_a','発話',store,MagicMock(),motion,PreparedTurn('speak',b'wav',generation=1),playback)
        self.assertEqual([c.args[0] for c in motion.set_speaking.call_args_list],[True,False])
        self.assertFalse(store.status.call_args.args[1])

    def test_stale_prefetch_never_moves_avatar(self):
        motion=MagicMock();playback=MagicMock();playback.gate.accepts.return_value=False
        emit_one('host_a','こんにちは！',MagicMock(),MagicMock(),motion,
                 PreparedTurn('old',b'wav',generation=1),playback)
        motion.set_speaking.assert_not_called();motion.set_expression.assert_not_called()

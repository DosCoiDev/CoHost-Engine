from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch, MagicMock
import io
import json
import sys
import tempfile
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from subtitles import SubtitleSession, export_srt, playback_scope, audio_started, audio_ended, setup_subtitles
import main


def wav(seconds=2):
    data=io.BytesIO()
    with wave.open(data,'wb') as out:
        out.setnchannels(1);out.setsampwidth(2);out.setframerate(8000)
        out.writeframes(b'\0\0'*int(seconds*8000))
    return data.getvalue()


class SubtitleTimingTests(TestCase):
    def make(self, root, **config):
        self.now=100.
        session=SubtitleSession(root,'20261127_test',dict(live_enabled=False,**config),clock=lambda:self.now)
        self.addCleanup(session.close)
        return session

    def rows(self,session):
        session.close()
        return [json.loads(line) for line in session.journal.read_text('utf-8').splitlines()]

    def test_normal_two_speakers_have_actual_start_end_and_matching_log_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp)
            for speaker,uid in [('host_a','ai-1'),('host_b','ai-2')]:
                s.start(uid,speaker,'実況の本文',2);self.now+=2;s.end(uid);self.now+=.2
            rows=self.rows(s)
            self.assertEqual([r['utterance_id'] for r in rows if r['event']=='start'],['ai-1','ai-2'])
            text=s.srt.read_text('utf-8')
            self.assertIn('00:00:00,000 --> 00:00:02,000',text)
            self.assertIn('Host A：実況の本文',text);self.assertIn('Host B：実況の本文',text)

    def test_prefetch_never_starts_captions_and_discarded_text_never_appears(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            s=self.make(tmp);store=main.SessionStore(demo=True);store.subtitles=s
            voice=MagicMock();voice.synthesize.return_value=wav()
            prepared=main.prepare_turn('host_a','破棄する先読み',voice)
            self.assertIsNone(s.snapshot()['caption'])
            def play(data):
                audio_started();self.now+=2;audio_ended()
            voice.play.side_effect=play
            main.emit_one('host_a','再生する本文',store,voice,None,main.PreparedTurn('再生する本文',wav()))
            self.assertIsNone(s.snapshot()['caption']);rows=self.rows(s)
            content=json.dumps(rows,ensure_ascii=False)
            self.assertNotIn('破棄する先読み',content)
            uid=next(r['utterance_id'] for r in rows if r['event']=='start')
            log=json.loads(store.path.read_text('utf-8').splitlines()[0]);self.assertEqual(log['utterance_id'],uid)

    def test_device_start_failure_and_text_only_produce_no_cues(self):
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            s=self.make(tmp);store=main.SessionStore(demo=True);store.subtitles=s
            main.emit_one('host_a','音声なし',store,None,None)
            with playback_scope(s,'host_a','失敗','bad',wav()),patch('soundfile.read',return_value=([0.1],8000)),patch('sounddevice.play',side_effect=RuntimeError('device')),patch('sounddevice.stop'):
                with self.assertRaises(RuntimeError):main.Voicevox.play(wav())
            self.assertFalse(any(r['event']=='start' for r in self.rows(s)))
            self.assertEqual(s.srt.read_text('utf-8'),'')

    def test_static_playback_start_after_device_start_end_on_keyboard_interrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp)
            def start(*a):self.assertFalse(s.active)
            def wait():
                self.assertTrue(s.active);self.now+=.5;raise KeyboardInterrupt
            with playback_scope(s,'host_a','長い本文はここで中断する','cut',wav(2)),patch('soundfile.read',return_value=([0.1],8000)),patch('sounddevice.play',side_effect=start),patch('sounddevice.wait',side_effect=wait),patch('sounddevice.stop'):
                with self.assertRaises(KeyboardInterrupt):main.Voicevox.play(wav())
            self.assertFalse(s.active);self.rows(s)
            text=s.srt.read_text('utf-8');self.assertIn('00:00:00,500',text)
            self.assertIn('本文範囲は推定',text);self.assertNotIn('長い本文はここで中断する',text)

    def test_ptt_asr_reuses_exact_text_and_recording_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp);self.now=110
            event=SimpleNamespace(text='誤認識もそのまま',event_id='human-9',
                recording_started_monotonic=102.,recording_ended_monotonic=104.,
                asr_finished_monotonic=110.,source='player_microphone')
            s.live_enabled=True;s.human(event)
            self.assertEqual(s.snapshot()['caption']['text'],event.text)
            self.now=116;self.assertIsNone(s.snapshot()['caption']);rows=self.rows(s)
            self.assertEqual(next(x for x in rows if x['event']=='human')['utterance_id'],'human-9')
            text=s.srt.read_text('utf-8');self.assertIn('00:00:02,000 --> 00:00:04,000',text)
            self.assertIn('Player：誤認識もそのまま',text)

    def test_late_ptt_overlap_is_sorted_and_combined_without_overlapping_srt(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp);s.start('ai','host_a','AI本文',6);self.now=106;s.end('ai')
            self.now=110;s.human(SimpleNamespace(text='本人本文',event_id='human',
                recording_started_monotonic=102.,recording_ended_monotonic=104.,asr_finished_monotonic=110.,source='player_microphone'))
            self.rows(s);text=s.srt.read_text('utf-8')
            self.assertIn('00:00:02,000 --> 00:00:04,000\nHost A：AI本文\nPlayer：本人本文',text)
            self.assertEqual(text.count(' --> '),3)

    def test_recording_marker_and_offsets_clip_negative_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp);s.start('early','host_a','録画前',1);self.now=101;s.end('early')
            self.now=105;s.recording_start();s.command('offset -1')
            self.now=105.5;s.start('later','host_b','録画中',2);self.now=107.5;s.end('later');self.rows(s)
            text=s.srt.read_text('utf-8');self.assertNotIn('録画前',text)
            self.assertIn('00:00:00,000 --> 00:00:01,500',text)
            target=Path(tmp)/'retimed.srt';export_srt(s.journal,target,offset_seconds=1)
            self.assertIn('00:00:01,500',target.read_text('utf-8'))

    def test_srt_does_not_overwrite_existing_file_and_rejects_old_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp);self.rows(s)
            with self.assertRaises(FileExistsError):export_srt(s.journal,s.srt)
            old=Path(tmp)/'old.jsonl';old.write_text('{"time":"2026-11-27","text":"時刻不明"}\n','utf-8')
            with self.assertRaises(ValueError):export_srt(old,Path(tmp)/'old.srt')

    def test_no_transcript_logging_keeps_caption_only_in_ram(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=SubtitleSession(tmp,'private',dict(live_enabled=False),can_persist=lambda:False)
            s.start('id','host_a','秘密');s.end('id');s.close()
            self.assertFalse(s.journal.exists());self.assertFalse(s.srt.exists())

    def test_write_failure_never_reaches_audio_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp)
            with patch('pathlib.Path.open',side_effect=OSError('disk full')):
                with playback_scope(s,'host_a','本文','test',wav()):audio_started();audio_ended()
                s.queue.join()
            self.assertGreater(s.errors,0);self.assertTrue(s.persist_failed)

    def test_queue_is_bounded_if_writer_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=SubtitleSession(tmp,'bounded',dict(max_queue=32),start_worker=False)
            for i in range(2000):s.start(str(i),'host_a','本文');s.end(str(i))
            self.assertEqual(s.queue.qsize(),32);self.assertGreater(s.dropped,0)
            self.assertFalse(s.active);s.close()

    def test_live_toggle_never_disables_srt(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp);s.command('on');s.start('1','host_a','本文',2)
            self.assertIsNotNone(s.snapshot()['caption']);s.command('off')
            self.assertIsNone(s.snapshot()['caption']);self.now+=2;s.end('1');self.rows(s)
            self.assertIn('本文',s.srt.read_text('utf-8'))

    def test_invalid_config_and_disabled_mode_start_no_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            for config in ({'port':80},{'x':-1},{'font_size':5},{'offset_seconds':float('nan')}):
                with self.assertRaises(ValueError):SubtitleSession(tmp,'bad',config)
            self.assertIsNone(setup_subtitles(tmp,SimpleNamespace(),{'subtitles':{'enabled':False}},SimpleNamespace()))

    def test_thirty_five_minute_session_has_bounded_live_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.make(tmp)
            for i in range(420):
                self.now=100+i*5;s.start(str(i),'host_a' if i%2==0 else 'host_b','模擬実況',3)
                self.now+=3;s.end(str(i))
                # Backpressure only in test producer, never in production hooks.
                if i%100==0:s.queue.join()
                self.assertLessEqual(len(s.active),3);self.assertLessEqual(s.queue.qsize(),2048)
            rows=self.rows(s)
            self.assertEqual(sum(r['event']=='start' for r in rows),420)
            self.assertEqual(s.dropped,0);self.assertEqual(s.srt.read_text('utf-8').count(' --> '),420)


class SubtitlePTTBridgeTests(TestCase):
    def test_existing_recognition_event_is_shared_once_without_another_asr(self):
        from microphone_integration import MicrophoneBridge
        from microphone import MicrophoneConfig
        from test_microphone_integration import FakeService
        from test_microphone import human
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            store=main.SessionStore(demo=False);store.subtitles=MagicMock()
            controls=main.Controls('test',store)
            bridge=MicrophoneBridge(tmp,MicrophoneConfig(enabled=True,echo_guard=False),controls,store,None,service_factory=FakeService)
            try:
                event=human('認識した文はそのまま');bridge._on_human(event)
                store.subtitles.human.assert_called_once_with(event)
                history=[];controls.consume(history)
                self.assertEqual(history[0]['text'],event.text)
            finally:bridge.stop()


class SubtitleBrowserTests(TestCase):
    def test_http_is_loopback_only_and_has_no_control_write_routes(self):
        from urllib.request import urlopen
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as tmp:
            s=SubtitleSession(tmp,'http',dict(save_srt=False))
            # OS-selected test port; production config never binds all interfaces.
            s.config['port']=0
            try:
                s.start_server();host,port=s.server.server_address
                self.assertEqual(host,'127.0.0.1')
                with urlopen(f'http://127.0.0.1:{port}/') as response:
                    html=response.read().decode('utf-8')
                    self.assertIn('background:transparent',html)
                    self.assertIn('caption.textContent=',html)
                    self.assertIn("host_a:'#b7f552',host_b:'#7edbff',host:'#ffe05b'",html)
                    self.assertIn('lines.length===2',html)
                s.start('x','host_b','<script>文字列のまま</script>',3)
                with urlopen(f'http://127.0.0.1:{port}/state') as response:
                    value=json.load(response)
                    self.assertEqual(value['caption']['speaker'],'host_b')
                    self.assertEqual(value['caption']['text'],'<script>文字列のまま</script>')
                    self.assertEqual(response.headers['Cache-Control'],'no-store')
                s.command('off')
                with urlopen(f'http://127.0.0.1:{port}/state') as response:
                    self.assertIsNone(json.load(response)['caption'])
                with self.assertRaises(HTTPError):urlopen(f'http://127.0.0.1:{port}/config.json')
            finally:s.close()

    def test_layout_controls_and_host_long_text_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            now=[100.];s=SubtitleSession(tmp,'layout',dict(save_srt=False),clock=lambda:now[0])
            try:
                s.command('position 120 810');s.command('size 48')
                s.human(SimpleNamespace(event_id='h',text='長い認識本文'*20,
                    recording_started_monotonic=90.,recording_ended_monotonic=95.,
                    asr_finished_monotonic=100.,source='player_microphone'))
                now[0]+=2
                state=s.snapshot();self.assertEqual(state['layout']['y'],810)
                self.assertEqual(state['layout']['font_size'],48)
                self.assertEqual(state['age_seconds'],2)
                for command in ('position -1 10','size 3','offset nan'):
                    with self.assertRaises(ValueError):s.command(command)
            finally:s.close()

    def test_server_failure_preserves_journaling(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SimpleNamespace(path=Path(tmp)/'test.jsonl',content_logging=True)
            with patch.object(SubtitleSession,'start_server',side_effect=OSError('port busy')):
                s=setup_subtitles(tmp,store,{},SimpleNamespace())
            self.assertIsNotNone(s)
            s.start('1','host_a','録音本文');time.sleep(.001);s.end('1');s.close()
            self.assertIn('録音本文',s.srt.read_text('utf-8'))

    def test_suspended_and_resumed_audio_is_segmented_and_linked_to_original_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            now=[100.];s=SubtitleSession(tmp,'segments',dict(live_enabled=False),clock=lambda:now[0])
            with playback_scope(s,'host_a','通常音声の途中をミュートしてから再開する','original',wav(4)):
                audio_started();now[0]=101;audio_ended(interrupted=True,played_seconds=1)
                self.assertFalse(s.active)
                now[0]=102;audio_started(offset_seconds=2);now[0]=104;audio_ended(played_seconds=4)
            s.close();rows=[json.loads(l) for l in s.journal.read_text('utf-8').splitlines()]
            starts=[r for r in rows if r['event']=='start']
            self.assertEqual([r['log_utterance_id'] for r in starts],['original','original'])
            self.assertEqual(starts[1]['utterance_id'],'original/segment-2')
            text=s.srt.read_text('utf-8')
            self.assertIn('00:00:00,000 --> 00:00:01,000',text)
            self.assertIn('00:00:02,000 --> 00:00:04,000',text)

    def test_stale_generation_never_shows_captions(self):
        from intervention import InterruptiblePlayback,GenerationGate,SessionMetrics
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            s=SubtitleSession(tmp,'stale',dict(live_enabled=False))
            store=main.SessionStore(demo=True);store.subtitles=s
            gate=GenerationGate();gate.advance()
            playback=InterruptiblePlayback(gate,SessionMetrics(tmp,'test'))
            result=main.emit_one('host_a','再生禁止',store,MagicMock(),None,
                main.PreparedTurn('再生禁止',wav(),generation=0),playback=playback)
            self.assertTrue(result.stale);self.assertFalse(s.active);s.close()
            self.assertNotIn('再生禁止',s.journal.read_text('utf-8'))

    def test_actual_interruptible_path_handles_ptt_mute_resume_and_interrupt(self):
        import numpy as np
        from intervention import InterruptiblePlayback,GenerationGate,SessionMetrics
        with tempfile.TemporaryDirectory() as tmp:
            now=[100.];s=SubtitleSession(tmp,'ptt_playback',dict(live_enabled=False),clock=lambda:now[0])
            gate=GenerationGate();box={};steps=[]
            class Stop(Exception):pass
            class Abort(Exception):pass
            class Stream:
                def __init__(self,**kwargs):self.kw=kwargs;box['stream']=self
                def __enter__(self):return self
                def __exit__(self,*args):pass
                def abort(self):self.kw['finished_callback']()
            sd=SimpleNamespace(OutputStream=Stream,CallbackStop=Stop,CallbackAbort=Abort)
            playback=InterruptiblePlayback(gate,SessionMetrics(tmp,'test'),sd_module=sd)
            def tick():
                steps.append(True);now[0]=100+len(steps)
                if len(steps)==1:
                    self.assertTrue(s.active);playback.duck.set()
                elif len(steps)==2:
                    self.assertFalse(s.active);playback.duck.clear()
                elif len(steps)==3:
                    self.assertTrue(s.active);gate.advance()
                out=np.zeros((4000,1),np.float32)
                try:box['stream'].kw['callback'](out,4000,None,None)
                except (Stop,Abort):pass
            with playback_scope(s,'host_a','途中は実際にミュートされる長めの元本文','audio-original',wav(4)):
                result=playback.play(wav(4),0,'host_a',on_tick=tick)
            self.assertTrue(result.interrupted);self.assertFalse(s.active);s.close()
            rows=[json.loads(l) for l in s.journal.read_text('utf-8').splitlines()]
            self.assertEqual(sum(r['event']=='start' for r in rows),2)
            self.assertTrue(all(r['log_utterance_id']=='audio-original' for r in rows if r['event']=='start'))

    def test_close_marks_pending_audio_interrupted_and_hides_live_caption(self):
        with tempfile.TemporaryDirectory() as tmp:
            now=[100.];s=SubtitleSession(tmp,'shutdown',{},clock=lambda:now[0])
            s.start('pending','host_a','終了時の発話',4);now[0]=101;s.close()
            self.assertIsNone(s.snapshot()['caption'])
            rows=[json.loads(l) for l in s.journal.read_text('utf-8').splitlines()]
            self.assertTrue(next(r for r in rows if r['event']=='end')['interrupted'])
            self.assertEqual(rows[-1]['event'],'session_end')

    def test_recording_marker_and_visibility_are_handled_at_console_input_time(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            s=SubtitleSession(tmp,'console',dict(live_enabled=True))
            controls=main.Controls('test',SimpleNamespace(subtitles=s))
            finished=threading.Event()
            values=iter(['recording start','subtitles off'])
            def read():
                try:return next(values)
                except StopIteration:finished.set();raise EOFError
            with patch('builtins.input',side_effect=read):
                controls.start_listener();self.assertTrue(finished.wait(1))
            self.assertFalse(s.live_enabled);self.assertTrue(controls.pending.empty());s.close()
            rows=[json.loads(l) for l in s.journal.read_text('utf-8').splitlines()]
            self.assertTrue(any(r['event']=='recording_start' for r in rows))

    def test_caption_failure_does_not_prevent_human_intervention(self):
        from microphone_integration import MicrophoneBridge
        from microphone import MicrophoneConfig
        from test_microphone_integration import FakeService
        from test_microphone import human
        with tempfile.TemporaryDirectory() as tmp,patch('main.ROOT',Path(tmp)):
            store=main.SessionStore(demo=False);store.subtitles=MagicMock()
            store.subtitles.human.side_effect=RuntimeError('display failed')
            controls=main.Controls('test',store)
            bridge=MicrophoneBridge(tmp,MicrophoneConfig(enabled=True,echo_guard=False),controls,store,None,service_factory=FakeService)
            try:
                bridge._on_human(human());history=[];controls.consume(history)
                self.assertEqual(len(history),1)
            finally:bridge.stop()

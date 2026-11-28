"""Playback-bound captions. No network API, ASR, or disk IO on audio hooks."""
from contextlib import contextmanager, closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import io
import json
import math
import queue
import sqlite3
import tempfile
import threading
import time
import wave

LABELS = {'host_a': 'Host A', 'host_b': 'Host B', 'host': 'Player'}
DEFAULTS = dict(enabled=True, live_enabled=True, save_srt=True, port=8770,
                x=80, y=850, width=1220, font_size=44, offset_seconds=0.0,
                host_hold_seconds=5.0, max_queue=2048)
_local = threading.local()


def safe_call(target, method, *args, **kwargs):
    """Optional captions must never propagate failures to playback/PTT."""
    if target is None:
        return None
    try:
        return getattr(target, method)(*args, **kwargs)
    except Exception:
        return None


@contextmanager
def playback_scope(target, speaker, text, utterance_id, wav):
    previous = getattr(_local, 'caption', None)
    duration = None
    if target is not None:
        try:
            with wave.open(io.BytesIO(wav), 'rb') as f:
                duration = f.getnframes() / f.getframerate()
        except Exception:
            pass
    _local.caption = dict(target=target, speaker=speaker, text=text,
                          base_id=utterance_id, duration=duration, segment=0,
                          active_id=None, offset=0)
    try:
        yield
    finally:
        _local.caption = previous


def audio_started(offset_seconds=0):
    item = getattr(_local, 'caption', None)
    if item:
        item['segment'] += 1
        uid = item['base_id'] if item['segment']==1 else f'{item["base_id"]}/segment-{item["segment"]}'
        item['active_id'] = uid
        item['offset'] = offset_seconds
        text, duration = item['text'], item['duration']
        if offset_seconds and duration:
            first = min(len(text), int(len(text)*offset_seconds/duration))
            text = '［再開・本文範囲は推定］' + text[first:]
            duration = max(.001, duration-offset_seconds)
        safe_call(item['target'], 'start', uid, item['speaker'], text,
                  expected_seconds=duration, log_utterance_id=item['base_id'])


def audio_ended(interrupted=False, played_seconds=None):
    item = getattr(_local, 'caption', None)
    if item and item['active_id'] is not None:
        played = None if played_seconds is None else max(0, played_seconds-item['offset'])
        safe_call(item['target'], 'end', item['active_id'], interrupted=interrupted, played_seconds=played)
        item['active_id'] = None


def timestamp(seconds):
    ms = max(0, round(seconds * 1000))
    hours, ms = divmod(ms, 3600000)
    minutes, ms = divmod(ms, 60000)
    seconds, ms = divmod(ms, 1000)
    return f'{hours:02}:{minutes:02}:{seconds:02},{ms:03}'


def export_srt(journal, destination, *, offset_seconds=None):
    """Disk-backed sort/sweep: late ASR and overlapping speakers remain ordered.

    This dedicated timing journal is required. Old conversation logs without
    playback times are deliberately rejected rather than given invented times.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive output avoids overwriting recordings/subtitles from another run.
    count = 0
    with tempfile.TemporaryDirectory(prefix='host_a-srt-') as temp, \
            closing(sqlite3.connect(str(Path(temp) / 'cues.db'))) as db:
        db.executescript('CREATE TABLE cues(id TEXT PRIMARY KEY, speaker TEXT, text TEXT, start REAL, end REAL);'
                         'CREATE TABLE pending(id TEXT PRIMARY KEY, data TEXT);')
        origin = None
        offset = 0.0
        have_header = False
        with Path(journal).open(encoding='utf-8') as source:
            for line in source:
                try:
                    item = json.loads(line)
                except (ValueError, TypeError):
                    continue  # Recover a log whose last write was interrupted.
                kind = item.get('event')
                if kind == 'session':
                    have_header = True
                    origin = float(item['origin_monotonic'])
                    offset = float(item.get('offset_seconds', 0))
                elif kind == 'recording_start':
                    origin = float(item['monotonic'])
                elif kind == 'offset':
                    offset = float(item['seconds'])
                elif kind == 'start':
                    db.execute('INSERT OR REPLACE INTO pending VALUES(?,?)',
                               (item['utterance_id'], json.dumps(item, ensure_ascii=False)))
                elif kind == 'end':
                    row = db.execute('SELECT data FROM pending WHERE id=?', (item['utterance_id'],)).fetchone()
                    if not row:
                        continue
                    start = json.loads(row[0])
                    text = start['text']
                    if item.get('interrupted'):
                        expected = start.get('expected_seconds')
                        played = item.get('played_seconds')
                        if played is None:
                            played = max(0, item['monotonic'] - start['monotonic'])
                        if expected and played > 0:
                            # Exact word boundaries are unavailable. Only an
                            # original-text prefix is used; never paraphrase ASR.
                            length = min(len(text), int(len(text) * min(1, played / expected)))
                            text = text[:length] + '［中断・本文範囲は推定］' if length else ''
                        else:
                            text = '［発話中断・本文範囲不明］'
                    if text and item['monotonic'] > start['monotonic']:
                        db.execute('INSERT OR REPLACE INTO cues VALUES(?,?,?,?,?)',
                                   (item['utterance_id'], start['speaker'], text,
                                    start['monotonic'], item['monotonic']))
                    db.execute('DELETE FROM pending WHERE id=?', (item['utterance_id'],))
                elif kind == 'human':
                    if item['end'] > item['start'] and item['text']:
                        db.execute('INSERT OR REPLACE INTO cues VALUES(?,?,?,?,?)',
                                   (item['utterance_id'], 'host', item['text'], item['start'], item['end']))
        if not have_header or origin is None:
            db.close()
            raise ValueError('発話時刻付き字幕journalではありません。旧ログの時刻から発声時刻は復元できません。')
        if offset_seconds is not None:
            offset = float(offset_seconds)
        if not math.isfinite(offset):
            raise ValueError('Offset must be finite')
        # Millisecond quantization BEFORE sweep also removes rounded overlaps.
        db.execute('UPDATE cues SET start=MAX(0,ROUND((start-?+?)*1000)), end=MAX(0,ROUND((end-?+?)*1000))',
                   (origin, offset, origin, offset))
        db.execute('DELETE FROM cues WHERE end<=start')
        db.execute('CREATE INDEX cue_start ON cues(start)')
        db.execute('CREATE INDEX cue_end ON cues(end)')
        # A sweep with SQL-held active records avoids retaining all session text
        # in RAM. Simultaneous PTT/AI is one combined cue, never overlapping SRT.
        edges = db.execute('SELECT start FROM cues UNION SELECT end FROM cues ORDER BY 1')
        previous = None
        with destination.open('x', encoding='utf-8', newline='\n') as output:
            for (boundary,) in edges:
                if previous is not None and boundary > previous:
                    active = db.execute('SELECT speaker,text FROM cues WHERE start<=? AND end>=? ORDER BY start,id',
                                        (previous, boundary))
                    texts = [f'{LABELS.get(s, s)}：{t.replace(chr(10), " ").replace(chr(13), " ")}' for s, t in active]
                    if texts:
                        count += 1
                        output.write(f'{count}\n{timestamp(previous / 1000)} --> {timestamp(boundary / 1000)}\n'
                                     + '\n'.join(texts) + '\n\n')
                previous = boundary
        db.close()
    return count


class SubtitleSession:
    def __init__(self, root, session, config=None, *, clock=time.monotonic,
                 can_persist=lambda: True, start_worker=True):
        self.config = DEFAULTS | (config or {})
        self._validate()
        self.root = Path(root)
        self.clock = clock
        self.can_persist = can_persist
        self.origin = clock()
        # Session IDs include microseconds; the suffix keeps independent runs safe.
        self.session = session
        self.journal = self.root / 'subtitles' / f'{session}.jsonl'
        self.srt = self.root / 'subtitles' / f'{session}.srt'
        self.queue = queue.Queue(maxsize=self.config['max_queue'])
        self.lock = threading.RLock()
        self.active = {}  # At most one current utterance per known speaker.
        self.host = None
        self.enabled = self.config['enabled']
        self.live_enabled = self.config['live_enabled']
        self.errors = 0
        self.dropped = 0
        self.closed = False
        self.recording_origin = self.origin
        self.offset = self.config['offset_seconds']
        self.server = None
        self.worker = None
        self.persist_failed = False
        self.stop_event = threading.Event()
        self.enqueue(dict(event='session', origin_monotonic=self.origin,
                          wall_time=datetime.now().astimezone().isoformat(),
                          offset_seconds=self.offset, session=session,
                          timing_basis='host audio-device start/stop; not sample-accurate DAC timing'))
        if start_worker:
            self.worker = threading.Thread(target=self._work, name='subtitle-journal', daemon=True)
            self.worker.start()

    def _validate(self):
        for name in ('enabled', 'live_enabled', 'save_srt'):
            if type(self.config[name]) is not bool:
                raise ValueError('subtitles.' + name + ' must be boolean')
        for name, low, high in [('port',1024,65535), ('x',0,1919), ('y',0,1079),
                                ('width',200,1920), ('font_size',16,96), ('max_queue',32,8192)]:
            value = self.config[name]
            if type(value) is not int or not low <= value <= high:
                raise ValueError('Invalid subtitles.' + name)
        for name in ('offset_seconds', 'host_hold_seconds'):
            value = self.config[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError('Invalid subtitles.' + name)
        if not 0.1 <= self.config['host_hold_seconds'] <= 30:
            raise ValueError('Invalid host subtitle hold time')

    def enqueue(self, item):
        if self.closed or not self.enabled:
            return
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            self.dropped += 1

    def _write(self, item):
        if self.persist_failed or not self.config['save_srt']:
            return
        try:
            if not self.can_persist():
                return
            self.journal.parent.mkdir(parents=True, exist_ok=True)
            with self.journal.open('a', encoding='utf-8') as f:
                f.write(json.dumps(item, ensure_ascii=False) + '\n')
        except Exception:
            self.errors += 1
            self.persist_failed = True

    def _work(self):
        while not self.stop_event.is_set() or not self.queue.empty():
            try:
                item = self.queue.get(timeout=.1)
            except queue.Empty:
                continue
            self._write(item)
            self.queue.task_done()

    def start(self, uid, speaker, text, expected_seconds=None, log_utterance_id=None):
        if not self.enabled or self.closed or speaker not in LABELS:
            return
        now = self.clock()
        with self.lock:
            self.active[speaker] = dict(utterance_id=uid, speaker=speaker, text=text,
                                        started=now, expected_seconds=expected_seconds)
        self.enqueue(dict(event='start', utterance_id=uid, speaker=speaker, text=text,
                          monotonic=now, expected_seconds=expected_seconds,
                          log_utterance_id=log_utterance_id or uid))

    def end(self, uid, interrupted=False, played_seconds=None):
        now = self.clock()
        with self.lock:
            for speaker, item in list(self.active.items()):
                if item['utterance_id'] == uid:
                    del self.active[speaker]
        self.enqueue(dict(event='end', utterance_id=uid, monotonic=now,
                          interrupted=bool(interrupted), played_seconds=played_seconds))

    def human(self, event):
        if not self.enabled or self.closed:
            return
        with self.lock:
            now = self.clock()
            self.host = dict(speaker='host', text=event.text, utterance_id=event.event_id,
                             started=now, expected_seconds=self.config['host_hold_seconds'],
                             until=now + self.config['host_hold_seconds'])
        self.enqueue(dict(event='human', utterance_id=event.event_id, speaker='host', text=event.text,
                          start=event.recording_started_monotonic, end=event.recording_ended_monotonic,
                          asr_finished=event.asr_finished_monotonic, source=event.source))

    def snapshot(self):
        now = self.clock()
        with self.lock:
            item = None
            if self.enabled and self.live_enabled and not self.closed:
                if self.host and self.host['until'] > now:
                    item = dict(self.host)
                elif self.active:
                    item = dict(max(self.active.values(), key=lambda x: x['started']))
                    # Stale stream protection if a caller dies without finally.
                    if now - item['started'] > (item.get('expected_seconds') or 120) + 3:
                        item = None
            return dict(caption=item, layout={k:self.config[k] for k in ('x','y','width','font_size')},
                        labels=LABELS, colors=self.config.get('colors',{}), errors=self.errors, dropped=self.dropped,
                        age_seconds=0 if item is None else max(0, now-item.get('started',now)))

    def command(self, value):
        parts = value.split()
        if parts == ['on']:
            self.live_enabled = True
        elif parts == ['off']:
            self.live_enabled = False
        elif len(parts) == 2 and parts[0] == 'offset':
            seconds = float(parts[1])
            if not math.isfinite(seconds):
                raise ValueError('Offset must be finite')
            self.offset = seconds
            self.enqueue(dict(event='offset', seconds=seconds))
        elif len(parts) == 3 and parts[0] == 'position':
            x, y = int(parts[1]), int(parts[2])
            if not 0<=x<=1919 or not 0<=y<=1079:
                raise ValueError('Position outside canvas')
            self.config.update(x=x,y=y)
        elif len(parts) == 2 and parts[0] == 'size':
            size = int(parts[1])
            if not 16<=size<=96:
                raise ValueError('Font size outside 16..96')
            self.config['font_size'] = size
        elif parts != ['status']:
            raise ValueError('subtitles on/off/status/offset <秒>/position <x> <y>/size <px>')
        return dict(live_enabled=self.live_enabled, offset_seconds=self.offset,
                    srt=str(self.srt), errors=self.errors, dropped=self.dropped)

    def recording_start(self):
        self.recording_origin = self.clock()
        self.enqueue(dict(event='recording_start', monotonic=self.recording_origin))

    def start_server(self):
        session = self
        html = (Path(__file__).parent / 'subtitle_overlay.html').read_bytes()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.split('?',1)[0] == '/':
                    body = html
                    content_type = 'text/html; charset=utf-8'
                elif self.path.split('?',1)[0] == '/state':
                    body = json.dumps(session.snapshot(), ensure_ascii=False).encode('utf-8')
                    content_type = 'application/json; charset=utf-8'
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(('127.0.0.1', self.config['port']), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=lambda:self.server.serve_forever(poll_interval=.05),
                         name='subtitle-http', daemon=True).start()

    def close(self):
        if self.closed:
            return
        for item in list(self.active.values()):
            self.end(item['utterance_id'], interrupted=True)
        self.enqueue(dict(event='session_end', monotonic=self.clock(),
                          errors=self.errors, dropped=self.dropped))
        self.closed = True
        self.stop_event.set()
        if self.worker:
            self.worker.join(timeout=3)
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        # Disk errors are isolated here too. Journal can be exported later.
        if self.worker and self.worker.is_alive():
            self.errors += 1
            return
        if self.config['save_srt'] and self.journal.exists() and self.can_persist():
            try:
                export_srt(self.journal, self.srt)
            except Exception:
                self.errors += 1


def setup_subtitles(root, store, config, args):
    raw = dict(config.get('subtitles', {}))
    if getattr(args, 'subtitles', None) is not None:
        raw['enabled'] = args.subtitles
    if getattr(args, 'subtitle_offset', None) is not None:
        raw['offset_seconds'] = args.subtitle_offset
    if not raw.get('enabled', True):
        return None
    try:
        session = SubtitleSession(root, store.path.stem, raw, can_persist=lambda: store.content_logging)
    except Exception as error:
        print(f'[字幕を起動できません・実況継続: {type(error).__name__}]', flush=True)
        return None
    try:
        session.start_server()
        print(f'[字幕ブラウザ: http://127.0.0.1:{session.config["port"]}/]', flush=True)
    except Exception as error:
        session.errors += 1
        print(f'[字幕表示サーバーを起動できません・SRTは継続: {type(error).__name__}]', flush=True)
    return session

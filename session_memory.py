"""Bounded, session-only evidence ledger. Never upgrades AI guesses to facts."""
from collections import Counter,deque
from datetime import datetime
import json
from pathlib import Path
import re
import threading
import time

OUTCOMES={'game_over','boss_defeated','stage_clear','game_clear'}
PROGRESS=re.compile(r'クリア|撃破|倒し|倒した|勝っ|勝利|負け|死亡|死ん|ゲームオーバー|ステージ|ボス|到達|実績|失敗|成功|終わった|進捗|面まで|面に')


class SessionMemory:
    def __init__(self,config=None,*,path=None,can_persist=None):
        config=config or {}
        defaults={'max_events':120,'max_bytes':32768,'context_events':12,'context_bytes':4096}
        if not isinstance(config,dict) or set(config)-set(defaults):raise ValueError('Invalid session_memory settings')
        self.limits=defaults|config
        for key,low,high in [('max_events',1,1000),('max_bytes',1024,512000),('context_events',1,120),('context_bytes',512,16000)]:
            value=self.limits[key]
            if type(value) is not int or not low<=value<=high:raise ValueError('Invalid session_memory.'+key)
        self.path=Path(path) if path else None;self.can_persist=can_persist or (lambda:True)
        self.lock=threading.RLock();self.events=[];self.counts=Counter();self.dropped=0
        self.seen=set();self.seen_order=deque();self.last_persist_error=None

    @staticmethod
    def _size(data):return len(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode('utf-8'))

    def _snapshot(self,events=None):
        return {'scope':'past_session_records_not_live_observation','record_counts':dict(self.counts),
            'count_meaning':'記録の件数。死亡回数・撃破総数ではない。','dropped_records':self.dropped,
            'events':self.events if events is None else events}

    def _evict_index(self,events):
        def rank(index):
            event=events[index]
            if not event['major']:return 0
            if event['source_kind']=='player_report':return 1
            return 2 if any(e['type']==event['type'] for e in events[index+1:]) else 3
        return min(range(len(events)),key=rank)

    def _add(self,event):
        with self.lock:
            key=event['id']
            if key in self.seen:return False
            self.seen.add(key);self.seen_order.append(key)
            while len(self.seen_order)>self.limits['max_events']*4:self.seen.discard(self.seen_order.popleft())
            self.counts[event['source_kind']+'/'+event['type']]+=1
            self.events.append(event)
            while self.events and (len(self.events)>self.limits['max_events'] or self._size(self._snapshot())>self.limits['max_bytes']):
                self.events.pop(self._evict_index(self.events));self.dropped+=1
            if self.path is not None and self.can_persist():
                try:
                    self.path.parent.mkdir(parents=True,exist_ok=True)
                    temporary=self.path.with_suffix('.json.tmp')
                    temporary.write_text(json.dumps(self._snapshot(),ensure_ascii=False,separators=(',',':')),'utf-8')
                    temporary.replace(self.path)
                except OSError as error:self.last_persist_error=type(error).__name__
            return True

    def remember_visual(self,event):
        if event.get('confirmed') is not True or event.get('type') not in OUTCOMES or event.get('basis')!='explicit_on_screen_text':return False
        kind=event['type'];evidence=event.get('evidence') or []
        return self._add({'id':f"visual:{event.get('observation_id')}:{kind}",
            'source_kind':'visual_confirmed','type':kind,'major':True,
            'at':str(event.get('captured_at','時刻未記録'))[:80],
            'basis':'モデルの明瞭な画面文字と検査条件の一致。独立OCR確認ではない。',
            'evidence':[str(e)[:200] for e in evidence[:3]]})

    def remember_human(self,text,*,source='player_console',event_id=None,at=None):
        if not isinstance(text,str) or not text.strip():return False
        return self._add({'id':'human:'+str(event_id or time.time_ns())[:160],
            'source_kind':'player_report','type':'player_statement','major':bool(PROGRESS.search(text)),
            'at':str(at or datetime.now().astimezone().isoformat(timespec='milliseconds'))[:80],
            'input_source':source,'basis':'本人の申告。画面で確認した事実とは区別する。','text':text[:600]})

    def snapshot(self):
        with self.lock:return json.loads(json.dumps(self._snapshot(),ensure_ascii=False))

    def context(self):
        with self.lock:
            if not self.counts:return None
            selected=list(self.events)
            while selected and (len(selected)>self.limits['context_events'] or self._size(self._snapshot(selected))>self.limits['context_bytes']):
                selected.pop(self._evict_index(selected))
            return json.loads(json.dumps(self._snapshot(selected),ensure_ascii=False))

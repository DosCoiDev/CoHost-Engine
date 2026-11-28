"""Accelerated production-scheduler simulation. No real capture, SDK or audio."""
from datetime import datetime,timedelta,timezone
import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from vision import VisionConfig,VisionService,VisionJournal,validate_analysis
from session_memory import SessionMemory
from window_capture import CapturedFrame,WindowInfo,CaptureError


class FakeClock:
    def __init__(self):self.now=1000.
    def __call__(self):return self.now
    def iso(self):return (datetime(2026,11,27,tzinfo=timezone.utc)+timedelta(seconds=self.now-1000)).isoformat()


class Journal:
    def __init__(self,memory):self.records=[];self.memory=memory;self.latest=None
    def current(self,value):self.latest=value
    def log(self,kind,**values):
        self.records.append({'event':kind,**values})
        if kind=='game_event':self.memory.remember_visual(values)


def run_simulation(seconds=7200,max_calls=0):
    clock=FakeClock();memory=SessionMemory();journal=Journal(memory)
    requests=[];window_available=[True];factory_calls=[0];active=[0];maximum=[0]
    class Source:
        def __init__(self):self.cancelled=False
        def cancel(self):self.cancelled=True
        def capture(self):
            if self.cancelled or not window_available[0]:raise CaptureError('MOCK selected window unavailable')
            return CapturedFrame(b'\xff\xd8MOCK_ONLY',960,540,clock(),clock.iso(),WindowInfo(123,456,'SampleGame MOCK'))
    def source_factory():
        factory_calls[0]+=1
        if factory_calls[0]<=2 or not window_available[0]:raise CaptureError('MOCK named window missing')
        return Source()
    def analyze(frame):
        requests.append(clock());number=len(requests)
        active[0]+=1;maximum[0]=max(maximum[0],active[0])
        try:
            if number==5:raise TimeoutError('MOCK timeout')
            if number==6:
                error=RuntimeError('MOCK rate limit');error.response=SimpleNamespace(headers={'Retry-After':'23'})
                raise error
            payload={'scene':'combat','description':'合成テスト画面。実ゲームの観測ではない。','event':'none','enemy_count':2}
            if number in (10,150,300,500):
                event,text,scene={10:('stage_clear','STAGE CLEAR','menu'),150:('boss_defeated','BOSS DEFEATED','combat'),
                                  300:('game_over','GAME OVER','game_over'),500:('game_clear','GAME CLEAR','menu')}[number]
                payload.update(event=event,on_screen_text=text,visual_evidence=[text],event_text_clear=True,scene=scene)
            return validate_analysis(payload,'MOCK'),{'prompt_tokens':100,'completion_tokens':20,'total_tokens':120}
        finally:active[0]-=1
    service=VisionService(VisionConfig(interval_seconds=10,max_calls_per_session=max_calls),journal,
        clock=clock,capture_factory=source_factory,analyzer_factory=lambda:SimpleNamespace(analyze=analyze,close=lambda:None))
    service.set_enabled(True)
    paused_checks=0;max_pending=0
    for second in range(seconds+1):
        clock.now=1000.+second
        if second==200:memory.remember_human('合成試験の本人申告：ステージ1をクリアした。',event_id='mock-human-1',at=clock.iso())
        if second==900:service.set_paused(True)
        if second==1080:service.set_paused(False)
        if second==1800:window_available[0]=False
        if second==1860:window_available[0]=True
        if second==3600:service.set_enabled(False)
        if second==3840:service.set_enabled(True)
        before=len(requests);inactive=service.paused or not service.requested
        service.capture_step();max_pending=max(max_pending,service.pending.qsize());service.analysis_step()
        if inactive:
            assert len(requests)==before;paused_checks+=1
    status=service.status();clock.now+=46
    expired=service.store.get() is None
    past=memory.context();snapshot=memory.snapshot()
    assert maximum[0]<=1 and max_pending<=1
    assert status['usage_totals']['total_tokens']==service.successes*120
    if max_calls:assert service.calls==max_calls and len(requests)==max_calls
    elif seconds>=7200:
        assert service.calls>100
        assert any(e['type']=='stage_clear' for e in snapshot['events'])
        assert any(e['source_kind']=='player_report' for e in snapshot['events'])
        assert expired and past
    report={'simulation_seconds':seconds,'interval_seconds':10,'max_calls_per_session':max_calls,
        'status':status,'window_factory_attempts':factory_calls[0],'max_parallel_analyses':maximum[0],
        'max_pending_images':max_pending,'pause_or_off_ticks_without_requests':paused_checks,
        'observation_expired_after_ttl':expired,'session_memory_retained':snapshot,
        'retry_delays':[r['retry_seconds'] for r in journal.records if r['event']=='vision_error'],
        'actual_external_api_calls':0,'usage_is_synthetic':True,'real_window_capture':False}
    service.stop()
    return report


def main():
    p=argparse.ArgumentParser();p.add_argument('--seconds',type=int,default=7200)
    p.add_argument('--max-calls',type=int,default=0);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if args.seconds<1 or args.max_calls<0:p.error('seconds must be positive and max-calls nonnegative')
    report=run_simulation(args.seconds,args.max_calls)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n','utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='session_memory_retained'},ensure_ascii=False))


if __name__=='__main__':main()

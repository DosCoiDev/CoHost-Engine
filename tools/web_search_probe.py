"""One explicitly requested search; default mock, --live makes one Responses call."""
from pathlib import Path
from datetime import datetime
import argparse,json,sys,time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from web_search import SearchClient,configuration,explicit_intent,contains_secret

ROOT=Path(__file__).resolve().parents[1]


def run(request,*,live=False,game=None):
    if not explicit_intent(request) or contains_secret(request):
        print('本人の明示的な検索依頼だけを指定してください。');return 2
    raw=json.loads((ROOT/'config.json').read_text('utf-8'))
    cfg=configuration(raw.get('web_search',{}))
    # Only explicit --game supplies a game hint for this self-contained probe.
    start=time.monotonic();code=0
    report=dict(real_api=live,request=request,game=game,model=cfg['model'],maximum_responses_requests=1,
                maximum_builtin_tool_calls=cfg['max_tool_calls'],actual_requests=0)
    try:
        if live:
            report['actual_requests']=1
            output=SearchClient(cfg,game).run(request)
        else:
            output=dict(text='これはMockの検索結果や。実際のゲーム仕様を調べた結果ではないで。',
                spoken='これはMockの検索結果や。実際のゲーム仕様を調べた結果ではないで。',
                sources=[dict(url='https://example.com/mock',title='Mock資料',provenance='unverified')],
                usage=None,tool_calls=0)
        report.update(success=True,result=output)
        print(output['spoken'])
        for s in output['sources']:print('出典: '+s['title']+' '+s['url'])
    except Exception as e:
        report.update(success=False,error_type=type(e).__name__,status_code=getattr(e,'status_code',None),
                      usage=getattr(e,'usage',None),tool_calls=getattr(e,'tool_calls',None))
        # No upstream messages/headers/request bodies; they can contain secrets.
        print('検索接続試験: '+type(e).__name__+' / status='+str(getattr(e,'status_code',None)));code=1
    report['elapsed_seconds']=time.monotonic()-start
    folder=ROOT/'logs/web_search_validation_20261127';folder.mkdir(parents=True,exist_ok=True)
    path=folder/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_probe.json')
    with path.open('x',encoding='utf-8') as f:json.dump(report,f,ensure_ascii=False,indent=2)
    print('検証記録: '+str(path))
    return code


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request',required=True)
    parser.add_argument('--game')
    parser.add_argument('--live',action='store_true',help='Explicitly permit one real Responses API call')
    args=parser.parse_args()
    raise SystemExit(run(args.request,live=args.live,game=args.game))

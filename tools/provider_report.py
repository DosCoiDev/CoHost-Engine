"""Compute provider latency/token and real playback-gap statistics, never prices."""
from pathlib import Path
from collections import Counter
import argparse,json,math,statistics,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def stats(values):
    values=sorted(values)
    return dict(count=len(values),median=None if not values else statistics.median(values),
                p95=None if not values else values[max(0,math.ceil(len(values)*.95)-1)])


def summarize(paths,dialogue_only=False):
    models={};gaps=[];audio_starts=audio_ends=fallbacks=0;modes=set()
    for path in paths:
        with Path(path).open(encoding='utf-8') as f:
            for line in f:
                try:r=json.loads(line)
                except ValueError:continue
                kind=r.get('event')
                if kind=='session':modes.add(r.get('mode','unspecified'))
                if kind=='fallback':fallbacks+=1
                if kind=='audio_end':audio_ends+=1
                if kind=='audio_start':
                    audio_starts+=1
                    if r.get('turn_change') and r.get('gap_seconds') is not None:gaps.append(r['gap_seconds'])
                if kind not in ('request_start','request_result','request_error'):continue
                if dialogue_only and r.get('speaker')=='summary':continue
                key=(r['provider'],r['model'])
                m=models.setdefault(key,dict(logical_requests=0,successes=0,errors=Counter(),
                    response_seconds=[],ttft_seconds=[],usage=Counter(),fallback_requests=0,
                    truncations=0,sdk_max_retries=set()))
                if kind=='request_start':
                    m['logical_requests']+=1;m['fallback_requests']+=bool(r.get('fallback'))
                    m['sdk_max_retries'].add(r.get('sdk_max_retries',0))
                elif kind=='request_result':
                    m['successes']+=1;m['response_seconds'].append(r['elapsed_seconds'])
                    if r.get('ttft_seconds') is not None:m['ttft_seconds'].append(r['ttft_seconds'])
                    m['truncations']+=bool(r.get('truncated'))
                    m['usage'].update(r.get('usage') or {})
                else:
                    m['errors'][f'{r.get("error_type")}/HTTP{r.get("status_code")}']+=1
                    m['usage'].update(r.get('usage') or {})
    output=[]
    for (provider,model),m in models.items():
        output.append(dict(provider=provider,model=model,logical_requests=m['logical_requests'],
            successes=m['successes'],errors=dict(m['errors']),response_seconds=stats(m['response_seconds']),
            ttft_seconds=stats(m['ttft_seconds']),usage=dict(m['usage']),
            fallback_requests=m['fallback_requests'],truncations=m['truncations'],
            sdk_max_retries=sorted(m['sdk_max_retries'])))
    return dict(models=output,fallbacks=fallbacks,playback_gap_seconds=stats(gaps),
                audio_starts=audio_starts,audio_ends=audio_ends,modes=sorted(modes),
                notes=['Non-streaming: TTFT is not measured.',
                       'Requests count SDK invocations, not hidden SDK HTTP retries.',
                       'Token counters alone do not determine billed cost.'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('logs',type=Path,nargs='+')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--dialogue-only',action='store_true',help='Exclude the existing end-of-session OpenAI summary')
    args=parser.parse_args();result=summarize(args.logs,dialogue_only=args.dialogue_only)
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        with args.output.open('x',encoding='utf-8') as f:f.write(text+'\n')
    print(text)

if __name__=='__main__':main()

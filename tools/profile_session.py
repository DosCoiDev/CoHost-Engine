"""Run the unmodified CLI arguments, instrumenting generation/TTS/playback only."""
from pathlib import Path
import sys,time,json,threading,io,hashlib
from datetime import datetime
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
import soundfile as sf
import numpy as np
from intervention import InterruptiblePlayback

stamp=datetime.now().strftime('%Y%m%d_%H%M%S')
path=main.ROOT/'runtime'/'logs'/f'{stamp}_validation_metrics.json'
path.parent.mkdir(parents=True,exist_ok=True)
records=[];waves={};lock=threading.Lock();start=time.perf_counter();api_metrics=None;provider_metrics=None
def record(kind,started,**values):
    payload={'kind':kind,'start_s':round(started-start,4),
        'elapsed_s':round(time.perf_counter()-started,4),**values}
    with lock:records.append(payload)
    print('[計測] '+json.dumps(payload,ensure_ascii=False),flush=True)

reply=main.OpenAIDuo.reply

def private_error(owner,error):
    metrics=vars(owner).get('session_metrics')
    return metrics.error_text(error) if metrics is not None else main.safe_error(error)
def measured_reply(self,speaker,history,topic,*args,**kwargs):
    global api_metrics,provider_metrics
    api_metrics=vars(self).get('session_metrics')
    if api_metrics is not None:api_metrics.enabled=True
    t=time.perf_counter()
    try:
        text=reply(self,speaker,history,topic,*args,**kwargs)
        router=vars(self).get('provider_router')
        if router is not None:provider_metrics=router.metrics
        used=(getattr(router.local,'last_result',{}) if router is not None else
              dict(provider='openai',model=self.model,fallback=False))
        record('llm',t,speaker=speaker,characters=len(text),**used);return text
    except Exception as e:
        record('llm',t,speaker=speaker,error=private_error(self,e));raise
main.OpenAIDuo.reply=measured_reply
synthesize=main.Voicevox.synthesize
def measured_synthesis(self,speaker,text):
    t=time.perf_counter()
    try:
        wav=synthesize(self,speaker,text);info=sf.info(io.BytesIO(wav))
        audio,sr=sf.read(io.BytesIO(wav),dtype='float32')
        meta={'speaker':speaker,'characters':len(text),'wav_seconds':round(info.duration,4),
            'sample_rate':sr,'peak':round(float(np.max(np.abs(audio))),5)}
        waves[hashlib.sha256(wav).hexdigest()]=meta
        record('tts',t,**meta);return wav
    except Exception as e:
        record('tts',t,speaker=speaker,error=private_error(self,e));raise
main.Voicevox.synthesize=measured_synthesis
play=main.Voicevox.play
def measured_play(wav):
    t=time.perf_counter();meta=waves[hashlib.sha256(wav).hexdigest()]
    try:play(wav);record('play',t,**meta)
    except Exception as e:record('play',t,**meta,error=main.safe_error(e));raise
main.Voicevox.play=staticmethod(measured_play)
interruptible_play=InterruptiblePlayback.play

def measured_interruptible(self,wav,generation,speaker,human_id=None,on_tick=None,text=''):
    t=time.perf_counter()
    info=sf.info(io.BytesIO(wav))
    try:
        result=interruptible_play(self,wav,generation,speaker,human_id,on_tick,text)
        if not result.stale:
            record('play',t,speaker=speaker,wav_seconds=round(info.duration,4),
                generation=generation,human_id=human_id,interrupted=result.interrupted,
                played_seconds=round(result.played_seconds,4))
        return result
    except Exception as e:
        record('play',t,speaker=speaker,error=self.metrics.error_text(e));raise
InterruptiblePlayback.play=measured_interruptible
try:
    code=main.run(main.cli())
finally:
    plays=sorted((r for r in records if r['kind']=='play'),key=lambda r:r['start_s'])
    gaps=[round(b['start_s']-a['start_s']-a['elapsed_s'],4) for a,b in zip(plays,plays[1:])]
    result={'cli':sys.argv[1:],'records':records,'playback_gaps_seconds':gaps,
        'playback_count':len(plays),'speaker_sequence':[r['speaker'] for r in plays],
        'failures':[r for r in records if 'error' in r]}
    usage_records=[]
    if api_metrics is not None and api_metrics.path.is_file():
        usage_records=[row for line in api_metrics.path.read_text('utf-8').splitlines()
            if (row:=json.loads(line)).get('event')=='dialogue_api']
    if provider_metrics is not None and provider_metrics.path.is_file():
        result['provider_metrics_log']=str(provider_metrics.path)
        usage_records=[row for line in provider_metrics.path.read_text('utf-8').splitlines()
            if (row:=json.loads(line)).get('event')=='request_result']
    result['dialogue_api_usage']=usage_records
    inputs=sum((row.get('usage') or {}).get('prompt_tokens',(row.get('usage') or {}).get('input_tokens',0)) for row in usage_records)
    outputs=sum((row.get('usage') or {}).get('completion_tokens',(row.get('usage') or {}).get('output_tokens',0)) for row in usage_records)
    result['dialogue_token_totals']=dict(prompt_tokens=inputs,completion_tokens=outputs,total_tokens=inputs+outputs)
    result['token_totals_note']='Provider-native cache counters remain in usage records; totals are not a billing estimate.'
    path.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n','utf-8')
    print('計測記録: '+str(path),flush=True)
raise SystemExit(code)

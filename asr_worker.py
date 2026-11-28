"""Local-only ASR worker. No recording, audio files, or remote ASR requests."""
import sys,os,json,time,gc
from pathlib import Path


def emit(value):
    sys.stdout.write(json.dumps(value,ensure_ascii=False)+'\n');sys.stdout.flush()


def add_dlls(extra):
    paths=[Path(p) for p in extra]
    base=Path(sys.prefix)/'Lib/site-packages/nvidia'
    paths += [p for p in base.glob('*/bin') if p.is_dir()]
    handles=[]
    for path in paths:
        if path.is_dir():
            if hasattr(os,'add_dll_directory'):handles.append(os.add_dll_directory(str(path)))
            os.environ['PATH']=str(path)+os.pathsep+os.environ.get('PATH','')
    return handles


def main():
    header=json.loads(sys.stdin.buffer.readline(16000));cfg=header['config']
    handles=add_dlls(cfg.get('dll_directories',[]))
    import numpy as np
    import av
    import ctranslate2
    from faster_whisper import WhisperModel
    requested=cfg.get('device','auto');device='cuda' if requested=='auto' else requested
    fallback_reason=None
    def load(target):
        return WhisperModel(cfg['model'],device=target,compute_type='float16' if target=='cuda' else 'int8',
            cpu_threads=cfg.get('cpu_threads',4),num_workers=1,local_files_only=True)
    started=time.perf_counter()
    try:
        if device=='cuda' and ctranslate2.get_cuda_device_count()<1:raise RuntimeError('CUDA device unavailable')
        model=load(device)
    except Exception as error:
        if device=='cpu' or not cfg.get('cpu_fallback',True):raise
        fallback_reason=str(error)[:500];device='cpu';gc.collect();model=load(device)
    # Prime lazy CUDA/cuDNN initialization before reporting readiness. The dummy
    # buffer is generated in RAM and its transcript is discarded unconditionally.
    warm_started=time.perf_counter()
    try:
        segments,_=model.transcribe(np.zeros(16000,np.float32),language=cfg.get('language','ja'),
            beam_size=1,vad_filter=False,condition_on_previous_text=False)
        list(segments)
    except Exception as error:
        if device=='cpu' or not cfg.get('cpu_fallback',True):raise
        fallback_reason=str(error)[:500];del model;gc.collect();device='cpu';model=load('cpu')
    emit({'kind':'ready','device':device,'compute_type':'float16' if device=='cuda' else 'int8',
        'model':cfg['model'],'model_load_seconds':round(time.perf_counter()-started,4),'fallback_reason':fallback_reason,
        'warmup_seconds':round(time.perf_counter()-warm_started,4),
        'python':sys.version.split()[0],'ctranslate2':ctranslate2.__version__})
    while True:
        line=sys.stdin.buffer.readline(16000)
        if not line:return 0
        request=json.loads(line)
        count=request.get('byte_count',0)
        if type(count) is not int or not 0<count<=50_000_000 or count%4:raise ValueError('Invalid audio byte count')
        raw=bytearray()
        while len(raw)<count:
            block=sys.stdin.buffer.read(count-len(raw))
            if not block:return 0
            raw.extend(block)
        try:
            audio=np.frombuffer(raw,dtype='<f4').copy()
            if not np.isfinite(audio).all():raise ValueError('Non-finite audio')
            rate=request['sample_rate']
            if not 8000<=rate<=192000:raise ValueError('Invalid sample rate')
            if rate!=16000:
                frame=av.AudioFrame.from_ndarray(audio.reshape(1,-1),format='fltp',layout='mono');frame.sample_rate=rate
                resampler=av.AudioResampler(format='fltp',layout='mono',rate=16000)
                frames=resampler.resample(frame)+resampler.resample(None)
                audio=np.concatenate([f.to_ndarray().reshape(-1) for f in frames]).astype('float32')
            def infer():
                segments,info=model.transcribe(audio,language=cfg.get('language','ja'),beam_size=1,
                    vad_filter=True,condition_on_previous_text=False,
                    initial_prompt='登場人物：Player（旧称：Player）、Host B、Host A（エヌブイジーくん）。')
                chunks=[s for s in segments if s.no_speech_prob<.6 and s.avg_logprob>-1.2]
                return ''.join(s.text for s in chunks).strip(),info
            try:text,info=infer()
            except Exception as error:
                if device=='cpu' or not cfg.get('cpu_fallback',True):raise
                fallback_reason=str(error)[:500];del model;gc.collect();device='cpu';model=load('cpu');text,info=infer()
            emit({'kind':'result','clip_id':request['clip_id'],'text':text,'device':device,
                'language':info.language,'fallback_reason':fallback_reason})
        except Exception as error:
            emit({'kind':'error','clip_id':request.get('clip_id'),'error':str(error)[:700]})


if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception as error:
        emit({'kind':'error','error':str(error)[:700]});raise SystemExit(2)

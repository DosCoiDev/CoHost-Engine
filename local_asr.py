"""Private binary pipe to a persistent, separately installed local ASR process."""
from pathlib import Path
import json,os,queue,subprocess,threading,time


class ASRError(RuntimeError):
    pass


class LocalASRClient:
    def __init__(self,root,config,metrics=None):
        self.root=Path(root);self.config=config;self.metrics=metrics
        self.process=None;self.responses=queue.Queue();self.lock=threading.RLock()
        self.request_lock=threading.Lock();self.ready=None;self.closed=False

    def _start(self,force_cpu=False):
        python=Path(self.config.asr_python)
        if not python.is_absolute():python=self.root/python
        if not python.is_file():raise ASRError('ASR環境がありません。setup_asr.ps1を実行してください')
        env={k:v for k,v in os.environ.items() if not k.upper().startswith(('OPENAI_','HF_TOKEN'))}
        env.update(PYTHONUTF8='1',HF_HUB_OFFLINE='1',HF_DATASETS_OFFLINE='1',
            HF_HUB_DISABLE_TELEMETRY='1',OMP_NUM_THREADS=str(self.config.asr_cpu_threads))
        process=subprocess.Popen([str(python),'-u','-X','utf8',str(self.root/'asr_worker.py')],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        responses=queue.Queue()
        with self.lock:
            if self.closed:
                process.kill();process.wait(timeout=1);raise ASRError('ASR disabled')
            self.process=process;self.responses=responses
        def read():
            try:
                while True:
                    line=process.stdout.readline()
                    if not line:break
                    if len(line)>100000:continue
                    try:responses.put(json.loads(line))
                    except (ValueError,UnicodeDecodeError):pass
            finally:responses.put({'kind':'worker_exit','returncode':process.poll()})
        threading.Thread(target=read,name='local-asr-reader',daemon=True).start()
        settings={'model':self.config.asr_model,'device':'cpu' if force_cpu else self.config.asr_device,
            'language':self.config.language,'cpu_threads':self.config.asr_cpu_threads,
            'cpu_fallback':self.config.asr_cpu_fallback,'dll_directories':list(self.config.asr_dll_directories)}
        process.stdin.write((json.dumps({'op':'init','config':settings})+'\n').encode('utf-8'));process.stdin.flush()
        self.ready=self._receive(self.config.asr_startup_timeout_seconds)
        if self.ready.get('kind')!='ready':raise ASRError(self.ready.get('error','ASR初期化に失敗しました'))
        if self.metrics:self.metrics.record('asr_ready',**{k:v for k,v in self.ready.items() if k!='kind'})
        return self.ready

    def _receive(self,timeout):
        try:response=self.responses.get(timeout=timeout)
        except queue.Empty:
            self._kill();raise ASRError('ローカルASRがタイムアウトしました')
        if response.get('kind')=='worker_exit':raise ASRError('ローカルASRプロセスが終了しました')
        return response

    def warm_up(self):
        with self.request_lock:
            if self.ready is not None:return self.ready
            try:return self._start()
            except Exception:
                self._kill();self.ready=None
                if self.closed or self.config.asr_device=='cpu' or not self.config.asr_cpu_fallback:raise
                try:return self._start(force_cpu=True)
                except Exception:self._kill();self.ready=None;raise

    def transcribe(self,audio,sample_rate,clip_id):
        import numpy as np
        self.warm_up()
        with self.request_lock:
            raw=np.asarray(audio,dtype='<f4').reshape(-1).tobytes()
            if len(raw)>50_000_000:raise ASRError('録音サイズが上限を超えました')
            header={'op':'transcribe','clip_id':clip_id,'sample_rate':sample_rate,'byte_count':len(raw)}
            started=time.perf_counter()
            for attempt in range(2):
                try:
                    with self.lock:
                        if self.closed or self.process is None:raise ASRError('ASR disabled')
                        process=self.process
                    process.stdin.write((json.dumps(header)+'\n').encode('utf-8'));process.stdin.write(raw);process.stdin.flush()
                    response=self._receive(self.config.asr_timeout_seconds)
                    if response.get('kind')!='result' or response.get('clip_id')!=clip_id:
                        raise ASRError(response.get('error','ASR応答が不正です'))
                    response['elapsed_seconds']=round(time.perf_counter()-started,4)
                    return response
                except Exception:
                    self._kill();self.ready=None
                    if attempt or self.closed or not self.config.asr_cpu_fallback or self.config.asr_device=='cpu':raise
                    self._start(force_cpu=True)

    def _kill(self):
        with self.lock:process=self.process;self.process=None
        if process is not None:
            if process.poll() is None:
                process.kill()
                try:process.wait(timeout=1)
                except subprocess.TimeoutExpired:pass
            for pipe in (process.stdin,process.stdout):
                if pipe is not None:
                    try:pipe.close()
                    except OSError:pass

    def close(self):
        self.closed=True;self._kill();self.ready=None

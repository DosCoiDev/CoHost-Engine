"""Best-effort avatar state publication, independent of audio playback."""
import json,os,threading,time,uuid


class StatePublisher:
    def __init__(self,event_path):
        self.event_path=event_path;self.lock=threading.Lock()
        self.errors=0;self.replace_retries=0;self.last_error=None

    def publish(self,payload):
        with self.lock:
            target=self.event_path.with_name('current.json')
            # Different radio processes must not share a .tmp file either.
            temporary=target.with_name('current.'+uuid.uuid4().hex+'.json.tmp')
            success=True
            try:
                temporary.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
                for attempt in range(3):
                    try:
                        os.replace(temporary,target);break
                    except OSError as error:
                        # Windows readers may temporarily deny FILE_SHARE_DELETE.
                        if not isinstance(error,PermissionError) and getattr(error,'winerror',None) not in (5,32,33):raise
                        if attempt==2:raise
                        self.replace_retries+=1;time.sleep(.005*(attempt+1))
            except OSError as error:
                self._error('current',error);success=False
            finally:
                try:temporary.unlink(missing_ok=True)
                except OSError:pass
            # The append-only stream is useful even if the replace failed.
            try:
                with self.event_path.open('a',encoding='utf-8') as stream:
                    event=payload if success else payload|{'state_write_error':self.last_error,'state_write_errors':self.errors}
                    stream.write(json.dumps(event,ensure_ascii=False)+'\n')
            except OSError as error:
                self._error('events',error);success=False
            return success

    def _error(self,stage,error):
        self.errors+=1
        self.last_error=dict(stage=stage,type=type(error).__name__,winerror=getattr(error,'winerror',None))
        if self.errors==1 or self.errors%100==0:
            print('[状態通知の書込失敗・音声は継続] '+json.dumps(self.last_error),flush=True)

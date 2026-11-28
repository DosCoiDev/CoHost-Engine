"""Loopback-only browser source for static, user-owned avatar images."""
from datetime import datetime
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import argparse,json,mimetypes,sys,time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from public_settings import read_config
ROOT=Path(__file__).resolve().parents[1]

def snapshot(config,root=ROOT):
    raw=config.get('overlay',{});characters=config.get('characters',{})
    state={};now=datetime.now().astimezone()
    data=Path(config.get('data_dir','runtime'));data=data if data.is_absolute() else root/data
    try:
        state=json.loads((data/'events/current.json').read_text('utf-8'))
        age=(now-datetime.fromisoformat(state['timestamp'])).total_seconds()
        if not 0<=age<3:state={}
    except (OSError,ValueError,KeyError,TypeError):state={}
    hosts=[]
    for key in ('host_a','host_b'):
        item=raw.get(key,{})
        box={n:max(0,min(1920,int(item.get(n,d)))) for n,d in [('x',1520 if key=='host_a' else 1710),('y',740),('width',170),('height',300)]}
        hosts.append(dict(id=key,name=characters.get(key,{}).get('name',key),image='/assets/'+key,
                          speaking=state.get('speaker')==key and bool(state.get('speaking')),**box))
    return dict(hosts=hosts,chroma_key=raw.get('chroma_key'),title=config.get('project_name','CoHost Engine'))

def handler(config,root=ROOT):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            route=self.path.split('?',1)[0]
            body=None;kind='application/json'
            if route=='/':body=(root/'overlay/index.html').read_bytes();kind='text/html; charset=utf-8'
            elif route=='/state':body=json.dumps(snapshot(config,root),ensure_ascii=False).encode()
            elif route in ('/assets/host_a','/assets/host_b'):
                key=route.rsplit('/',1)[-1];name=config.get('overlay',{}).get(key,{}).get('image','')
                image=(root/name).resolve()
                if name and image.is_relative_to(root.resolve()) and image.suffix.lower() in ('.png','.jpg','.jpeg','.webp') and image.is_file() and image.stat().st_size<10_000_000:
                    body=image.read_bytes();kind=mimetypes.guess_type(image.name)[0]
            if body is None:self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            # Bound each socket write, including large supplied PNGs.
            try:
                for offset in range(0,len(body),65536):
                    self.wfile.write(body[offset:offset+65536])
                self.wfile.flush()
            except (BrokenPipeError,ConnectionResetError):pass
    return Handler

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',type=Path);parser.add_argument('--port',type=int)
    args=parser.parse_args();config=read_config(ROOT,args.config)
    port=args.port or config.get('overlay',{}).get('port',8789)
    server=ThreadingHTTPServer(('127.0.0.1',port),handler(config))
    print(f'Avatar browser source: http://127.0.0.1:{port}/',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()

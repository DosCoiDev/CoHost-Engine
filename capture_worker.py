"""One frame per disposable process; binary pipe protocol, no image files."""
import sys,json,dataclasses
from window_capture import WindowInfo,WindowCapture


def main():
    try:
        raw=sys.stdin.buffer.read(16000)
        config=json.loads(raw)
        frame=WindowCapture(WindowInfo(**config.pop('window')),**config).capture()
        header={'window':dataclasses.asdict(frame.window),'width':frame.width,'height':frame.height,
            'captured_monotonic':frame.captured_monotonic,'captured_at':frame.captured_at}
        sys.stdout.buffer.write(json.dumps(header).encode('utf-8')+b'\n'+frame.jpeg)
        sys.stdout.buffer.flush();return 0
    except Exception as e:
        sys.stdout.buffer.write(json.dumps({'error':str(e)},ensure_ascii=False).encode('utf-8')+b'\n')
        sys.stdout.buffer.flush();return 2


if __name__=='__main__':raise SystemExit(main())

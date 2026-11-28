"""Windows client-area capture. No desktop, foreground, or coordinate fallback."""
from dataclasses import dataclass
import ctypes
from ctypes import wintypes as W
import io
import os
import sys
import json
import subprocess
import threading
from pathlib import Path
import time


class CaptureError(RuntimeError):
    pass


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    pid: int
    title: str


@dataclass(frozen=True)
class CapturedFrame:
    jpeg: bytes
    width: int
    height: int
    captured_monotonic: float
    captured_at: str
    window: WindowInfo


def windows_api():
    if os.name != 'nt':
        raise CaptureError('Windows専用のキャプチャです')
    u=ctypes.WinDLL('user32',use_last_error=True)
    g=ctypes.WinDLL('gdi32',use_last_error=True)
    u.IsWindow.argtypes=[W.HWND];u.IsWindow.restype=W.BOOL
    u.IsWindowVisible.argtypes=[W.HWND];u.IsWindowVisible.restype=W.BOOL
    u.IsIconic.argtypes=[W.HWND];u.IsIconic.restype=W.BOOL
    u.GetWindowTextLengthW.argtypes=[W.HWND];u.GetWindowTextLengthW.restype=ctypes.c_int
    u.GetWindowTextW.argtypes=[W.HWND,W.LPWSTR,ctypes.c_int];u.GetWindowTextW.restype=ctypes.c_int
    u.GetWindowThreadProcessId.argtypes=[W.HWND,ctypes.POINTER(W.DWORD)];u.GetWindowThreadProcessId.restype=W.DWORD
    u.GetClientRect.argtypes=[W.HWND,ctypes.POINTER(W.RECT)];u.GetClientRect.restype=W.BOOL
    u.GetDC.argtypes=[W.HWND];u.GetDC.restype=W.HDC
    u.ReleaseDC.argtypes=[W.HWND,W.HDC];u.ReleaseDC.restype=ctypes.c_int
    u.PrintWindow.argtypes=[W.HWND,W.HDC,W.UINT];u.PrintWindow.restype=W.BOOL
    u.SendMessageTimeoutW.argtypes=[W.HWND,W.UINT,W.WPARAM,W.LPARAM,W.UINT,W.UINT,ctypes.POINTER(ctypes.c_size_t)]
    u.SendMessageTimeoutW.restype=W.LPARAM
    g.CreateCompatibleDC.argtypes=[W.HDC];g.CreateCompatibleDC.restype=W.HDC
    g.CreateCompatibleBitmap.argtypes=[W.HDC,ctypes.c_int,ctypes.c_int];g.CreateCompatibleBitmap.restype=W.HBITMAP
    g.SelectObject.argtypes=[W.HDC,W.HGDIOBJ];g.SelectObject.restype=W.HGDIOBJ
    g.DeleteObject.argtypes=[W.HGDIOBJ];g.DeleteObject.restype=W.BOOL
    g.DeleteDC.argtypes=[W.HDC];g.DeleteDC.restype=W.BOOL
    g.GetDIBits.argtypes=[W.HDC,W.HBITMAP,W.UINT,W.UINT,ctypes.c_void_p,ctypes.c_void_p,W.UINT]
    g.GetDIBits.restype=ctypes.c_int
    return u,g


def window_info(u,handle):
    if not u.IsWindow(handle):
        raise CaptureError('選択したウィンドウが閉じられました')
    buf=ctypes.create_unicode_buffer(u.GetWindowTextLengthW(handle)+1)
    u.GetWindowTextW(handle,buf,len(buf))
    pid=W.DWORD();u.GetWindowThreadProcessId(handle,ctypes.byref(pid))
    return WindowInfo(int(handle),int(pid.value),buf.value)


def list_windows():
    u,_=windows_api();found=[]
    callback_type=ctypes.WINFUNCTYPE(W.BOOL,W.HWND,W.LPARAM)
    def visit(handle,_):
        if u.IsWindowVisible(handle):
            try:
                item=window_info(u,handle)
                if item.title:found.append(item)
            except CaptureError:pass
        return True
    callback=callback_type(visit)
    u.EnumWindows.argtypes=[callback_type,W.LPARAM];u.EnumWindows.restype=W.BOOL
    if not u.EnumWindows(callback,0):raise CaptureError('ウィンドウ一覧を取得できません')
    return found


def select_window(title='',handle=None,windows=None):
    """An explicit unique title or handle is mandatory. Never pick foreground."""
    choices=list_windows() if windows is None else windows
    if handle is not None:
        choices=[w for w in choices if w.handle==handle]
        if title:choices=[w for w in choices if title.casefold() in w.title.casefold()]
    elif title.strip():
        exact=[w for w in choices if w.title.casefold()==title.casefold()]
        choices=exact or [w for w in choices if title.casefold() in w.title.casefold()]
    else:
        raise CaptureError('window_title または --window-handle を明示してください')
    if not choices:raise CaptureError('指定ウィンドウが見つかりません。ゲームを起動し --list-windows で確認してください')
    if len(choices)!=1:raise CaptureError('同名候補が複数あります。--window-handle で一つを指定してください')
    return choices[0]


def encode_frame(image,max_width=960,max_height=540,quality=70):
    from PIL import Image,ImageStat
    image=image.convert('RGB')
    image.thumbnail((max_width,max_height),Image.Resampling.LANCZOS)
    sample=image.resize((64,36)).convert('L')
    stats=ImageStat.Stat(sample)
    if stats.mean[0]<2 or stats.stddev[0]<.6:
        raise CaptureError('黒画面または単色フレームです。APIには送信しません。ボーダーレス/ウィンドウ表示を試してください')
    stream=io.BytesIO();image.save(stream,format='JPEG',quality=quality)
    return stream.getvalue(),image.width,image.height


class WindowCapture:
    def __init__(self,window,max_width=960,max_height=540,quality=70,backend='wgc',capture_timeout=3.):
        self.window=window;self.max_width=max_width;self.max_height=max_height;self.quality=quality
        self.backend=backend;self.capture_timeout=capture_timeout

    def capture(self):
        if self.backend=='printwindow':return self._capture_printwindow()
        if self.backend!='wgc':raise CaptureError('Unknown capture backend')
        return self._capture_wgc()

    def _capture_wgc(self):
        from datetime import datetime
        import threading
        from PIL import Image
        from windows_capture import WindowsCapture
        u,_=windows_api();target=window_info(u,self.window.handle)
        if target!=self.window:raise CaptureError('対象ウィンドウのPID/タイトルが変わりました')
        if not u.IsWindowVisible(target.handle) or u.IsIconic(target.handle):
            raise CaptureError('対象が非表示/最小化されています。キャプチャを停止します')
        ready=threading.Event();result={}
        started=time.monotonic();stamp=datetime.now().astimezone().isoformat(timespec='milliseconds')
        # Always an explicit HWND. Monitor capture and Desktop Duplication are
        # deliberately not used, including when this backend fails.
        capture=WindowsCapture(window_hwnd=target.handle,monitor_index=None,
            cursor_capture=False,secondary_window=False,minimum_update_interval=200)
        def on_frame_arrived(frame,control):
            try:
                if frame.width*frame.height>16_777_216:raise CaptureError('キャプチャが16M画素を超えます')
                image=Image.fromarray(frame.frame_buffer[:,:,:3][:,:,::-1].copy())
                result['image']=image
            except Exception as e:result['error']=e
            finally:control.stop();ready.set()
        def on_closed():
            if not result:result['error']=CaptureError('WGC対象が閉じられました')
            ready.set()
        capture.frame_handler=on_frame_arrived;capture.closed_handler=on_closed
        control=capture.start_free_threaded()
        if not ready.wait(self.capture_timeout):
            control.stop()
            raise CaptureError('WGCフレーム待ちがタイムアウト。最小化・排他フルスクリーンを解除し、ボーダーレス表示を試してください')
        control.wait()
        if 'error' in result:raise CaptureError(str(result['error']))
        if window_info(u,target.handle)!=target:raise CaptureError('キャプチャ中に対象が変わりました')
        jpeg,w,h=encode_frame(result['image'],self.max_width,self.max_height,self.quality)
        return CapturedFrame(jpeg,w,h,started,stamp,target)

    def _capture_printwindow(self):
        from datetime import datetime
        from PIL import Image
        u,g=windows_api();target=window_info(u,self.window.handle)
        if target.pid!=self.window.pid or target.title!=self.window.title:
            raise CaptureError('選択ウィンドウのPID/タイトルが変わりました。誤送信防止のため再選択が必要です')
        if not u.IsWindowVisible(target.handle) or u.IsIconic(target.handle):
            raise CaptureError('対象ウィンドウが非表示/最小化されています。キャプチャを停止します')
        result=ctypes.c_size_t()
        if not u.SendMessageTimeoutW(target.handle,0,0,0,2,200,ctypes.byref(result)):
            raise CaptureError('対象ウィンドウが応答していません')
        rect=W.RECT()
        if not u.GetClientRect(target.handle,ctypes.byref(rect)):raise CaptureError('クライアント領域を取得できません')
        width,height=rect.right-rect.left,rect.bottom-rect.top
        if width<16 or height<16 or width*height>16_777_216:
            raise CaptureError('対象ウィンドウの寸法が無効、または安全上限16M画素を超えます')
        source=memory=bitmap=old=None
        started=time.monotonic();captured_at=datetime.now().astimezone().isoformat(timespec='milliseconds')
        try:
            source=u.GetDC(target.handle)
            if not source:raise CaptureError('対象ウィンドウのDCを取得できません')
            memory=g.CreateCompatibleDC(source);bitmap=g.CreateCompatibleBitmap(source,width,height)
            if not memory or not bitmap:raise CaptureError('キャプチャ用メモリを確保できません')
            old=g.SelectObject(memory,bitmap)
            # PW_CLIENTONLY | PW_RENDERFULLCONTENT. No BitBlt of the desktop.
            if not u.PrintWindow(target.handle,memory,3):
                raise CaptureError('PrintWindowに失敗しました。ボーダーレス/ウィンドウ表示を試してください')
            g.SelectObject(memory,old);old=None
            class Header(ctypes.Structure):
                _fields_=[('size',W.DWORD),('width',W.LONG),('height',W.LONG),('planes',W.WORD),
                    ('bits',W.WORD),('compression',W.DWORD),('image_size',W.DWORD),('xppm',W.LONG),
                    ('yppm',W.LONG),('used',W.DWORD),('important',W.DWORD)]
            header=Header(ctypes.sizeof(Header),width,-height,1,32,0,0,0,0,0,0)
            pixels=ctypes.create_string_buffer(width*height*4)
            if g.GetDIBits(memory,bitmap,0,height,pixels,ctypes.byref(header),0)!=height:
                raise CaptureError('対象ウィンドウの画素取得に失敗しました')
            image=Image.frombytes('RGB',(width,height),pixels.raw,'raw','BGRX')
            # Detect a handle replacement while capture was in progress too.
            if window_info(u,target.handle)!=target:raise CaptureError('キャプチャ中に対象が変わりました')
            jpeg,w,h=encode_frame(image,self.max_width,self.max_height,self.quality)
            return CapturedFrame(jpeg,w,h,started,captured_at,target)
        finally:
            if old and memory:g.SelectObject(memory,old)
            if bitmap:g.DeleteObject(bitmap)
            if memory:g.DeleteDC(memory)
            if source:u.ReleaseDC(target.handle,source)


class ProcessWindowCapture:
    """GPU/native capture cannot monopolize the radio process's Python GIL.

    The child emits a small JSON header and JPEG through a private pipe. It has
    no API key and never writes image files. Hung children are terminated.
    """
    def __init__(self,window,max_width=960,max_height=540,quality=70,backend='wgc',capture_timeout=5.,worker_script=None):
        self.window=window;self.max_width=max_width;self.max_height=max_height
        self.quality=quality;self.backend=backend;self.capture_timeout=capture_timeout
        self.worker_script=Path(worker_script) if worker_script else Path(__file__).with_name('capture_worker.py')
        self._process_lock=threading.Lock();self._active_process=None;self._cancelled=False

    def cancel(self):
        with self._process_lock:
            self._cancelled=True;process=self._active_process
            if process is not None and process.poll() is None:
                process.kill()

    def capture(self):
        import dataclasses
        payload={'window':dataclasses.asdict(self.window),'max_width':self.max_width,'max_height':self.max_height,
            'quality':self.quality,'backend':self.backend,'capture_timeout':min(3.,self.capture_timeout)}
        env={k:v for k,v in os.environ.items() if not k.upper().startswith('OPENAI_')}
        env['PYTHONUTF8']='1'
        with self._process_lock:
            if self._cancelled:raise CaptureError('画面取得は無効化されています')
            process=subprocess.Popen([sys.executable,'-X','utf8',str(self.worker_script)],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self._active_process=process
        try:
            try:
                output,error=process.communicate(json.dumps(payload).encode('utf-8'),timeout=self.capture_timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                try:process.communicate(timeout=1)
                except subprocess.TimeoutExpired:pass
                raise CaptureError('画面取得子プロセスが時間切れ。子だけを終了しました。ラジオは継続します')
            if len(output)>5_000_000:raise CaptureError('画面取得応答のサイズが上限を超えました')
            header,separator,jpeg=output.partition(b'\n')
            try:meta=json.loads(header)
            except (ValueError,UnicodeDecodeError):
                raise CaptureError('画面取得子プロセスが正常終了しませんでした: '+error.decode('utf-8','replace')[:300])
            if process.returncode!=0 or 'error' in meta:raise CaptureError(meta.get('error','画面取得エラー'))
            if not separator or not jpeg.startswith(b'\xff\xd8'):raise CaptureError('画像データが不正です')
            if meta['window']!=dataclasses.asdict(self.window):raise CaptureError('子プロセスの対象ウィンドウが一致しません')
            if not 1<=meta['width']<=self.max_width or not 1<=meta['height']<=self.max_height:raise CaptureError('縮小寸法が不正です')
            return CapturedFrame(jpeg,meta['width'],meta['height'],meta['captured_monotonic'],meta['captured_at'],self.window)
        finally:
            with self._process_lock:self._active_process=None
            for pipe in (process.stdin,process.stdout,process.stderr):
                if pipe is not None:pipe.close()

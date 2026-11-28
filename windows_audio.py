"""COM ownership for the capture thread; never reinitializes global PortAudio."""
import ctypes,os,threading


class CaptureCOM:
    def __init__(self,metrics=None,ole32=None):
        self.metrics=metrics;self.ole=ole32;self.balanced=False;self.owner=None

    def __enter__(self):
        self.owner=threading.get_ident()
        if self.ole is None:
            if os.name!='nt':return self
            self.ole=ctypes.WinDLL('ole32')
            self.ole.CoInitializeEx.argtypes=[ctypes.c_void_p,ctypes.c_uint32]
            self.ole.CoInitializeEx.restype=ctypes.c_long
            self.ole.CoUninitialize.argtypes=[];self.ole.CoUninitialize.restype=None
            self.ole.CoGetApartmentType.argtypes=[ctypes.POINTER(ctypes.c_int),ctypes.POINTER(ctypes.c_int)]
            self.ole.CoGetApartmentType.restype=ctypes.c_long
        apartment=ctypes.c_int();qualifier=ctypes.c_int()
        before=self.ole.CoGetApartmentType(ctypes.byref(apartment),ctypes.byref(qualifier))&0xffffffff
        result=self.ole.CoInitializeEx(None,0)&0xffffffff # COINIT_MULTITHREADED
        self.balanced=result in (0,1)
        if self.metrics:self.metrics.record('capture_com',thread_id=self.owner,
            before_hresult=hex(before),initialize_hresult=hex(result),
            existing_apartment=apartment.value if before==0 else None,
            owns_uninitialize=self.balanced)
        if result not in (0,1,0x80010106):raise OSError(f'Capture COM initialization failed: {hex(result)}')
        # RPC_E_CHANGED_MODE means someone already owns another valid apartment.
        # Do not undo their initialization or uninitialize it on exit.
        return self

    def __exit__(self,*args):
        if self.balanced:
            if threading.get_ident()!=self.owner:raise RuntimeError('COM must end on its owning thread')
            self.ole.CoUninitialize();self.balanced=False
            if self.metrics:self.metrics.record('capture_com_released',thread_id=self.owner)

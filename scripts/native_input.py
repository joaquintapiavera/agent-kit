"""Verified Win32 input primitives and a physical-Escape-only stop hook."""
import ctypes as c
from ctypes import wintypes as w
import threading
import time
import win32api

u=c.windll.user32
k=c.windll.kernel32
PTR=c.c_size_t
class Mouse(c.Structure):
    _fields_=[("dx",w.LONG),("dy",w.LONG),("data",w.DWORD),("flags",w.DWORD),("time",w.DWORD),("extra",PTR)]
class Key(c.Structure):
    _fields_=[("vk",w.WORD),("scan",w.WORD),("flags",w.DWORD),("time",w.DWORD),("extra",PTR)]
class Union(c.Union):
    _fields_=[("mouse",Mouse),("key",Key)]
class Input(c.Structure):
    _anonymous_=("data",)
    _fields_=[("kind",w.DWORD),("data",Union)]
class HookKey(c.Structure):
    _fields_=[("vk",w.DWORD),("scan",w.DWORD),("flags",w.DWORD),("time",w.DWORD),("extra",PTR)]
PROC=c.WINFUNCTYPE(c.c_ssize_t,c.c_int,w.WPARAM,w.LPARAM)
u.SetWindowsHookExW.argtypes=[c.c_int,PROC,w.HMODULE,w.DWORD]
u.SetWindowsHookExW.restype=w.HANDLE
u.CallNextHookEx.argtypes=[w.HANDLE,c.c_int,w.WPARAM,w.LPARAM]
u.CallNextHookEx.restype=c.c_ssize_t
u.UnhookWindowsHookEx.argtypes=[w.HANDLE]
u.PostThreadMessageW.argtypes=[w.DWORD,w.UINT,w.WPARAM,w.LPARAM]
u.SendInput.argtypes=[w.UINT,c.POINTER(Input),c.c_int]
u.SendInput.restype=w.UINT
k.GetModuleHandleW.argtypes=[w.LPCWSTR]
k.GetModuleHandleW.restype=w.HMODULE


class Stopped(RuntimeError):
    pass


class EscapeStop:
    def __init__(self):
        self.stopped=threading.Event()
        self.ready=threading.Event()
        self.closing=threading.Event()
        self.hook=None

    def physical(self,vk,flags,message):
        if vk==0x1B and not flags&0x12 and message in (0x100,0x104):
            self.stopped.set()

    def _listen(self):
        self.thread_id=k.GetCurrentThreadId()
        @PROC
        def callback(code,message,data):
            if code>=0:
                event=c.cast(data,c.POINTER(HookKey)).contents
                self.physical(event.vk,event.flags,message)
            return u.CallNextHookEx(None,code,message,data)
        msg=w.MSG()
        u.PeekMessageW(c.byref(msg),None,0,0,0)
        self.hook=u.SetWindowsHookExW(13,callback,k.GetModuleHandleW(None),0)
        self.ready.set()
        if self.hook:
            try:
                while not self.closing.is_set() and u.GetMessageW(c.byref(msg),None,0,0)>0:
                    u.TranslateMessage(c.byref(msg));u.DispatchMessageW(c.byref(msg))
            finally:
                u.UnhookWindowsHookEx(self.hook)

    def __enter__(self):
        self.thread=threading.Thread(target=self._listen,daemon=True)
        self.thread.start()
        if not self.ready.wait(2) or not self.hook:
            self.__exit__()
            raise Stopped("Could not arm the physical Escape stop.")
        return self

    def __exit__(self,*_):
        self.closing.set()
        if self.ready.is_set() and self.thread.is_alive():
            u.PostThreadMessageW(self.thread_id,0x12,0,0)
        self.thread.join(2)

    def check(self):
        if self.stopped.is_set() or not self.thread.is_alive():
            raise Stopped("ESC_STOP: action cancelled.")

    def pause(self,seconds):
        if self.stopped.wait(seconds):
            self.check()


def send(*events):
    data=(Input*len(events))(*events)
    if u.SendInput(len(data),data,c.sizeof(Input))!=len(data):
        raise Stopped("SendInput was blocked by Windows.")


def keyboard(vk,up=False):
    return Input(kind=1,key=Key(vk,0,2 if up else 0,0,0))


KEYS={"space":32,"enter":13,"tab":9,"escape":27,"backspace":8,"left":37,"up":38,
      "right":39,"down":40,"home":36,"end":35,"add":107,"subtract":109,"multiply":106,
      "divide":111,"decimal":110,"shift":16,"ctrl":17,"alt":18,"delete":46,"pageup":33,"pagedown":34,"f5":116}

SHORTCUTS={"enter","return","tab","shift+tab","esc","escape","backspace","delete","space",
           "up","down","left","right","home","end","pageup","pagedown","ctrl+tab","ctrl+shift+tab",
           "ctrl+l","ctrl+t","ctrl+w","ctrl+a","ctrl+c","ctrl+v","ctrl+x","ctrl+z","ctrl+y","ctrl+s",
           "ctrl+f","ctrl+shift+a","ctrl+r","f5","alt+tab","shift+left","shift+right","ctrl+home","ctrl+end","add","subtract",
           "multiply","divide","decimal","ctrl+shift+v"} | {f"ctrl+{n}" for n in range(1,10)}


def normalize_shortcut(value):
    key=value.strip().lower()
    if key not in SHORTCUTS and not (len(key)==1 and key.isascii() and key.isalnum()):
        raise ValueError("Allowed shortcuts: "+", ".join(sorted(SHORTCUTS)))
    return {"return":"enter","esc":"escape"}.get(key,key)


def shortcut(value, stop):
    names=normalize_shortcut(value).split("+")
    vks=[KEYS[n] if n in KEYS else ord(n.upper()) for n in names]
    stop.check()
    # Combined down/up sends a short atomic chord without leaving modifiers pressed.
    send(*(keyboard(v) for v in vks),*(keyboard(v,True) for v in reversed(vks)))
    stop.pause(.025)


def type_text(text,stop,verify):
    """Send Unicode directly, preserving the clipboard and checking each character."""
    for character in text:
        stop.check();verify()
        if character in "\n\t":
            shortcut("enter" if character=="\n" else "tab",stop)
            if character=="\n":stop.pause(.075)
            continue
        encoded=character.encode("utf-16-le")
        units=[int.from_bytes(encoded[i:i+2],"little") for i in range(0,len(encoded),2)]
        events=[]
        for unit in units:
            events.extend((Input(kind=1,key=Key(0,unit,4,0,0)),Input(kind=1,key=Key(0,unit,6,0,0))))
        send(*events)
        stop.pause(.002)


def mouse(flag,point=None,data=0):
    x=y=0
    if point is not None:
        left,top,width,height=(u.GetSystemMetrics(i) for i in (76,77,78,79))
        x=round((point[0]-left)*65535/max(width-1,1))
        y=round((point[1]-top)*65535/max(height-1,1))
        flag|=0xC001
    return Input(kind=0,mouse=Mouse(x,y,data&0xffffffff,flag,0,0))


def click(point,button,count,stop,verify):
    down,up=(2,4) if button=="left" else (8,16)
    for index in range(count):
        stop.check();verify(point);stop.check()
        send(mouse(0,point),mouse(down),mouse(up))
        if index+1<count:stop.pause(.08)


def scroll(point,direction,amount,stop,verify):
    stop.check();verify(point);stop.check()
    send(mouse(0,point),mouse(0x800,data=120*amount*(1 if direction=="up" else -1)))


def drag(points,stop,verify):
    stop.check();verify(points[0]);stop.check();send(mouse(0,points[0]),mouse(2))
    try:
        for point in points[1:]:
            stop.check();verify(point);stop.check();send(mouse(0,point));stop.pause(.012)
    finally:
        send(mouse(4))

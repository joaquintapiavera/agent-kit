"""Native, non-interactive on-screen indication for the duration of a CU call."""
import ctypes
from ctypes import wintypes
import os
import threading
from contextlib import contextmanager
from uuid import uuid4

import win32api
import win32con
import win32gui

from desktop import visible_bounds

EX_STYLE=(win32con.WS_EX_LAYERED|win32con.WS_EX_TRANSPARENT|win32con.WS_EX_TOPMOST|
          win32con.WS_EX_TOOLWINDOW|win32con.WS_EX_NOACTIVATE)
WDA_EXCLUDEFROMCAPTURE=0x11
user32=ctypes.windll.user32
user32.SetWindowDisplayAffinity.argtypes=[wintypes.HWND,wintypes.DWORD]
user32.GetWindowDisplayAffinity.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
LABEL="Agent Kit CU · Esc para detener"


class Overlay:
    def __init__(self,hwnd,stop):
        self.hwnd=hwnd
        self.stop=stop
        self.done=threading.Event()
        self.ready=threading.Event()
        self.windows=[]
        self.result={"enabled":os.environ.get("AGENT_KIT_CU_OVERLAY","1")!="0","visible":False,"captureExcluded":False,"removed":True}

    def __enter__(self):
        if self.result["enabled"]:
            self.thread=threading.Thread(target=self._run,daemon=True)
            self.thread.start()
            if not self.ready.wait(2):
                self.done.set()
        return self

    def __exit__(self,*_):
        self.done.set()
        if hasattr(self,"thread"):
            self.thread.join(2)
        self.result["removed"]=not any(win32gui.IsWindow(hwnd) for hwnd in self.windows)

    def _run(self):
        class_name="AgentKitCU-"+uuid4().hex
        instance=win32api.GetModuleHandle(None)
        styles={}
        registered=False

        def wndproc(hwnd,msg,wparam,lparam):
            if msg==win32con.WM_NCHITTEST:return win32con.HTTRANSPARENT
            if msg==win32con.WM_MOUSEACTIVATE:return win32con.MA_NOACTIVATE
            if msg==win32con.WM_PAINT:
                dc,paint=win32gui.BeginPaint(hwnd)
                try:
                    rect=win32gui.GetClientRect(hwnd)
                    pill=styles.get(hwnd,False)
                    brush=win32gui.CreateSolidBrush(win32api.RGB(24,32,43) if pill else win32api.RGB(65,153,232))
                    try:win32gui.FillRect(dc,rect,brush)
                    finally:win32gui.DeleteObject(brush)
                    if pill:
                        win32gui.SetBkMode(dc,win32con.TRANSPARENT)
                        win32gui.SetTextColor(dc,win32api.RGB(255,255,255))
                        win32gui.SelectObject(dc,win32gui.GetStockObject(17))  # DEFAULT_GUI_FONT
                        win32gui.DrawText(dc,LABEL,-1,rect,win32con.DT_CENTER|win32con.DT_VCENTER|win32con.DT_SINGLELINE)
                finally:win32gui.EndPaint(hwnd,paint)
                return 0
            return win32gui.DefWindowProc(hwnd,msg,wparam,lparam)

        try:
            wc=win32gui.WNDCLASS()
            wc.hInstance=instance;wc.lpszClassName=class_name;wc.lpfnWndProc=wndproc
            win32gui.RegisterClass(wc);registered=True
            left,top,right,bottom=(visible_bounds(self.hwnd) if self.hwnd else
                                  (0,0,user32.GetSystemMetrics(0),user32.GetSystemMetrics(1)))
            width,height=right-left,bottom-top
            if width<20 or height<20:return
            monitor=win32api.GetMonitorInfo(win32api.MonitorFromWindow(self.hwnd,2) if self.hwnd else
                                           win32api.MonitorFromPoint((0,0),2))["Work"]
            thickness=3
            pill_width=min(252,width-12)
            pill_top=top-34 if top-34>=monitor[1] else min(top+100,bottom-32)
            rectangles=[(left,top,width,thickness,False),
                        (left,bottom-thickness,width,thickness,False),
                        (left,top+thickness,thickness,height-2*thickness,False),
                        (right-thickness,top+thickness,thickness,height-2*thickness,False),
                        (right-pill_width-8,pill_top,pill_width,26,True)]
            for x,y,w,h,pill in rectangles:
                if self.done.is_set() or self.stop.stopped.is_set():return
                handle=win32gui.CreateWindowEx(EX_STYLE,class_name,"",win32con.WS_POPUP,x,y,w,h,0,0,instance,None)
                self.windows.append(handle);styles[handle]=pill
                win32gui.SetLayeredWindowAttributes(handle,0,224 if pill else 255,win32con.LWA_ALPHA)
                affinity=wintypes.DWORD()
                if (not user32.SetWindowDisplayAffinity(handle,WDA_EXCLUDEFROMCAPTURE)
                        or not user32.GetWindowDisplayAffinity(handle,ctypes.byref(affinity))
                        or affinity.value!=WDA_EXCLUDEFROMCAPTURE):
                    return  # Never show an indicator that cannot be excluded from capture.
            self.result["captureExcluded"]=True
            for handle in self.windows:
                if self.done.is_set() or self.stop.stopped.is_set():return
                win32gui.ShowWindow(handle,win32con.SW_SHOWNOACTIVATE)
                win32gui.UpdateWindow(handle)
            self.result["visible"]=all(win32gui.IsWindowVisible(h) for h in self.windows)
            self.result["removed"]=False
            self.ready.set()

            while not self.done.is_set() and not self.stop.stopped.is_set():
                win32gui.PumpWaitingMessages()
                self.done.wait(.01)
        except Exception as error:
            self.result["warning"]=type(error).__name__
        finally:
            for handle in reversed(self.windows):
                try:
                    if win32gui.IsWindow(handle):win32gui.DestroyWindow(handle)
                except win32gui.error:pass
            if registered:
                try:win32gui.UnregisterClass(class_name,instance)
                except win32gui.error:pass
            self.result["removed"]=not any(win32gui.IsWindow(h) for h in self.windows)
            self.ready.set()


class VisualLease:
    """Maintain one indicator and Escape hook across consecutive visual calls."""
    def __init__(self,seconds=35):
        self.seconds=seconds
        self.lock=threading.RLock()
        self.stop=None
        self.overlay=None
        self.timer=None
        self.active=False
        self.cancelled=False
        self.epoch=0

    def _clear(self):
        self.epoch+=1
        if self.timer:self.timer.cancel();self.timer=None
        overlay,stop=self.overlay,self.stop
        self.overlay=self.stop=None
        try:
            if overlay:overlay.__exit__(None,None,None)
        finally:
            if stop:stop.__exit__(None,None,None)

    def close(self):
        with self.lock:self._clear()

    def fresh(self):
        with self.lock:
            if self.stop and self.stop.stopped.is_set():self._clear()
            self.cancelled=False

    def _expire(self,epoch):
        with self.lock:
            if epoch==self.epoch and not self.active:self._clear()

    def _watch_escape(self,stop):
        while not stop.stopped.wait(.05):
            if not stop.thread.is_alive():
                stop.stopped.set()
                break
            with self.lock:
                if self.stop is not stop:return
        with self.lock:
            if self.stop is stop:
                self.cancelled=True
                if not self.active:self._clear()

    @contextmanager
    def action(self,hwnd,*,fresh=False,end=False):
        from native_input import EscapeStop,Stopped
        with self.lock:
            if self.stop and self.stop.stopped.is_set():self.cancelled=True
            if fresh:self.cancelled=False
            if self.cancelled and not fresh:raise Stopped("ESC_STOP: capture again before starting another session.")
            if self.stop and (self.stop.stopped.is_set() or self.overlay.hwnd!=hwnd):
                self._clear()
            if self.timer:self.timer.cancel();self.timer=None
            self.active=True
            self.epoch+=1
            if self.stop is None:
                try:
                    self.stop=EscapeStop();self.stop.__enter__()
                    self.overlay=Overlay(hwnd,self.stop);self.overlay.__enter__()
                    threading.Thread(target=self._watch_escape,args=(self.stop,),daemon=True).start()
                except BaseException:
                    self.active=False;self._clear();raise
            stop,overlay=self.stop,self.overlay
        failed=True
        try:
            stop.check()
            yield stop,overlay
            stop.check()
            failed=False
        finally:
            with self.lock:
                self.active=False
                if stop.stopped.is_set():self.cancelled=True
                if end or failed or self.cancelled:
                    self._clear()
                else:
                    epoch=self.epoch
                    self.timer=threading.Timer(self.seconds,self._expire,args=(epoch,))
                    self.timer.daemon=True;self.timer.start()


VISUAL_SESSION=VisualLease()

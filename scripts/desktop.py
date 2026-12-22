"""Native window observation and guarded Win32 input."""

import argparse
import ctypes
from ctypes import wintypes
import io
import json
from pathlib import Path
import queue
import re
import threading
import time
import unicodedata

from PIL import Image, ImageGrab, ImageChops, ImageDraw
import psutil
import win32clipboard
import win32api
import win32con
import win32gui
import win32process
import win32ui


ROOT = Path(__file__).resolve().parents[1]
MAX_SNAPSHOT_AGE = 120
GEOMETRY = ("hwnd", "pid", "started", "class", "region", "dpi")
KEY = re.compile(r"[a-z0-9]|space|enter|tab|escape|backspace|left|right|up|down|home|end|add|subtract|multiply|divide|decimal")
CHORDS = {"ctrl+a", "shift+tab", "shift+left", "shift+right", "ctrl+home", "ctrl+end"}
UPPERCASE = re.compile(r"shift\+[a-z]")
BLOCKED_PROCESSES = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe",
                     "consent.exe", "credentialuibroker.exe", "logonui.exe", "taskmgr.exe",
                     "antigravity.exe", "antigravity ide.exe", "codex.exe", "textinputhost.exe",
                     "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe",
                     "lockapp.exe", "nvidia overlay.exe", "nvsphelper64.exe", "nvidia share.exe"}
user32 = ctypes.windll.user32
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
user32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
user32.SwitchToThisWindow.restype = None
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
user32.keybd_event.restype = None
PW_RENDERFULLCONTENT = 0x2
print_slot = threading.Lock()
dwm_window = ctypes.windll.dwmapi.DwmGetWindowAttribute
dwm_window.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND),
                ("capture", wintypes.HWND), ("menuOwner", wintypes.HWND),
                ("moveSize", wintypes.HWND), ("caret", wintypes.HWND), ("caretRect", wintypes.RECT)]


user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GuiThreadInfo)]


class DesktopError(RuntimeError):
    def __init__(self, message, **evidence):
        super().__init__(message)
        self.evidence = evidence


def visible_bounds(hwnd):
    rect = wintypes.RECT()
    if dwm_window(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
        return [rect.left, rect.top, rect.right, rect.bottom]
    return list(win32gui.GetWindowRect(hwnd))


def identity(hwnd):
    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        raise DesktopError("The selected window is no longer visible.")
    thread, pid = win32process.GetWindowThreadProcessId(hwnd)
    try:
        process = psutil.Process(pid)
        name, started = process.name(), process.create_time()
    except psutil.Error as error:
        raise DesktopError("Could not verify the window process.") from error
    window_class = win32gui.GetClassName(hwnd)
    title = win32gui.GetWindowText(hwnd)
    cloaked = wintypes.DWORD()
    dwm_window(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))  # DWMWA_CLOAKED
    if ((cloaked.value and not win32gui.IsIconic(hwnd)) or name.casefold() in BLOCKED_PROCESSES
            or window_class in {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"}
            or title.strip().casefold() == "nvidia geforce overlay"
            or (name.casefold() == "explorer.exe" and window_class == "#32770")):
        raise DesktopError("This window is outside the desktop input policy.")
    return thread, {"hwnd": hwnd, "pid": pid, "process": name, "started": started,
                    "class": window_class, "title": title}


def window_inventory():
    found = []

    def observe(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or not win32gui.GetWindowText(hwnd).strip():
            return True
        try:
            _, item = identity(hwnd)
            style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if item["class"] == "Windows.UI.Core.CoreWindow" or (
                    not style & win32con.WS_EX_APPWINDOW and
                    (style & (win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE)
                     or win32gui.GetWindow(hwnd, win32con.GW_OWNER))):
                return True
            minimized = bool(win32gui.IsIconic(hwnd))
            rect = None if minimized else visible_bounds(hwnd)
            if rect is not None and (rect[0] >= rect[2] or rect[1] >= rect[3]):
                return True
            found.append(item | {"rect": rect, "minimized": minimized})
        except (DesktopError, OSError, win32gui.error):
            pass
        return True

    win32gui.EnumWindows(observe, None)
    return sorted(found, key=lambda item: (item["minimized"], item["class"] != "ApplicationFrameWindow"))


def windows():
    return [{key: item[key] for key in ("hwnd", "title", "process", "rect", "minimized")}
            for item in window_inventory()[:80]]


def activate(hwnd, expected=None):
    window_thread, current = identity(hwnd)
    if expected is not None and any(current[k] != expected[k] for k in ("pid", "started", "class")):
        raise DesktopError("The snapshot window was replaced.")
    if win32gui.GetForegroundWindow() != hwnd:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        if win32gui.GetForegroundWindow() != hwnd:
            front = win32gui.GetForegroundWindow()
            if front and all(user32.SendMessageTimeoutW(window, 0, 0, 0, 0x2, 200,
                                                       ctypes.byref(ctypes.c_size_t()))
                             for window in (front, hwnd)):
                caller = ctypes.windll.kernel32.GetCurrentThreadId()
                user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)
                front_thread = win32process.GetWindowThreadProcessId(front)[0]
                attached = []
                try:
                    for thread in dict.fromkeys((front_thread, window_thread)):
                        if caller != thread and user32.AttachThreadInput(caller, thread, True):
                            attached.append(thread)
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                finally:
                    for thread in reversed(attached):
                        user32.AttachThreadInput(caller, thread, False)
        if win32gui.GetForegroundWindow() != hwnd:
            user32.SwitchToThisWindow(hwnd, True)
        deadline = time.monotonic() + 0.5
        while win32gui.GetForegroundWindow() != hwnd and time.monotonic() < deadline:
            time.sleep(0.02)
        if win32gui.GetForegroundWindow() != hwnd:
            activate_with_alt(hwnd)
    if win32gui.GetForegroundWindow() != hwnd:
        raise DesktopError("Windows did not activate the selected window. No requested input was sent.")


def activate_with_alt(hwnd):
    front = win32gui.GetForegroundWindow()
    gui = GuiThreadInfo(size=ctypes.sizeof(GuiThreadInfo))
    if (not front or not user32.GetGUIThreadInfo(0, ctypes.byref(gui))
            or gui.flags & 0x1E or gui.capture
            or any(user32.GetAsyncKeyState(key) & 0x8000 for key in
                   (1, 2, 4, 0x10, 0x11, 0x12, 0x5B, 0x5C))):
        return
    try:identity(front)
    except DesktopError:return  # Never inject even a modifier into a protected window.
    if win32gui.GetForegroundWindow() != front:
        return
    user32.keybd_event(0x12, 0, 0, 0)
    try:
        if win32gui.GetForegroundWindow() == front:
            user32.SetForegroundWindow(hwnd)
    finally:
        user32.keybd_event(0x12, 0, 0x2, 0)
    deadline = time.monotonic() + 0.35
    while win32gui.GetForegroundWindow() != hwnd and time.monotonic() < deadline:
        time.sleep(0.02)


def target(hwnd):
    if not related_window(hwnd,win32gui.GetForegroundWindow()) or not win32gui.IsWindowVisible(hwnd):
        raise DesktopError("The selected window is not the visible foreground target.")
    return window_state(hwnd)


def window_state(hwnd):
    _, info = identity(hwnd)
    left, top, right, bottom = visible_bounds(hwnd)
    region = [left + 9, top + 7, right - 9, bottom - 7]
    if region[0] >= region[2] or region[1] >= region[3]:
        raise DesktopError("The target has no usable capture region.")
    screen_left, screen_top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    screen_right = screen_left + user32.GetSystemMetrics(78)
    screen_bottom = screen_top + user32.GetSystemMetrics(79)
    clipped=[max(screen_left,region[0]),max(screen_top,region[1]),min(screen_right,region[2]),min(screen_bottom,region[3])]
    area=max(0,clipped[2]-clipped[0])*max(0,clipped[3]-clipped[1])
    if area < .75*(region[2]-region[0])*(region[3]-region[1]):
        raise DesktopError("Less than 75% of the target is visible on the virtual desktop.")
    region=clipped
    gui = GuiThreadInfo(size=ctypes.sizeof(GuiThreadInfo))
    focused = (gui.focus if related_window(hwnd,win32gui.GetForegroundWindow())
               and user32.GetGUIThreadInfo(0, ctypes.byref(gui)) else None)
    return {
        **info,
        "focus": focused if focused and related_window(hwnd,focused) else None,
        "region": region,
        "dpi": user32.GetDpiForWindow(hwnd),
    }


def related_window(hwnd, other):
    if not hwnd or not other:
        return False
    try:
        root = win32gui.GetAncestor(other, 2) or other
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        owner = win32gui.GetAncestor(hwnd, 3)
        return (win32process.GetWindowThreadProcessId(root)[1] == pid
                or bool(owner and owner == win32gui.GetAncestor(root, 3)))
    except win32gui.error:
        return False


def covered_by_target(hwnd, point):
    hit = win32gui.WindowFromPoint(tuple(point))
    try:
        screen_guard(point, expected_hwnd=hwnd,
                     expected_pid=win32process.GetWindowThreadProcessId(hwnd)[1])
    except DesktopError:
        return False
    return bool(hit)


def occlusion_error(point, hwnd):
    try:
        screen_guard(point, expected_hwnd=hwnd,
                     expected_pid=win32process.GetWindowThreadProcessId(hwnd)[1])
    except DesktopError as error:
        return error
    return DesktopError("The window under the point changed. Capture again.")


def bring_for_gesture(snapshot):
    hwnd=snapshot["hwnd"]
    if related_window(hwnd,win32gui.GetForegroundWindow()) and win32gui.GetForegroundWindow()!=hwnd:
        return check_snapshot(snapshot)
    activate(hwnd,snapshot)
    win32gui.SetWindowPos(hwnd,win32con.HWND_TOP,0,0,0,0,
                           win32con.SWP_NOMOVE|win32con.SWP_NOSIZE|win32con.SWP_NOACTIVATE)
    time.sleep(.045)
    return check_snapshot(snapshot)


def restore_foreground(prior, target_hwnd, prior_pid):
    if win32gui.GetForegroundWindow()==prior:
        return True
    if not prior or win32gui.GetForegroundWindow()!=target_hwnd or not win32gui.IsWindow(prior):
        return False

    try:
        if win32process.GetWindowThreadProcessId(prior)[1]!=prior_pid:
            return False
        # Restoration only: never generate input in the prior window.
        user32.SetForegroundWindow(prior)
        deadline=time.monotonic()+.2
        while win32gui.GetForegroundWindow()!=prior and time.monotonic()<deadline:
            time.sleep(.02)
        return win32gui.GetForegroundWindow()==prior
    except (OSError,win32gui.error):
        return False


def foreground_info():
    hwnd=win32gui.GetForegroundWindow()
    try:
        pid=win32process.GetWindowThreadProcessId(hwnd)[1] if hwnd else None
        process=psutil.Process(pid).name() if pid else None
        title=win32gui.GetWindowText(hwnd) if hwnd else ""
    except (psutil.Error,OSError,win32gui.error):
        pid=process=None;title=""
    return {"foregroundHwnd":hwnd or None,"foregroundPid":pid,
            "foregroundProcess":process,"foregroundTitle":title}


def focus_screen(hwnd):
    _,wanted=identity(hwnd)
    if win32gui.IsIconic(hwnd):win32gui.ShowWindow(hwnd,9)
    current=foreground_info()
    if related_window(hwnd,current["foregroundHwnd"]):
        return current
    activate(hwnd,wanted)
    win32gui.SetWindowPos(hwnd,win32con.HWND_TOP,0,0,0,0,
                           win32con.SWP_NOMOVE|win32con.SWP_NOSIZE|win32con.SWP_NOACTIVATE)
    time.sleep(.045)
    current=foreground_info()
    if not related_window(hwnd,current["foregroundHwnd"]):
        raise DesktopError("The requested application could not be focused.")
    return current

def save_new(path, content):
    with path.open("xb") as destination:
        destination.write(content)


def print_window(hwnd, window, region):
    if not print_slot.acquire(blocking=False):
        raise DesktopError("A native window capture is still pending.")
    result = queue.Queue(maxsize=1)

    def render():
        try:
            width, height = window[2] - window[0], window[3] - window[1]
            if width < 1 or height < 1 or width * height > 33_554_432:
                raise DesktopError("The native window dimensions are unsupported.")
            screen = win32gui.GetDC(0)
            try:
                dc = win32ui.CreateDCFromHandle(screen)
                memory = dc.CreateCompatibleDC()
                bitmap = win32ui.CreateBitmap()
                bitmap.CreateCompatibleBitmap(dc, width, height)
                previous = memory.SelectObject(bitmap)
                try:
                    memory.PatBlt((0, 0), (width, height), 0x00000042)  # BLACKNESS
                    image = None
                    if user32.PrintWindow(hwnd, memory.GetSafeHdc(), PW_RENDERFULLCONTENT):
                        image = Image.frombytes("RGB", (width, height), bitmap.GetBitmapBits(True),
                                                "raw", "BGRX", 0, 1)
                        crop = [region[i] - window[i % 2] for i in range(4)]
                        image = image.crop(crop)
                        if all(low == high for low, high in image.getextrema()):
                            image = None
                finally:
                    memory.SelectObject(previous)
                    memory.DeleteDC()
                    win32gui.DeleteObject(bitmap.GetHandle())
            finally:
                win32gui.ReleaseDC(0, screen)
        except Exception as error:
            image = error
        finally:
            print_slot.release()
        result.put(image)

    threading.Thread(target=render, daemon=True).start()
    try:
        image = result.get(timeout=3)
    except queue.Empty as error:
        raise DesktopError("Native window capture timed out.") from error
    if isinstance(image, Exception):
        raise DesktopError("Native window capture failed.") from image
    return image


def check_corners(hwnd, region):
    for x, y in ((0, 1), (0, 3), (2, 1), (2, 3)):
        point = [region[x] - (x == 2), region[y] - (y == 3)]
        if not covered_by_target(hwnd, point):
            raise DesktopError("Another window overlaps a corner of the capture.")


def read_frame(hwnd, *, require_foreground=False, allow_foreground=True, native_region=None):
    if hwnd==0:
        region=native_region or [0,0,user32.GetSystemMetrics(0),user32.GetSystemMetrics(1)]
        for _ in range(2):
            before=foreground_info()
            image=ImageGrab.grab(bbox=tuple(region),all_screens=True)
            after=foreground_info()
            if before["foregroundHwnd"]==after["foregroundHwnd"]:
                return {"hwnd":0,"target":"screen","region":region,"captureMethod":"screen",**after},image
        raise DesktopError("Foreground changed during screen capture. Reobserve before input.")
    _, before = identity(hwnd)
    observed = target if require_foreground else window_state
    minimized = bool(win32gui.IsIconic(hwnd))
    image = None
    if not minimized:
        state = observed(hwnd)
        window = win32gui.GetWindowRect(hwnd)
        image = print_window(hwnd, window, state["region"])
        after = observed(hwnd)
        if any(state[k] != after[k] for k in GEOMETRY) or win32gui.GetWindowRect(hwnd) != window:
            raise DesktopError("The target changed during capture.")
        state = after
    if image is None:
        if not allow_foreground:
            raise DesktopError("Background capture unavailable; no foreground activation requested.")
        if not require_foreground:
            activate(hwnd, before)
        state = target(hwnd)
        check_corners(hwnd,state["region"])
        image=ImageGrab.grab(bbox=tuple(state["region"]),all_screens=True)
        after=target(hwnd)
        if any(state[key]!=after[key] for key in GEOMETRY):
            raise DesktopError("Target changed during foreground capture.")
        check_corners(hwnd,after["region"])
        method = "foreground"
    else:
        method = "PrintWindow"
    foreground = related_window(hwnd,win32gui.GetForegroundWindow())
    if (require_foreground or method == "foreground") and not foreground:
        raise DesktopError("The target lost foreground focus before publishing the capture.")
    if not foreground:
        state["focus"] = None
    state.update(captureMethod=method,foreground=foreground,target="window")
    return state,image


def publish_image(state,image,destination,*,zoom=False):
    width,height=image.size
    if width>1280 and not zoom:
        image=image.resize((1280,max(1,round(height*1280/width))),Image.Resampling.LANCZOS)
    transform={"origin":state["region"][:2],"scale":image.width/width,
               "pixelScale":[width/image.width,height/image.height],"size":list(image.size)}
    frame=io.BytesIO();image.convert("RGB").save(frame,format="JPEG",quality=80,optimize=True)
    state.update(transform,captured=time.time(),image=destination.with_suffix(".jpg").name,zoom=zoom)
    save_new(destination.with_suffix(".jpg"),frame.getvalue())
    save_new(destination, json.dumps(state, indent=2).encode("utf-8"))
    return state


def screen_crop(region):
    width,height=user32.GetSystemMetrics(0),user32.GetSystemMetrics(1)
    display_width=min(1280,width);display_height=round(height*display_width/width)
    left,top,right,bottom=region
    if not (0<=left<right<=display_width and 0<=top<bottom<=display_height):
        raise DesktopError(f"Region must lie within the {display_width}x{display_height} screen image.")
    return [round(left*width/display_width),round(top*height/display_height),round(right*width/display_width),round(bottom*height/display_height)]


def capture(get_client,hwnd,destination,*,require_foreground=False,allow_foreground=True,region=None,native_region=None,stabilize=None,zoom=False):
    if region is not None:
        native_region=screen_crop(region);zoom=True
    options=dict(require_foreground=require_foreground,allow_foreground=allow_foreground,native_region=native_region)
    state,image=read_frame(hwnd,**options)
    if stabilize is not None:
        deadline=time.monotonic()+.45
        for _ in range(3):
            if time.monotonic()+.12>deadline:break
            stabilize.pause(.12)
            next_state,next_image=read_frame(hwnd,**options)
            if image.size==next_image.size:
                small=(min(320,image.width),min(180,image.height))
                diff=ImageChops.difference(image.resize(small),next_image.resize(small))
                stable=all(high<=12 for low,high in diff.getextrema())
            else:stable=False
            state,image=next_state,next_image
            if stable:break
    return publish_image(state,image,destination,zoom=zoom)


def frame_diff(before,after,before_path,after_path):
    with Image.open(before_path) as source, Image.open(after_path) as target_image:
        a=source.convert("RGB");b=target_image.convert("RGB")
    if a.size!=b.size or before["region"]!=after["region"]:
        return {"screenChanged":True,"changePercent":100.0,"diffBox":[0,0,*b.size]}
    if after["hwnd"]==0:
        bottom=screen_work_bottom()
        cut=max(1,min(b.height,round((bottom-after["region"][1])/after["pixelScale"][1])))
        a=a.crop((0,0,a.width,cut));b=b.crop((0,0,b.width,cut))
    difference=ImageChops.difference(a,b)
    channels=difference.split();maximum=ImageChops.lighter(ImageChops.lighter(channels[0],channels[1]),channels[2])
    mask=maximum.point(lambda value:255 if value>18 else 0)
    count=mask.histogram()[255];area=mask.width*mask.height
    meaningful=count>=max(12,round(area*.00005))
    return {"screenChanged":meaningful,"changePercent":round(100*count/area,2),"diffBox":list(mask.getbbox()) if meaningful else None}


def screen_work_bottom():
    height=user32.GetSystemMetrics(1)
    bottom=height-round(height*44/1080)
    try:bottom=min(bottom,win32api.GetMonitorInfo(win32api.MonitorFromPoint((0,0),2))["Work"][3])
    except (OSError,win32gui.error):pass
    return max(0,bottom)


def draw_coordinate_grid(image, interval):
    draw = ImageDraw.Draw(image, "RGBA")
    width, height = image.size
    for x in range(0, width, interval):
        draw.line((x, 0, x, 7), fill=(255, 255, 255, 145))
        draw.text((x + 2, 1), str(x), fill=(255, 255, 255, 190),
                  stroke_width=1, stroke_fill=(0, 0, 0, 145))
    for y in range(interval, height, interval):
        draw.line((0, y, 7, y), fill=(255, 255, 255, 145))
        draw.text((2, y + 2), str(y), fill=(255, 255, 255, 190),
                  stroke_width=1, stroke_fill=(0, 0, 0, 145))
        for x in range(interval, width, interval):
            draw.line((x-3, y, x+3, y), fill=(255, 255, 255, 48))
            draw.line((x, y-3, x, y+3), fill=(0, 0, 0, 48))


def annotate_image(path,after,points,*,grid=False):
    with Image.open(path) as source:image=source.convert("RGB")
    if grid:
        draw_coordinate_grid(image, 50 if after.get("zoom") else 100)
    draw=ImageDraw.Draw(image);mapped=[]
    for number,point in enumerate(points,1):
        x,y=[round((value-origin)/factor) for value,origin,factor in zip(point,after["origin"],after["pixelScale"])]
        if not (0<=x<image.width and 0<=y<image.height):continue
        mapped.append([x,y]);r=9
        draw.ellipse((x-r,y-r,x+r,y+r),outline="#ffffff",width=4)
        draw.ellipse((x-r,y-r,x+r,y+r),outline="#ff2020",width=2)
        draw.line((x-6,y,x+6,y),fill="#ff2020",width=2);draw.line((x,y-6,x,y+6),fill="#ff2020",width=2)
        if len(points)>1:draw.text((x+11,y-9),str(number),fill="#ff2020",stroke_width=1,stroke_fill="#ffffff")
    name=path.with_name(path.stem+"-annotated.jpg")
    image.save(name,format="JPEG",quality=85,optimize=True)
    return name,mapped


def load_snapshot(path):
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if not 0 <= time.time() - snapshot["captured"] <= MAX_SNAPSHOT_AGE:
        raise DesktopError("The snapshot expired. Capture the window again.")
    return snapshot


def check_snapshot(snapshot):
    current = target(snapshot["hwnd"])
    if any(snapshot[key] != current[key] for key in ("pid", "started", "class", "region", "dpi")):
        raise DesktopError("The selected window changed. Capture and inspect it again.")
    return current


def check_window(snapshot):
    current=window_state(snapshot["hwnd"])
    if any(snapshot[key]!=current[key] for key in GEOMETRY):
        raise DesktopError("The selected window changed. Capture and inspect it again.")
    return current


def settled_focus(snapshot):
    deadline = time.monotonic() + 0.65
    previous = None
    stable_since = time.monotonic()
    while time.monotonic() < deadline:
        current = check_snapshot(snapshot)["focus"]
        if current != previous:
            previous, stable_since = current, time.monotonic()
        elif current and time.monotonic() - stable_since >= 0.12:
            return current
        time.sleep(0.03)
    raise DesktopError("No stable child or top-level keyboard focus in the selected window.")


def screen_point(snapshot, pixel):
    if any(not 0 <= value < size for value, size in zip(pixel, snapshot["size"])):
        raise DesktopError("The chosen pixel is outside the inspected image.")
    x, y = (origin + round(value * factor)
            for origin, value, factor in zip(snapshot["origin"],pixel,snapshot.get("pixelScale",[snapshot["scale"]]*2)))
    return [x, y]


def drag_points(start, end):
    steps = max(abs(end[0] - start[0]), abs(end[1] - start[1])) // 8 + 1
    return [
        [round(a + (b - a) * i / steps) for a, b in zip(start, end)]
        for i in range(steps + 1)
    ]


def closed_window(hwnd,stop):
    if not win32gui.IsWindow(hwnd):return True
    if win32gui.IsWindowVisible(hwnd) and related_window(hwnd,win32gui.GetForegroundWindow()):
        return False
    deadline=time.monotonic()+.25
    while time.monotonic()<deadline:
        if not win32gui.IsWindow(hwnd):return True
        stop.pause(.015)
    return False


def screen_guard(point=None, *, switch_only=False, expected_pid=None, expected_hwnd=None):
    handle = win32gui.WindowFromPoint(tuple(point)) if point is not None else win32gui.GetForegroundWindow()
    root = win32gui.GetAncestor(handle, 2) if handle else 0
    evidence = dict(targetProcess=None, targetClass=None, targetHwnd=handle or None,
                    expectedHwnd=expected_hwnd, expectedPid=expected_pid)
    if not root:
        raise DesktopError("No visible desktop input target.", **evidence)
    try:
        pid = win32process.GetWindowThreadProcessId(handle)[1]
        name = psutil.Process(pid).name().casefold()
        evidence.update(targetProcess=name, targetClass=win32gui.GetClassName(handle))
        root_pid = win32process.GetWindowThreadProcessId(root)[1]
        root_name = psutil.Process(root_pid).name().casefold()
    except (psutil.Error, OSError, win32gui.error):
        raise DesktopError("Could not verify desktop input target.", **evidence)
    agents = {"antigravity.exe", "antigravity ide.exe", "codex.exe"}
    protected = agents | {"consent.exe", "credentialuibroker.exe", "logonui.exe", "lockapp.exe"}
    if switch_only and name in agents and root_name in agents:
        return
    if {name, root_name} & protected:
        raise DesktopError("Input into agent approval or protected system windows is blocked.", **evidence)
    if expected_pid is not None and not (
            pid == expected_pid or (expected_hwnd and win32gui.IsWindow(expected_hwnd)
            and win32process.GetWindowThreadProcessId(expected_hwnd)[1] == expected_pid
            and related_window(expected_hwnd, root))):
        raise DesktopError(f"Desktop target changed to {name}. Focus the intended app and capture again.", **evidence)


IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".bmp": "BMP"}


def image_path(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise DesktopError("Invalid clipboard image path.")
    path = Path(value)
    if path.suffix.lower() not in IMAGE_FORMATS:
        raise DesktopError("Clipboard image requires PNG, JPEG, WEBP or BMP.")
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise DesktopError("Clipboard image file does not exist or is inaccessible.")
    if not path.is_file() or path.suffix.lower() not in IMAGE_FORMATS:
        raise DesktopError("Clipboard image requires an existing image file.")
    return path


def clipboard_image(value):
    path = image_path(value)
    try:
        with Image.open(path, formats=[IMAGE_FORMATS[path.suffix.lower()]]) as image:
            with io.BytesIO() as buffer:
                image.convert("RGB").save(buffer, format="BMP")
                dib = buffer.getvalue()[14:]
    except (OSError, ValueError, Image.DecompressionBombError):
        raise DesktopError("Could not decode clipboard image.")
    # A real clipboard owner is required after EmptyClipboard.
    owner = win32gui.CreateWindowEx(0, "STATIC", "", 0, 0, 0, 0, 0, 0, 0, 0, None)
    try:
        for attempt in range(10):
            try:
                win32clipboard.OpenClipboard(owner)
                break
            except win32gui.error:
                if attempt == 9:
                    raise DesktopError("Windows clipboard is busy.")
                time.sleep(.02)
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_DIB, dib)
        except win32gui.error as error:
            raise DesktopError("Could not write the image to Windows clipboard.") from error
        finally:
            win32clipboard.CloseClipboard()
    finally:
        win32gui.DestroyWindow(owner)


def normalized_label(value):
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold())
                   if not unicodedata.combining(char))


def verify_expected_element(expected, element, parent, *, index, remaining, pixel, point):
    if expected is None:
        return
    label = normalized_label(expected)
    if label and any(label in normalized_label(item.get(key, ""))
                     for item in (element, parent) if item
                     for key in ("name", "automationId", "controlType")):
        return
    raise DesktopError("Expected click control not found; batch stopped before mouse input.",
                       abortedStepIndex=index, remainingStepsSkipped=remaining,
                       expected=expected, actualElement=element, pixel=list(pixel),
                       screenPoint=list(point))


def perform(client,args,destination,paste_text=None):
    from contextlib import contextmanager
    from native_input import EscapeStop,Stopped,click,drag,scroll,shortcut,type_text,normalize_shortcut
    from ui_tree import act_many, element_from_point
    from cu_overlay import Overlay,VISUAL_SESSION
    initial=load_snapshot(args.snapshot)
    hwnd=initial["hwnd"]
    screen=hwnd==0
    focus_hwnd=getattr(args,"focus_hwnd",None)
    if focus_hwnd is not None and not screen:raise DesktopError("focus_hwnd requires a screen snapshot.")
    steps=args.steps if args.action=="batch" else [dict(action=args.action,**({"pixel":args.pixel,"expect":getattr(args,"expect",None)} if args.action=="click" else {"start":args.start,"end":args.end} if args.action=="drag" else {"text":paste_text if paste_text is not None else args.text_file.read_text(encoding="utf-8-sig")}))]
    has_uia=any(step["action"] in {"invoke","set_value"} for step in steps)
    if screen and has_uia:raise DesktopError("UIA requires a window snapshot.")
    background=has_uia and all(step["action"] in {"invoke","set_value","wait_ms"} for step in steps)
    prior=win32gui.GetForegroundWindow()
    try:prior_pid=win32process.GetWindowThreadProcessId(prior)[1] if prior else None
    except win32gui.error:prior_pid=None
    restored=None;uia_results=[];closed=False;after=None;points=[]
    clicked_elements=[]
    expected_pid=initial.get("foregroundPid") if screen else None
    expected_hwnd=initial.get("foregroundHwnd") if screen else hwnd
    if screen and expected_pid is None and any(step["action"]!="wait_ms" for step in steps):
        raise DesktopError("Screen snapshot has no verified foreground. Capture again.")
    def screen_focus():
        if focus_hwnd is not None:
            current=focus_screen(focus_hwnd)
        else:current=foreground_info()
        screen_guard(expected_pid=expected_pid, expected_hwnd=expected_hwnd)
    def focus():
        stop.check()
        if screen:
            screen_focus();return None
        if not related_window(hwnd,win32gui.GetForegroundWindow()):activate(hwnd,initial)
        screen_guard(expected_pid=initial["pid"], expected_hwnd=hwnd)
        return check_snapshot(initial)
    def verify(point):
        stop.check()
        if screen:
            screen_focus();screen_guard(point,expected_pid=expected_pid,expected_hwnd=expected_hwnd);return
        focus()
        if not covered_by_target(hwnd,point):
            bring_for_gesture(initial);stop.check()
            if not covered_by_target(hwnd,point):raise occlusion_error(point, hwnd)
    def key(value):
        if screen and normalize_shortcut(value)=="alt+tab" and focus_hwnd is None:
            screen_guard(switch_only=True)
        else:focus()
        stop.check();shortcut(value,stop)
    @contextmanager
    def silent_scope():
        VISUAL_SESSION.close()
        with EscapeStop() as local_stop,Overlay(hwnd,local_stop) as local_overlay:
            yield local_stop,local_overlay
    scope=silent_scope() if background else VISUAL_SESSION.action(hwnd,end=getattr(args,"end_session",False))
    try:
        with scope as (stop,overlay):
            if screen and (focus_hwnd is not None or any(step["action"]!="wait_ms" for step in steps)):
                screen_focus()
            # Compare the actual clean UI immediately before and after the batch.
            baseline_path=destination.with_name(destination.stem+"-before.json")
            baseline=capture(None,hwnd,baseline_path,native_region=initial["region"] if screen else None,
                             zoom=screen and initial.get("zoom",False),allow_foreground=not background)
            index=0
            while index<len(steps):
                step=steps[index];index+=1
                stop.check()
                if not screen:check_window(initial)
                action=step["action"]
                if action in {"invoke","set_value"}:
                    group=[step]
                    while index<len(steps) and steps[index]["action"] in {"invoke","set_value"}:
                        group.append(steps[index]);index+=1
                    uia_results.extend(act_many(hwnd,group,stop))
                elif action=="wait_ms":stop.pause(step["ms"]/1000)
                elif action in {"click","scroll","drag"}:
                    if not screen:bring_for_gesture(initial)
                    stop.check()
                    if action=="drag":
                        endpoints=[screen_point(initial,step[k]) for k in ("start","end")]
                        drag(drag_points(*endpoints),stop,verify)
                        points.extend(endpoints)
                    else:
                        point=screen_point(initial,step["pixel"])
                        if action=="click":
                            def verify_click(target_point):
                                verify(target_point)
                                element, parent = element_from_point(target_point, stop)
                                verify_expected_element(step.get("expect"), element, parent,
                                    index=index-1, remaining=len(steps)-index,
                                    pixel=step["pixel"], point=target_point)
                                verify(target_point)
                                clicked_elements.append(element)
                            click(point,step.get("button","left"),step.get("clicks",1),stop,verify_click)
                        else:scroll(point,step["direction"],step["amount"],stop,verify)
                        points.append(point)
                    if not screen:stop.pause(.04)
                elif action=="shortcut":key(step["key"])
                elif action=="clipboard_image":
                    focus();clipboard_image(step["path"])
                elif action in {"keys","paste"}:
                    text=step["text"]
                    if not text or any(not char.isprintable() and char not in "\n\t" for char in text):raise DesktopError("Invalid text input.")
                    focus();type_text(text,stop,focus)
                stop.check()
                if not screen and action in {"click","drag","shortcut","invoke","set_value"} and (
                        not win32gui.IsWindow(hwnd) or (not background and closed_window(hwnd,stop))):
                    closed=True;break
            if not closed:
                if has_uia and background:
                    try:restored=restore_foreground(prior,hwnd,prior_pid)
                    except Exception:restored=False
                if screen and focus_hwnd is not None:screen_focus()
                try:
                    after=capture(None,hwnd,destination,require_foreground=not background and not screen,
                                  allow_foreground=not background,native_region=initial["region"] if screen else None,
                                  zoom=screen and initial.get("zoom",False),stabilize=stop)
                    if screen and focus_hwnd is not None and not related_window(focus_hwnd,after["foregroundHwnd"]):
                        raise DesktopError("The focused app changed before the final capture.")
                except DesktopError:
                    if not screen and closed_window(hwnd,stop):closed=True
                    else:raise
                if has_uia and not background:
                    try:restored=restore_foreground(prior,hwnd,prior_pid)
                    except Exception:restored=False
                stop.check()
    except Stopped as error:
        raise DesktopError(str(error)) from error
    if closed:
        VISUAL_SESSION.close()
        return {"action":args.action,"closed":True,"overlay":overlay.result,
                **({"clickedElement":clicked_elements[-1]} if clicked_elements else {})}
    result={"action":args.action,"after":str(destination),"originBefore":initial["origin"],"originAfter":after["origin"],"scaleBefore":initial["scale"],"scaleAfter":after["scale"],"captureMethodAfter":after["captureMethod"],"uia":uia_results,"overlay":overlay.result,**{key:after[key] for key in ("hwnd","target","region","origin","scale","pixelScale","size","image")}}
    result.update(frame_diff(baseline,after,baseline_path.with_suffix(".jpg"),destination.with_suffix(".jpg")))
    if screen:result.update({key:after[key] for key in ("foregroundHwnd","foregroundPid","foregroundProcess","foregroundTitle")})
    if points:
        result["lastClickScreen"]=points[-1]
        result["lastClick"]=[round((value-origin)/factor) for value,origin,factor in zip(points[-1],after["origin"],after["pixelScale"])]
    if clicked_elements:
        result["clickedElement"] = clicked_elements[-1]
        if len(clicked_elements) > 1:
            result["clickedElements"] = clicked_elements
    if args.action == "batch":
        marked = points if getattr(args,"annotate",True) else []
        grid = getattr(args,"grid",True)
        if marked or grid:
            display,_ = annotate_image(destination.with_suffix(".jpg"),after,marked,grid=grid)
            result["displayImage"] = display.name
        result["grid"] = grid
        if grid:
            result["gridInterval"] = 50 if after.get("zoom") else 100
    if has_uia:
        result["foregroundRestored"]=restored
        if not restored:result["warning"]="UIA completed; prior foreground could not be restored."
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("foreground")
    observe = commands.add_parser("capture")
    observe.add_argument("--hwnd", type=lambda value: int(value, 0), default=0)
    observe.add_argument("--output", type=Path, required=True)
    for name in ("click", "drag", "paste"):
        action = commands.add_parser(name)
        action.add_argument("--snapshot", type=Path, required=True)
        action.add_argument("--output", type=Path, required=True)
        if name == "click":
            action.add_argument("--pixel", nargs=2, type=int, required=True)
        elif name == "drag":
            action.add_argument("--start", nargs=2, type=int, required=True)
            action.add_argument("--end", nargs=2, type=int, required=True)
        else:
            action.add_argument("--text-file", type=Path, required=True)
            action.add_argument("--replace-clipboard", action="store_true",
                                help="Allow disposal of the current clipboard contents.")
    args = parser.parse_args()
    if args.action == "foreground":
        print(json.dumps(target(win32gui.GetForegroundWindow()), ensure_ascii=True))
        return
    destination = args.output.resolve()
    if destination.suffix.lower() != ".json":
        parser.error("--output must be a new JSON file")
    destination.parent.mkdir(parents=True, exist_ok=True)
    expected = [destination, destination.with_suffix(".jpg")]
    if any(path.exists() for path in expected):
        parser.error("an evidence destination already exists")
    try:
        if args.action == "capture":
            result = capture(None, args.hwnd, destination)
        else:
            result = perform(None, args, destination)
        print(json.dumps(result, ensure_ascii=True))
    except (DesktopError, OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()

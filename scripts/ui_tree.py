"""Bounded, read-only UI Automation for a verified top-level window."""
import atexit
import json
import queue
import threading
import subprocess
import sys
import time
from ctypes.wintypes import POINT
from pathlib import Path
import win32gui

if __name__ == "__main__" and sys.argv[1:2] in (["point"], ["point-worker"]):
    # Point queries need physical coordinates, but no imaging or process inventory.
    import ctypes
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
else:
    from desktop import DesktopError, identity, window_state, GEOMETRY

TYPES = {50000:"Button",50002:"CheckBox",50003:"ComboBox",50004:"Edit",
         50005:"Hyperlink",50007:"ListItem",50011:"MenuItem",50013:"RadioButton",50019:"TabItem"}


def inspect_tree(hwnd):
    _, before = identity(hwnd)
    if win32gui.GetAncestor(hwnd,2)!=hwnd:
        raise DesktopError("Choose a top-level app window.")
    try:
        result = subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),str(hwnd)],
                                capture_output=True,encoding="utf-8",timeout=12,
                                creationflags=subprocess.CREATE_NO_WINDOW,check=True)
    except (subprocess.SubprocessError,OSError) as error:
        raise DesktopError("UI Automation could not read this window within the limit.") from error
    _, after = identity(hwnd)
    if any(before[key] != after[key] for key in ("pid","started","class")):
        raise DesktopError("The target changed during UI Automation.")
    return json.loads(result.stdout)


def act_many(hwnd,steps,stop):
    before=identity(hwnd)[1]
    proc=subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),str(hwnd),"action"],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        proc.stdin.write(json.dumps(steps));proc.stdin.close()
        deadline=time.monotonic()+max(12,len(steps)*2)
        while proc.poll() is None:
            stop.check()
            if time.monotonic()>deadline:
                raise DesktopError("UIA action timed out.")
            stop.pause(.02)
        if proc.returncode:
            raise DesktopError("UIA action failed or control was ambiguous/unavailable.")
        stop.check()
        if any(identity(hwnd)[1][key]!=before[key] for key in ("pid","started","class")):
            raise DesktopError("The UI Automation target changed.")
        results=json.loads(proc.stdout.read())
        return results
    finally:
        if proc.poll() is None:proc.kill();proc.wait()


class PointWorker:
    def __init__(self):
        self.process = None
        self.job = None
        self.reader = None
        self.lock = threading.RLock()
        self.timer = None

    def close(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            process, self.process = self.process, None
            reader, self.reader = self.reader, None
            job, self.job = self.job, None
            if job is not None:
                job.Close()
            if process is not None:
                if process.poll() is None:
                    process.kill()
                try:
                    process.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    return
                finally:
                    process.stdin.close()
                    if reader is None:
                        process.stdout.close()
                    elif reader.is_alive():
                        reader.join(.2)

    def _expire(self):
        with self.lock:
            if self.timer is threading.current_thread():
                self.close()

    def start(self):
        with self.lock:
            self._start()
            if self.timer:
                self.timer.cancel()
            self.timer = threading.Timer(35, self._expire)
            self.timer.daemon = True
            self.timer.start()

    def _start(self):
        if self.process is not None and self.process.poll() is None:
            return
        self.close()
        import win32api
        import win32con
        import win32job
        try:
            self.job = win32job.CreateJobObject(None, "")
            limits = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limits)
            self.process = subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).resolve()), "point-worker"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
            handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE,
                                          False, self.process.pid)
            try:
                win32job.AssignProcessToJobObject(self.job, handle)
            finally:
                handle.Close()
            self.responses = queue.Queue()
            self.start_time = time.monotonic()
            self.ready = threading.Event()
            process, responses = self.process, self.responses
            ready = self.ready
            def read_responses():
                try:
                    if process.stdout.readline().strip() != "ready":
                        return
                    ready.set()
                    for line in process.stdout:
                        responses.put(line)
                finally:
                    process.stdout.close()
                    responses.put(None)
            reader = threading.Thread(target=read_responses, daemon=True)
            reader.start()
            self.reader = reader
        except Exception:
            self.close()
            raise

    def query(self, point, stop, timeout, include_parent=True):
        with self.lock:
            return self._query(point, stop, timeout, include_parent)

    def _query(self, point, stop, timeout, include_parent=True):
        deadline = time.monotonic() + timeout
        try:
            self.start()
        except Exception:
            return None, None
        try:
            # No outstanding request while COM starts. A short optional lookup
            # can expire without repeatedly killing a healthy cold worker.
            while not self.ready.wait(.01):
                stop.check()
                now = time.monotonic()
                if self.process.poll() is not None or now-self.start_time >= 3:
                    self.close()
                    return None, None
                if now >= deadline:
                    return None, None
            stop.check()
            self.process.stdin.write(json.dumps([point, include_parent]) + "\n")
            self.process.stdin.flush()
            while time.monotonic() < deadline:
                stop.check()
                try:
                    line = self.responses.get(timeout=min(.01, max(0, deadline-time.monotonic())))
                except queue.Empty:
                    continue
                if line is None or time.monotonic() >= deadline:
                    break
                result = json.loads(line)
                return result["element"], result["parent"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        except BaseException:
            self.close()
            raise
        self.close()
        return None, None


POINT_WORKER = PointWorker()
atexit.register(POINT_WORKER.close)


def element_from_point(point, stop, expect=None):
    started=time.monotonic()
    element,parent=POINT_WORKER.query(point,stop,3.0 if expect is not None else .25,
                                      include_parent=expect is not None)
    # Chromium may expose an unnamed pane until its accessibility tree is active.
    if (expect and not parent and element and element.get("controlType")=="Pane"
            and not element.get("name") and not element.get("automationId")
            and time.monotonic()-started<2.5):
        stop.pause(.20)
        return POINT_WORKER.query(point,stop,.30,include_parent=True)
    return element,parent


def point_automation():
    import comtypes.client
    import win32api
    module = comtypes.client.GetModule(str(Path(win32api.GetSystemDirectory())/"UIAutomationCore.dll"))
    automation = comtypes.client.CreateObject(module.CUIAutomation, interface=module.IUIAutomation)
    return module, automation


def read_point(x, y, context=None, *, include_parent=True):
    module, automation = context or point_automation()
    element = automation.ElementFromPoint(POINT(x, y))
    if not element:
        return {"element": None, "parent": None}

    control_types = {getattr(module, name): name[4:-13]
                     for name in dir(module) if name.startswith("UIA_") and name.endswith("ControlTypeId")}

    def details(item):
        kind = item.CurrentControlType
        return {"name": str(item.CurrentName or "")[:512],
                "automationId": str(item.CurrentAutomationId or "")[:512],
                "controlType": control_types.get(kind) or str(item.CurrentLocalizedControlType or "")[:160]}

    result = {"element": details(element), "parent": None}
    if not include_parent:
        return result
    try:
        parent = automation.ControlViewWalker.GetParentElement(element)
        if parent and (parent.CurrentControlType in TYPES or any(
                parent.GetCurrentPropertyValue(prop) is True for prop in
                (module.UIA_IsInvokePatternAvailablePropertyId,
                 module.UIA_IsSelectionItemPatternAvailablePropertyId,
                 module.UIA_IsTogglePatternAvailablePropertyId,
                 module.UIA_IsValuePatternAvailablePropertyId,
                 module.UIA_IsExpandCollapsePatternAvailablePropertyId))):
            result["parent"] = details(parent)
    except Exception:
        pass
    return result


def read(hwnd, actions=None):
    module, automation = point_automation()
    walker = automation.ControlViewWalker
    request=automation.CreateCacheRequest()
    request.TreeScope=1  # TreeScope_Element
    for property_id in (30001,30003,30005,30010,30022):
        request.AddProperty(property_id)
    state=window_state(hwnd)
    def verify_geometry():
        current=window_state(hwnd)
        if any(current[k]!=state[k] for k in GEOMETRY):
            raise DesktopError("Window moved or DPI changed during UI Automation.")
    left,top,right,bottom=state["region"]
    traversals=0

    def traversal():
        nonlocal traversals
        traversals+=1
        nodes=[];elements={};visited=0
        def walk(element,depth,cached):
            nonlocal visited
            if not element or depth>5 or len(nodes)>=80 or visited>=500:return
            visited+=1
            kind=TYPES.get(element.CachedControlType if cached else element.CurrentControlType)
            if kind and not (element.CachedIsOffscreen if cached else element.CurrentIsOffscreen):
                rect=element.CachedBoundingRectangle if cached else element.CurrentBoundingRectangle
                x,y=(rect.left+rect.right)//2,(rect.top+rect.bottom)//2
                if left<=x<right and top<=y<bottom:
                    name=str((element.CachedName if cached else element.CurrentName) or "")
                    enabled=element.CachedIsEnabled if cached else element.CurrentIsEnabled
                    nodes.append({"name":name[:160],"type":kind,"enabled":bool(enabled),"center":[x-left,y-top]})
                    elements.setdefault(name,[]).append(element)
            if depth<5:
                child=walker.GetFirstChildElementBuildCache(element,request) if cached else walker.GetFirstChildElement(element)
                while child and len(nodes)<80 and visited<500:
                    walk(child,depth+1,cached)
                    child=walker.GetNextSiblingElementBuildCache(child,request) if cached else walker.GetNextSiblingElement(child)
        try:walk(automation.ElementFromHandleBuildCache(hwnd,request),0,True)
        except Exception:
            nodes.clear();elements.clear();visited=0
            walk(automation.ElementFromHandle(hwnd),0,False)
        return nodes,elements,len(nodes)>=80 or visited>=500

    nodes,elements,truncated=traversal()
    if not actions:
        verify_geometry()
        return {"hwnd":hwnd,"origin":[left,top],"scale":1,"nodes":nodes,"truncated":truncated}
    results=[]
    for action in actions:
        verify_geometry()
        def matching():
            found=[]
            for element in elements.get(action["name"],[]):
                try:
                    if element.CurrentName==action["name"] and element.CurrentIsEnabled and not element.CurrentIsOffscreen:
                        found.append(element)
                except Exception:pass
            return found
        matches=matching()
        if not matches:
            nodes,elements,truncated=traversal()
            matches=matching()
        if len(matches)!=1 or truncated:raise DesktopError("Expected exactly one enabled matching control.")
        element=matches[0]
        previous=win32gui.GetForegroundWindow()
        if action["action"]=="invoke":
            pattern=element.GetCurrentPattern(10000).QueryInterface(module.IUIAutomationInvokePattern)
            pattern.Invoke()
        else:
            if element.CurrentIsPassword:
                raise DesktopError("Password input requires manual user interaction.")
            pattern=element.GetCurrentPattern(10002).QueryInterface(module.IUIAutomationValuePattern)
            if pattern.CurrentIsReadOnly:raise DesktopError("Control is read-only.")
            pattern.SetValue(action["text"])
        results.append({"providerActivated":previous!=hwnd and win32gui.GetForegroundWindow()==hwnd,
                        "foregroundUnchanged":win32gui.GetForegroundWindow()==previous,"treeTraversals":traversals})
    return results


if __name__ == "__main__":
    if sys.argv[1] == "point-worker":
        context = point_automation()
        print("ready", flush=True)
        for line in sys.stdin:
            try:
                point, include_parent = json.loads(line)
                result = read_point(*point, context=context, include_parent=include_parent)
                print(json.dumps(result, ensure_ascii=True), flush=True)
            except Exception:
                break
    elif sys.argv[1] == "point":
        print(json.dumps(read_point(*map(int, sys.argv[2:4])), ensure_ascii=True))
    else:
        print(json.dumps(read(int(sys.argv[1]),json.load(sys.stdin) if len(sys.argv)>2 else None),ensure_ascii=True))

"""Bounded, read-only UI Automation for a verified top-level window."""
import json
import subprocess
import sys
import time
from ctypes.wintypes import POINT
from pathlib import Path
import win32gui

from desktop import DesktopError, identity, window_state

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
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,encoding="utf-8",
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
            raise DesktopError("UIA action failed or control was ambiguous/unavailable: "+proc.stderr.read()[-400:])
        stop.check()
        if any(identity(hwnd)[1][key]!=before[key] for key in ("pid","started","class")):
            raise DesktopError("The UI Automation target changed.")
        results=json.loads(proc.stdout.read())
        return results
    finally:
        if proc.poll() is None:proc.kill();proc.wait()


def element_from_point(point, stop):
    """Bound possibly hung UIA providers in a disposable process."""
    try:
        proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()),
                                 "point", *map(str, point)],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError:
        return None, None
    try:
        deadline = time.monotonic() + 3.0
        while proc.poll() is None:
            stop.check()
            if time.monotonic() >= deadline:
                return None, None
            stop.pause(.02)
        if proc.returncode:
            return None, None
        result = json.loads(proc.stdout.read())
        return result["element"], result["parent"]
    except (OSError, ValueError, KeyError):
        return None, None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def read_point(x, y):
    import comtypes.client
    import win32api
    module = comtypes.client.GetModule(str(Path(win32api.GetSystemDirectory())/"UIAutomationCore.dll"))
    automation = comtypes.client.CreateObject(module.CUIAutomation, interface=module.IUIAutomation)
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
    import comtypes.client
    import win32api
    module = comtypes.client.GetModule(str(Path(win32api.GetSystemDirectory())/"UIAutomationCore.dll"))
    automation = comtypes.client.CreateObject(module.CUIAutomation, interface=module.IUIAutomation)
    walker = automation.ControlViewWalker
    request=automation.CreateCacheRequest()
    request.TreeScope=1  # TreeScope_Element
    for property_id in (30001,30003,30005,30010,30022):
        request.AddProperty(property_id)
    state=window_state(hwnd)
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
        if window_state(hwnd)["region"]!=state["region"]:raise DesktopError("Window moved during UI Automation.")
        return {"hwnd":hwnd,"origin":[left,top],"scale":1,"nodes":nodes,"truncated":truncated}
    results=[]
    for action in actions:
        if window_state(hwnd)["region"]!=state["region"]:raise DesktopError("Window moved during UI Automation.")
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
    if sys.argv[1] == "point":
        print(json.dumps(read_point(*map(int, sys.argv[2:4])), ensure_ascii=True))
    else:
        print(json.dumps(read(int(sys.argv[1]),json.load(sys.stdin) if len(sys.argv)>2 else None),ensure_ascii=True))

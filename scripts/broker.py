"""Lazy MCP tools backed by the guarded Windows desktop client."""

from argparse import Namespace
import base64
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

import win32gui

from desktop import DesktopError, capture, perform, target, windows, foreground_info, focus_screen, related_window, image_path, annotate_image
from launch import APPS, launch, open_app
from ui_tree import inspect_tree
from native_input import normalize_shortcut, Stopped
from cu_overlay import VISUAL_SESSION
from cu_progress import CUProgress,ProgressStop

PROGRESS=CUProgress()

POINT = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}
EXPECT = {"type":"string", "minLength":1, "maxLength":160}
SNAPSHOT = {"type": "string", "pattern": "^[a-f0-9]{32}$"}
BATCH_STEPS = {
    "click": {"pixel": POINT, "button": {"enum": ["left", "right"]}, "clicks": {"type":"integer","enum":[1,2]}, "expect": EXPECT},
    "scroll": {"pixel": POINT, "direction": {"enum":["up","down"]}, "amount":{"type":"integer","minimum":1,"maximum":10}},
    "drag": {"start":POINT,"end":POINT},
    "invoke":{"name":{"type":"string","minLength":1,"maxLength":160}},
    "set_value":{"name":{"type":"string","minLength":1,"maxLength":160},"text":{"type":"string","maxLength":32768}},
    "keys": {"text": {"type": "string", "minLength":1,"maxLength":2000}},
    "shortcut": {"key": {"type": "string", "maxLength": 20}},
    "paste": {"text": {"type": "string", "minLength": 1, "maxLength": 32768}},
    "clipboard_image": {"path": {"type": "string", "minLength": 1}},
    "wait_ms": {"ms": {"type": "integer", "minimum": 0, "maximum": 5000}},
}


def schema(properties, optional=()):
    return {"type": "object", "properties": properties, "required": [key for key in properties if key not in optional],
            "additionalProperties": False}


TOOLS = {
    "foreground": ("Identify or explicitly focus an allowed window.", {"hwnd":{"type":"integer","minimum":1}}),
    "windows": ("List visible supported windows and their bounds.", {}),
    "ui_tree": ("Read visible interactive controls in a window without activating it.", {"hwnd": {"type":"integer","minimum":1}}),
    "launch": ("Reuse an app window or open a locally enabled app alias.", {"app": {"type": "string", "enum": list(APPS)}}),
    "open_app": ("Resolve and open an installed app by name, with explicit user approval.", {"name":{"type":"string","minLength":1,"maxLength":100}}),
    "capture": ("Capture the primary screen (hwnd omitted or 0) or a window. Returns a JPEG and snapshot ID.",
                {"hwnd": {"type": "integer", "minimum": 0},"target":{"enum":["screen","window"]},
                 "focus_hwnd":{"type":"integer","minimum":1},"grid":{"type":"boolean","default":True},"region":{"type":"array","items":{"type":"integer"},"minItems":4,"maxItems":4}}),
    "click": ("Left click an inspected image pixel from a fresh snapshot.",
              {"snapshot": SNAPSHOT, "pixel": POINT,"expect":EXPECT}),
    "drag": ("Drag between inspected image pixels within the target.",
             {"snapshot": SNAPSHOT, "start": POINT, "end": POINT}),
    "paste": ("Type Unicode text without changing the clipboard.",
              {"snapshot": SNAPSHOT, "text": {"type": "string", "minLength": 1, "maxLength": 32768}}),
    "batch": ("Run verified gestures or native UIA actions and return one image. Physical Escape cancels.",
              {"snapshot": SNAPSHOT,"end_session":{"type":"boolean"},"focus_hwnd":{"type":"integer","minimum":1},
               "annotate":{"type":"boolean"}, "grid":{"type":"boolean","default":True}, "steps": {"type": "array", "minItems": 0, "maxItems": 20,
                "items": {"oneOf": [schema({"action": {"const": action}, **fields}, ("button","clicks","expect") if action=="click" else ())
                                    for action, fields in BATCH_STEPS.items()]}}}),
}


OPTIONAL={"foreground":("hwnd",),"capture":("hwnd","target","focus_hwnd","region","grid"),"click":("expect",),"batch":("end_session","focus_hwnd","annotate","grid")}


def describe():
    return [{"name": name, "description": description, "inputSchema": schema(properties,OPTIONAL.get(name,()))}
            for name, (description, properties) in TOOLS.items()]


def validate_steps(steps,allow_empty=False):
    if not isinstance(steps, list) or not (0 if allow_empty else 1) <= len(steps) <= 20:
        raise DesktopError("A batch needs one to twenty steps.")
    for index, step in enumerate(steps):
        action = step.get("action") if isinstance(step, dict) else None
        if not isinstance(action, str) or action not in BATCH_STEPS:
            raise DesktopError("Unknown batch step or unexpected parameters.")
        fields = {"action", *BATCH_STEPS[action]}
        required = fields - {"button", "clicks", "expect"} if action == "click" else fields
        if not required <= set(step) <= fields:
            raise DesktopError("Unknown batch step or unexpected parameters.")
        if action in {"click","scroll"}:
            points = step["pixel"]
            if not isinstance(points, list) or len(points) != 2 or any(type(p) is not int for p in points):
                raise DesktopError("Expected a pair of integer image coordinates.")
            if action == "click" and (step.get("button","left") not in ("left","right") or type(step.get("clicks",1)) is not int or step.get("clicks",1) not in (1,2)):
                raise DesktopError("Invalid mouse button or click count.")
            if action == "click" and "expect" in step:
                validate_expect(step["expect"])
            if action == "scroll" and (step["direction"] not in ("up","down") or type(step["amount"]) is not int or not 1 <= step["amount"] <= 10):
                raise DesktopError("Invalid scroll direction or amount.")
        elif action == "drag":
            if any(not isinstance(step[k],list) or len(step[k])!=2 or any(type(p) is not int for p in step[k]) for k in ("start","end")):
                raise DesktopError("Expected integer coordinate pairs.")
        elif action in {"invoke","set_value"}:
            if not isinstance(step["name"],str) or not 0<len(step["name"])<=160 or "\x00" in step["name"]:
                raise DesktopError("Invalid control name.")
            if action=="set_value" and (not isinstance(step["text"],str) or len(step["text"])>32768 or "\x00" in step["text"]):
                raise DesktopError("Invalid control value.")
        elif action == "keys":
            if not isinstance(step["text"],str) or not 0<len(step["text"])<=2000 or any(not char.isprintable() and char not in "\n\t" for char in step["text"]):
                raise DesktopError("Use printable text, newline or tab, up to 2000 characters.")
        elif action == "shortcut":
            key = step["key"]
            if not isinstance(key,str):raise DesktopError("Invalid shortcut.")
            try:normalize_shortcut(key)
            except ValueError as error:raise DesktopError(str(error)) from error
        elif action == "clipboard_image":
            image_path(step["path"])
        elif action == "paste":
            if not isinstance(step["text"], str) or not 0 < len(step["text"]) <= 32768 or "\x00" in step["text"]:
                raise DesktopError("Invalid paste text.")
        elif type(step["ms"]) is not int or not 0 <= step["ms"] <= 5000:
            raise DesktopError("The wait must be between 0 and 5000 ms.")
    if sum(len(step["text"]) for step in steps if step["action"] == "keys") > 2000:
        raise DesktopError("Limit a batch to 2000 key characters.")


def validate_expect(value):
    if not isinstance(value,str) or not value.strip() or len(value)>160 or not value.isprintable():
        raise DesktopError("expect must be nonblank printable text, up to 160 characters.")


def validate(name, arguments):
    if name not in TOOLS or not isinstance(arguments,dict):
        raise DesktopError("Unknown tool or unexpected parameters.")
    allowed=set(TOOLS[name][1]);required=allowed-set(OPTIONAL.get(name,()))
    if not required<=set(arguments)<=allowed:
        raise DesktopError("Unknown tool or unexpected parameters.")
    for key, value in arguments.items():
        if key == "hwnd" and (type(value) is not int or value < (0 if name=="capture" else 1)):
            raise DesktopError("Invalid window handle.")
        if key == "snapshot" and (not isinstance(value, str) or not re.fullmatch("[a-f0-9]{32}", value)):
            raise DesktopError("Invalid snapshot ID.")
        if key in {"pixel", "start", "end"} and (
            not isinstance(value, list) or len(value) != 2 or any(type(item) is not int for item in value)
        ):
            raise DesktopError("Expected a pair of integer image coordinates.")
        if key == "text" and (not isinstance(value, str) or not 0 < len(value) <= 32768 or "\x00" in value):
            raise DesktopError("Invalid paste text.")
        if key == "steps":
            validate_steps(value,arguments.get("end_session") is True)
        if key=="end_session" and type(value) is not bool:raise DesktopError("Invalid end_session.")
        if key=="expect":validate_expect(value)
        if key=="grid" and type(value) is not bool:raise DesktopError("Invalid grid.")
        if key=="annotate" and type(value) is not bool:raise DesktopError("Invalid annotate.")
        if key=="focus_hwnd" and (type(value) is not int or value<1):raise DesktopError("Invalid focus_hwnd.")
        if key=="region" and (not isinstance(value,list) or len(value)!=4 or any(type(x) is not int for x in value)):
            raise DesktopError("Region requires four integer coordinates.")
    if name=="capture" and ("target" in arguments and
            (arguments["target"] not in ("screen","window") or (arguments["target"]=="window")!=(arguments.get("hwnd",0)>0))):
        raise DesktopError("Choose screen with hwnd 0, or window with a positive hwnd.")
    if name=="capture" and arguments.get("hwnd",0)>0 and ("focus_hwnd" in arguments or "region" in arguments):
        raise DesktopError("focus_hwnd and region require screen capture.")


def content(value, screenshot=None):
    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=True)}]}
    if screenshot:
        result["content"].append({"type": "image", "mimeType": "image/jpeg",
                                  "data": base64.b64encode(screenshot.read_bytes()).decode("ascii")})
    return result


def call(name, arguments, state):
    validate(name, arguments)
    if name == "foreground":
        if "hwnd" in arguments:
            info=focus_screen(arguments["hwnd"])
            return content({"hwnd":info["foregroundHwnd"],"title":info["foregroundTitle"],"process":info["foregroundProcess"],"focused":True,**info})
        info=foreground_info()
        try:details=target(info["foregroundHwnd"]) if info["foregroundHwnd"] else {}
        except (DesktopError,OSError,win32gui.error):details={"hwnd":info["foregroundHwnd"],"title":info["foregroundTitle"],"process":info["foregroundProcess"]}
        return content({**details,**info})
    if name == "windows":
        return content(windows())
    if name == "ui_tree":
        return content(inspect_tree(arguments["hwnd"]))
    if name == "launch":
        return content(launch(arguments["app"], state.parent, None))
    if name == "open_app":
        return content(open_app(arguments["name"],state.parent))
    if name=="batch" and arguments.get("end_session") and all(step["action"]=="wait_ms" for step in arguments["steps"]):
        fields=PROGRESS.fields()
        info=foreground_info()
        PROGRESS.foreground(info)
        VISUAL_SESSION.close();VISUAL_SESSION.fresh();PROGRESS.reset()
        return content({"ended":True,"overlay":{"removed":True},**fields,**info})
    if name=="capture" and VISUAL_SESSION.cancelled:PROGRESS.reset()
    PROGRESS.touch()
    if PROGRESS.halted:raise ProgressStop(PROGRESS.halted)
    if name=="batch":PROGRESS.start_batch()
    identifier = uuid4().hex
    destination = state / f"{identifier}.json"
    if name == "capture":
        hwnd=arguments.get("hwnd",0)
        if hwnd==0:
            with VISUAL_SESSION.action(0,fresh=True) as (stop,overlay):
                if "focus_hwnd" in arguments:focus_screen(arguments["focus_hwnd"])
                evidence=capture(None,0,destination,region=arguments.get("region"))
                if "focus_hwnd" in arguments and not related_window(arguments["focus_hwnd"],evidence["foregroundHwnd"]):
                    raise DesktopError("The focused app changed before capture.")
                stop.check()
            evidence["overlay"]=overlay.result
            PROGRESS.foreground(evidence)
        else:
            VISUAL_SESSION.fresh()
            evidence=capture(None,hwnd,destination)
        grid = arguments.get("grid",True)
        evidence["grid"] = grid
        if grid:
            display,_ = annotate_image(destination.with_suffix(".jpg"),evidence,[],grid=True)
            evidence.update(displayImage=display.name,gridInterval=50 if evidence.get("zoom") else 100)
    else:
        parameters = Namespace(action=name, snapshot=state / f"{arguments['snapshot']}.json",
            replace_clipboard=False, **{k: v for k, v in arguments.items() if k not in {"snapshot", "text"}})
        evidence = perform(None, parameters, destination, paste_text=arguments.get("text"))
        if evidence.get("hwnd")==0:PROGRESS.foreground(evidence)
        if not evidence.get("closed"):
            PROGRESS.observe(evidence,destination.with_suffix(".jpg"))
        if name=="batch":evidence.update(PROGRESS.fields())
        if arguments.get("end_session"):PROGRESS.reset()
    PROGRESS.finish()
    image=destination.with_name(evidence["displayImage"]) if evidence.get("displayImage") else destination.with_suffix(".jpg")
    return content({"id":identifier,**evidence},None if evidence.get("closed") else image)


def serve():
    state = Path(os.environ["AGENT_KIT_STATE"]) / "broker"
    state.mkdir(parents=True, exist_ok=True)
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or "id" not in message:
            continue
        method = message.get("method")
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            reply["result"] = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                               "serverInfo": {"name": "agent-kit-desktop", "version": "0.7.0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": describe()}
        elif method == "tools/call":
            params = message.get("params", {})
            try:
                reply["result"] = call(params.get("name"), params.get("arguments", {}), state)
            except (DesktopError,Stopped,ProgressStop) as error:
                fields=PROGRESS.fields() if params.get("name")=="batch" else {}
                info=foreground_info()
                info["foregroundChanged"]=PROGRESS.last_foreground is not None and (info["foregroundProcess"],info["foregroundPid"])!=PROGRESS.last_foreground
                if isinstance(error,ProgressStop):
                    VISUAL_SESSION.close();fields.update(error.evidence);fields["overlay"]={"removed":True}
                if "ESC_STOP" in str(error):PROGRESS.reset()
                reply["result"] = content({"error": str(error),**fields,**info,**getattr(error,"evidence",{})}) | {"isError": True}
            except Exception:
                reply["result"] = content({"error": "Desktop operation failed. Reobserve the foreground window."}) | {"isError": True}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(reply, ensure_ascii=True), flush=True)


def main():
    try:serve()
    finally:VISUAL_SESSION.close()


if __name__ == "__main__":
    main()

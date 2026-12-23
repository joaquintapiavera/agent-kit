"""Lazy MCP tools backed by the guarded Windows desktop client."""

from argparse import Namespace
import base64
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

import win32gui
from visual_steps import CROPS, ACTIONS

from desktop import DesktopError, capture, perform, target, windows, foreground_info, focus_screen, related_window, image_path, grid_fields, MAX_SNAPSHOT_AGE
from launch import APPS, launch, open_app
from ui_tree import inspect_tree, POINT_WORKER
from native_input import normalize_shortcut, Stopped
from cu_overlay import VISUAL_SESSION
from cu_progress import CUProgress,ProgressStop

PROGRESS=CUProgress()

POINT = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2, "description": "Raw snapshot image pixels [x, y] within size (0 <= x < width, 0 <= y < height), matching the grid ticks. Never use 0-1000 normalized coordinates."}
EXPECT = {"type":"string", "minLength":1, "maxLength":160,"description":"Literal visible control label or automation ID, never an instruction."}
SNAPSHOT = {"type": "string", "pattern": "^[a-f0-9]{32}$"}
BOX = {"type":"array","items":{"type":"integer","minimum":0},"minItems":4,"maxItems":4,
       "description":"Snapshot pixels [left,top,right,bottom], exclusive right and bottom."}
COUNT = {"type":"integer","minimum":1,"maximum":20}
MAX_STEPS = 20
STEP_OPTIONAL = {"click": ("button","clicks","expect"), "wait_until": ("watch",),
                 "repeat_targets": ("start",)}
BATCH_STEPS = {
    "find_visual":{"sample":BOX},
    "repeat_visual":{"sample":BOX,"count":COUNT},
    "click_until":{"sample":BOX,"count":COUNT,"watch":BOX,"progress":BOX,"expect":EXPECT},
    "wait_until":{"watch":BOX,"condition":{"enum":["changed","stable"]},
                  "timeout_ms":{"type":"integer","minimum":150,"maximum":5000}},
    "repeat_targets": {"start":{"type":"boolean","description":"Only if an unscored start circle is visible. Sends one extra click, max 20 total."},"count":{"type":"integer","minimum":1,"maximum":20,
        "description":"Practice only: one moving bright circle in a screen crop. Sole step. Stop on ambiguity."}},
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
    "capture": ("CU: screen via focus_hwnd (omit hwnd), window via hwnd alone for UIA. Returns a JPEG and snapshot ID. Use region [left,top,right,bottom] in returned full image pixels. For moving practice circles crop the play area, then batch repeat_targets.",
                {"hwnd": {"type": "integer", "minimum": 0},"target":{"enum":["screen","window"]},
                 "region_space":{"enum":["auto","image","native"]},"focus_hwnd":{"type":"integer","minimum":1},"grid":{"type":"boolean","description":"Defaults off for compact crops or repeat_targets, on otherwise."},"region":{"type":"array","items":{"type":"integer"},"minItems":4,"maxItems":4}}),
    "click": ("Left click an inspected image pixel from a fresh snapshot.",
              {"snapshot": SNAPSHOT, "pixel": POINT,"expect":EXPECT}),
    "drag": ("Drag between inspected image pixels within the target.",
             {"snapshot": SNAPSHOT, "start": POINT, "end": POINT}),
    "paste": ("Type Unicode text without changing the clipboard.",
              {"snapshot": SNAPSHOT, "text": {"type": "string", "minLength": 1, "maxLength": 32768}}),
    "batch": ("Max 20 steps including waits. Reuse returned id. Group gestures. Only screen gestures may precede wait_until (last, watch relevant box). Window only: invoke/set_value. Latest crop: find_visual for exact matches, repeat_visual for identical reversible toggles, click_until for named controls with progress. Practice: only repeat_targets with visualTarget, count scored targets. Esc cancels. Verify before ending.",
              {"snapshot": SNAPSHOT,"inspect_clicks":{"type":"boolean","default":True,"description":"False skips optional UIA metadata for reversible pixel clicks. expect always checks."},"image_mode":{"enum":["always","changes"],"description":"changes reuses a byte-identical prior JPEG."},"end_session":{"type":"boolean"},"focus_hwnd":{"type":"integer","minimum":1},
               "annotate":{"type":"boolean"}, "grid":{"type":"boolean","description":"Defaults off for compact crops or repeat_targets, on otherwise."}, "steps": {"type": "array", "minItems": 0, "maxItems": MAX_STEPS,
                "items": {"oneOf": [schema({"action": {"const": action}, **fields}, STEP_OPTIONAL.get(action,()))
                                    for action, fields in BATCH_STEPS.items()]}}}),
}


for tool in ("capture","batch"):
    TOOLS[tool][1]["compact"]={"type":"boolean","default":False,"description":"Use true for concise visual replies."}

OPTIONAL={"foreground":("hwnd",),"capture":("compact","hwnd","target","focus_hwnd","region","region_space","grid"),"click":("expect",),"batch":("compact","inspect_clicks","image_mode","end_session","focus_hwnd","annotate","grid")}


def describe():
    return [{"name": name, "description": description, "inputSchema": schema(properties,OPTIONAL.get(name,()))}
            for name, (description, properties) in TOOLS.items()]


def invalid_text(text):
    return any(not char.isprintable() and char not in "\n\t" for char in text)


def validate_steps(steps,allow_empty=False):
    if isinstance(steps,list) and len(steps)>MAX_STEPS:
        raise DesktopError("Split at a verified boundary, including waits in the 20-step limit. Continue with the returned id.",
                           maxSteps=MAX_STEPS, requestedSteps=len(steps),stepsExecuted=0)
    if not isinstance(steps, list) or (not allow_empty and not steps):
        raise DesktopError("A batch needs one to twenty steps.")
    for index, step in enumerate(steps):
        action = step.get("action") if isinstance(step, dict) else None
        if not isinstance(action, str) or action not in BATCH_STEPS:
            raise DesktopError("Unknown batch step or unexpected parameters.")
        fields = {"action", *BATCH_STEPS[action]}
        required = fields - set(STEP_OPTIONAL.get(action,()))
        if not required <= set(step) <= fields:
            raise DesktopError("Unknown batch step or unexpected parameters.")
        if action in ACTIONS:
            if action=="wait_until" and (index!=len(steps)-1 or any(v["action"] not in {"click","shortcut","scroll","drag","keys","paste"} for v in steps[:index])):
                raise DesktopError("Use wait_until last on screen after gestures only. For window UIA inspect the returned frame instead.")
            if action!="wait_until" and len(steps)!=1:
                raise DesktopError("Visual search and repeat actions must run alone.")
            for key in ("sample","watch","progress"):
                if key not in step:continue
                box=step[key]
                if not isinstance(box,list) or len(box)!=4 or any(type(v) is not int or v<0 for v in box):
                    raise DesktopError("Expected four nonnegative visual coordinates.")
                l,t,r,b=box
                if min(r-l,b-t)<4 or (key=="sample" and not 8<=min(r-l,b-t)<=max(r-l,b-t)<=160):
                    raise DesktopError("Use 8–160 px samples and watches at least 4 px wide and high.")
            if "count" in step and (type(step["count"]) is not int or not 1<=step["count"]<=20):
                raise DesktopError("Visual count must be 1–20.")
            if action=="click_until":
                validate_expect(step["expect"])
                l,t,r,b=step["sample"]
                for key in ("watch","progress"):
                    x,y,u,v=step[key]
                    if l<u and x<r and t<v and y<b:
                        raise DesktopError("Observe progress outside the clicked control.")
            if action=="wait_until" and (step["condition"] not in ("changed","stable")
                    or type(step["timeout_ms"]) is not int or not 150<=step["timeout_ms"]<=5000):
                raise DesktopError("Use changed or stable with 150–5000 ms.")
        elif action=="repeat_targets":
            if type(step.get("start",False)) is not bool:
                raise DesktopError("start must be a boolean.")
            if len(steps)!=1 or type(step["count"]) is not int or not 1<=step["count"]<=20-int(step.get("start",False)):
                raise DesktopError("Use repeat_targets alone, with at most 20 clicks including start.")
        elif action in {"click","scroll"}:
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
            if not isinstance(step["text"],str) or not 0<len(step["text"])<=2000 or invalid_text(step["text"]):
                raise DesktopError("Use printable text, newline or tab, up to 2000 characters.")
        elif action == "shortcut":
            key = step["key"]
            if not isinstance(key,str):raise DesktopError("Invalid shortcut.")
            try:normalize_shortcut(key)
            except ValueError as error:raise DesktopError(str(error)) from error
        elif action == "clipboard_image":
            image_path(step["path"])
        elif action == "paste":
            if not isinstance(step["text"], str) or not 0 < len(step["text"]) <= 32768 or invalid_text(step["text"]):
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
        if key == "text" and (not isinstance(value, str) or not 0 < len(value) <= 32768 or invalid_text(value)):
            raise DesktopError("Invalid paste text.")
        if key == "steps":
            validate_steps(value,arguments.get("end_session") is True)
        if key=="end_session" and type(value) is not bool:raise DesktopError("Invalid end_session.")
        if key=="expect":validate_expect(value)
        if key=="image_mode" and value not in ("always","changes"):raise DesktopError("Invalid image_mode.")
        if key=="inspect_clicks" and type(value) is not bool:raise DesktopError("Invalid inspect_clicks.")
        if key=="compact" and type(value) is not bool:raise DesktopError("Invalid compact.")
        if key=="grid" and type(value) is not bool:raise DesktopError("Invalid grid.")
        if key=="annotate" and type(value) is not bool:raise DesktopError("Invalid annotate.")
        if key=="focus_hwnd" and (type(value) is not int or value<1):raise DesktopError("Invalid focus_hwnd.")
        if key=="region_space" and (value not in ("auto","native","image") or "region" not in arguments):
            raise DesktopError("Choose auto, image or native with a region.")
        if key=="region" and (not isinstance(value,list) or len(value)!=4 or any(type(x) is not int for x in value)):
            raise DesktopError("Region requires four integer coordinates.")
    if name=="capture" and ("target" in arguments and
            (arguments["target"] not in ("screen","window") or (arguments["target"]=="window")!=(arguments.get("hwnd",0)>0))):
        raise DesktopError("Choose screen with hwnd 0, or window with a positive hwnd.")
    if name=="capture" and arguments.get("hwnd",0)>0 and ("focus_hwnd" in arguments or "region" in arguments):
        raise DesktopError("Omit hwnd for screen capture with focus_hwnd or region. Window UIA needs hwnd alone.")


def content(value, screenshot=None):
    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=True, separators=(",",":"))}]}
    if screenshot:
        result["content"].append({"type": "image", "mimeType": "image/jpeg",
                                  "data": base64.b64encode(screenshot.read_bytes()).decode("ascii")})
    return result


def response_image(evidence, arguments, image):
    if evidence.get("closed"):
        return None
    if arguments.get("image_mode")=="changes":
        previous=image.with_name(arguments["snapshot"]+".jpg")
        try:
            if previous.stat().st_size==image.stat().st_size and previous.read_bytes()==image.read_bytes():
                evidence["sameImageAs"]=arguments["snapshot"]
                return None
        except OSError:
            pass  # An expired/missing comparison image must never suppress the current one.
    return image


def call(name, arguments, state):
    started=time.perf_counter()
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
        VISUAL_SESSION.close()
        CROPS.clear()
        POINT_WORKER.close()
        if arguments.get("compact"):
            info={}
        else:
            info=foreground_info()
            PROGRESS.foreground(info)
        PROGRESS.reset()
        return content({"ended":True,"overlay":{"removed":True},**fields,**info})
    if name=="capture" and VISUAL_SESSION.cancelled:PROGRESS.reset()
    if name=="batch":PROGRESS.start_batch()
    else:
        PROGRESS.touch()
        if PROGRESS.halted:raise ProgressStop(PROGRESS.halted)
    identifier = uuid4().hex
    destination = state / f"{identifier}.json"
    if name == "capture":
        grid=arguments.get("grid",not (arguments.get("compact") and "region" in arguments))
        if not (arguments.get("compact") and "region" in arguments):
            try:POINT_WORKER.start()
            except Exception:pass
        hwnd=arguments.get("hwnd",0)
        if hwnd==0:
            with VISUAL_SESSION.action(0,fresh=True) as (stop,overlay):
                if "focus_hwnd" in arguments:focus_screen(arguments["focus_hwnd"])
                evidence=capture(None,0,destination,region=arguments.get("region"),region_space=arguments.get("region_space","auto"),grid=grid)
                if "focus_hwnd" in arguments and not related_window(arguments["focus_hwnd"],evidence["foregroundHwnd"]):
                    raise DesktopError("The focused app changed before capture.")
                stop.check()
            evidence["overlay"]=overlay.result
            PROGRESS.foreground(evidence)
        else:
            VISUAL_SESSION.fresh()
            evidence=capture(None,hwnd,destination,grid=grid)
        evidence.update(grid_fields(evidence,grid))
        if evidence.get("visualTarget") and arguments.get("compact"):
            evidence["hint"]="Practice only: count remaining hits; set start=true only for an unscored start circle."
    else:
        parameters = Namespace(action=name, snapshot=state / f"{arguments['snapshot']}.json",
            **{k: v for k, v in arguments.items() if k not in {"snapshot", "text"}})
        frames=[]
        try:
            evidence = perform(None, parameters, destination, paste_text=arguments.get("text"),frame_callback=frames.append)
        except Exception as error:
            # No input on a first-step label mismatch. Keep the original cache
            # deadline and all live identity/geometry checks on the next call.
            if not getattr(error,"evidence",{}).get("snapshotReusable"):
                CROPS.clear(arguments["snapshot"])
            if arguments.get("end_session"):
                VISUAL_SESSION.close()
                POINT_WORKER.close()
                CROPS.clear()
            raise
        if evidence.get("hwnd")==0:PROGRESS.foreground(evidence)
        if not evidence.get("closed") and not arguments.get("end_session") and "matches" not in evidence:
            PROGRESS.observe(evidence,frames[0])
        if name=="batch":
            evidence.update(PROGRESS.fields())
            if arguments.get("end_session"):
                evidence["ended"]=True
            elif (evidence.get("hwnd")==0 and sum(step.get("ms",0) for step in arguments["steps"])>=500):
                evidence["hint"]="For loading, finish the next batch with wait_until changed on a relevant area."

        if arguments.get("end_session"):
            PROGRESS.reset()
            POINT_WORKER.close()
    if arguments.get("end_session") or evidence.get("closed"):
        CROPS.clear()
    PROGRESS.finish()
    image=destination.with_name(evidence["displayImage"]) if evidence.get("displayImage") else destination.with_suffix(".jpg")
    image=response_image(evidence,arguments,image)
    evidence.pop("screenIdentity",None)
    evidence.pop("screenGeometry",None)  # private snapshot guard
    if arguments.get("compact"):
        for key in ("foregroundTitle","title","after","image","displayImage","originAfter","scaleAfter","captured"):
            evidence.pop(key,None)
        for key, current in (("originBefore","origin"),("scaleBefore","scale")):
            if evidence.get(key)==evidence.get(current):
                evidence.pop(key,None)
        if not evidence.get("uia"):
            evidence.pop("uia",None)
    if name in ("capture","batch"):
        evidence["brokerMs"]=round((time.perf_counter()-started)*1000)
    result=content({"id":identifier,**evidence},image)
    if evidence.get("conditionMet") is False:
        result["isError"]=True
    return result


def prune_snapshots(state):
    cutoff=time.time()-max(3600,MAX_SNAPSHOT_AGE*2)
    try:
        with os.scandir(state) as entries:
            for entry in entries:
                if not re.fullmatch(r"[a-f0-9]{32}\.(?:json|jpg|png)",entry.name):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime<cutoff:
                        os.unlink(entry.path)
                except OSError:
                    continue
    except OSError:
        pass


def serve():
    state = Path(os.environ["AGENT_KIT_STATE"]) / "broker"
    state.mkdir(parents=True, exist_ok=True)
    next_prune=0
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
                               "serverInfo": {"name": "agent-kit-desktop", "version": "0.13.0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": describe()}
        elif method == "tools/call":
            if time.monotonic()>=next_prune:
                prune_snapshots(state)
                next_prune=time.monotonic()+600
            params = message.get("params", {})
            if not isinstance(params,dict):params={}
            try:
                reply["result"] = call(params.get("name"), params.get("arguments", {}), state)
            except (DesktopError,Stopped,ProgressStop) as error:
                fields=PROGRESS.fields() if params.get("name")=="batch" else {}
                info=foreground_info()
                info["foregroundChanged"]=PROGRESS.last_foreground is not None and (info["foregroundProcess"],info["foregroundPid"])!=PROGRESS.last_foreground
                if isinstance(error,ProgressStop):
                    VISUAL_SESSION.close();POINT_WORKER.close();CROPS.clear()
                    fields.update(error.evidence);fields["overlay"]={"removed":True}
                if "ESC_STOP" in str(error):
                    PROGRESS.reset()
                    CROPS.clear()
                    POINT_WORKER.close()
                args=params.get("arguments")
                if isinstance(args,dict) and args.get("compact") is True:
                    info.pop("foregroundTitle",None)
                reply["result"] = content({"error": str(error),**fields,**info,**getattr(error,"evidence",{})}) | {"isError": True}
            except Exception:
                reply["result"] = content({"error": "Desktop operation failed. Reobserve the foreground window."}) | {"isError": True}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(reply, ensure_ascii=True, separators=(",",":")), flush=True)


def main():
    try:serve()
    finally:
        POINT_WORKER.close()
        VISUAL_SESSION.close()
        CROPS.clear()


if __name__ == "__main__":
    main()

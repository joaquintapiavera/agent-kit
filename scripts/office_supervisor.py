"""Ownership checks reused from the Phase 0 COM supervisor."""

import json
import subprocess
from dataclasses import dataclass

import psutil


PROGRAMS = {
    "word": ("Word.Application", "winword.exe"),
    "excel": ("Excel.Application", "excel.exe"),
    "powerpoint": ("PowerPoint.Application", "powerpnt.exe"),
}


def show(name, step):
    print(f"[Office/{name}] {step}", flush=True)


def save_json(path, payload):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    temporary.replace(path)


def get_process_rows():
    return psutil.process_iter(["pid", "name", "create_time", "memory_info", "exe"])


def existing_office(executable):
    return [
        process.pid
        for process in get_process_rows()
        if (process.info["name"] or "").casefold() == executable
    ]


def record_office_pid(root, name, objects, caption, started, previous_pids):
    import win32gui
    from win32process import GetWindowThreadProcessId
    from pywintypes import com_error

    _, executable = PROGRAMS[name]
    handles = []
    for obj in objects:
        try:
            handle = obj.Hwnd
            handles.append(int(handle() if callable(handle) else handle))
        except (AttributeError, OSError, TypeError, ValueError, com_error):
            continue
    if caption:
        def match_caption(handle, _):
            if caption in win32gui.GetWindowText(handle):
                handles.append(handle)
            return True

        win32gui.EnumWindows(match_caption, None)
    for handle in handles:
        if not handle:
            continue
        try:
            _, pid = GetWindowThreadProcessId(handle)
            process = psutil.Process(pid)
            created = process.create_time()
            if pid in previous_pids or created < started or process.name().casefold() != executable:
                continue
            identity = {"pid": pid, "created": created, "exe": executable}
            save_json(root / f"{name}-office-pid.json", identity)
            show(name, f"Verified instance PID={pid} from its COM window")
            return True
        except (AttributeError, OSError, ValueError, psutil.Error):
            continue
    return False


@dataclass
class Child:
    name: str
    process: subprocess.Popen
    started_wall: float
    deadline: float
    ready: bool = False


def verified_process(root, child):
    if child.name not in PROGRAMS:
        return None
    try:
        state = json.loads((root / f"{child.name}-office-pid.json").read_text(encoding="utf-8"))
        candidate = psutil.Process(state["pid"])
        expected = PROGRAMS[child.name][1]
        if (state["exe"] == expected and candidate.name().casefold() == expected
                and state["created"] == candidate.create_time()
                and state["created"] >= child.started_wall):
            return candidate
    except (OSError, ValueError, KeyError, psutil.Error):
        pass
    return None


def existing_children(child):
    try:
        parent = psutil.Process(child.process.pid)
        if parent.create_time() != child.started_wall:
            return []
        # These psutil objects retain PID and creation time for guarded termination.
        descendants = parent.children(recursive=True)
        return [p for p in descendants if p.is_running() and p.create_time() >= child.started_wall]
    except (OSError, psutil.Error):
        return []


def stop_child(root, child, *, descendants=True):
    # DCOM may start Office outside the worker process tree. Only its exact
    # COM-derived PID is eligible for cleanup in that case.
    office = verified_process(root, child)
    owned = {process.pid: process for process in existing_children(child)} if descendants else {}
    if office is not None:
        owned[office.pid] = office
    if child.process.poll() is None:
        try:
            child.process.kill()
            show(child.name, f"Stopped worker PID={child.process.pid}")
        except OSError as error:
            show(child.name, f"Worker termination error: {error}")
    for process in owned.values():
        try:
            process.kill()
            show(child.name, f"Stopped verified probe PID={process.pid}")
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            pass
        except psutil.Error as error:
            show(child.name, f"Unable to stop verified probe PID={process.pid}: {error}")
    if office is None and child.name in PROGRAMS:
        show(child.name, "No verified COM PID was available; other Office processes were left untouched")

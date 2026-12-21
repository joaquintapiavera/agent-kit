"""Open only a configured alias with a fixed launch target and no arguments."""

import json
from pathlib import Path
import subprocess
import time
import winreg
import os
import re
import shutil
from dataclasses import dataclass
from difflib import SequenceMatcher
import unicodedata

import psutil
import win32api
import win32gui
import win32process

from desktop import DesktopError, ROOT, window_inventory, identity, activate, BLOCKED_PROCESSES


APPS = {
    "calculator": ("calc.exe", {"calculatorapp.exe", "calc.exe"}),
    "notepad": ("notepad.exe", {"notepad.exe"}),
    "paint": ("mspaint.exe", {"mspaint.exe", "paint.exe"}),
    "explorer": ("explorer.exe", {"explorer.exe"}),
    "word": ("winword.exe", {"winword.exe"}),
    "excel": ("excel.exe", {"excel.exe"}),
    "powerpoint": ("powerpnt.exe", {"powerpnt.exe"}),
}
OFFICE = {"word", "excel", "powerpoint"}
EXPLORER_CLASSES = {"CabinetWClass", "ExploreWClass"}
LAST_WINDOWS = {}


def enabled_apps(state):
    override = state / "allowed-apps.json"
    source = override if override.is_file() else ROOT / "allowed-apps.json"
    try:
        config = json.loads(source.read_text(encoding="utf-8-sig"))
        enabled = config["enabled"]
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise DesktopError("Could not read the local app allowlist.") from error
    if (not isinstance(config, dict) or set(config) != {"enabled"} or not isinstance(enabled, list)
            or any(type(app) is not str or app not in APPS for app in enabled)):
        raise DesktopError("The local app allowlist may only enable built-in aliases.")
    return enabled


def find_window(alias, processes):
    for window in window_inventory():
        name, window_class = window["process"].casefold(), window["class"]
        if alias == "explorer" and window_class not in EXPLORER_CLASSES:
            continue
        if name in processes:
            return window
        if window_class != "ApplicationFrameWindow":
            continue
        child_names = set()

        def identify_child(hwnd, _):
            try:
                child_names.add(psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1]).name().casefold())
            except (psutil.Error, OSError, win32gui.error):
                pass
            return True

        try:
            win32gui.EnumChildWindows(window["hwnd"], identify_child, None)
        except win32gui.error:
            continue
        if child_names & processes:
            return window
        if window["minimized"] and alias=="calculator" and window["title"].casefold() in {"calculator","calculadora"}:
            return window
    return None


def office_executable(filename):
    # Trust machine-wide registrations for the fixed Office basename inside a
    # machine-wide Office directory. Ignore per-user App Paths and PATH.
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        access = winreg.KEY_READ | view
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path + "\\App Paths\\" + filename, 0, access) as key:
                exe = Path(winreg.QueryValue(key, None).strip('"')).resolve(strict=True)
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, access) as key:
                directories = [winreg.QueryValueEx(key, "ProgramFilesDir")[0]]
        except OSError:
            continue
        if exe.name.casefold() == filename and any(
                exe.is_relative_to(Path(directory).resolve() / "Microsoft Office") for directory in directories):
            return exe
    raise DesktopError("The approved executable could not be located in a machine-wide Office installation.")


def launch(alias, state, get_client):
    if type(alias) is not str or alias not in APPS or alias not in enabled_apps(state):
        raise DesktopError("App is outside the local launch allowlist. Use open_app(name) for other installed apps.")
    filename, processes = APPS[alias]
    window = None
    remembered=LAST_WINDOWS.get(alias)
    if remembered:
        try:
            _,current=identity(remembered["hwnd"])
            if all(current[key]==remembered[key] for key in ("pid","started","class")):
                window=current|{"minimized":bool(win32gui.IsIconic(current["hwnd"]))}
        except (DesktopError,OSError):pass
    if window is None:window = find_window(alias, processes)
    launched = False
    if window is None:
        executable = (office_executable(filename) if alias in OFFICE else
                      Path(win32api.GetWindowsDirectory() if alias == "explorer"
                           else win32api.GetSystemDirectory()) / filename)
        if not executable.is_file():
            raise DesktopError("The approved app is not installed.")
        window = find_window(alias, processes)
        if window is None:
            subprocess.Popen([str(executable)], executable=str(executable), cwd=executable.parent)
            launched = True
            deadline = time.monotonic() + 8
            while window is None and time.monotonic() < deadline:
                time.sleep(0.2)
                window = find_window(alias, processes)
        if window is None:
            raise DesktopError("Launch requested, but no verified app window appeared. Check windows before retrying.")
    if window["minimized"]:
        win32gui.ShowWindow(window["hwnd"],9)
        activate(window["hwnd"],window)
        if win32gui.IsIconic(window["hwnd"]):raise DesktopError("App could not be restored.")
    LAST_WINDOWS[alias]=window
    return {key: window[key] for key in ("hwnd", "title", "process")} | {"launched": launched}


DENIED=BLOCKED_PROCESSES|{"wscript.exe","cscript.exe","mshta.exe","rundll32.exe","regsvr32.exe",
    "msiexec.exe","python.exe","pythonw.exe","node.exe","bash.exe","sh.exe","wsl.exe","reg.exe",
    "curl.exe","certutil.exe","bitsadmin.exe","schtasks.exe","wmic.exe","forfiles.exe","installutil.exe"}
DENIED_NAMES={"terminal","windowsterminal","commandprompt","simbolodelsistema","windowspowershell","powershellise","python","node","bash","wsl"}


def normalized(name):
    text=unicodedata.normalize("NFKD",name.casefold())
    return re.sub(r"[^a-z0-9]","",text.removesuffix(".exe"))


def words(name):
    text=re.sub(r"([a-z0-9])([A-Z])",r"\1 \2",name)
    text=unicodedata.normalize("NFKD",text.casefold())
    return re.findall(r"[a-z]+|\d+",text.removesuffix(".exe"))


def auxiliary(name):
    return bool(re.search(r"help|uninstall|desinstalar|ayuda|unins\d*",normalized(name))
                or name.casefold().endswith((".htm",".html",".url")))


def match_score(query,label):
    q,c=normalized(query),normalized(label)
    if not q or not c:return 0
    if q==c:return 100
    qt,ct=set(words(query)),set(words(label))
    if qt and qt<=ct:return 90
    if len(q)>=4 and q in c:return 86
    return 0


def version_key(*values):
    versions=[]
    for value in values:
        if value:
            versions.extend(tuple(map(int,match.split("."))) for match in re.findall(r"(?<!\d)\d+(?:\.\d+)+(?!\d)",str(value)))
    return max(versions,default=())


@dataclass
class AppRecord:
    label:str
    executable:Path|None=None
    appid:str|None=None
    window:dict|None=None
    version:tuple=()

    def score(self,query):
        return max(match_score(query,self.label),
                   match_score(query,self.executable.stem) if self.executable else 0,
                   match_score(query,self.window["title"].rsplit(" - ",1)[-1]) if self.window else 0)


def approved_exe(value):
    if not isinstance(value,str) or not value.strip():return None
    try:
        path=Path(os.path.expandvars(value.strip('"')))
        if not path.is_absolute() or path.drive.startswith("\\"):return None
        target=path.resolve(strict=True)
    except (OSError,ValueError):
        return None
    if (target.suffix.casefold()!=".exe" or not target.is_file() or target.name.casefold() in DENIED
            or auxiliary(target.name)
            or re.search(r"(^|[-_])(uninstall|unins\d*|setup|installer|update)([-_.]|$)",target.name,re.I)):
        return None
    return target


def registry_apps(query):
    root=r"SOFTWARE\Microsoft\Windows\CurrentVersion"
    for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY,winreg.KEY_WOW64_32KEY):
            for branch in ("App Paths","Uninstall"):
                try:
                    with winreg.OpenKey(hive,root+"\\"+branch,0,winreg.KEY_READ|view) as keys:
                        for index in range(winreg.QueryInfoKey(keys)[0]):
                            name=winreg.EnumKey(keys,index)
                            try:
                                with winreg.OpenKey(keys,name) as key:
                                    label=name if branch=="App Paths" else winreg.QueryValueEx(key,"DisplayName")[0]
                                    if not isinstance(label,str) or auxiliary(label):continue
                                    if branch=="App Paths":
                                        exe=approved_exe(winreg.QueryValueEx(key,"")[0])
                                        if exe:yield AppRecord(label,exe,version=version_key(label,exe))
                                    else:
                                        try:version=winreg.QueryValueEx(key,"DisplayVersion")[0]
                                        except OSError:version=""
                                        yield AppRecord(label,version=version_key(label,version))
                                        try:
                                            exe=approved_exe(re.sub(r",\s*-?\d+$","",winreg.QueryValueEx(key,"DisplayIcon")[0]))
                                            if exe:yield AppRecord(label,exe,version=version_key(label,version,exe))
                                        except OSError:pass
                                        if not match_score(query,label):continue
                                        try:
                                            value=winreg.QueryValueEx(key,"InstallLocation")[0]
                                            if not value:continue
                                            directory=Path(os.path.expandvars(value.strip('"')))
                                            if not directory.is_absolute() or directory.drive.startswith("\\"):continue
                                            for folder in (directory,directory/"bin"):
                                                for exe in folder.glob("*.exe"):
                                                    if not match_score(query,exe.stem):continue
                                                    target=approved_exe(str(exe))
                                                    if target:yield AppRecord(label,target,version=version_key(label,version,target))
                                        except OSError:pass
                            except OSError:pass
                except OSError:pass


def start_shortcuts():
    from win32com.client import Dispatch
    shell=Dispatch("WScript.Shell")
    for base in (os.environ.get("APPDATA"),os.environ.get("ProgramData")):
        if not base:continue
        root=Path(base)/"Microsoft/Windows/Start Menu/Programs"
        for link in root.rglob("*.lnk"):
            if auxiliary(link.stem):continue
            try:
                shortcut=shell.CreateShortcut(str(link))
                if not shortcut.Arguments.strip():
                    exe=approved_exe(shortcut.TargetPath)
                    if exe:yield AppRecord(link.stem,exe,version=version_key(link.stem,exe))
            except Exception:continue


def uwp_apps():
    powershell=Path(win32api.GetSystemDirectory())/"WindowsPowerShell/v1.0/powershell.exe"
    try:
        result=subprocess.run([str(powershell),"-NoProfile","-NonInteractive","-Command",
            "Get-StartApps | ConvertTo-Json -Compress"],capture_output=True,encoding="utf-8",errors="replace",timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW,check=True)
        entries=json.loads(result.stdout)
    except (OSError,ValueError,subprocess.SubprocessError):return
    for item in entries if isinstance(entries,list) else [entries]:
        if not isinstance(item,dict):continue
        appid=item.get("AppID","")
        label=item.get("Name","")
        if isinstance(label,str) and isinstance(appid,str) and label and not auxiliary(label) and not re.search(r"terminal|powershell|python|wsl",appid,re.I):
            target=appid if re.fullmatch(r"[A-Za-z0-9_.-]+![A-Za-z0-9_.-]+",appid) else None
            yield AppRecord(label,appid=target,version=version_key(label))


def wait_for_window(query, executable, process, timeout=20.0):
    """Track the launched process family and prefer a stable main window."""
    key=normalized(query)
    pids={}
    deadline=time.monotonic()+timeout
    candidate=None
    stable_since=0.0
    if process is not None:
        try:
            root=psutil.Process(process.pid)
            pids[root.pid]=root.create_time()
        except psutil.Error:pass
    while time.monotonic()<deadline:
        for pid,started in list(pids.items()):
            try:
                parent=psutil.Process(pid)
                if parent.create_time()!=started:continue
                for child in parent.children(recursive=True):
                    pids[child.pid]=child.create_time()
            except psutil.Error:pass
        matches=[]
        for item in window_inventory():
            process_match=pids.get(item["pid"])==item["started"]
            file_match=False
            if executable is not None and item["process"].casefold()==executable.name.casefold():
                try:file_match=Path(psutil.Process(item["pid"]).exe()).resolve()==executable
                except (psutil.Error,OSError):pass
            name_match=executable is None and (normalized(item["process"])==key or normalized(item["title"])==key)
            if not (process_match or file_match or name_match):continue
            rect=item["rect"]
            title_class=(item["title"]+" "+item["class"]).casefold()
            if re.search(r"splash|loading|cargando|starting",title_class):continue
            area=(rect[2]-rect[0])*(rect[3]-rect[1]) if rect else 0
            matches.append((process_match,file_match,area,item))
        selected=max(matches,key=lambda row:row[:3])[3] if matches else None
        if selected and candidate and selected["hwnd"]==candidate["hwnd"]:
            if time.monotonic()-stable_since>=1.0:
                return selected
        else:
            candidate=selected
            stable_since=time.monotonic()
        time.sleep(.2)
    return None


def validate_query(query):
    if (not isinstance(query,str) or not re.fullmatch(r"[\w .()&+-]{1,100}",query)
            or not query.strip() or normalized(query)+".exe" in DENIED or normalized(query) in DENIED_NAMES
            or re.search(r"(?:^|\s)-{1,2}\w|\.exe\s+\S",query,re.I)
            or query.casefold().endswith((".bat",".cmd",".ps1",".vbs",".js",".lnk"))):
        raise DesktopError("App name is outside the launch policy.")


def open_windows():
    for item in window_inventory():
        if item["process"].casefold() in DENIED:continue
        try:exe=approved_exe(psutil.Process(item["pid"]).exe())
        except psutil.Error:continue
        if exe:
            yield AppRecord(exe.stem,exe,window=item,version=version_key(exe))


def app_suggestions(query,records):
    q=normalized(query)
    matches={}
    for record in records:
        name=record.label
        key=normalized(name)
        if not key or auxiliary(name) or key in DENIED_NAMES or key+".exe" in DENIED:continue
        similarities=[SequenceMatcher(None,q,key).ratio()]
        if record.executable:
            similarities.append(SequenceMatcher(None,q,normalized(record.executable.stem)).ratio())
        score=max(similarities)
        if record.score(query):score=max(score,.85)
        if score>=.60 and (key not in matches or score>matches[key][0]):
            matches[key]=(score,name)
    return [name for _,name in sorted(matches.values(),key=lambda item:(-item[0],item[1].casefold()))[:5]] or [
        "Check the app's display name in the Start menu."]


def resolve_app(query):
    """Build a local index and resolve a name without launching or activating anything."""
    validate_query(query)
    records=list(open_windows())
    try:records.extend(start_shortcuts())
    except Exception:pass
    records.extend(registry_apps(query))
    records.extend(uwp_apps())
    exe=approved_exe(shutil.which(query) or shutil.which(query+".exe") or "")
    if exe:records.append(AppRecord(exe.stem,exe,version=version_key(exe)))
    matches=[record for record in records if (record.executable or record.appid) and record.score(query)]
    if not matches:return None,app_suggestions(query,records)
    # Group registrations of one executable family before comparing versions.
    # A version explicitly requested in the query retains its exact-match priority.
    def family(record):
        if record.executable:return re.sub(r"\d+$","",normalized(record.executable.stem))
        return normalized(record.label)
    groups={}
    explicit_version=bool(version_key(query))
    for record in matches:
        group=family(record)
        groups.setdefault(group,[]).append(record)
    def rank(record):
        return (record.score(query),record.version,bool(record.window))
    finalists=[]
    for group in groups.values():
        if explicit_version:
            finalists.append(max(group,key=rank))
        else:
            # Only prefer version among registrations that plausibly name the same app.
            finalists.append(max(group,key=lambda record:(record.version,record.score(query),bool(record.window))))
    finalists.sort(key=rank,reverse=True)
    best=finalists[0]
    if best.score(query)<100 and len(finalists)>1 and finalists[1].score(query)>=best.score(query)-2:
        return None,app_suggestions(query,records)
    # Exact executable path is required for reuse, including when older versions are open.
    if best.executable and not best.window:
        existing=next((r.window for r in records if r.window and r.executable==best.executable),None)
        if existing:best.window=existing
    return best,[]


def open_app(query,state):
    selected,suggestions=resolve_app(query)
    if selected is None:return {"installed":False,"query":query,"suggestions":suggestions}
    window=selected.window
    launched=False
    resolved=selected.executable or selected.appid
    if not window:
        if selected.appid:
            explorer=Path(win32api.GetWindowsDirectory())/"explorer.exe"
            subprocess.Popen([str(explorer),"shell:AppsFolder\\"+selected.appid],executable=str(explorer))
            process=None
        else:
            # Revalidate the resolved executable immediately before using it.
            if approved_exe(str(resolved))!=resolved:raise DesktopError("Resolved executable changed.")
            process=subprocess.Popen([str(resolved)],executable=str(resolved),cwd=resolved.parent)
        launched=True
        window=wait_for_window(query,selected.executable,process)
    if not window:
        return {"installed":True,"hwnd":None,"title":None,"process":None,"launched":launched,"windowPending":launched,"resolvedTarget":str(resolved)}
    if window["minimized"]:activate(window["hwnd"],window)
    return {key:window[key] for key in ("hwnd","title","process")}|{"installed":True,"launched":launched,"resolvedTarget":str(resolved)}

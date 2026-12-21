"""Optional Chrome DevTools CLI access to the user's running Chrome."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import winreg


TOOLS={"list_pages","take_snapshot","navigate_page","new_page","click","fill","press_key",
       "hover","scroll","drag","take_screenshot","select_page","wait_for"}


def cli():
    executable=shutil.which("chrome-devtools")
    kit=Path(__file__).resolve().parents[1]
    try:runtime=Path(json.loads((kit/"runtime.local.json").read_text(encoding="utf-8-sig"))["path"])
    except (OSError,ValueError,KeyError):runtime=kit.parent/"agent-kit-runtime"
    packages=[runtime/"node/node_modules/chrome-devtools-mcp"]
    if executable:
        path=Path(executable).resolve()
        if path.suffix.casefold()==".exe":return [str(path)]
        packages.append(path.parent/"node_modules/chrome-devtools-mcp")
    for package in packages:
        try:
            info=json.loads((package/"package.json").read_text(encoding="utf-8"))
            entry=(package/info["bin"]["chrome-devtools"]).resolve(strict=True)
            node=shutil.which("node.exe")
            if info["name"]=="chrome-devtools-mcp" and entry.is_relative_to(package.resolve()) and node:
                return [node,str(entry)]
        except (OSError,ValueError,TypeError,KeyError):pass
    return None


def doctor():
    version=None
    for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY,winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive,r"Software\Google\Chrome\BLBeacon",0,winreg.KEY_READ|view) as key:
                    version=winreg.QueryValueEx(key,"version")[0]
            except OSError:pass
    if not version:
        paths=[Path(os.environ[name])/"Google/Chrome/Application/chrome.exe" for name in
               ("LOCALAPPDATA","ProgramFiles","ProgramFiles(x86)") if os.environ.get(name)]
        for binary in paths:
            if not binary.is_file():continue
            versions=sorted((folder.name for folder in binary.parent.iterdir()
                             if folder.is_dir() and len(folder.name.split("."))==4
                             and all(n.isdigit() for n in folder.name.split("."))),
                            key=lambda value:tuple(map(int,value.split("."))))
            if versions:version=versions[-1];break
    result=subprocess.run([str(Path(os.environ["SystemRoot"])/"System32/tasklist.exe"),"/FI","IMAGENAME eq chrome.exe","/FO","CSV","/NH"],
                          capture_output=True,encoding="utf-8",errors="replace",timeout=8)
    opened='"chrome.exe"' in result.stdout.casefold()
    marker=Path(os.environ["LOCALAPPDATA"])/"Google/Chrome/User Data/DevToolsActivePort"
    active=False
    if marker.is_file() and opened:
        try:
            with marker.open(encoding="ascii") as file:port=int(file.readline().strip())
            if 0<port<65536:
                with socket.create_connection(("127.0.0.1",port),timeout=.3):active=True
        except (OSError,ValueError):pass
    return {"chromeVersion":version,"chromeOpen":opened,"cliAvailable":bool(cli()),
            "debugMarkerPresent":marker.is_file(),"remoteDebuggingActive":active}


def blocked(report):
    return report|{"connected":False,"next":["Enable local remote debugging at chrome://inspect/#remote-debugging and approve Chrome's connection dialog.",
                 "Alternatively sign in manually in the Antigravity integrated browser tab."],
                 "cliHint":"If unavailable, install the official pinned chrome-devtools CLI locally with user approval."}


def main(arguments=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["doctor","attach-check","run"])
    parser.add_argument("command",nargs=argparse.REMAINDER)
    args=parser.parse_args(arguments)
    if args.action=="run" and args.command in (["--help"],["-h"]):
        help_parser=argparse.ArgumentParser(prog=f"{parser.prog} run",
            description="Run a supported Chrome DevTools command when explicitly requested.",
            epilog="Supported commands: "+", ".join(sorted(TOOLS)))
        help_parser.add_argument("subcommand",choices=sorted(TOOLS))
        help_parser.add_argument("arguments",nargs=argparse.REMAINDER)
        help_parser.print_help()
        return 0
    report=doctor()
    if args.action=="doctor":
        print(json.dumps(report));return
    if not report["remoteDebuggingActive"] or not report["cliAvailable"]:
        print(json.dumps(blocked(report)));return 2
    command=["list_pages"] if args.action=="attach-check" else args.command
    if not command or command[0] not in TOOLS or any(
            a.casefold().startswith(("--session","--workspace","--config","--browser","--userdatadir","--executable","--allowunrestricted","--autoconnect","--idle","--headless","--isolated","--logfile","--ws","--filesystem"))
            for a in command[1:]):
        parser.error("Unsupported browser tool or configuration override.")
    executable=cli()
    session=hashlib.sha256(str(Path.cwd()).encode()).hexdigest()[:24]
    env=os.environ|{"CHROME_DEVTOOLS_SESSION_ID":session}
    try:
        start=subprocess.run([*executable,"start","--autoConnect","--idleTimeout=90s","--no-usage-statistics",
                              "--workspace="+str(Path.cwd())],env=env,timeout=30,capture_output=True)
    except (OSError,subprocess.TimeoutExpired):
        print(json.dumps(blocked(report)));return 2
    if start.returncode:
        print(json.dumps(blocked(report)));return 2
    try:
        return subprocess.run([*executable,*command],env=env,timeout=65).returncode
    except subprocess.TimeoutExpired:
        print(json.dumps(blocked(report)));return 2


if __name__=="__main__":
    raise SystemExit(main())

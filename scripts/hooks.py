import json
import os
from pathlib import Path
import re
import sys
import tempfile
from uuid import uuid4

from notify import notify


def command(payload):
    return payload.get("toolCall", {}).get("args", {}).get("CommandLine", "")


def risk(payload):
    cmd = command(payload)
    if re.search(r"\bgit(?:\.exe)?\s+push\b[^;&|\n]*\s(?:--force(?=\s|$|[;&|])|-f(?=\s|$|[;&|]))", cmd, re.I):
        return "Force push can overwrite remote history."
    for part in re.split(r"[;&|\n]+", cmd):
        if re.search(r"\b(?:get-content|gc|cat|type|more|less|head|tail|select-string|read_text|read_bytes)\b", part, re.I) and re.search(r"(?<![\w])(?:\.env(?:\.[\w-]+)?|id_rsa|[^\s'\"/\\]+\.pem)(?![\w.-])", part, re.I):
            return "Direct access to a local secret file is blocked."
        if not re.search(r"(?:^|\s)(?:rm(?:\.exe)?|remove-item|ri|rmdir|rd)\s", part, re.I):
            continue
        recursive = re.search(r"(?<!\S)(?:--recursive|-recurse|-[rf]+)(?!\S)", part, re.I)
        forced = re.search(r"(?<!\S)(?:--force|-force|-[rf]+)(?!\S)", part, re.I)
        if not (recursive and forced) or not (re.search(r"(?<!\S)(?:--recursive|-recurse|-r|-rf|-fr)(?!\S)", part, re.I) and re.search(r"(?<!\S)(?:--force|-force|-f|-rf|-fr)(?!\S)", part, re.I)):
            continue
        tokens = re.findall(r'"[^"]*"|\x27[^\x27]*\x27|[^\s]+', part.strip())[1:]
        roots = payload.get("workspacePaths") or [payload.get("cwd")]
        args_map = payload.get("toolCall", {}).get("args", {})
        working_dir = args_map.get("Cwd") or args_map.get("cwd") or payload.get("cwd") or os.getcwd()
        roots = [Path(root).resolve() for root in roots if root]
        args = [token.strip('"\x27') for token in tokens if not token.startswith("-")]
        for arg in args:
            if arg in (".", "..", "*", "~") or re.search(r"[$%*?]", arg):
                return "Recursive forced deletion has an unsafe or unresolved target."
            base = Path(working_dir)
            target = (base / arg).resolve()
            if not any(target != root and target.is_relative_to(root) for root in roots):
                return "Recursive forced deletion targets the project root or an external path."
    return None


def pre(payload):
    reason = risk(payload)
    if reason:
        notify("alert", "Command blocked", reason)
        return {"decision": "deny", "reason": reason}
    return {"decision": "allow"}


def post(payload):
    output = payload.get("result", "")
    lines = output.splitlines()
    if len(output) <= 4000 and len(lines) <= 100:
        return {}
    if not re.search(r"\b(?:pytest|npm|pnpm|yarn|docker|git\s+diff|make|cargo|gradle|mvn|dotnet|pip|uv)\b", command(payload), re.I):
        return {}
    directory = Path(tempfile.gettempdir()) / "agent-kit-logs"
    directory.mkdir(exist_ok=True)
    path = directory / (uuid4().hex + ".log")
    path.write_bytes(output.encode("utf-8"))
    selected = set(range(min(8, len(lines)))) | set(range(max(0, len(lines)-12), len(lines)))
    diagnostic = set()
    for i, line in enumerate(lines):
        if re.search(r"error|fail(?:ed|ure)?|traceback|exception|\bsummary\b", line, re.I):
            diagnostic.update(range(max(0,i-1), min(len(lines),i+3)))
    diagnostic = sorted(diagnostic)
    selected.update(diagnostic[:20] + diagnostic[-12:])
    preview = []
    previous = -1
    for i in sorted(selected):
        if i > previous + 1:
            preview.append("...")
        preview.append(lines[i][:160])
        previous = i
    summary = "\n".join(preview) + f"\n[Full output: {path}]"
    if len(summary) >= len(output) and len(lines) <= 100:
        summary = output[:600] + "\n...\n" + output[-600:] + f"\n[Full output: {path}]"
    return {"overwriteResult": summary}


def main():
    event = sys.argv[1]
    fallback = {"pre": {"decision": "allow"}, "post": {}}[event]
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        result = {"pre": pre, "post": post}[event](payload)
    except Exception:
        result = fallback
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()

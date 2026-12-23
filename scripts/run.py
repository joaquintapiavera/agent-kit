"""Dispatch a fixed entry point using the installed locked runtime."""

import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    if sys.argv[1:2] == ["verify"]:
        from verify_outputs import main as verify
        return verify(sys.argv[2:])
    if sys.argv[1:2] == ["browser"]:
        from browser import main as browser_main
        return browser_main(sys.argv[2:])
    if sys.argv[1:2] == ["ship"]:
        from ship import main as ship_main
        return ship_main(sys.argv[2:])
    if sys.argv[1:3] == ["office", "inspect-pptx"]:
        from inspect_pptx import main as inspect_main

        return inspect_main(sys.argv[3:])
    if len(sys.argv) < 2 or sys.argv[1] not in {"desktop", "office", "broker", "python"}:
        raise SystemExit("Usage: python scripts/run.py {desktop|office|broker|python|verify} [arguments]")
    config = ROOT / "runtime.local.json"
    if not config.is_file():
        raise SystemExit("Installed runtime descriptor is missing. In source mode use uv run --locked.")
    runtime = Path(json.loads(config.read_text(encoding="utf-8-sig"))["path"]).resolve()
    worker = runtime / "python" / "Scripts" / "python.exe"
    windows_mcp = runtime / "windows-mcp" / "Scripts" / "windows-mcp.exe"
    env = os.environ | {"AGENT_KIT_MCP_EXE": str(windows_mcp), "AGENT_KIT_STATE": str(runtime / "state")}
    script = ROOT / "scripts" / f"{sys.argv[1]}.py"
    arguments = [str(script), *sys.argv[2:]]
    if sys.argv[1] == "python":
        if len(sys.argv) < 3 or sys.argv[2].startswith("-") or Path(sys.argv[2]).suffix.lower() != ".py":
            raise SystemExit("Use run.py python SCRIPT.py [arguments] from a project terminal.")
        arguments = sys.argv[2:]
    if sys.argv[1] == "broker" and len(sys.argv) != 2:
        raise SystemExit("The stdio broker does not take arguments.")
    try:
        if not worker.is_file():
            raise SystemExit("Locked Agent Kit runtime is missing or is not visible to this session.")
        return subprocess.call([str(worker), "-B", "-u", *arguments], env=env)
    except PermissionError as error:
        raise SystemExit(
            f"Antigravity or Windows denied starting the locked Python ({error}). "
            "Use the authorized host route if required. inspect-pptx runs in the calling Python."
        ) from error


if __name__ == "__main__":
    sys.exit(main())

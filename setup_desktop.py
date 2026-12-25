"""Opt-in registration for the Windows monitor and Antigravity Stop hook."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from relay import write


def register(config, shortcut, script):
    python = Path(sys.executable).with_name("python.exe")
    pythonw = python.with_name("pythonw.exe")
    if not all(p.is_file() for p in (python, pythonw, script)):
        raise SystemExit("Missing Python or desktop.py")
    original = config.read_bytes() if config.exists() else None
    hooks = json.loads(original.decode("utf-8-sig")) if original is not None else {}
    if not isinstance(hooks, dict) or "ai-relay-desktop" in hooks or shortcut.exists():
        raise SystemExit("Existing registration or unsupported config. No changes made.")
    command = subprocess.list2cmdline([str(python), "-B", str(script), "hook"])
    hooks["ai-relay-desktop"] = {
        "Stop": [{"hooks": [{"type": "command", "command": command, "timeout": 8}]}]
    }
    config.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=shortcut.parent) as tmp:
        staged = Path(tmp) / "monitor.lnk"
        env = dict(os.environ, RELAY_LINK=str(staged), RELAY_PYTHON=str(pythonw),
                   RELAY_SCRIPT=str(script))
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            """$ErrorActionPreference = 'Stop'
            $link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:RELAY_LINK)
            $link.TargetPath = $env:RELAY_PYTHON
            $link.Arguments = '-B "' + $env:RELAY_SCRIPT + '" monitor'
            $link.WorkingDirectory = Split-Path -LiteralPath $env:RELAY_SCRIPT
            $link.Save()"""], env=env, check=True)
        if (config.read_bytes() if config.exists() else None) != original:
            raise SystemExit("Hook configuration changed during setup.")
        write(config, json.dumps(hooks, indent=2, ensure_ascii=False))
        try:
            staged.rename(shortcut)
        except OSError:
            if original is None:
                config.unlink()
            else:
                config.write_bytes(original)
            raise


if __name__ == "__main__":
    startup = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n[Environment]::GetFolderPath('Startup')"],
        encoding="utf-8").strip()
    if not startup:
        raise SystemExit("Cannot locate Windows Startup folder.")
    register(Path.home() / ".gemini/config/hooks.json",
             Path(startup) / "AI Relay Desktop Monitor.lnk",
             Path(__file__).resolve().with_name("desktop.py"))
    print("Installed the Stop hook and Windows startup shortcut.")

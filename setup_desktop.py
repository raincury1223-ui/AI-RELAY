"""Opt-in registration/unregistration for the Windows monitor and Antigravity Stop hook."""
import argparse
import json
import os
import re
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


def is_owned_shortcut(shortcut):
    if (
        not shortcut.exists()
        or shortcut.is_symlink()
        or not shortcut.is_file()
        or shortcut.suffix.lower() != ".lnk"
    ):
        return False
    if os.name != "nt":
        return False
    try:
        ps = str(
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        out = subprocess.check_output(
            [
                ps,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                """$ErrorActionPreference = 'Stop'
                [Console]::OutputEncoding = [Text.Encoding]::UTF8
                $link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:RELAY_LINK)
                @{ target = [string]$link.TargetPath; args = [string]$link.Arguments } | ConvertTo-Json -Compress""",
            ],
            env=dict(os.environ, RELAY_LINK=str(shortcut)),
            encoding="utf-8",
            timeout=10,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).strip()
        info = json.loads(out)
        target_name = Path(info.get("target", "")).name.lower()
        args = info.get("args", "")
        match = re.fullmatch(r'\s*-B\s+"([^"]+)"\s+monitor\s*', args, re.I)
        if not match or target_name not in ("python.exe", "pythonw.exe"):
            return False
        expected = Path(__file__).resolve().with_name("desktop.py")
        try:
            return os.path.samefile(match.group(1), expected)
        except OSError:
            return False
    except (subprocess.SubprocessError, OSError, ValueError, TypeError):
        return False


def status(config, shortcut):
    hook_active = False
    if config.exists():
        try:
            hooks = json.loads(config.read_bytes().decode("utf-8-sig"))
            hook_active = isinstance(hooks, dict) and "ai-relay-desktop" in hooks
        except ValueError:
            hook_active = False
    return {
        "hook_registered": hook_active,
        "startup_shortcut": is_owned_shortcut(shortcut),
    }


def unregister(config, shortcut):
    removed_hook = False
    if config.exists():
        original = config.read_bytes()
        hooks = json.loads(original.decode("utf-8-sig"))
        if not isinstance(hooks, dict):
            raise SystemExit("Unsupported hooks.json structure. No changes made.")
        if "ai-relay-desktop" in hooks:
            hooks.pop("ai-relay-desktop")
            write(config, json.dumps(hooks, indent=2, ensure_ascii=False))
            removed_hook = True
    removed_shortcut = False
    if is_owned_shortcut(shortcut):
        shortcut.unlink()
        removed_shortcut = True
    return {"removed_hook": removed_hook, "removed_shortcut": removed_shortcut}


def _startup_folder():
    startup = subprocess.check_output(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n[Environment]::GetFolderPath('Startup')",
        ],
        encoding="utf-8",
    ).strip()
    if not startup:
        raise SystemExit("Cannot locate Windows Startup folder.")
    return Path(startup)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Manage AI Relay desktop hook & startup integration")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="Check current registration state")
    group.add_argument("--uninstall", action="store_true", help="Remove Stop hook and startup shortcut")
    args = ap.parse_args()

    cfg = Path.home() / ".gemini/config/hooks.json"
    lnk = _startup_folder() / "AI Relay Desktop Monitor.lnk"
    script = Path(__file__).resolve().with_name("desktop.py")

    if args.status:
        print(json.dumps(status(cfg, lnk), ensure_ascii=False, indent=2))
    elif args.uninstall:
        res = unregister(cfg, lnk)
        print("Uninstalled desktop integration:", json.dumps(res, ensure_ascii=False))
    else:
        register(cfg, lnk, script)
        print("Installed the Stop hook and Windows startup shortcut.")

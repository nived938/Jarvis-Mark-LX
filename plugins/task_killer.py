"""
JARVIS plugin — Freeze & Zombie Task Force Killer (task_killer.py).

Instantly force-terminates frozen, hung, or unresponsive games and applications.
Can auto-detect Windows apps marked as "Not Responding" (IsHungAppWindow) or kill
specific processes by voice without needing Task Manager.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
from typing import Any, Optional

import psutil

PLUGIN = {
    "name": "task_killer",
    "description": (
        "Forcefully terminates frozen, hung, or unresponsive games and programs, or kills apps "
        "by name. Use for: 'kill GTA', 'force close Chrome', 'kill frozen apps', 'close not responding "
        "programs', 'kill Discord', 'what app is using the most RAM', or 'terminate task X'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["kill", "kill_frozen", "list_heavy", "close"],
                "description": (
                    "What to do: 'kill' force-terminates an app by name, 'kill_frozen' finds and "
                    "kills any window marked 'Not Responding', 'list_heavy' reports top RAM/CPU apps. "
                    "Default is 'kill' if app_name is provided, else 'kill_frozen'."
                ),
            },
            "app_name": {
                "type": "STRING",
                "description": "Name of the application or game to kill (e.g. 'GTA', 'Chrome', 'Discord', 'Steam').",
            },
        },
        "required": [],
    },
}

_SAFE_SYSTEM_PROCESSES = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "services.exe",
    "lsass.exe", "svchost.exe", "fontdrvhost.exe", "dwm.exe", "explorer.exe",
    "python.exe", "pythonw.exe", "code.exe"
}


def _kill_by_name(name: str) -> list[str]:
    """Force kill processes matching name."""
    target = name.strip().lower()
    # Strip extension if provided
    if target.endswith(".exe"):
        target = target[:-4]

    killed = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            p_name = proc.info["name"] or ""
            p_lower = p_name.lower()
            if p_lower in _SAFE_SYSTEM_PROCESSES:
                continue

            if target in p_lower or target == p_lower.replace(".exe", ""):
                proc.kill()
                killed.append(f"{p_name} (PID {proc.info['pid']})")
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    return killed


def _find_and_kill_hung() -> list[str]:
    """Scan top-level windows for hung/unresponsive state and terminate them."""
    user32 = ctypes.windll.user32
    hung_pids = set()

    def _enum_cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            if user32.IsHungAppWindow(hwnd):
                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    hung_pids.add(pid.value)
        return True

    ENUM_WINDOWS_PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.EnumWindows(ENUM_WINDOWS_PROC(_enum_cb), 0)

    killed = []
    for pid in hung_pids:
        try:
            p = psutil.Process(pid)
            name = p.name()
            if name.lower() not in _SAFE_SYSTEM_PROCESSES:
                p.kill()
                killed.append(f"{name} (PID {pid})")
        except Exception:
            pass

    return killed


def _get_top_ram_processes(count: int = 5) -> list[tuple[str, float]]:
    """Return top memory consuming processes."""
    procs = []
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            mem_mb = p.info["memory_info"].rss / (1024 * 1024)
            name = p.info["name"] or "Unknown"
            if name.lower() not in ["system", "idle"]:
                procs.append((name, mem_mb))
        except Exception:
            pass

    procs.sort(key=lambda x: x[1], reverse=True)
    return procs[:count]


def run(parameters: dict[str, Any], player=None) -> str:
    app_name = str(parameters.get("app_name") or "").strip()
    action = str(parameters.get("action") or "").strip().lower()

    if not action:
        action = "kill" if app_name else "kill_frozen"

    # 1. LIST HEAVY PROCESSES
    if action == "list_heavy":
        top = _get_top_ram_processes(5)
        lines = ["📊 Top RAM Consuming Applications:"]
        for name, mb in top:
            gb_str = f"{mb / 1024:.2f} GB" if mb > 1024 else f"{int(mb)} MB"
            lines.append(f"  • {name:<22} : {gb_str}")
        return "\n".join(lines)

    # 2. KILL FROZEN APPS
    if action == "kill_frozen":
        killed = _find_and_kill_hung()
        if not killed:
            return "No frozen or unresponsive applications detected. All running windows are responding normally."
        return f"Terminated {len(killed)} frozen application(s): {', '.join(killed)}."

    # 3. KILL BY NAME
    if action in ["kill", "close"]:
        if not app_name:
            # Fall back to kill frozen if no name given
            killed = _find_and_kill_hung()
            if killed:
                return f"Terminated frozen app(s): {', '.join(killed)}."
            return "Please specify the name of the app to kill (e.g. 'kill GTA' or 'kill Chrome')."

        killed = _kill_by_name(app_name)
        if not killed:
            return f"I couldn't find any running process matching '{app_name}' to terminate."

        return f"Force terminated {len(killed)} process(es) for '{app_name}': {', '.join(killed)}."

    return "Action not recognized. Try 'kill [app_name]' or 'kill frozen apps'."

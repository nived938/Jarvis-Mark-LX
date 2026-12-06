"""
JARVIS plugin — Live Internet Data Usage Counter (data_usage_guard.py).

Tracks daily network data consumption (GB/MB downloaded and uploaded), measures
real-time internet speed (MB/s), alerts on daily mobile hotspot limits, and reports
which applications are actively transferring data over the network.
"""
from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path
from typing import Any, Optional

import psutil

try:
    from core.paths import data_dir as _data_dir
    _MEMORY_DIR = _data_dir() / "memory"
except Exception:
    _MEMORY_DIR = Path(__file__).resolve().parent.parent / "memory"

_USAGE_FILE = _MEMORY_DIR / "data_usage.json"


def _load_state() -> dict[str, Any]:
    today_str = date.today().isoformat()
    net = psutil.net_io_counters()

    try:
        if _USAGE_FILE.exists():
            data = json.loads(_USAGE_FILE.read_text(encoding="utf-8"))
            if data.get("date") == today_str:
                return data
    except Exception:
        pass

    # New day or first run
    init_data = {
        "date": today_str,
        "base_recv": net.bytes_recv,
        "base_sent": net.bytes_sent,
        "accum_recv": 0,
        "accum_sent": 0,
        "daily_limit_gb": 0.0,
    }
    _save_state(init_data)
    return init_data


def _save_state(data: dict[str, Any]) -> None:
    try:
        _USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _USAGE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def _get_today_usage(state: dict[str, Any]) -> tuple[float, float, float]:
    """Returns (recv_mb, sent_mb, total_mb) for today."""
    net = psutil.net_io_counters()
    base_recv = state.get("base_recv", net.bytes_recv)
    base_sent = state.get("base_sent", net.bytes_sent)
    accum_recv = state.get("accum_recv", 0)
    accum_sent = state.get("accum_sent", 0)

    # Check for system reboot where hardware counters reset to 0
    if net.bytes_recv < base_recv or net.bytes_sent < base_sent:
        state["accum_recv"] = accum_recv + max(0, base_recv)
        state["accum_sent"] = accum_sent + max(0, base_sent)
        state["base_recv"] = net.bytes_recv
        state["base_sent"] = net.bytes_sent
        _save_state(state)
        delta_recv = net.bytes_recv
        delta_sent = net.bytes_sent
    else:
        delta_recv = net.bytes_recv - base_recv
        delta_sent = net.bytes_sent - base_sent

    today_recv_bytes = accum_recv + delta_recv
    today_sent_bytes = accum_sent + delta_sent

    recv_mb = today_recv_bytes / (1024 * 1024)
    sent_mb = today_sent_bytes / (1024 * 1024)
    return recv_mb, sent_mb, (recv_mb + sent_mb)


def _measure_current_speed(sample_secs: float = 0.6) -> tuple[float, float]:
    """Measures live speed in KB/s: (down_kbs, up_kbs)."""
    t1 = time.time()
    n1 = psutil.net_io_counters()
    time.sleep(sample_secs)
    t2 = time.time()
    n2 = psutil.net_io_counters()

    dt = max(0.001, t2 - t1)
    down_kbs = (n2.bytes_recv - n1.bytes_recv) / dt / 1024
    up_kbs = (n2.bytes_sent - n1.bytes_sent) / dt / 1024
    return down_kbs, up_kbs


def _format_size(mb: float) -> str:
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def _format_speed(kbs: float) -> str:
    if kbs >= 1024:
        return f"{kbs / 1024:.2f} MB/s"
    return f"{kbs:.1f} KB/s"


def _get_active_network_apps() -> list[str]:
    """Identifies apps with active established internet connections."""
    active_apps = set()
    for conn in psutil.net_connections(kind="inet"):
        if conn.status == "ESTABLISHED" and conn.pid:
            try:
                p = psutil.Process(conn.pid)
                name = p.name()
                if name.lower() not in ["svchost.exe", "system"]:
                    active_apps.add(name.replace(".exe", ""))
            except Exception:
                pass
    return sorted(list(active_apps))[:8]


PLUGIN = {
    "name": "data_usage_guard",
    "description": (
        "Tracks daily internet data usage (GB downloaded and uploaded), measures live internet speed, "
        "alerts on mobile hotspot limits, and checks which apps are currently using the internet. Use for: "
        "'how much data did I use today', 'internet data usage', 'what is my internet speed', "
        "'what apps are using the internet', 'set data limit to 5 GB', or 'data usage report'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["usage", "speed", "active_apps", "set_limit"],
                "description": (
                    "What to do: 'usage' (default) reports data downloaded/uploaded today, 'speed' "
                    "measures live transfer speed, 'active_apps' shows which apps are connected, "
                    "'set_limit' sets a daily quota."
                ),
            },
            "limit_gb": {
                "type": "NUMBER",
                "description": "For 'set_limit': daily quota limit in Gigabytes (e.g. 2.0, 5.0, 10.0).",
            },
        },
        "required": [],
    },
}


def run(parameters: dict[str, Any], player=None) -> str:
    action = str(parameters.get("action") or "usage").strip().lower()
    state = _load_state()

    # 1. SET LIMIT
    if action == "set_limit" or parameters.get("limit_gb") is not None:
        try:
            lim = float(parameters.get("limit_gb") or 0.0)
            state["daily_limit_gb"] = lim
            _save_state(state)
            if lim > 0:
                recv_mb, sent_mb, total_mb = _get_today_usage(state)
                rem_gb = max(0.0, lim - (total_mb / 1024))
                return f"Daily data limit set to {lim:.1f} GB. You have {_format_size(total_mb)} used today ({rem_gb:.2f} GB remaining)."
            return "Daily data limit disabled."
        except ValueError:
            return "Please provide a valid number for limit in GB (e.g. 5.0)."

    # 2. MEASURE LIVE SPEED
    if action == "speed":
        down_kbs, up_kbs = _measure_current_speed(0.6)
        return (f"🌐 Current Internet Speed:\n"
                f"  ⬇️ Download: {_format_speed(down_kbs)}\n"
                f"  ⬆️ Upload:   {_format_speed(up_kbs)}")

    # 3. ACTIVE APPS
    if action == "active_apps":
        apps = _get_active_network_apps()
        if not apps:
            return "No third-party apps currently have active internet connections."
        return f"📡 Apps actively connected to the internet right now:\n  • {', '.join(apps)}"

    # 4. TODAY'S USAGE (DEFAULT)
    recv_mb, sent_mb, total_mb = _get_today_usage(state)
    lim_gb = state.get("daily_limit_gb", 0.0)

    lines = [
        f"📊 Internet Data Usage Today ({date.today().strftime('%b %d')}):",
        f"  ⬇️ Downloaded: {_format_size(recv_mb)}",
        f"  ⬆️ Uploaded:   {_format_size(sent_mb)}",
        f"  📦 Total Used:  {_format_size(total_mb)}",
    ]

    if lim_gb > 0:
        used_gb = total_mb / 1024
        rem_gb = max(0.0, lim_gb - used_gb)
        pct = min(100.0, (used_gb / lim_gb) * 100)
        lines.append(f"  🎯 Daily Limit: {lim_gb:.1f} GB ({pct:.0f}% used, {rem_gb:.2f} GB remaining)")
        if used_gb >= lim_gb:
            lines.append("  ⚠️ Warning: You have reached or exceeded your daily data quota!")

    return "\n".join(lines)

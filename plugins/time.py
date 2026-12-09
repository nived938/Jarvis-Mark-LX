"""
plugins/time.py — Unified Alarm, Stopwatch, Timer & World Clock HUD Plugin for JARVIS.

Combines four real-time time utilities inside one standalone plugin:
  • CLOCK      Real-time local clock + live World Clocks (489 IANA timezones via
               PyQt6 QTimeZone with full DST support, multi-zone country spotlights
               such as USA ET/CT/MT/PT, and persistent pinned cities).
  • ALARM      One-time & recurring weekday alarms (e.g. "4:00 PM every Monday"),
               persisted to memory/time_alarms.json, with chime + spoken alert +
               HUD Snooze / Dismiss banner.
  • STOPWATCH  High-precision monotonic chronometer with Start, Pause, Lap splits,
               and Reset.
  • TIMER      One or more live countdown timers with circular HUD progress arc,
               quick presets (+10s..+15m), Pause/Resume/+1m, chime & spoken alert.

Does NOT mute JARVIS's microphone when opened. All Qt widgets run exclusively on
the Qt main thread via _gui().
"""
from __future__ import annotations

import json
import math
import os
import platform
import re
import sys
import threading
import time as _time
import types
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from memory.config_manager import get_plugin_config

_NS = "time"
try:
    from core.paths import data_dir as _data_dir
except ImportError:
    _data_dir = lambda: Path(__file__).resolve().parent.parent

BASE_DIR = _data_dir()
ALARMS_FILE = BASE_DIR / "memory" / "time_alarms.json"
CLOCKS_FILE = BASE_DIR / "memory" / "time_clocks.json"

_DAY_ORDER = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_LABELS = {
    "mon": "Mon", "tue": "Tue", "wed": "Wed", "thu": "Thu",
    "fri": "Fri", "sat": "Sat", "sun": "Sun",
}
_DAY_ALIASES = {
    "mon": "mon", "monday": "mon", "mondays": "mon", "m": "mon",
    "tue": "tue", "tues": "tue", "tuesday": "tue", "tuesdays": "tue",
    "wed": "wed", "wednesday": "wed", "wednesdays": "wed", "w": "wed",
    "thu": "thu", "thur": "thu", "thurs": "thu", "thursday": "thu", "thursdays": "thu",
    "fri": "fri", "friday": "fri", "fridays": "fri", "f": "fri",
    "sat": "sat", "saturday": "sat", "saturdays": "sat",
    "sun": "sun", "sunday": "sun", "sundays": "sun",
}

# Rich country/city/zone aliases -> list of (Display Label, IANA Zone ID)
_COUNTRY_MULTI_ZONES: dict[str, list[tuple[str, str]]] = {
    "usa": [
        ("New York (ET)", "America/New_York"),
        ("Chicago (CT)", "America/Chicago"),
        ("Denver (MT)", "America/Denver"),
        ("Los Angeles (PT)", "America/Los_Angeles"),
    ],
    "united states": [
        ("New York (ET)", "America/New_York"),
        ("Chicago (CT)", "America/Chicago"),
        ("Denver (MT)", "America/Denver"),
        ("Los Angeles (PT)", "America/Los_Angeles"),
    ],
    "us": [
        ("New York (ET)", "America/New_York"),
        ("Chicago (CT)", "America/Chicago"),
        ("Denver (MT)", "America/Denver"),
        ("Los Angeles (PT)", "America/Los_Angeles"),
    ],
    "america": [
        ("New York (ET)", "America/New_York"),
        ("Chicago (CT)", "America/Chicago"),
        ("Denver (MT)", "America/Denver"),
        ("Los Angeles (PT)", "America/Los_Angeles"),
    ],
    "canada": [
        ("Toronto (ET)", "America/Toronto"),
        ("Vancouver (PT)", "America/Vancouver"),
        ("Calgary (MT)", "America/Edmonton"),
    ],
    "australia": [
        ("Sydney (AET)", "Australia/Sydney"),
        ("Perth (AWST)", "Australia/Perth"),
    ],
    "russia": [
        ("Moscow", "Europe/Moscow"),
        ("Vladivostok", "Asia/Vladivostok"),
    ],
}

_SINGLE_ZONES: dict[str, tuple[str, str]] = {
    "india": ("India (IST)", "Asia/Kolkata"),
    "ist": ("India (IST)", "Asia/Kolkata"),
    "kerala": ("Kerala, India", "Asia/Kolkata"),
    "kochi": ("Kochi, India", "Asia/Kolkata"),
    "delhi": ("New Delhi", "Asia/Kolkata"),
    "mumbai": ("Mumbai", "Asia/Kolkata"),
    "bangalore": ("Bengaluru", "Asia/Kolkata"),
    "bengaluru": ("Bengaluru", "Asia/Kolkata"),
    "chennai": ("Chennai", "Asia/Kolkata"),
    "kolkata": ("Kolkata", "Asia/Kolkata"),
    "hyderabad": ("Hyderabad", "Asia/Kolkata"),
    "uk": ("London (UK)", "Europe/London"),
    "united kingdom": ("London (UK)", "Europe/London"),
    "england": ("London (UK)", "Europe/London"),
    "britain": ("London (UK)", "Europe/London"),
    "london": ("London", "Europe/London"),
    "gmt": ("London (GMT)", "Europe/London"),
    "utc": ("UTC", "UTC"),
    "new york": ("New York", "America/New_York"),
    "nyc": ("New York", "America/New_York"),
    "washington": ("Washington, D.C.", "America/New_York"),
    "boston": ("Boston", "America/New_York"),
    "miami": ("Miami", "America/New_York"),
    "est": ("US Eastern (ET)", "America/New_York"),
    "edt": ("US Eastern (ET)", "America/New_York"),
    "et": ("US Eastern (ET)", "America/New_York"),
    "chicago": ("Chicago", "America/Chicago"),
    "dallas": ("Dallas", "America/Chicago"),
    "houston": ("Houston", "America/Chicago"),
    "cst": ("US Central (CT)", "America/Chicago"),
    "denver": ("Denver", "America/Denver"),
    "mst": ("US Mountain (MT)", "America/Denver"),
    "los angeles": ("Los Angeles", "America/Los_Angeles"),
    "la": ("Los Angeles", "America/Los_Angeles"),
    "san francisco": ("San Francisco", "America/Los_Angeles"),
    "seattle": ("Seattle", "America/Los_Angeles"),
    "california": ("California (PT)", "America/Los_Angeles"),
    "pst": ("US Pacific (PT)", "America/Los_Angeles"),
    "pdt": ("US Pacific (PT)", "America/Los_Angeles"),
    "uae": ("Dubai (UAE)", "Asia/Dubai"),
    "dubai": ("Dubai", "Asia/Dubai"),
    "abu dhabi": ("Abu Dhabi", "Asia/Dubai"),
    "qatar": ("Doha (Qatar)", "Asia/Qatar"),
    "doha": ("Doha", "Asia/Qatar"),
    "saudi": ("Riyadh (Saudi)", "Asia/Riyadh"),
    "saudi arabia": ("Riyadh (Saudi)", "Asia/Riyadh"),
    "riyadh": ("Riyadh", "Asia/Riyadh"),
    "singapore": ("Singapore", "Asia/Singapore"),
    "malaysia": ("Kuala Lumpur", "Asia/Kuala_Lumpur"),
    "kuala lumpur": ("Kuala Lumpur", "Asia/Kuala_Lumpur"),
    "philippines": ("Manila", "Asia/Manila"),
    "manila": ("Manila", "Asia/Manila"),
    "japan": ("Tokyo", "Asia/Tokyo"),
    "tokyo": ("Tokyo", "Asia/Tokyo"),
    "korea": ("Seoul", "Asia/Seoul"),
    "south korea": ("Seoul", "Asia/Seoul"),
    "seoul": ("Seoul", "Asia/Seoul"),
    "china": ("Beijing / Shanghai", "Asia/Shanghai"),
    "beijing": ("Beijing", "Asia/Shanghai"),
    "shanghai": ("Shanghai", "Asia/Shanghai"),
    "hong kong": ("Hong Kong", "Asia/Hong_Kong"),
    "france": ("Paris", "Europe/Paris"),
    "paris": ("Paris", "Europe/Paris"),
    "germany": ("Berlin", "Europe/Berlin"),
    "berlin": ("Berlin", "Europe/Berlin"),
    "italy": ("Rome", "Europe/Rome"),
    "rome": ("Rome", "Europe/Rome"),
    "spain": ("Madrid", "Europe/Madrid"),
    "madrid": ("Madrid", "Europe/Madrid"),
    "netherlands": ("Amsterdam", "Europe/Amsterdam"),
    "amsterdam": ("Amsterdam", "Europe/Amsterdam"),
    "switzerland": ("Zurich", "Europe/Zurich"),
    "zurich": ("Zurich", "Europe/Zurich"),
    "turkey": ("Istanbul", "Europe/Istanbul"),
    "istanbul": ("Istanbul", "Europe/Istanbul"),
    "brazil": ("Sao Paulo", "America/Sao_Paulo"),
    "sao paulo": ("Sao Paulo", "America/Sao_Paulo"),
    "mexico": ("Mexico City", "America/Mexico_City"),
    "sydney": ("Sydney", "Australia/Sydney"),
    "melbourne": ("Melbourne", "Australia/Melbourne"),
    "new zealand": ("Auckland", "Pacific/Auckland"),
    "auckland": ("Auckland", "Pacific/Auckland"),
    "south africa": ("Johannesburg", "Africa/Johannesburg"),
    "egypt": ("Cairo", "Africa/Cairo"),
    "cairo": ("Cairo", "Africa/Cairo"),
    "pakistan": ("Karachi", "Asia/Karachi"),
    "bangladesh": ("Dhaka", "Asia/Dhaka"),
    "sri lanka": ("Colombo", "Asia/Colombo"),
    "nepal": ("Kathmandu", "Asia/Kathmandu"),
    "thailand": ("Bangkok", "Asia/Bangkok"),
    "bangkok": ("Bangkok", "Asia/Bangkok"),
    "indonesia": ("Jakarta", "Asia/Jakarta"),
    "jakarta": ("Jakarta", "Asia/Jakarta"),
}

_DEFAULT_WORLD_CLOCKS: list[dict[str, str]] = [
    {"label": "New York (ET)", "tz": "America/New_York"},
    {"label": "London (UK)", "tz": "Europe/London"},
    {"label": "Dubai (UAE)", "tz": "Asia/Dubai"},
    {"label": "Tokyo", "tz": "Asia/Tokyo"},
]


# ─────────────────────────────────────────────────────────────────────────────
# Plugin Metadata & Settings Schema
# ─────────────────────────────────────────────────────────────────────────────

PLUGIN = {
    "level": "basic",
    "starts_on": True,
    "label": "Clock, Alarm, Stopwatch & Timer",
    "summary": "Real-time world clock, recurring weekday alarms, stopwatch with laps, and countdown timers on the HUD.",
    "setup": [
        "No setup required — works offline with 489 world timezones.",
        "Say: \"Set an alarm for 4:00 PM every Monday\", \"Start a stopwatch\", \"Set a timer for 10 seconds\", or \"Show me the time in USA\".",
    ],
    "name": "time",
    "brief": (
        "All-in-one Clock & World Time (e.g. USA/London/Tokyo live on HUD), recurring Alarms, "
        "Stopwatch with laps, and Countdown Timers."
    ),
    "description": (
        "Manages ALARMS (one-time or recurring like '4:00 PM every Monday'), STOPWATCH (start, pause, "
        "resume, lap, reset), COUNTDOWN TIMERS (e.g. 'set a timer for 10 seconds'), and LIVE WORLD CLOCK "
        "('show me the time in USA', 'what time is it in London') inside the real-time JARVIS Chrono HUD. "
        "CRITICAL ROUTING: Use THIS tool for ALL alarm, stopwatch, countdown timer, and world clock requests "
        "— do NOT use 'reminder' or 'pomodoro' for alarms, timers, stopwatches, or world time."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "Clock: 'show_time', 'add_clock', 'remove_clock'. "
                    "Alarm: 'set_alarm', 'list_alarms', 'toggle_alarm', 'delete_alarm', 'snooze', 'dismiss'. "
                    "Stopwatch: 'start_stopwatch', 'pause_stopwatch', 'resume_stopwatch', 'lap', 'reset_stopwatch', 'stop_stopwatch'. "
                    "Timer: 'start_timer', 'pause_timer', 'resume_timer', 'add_time', 'stop_timer', 'list_timers'. "
                    "General: 'open', 'close'."
                ),
                "enum": [
                    "show_time", "add_clock", "remove_clock",
                    "set_alarm", "list_alarms", "toggle_alarm", "delete_alarm", "snooze", "dismiss",
                    "start_stopwatch", "pause_stopwatch", "resume_stopwatch", "lap", "reset_stopwatch", "stop_stopwatch",
                    "start_timer", "pause_timer", "resume_timer", "add_time", "stop_timer", "list_timers",
                    "open", "close",
                ],
            },
            "mode": {
                "type": "STRING",
                "description": "Which HUD tab to display: 'clock', 'alarm', 'stopwatch', or 'timer'.",
                "enum": ["clock", "alarm", "stopwatch", "timer"],
            },
            "location": {
                "type": "STRING",
                "description": "Country, city, US state, or timezone for world clock (e.g. 'USA', 'New York', 'London', 'Tokyo', 'India').",
            },
            "time_str": {
                "type": "STRING",
                "description": "Alarm time of day (e.g. '4:00 PM', '16:00', '07:30').",
            },
            "days": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "Optional recurring alarm days like ['mon'], ['mon','wed','fri'], ['weekdays'], ['daily'], or omit/['once'] for one-time.",
            },
            "duration_seconds": {
                "type": "INTEGER",
                "description": "Timer duration in seconds (e.g. 10 for '10 seconds', 300 for '5 minutes').",
            },
            "duration": {
                "type": "STRING",
                "description": "Human timer duration string if not in seconds (e.g. '10 seconds', '5 minutes', '1h 30m').",
            },
            "label": {
                "type": "STRING",
                "description": "Optional label for an alarm or timer (e.g. 'Tea', 'Meeting').",
            },
            "alarm_id": {
                "type": "STRING",
                "description": "Optional alarm id or time/label filter for toggle_alarm/delete_alarm.",
            },
        },
        "required": [],
    },
}

PLUGIN_SETTINGS = {
    "namespace": _NS,
    "title": "⏱  CHRONO (CLOCK, ALARM, TIMER & STOPWATCH)",
    "fields": [
        {
            "key": "use_24h",
            "label": "Use 24-hour clock format",
            "type": "toggle",
            "default": False,
        },
        {
            "key": "sound_enabled",
            "label": "Play alert chime when alarm or timer rings",
            "type": "toggle",
            "default": True,
        },
        {
            "key": "voice_announce",
            "label": "Voice announcement when alarm or timer finishes",
            "type": "toggle",
            "default": True,
        },
        {
            "key": "snooze_minutes",
            "label": "Alarm snooze duration (minutes)",
            "type": "text",
            "placeholder": "5",
            "default": "5",
        },
    ],
}


def _cfg() -> dict[str, Any]:
    stored = get_plugin_config(_NS) or {}

    def _bool(key: str, default: bool) -> bool:
        val = stored.get(key)
        if val is None:
            return default
        if isinstance(val, bool):
            return val
        return str(val).strip().lower() not in ("0", "false", "no", "off")

    try:
        snooze = max(1, min(60, int(stored.get("snooze_minutes") or 5)))
    except (TypeError, ValueError):
        snooze = 5
    return {
        "use_24h": _bool("use_24h", False),
        "sound_enabled": _bool("sound_enabled", True),
        "voice_announce": _bool("voice_announce", True),
        "snooze_minutes": snooze,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Timezone Resolution & Formatting (QTimeZone — 489 Built-in IANA Zones)
# ─────────────────────────────────────────────────────────────────────────────

def _qtimezone_now(tz_id: str) -> Optional[dict[str, str]]:
    """Return formatted live time info for an IANA zone via PyQt6 QTimeZone."""
    try:
        from PyQt6.QtCore import QDateTime, QTimeZone
        tz = QTimeZone(tz_id.encode("utf-8"))
        if not tz.isValid():
            return None
        conf = _cfg()
        now_utc = QDateTime.currentDateTimeUtc()
        local_dt = now_utc.toTimeZone(tz)
        fmt_12 = "hh:mm:ss AP"
        fmt_24 = "HH:mm:ss"
        time_text = local_dt.toString(fmt_24 if conf["use_24h"] else fmt_12)
        date_text = local_dt.toString("ddd, MMM d yyyy")
        abbr = tz.abbreviation(now_utc) or tz_id.rsplit("/", 1)[-1]
        offset_s = tz.offsetFromUtc(now_utc)
        sign = "+" if offset_s >= 0 else "-"
        oh, om = divmod(abs(offset_s) // 60, 60)
        utc_str = f"UTC{sign}{oh:d}" + (f":{om:02d}" if om else "")
        return {
            "tz": tz_id,
            "time": time_text,
            "date": date_text,
            "abbr": abbr,
            "utc": utc_str,
            "hour": local_dt.time().hour(),
            "minute": local_dt.time().minute(),
            "second": local_dt.time().second(),
        }
    except Exception:
        return None


def resolve_location_zones(location: str) -> list[tuple[str, str]]:
    """Resolve country, city, US state, or zone alias into [(label, iana_tz), ...]."""
    raw = (location or "").strip()
    if not raw:
        return []
    key = re.sub(r"\s+", " ", raw.lower()).strip(" ?!.,")
    for prefix in ("time in ", "the time in ", "in ", "the "):
        if key.startswith(prefix):
            key = key[len(prefix):].strip()

    if key in _COUNTRY_MULTI_ZONES:
        return list(_COUNTRY_MULTI_ZONES[key])
    if key in _SINGLE_ZONES:
        return [_SINGLE_ZONES[key]]

    # Partial match against single zone aliases
    for ak, aval in _SINGLE_ZONES.items():
        if key == ak or (len(key) >= 3 and (key in ak or ak in key)):
            return [aval]

    # Exact or substring search over all QTimeZone IANA identifiers
    try:
        from PyQt6.QtCore import QTimeZone
        norm_q = key.replace(" ", "_")
        ids = [bytes(z).decode("utf-8", "ignore") for z in QTimeZone.availableTimeZoneIds()]
        for z in ids:
            if z.lower() == norm_q or z.rsplit("/", 1)[-1].lower() == norm_q:
                label = z.rsplit("/", 1)[-1].replace("_", " ")
                return [(label, z)]
        for z in ids:
            if norm_q in z.lower():
                label = z.rsplit("/", 1)[-1].replace("_", " ")
                return [(label, z)]
    except Exception:
        pass
    return []


# ─────────────────────────────────────────────────────────────────────────────
# Parsers (Alarm Time, Days, Timer Duration)
# ─────────────────────────────────────────────────────────────────────────────

def parse_alarm_time(time_str: str) -> Optional[tuple[int, int]]:
    """Parse '4:00 PM', '16:00', '4pm', '7 30 am', 'noon', 'midnight' -> (hour24, minute)."""
    s = (time_str or "").strip().lower()
    if not s:
        return None
    if s in ("noon", "12 noon"):
        return 12, 0
    if s in ("midnight", "12 midnight"):
        return 0, 0

    ampm = ""
    m_ap = re.search(r"\b(a\.?m\.?|p\.?m\.?)\b", s)
    if m_ap:
        ampm = "am" if m_ap.group(1).startswith("a") else "pm"
        s = (s[:m_ap.start()] + " " + s[m_ap.end():]).strip()

    m = re.search(r"(\d{1,2})\s*[:.\s]\s*(\d{1,2})", s)
    if m:
        hr, mn = int(m.group(1)), int(m.group(2))
    else:
        m2 = re.search(r"\b(\d{1,4})\b", s)
        if not m2:
            return None
        digits = m2.group(1)
        if len(digits) <= 2:
            hr, mn = int(digits), 0
        elif len(digits) == 3:
            hr, mn = int(digits[0]), int(digits[1:])
        else:
            hr, mn = int(digits[:2]), int(digits[2:])

    if mn < 0 or mn > 59:
        return None
    if ampm == "pm":
        if hr < 1 or hr > 12:
            return None
        if hr < 12:
            hr += 12
    elif ampm == "am":
        if hr < 1 or hr > 12:
            return None
        if hr == 12:
            hr = 0
    else:
        if hr < 0 or hr > 23:
            return None
    return hr, mn


def parse_alarm_days(days_input: Any) -> list[str]:
    """Normalize day specification into ordered weekday codes (empty list = one-shot)."""
    if not days_input:
        return []
    if isinstance(days_input, str):
        tokens = re.split(r"[\s,;+/&]+", days_input.lower())
    elif isinstance(days_input, (list, tuple, set)):
        tokens = []
        for item in days_input:
            tokens.extend(re.split(r"[\s,;+/&]+", str(item).lower()))
    else:
        return []

    tokens = [t.strip() for t in tokens if t.strip()]
    joined = " ".join(tokens)
    if any(k in joined for k in ("once", "one-time", "one time", "today", "tomorrow", "single")):
        return []
    if any(k in joined for k in ("every day", "everyday", "daily", "all days")):
        return list(_DAY_ORDER)
    if "weekday" in joined:
        return ["mon", "tue", "wed", "thu", "fri"]
    if "weekend" in joined:
        return ["sat", "sun"]

    out: list[str] = []
    for tok in tokens:
        if tok in ("every", "on", "and", "all"):
            continue
        if tok in _DAY_ALIASES:
            code = _DAY_ALIASES[tok]
            if code not in out:
                out.append(code)
    return sorted(out, key=lambda d: _DAY_ORDER.index(d))


def parse_duration_seconds(value: Any) -> float:
    """Parse seconds int/float or strings like '10 seconds', '5 min', '1h 30m', '01:30'."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    s = str(value).strip().lower()
    if not s:
        return 0.0
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return max(0.0, float(s))
    if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", s):
        parts = [int(p) for p in s.split(":")]
        if len(parts) == 2:
            return float(parts[0] * 60 + parts[1])
        return float(parts[0] * 3600 + parts[1] * 60 + parts[2])

    total = 0.0
    for num_str, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", s):
        val = float(num_str)
        if unit.startswith("h"):
            total += val * 3600.0
        elif unit.startswith("m"):
            total += val * 60.0
        else:
            total += val
    return total


def format_alarm_time(hour: int, minute: int, use_24h: bool = False) -> str:
    if use_24h:
        return f"{hour:02d}:{minute:02d}"
    ap = "AM" if hour < 12 else "PM"
    h12 = hour % 12 or 12
    return f"{h12:02d}:{minute:02d} {ap}"


def format_hms(seconds: float, centis: bool = False) -> str:
    seconds = max(0.0, float(seconds))
    whole = int(seconds)
    cs = int((seconds - whole) * 100) % 100
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    base = f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    return f"{base}.{cs:02d}" if centis else base


# ─────────────────────────────────────────────────────────────────────────────
# Persistent Stores + In-Process Engine (Thread-Safe)
# ─────────────────────────────────────────────────────────────────────────────

def _load_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _save_json(path: Path, data: Any) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


_lock = threading.RLock()
_alarms: list[dict[str, Any]] = []
_alarms_loaded = False
_world_clocks: list[dict[str, str]] = []
_clocks_loaded = False
_spotlight_title = ""
_spotlight_zones: list[tuple[str, str]] = []

_stopwatch: dict[str, Any] = {
    "running": False,
    "accum": 0.0,
    "started_mono": 0.0,
    "laps": [],           # [(lap_no, split_s, total_s)]
    "last_lap_total": 0.0,
}

_timers: list[dict[str, Any]] = []  # [{"id", "label", "total_s", "remaining_s", "end_mono", "running"}]
_ringing: Optional[dict[str, Any]] = None
_last_player: Any = None
_sched_thread: Optional[threading.Thread] = None
_sched_stop = threading.Event()


def _ensure_alarms_loaded() -> list[dict[str, Any]]:
    global _alarms_loaded
    with _lock:
        if not _alarms_loaded:
            raw = _load_json(ALARMS_FILE, [])
            if isinstance(raw, list):
                _alarms[:] = [a for a in raw if isinstance(a, dict) and "hour" in a and "minute" in a]
            _alarms_loaded = True
        return _alarms


def _save_alarms() -> None:
    with _lock:
        _save_json(ALARMS_FILE, _alarms)


def _ensure_clocks_loaded() -> list[dict[str, str]]:
    global _clocks_loaded
    with _lock:
        if not _clocks_loaded:
            raw = _load_json(CLOCKS_FILE, None)
            if isinstance(raw, list) and raw:
                _world_clocks[:] = [c for c in raw if isinstance(c, dict) and c.get("tz")]
            else:
                _world_clocks[:] = list(_DEFAULT_WORLD_CLOCKS)
            _clocks_loaded = True
        return _world_clocks


def _save_clocks() -> None:
    with _lock:
        _save_json(CLOCKS_FILE, _world_clocks)


def _play_chime() -> None:
    if not _cfg().get("sound_enabled", True):
        return

    def _beep():
        try:
            if platform.system() == "Windows":
                import winsound
                for freq, dur in ((880, 140), (1175, 160), (1397, 220)):
                    winsound.Beep(freq, dur)
                    _time.sleep(0.05)
            else:
                sys.stdout.write("\a")
                sys.stdout.flush()
        except Exception:
            pass

    threading.Thread(target=_beep, daemon=True, name="chrono-chime").start()


def _notify_user(player: Any, kind: str, title: str, subtitle: str, ref_id: str = "") -> None:
    global _ringing
    with _lock:
        _ringing = {
            "kind": kind,
            "id": ref_id,
            "title": title,
            "subtitle": subtitle,
            "at": _time.time(),
        }
    _play_chime()
    p = player or _last_player
    if p is not None:
        try:
            p.write_log(f"CHRONO: {title} — {subtitle}")
        except Exception:
            pass
        if _cfg().get("voice_announce", True) and hasattr(p, "request_say"):
            try:
                p.request_say(f"Tell the user briefly in their own language: {title}. {subtitle}")
            except Exception:
                pass
    _gui(lambda: _refresh_hud_if_open())


def _scheduler_loop() -> None:
    while not _sched_stop.wait(0.5):
        try:
            now_dt = datetime.now()
            cur_min_key = now_dt.strftime("%Y-%m-%d %H:%M")
            cur_day = _DAY_ORDER[now_dt.weekday()]
            now_mono = _time.perf_counter()

            fired_alarms: list[dict[str, Any]] = []
            fired_timers: list[dict[str, Any]] = []
            alarms_dirty = False

            with _lock:
                for al in _ensure_alarms_loaded():
                    if not al.get("enabled", True):
                        continue
                    if al.get("hour") == now_dt.hour and al.get("minute") == now_dt.minute:
                        if al.get("last_fired") == cur_min_key:
                            continue
                        days = al.get("days") or []
                        if not days or cur_day in days:
                            al["last_fired"] = cur_min_key
                            if not days:
                                al["enabled"] = False
                            alarms_dirty = True
                            fired_alarms.append(dict(al))

                for tm in list(_timers):
                    if tm.get("running") and tm.get("end_mono", 0.0) <= now_mono:
                        tm["running"] = False
                        tm["remaining_s"] = 0.0
                        fired_timers.append(dict(tm))

            if alarms_dirty:
                _save_alarms()

            for al in fired_alarms:
                t_txt = format_alarm_time(al["hour"], al["minute"], _cfg()["use_24h"])
                lbl = al.get("label") or "Alarm"
                _notify_user(None, "alarm", f"ALARM: {lbl}", f"Scheduled for {t_txt}", al.get("id", ""))

            for tm in fired_timers:
                lbl = tm.get("label") or "Timer"
                dur_txt = format_hms(tm.get("total_s", 0))
                _notify_user(None, "timer", f"TIMER FINISHED: {lbl}", f"{dur_txt} countdown complete", tm.get("id", ""))
        except Exception:
            pass


def _ensure_scheduler() -> None:
    global _sched_thread
    with _lock:
        if _sched_thread is None or not _sched_thread.is_alive():
            _sched_thread = threading.Thread(target=_scheduler_loop, daemon=True, name="chrono-scheduler")
            _sched_thread.start()


# Start scheduler automatically if persisted enabled alarms already exist
try:
    if any(a.get("enabled", True) for a in _ensure_alarms_loaded()):
        _ensure_scheduler()
except Exception:
    pass


# ── Engine Operations ────────────────────────────────────────────────────────

def add_alarm(hour: int, minute: int, days: list[str], label: str = "") -> dict[str, Any]:
    _ensure_alarms_loaded()
    _ensure_scheduler()
    alarm = {
        "id": uuid.uuid4().hex[:8],
        "hour": int(hour) % 24,
        "minute": int(minute) % 60,
        "days": list(days),
        "label": (label or "").strip() or "Alarm",
        "enabled": True,
        "last_fired": "",
    }
    with _lock:
        _alarms.append(alarm)
        _alarms.sort(key=lambda a: (a["hour"], a["minute"]))
    _save_alarms()
    return alarm


def toggle_alarm(alarm_id: str, enabled: Optional[bool] = None) -> Optional[dict[str, Any]]:
    with _lock:
        for al in _ensure_alarms_loaded():
            if al["id"] == alarm_id or alarm_id.lower() in al.get("label", "").lower():
                al["enabled"] = (not al.get("enabled", True)) if enabled is None else bool(enabled)
                if al["enabled"]:
                    al["last_fired"] = ""
                    _ensure_scheduler()
                _save_alarms()
                return dict(al)
    return None


def delete_alarm(alarm_id: str) -> bool:
    with _lock:
        al_list = _ensure_alarms_loaded()
        before = len(al_list)
        q = (alarm_id or "").strip().lower()
        kept = [a for a in al_list if a["id"] != alarm_id and (not q or q not in a.get("label", "").lower())]
        if len(kept) == before:
            return False
        _alarms[:] = kept
    _save_alarms()
    return True


def dismiss_ringing() -> bool:
    global _ringing
    with _lock:
        was = _ringing is not None
        _ringing = None
        return was


def snooze_ringing(minutes: Optional[int] = None) -> Optional[dict[str, Any]]:
    global _ringing
    mins = minutes or _cfg()["snooze_minutes"]
    with _lock:
        cur = _ringing
        _ringing = None
    target = datetime.now() + timedelta(minutes=mins)
    label = f"{(cur or {}).get('title', 'Alarm')} (Snooze)"
    return add_alarm(target.hour, target.minute, [], label=label)


def stopwatch_elapsed() -> float:
    with _lock:
        acc = float(_stopwatch["accum"])
        if _stopwatch["running"]:
            acc += max(0.0, _time.perf_counter() - float(_stopwatch["started_mono"]))
        return acc


def stopwatch_start() -> None:
    with _lock:
        if not _stopwatch["running"]:
            _stopwatch["started_mono"] = _time.perf_counter()
            _stopwatch["running"] = True


def stopwatch_pause() -> None:
    with _lock:
        if _stopwatch["running"]:
            _stopwatch["accum"] += max(0.0, _time.perf_counter() - float(_stopwatch["started_mono"]))
            _stopwatch["running"] = False


def stopwatch_lap() -> tuple[int, float, float]:
    with _lock:
        total = stopwatch_elapsed()
        split = max(0.0, total - float(_stopwatch["last_lap_total"]))
        _stopwatch["last_lap_total"] = total
        lap_no = len(_stopwatch["laps"]) + 1
        entry = (lap_no, split, total)
        _stopwatch["laps"].insert(0, entry)
        return entry


def stopwatch_reset() -> None:
    with _lock:
        _stopwatch["running"] = False
        _stopwatch["accum"] = 0.0
        _stopwatch["started_mono"] = 0.0
        _stopwatch["laps"] = []
        _stopwatch["last_lap_total"] = 0.0


def timer_start(duration_s: float, label: str = "") -> dict[str, Any]:
    _ensure_scheduler()
    dur = max(1.0, float(duration_s))
    now_mono = _time.perf_counter()
    tm = {
        "id": uuid.uuid4().hex[:8],
        "label": (label or "").strip() or f"{format_hms(dur)} Timer",
        "total_s": dur,
        "remaining_s": dur,
        "end_mono": now_mono + dur,
        "running": True,
    }
    with _lock:
        # Remove finished/stale timers if list grows long
        _timers[:] = [t for t in _timers if t.get("running") or t.get("remaining_s", 0) > 0][:12]
        _timers.insert(0, tm)
    return tm


def timer_remaining(tm: dict[str, Any]) -> float:
    if tm.get("running"):
        return max(0.0, float(tm["end_mono"]) - _time.perf_counter())
    return max(0.0, float(tm.get("remaining_s", 0.0)))


def timer_pause(timer_id: str = "", pause: Optional[bool] = None) -> Optional[dict[str, Any]]:
    with _lock:
        if not _timers:
            return None
        tm = next((t for t in _timers if t["id"] == timer_id), _timers[0])
        is_run = bool(tm.get("running"))
        want_pause = is_run if pause is None else bool(pause)
        if want_pause and is_run:
            tm["remaining_s"] = timer_remaining(tm)
            tm["running"] = False
        elif not want_pause and not is_run and tm.get("remaining_s", 0) > 0:
            tm["end_mono"] = _time.perf_counter() + float(tm["remaining_s"])
            tm["running"] = True
            _ensure_scheduler()
        return dict(tm)


def timer_add_seconds(delta_s: float, timer_id: str = "") -> Optional[dict[str, Any]]:
    with _lock:
        if not _timers:
            return None
        tm = next((t for t in _timers if t["id"] == timer_id), _timers[0])
        rem = timer_remaining(tm) + float(delta_s)
        rem = max(1.0, rem)
        tm["total_s"] = max(float(tm["total_s"]), rem)
        tm["remaining_s"] = rem
        if tm.get("running"):
            tm["end_mono"] = _time.perf_counter() + rem
        return dict(tm)


def timer_cancel(timer_id: str = "") -> bool:
    with _lock:
        if not _timers:
            return False
        if not timer_id:
            _timers.pop(0)
            return True
        before = len(_timers)
        _timers[:] = [t for t in _timers if t["id"] != timer_id]
        return len(_timers) < before


def add_world_clock(location: str) -> list[tuple[str, str]]:
    resolved = resolve_location_zones(location)
    if not resolved:
        return []
    with _lock:
        clocks = _ensure_clocks_loaded()
        existing = {c["tz"] for c in clocks}
        for label, tz in reversed(resolved):
            if tz not in existing:
                clocks.insert(0, {"label": label, "tz": tz})
                existing.add(tz)
        _save_clocks()
    return resolved


def remove_world_clock(tz_or_label: str) -> bool:
    q = (tz_or_label or "").strip().lower()
    if not q:
        return False
    with _lock:
        clocks = _ensure_clocks_loaded()
        before = len(clocks)
        kept = [c for c in clocks if q not in c["tz"].lower() and q not in c["label"].lower()]
        if len(kept) == before:
            return False
        _world_clocks[:] = kept
        _save_clocks()
    return True


# ─────────────────────────────────────────────────────────────────────────────
# Thread-Safe Qt Dispatch & Competing Panel Interlock (NO Auto-Mute!)
# ─────────────────────────────────────────────────────────────────────────────

_qt_calls: set[Any] = set()


def _gui(job: Callable[[], Any], timeout: float = 8.0) -> Any:
    from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal, pyqtSlot
    from PyQt6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        return None
    if app.thread() is QThread.currentThread():
        return job()

    class _Call(QObject):
        fire = pyqtSignal()

        def __init__(self):
            super().__init__()
            self.done = threading.Event()
            self.result = None

        @pyqtSlot()
        def run(self):
            try:
                self.result = job()
            except Exception as exc:
                print(f"[ChronoUI] {type(exc).__name__}: {exc}")
            finally:
                self.done.set()
                _qt_calls.discard(self)

    call = _Call()
    call.moveToThread(app.thread())
    call.fire.connect(call.run, Qt.ConnectionType.QueuedConnection)
    _qt_calls.add(call)
    call.fire.emit()
    if not call.done.wait(timeout):
        return None
    return call.result


def _close_competing_views(player: Any) -> None:
    for mod_name in ("plugins.stream", "plugins.radio"):
        mod = sys.modules.get(mod_name)
        if mod is not None and callable(getattr(mod, "close_panel", None)):
            try:
                mod.close_panel(restore_mic=True)
            except Exception:
                pass
    try:
        lb = sys.modules.get("plugins._live_panels_core")
        if lb is not None and callable(getattr(lb, "close_all", None)):
            lb.close_all()
    except Exception:
        pass
    try:
        pl = sys.modules.get("plugins._planet_live")
        if pl is not None:
            v = pl.current()
            if v is not None and v.isVisible():
                v.close_view()
    except Exception:
        pass
    win = getattr(player, "_win", None) if player is not None else None
    if win is not None:
        def _stop_hud_video():
            try:
                if getattr(win, "_hud_cam_stack", None) and win._hud_cam_stack.currentIndex() != 0:
                    if getattr(win, "_cam_stop", None):
                        win._cam_stop.set()
                    if callable(getattr(win, "_on_video_close", None)):
                        win._on_video_close()
                    win._hud_cam_stack.setCurrentIndex(0)
            except Exception:
                pass
        _gui(_stop_hud_video)


def _hook_stop_video(player: Any) -> None:
    if player is None or getattr(player, "_chrono_stop_hooked", False):
        return
    orig = getattr(player, "stop_video", None)
    if not callable(orig):
        return

    def wrapped_stop(self, *a, **kw):
        try:
            close_panel()
        except Exception:
            pass
        return orig(*a, **kw)

    try:
        player.stop_video = types.MethodType(wrapped_stop, player)
        player._chrono_stop_hooked = True
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# JARVIS Chrono HUD Panel (Qt Main Thread Only)
# ─────────────────────────────────────────────────────────────────────────────

_PANEL: Any = None
_PANEL_HOST: Any = None
_HOST_WATCH: Any = None


def _build_chrono_classes():
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
    from PyQt6.QtWidgets import (
        QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
        QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSizePolicy,
        QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
    )
    from gui.style import hud_font, mono_font
    from gui.theme import C, APP_VERSION

    class _ChronoDialWidget(QWidget):
        """Painted circular HUD dial for Clock / Stopwatch / Timer progress."""

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setMinimumSize(210, 210)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self._top_tag = "CHRONO"
            self._big_text = "00:00:00"
            self._sub_text = ""
            self._frac = 1.0
            self._active = False
            self._ring_color = C.PRI

        def set_dial(self, top_tag: str, big_text: str, sub_text: str,
                     frac: float = 1.0, active: bool = False, alert: bool = False) -> None:
            self._top_tag = top_tag
            self._big_text = big_text
            self._sub_text = sub_text
            self._frac = max(0.0, min(1.0, float(frac)))
            self._active = bool(active)
            self._ring_color = C.RED if alert else C.PRI
            self.update()

        def paintEvent(self, _ev) -> None:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = float(self.width()), float(self.height())
            cx, cy = w * 0.5, h * 0.5
            r = max(78.0, min(w, h) * 0.43)

            col = QColor(self._ring_color)
            dim = QColor(C.PRI_DIM)
            glow = QRadialGradient(cx, cy, r)
            g0 = QColor(col); g0.setAlpha(36 if self._active else 16)
            g1 = QColor(C.BG); g1.setAlpha(0)
            glow.setColorAt(0.0, g0)
            glow.setColorAt(1.0, g1)
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), r, r)

            p.save()
            p.translate(cx, cy)

            # Background track
            p.setPen(QPen(dim, 2.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(0, 0), r * 0.92, r * 0.92)

            # 60 ticks
            for i in range(60):
                ang = math.radians(i * 6.0 - 90.0)
                major = (i % 5 == 0)
                r0 = r * (0.79 if major else 0.84)
                r1 = r * 0.89
                tcol = QColor(col if major else dim)
                tcol.setAlpha(200 if major else 110)
                p.setPen(QPen(tcol, 1.8 if major else 1.0))
                p.drawLine(QPointF(math.cos(ang) * r0, math.sin(ang) * r0),
                           QPointF(math.cos(ang) * r1, math.sin(ang) * r1))

            # Sweeping progress arc
            arc_pen = QPen(col, 4.0)
            p.setPen(arc_pen)
            span = int(self._frac * 360.0 * 16.0)
            p.drawArc(QRectF(-r * 0.92, -r * 0.92, r * 1.84, r * 1.84), 90 * 16, -span)

            p.restore()

            p.setPen(QColor(C.TEXT_MED))
            p.setFont(mono_font(8, QFont.Weight.Bold))
            p.drawText(QRectF(cx - r * 0.8, cy - r * 0.45, r * 1.6, 20),
                       Qt.AlignmentFlag.AlignCenter, self._top_tag[:28])

            p.setPen(QColor(C.WHITE))
            fs = 20 if len(self._big_text) <= 8 else (16 if len(self._big_text) <= 11 else 13)
            p.setFont(mono_font(fs, QFont.Weight.Bold))
            p.drawText(QRectF(cx - r * 0.85, cy - 18, r * 1.7, 36),
                       Qt.AlignmentFlag.AlignCenter, self._big_text)

            p.setPen(QColor(C.TEXT_DIM))
            p.setFont(mono_font(8))
            p.drawText(QRectF(cx - r * 0.8, cy + r * 0.24, r * 1.6, 22),
                       Qt.AlignmentFlag.AlignCenter, self._sub_text[:34])

    class ChronoHudPanel(QWidget):
        """Real-time World Clock, Alarm, Stopwatch & Timer HUD Panel."""

        def __init__(self, player_facade, parent=None):
            super().__init__(parent)
            self._facade = player_facade
            self._dock_host = parent
            self._expanded = False
            self._active_tab = "clock"

            self.setObjectName("JarvisChronoHud")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setStyleSheet(
                f"QWidget#JarvisChronoHud {{ background: {C.BG}; border: 1px solid {C.BORDER}; }}"
            )

            root = QVBoxLayout(self)
            root.setContentsMargins(10, 8, 10, 8)
            root.setSpacing(6)

            # ── Header Bar ───────────────────────────────────────────────────
            hdr = QHBoxLayout()
            self._hdr_lbl = QLabel(f"⏱  CHRONO  //  {APP_VERSION}")
            self._hdr_lbl.setFont(hud_font(9, QFont.Weight.Bold))
            self._hdr_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
            hdr.addWidget(self._hdr_lbl)

            self._local_hdr_lbl = QLabel("")
            self._local_hdr_lbl.setFont(mono_font(8, QFont.Weight.Bold))
            self._local_hdr_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            hdr.addWidget(self._local_hdr_lbl)
            hdr.addStretch()

            def _hbtn(txt: str) -> QPushButton:
                b = QPushButton(txt)
                b.setFont(mono_font(8, QFont.Weight.Bold))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QPushButton {{ color: {C.TEXT_MED}; background: transparent; border: none; padding: 3px 8px; }}"
                    f"QPushButton:hover {{ color: {C.PRI}; }}"
                )
                return b

            self._expand_btn = _hbtn("⛶  EXPAND")
            self._expand_btn.clicked.connect(self.toggle_expand)
            hdr.addWidget(self._expand_btn)

            close_btn = _hbtn("✕  CLOSE")
            close_btn.clicked.connect(self.close_panel)
            hdr.addWidget(close_btn)
            root.addLayout(hdr)

            # ── Ringing Alert Banner (shown only while alarm/timer fires) ────
            self._ring_bar = QFrame()
            self._ring_bar.setStyleSheet(
                f"background: {C.PANEL2}; border: 1px solid {C.RED}; padding: 4px;"
            )
            rb_lay = QHBoxLayout(self._ring_bar)
            rb_lay.setContentsMargins(8, 4, 8, 4)
            self._ring_lbl = QLabel("ALARM RINGING")
            self._ring_lbl.setFont(hud_font(9, QFont.Weight.Bold))
            self._ring_lbl.setStyleSheet(f"color: {C.RED}; border: none;")
            rb_lay.addWidget(self._ring_lbl, stretch=1)

            self._snooze_btn = QPushButton("SNOOZE")
            self._snooze_btn.setFont(mono_font(8, QFont.Weight.Bold))
            self._snooze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._snooze_btn.setStyleSheet(
                f"QPushButton {{ color: {C.AMB}; background: transparent; border: 1px solid {C.AMB}; padding: 2px 10px; }}"
            )
            self._snooze_btn.clicked.connect(self._on_snooze)
            rb_lay.addWidget(self._snooze_btn)

            dismiss_btn = QPushButton("DISMISS")
            dismiss_btn.setFont(mono_font(8, QFont.Weight.Bold))
            dismiss_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            dismiss_btn.setStyleSheet(
                f"QPushButton {{ color: {C.WHITE}; background: {C.RED}; border: none; padding: 3px 10px; }}"
            )
            dismiss_btn.clicked.connect(self._on_dismiss)
            rb_lay.addWidget(dismiss_btn)
            self._ring_bar.setVisible(False)
            root.addWidget(self._ring_bar)

            # ── Mode Tabs Bar ────────────────────────────────────────────────
            tab_row = QHBoxLayout()
            tab_row.setSpacing(6)
            self._tab_btns: dict[str, QPushButton] = {}
            for tid, label in (
                ("clock", "CLOCK"),
                ("alarm", "ALARM"),
                ("stopwatch", "STOPWATCH"),
                ("timer", "TIMER"),
            ):
                tb = QPushButton(label)
                tb.setFont(mono_font(8, QFont.Weight.Bold))
                tb.setCursor(Qt.CursorShape.PointingHandCursor)
                tb.clicked.connect(lambda _=False, k=tid: self.select_tab(k))
                self._tab_btns[tid] = tb
                tab_row.addWidget(tb)
            tab_row.addStretch()
            root.addLayout(tab_row)

            # ── Mode Pages Stack ─────────────────────────────────────────────
            self._pages = QStackedWidget()
            self._pages.addWidget(self._build_clock_page())
            self._pages.addWidget(self._build_alarm_page())
            self._pages.addWidget(self._build_stopwatch_page())
            self._pages.addWidget(self._build_timer_page())
            root.addWidget(self._pages, stretch=1)

            self._tick_timer = QTimer(self)
            self._tick_timer.setInterval(100)
            self._tick_timer.timeout.connect(self._on_tick)

            self._style_tabs()
            self.refresh_all()

        # ── Tab Pages Construction ───────────────────────────────────────────
        def _build_clock_page(self) -> QWidget:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 4, 0, 0)
            lay.setSpacing(8)

            # Top Spotlight Card (Local Dial + Spotlight Country/City Zones)
            top_row = QHBoxLayout()
            top_row.setSpacing(8)

            self._clock_dial = _ChronoDialWidget()
            top_row.addWidget(self._clock_dial, stretch=1)

            self._spot_card = QFrame()
            self._spot_card.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER};")
            sc_l = QVBoxLayout(self._spot_card)
            sc_l.setContentsMargins(10, 8, 10, 8)
            sc_l.setSpacing(4)
            self._spot_hdr = QLabel("WORLD SPOTLIGHT")
            self._spot_hdr.setFont(mono_font(8, QFont.Weight.Bold))
            self._spot_hdr.setStyleSheet(f"color: {C.PRI}; border: none;")
            sc_l.addWidget(self._spot_hdr)
            self._spot_body = QLabel("Ask e.g. 'time in USA' or add any city below.")
            self._spot_body.setFont(mono_font(10))
            self._spot_body.setWordWrap(True)
            self._spot_body.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self._spot_body.setStyleSheet(f"color: {C.WHITE}; border: none;")
            sc_l.addWidget(self._spot_body, stretch=1)
            top_row.addWidget(self._spot_card, stretch=1)
            lay.addLayout(top_row, stretch=2)

            # Add City / Country Row
            add_row = QHBoxLayout()
            self._city_input = QLineEdit()
            self._city_input.setPlaceholderText("Show / pin country or city (e.g. USA, India, Tokyo, London, PST)...")
            self._city_input.setFont(mono_font(9))
            self._city_input.setFixedHeight(28)
            self._city_input.setStyleSheet(
                f"QLineEdit {{ background: {C.DARK}; color: {C.TEXT}; border: 1px solid {C.BORDER}; padding: 2px 8px; }}"
                f"QLineEdit:focus {{ border-color: {C.PRI}; }}"
            )
            self._city_input.returnPressed.connect(self._on_add_city)
            add_row.addWidget(self._city_input, stretch=1)

            add_btn = QPushButton("+  PIN CLOCK")
            add_btn.setFont(mono_font(8, QFont.Weight.Bold))
            add_btn.setFixedHeight(28)
            add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            add_btn.setStyleSheet(
                f"QPushButton {{ color: {C.PRI}; background: {C.PANEL2}; border: 1px solid {C.PRI_DIM}; padding: 0 10px; }}"
                f"QPushButton:hover {{ border-color: {C.PRI}; background: {C.PRI_GHO}; }}"
            )
            add_btn.clicked.connect(self._on_add_city)
            add_row.addWidget(add_btn)
            lay.addLayout(add_row)

            # Pinned World Clocks List
            self._world_list = QListWidget()
            self._world_list.setFont(mono_font(9))
            self._world_list.setStyleSheet(
                f"QListWidget {{ background: {C.PANEL}; color: {C.TEXT}; border: 1px solid {C.BORDER}; outline: none; }}"
                f"QListWidget::item {{ padding: 5px 8px; border-bottom: 1px solid {C.BG}; }}"
                f"QListWidget::item:selected {{ background: {C.PRI_GHO}; color: {C.PRI}; }}"
            )
            self._world_list.itemDoubleClicked.connect(self._on_world_item_remove)
            lay.addWidget(self._world_list, stretch=2)

            hint = QLabel("Tip: double-click a pinned clock to remove it.")
            hint.setFont(mono_font(7))
            hint.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(hint)
            return w

        def _build_alarm_page(self) -> QWidget:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 4, 0, 0)
            lay.setSpacing(8)

            creator = QFrame()
            creator.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER};")
            cl = QVBoxLayout(creator)
            cl.setContentsMargins(8, 8, 8, 8)
            cl.setSpacing(6)

            r1 = QHBoxLayout()
            self._al_hour = QSpinBox()
            self._al_hour.setRange(1, 12)
            self._al_hour.setValue(4)
            self._al_min = QSpinBox()
            self._al_min.setRange(0, 59)
            self._al_min.setValue(0)
            self._al_min.setPrefix(":")
            self._al_ap = QComboBox()
            self._al_ap.addItems(["AM", "PM"])
            self._al_ap.setCurrentText("PM")
            self._al_label = QLineEdit()
            self._al_label.setPlaceholderText("Alarm label (optional)")

            for wdg in (self._al_hour, self._al_min, self._al_ap, self._al_label):
                wdg.setFont(mono_font(9))
                wdg.setStyleSheet(f"background: {C.DARK}; color: {C.TEXT}; border: 1px solid {C.BORDER}; padding: 2px 6px;")

            r1.addWidget(self._al_hour)
            r1.addWidget(self._al_min)
            r1.addWidget(self._al_ap)
            r1.addWidget(self._al_label, stretch=1)

            add_al = QPushButton("+  SET ALARM")
            add_al.setFont(mono_font(8, QFont.Weight.Bold))
            add_al.setCursor(Qt.CursorShape.PointingHandCursor)
            add_al.setStyleSheet(
                f"QPushButton {{ color: {C.PRI}; background: {C.PANEL2}; border: 1px solid {C.PRI_DIM}; padding: 4px 10px; }}"
                f"QPushButton:hover {{ border-color: {C.PRI}; background: {C.PRI_GHO}; }}"
            )
            add_al.clicked.connect(self._on_add_alarm_clicked)
            r1.addWidget(add_al)
            cl.addLayout(r1)

            r2 = QHBoxLayout()
            r2.setSpacing(4)
            self._day_btns: dict[str, QPushButton] = {}
            for code in _DAY_ORDER:
                db = QPushButton(_DAY_LABELS[code].upper())
                db.setCheckable(True)
                db.setFont(mono_font(7, QFont.Weight.Bold))
                db.setFixedHeight(22)
                db.setCursor(Qt.CursorShape.PointingHandCursor)
                db.toggled.connect(lambda _=False, b=db: self._style_day_btn(b))
                self._style_day_btn(db)
                self._day_btns[code] = db
                r2.addWidget(db)
            cl.addLayout(r2)
            lay.addWidget(creator)

            self._alarm_list = QListWidget()
            self._alarm_list.setFont(mono_font(9))
            self._alarm_list.setStyleSheet(
                f"QListWidget {{ background: {C.PANEL}; color: {C.TEXT}; border: 1px solid {C.BORDER}; outline: none; }}"
                f"QListWidget::item {{ padding: 6px 8px; border-bottom: 1px solid {C.BG}; }}"
                f"QListWidget::item:selected {{ background: {C.PRI_GHO}; color: {C.PRI}; }}"
            )
            lay.addWidget(self._alarm_list, stretch=1)

            btn_row = QHBoxLayout()
            tog_btn = QPushButton("TOGGLE ON / OFF")
            tog_btn.setFont(mono_font(8, QFont.Weight.Bold))
            tog_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            tog_btn.setStyleSheet(
                f"QPushButton {{ color: {C.TEXT_MED}; background: {C.PANEL2}; border: 1px solid {C.BORDER}; padding: 4px 10px; }}"
                f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}"
            )
            tog_btn.clicked.connect(self._on_toggle_selected_alarm)
            btn_row.addWidget(tog_btn)

            del_btn = QPushButton("DELETE ALARM")
            del_btn.setFont(mono_font(8, QFont.Weight.Bold))
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(
                f"QPushButton {{ color: {C.RED}; background: {C.PANEL2}; border: 1px solid {C.BORDER}; padding: 4px 10px; }}"
                f"QPushButton:hover {{ border-color: {C.RED}; }}"
            )
            del_btn.clicked.connect(self._on_delete_selected_alarm)
            btn_row.addWidget(del_btn)
            btn_row.addStretch()
            lay.addLayout(btn_row)
            return w

        def _build_stopwatch_page(self) -> QWidget:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 4, 0, 0)
            lay.setSpacing(8)

            self._sw_dial = _ChronoDialWidget()
            lay.addWidget(self._sw_dial, stretch=3)

            ctrl = QHBoxLayout()
            ctrl.setSpacing(8)

            def _btn(txt: str) -> QPushButton:
                b = QPushButton(txt)
                b.setFont(mono_font(8, QFont.Weight.Bold))
                b.setFixedHeight(28)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QPushButton {{ color: {C.PRI}; background: {C.PANEL2}; border: 1px solid {C.PRI_DIM}; padding: 0 12px; }}"
                    f"QPushButton:hover {{ border-color: {C.PRI}; background: {C.PRI_GHO}; }}"
                )
                return b

            self._sw_start_btn = _btn("▶  START")
            self._sw_start_btn.clicked.connect(self._on_sw_toggle)
            ctrl.addWidget(self._sw_start_btn)

            lap_btn = _btn("⚑  LAP")
            lap_btn.clicked.connect(self._on_sw_lap)
            ctrl.addWidget(lap_btn)

            rst_btn = _btn("↺  RESET")
            rst_btn.clicked.connect(self._on_sw_reset)
            ctrl.addWidget(rst_btn)
            lay.addLayout(ctrl)

            self._lap_list = QListWidget()
            self._lap_list.setFont(mono_font(9))
            self._lap_list.setStyleSheet(
                f"QListWidget {{ background: {C.PANEL}; color: {C.TEXT_MED}; border: 1px solid {C.BORDER}; outline: none; }}"
                f"QListWidget::item {{ padding: 4px 8px; border-bottom: 1px solid {C.BG}; }}"
            )
            lay.addWidget(self._lap_list, stretch=2)
            return w

        def _build_timer_page(self) -> QWidget:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 4, 0, 0)
            lay.setSpacing(6)

            self._tm_dial = _ChronoDialWidget()
            lay.addWidget(self._tm_dial, stretch=3)

            presets = QHBoxLayout()
            presets.setSpacing(4)
            for label, sec in (("+10s", 10), ("+30s", 30), ("+1m", 60), ("+5m", 300), ("+10m", 600), ("+15m", 900)):
                pb = QPushButton(label)
                pb.setFont(mono_font(8, QFont.Weight.Bold))
                pb.setFixedHeight(24)
                pb.setCursor(Qt.CursorShape.PointingHandCursor)
                pb.setStyleSheet(
                    f"QPushButton {{ color: {C.TEXT_MED}; background: {C.PANEL}; border: 1px solid {C.BORDER}; padding: 0 8px; }}"
                    f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}"
                )
                pb.clicked.connect(lambda _=False, s=sec: self._start_quick_timer(s))
                presets.addWidget(pb)
            lay.addLayout(presets)

            custom_row = QHBoxLayout()
            self._tm_input = QLineEdit()
            self._tm_input.setPlaceholderText("Duration (e.g. '10 seconds', '5m', '01:30')...")
            self._tm_input.setFont(mono_font(9))
            self._tm_input.setFixedHeight(28)
            self._tm_input.setStyleSheet(
                f"QLineEdit {{ background: {C.DARK}; color: {C.TEXT}; border: 1px solid {C.BORDER}; padding: 2px 8px; }}"
            )
            self._tm_input.returnPressed.connect(self._on_start_custom_timer)
            custom_row.addWidget(self._tm_input, stretch=1)

            start_t = QPushButton("▶  SET TIMER")
            start_t.setFont(mono_font(8, QFont.Weight.Bold))
            start_t.setFixedHeight(28)
            start_t.setCursor(Qt.CursorShape.PointingHandCursor)
            start_t.setStyleSheet(
                f"QPushButton {{ color: {C.PRI}; background: {C.PANEL2}; border: 1px solid {C.PRI_DIM}; padding: 0 10px; }}"
            )
            start_t.clicked.connect(self._on_start_custom_timer)
            custom_row.addWidget(start_t)
            lay.addLayout(custom_row)

            tctrl = QHBoxLayout()
            self._tm_pause_btn = QPushButton("⏸  PAUSE / RESUME")
            self._tm_pause_btn.setFont(mono_font(8, QFont.Weight.Bold))
            self._tm_pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._tm_pause_btn.setStyleSheet(
                f"QPushButton {{ color: {C.TEXT_MED}; background: {C.PANEL2}; border: 1px solid {C.BORDER}; padding: 4px 10px; }}"
            )
            self._tm_pause_btn.clicked.connect(self._on_tm_pause)
            tctrl.addWidget(self._tm_pause_btn)

            plus1 = QPushButton("+1 MIN")
            plus1.setFont(mono_font(8, QFont.Weight.Bold))
            plus1.setCursor(Qt.CursorShape.PointingHandCursor)
            plus1.setStyleSheet(
                f"QPushButton {{ color: {C.TEXT_MED}; background: {C.PANEL2}; border: 1px solid {C.BORDER}; padding: 4px 10px; }}"
            )
            plus1.clicked.connect(self._on_tm_plus1)
            tctrl.addWidget(plus1)

            cancel_t = QPushButton("✕  CANCEL")
            cancel_t.setFont(mono_font(8, QFont.Weight.Bold))
            cancel_t.setCursor(Qt.CursorShape.PointingHandCursor)
            cancel_t.setStyleSheet(
                f"QPushButton {{ color: {C.RED}; background: {C.PANEL2}; border: 1px solid {C.BORDER}; padding: 4px 10px; }}"
            )
            cancel_t.clicked.connect(self._on_tm_cancel)
            tctrl.addWidget(cancel_t)
            lay.addLayout(tctrl)

            self._timer_list = QListWidget()
            self._timer_list.setFont(mono_font(8))
            self._timer_list.setMaximumHeight(95)
            self._timer_list.setStyleSheet(
                f"QListWidget {{ background: {C.PANEL}; color: {C.TEXT_MED}; border: 1px solid {C.BORDER}; outline: none; }}"
            )
            lay.addWidget(self._timer_list)
            return w

        # ── Helpers & Geometry ───────────────────────────────────────────────
        def _style_day_btn(self, btn: QPushButton) -> None:
            on = btn.isChecked()
            if on:
                btn.setStyleSheet(
                    f"QPushButton {{ color: {C.PRI}; background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ color: {C.TEXT_DIM}; background: {C.DARK}; border: 1px solid {C.BORDER}; }}"
                )

        def _style_tabs(self) -> None:
            order = ("clock", "alarm", "stopwatch", "timer")
            self._pages.setCurrentIndex(order.index(self._active_tab))
            for tid, btn in self._tab_btns.items():
                active = tid == self._active_tab
                if active:
                    btn.setStyleSheet(
                        f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; "
                        f"border-bottom: 2px solid {C.PRI}; padding: 4px 10px; }}"
                    )
                else:
                    btn.setStyleSheet(
                        f"QPushButton {{ color: {C.TEXT_DIM}; background: transparent; border: none; "
                        f"border-bottom: 2px solid transparent; padding: 4px 10px; }}"
                        f"QPushButton:hover {{ color: {C.TEXT}; }}"
                    )

        def select_tab(self, tab_id: str) -> None:
            if tab_id not in self._tab_btns:
                tab_id = "clock"
            self._active_tab = tab_id
            self._style_tabs()
            self._on_tick()

        def toggle_expand(self) -> None:
            self.set_expanded(not self._expanded)

        def set_expanded(self, expanded: bool) -> None:
            win = getattr(self._facade, "_win", None) if self._facade else None
            central = win.centralWidget() if win and hasattr(win, "centralWidget") else None
            host = self._dock_host
            expanded = bool(expanded) and central is not None
            self._expanded = expanded
            if expanded and central is not None:
                self.setParent(central)
                self.setGeometry(central.rect())
                self.show()
                self.raise_()
                self._expand_btn.setText("🗗  COLLAPSE")
            elif host is not None:
                self.setParent(host)
                self.setGeometry(host.rect())
                self.show()
                self.raise_()
                self._expand_btn.setText("⛶  EXPAND")

        def sync_host_geometry(self) -> None:
            if self._expanded:
                win = getattr(self._facade, "_win", None) if self._facade else None
                central = win.centralWidget() if win and hasattr(win, "centralWidget") else None
                if central is not None:
                    self.setGeometry(central.rect())
                    self.raise_()
            elif self._dock_host is not None:
                self.setGeometry(self._dock_host.rect())
                self.raise_()

        def show_panel(self) -> None:
            self.sync_host_geometry()
            self.show()
            self.raise_()
            if not self._tick_timer.isActive():
                self._tick_timer.start()
            self.refresh_all()
            self._on_tick()

        def close_panel(self) -> None:
            self._tick_timer.stop()
            self._expanded = False
            self._expand_btn.setText("⛶  EXPAND")
            self.hide()

        # ── Interactive Handlers ─────────────────────────────────────────────
        def _on_snooze(self) -> None:
            snooze_ringing()
            self.refresh_all()

        def _on_dismiss(self) -> None:
            dismiss_ringing()
            self.refresh_all()

        def _on_add_city(self) -> None:
            global _spotlight_title, _spotlight_zones
            txt = self._city_input.text().strip()
            if not txt:
                return
            zones = add_world_clock(txt)
            if zones:
                _spotlight_title = txt.upper()
                _spotlight_zones = zones
                self._city_input.clear()
                self.refresh_all()
                self._on_tick()

        def _on_world_item_remove(self, item: QListWidgetItem) -> None:
            tz = item.data(Qt.ItemDataRole.UserRole)
            if tz and remove_world_clock(str(tz)):
                self.refresh_all()

        def _on_add_alarm_clicked(self) -> None:
            h12 = int(self._al_hour.value())
            mn = int(self._al_min.value())
            ap = self._al_ap.currentText().upper()
            hr = (0 if h12 == 12 else h12) if ap == "AM" else (12 if h12 == 12 else h12 + 12)
            days = [c for c, b in self._day_btns.items() if b.isChecked()]
            lbl = self._al_label.text().strip() or "Alarm"
            add_alarm(hr, mn, days, lbl)
            self._al_label.clear()
            self.refresh_all()

        def _on_toggle_selected_alarm(self) -> None:
            item = self._alarm_list.currentItem()
            if not item:
                return
            aid = item.data(Qt.ItemDataRole.UserRole)
            if aid:
                toggle_alarm(str(aid))
                self.refresh_all()

        def _on_delete_selected_alarm(self) -> None:
            item = self._alarm_list.currentItem()
            if not item:
                return
            aid = item.data(Qt.ItemDataRole.UserRole)
            if aid:
                delete_alarm(str(aid))
                self.refresh_all()

        def _on_sw_toggle(self) -> None:
            with _lock:
                run_now = _stopwatch["running"]
            if run_now:
                stopwatch_pause()
            else:
                stopwatch_start()
            self.refresh_all()

        def _on_sw_lap(self) -> None:
            stopwatch_lap()
            self.refresh_all()

        def _on_sw_reset(self) -> None:
            stopwatch_reset()
            self.refresh_all()

        def _start_quick_timer(self, sec: int) -> None:
            timer_start(float(sec), f"{format_hms(sec)} Timer")
            self.refresh_all()

        def _on_start_custom_timer(self) -> None:
            sec = parse_duration_seconds(self._tm_input.text())
            if sec > 0:
                timer_start(sec)
                self._tm_input.clear()
                self.refresh_all()

        def _on_tm_pause(self) -> None:
            timer_pause()
            self.refresh_all()

        def _on_tm_plus1(self) -> None:
            timer_add_seconds(60.0)
            self.refresh_all()

        def _on_tm_cancel(self) -> None:
            timer_cancel()
            self.refresh_all()

        # ── Refresh & Real-Time Tick ─────────────────────────────────────────
        def refresh_all(self) -> None:
            conf = _cfg()
            with _lock:
                r = dict(_ringing) if _ringing else None
                alarms_copy = [dict(a) for a in _ensure_alarms_loaded()]
                laps_copy = list(_stopwatch["laps"])
                sw_running = bool(_stopwatch["running"])
                timers_copy = [dict(t) for t in _timers]

            if r:
                self._ring_lbl.setText(f"🔔  {r['title']}  —  {r['subtitle']}")
                self._snooze_btn.setVisible(r["kind"] == "alarm")
                self._ring_bar.setVisible(True)
            else:
                self._ring_bar.setVisible(False)

            self._alarm_list.clear()
            for al in alarms_copy:
                t_str = format_alarm_time(al["hour"], al["minute"], conf["use_24h"])
                days = al.get("days") or []
                d_str = "DAILY" if len(days) == 7 else (", ".join(_DAY_LABELS[d].upper() for d in days) if days else "ONCE")
                st = "ON " if al.get("enabled", True) else "OFF"
                item = QListWidgetItem(f"[{st}]  {t_str}   •   {d_str}   —   {al.get('label', 'Alarm')}")
                item.setData(Qt.ItemDataRole.UserRole, al["id"])
                self._alarm_list.addItem(item)

            self._sw_start_btn.setText("⏸  PAUSE" if sw_running else "▶  START")
            self._lap_list.clear()
            for lap_no, split_s, tot_s in laps_copy:
                self._lap_list.addItem(
                    f"LAP {lap_no:02d}    +{format_hms(split_s, centis=True)}    TOTAL {format_hms(tot_s, centis=True)}"
                )

            self._timer_list.clear()
            for tm in timers_copy:
                rem = timer_remaining(tm)
                st = "RUNNING" if tm.get("running") else ("DONE" if rem <= 0 else "PAUSED")
                self._timer_list.addItem(f"[{st}]  {tm['label']}  —  {format_hms(rem)} / {format_hms(tm['total_s'])}")

        def _on_tick(self) -> None:
            conf = _cfg()
            now_dt = datetime.now()
            local_t = now_dt.strftime("%H:%M:%S" if conf["use_24h"] else "%I:%M:%S %p")
            local_d = now_dt.strftime("%a, %b %d %Y")
            self._local_hdr_lbl.setText(f"{local_t}  •  {local_d}")

            with _lock:
                r = dict(_ringing) if _ringing else None
                sw_run = bool(_stopwatch["running"])
                timers_copy = [dict(t) for t in _timers]
                clocks_copy = list(_ensure_clocks_loaded())
                sp_title = _spotlight_title
                sp_zones = list(_spotlight_zones)

            if self._active_tab == "clock":
                sec_frac = (now_dt.second + now_dt.microsecond / 1_000_000.0) / 60.0
                self._clock_dial.set_dial("LOCAL TIME", local_t, local_d, frac=sec_frac, active=True, alert=bool(r))
                if sp_zones:
                    self._spot_hdr.setText(f"WORLD SPOTLIGHT  •  {sp_title or sp_zones[0][0].upper()}")
                    lines = []
                    for lbl, tz_id in sp_zones:
                        info = _qtimezone_now(tz_id)
                        if info:
                            lines.append(f"{lbl:<18s}  {info['time']}  ({info['abbr']} {info['utc']})\n    {info['date']}")
                    self._spot_body.setText("\n\n".join(lines) if lines else "Timezone unavailable.")
                else:
                    self._spot_hdr.setText("WORLD SPOTLIGHT")
                    self._spot_body.setText("Ask JARVIS e.g. 'Show me the time in USA'\nor pin any city/country below.")

                # Update pinned clocks live without losing current selection
                cur_row = self._world_list.currentRow()
                self._world_list.blockSignals(True)
                self._world_list.clear()
                for c in clocks_copy:
                    info = _qtimezone_now(c["tz"])
                    if info:
                        it = QListWidgetItem(f"{c['label']:<20s}  {info['time']}   •   {info['date']}   ({info['abbr']})")
                        it.setData(Qt.ItemDataRole.UserRole, c["tz"])
                        self._world_list.addItem(it)
                if 0 <= cur_row < self._world_list.count():
                    self._world_list.setCurrentRow(cur_row)
                self._world_list.blockSignals(False)

            elif self._active_tab == "stopwatch":
                el = stopwatch_elapsed()
                frac = (el % 60.0) / 60.0
                self._sw_dial.set_dial(
                    "STOPWATCH", format_hms(el, centis=True),
                    "RUNNING" if sw_run else ("PAUSED" if el > 0 else "READY"),
                    frac=frac, active=sw_run, alert=False,
                )

            elif self._active_tab == "timer":
                if timers_copy:
                    tm = timers_copy[0]
                    rem = timer_remaining(tm)
                    tot = max(1.0, float(tm.get("total_s", 1.0)))
                    self._tm_dial.set_dial(
                        tm.get("label", "TIMER").upper(),
                        format_hms(rem),
                        "RUNNING" if tm.get("running") else ("TIME UP!" if rem <= 0 else "PAUSED"),
                        frac=rem / tot,
                        active=bool(tm.get("running")),
                        alert=(rem <= 0 and bool(r)),
                    )
                    # Refresh list remaining seconds cleanly
                    for idx, t_obj in enumerate(timers_copy):
                        if idx < self._timer_list.count():
                            rem_i = timer_remaining(t_obj)
                            st_i = "RUNNING" if t_obj.get("running") else ("DONE" if rem_i <= 0 else "PAUSED")
                            self._timer_list.item(idx).setText(
                                f"[{st_i}]  {t_obj['label']}  —  {format_hms(rem_i)} / {format_hms(t_obj['total_s'])}"
                            )
                else:
                    self._tm_dial.set_dial("TIMER", "00:00", "Set duration below", frac=0.0, active=False, alert=False)

    class _HostWatch(QObject):
        def __init__(self, panel: ChronoHudPanel, host: QWidget):
            super().__init__(host)
            self.panel = panel
            self.host = host

        def eventFilter(self, obj, ev) -> bool:
            try:
                if ev.type() == QEvent.Type.Resize and not sip.isdeleted(self.panel) and self.panel.isVisible():
                    self.panel.sync_host_geometry()
            except Exception:
                pass
            return False

        def on_page_changed(self, *_a) -> None:
            try:
                if not sip.isdeleted(self.panel) and self.panel.isVisible() and not self.panel._expanded:
                    self.panel.close_panel()
            except Exception:
                pass

    return ChronoHudPanel, _HostWatch


def _ensure_panel(player: Any):
    global _PANEL, _PANEL_HOST, _HOST_WATCH
    from PyQt6 import sip
    from PyQt6.QtWidgets import QWidget

    win = getattr(player, "_win", None) if player is not None else None
    host = getattr(win, "_hud_cam_stack", None) if win is not None else None
    if not (isinstance(host, QWidget) and not sip.isdeleted(host)):
        return None

    PanelCls, WatchCls = _build_chrono_classes()
    if _PANEL is not None and sip.isdeleted(_PANEL):
        _PANEL = None
    if _PANEL is None or _PANEL_HOST is not host:
        _PANEL = PanelCls(player, host)
        _PANEL_HOST = host
        _HOST_WATCH = WatchCls(_PANEL, host)
        host.installEventFilter(_HOST_WATCH)
        if hasattr(host, "currentChanged"):
            host.currentChanged.connect(_HOST_WATCH.on_page_changed)
    else:
        _PANEL._facade = player
        _PANEL._dock_host = host
    return _PANEL


def _refresh_hud_if_open() -> None:
    if _PANEL is None:
        return
    try:
        from PyQt6 import sip
        if not sip.isdeleted(_PANEL):
            _PANEL.refresh_all()
            if _ringing and getattr(_PANEL, "_dock_host", None) is not None and _PANEL.isHidden():
                _PANEL.show_panel()
    except Exception:
        pass


def close_panel() -> None:
    if _PANEL is None:
        return

    def job():
        from PyQt6 import sip
        if _PANEL is not None and not sip.isdeleted(_PANEL) and not _PANEL.isHidden():
            _PANEL.close_panel()

    _gui(job)


# ─────────────────────────────────────────────────────────────────────────────
# Tool Entry Point
# ─────────────────────────────────────────────────────────────────────────────

def run(parameters: dict, player=None, session_memory=None) -> str:
    global _last_player, _spotlight_title, _spotlight_zones
    if player is not None:
        _last_player = player

    p = dict(parameters or {})
    action = str(p.get("action") or "").strip().lower()
    mode = str(p.get("mode") or "").strip().lower()
    location = str(p.get("location") or "").strip()
    time_str = str(p.get("time_str") or "").strip()
    label = str(p.get("label") or "").strip()
    days_raw = p.get("days")
    dur_s = parse_duration_seconds(p.get("duration_seconds") if p.get("duration_seconds") is not None else p.get("duration"))

    # Infer action naturally if omitted
    if not action:
        if location:
            action = "show_time"
        elif time_str:
            action = "set_alarm"
        elif dur_s > 0:
            action = "start_timer"
        elif mode == "stopwatch":
            action = "start_stopwatch"
        else:
            action = "open"

    try:
        if action in ("close", "hide", "exit"):
            close_panel()
            return "Closed the clock panel."

        target_tab = mode if mode in ("clock", "alarm", "stopwatch", "timer") else "clock"
        reply = ""

        # ---- WORLD CLOCK ----
        if action in ("show_time", "add_clock"):
            target_tab = "clock"
            if location:
                zones = add_world_clock(location) if action == "add_clock" else resolve_location_zones(location)
                if not zones:
                    return f"I couldn't find a timezone matching '{location}'."
                with _lock:
                    _spotlight_title = location.upper()
                    _spotlight_zones = zones
                parts = []
                for lbl, tz_id in zones:
                    info = _qtimezone_now(tz_id)
                    if info:
                        parts.append(f"{lbl}: {info['time']} ({info['date']})")
                reply = f"Live time in {location}: " + "; ".join(parts) + "."
            else:
                now_dt = datetime.now()
                reply = f"It is {now_dt.strftime('%H:%M:%S' if _cfg()['use_24h'] else '%I:%M:%S %p')} on {now_dt.strftime('%A, %B %d')}."

        elif action == "remove_clock":
            target_tab = "clock"
            ok = remove_world_clock(location or label)
            reply = f"Removed {location or label} from world clocks." if ok else "Couldn't find that world clock."

        # ---- ALARM ----
        elif action == "set_alarm":
            target_tab = "alarm"
            parsed = parse_alarm_time(time_str)
            if not parsed:
                return "What time should I set the alarm for? For example, 4:00 PM."
            hr, mn = parsed
            days = parse_alarm_days(days_raw)
            al = add_alarm(hr, mn, days, label=label)
            t_fmt = format_alarm_time(hr, mn, _cfg()["use_24h"])
            d_txt = "every " + ", ".join(_DAY_LABELS[d] for d in days) if days else "once"
            reply = f"Alarm set for {t_fmt} ({d_txt})" + (f" — {al['label']}." if label else ".")

        elif action == "list_alarms":
            target_tab = "alarm"
            als = _ensure_alarms_loaded()
            if not als:
                reply = "You have no alarms set."
            else:
                items = []
                for a in als:
                    t_fmt = format_alarm_time(a["hour"], a["minute"], _cfg()["use_24h"])
                    st = "on" if a.get("enabled", True) else "off"
                    d_txt = ",".join(_DAY_LABELS[d] for d in (a.get("days") or [])) or "once"
                    items.append(f"{t_fmt} ({d_txt}, {st})")
                reply = "Alarms: " + "; ".join(items) + "."

        elif action == "toggle_alarm":
            target_tab = "alarm"
            res = toggle_alarm(str(p.get("alarm_id") or label or ""))
            reply = f"Turned alarm {'on' if res['enabled'] else 'off'}." if res else "Couldn't find that alarm."

        elif action == "delete_alarm":
            target_tab = "alarm"
            ok = delete_alarm(str(p.get("alarm_id") or label or ""))
            reply = "Deleted the alarm." if ok else "Couldn't find that alarm."

        elif action == "snooze":
            target_tab = "alarm"
            al = snooze_ringing()
            t_fmt = format_alarm_time(al["hour"], al["minute"], _cfg()["use_24h"])
            reply = f"Snoozed until {t_fmt}."

        elif action == "dismiss":
            target_tab = "alarm"
            ok = dismiss_ringing()
            reply = "Dismissed." if ok else "No alarm is ringing right now."

        # ---- STOPWATCH ----
        elif action == "start_stopwatch":
            target_tab = "stopwatch"
            stopwatch_start()
            reply = "Stopwatch started."

        elif action in ("pause_stopwatch", "stop_stopwatch"):
            target_tab = "stopwatch"
            stopwatch_pause()
            reply = f"Stopwatch paused at {format_hms(stopwatch_elapsed(), centis=True)}."

        elif action == "resume_stopwatch":
            target_tab = "stopwatch"
            stopwatch_start()
            reply = f"Stopwatch resumed from {format_hms(stopwatch_elapsed(), centis=True)}."

        elif action == "lap":
            target_tab = "stopwatch"
            n, split_s, tot_s = stopwatch_lap()
            reply = f"Lap {n}: {format_hms(split_s, centis=True)} (total {format_hms(tot_s, centis=True)})."

        elif action == "reset_stopwatch":
            target_tab = "stopwatch"
            stopwatch_reset()
            reply = "Stopwatch reset."

        # ---- TIMER ----
        elif action == "start_timer":
            target_tab = "timer"
            if dur_s <= 0:
                return "How long should the timer be? For example, 10 seconds or 5 minutes."
            tm = timer_start(dur_s, label=label)
            reply = f"Started a {format_hms(tm['total_s'])} timer."

        elif action == "pause_timer":
            target_tab = "timer"
            tm = timer_pause(pause=True)
            reply = f"Paused timer at {format_hms(timer_remaining(tm))} remaining." if tm else "No timer is running."

        elif action == "resume_timer":
            target_tab = "timer"
            tm = timer_pause(pause=False)
            reply = f"Resumed timer ({format_hms(timer_remaining(tm))} remaining)." if tm else "No paused timer found."

        elif action == "add_time":
            target_tab = "timer"
            delta = dur_s if dur_s > 0 else 60.0
            tm = timer_add_seconds(delta)
            reply = f"Added {format_hms(delta)} to timer ({format_hms(timer_remaining(tm))} left)." if tm else "No active timer."

        elif action == "stop_timer":
            target_tab = "timer"
            ok = timer_cancel()
            reply = "Cancelled the timer." if ok else "No active timer to cancel."

        elif action == "list_timers":
            target_tab = "timer"
            with _lock:
                if not _timers:
                    reply = "No timers set."
                else:
                    reply = "Timers: " + "; ".join(
                        f"{t['label']} ({format_hms(timer_remaining(t))} left)" for t in _timers
                    ) + "."

        else:  # "open"
            reply = "Opened clock, alarm, stopwatch and timer panel."

        # Show/update HUD panel if attached (no-op when headless/None)
        if player is not None and getattr(player, "_win", None) is not None:
            _close_competing_views(player)
            _hook_stop_video(player)

            def _open_ui():
                pnl = _ensure_panel(player)
                if pnl is not None:
                    pnl.select_tab(target_tab)
                    pnl.show_panel()

            _gui(_open_ui)

        return reply
    except Exception as exc:
        print(f"[TimePlugin] Error: {type(exc).__name__}: {exc}")
        return f"Couldn't complete the clock action: {exc}"

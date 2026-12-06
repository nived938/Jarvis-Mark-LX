"""
core/habits.py - noticing what the user does again and again, and offering to
make it a routine.

WHAT IS RECORDED
    One line per action the assistant carried out because the user asked for it
    (spoken or typed within the half-minute before): which tool, its short
    arguments, when. Free text (a search, a message body) is left out - it is
    never the same twice and it is nobody's business. Actions a routine
    started are not the user's habits and are not recorded. The log is
    memory/habits.jsonl on this computer, trimmed to twice the window.

WHAT IS A HABIT
    The same action (tool + its arguments) on at least `min_days` different days
    of the last `window_days`, at about the same time of day (all of them inside
    a band `spread_min` minutes either side of their median). If those days are
    all weekdays it becomes a weekday habit, all weekend days a weekend habit,
    otherwise a daily one. Also: an action done within the first three minutes
    after the assistant starts, on `min_days` different days - a startup habit.
    Every number is a setting; nothing is tuned to one person.

WHAT IT DOES WITH ONE
    Offers it once, at a quiet moment (a built-in routine on the idle trigger,
    so quiet hours apply), at most `per_day` a day. Yes: a routine is created
    that carries out the same instruction at that time. No: that habit is never
    offered again. Nothing is ever created without the user's yes.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

_BASE = Path(__file__).resolve().parent.parent
LOG = _BASE / "memory" / "habits.jsonl"
STATE = _BASE / "memory" / "habits_state.json"

# Tools whose use is not a habit to automate: looking things up, remembering,
# managing the assistant itself, one-off reads of the screen.
IGNORE = {
    "save_memory", "recall_memory", "recall_conversation", "screen_process", "close_camera",
    "system_status", "habits", "voice_id", "presence", "routines", "undo", "web_search",
    "weather_report", "file_processor", "manage_monitor", "background_tasks",
    "schedule", "briefing", "reminder", "shutdown_jarvis", "workspace", "server_status",
}
_MAX_ARG = 60          # longer than this is free text, not a setting
STARTUP_S = 180


def _key(tool: str, args: dict) -> tuple[str, dict]:
    """The identity of an action: the tool and its short, stable arguments."""
    keep = {}
    for k, v in sorted((args or {}).items()):
        if isinstance(v, bool) or isinstance(v, (int, float)):
            keep[k] = v
        elif isinstance(v, str) and 0 < len(v.strip()) <= _MAX_ARG:
            keep[k] = " ".join(v.strip().split())
    norm = ",".join(f"{k}={str(v).lower()}" for k, v in keep.items())
    return f"{tool}({norm})", keep


class Habits:
    def __init__(self, settings_fn: Callable[[], dict], log_path: Path = LOG,
                 state_path: Path = STATE, clock: Callable[[], float] = time.time):
        self._settings_fn = settings_fn
        self._log_path, self._state_path = Path(log_path), Path(state_path)
        self._clock = clock
        self._lock = threading.Lock()
        self._state = self._load_state()

    def settings(self) -> dict:
        try:
            return self._settings_fn() or {}
        except Exception:
            return {}

    # ── recording ────────────────────────────────────────────────────────────
    def record(self, tool: str, args: dict, source: str = "voice") -> bool:
        """Note one action the user asked for. Never raises."""
        try:
            if not self.settings().get("enabled", True) or tool in IGNORE:
                return False
            key, keep = _key(tool, args)
            row = {"t": round(self._clock(), 1), "tool": tool, "key": key, "args": keep, "src": source}
            with self._lock:
                self._log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            return True
        except Exception:
            return False

    def started(self) -> None:
        """The assistant started: the anchor for startup habits."""
        try:
            with self._lock:
                self._log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": round(self._clock(), 1), "tool": "__start__"}) + "\n")
        except Exception:
            pass

    def _rows(self) -> list[dict]:
        s = self.settings()
        horizon = self._clock() - 2 * 86400 * int(s.get("window_days", 21))
        rows, keep_lines = [], []
        try:
            with self._lock:
                lines = self._log_path.read_text(encoding="utf-8").splitlines()
        except Exception:
            return []
        for ln in lines:
            try:
                r = json.loads(ln)
            except Exception:
                continue
            if r.get("t", 0) >= horizon:
                rows.append(r)
                keep_lines.append(ln)
        if len(keep_lines) < len(lines):                 # trim what is past the window
            try:
                with self._lock:
                    self._log_path.write_text("\n".join(keep_lines) + ("\n" if keep_lines else ""),
                                              encoding="utf-8")
            except Exception:
                pass
        return rows

    # ── state ────────────────────────────────────────────────────────────────
    def _load_state(self) -> dict:
        try:
            d = json.loads(self._state_path.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("decided", {})
                d.setdefault("offered", [])
                return d
        except Exception:
            pass
        return {"decided": {}, "offered": []}

    def _save_state(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps(self._state, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
        except Exception:
            pass

    def state_flag(self, name: str) -> bool:
        return bool(self._state.get(name))

    def set_state_flag(self, name: str, value: bool = True) -> None:
        self._state[name] = bool(value)
        self._save_state()

    # ── finding habits ───────────────────────────────────────────────────────
    def find(self) -> list[dict]:
        """Every habit in the log right now, strongest first."""
        s = self.settings()
        min_days, window, spread = int(s.get("min_days", 5)), int(s.get("window_days", 21)), \
            int(s.get("spread_min", 45))
        now = self._clock()
        since = now - window * 86400
        rows = [r for r in self._rows() if r.get("t", 0) >= since]
        starts = sorted(r["t"] for r in rows if r.get("tool") == "__start__")
        by_key: dict[str, list[dict]] = {}
        for r in rows:
            if r.get("tool") != "__start__":
                by_key.setdefault(r["key"], []).append(r)
        out = []
        for key, rs in by_key.items():
            first_per_day: dict[str, dict] = {}
            for r in sorted(rs, key=lambda r: r["t"]):
                day = datetime.fromtimestamp(r["t"]).strftime("%Y-%m-%d")
                first_per_day.setdefault(day, r)
            if len(first_per_day) < min_days:
                continue
            sample = rs[-1]
            base = {"key": key, "tool": sample["tool"], "args": sample.get("args", {}),
                    "seen_days": len(first_per_day), "window_days": window}
            # A startup habit: soon after the assistant started, on enough days.
            after_start = set()
            for day, r in first_per_day.items():
                if any(0 <= r["t"] - st <= STARTUP_S for st in starts):
                    after_start.add(day)
            if len(after_start) >= min_days:
                out.append(dict(base, id=self._id(key, "startup"), when="startup",
                                days=len(after_start)))
                continue
            # A time-of-day habit: the densest band of +-spread minutes.
            pts = sorted(((datetime.fromtimestamp(r["t"]).hour * 60 + datetime.fromtimestamp(r["t"]).minute,
                           datetime.fromtimestamp(r["t"]).isoweekday())
                          for r in first_per_day.values()))
            best = []
            for i, (m, _) in enumerate(pts):
                band = [p for p in pts if abs(p[0] - m) <= spread or abs(p[0] - m) >= 1440 - spread]
                if len(band) > len(best):
                    best = band
            if len(best) < min_days:
                continue
            mins = sorted(p[0] for p in best)
            med = mins[len(mins) // 2]
            wd = {p[1] for p in best}
            days = ([1, 2, 3, 4, 5] if wd <= {1, 2, 3, 4, 5} else
                    [6, 7] if wd <= {6, 7} else [1, 2, 3, 4, 5, 6, 7])
            # Round to five minutes: "around 23:05", not "at 23:07".
            med = int(round(med / 5.0) * 5) % 1440
            out.append(dict(base, id=self._id(key, f"{med}"), when="time",
                            time="%02d:%02d" % (med // 60, med % 60), weekdays=days,
                            days=len(best)))
        out.sort(key=lambda h: -h["days"])
        return out

    @staticmethod
    def _id(key: str, when: str) -> str:
        import hashlib
        return "h" + hashlib.sha1(f"{key}|{when}".encode("utf-8")).hexdigest()[:8]

    def _decided(self, h: dict) -> bool:
        d = self._state["decided"]
        return h["id"] in d or h["key"] in d

    def next_offer(self) -> Optional[dict]:
        """The habit to offer now, or None (nothing new, or today's offers used)."""
        s = self.settings()
        if not s.get("enabled", True):
            return None
        today = datetime.fromtimestamp(self._clock()).strftime("%Y-%m-%d")
        offered_today = [o for o in self._state["offered"] if o.get("day") == today]
        if len(offered_today) >= int(s.get("per_day", 1)):
            return None
        recent = {o["id"] for o in self._state["offered"]
                  if self._clock() - o.get("t", 0) < 3 * 86400}
        for h in self.find():
            if self._decided(h) or h["id"] in recent:
                continue
            self._state["offered"].append({"id": h["id"], "day": today, "t": self._clock()})
            self._state["offered"] = self._state["offered"][-60:]
            self._save_state()
            return h
        return None

    def get(self, hid: str) -> Optional[dict]:
        for h in self.find():
            if h["id"] == hid:
                return h
        return None

    def decide(self, hid: str, accepted: bool, routine_id: str = "") -> bool:
        h = self.get(hid)
        key = h["key"] if h else hid
        self._state["decided"][key] = {"accepted": bool(accepted), "t": self._clock(),
                                      "routine": routine_id}
        self._save_state()
        return h is not None

    def forget(self) -> None:
        with self._lock:
            try:
                self._log_path.unlink()
            except Exception:
                pass
        self._state = {"decided": {}, "offered": []}
        self._save_state()


def describe(h: dict) -> str:
    """A habit in plain words for the model, which says it in the user's language."""
    args = ", ".join(f"{k}={v}" for k, v in h["args"].items()) or "no arguments"
    if h["when"] == "startup":
        when = "right after the assistant starts"
    else:
        names = {(1, 2, 3, 4, 5): "on weekdays", (6, 7): "at weekends"}
        when = f"around {h['time']} {names.get(tuple(h['weekdays']), 'every day')}"
    return (f"{h['tool']} ({args}) {when} - on {h['days']} of the last {h['window_days']} days")


def instruction(h: dict) -> str:
    """What the routine carries out: the same action, for the model to perform."""
    args = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in h["args"].items())
    return (f"Habit routine: do what the user usually does now - call {h['tool']}({args}). "
            "Then say one short line that it is done.")


_inst: Optional[Habits] = None


def get() -> Optional[Habits]:
    return _inst


def start() -> Habits:
    global _inst
    if _inst is None:
        from memory.config_manager import get_habits
        _inst = Habits(get_habits)
    return _inst

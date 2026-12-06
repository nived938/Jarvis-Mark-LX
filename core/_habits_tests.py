"""Tests for core/habits.py - run: python core/_habits_tests.py
Three weeks of use are simulated with a fake clock."""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import habits as H  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def make(**settings):
    cfg = {"enabled": True, "min_days": 5, "window_days": 21, "spread_min": 45, "per_day": 1}
    cfg.update(settings)
    d = Path(tempfile.mkdtemp())
    start = datetime(2026, 11, 2, 8, 0)          # a Monday
    clock = Clock(start.timestamp())
    return H.Habits(lambda: cfg, d / "h.jsonl", d / "s.json", clock=clock), clock, start, cfg


def at(clock, start, day, hh, mm):
    clock.t = (start + timedelta(days=day)).replace(hour=hh, minute=mm).timestamp()


# ── a daily evening habit, a weekday morning habit, noise ───────────────────
hb, clock, start, cfg = make()
for day in range(14):
    at(clock, start, day, 23, (day * 7) % 20)             # 23:00-23:19 every day
    hb.record("open_app", {"app_name": "Spotify"})
    wd = (start + timedelta(days=day)).isoweekday()
    if wd <= 5:
        at(clock, start, day, 8, 30 + day % 10)           # 08:30-08:39 on weekdays
        hb.record("smart_home", {"device": "Lamp", "on": True})
    if day % 4 == 0:
        at(clock, start, day, 12 + day % 9, 0)            # scattered: not a habit
        hb.record("open_app", {"app_name": "Calculator"})
    at(clock, start, day, 15, 0)
    hb.record("web_search", {"query": "weather"})          # ignored tool
    hb.record("send_message", {"to": "Ali", "text": "x" * 200})   # free text dropped
at(clock, start, 14, 18, 0)
found = hb.find()
keys = {h["key"]: h for h in found}
spot = keys.get("open_app(app_name=spotify)")
lamp = keys.get("smart_home(device=lamp,on=true)")
check("evening habit found", spot is not None, list(keys))
check("evening habit time", spot and spot["time"] in ("23:05", "23:10"), spot)
check("evening habit every day", spot and spot["weekdays"] == [1, 2, 3, 4, 5, 6, 7], spot)
check("weekday habit found", lamp is not None and lamp["weekdays"] == [1, 2, 3, 4, 5], lamp)
check("weekday habit time", lamp and lamp["time"] == "08:35", lamp)
check("scattered action is not a habit", "open_app(app_name=calculator)" not in keys)
check("ignored tool not recorded", not any(k.startswith("web_search") for k in keys))
check("free text left out of the key", all("x" * 61 not in k for k in keys))
check("the message itself would need 5 days anyway",
      keys.get("send_message(to=ali)") is not None and "text" not in keys["send_message(to=ali)"]["args"])

# ── offering: one a day, strongest first, never a declined one again ────────
first = hb.next_offer()
check("an offer", first is not None)
check("one a day", hb.next_offer() is None)
at(clock, start, 15, 18, 0)
second = hb.next_offer()
check("next day: another one, not the same", second is not None and second["id"] != first["id"])
hb.decide(first["id"], False)
hb.decide(second["id"], True, "r123")
for day in range(16, 22):
    at(clock, start, day, 18, 0)
    o = hb.next_offer()
    check(f"day {day}: answered habits never come back",
          o is None or o["id"] not in (first["id"], second["id"]), o)
hb2 = H.Habits(hb._settings_fn, hb._log_path, hb._state_path, clock=clock)
check("decisions persist", hb2._decided(first) and hb2._decided(second))

# ── startup habit ────────────────────────────────────────────────────────────
hb, clock, start, cfg = make()
for day in range(6):
    at(clock, start, day, 9 + day, 0)                     # starts at different hours
    hb.started()
    clock.t += 60
    hb.record("open_app", {"app_name": "Discord"})
found = hb.find()
check("startup habit", found and found[0]["when"] == "startup", found)

# ── settings are respected ──────────────────────────────────────────────────
hb, clock, start, cfg = make(min_days=10)
for day in range(7):
    at(clock, start, day, 7, 0)
    hb.record("open_app", {"app_name": "Mail"})
check("needs min_days", hb.find() == [])
cfg["min_days"] = 5
check("min_days lowered: found", len(hb.find()) == 1)
cfg["enabled"] = False
check("off: nothing offered", hb.next_offer() is None)
check("off: nothing recorded", hb.record("open_app", {"app_name": "X"}) is False)
cfg["enabled"] = True
cfg["per_day"] = 0
check("per_day 0: never offers", hb.next_offer() is None)

# old records fall out of the window
hb, clock, start, cfg = make(window_days=7)
for day in range(6):
    at(clock, start, day, 7, 0)
    hb.record("open_app", {"app_name": "Mail"})
at(clock, start, 30, 7, 0)
check("old habits expire", hb.find() == [])

# forget
hb.forget()
check("forget clears the log", not hb._log_path.exists())

# describe / instruction
h = {"tool": "open_app", "args": {"app_name": "Spotify"}, "when": "time", "time": "23:10",
     "weekdays": [1, 2, 3, 4, 5], "days": 9, "window_days": 21}
check("describe", "around 23:10 on weekdays" in H.describe(h), H.describe(h))
check("instruction", 'open_app(app_name="Spotify")' in H.instruction(h), H.instruction(h))

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)

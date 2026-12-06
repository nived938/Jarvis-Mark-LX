"""The Mark LX wiring in main.py, without starting the app - run:
    python -m core._mark60_tests

A JarvisLive is made without __init__ and given only what the pieces under
test touch: the voice decision for a sentence, the on-screen gate for a
guarded tool, habit recording, and that the new tools are discovered.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import types as _pytypes
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main as M                       # noqa: E402
from core import voiceid as V           # noqa: E402
from core import habits as H            # noqa: E402
from core import confirm                # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {name}")
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


class FakeUI:
    muted = False

    def __init__(self):
        self.lines = []

    def write_log(self, t):
        self.lines.append(t)

    def set_state(self, s):
        pass


class FakeVID:
    def __init__(self, cfg):
        self.cfg = cfg
        self.learned = []
        self._enrolling = None

    def settings(self):
        return self.cfg

    def enrolling(self):
        return self._enrolling

    def learn(self, v):
        self.learned.append(v)


def make():
    j = M.JarvisLive.__new__(M.JarvisLive)
    j.ui = FakeUI()
    j._turn_voice = None
    j._guest_open_until = 0.0
    j._voiceid = FakeVID({"enabled": True, "strangers": "name", "own_voice": True,
                          "guarded_tools": ["send_message", "file_controller"]})
    j._plugin_registry = _pytypes.SimpleNamespace(guarded=lambda: {"my_plugin"})
    j.session = _pytypes.SimpleNamespace(voice_reason="")
    j._last_typed = 0.0
    j._last_routine_at = 0.0
    j._last_user_speech = time.monotonic()
    import threading as _th
    from collections import deque as _dq
    j._speaking_lock = _th.Lock()
    j._is_speaking = False
    j._spoke_until = 0.0
    j._said_recent = _dq(maxlen=60)
    return j


# ── the voice decision for one sentence ─────────────────────────────────────
j = make()
known = V.Verdict("known", name="Fatih", role="owner", score=0.8)
uns = V.Verdict("unsure", name="Fatih", role="owner", score=0.45, person_id="p1")
stg = V.Verdict("stranger", score=0.1)
own = V.Verdict("self", self_score=0.9)
check("owner answered, no note", j._voice_decide("open spotify", known) == (False, ""))
check("own voice dropped", j._voice_decide("hello", own)[0] is True)
check("drop reason given", j.session.voice_reason == "my own voice", j.session.voice_reason)
check("stranger without the name dropped", j._voice_decide("what's on tv", stg)[0] is True)
d, note = j._voice_decide("Jarvis, what time is it", stg)
check("stranger with the name answered as guest", not d and "guest" in note)
check("guest's follow-up needs no name", j._voice_decide("and tomorrow?", stg)[0] is False)
check("turn voice remembered", j._turn_voice is stg)
j._guest_open_until = 0.0
j._voiceid.cfg["enabled"] = False
check("off: a stranger is not filtered", j._voice_decide("hi", stg) == (False, ""))
check("off: own voice still caught", j._voice_decide("hi", own)[0] is True)
j._voiceid.cfg["enabled"] = True
j._voiceid._enrolling = {"name": "x"}
check("while enrolling: nobody is doubted", j._voice_decide("hi", stg) == (False, ""))
j._voiceid._enrolling = None

# ── its own words coming back are dropped, the user's are not ──────────────
j = make()
j._said_recent.append((time.monotonic(), "Let me know if you need anything else, sir."))
j._spoke_until = time.monotonic()
check("own tail echo dropped", j._voice_decide("Sir.", None)[0] is True)
check("own words dropped", j._voice_decide("Let me know if you-", None)[0] is True)
check("reason given", j.session.voice_reason == "my own words", j.session.voice_reason)
check("the user's reply kept", j._voice_decide("Yes, open Spotify", None)[0] is False)
j._spoke_until = time.monotonic() - 30
check("long after it spoke: not treated as echo", j._voice_decide("Sir.", None)[0] is False)

# ── the on-screen gate ───────────────────────────────────────────────────────
shown = []
confirm.bind(lambda t, d: shown.append((t, d)), lambda: None)
j = make()
fc = _pytypes.SimpleNamespace(name="send_message", args={"to": "Ali", "text": "hi"}, id="1")
j._turn_voice = known
check("known voice: guarded tool runs", j._voice_gate(fc) is None)
j._turn_voice = None
check("typed: runs", j._voice_gate(fc) is None)
j._turn_voice = uns
loop = asyncio.new_event_loop()
j._loop = loop
said = []
j._say_now = said.append
ran = []


async def fake_exec(fc_, voice_ok=False):
    ran.append(voice_ok)
    return _pytypes.SimpleNamespace(response={"result": "sent"})


j._execute_tool = fake_exec
reply = j._voice_gate(fc)
check("unsure voice: held for confirmation", reply and "CONFIRMATION_PENDING" in reply, reply)
check("banner shown", shown and "send_message" in shown[-1][0], shown)
check("plain tool not gated", j._voice_gate(_pytypes.SimpleNamespace(name="weather_report", args={}, id="2")) is None)
check("plugin's own guard respected",
      j._voice_gate(_pytypes.SimpleNamespace(name="my_plugin", args={}, id="3")) is not None)
confirm.resolve(False)              # cancel the plugin's
reply = j._voice_gate(fc)


def pump():
    end = time.time() + 3
    while time.time() < end and not said:
        loop.run_until_complete(asyncio.sleep(0.05))


import threading  # noqa: E402
t = threading.Thread(target=lambda: confirm.resolve(True))
t.start()
pump()
t.join()
check("confirmed: ran for real", ran == [True], ran)
check("confirmed: result reported", said and "sent" in said[-1], said)
check("confirmed: the unsure voice is learned", j._voiceid.learned == [uns])

# ── habits ───────────────────────────────────────────────────────────────────
j = make()
d = Path(tempfile.mkdtemp())
j._habits = H.Habits(lambda: {"enabled": True}, d / "h.jsonl", d / "s.json")
calls = [_pytypes.SimpleNamespace(name="open_app", args={"app_name": "Spotify"})]
j._note_habits(calls, [])
check("user's request recorded", len(j._habits._rows()) == 1)
j._last_routine_at = time.monotonic()
j._note_habits(calls, [])
check("a routine's action is not a habit", len(j._habits._rows()) == 1)
j._last_routine_at = 0.0
j._turn_voice = stg
j._note_habits(calls, [])
check("a guest's request is not a habit", len(j._habits._rows()) == 1)
j._turn_voice = None
j._last_user_speech = time.monotonic() - 300
j._note_habits(calls, [])
check("nobody asked recently: not recorded", len(j._habits._rows()) == 1)

# ── the new tools are found ─────────────────────────────────────────────────
from core.action_loader import discover_actions  # noqa: E402
reg = discover_actions(Path(M.__file__).resolve().parent / "actions", logger=lambda m: None)
names = {d["name"] for d in reg.get_tool_declarations()}
check("voice_id tool discovered", "voice_id" in names)
check("habits tool discovered", "habits" in names)

print(f"\n{PASS} passed, {FAIL} failed")
sys.stdout.flush()
os._exit(1 if FAIL else 0)

"""habits - habits the assistant noticed (core/habits.py), and the user's answer.

accept   yes, make it a routine (id from the suggestion)
decline  no - never offer this one again
list     what it has noticed so far
settings on/off, min_days, window_days, spread_min, per_day
forget   delete everything recorded about the user's habits
"""
from __future__ import annotations


def habits(parameters: dict, player=None) -> str:
    from core import habits as H
    from memory.config_manager import get_habits, save_habits

    a = dict(parameters or {})
    action = str(a.get("action") or "list").strip().lower()
    hb = H.get()
    if hb is None:
        return "Habit learning is not running in this session."
    try:
        if action == "accept":
            h = hb.get(str(a.get("id") or ""))
            if h is None:
                return "That habit is no longer in the record; nothing was created."
            from core.routines import desktop
            eng = desktop.engine()
            if eng is None:
                return "Routines are not running, so it cannot be made one right now."
            trigger = ({"type": "startup"} if h["when"] == "startup" else
                       {"type": "time", "rule": {"type": "weekly", "time": h["time"],
                                                 "days": h["weekdays"]}})
            name = str(a.get("name") or "").strip() or f"Habit: {h['tool']}"
            r = eng.add(name=name, kind="prompt", text=H.instruction(h), trigger=trigger,
                        source="habit")
            hb.decide(h["id"], True, r["id"])
            return (f"Routine created ({eng.describe(r)}). Confirm it to the user in one short "
                    "sentence; it can be changed or removed like any routine.")
        if action == "decline":
            hid = str(a.get("id") or "")
            hb.decide(hid, False)
            return "Noted - this habit will not be offered again. Acknowledge briefly."
        if action == "list":
            found = hb.find()
            if not found:
                return "No repeated habits noticed yet."
            return "Noticed: " + "; ".join(
                f"[{h['id']}] {H.describe(h)}" + (" (already answered)" if hb._decided(h) else "")
                for h in found[:8])
        if action == "settings":
            changes = {k: a[k] for k in ("enabled", "min_days", "window_days", "spread_min",
                                         "per_day") if a.get(k) is not None}
            if not changes:
                return "Say what to change: on/off, min_days, window_days, spread_min, per_day."
            save_habits(**changes)
            cur = get_habits()
            return (f"Habit learning is {'on' if cur['enabled'] else 'off'}: a habit needs "
                    f"{cur['min_days']} days out of {cur['window_days']}, within "
                    f"{cur['spread_min']} minutes; at most {cur['per_day']} suggestion a day.")
        if action == "forget":
            hb.forget()
            return "Everything recorded about the user's habits is deleted."
        return f"Unknown action '{action}'."
    except Exception as e:
        return f"Habits could not do that: {type(e).__name__}: {e}"


TOOL = {
    "name": "habits",
    "description": (
        "Habits you noticed - the user doing the same thing at about the same time on many "
        "days. accept: the user said yes to a [HABIT] suggestion - make it a routine (id). "
        "decline: the user said no - never suggest it again (id). list: what has been "
        "noticed. settings: enabled, min_days, window_days, spread_min, per_day. forget: "
        "delete the record."),
    "brief": "Answer a habit suggestion / list or forget noticed habits.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["accept", "decline", "list", "settings",
                                                  "forget"]},
            "id": {"type": "STRING"},
            "name": {"type": "STRING"},
            "enabled": {"type": "BOOLEAN"},
            "min_days": {"type": "INTEGER"},
            "window_days": {"type": "INTEGER"},
            "spread_min": {"type": "INTEGER"},
            "per_day": {"type": "INTEGER"},
        },
        "required": ["action"],
    },
    "handler": habits,
}

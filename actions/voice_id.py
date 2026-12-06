"""voice_id - knowing who is speaking (core/voiceid.py), managed by voice.

enroll   "learn my voice" / "learn my brother's voice": the next ~20 seconds of
         natural speech from that person become their voiceprint.
list     who is enrolled, and as what.
forget   delete someone's voiceprint ("forget my voice").
role     owner / family / guest.
rename   change the name a voice is known by.
settings on/off; what happens with unknown voices (always / name / never).
status   whether it is running, the model, the assistant's own voice.
"""
from __future__ import annotations


def voice_id(parameters: dict, player=None) -> str:
    from core import voiceid as V
    from memory.config_manager import get_voice_id, save_voice_id

    a = dict(parameters or {})
    action = str(a.get("action") or "status").strip().lower()
    vid = V.get()
    if vid is None:
        return "Voice recognition is not running in this session."
    try:
        if action == "enroll":
            name = str(a.get("name") or "").strip()
            role = str(a.get("role") or "").strip().lower()
            if not role:
                role = "owner" if not any(p["role"] == "owner" for p in vid.people()) else "family"
            if not name:
                if role == "owner":
                    from memory.config_manager import get_user_name
                    name = (get_user_name() or "").strip() or "owner"
                else:
                    return "Ask whose voice this is (a name), then call enroll again with it."
            if not get_voice_id()["enabled"]:
                save_voice_id(enabled=True)
            state = vid.ensure_model()
            if state.startswith("failed"):
                return (f"The voice model could not be prepared ({state[8:]}). Tell the user "
                        "voice recognition cannot be set up right now.")
            info = vid.begin_enroll(name, role)
            pre = ("First the voice model is downloading (about 30 MB, a minute at most); "
                   "speech heard meanwhile still counts once it is ready. "
                   if state == "downloading" else "")
            return (f"{pre}Enrolling {info['name']} as {info['role']}. Ask {info['name']} to "
                    f"just talk naturally for about {int(info['seconds'])} seconds - for "
                    "example about their day, or to read something aloud. Keep the "
                    "conversation going with open questions. Do not say it is finished; you "
                    "will be told when it is.")
        if action == "cancel":
            return "Enrolment cancelled." if vid.cancel_enroll() else "No enrolment was running."
        if action == "list":
            ppl = vid.people()
            if not ppl:
                return "Nobody is enrolled yet - every voice is treated the same."
            return "Enrolled voices: " + "; ".join(
                f"{p['name']} ({p['role']}, {p['samples']} samples)" for p in ppl)
        if action == "forget":
            name = str(a.get("name") or "").strip()
            if not name:
                return "Whose voice should be forgotten? Give the name."
            return (f"{name}'s voiceprint is deleted." if vid.forget(name)
                    else f"No voice called {name} is enrolled.")
        if action == "role":
            name, role = str(a.get("name") or ""), str(a.get("role") or "").lower()
            return (f"{name} is now {role}." if vid.set_role(name, role)
                    else "Give an enrolled name and a role: owner, family or guest.")
        if action == "rename":
            name, new = str(a.get("name") or ""), str(a.get("new_name") or "")
            return (f"{name} is now known as {new}." if vid.rename(name, new)
                    else "Give an enrolled name and the new name.")
        if action == "settings":
            changes = {}
            if a.get("enabled") is not None:
                changes["enabled"] = bool(a["enabled"])
            if a.get("strangers"):
                s = str(a["strangers"]).lower()
                if s not in ("always", "name", "never"):
                    return "Unknown voices can be answered: always, name (only when they say my name), or never."
                changes["strangers"] = s
            if a.get("own_voice") is not None:
                changes["own_voice"] = bool(a["own_voice"])
            if not changes:
                return "Say what to change: on/off, or how unknown voices are answered."
            save_voice_id(**changes)
            cur = get_voice_id()
            return (f"Voice recognition is {'on' if cur['enabled'] else 'off'}; unknown voices: "
                    f"{cur['strangers']}.")
        if action == "status":
            cur = get_voice_id()
            ppl = vid.people()
            en = vid.enrolling()
            parts = [f"Voice recognition is {'on' if cur['enabled'] else 'off'}",
                     f"model {'loaded' if vid.ready() else ('on disk' if vid.model_present() else 'not downloaded yet')}",
                     f"{len(ppl)} enrolled" + (": " + ", ".join(p['name'] for p in ppl) if ppl else ""),
                     f"unknown voices: {cur['strangers']}",
                     f"own voice {'learned' if vid.own_voice_known() else 'still being learned'}"]
            if en:
                parts.append(f"enrolling {en['name']}: {en['seconds']:.0f} of {cur['enroll_seconds']} s")
            return "; ".join(parts) + "."
        return f"Unknown action '{action}'."
    except Exception as e:
        return f"Voice recognition could not do that: {type(e).__name__}: {e}"


TOOL = {
    "name": "voice_id",
    "description": (
        "Recognising who is speaking by their voice. enroll: learn a person's voice "
        "('learn my voice', 'recognise my sister' - name, role owner|family|guest; the first "
        "person enrolled is the owner). list: who is known. forget: delete a voiceprint. "
        "role / rename: change one. settings: enabled, strangers (always | name = only when "
        "they say your name | never), own_voice. status. cancel: stop an enrolment."),
    "brief": "Recognise speakers by voice: enrol, list, forget, settings.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["enroll", "list", "forget", "role", "rename",
                                                  "settings", "status", "cancel"]},
            "name": {"type": "STRING"},
            "new_name": {"type": "STRING"},
            "role": {"type": "STRING", "enum": ["owner", "family", "guest"]},
            "enabled": {"type": "BOOLEAN"},
            "strangers": {"type": "STRING", "enum": ["always", "name", "never"]},
            "own_voice": {"type": "BOOLEAN"},
        },
        "required": ["action"],
    },
    "handler": voice_id,
}

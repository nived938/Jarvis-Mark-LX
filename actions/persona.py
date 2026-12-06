"""
actions/persona.py — the user shapes the assistant's character by voice.

"Call me boss", "be more casual", "stop joking", "give me longer answers",
"say 'at your service' now and then": each is one wish in core/persona, kept
for every later conversation, on the desk and the phone. The wish also takes
effect at once — the result tells the model to behave so from this answer on,
because the instruction it runs on is only rebuilt with the next conversation.

Generic by construction: the model names the aspect, the user's words say how.
No list of tones, titles or styles exists here.
"""
from core import outcome, persona


def _now_line(items) -> str:
    rows = persona.lines(items)
    if not rows:
        return "none - from this answer on you are your default self"
    return ("from this answer on and in every later conversation: " + "; ".join(rows))


def persona_action(parameters: dict, player=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "set").strip().lower()
    aspect = str(p.get("aspect") or "").strip()
    how = str(p.get("how") or "").strip()
    before = persona.load()

    def _undo_to(old):
        def run():
            persona.save(old)
            return "The persona is back as it was."
        return run

    try:
        if action == "list":
            rows = persona.lines(before)
            return ("The user's persona wishes:\n" + "\n".join(f"- {r}" for r in rows)
                    if rows else "No persona wishes are set: you use your default character. "
                                 "Tell the user they can shape it by just saying how.")
        if action == "set":
            if not aspect or not how:
                return outcome.ask("persona", "how exactly the user wants you to be")
            items, old = persona.set_aspect(aspect, how)
        elif action == "remove":
            if not aspect:
                return outcome.ask("persona", "which part of your character to put back")
            items, old = persona.remove_aspect(aspect)
            if old is None:
                return outcome.failed("persona", f"nothing called '{aspect}' is in the persona",
                                      current="; ".join(persona.lines(before)) or "none")
        elif action == "clear":
            items, old = persona.save([]), None
        else:
            return outcome.failed("persona", f"unknown action '{action}'")
    except ValueError as e:
        return outcome.failed("persona", str(e))
    except Exception as e:
        print(f"[Persona] not saved: {type(e).__name__}")
        return outcome.failed("persona", "it could not be saved")

    try:
        from core.undo import push_undo
        push_undo("persona change", _undo_to(before))
    except Exception:
        pass
    print(f"[Persona] {action} ({len(items)} wish(es))")    # never the words: logs hold no content
    # What no longer holds, named: after "be yourself again" cleared the
    # wishes, the conversation went on calling the user "boss" - its own
    # earlier answers did (live 2026-11-08). Told what to stop, it stops.
    kept = {persona._key(it["aspect"]): it["how"] for it in items}
    dropped = [f"{it['aspect']}: {it['how']}" for it in before
               if kept.get(persona._key(it["aspect"])) != it["how"]]
    # A plain status=done: when the assistant already acknowledged it before
    # the call ("Got it, Fatih."), the turn ends there. Asking for a sentence
    # here gave a second one every time ("Got it, Fatty. Alright, Fatty.",
    # live 2026-11-07); with nothing said yet, the model still answers.
    return outcome.done("persona", wishes=_now_line(items),
                        no_longer=("; ".join(dropped) + " - stop doing these now, even if your "
                                   "earlier answers in this conversation did") if dropped else None)


TOOL = {
    "name": "persona",
    "description": (
        "Your character, as the user wants it, kept for every conversation. Call it when the "
        "user says how you should BE or speak from now on: how to address them (a name, a "
        "title, a nickname), tone or formality, humour, how long your answers are, how "
        "proactive you are, a catchphrase, a way of speaking, things to avoid, anything about "
        "your personality - in any language ('call me boss', 'be more casual', 'stop the "
        "jokes', 'longer answers please', 'talk like a ship captain'). Not for one answer only "
        "('explain this one in detail' is just answered), and not save_memory: a wish about "
        "how you behave belongs here. set adds a wish or replaces the one with the same aspect; "
        "remove puts one aspect back to your default; clear removes them all ('be yourself "
        "again'); list shows them. The current wishes are under [PERSONA] in your instructions."
    ),
    "brief": "How you should be: address, tone, humour, answer length, style. set/remove/clear/list.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["set", "remove", "clear", "list"]},
            "aspect": {"type": "STRING", "description": (
                "A short English name for what the wish is about, e.g. address, tone, humour, "
                "length, proactivity, catchphrase - or any other. To change one already under "
                "[PERSONA], use its existing name.")},
            "how": {"type": "STRING", "description": (
                "How you should be, as a short instruction in English (e.g. 'casual and warm, "
                "like an old friend'). Describe the style; do not write sample phrases for it. "
                "A name, title or catchphrase is kept exactly as the user said it, in their "
                "language.")},
        },
        "required": ["action"],
    },
    "handler": persona_action,
}

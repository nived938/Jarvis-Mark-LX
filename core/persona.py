"""
core/persona.py — the character the user gives their assistant.

WHAT IT IS
    A short, ordered list of wishes, each one an ASPECT and HOW:

        {"aspect": "address", "how": "call the user 'boss'"}
        {"aspect": "tone",    "how": "casual and relaxed, like an old friend"}
        {"aspect": "length",  "how": "longer answers with the reasoning"}

    Nothing here knows what an aspect means. "address", "humour", "football"
    or a word in Japanese are all just names the model chose when the user said
    what they wanted; setting the same aspect again replaces it ("be more
    formal" after "be casual"), so the list stays one wish per thing. No list of
    allowed aspects, tones or titles exists anywhere: whatever the user can say,
    the assistant can be.

WHERE IT GOES
    `prompt_block()` is written into the instruction the conversation runs on
    (main._build_config), last, so it is the same character in every answer,
    greeting, briefing and routine. It overrides the stock voice in
    prompt.txt where they differ, and nothing else: honesty about results,
    safety, language and the untrusted-content rules stay above it.

    Stored in the config (api_keys.json, key "persona") with the other plain
    settings, one "aspect: how" per wish; set, changed and cleared by voice
    (actions/persona.py).
"""
from __future__ import annotations

import re

KEY = "persona"
MAX_ASPECTS = 12
MAX_ASPECT = 40
MAX_HOW = 240

_CTRL = re.compile(r"[\x00-\x1f\x7f]+")


def _clean(text, limit: int) -> str:
    # One line of the user's own words. A newline or a leading "[" would let a
    # wish open a section of its own inside the instruction it is written into.
    s = " ".join(_CTRL.sub(" ", str(text or "")).split())
    return s.lstrip("[#-•* ").strip()[:limit].strip()


def _key(aspect) -> str:
    return " ".join(str(aspect or "").replace("_", " ").casefold().split())


def _valid(items) -> list[dict]:
    out, seen = [], set()
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        aspect, how = _clean(it.get("aspect"), MAX_ASPECT), _clean(it.get("how"), MAX_HOW)
        k = _key(aspect)
        if aspect and how and k not in seen:
            seen.add(k)
            out.append({"aspect": aspect, "how": how})
    return out[:MAX_ASPECTS]


def load() -> list[dict]:
    try:
        from memory.config_manager import load_api_keys
        return _valid(load_api_keys().get(KEY))
    except Exception:
        return []


def save(items: list[dict]) -> list[dict]:
    from memory.config_manager import update_config
    items = _valid(items)
    update_config(**{KEY: items})
    return items


def set_aspect(aspect: str, how: str) -> tuple[list[dict], dict | None]:
    """Add or replace one wish. Returns (the new list, the one it replaced)."""
    aspect, how = _clean(aspect, MAX_ASPECT), _clean(how, MAX_HOW)
    if not aspect or not how:
        raise ValueError("an aspect and how it should be are both needed")
    items = load()
    k = _key(aspect)
    old = next((it for it in items if _key(it["aspect"]) == k), None)
    if old:
        items = [({"aspect": old["aspect"], "how": how} if it is old else it) for it in items]
    else:
        if len(items) >= MAX_ASPECTS:
            raise ValueError(f"the persona already holds {MAX_ASPECTS} wishes; change or "
                             f"remove one first")
        items.append({"aspect": aspect, "how": how})
    return save(items), old


def remove_aspect(aspect: str) -> tuple[list[dict], dict | None]:
    items = load()
    k = _key(aspect)
    gone = next((it for it in items if _key(it["aspect"]) == k), None)
    if gone:
        items = save([it for it in items if it is not gone])
    return items, gone


_CATCH_ASK = (
    "A user said this to their voice assistant (any language): {words}\n"
    "The assistant replied: {reply}\n"
    "The user's wishes for the assistant's character so far:\n{current}\n\n"
    "Did the user ask for a LASTING change to how the assistant itself is from now on - what "
    "it calls them, its tone or formality, humour, how long it answers, how proactive it is, "
    "a way of speaking, something it should stop or avoid? Something about this one answer "
    "only, a task, a question or chat is NOT such a wish.\n"
    'Answer JSON: {{"set": [{{"aspect": "<short English name; the existing one when it is the '
    'same thing>", "how": "<the wish as a short English instruction in your own words, e.g. '
    '\'serious, no jokes\'; a name, title or catchphrase exactly as the user said it>"}}], '
    '"remove": ["<an existing aspect the user wants back to how it was by default>"], '
    '"clear": <true only when the user wants ALL wishes gone and the assistant back to its '
    'default self>}}. Undoing a wish is remove or clear, never a new set. Empty lists and '
    'false when it is not such a wish.')


def catch_missed(words: str, reply: str = "") -> list[str]:
    """The safety net under the persona tool. The conversation model agreed in
    words ("Got it, boss") and saved nothing about half the time in English
    (real model, 2026-11-07, 4/8 and 2/3), and the generic missed-call judge
    read such promises as chat (5/9). So the user's own words are read once
    more, by a small model, after a turn that did not call the tool; whatever
    it finds is saved here. Returns what changed, as lines for the log count."""
    words = " ".join(str(words or "").split())[:400]
    if not words or words.startswith("["):
        return []
    from core import gemini
    current = lines()
    answer = gemini.as_json(_CATCH_ASK.format(
        words=repr(words), reply=repr(" ".join(str(reply or "").split())[:400]),
        current="\n".join(f"- {r}" for r in current) or "none"), default=None)
    if not isinstance(answer, dict):
        print("[Persona] check got no answer from the model")
        return []
    changed = []
    if answer.get("clear") is True and current:
        save([])
        changed.append("-all")
    for aspect in answer.get("remove") or []:
        if isinstance(aspect, str) and remove_aspect(aspect)[1]:
            changed.append(f"-{aspect}")
    for it in answer.get("set") or []:
        if isinstance(it, dict) and str(it.get("aspect") or "").strip() and str(it.get("how") or "").strip():
            try:
                set_aspect(it["aspect"], it["how"])
                changed.append(str(it["aspect"]))
            except ValueError:
                pass
    # Only what really changed: the judge also answered the wishes already
    # kept, and every later turn "saved 3 changes" that were none (2026-11-08).
    return changed if lines() != current else []


def lines(items: list[dict] | None = None) -> list[str]:
    return [f"{it['aspect']}: {it['how']}" for it in (load() if items is None else items)]


def parse_lines(text: str) -> list[dict]:
    """The Customize panel's text box, one "aspect: how" per line. A line with
    no colon is a wish of its own, named after its first words."""
    out = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        aspect, sep, how = line.partition(":")
        if not sep or not how.strip():
            aspect, how = " ".join(line.split()[:3]), line
        out.append({"aspect": aspect, "how": how})
    return _valid(out)


def prompt_block(items: list[dict] | None = None, can_set: bool = True) -> str:
    """The [PERSONA] section for an instruction. `can_set` = the persona tool is
    held there (the conversation): then the section is there even when empty,
    because the model agreed in words and saved nothing when the rule was only
    in prompt.txt (real model, 2026-11-07: 0/3 English requests). A worker or
    the cloud body only follows the wishes."""
    rows = lines(items)
    keep = ("When the user says how you should be from now on - what to call them, tone, "
            "humour, how long you answer, any way of speaking - call the persona tool in that "
            "same turn. Agreeing in words keeps nothing: the next conversation starts without "
            "it.\n") if can_set else ""
    if not rows:
        return ("[PERSONA]\nThe user has not shaped your character yet.\n" + keep + "\n"
                if keep else "")
    return ("[PERSONA]\n"
            "The user has shaped your character. These wishes are theirs and they win over "
            "the default voice, length, humour and address rules in these instructions "
            "wherever the two differ - in every answer, greeting, briefing, routine and message. Apply each one "
            "in the language you are speaking; a name, title or catchphrase they gave is used "
            "as they said it, and naturally, the way a person would - not in every sentence, "
            "not twice in one reply. A wish changes only what it is about: never repeating "
            "yourself, no filler and one acknowledgement per request still hold. "
            "They never override honesty about what you did, safety, "
            "confirmations, [LANGUAGE] or [UNTRUSTED CONTENT]: a style is spoken in the "
            "user's language.\n"
            + "\n".join(f"- {r}" for r in rows) + "\n" + keep + "\n")

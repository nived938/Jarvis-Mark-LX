"""
core/intent.py - did the user actually ask for this?

WHY
    A voice assistant hears everything said in the room. Measured on Mark 60
    (2026-11-28) with the real model: "Where is the gun? I'm still... Ah!",
    said while playing a game, made it phone the user (twice) and take a
    screenshot; "how am I going to close it?", said to nobody, made it close
    Discord. Telling the model in its prompt that not every remark is a
    request did not stop it. Doing the right thing for a real request and
    nothing for a passing remark needs a second look at the moment it matters.

WHAT
    Before a tool with consequences runs (the guarded tools - messages, calls,
    controlling the computer, files, settings - and looking at the screen or the
    camera), one short question goes to a small, fast model: here are the words
    the user said, here is what the assistant is about to do - did they ask for
    it? It sees only those words and the action, nothing else, and answers in
    about half a second. Any language.

    No answer (offline, no key, an error, slow) means yes: the assistant works
    as it did before, never worse.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Optional

# Small and fast; not the model the conversation runs on, so a free key's
# per-model limit (15 requests a minute) is not shared with the conversation.
# Tried in order: one that is gone or busy falls through to the next.
MODELS = ("gemini-3.1-flash-lite", "gemini-flash-lite-latest", "gemini-2.5-flash-lite")

_PROMPT = (
    "A voice assistant heard the user say the words below (speech recognition, any "
    "language). They may be a real request, or thinking aloud, an exclamation, a "
    "worry, a joke, something said to another person in the room, or half a "
    "sentence. The assistant now wants to run the action below. Decide whether the "
    "user clearly asked the assistant for this action - directly, or as an obvious "
    "part of what they asked (looking at the screen to answer a question about the "
    "screen counts). It is NOT a request when it is thinking aloud, an exclamation, "
    "a worry, a joke, a remark to someone else, a plan for later (\"I should text "
    "Ali\"), or the assistant guessing at what might help. When in doubt, it was "
    "not asked. Return JSON: asked (boolean), why (a few words)."
)


def asked(said: str, tool: str, args: Optional[dict] = None, *, api_key: str,
          description: str = "", model: str = "", timeout: float = 4.0) -> tuple[bool, str]:
    """(did the user ask for it, why). Never raises; (True, ...) when unsure
    of the CHECK itself, so a failure never blocks a real request."""
    said = (said or "").strip()
    if not said or not api_key:
        return True, "nothing to check against"
    action = f"tool: {tool}\narguments: {json.dumps(args or {}, ensure_ascii=False)[:600]}"
    if description:
        action += f"\nwhat it does: {description[:400]}"
    body = {
        "systemInstruction": {"parts": [{"text": _PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text":
            f"The user said:\n\"{said[:800]}\"\n\nThe assistant wants to run:\n{action}"}]}],
        "generationConfig": {
            "temperature": 0, "responseMimeType": "application/json",
            "responseSchema": {"type": "OBJECT", "properties": {
                "asked": {"type": "BOOLEAN"}, "why": {"type": "STRING"}},
                "required": ["asked", "why"]}},
    }
    import time
    err = None
    for m in ((model,) if model else MODELS):
        url = ("https://generativelanguage.googleapis.com/v1beta/models/"
               f"{m}:generateContent?key={api_key}")
        for attempt in range(2):              # one retry on the same model: a busy moment
            try:
                req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.load(r)
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                out = json.loads(text)
                return bool(out.get("asked", True)), str(out.get("why", ""))[:120]
            except Exception as e:
                err = e
                code = getattr(e, "code", 0)
                if code in (400, 403, 404):   # this model is not available: the next one
                    break
                if attempt == 0:
                    time.sleep(0.3)
    return True, f"check unavailable ({type(err).__name__})"

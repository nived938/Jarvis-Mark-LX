"""Tests for core/voiceid.py - run: python core/_voice_tests.py

Most of it runs on a fake voiceprint model (each "person" is a direction in
512-dim space plus noise), so the decisions are tested without the 30 MB
model. If models/voice/ holds the real model, its features and speed are
checked too.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import voiceid as V  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


rng = np.random.default_rng(7)
VOICES = {k: V._unit(rng.normal(size=512)) for k in ("ali", "ayse", "tv", "jarvis", "cold_ali")}
# a cold: Ali's voice, shifted
VOICES["cold_ali"] = V._unit(VOICES["ali"] * 0.55 + VOICES["cold_ali"] * 0.835)


class FakeEmbedder:
    """'Audio' is a float array whose first sample says who speaks (an index)
    and whose length is the duration."""
    names = list(VOICES)

    def speech_seconds(self, x):
        return x.size / V.SR

    def embed(self, x, min_s=V.MIN_SPEECH_S):
        if x.size / V.SR < min_s:
            return None
        who = self.names[int(round(x[0] * 100))]
        return V._unit(VOICES[who] + rng.normal(size=512) * 0.02)

    def embed_chunks(self, x, seconds=V.ENROLL_CHUNK_S):
        n = max(1, int(x.size / V.SR // seconds))
        return [self.embed(x) for _ in range(n)]


def audio(who, seconds=3.0):
    x = np.zeros(int(seconds * V.SR), np.float32)
    x[0] = FakeEmbedder.names.index(who) / 100.0
    return x


def make(**settings):
    cfg = {"enabled": True, "strangers": "name", "own_voice": True, "adapt": True,
           "enroll_seconds": 12, "model_file": "x.onnx"}
    cfg.update(settings)
    d = Path(tempfile.mkdtemp())
    vid = V.VoiceID(lambda: cfg, log=lambda m: None, store=d / "voices.json", model_dir=d)
    vid._emb = FakeEmbedder()
    return vid, cfg


def enroll(vid, who, role, seconds=15):
    vid.begin_enroll(who, role)
    for _ in range(int(seconds // 3)):
        vid.classify(audio(who), V.SR)


# ── enrolment ───────────────────────────────────────────────────────────────
vid, cfg = make()
events = []
vid.on_event = lambda k, d: events.append(k)
check("nobody: verdict none", vid.classify(audio("ali"), V.SR).kind == "none")
enroll(vid, "ali", "owner")
check("enrolled event", "enrolled" in events, events)
check("enrolment closed", vid.enrolling() is None)
check("one person", [p["name"] for p in vid.people()] == ["ali"])
v = vid.classify(audio("ali"), V.SR)
check("owner known", v.kind == "known" and v.role == "owner", v.describe())
check("stranger", vid.classify(audio("tv"), V.SR).kind == "stranger")
enroll(vid, "ayse", "family")
v = vid.classify(audio("ayse"), V.SR)
check("family known", v.kind == "known" and v.name == "ayse", v.describe())
check("owner still known", vid.classify(audio("ali"), V.SR).name == "ali")
check("thresholds inside the model band",
      all(V._DEFAULT_PRIOR["floor"] <= p["floor"] < p["sure"] <= V._DEFAULT_PRIOR["sure"] + 0.1
          for p in vid.people()), vid.people())

# persisted
vid2 = V.VoiceID(vid._settings_fn, log=lambda m: None, store=vid._store, model_dir=vid._model_dir)
vid2._emb = FakeEmbedder()
check("store reloads", [p["name"] for p in vid2.people()] == ["ali", "ayse"])

# short sentence: nothing to say about the voice
check("too short", vid.classify(audio("ali", 0.4), V.SR).kind == "none")

# a cold: unsure, then learned once confirmed
v = vid.classify(audio("cold_ali"), V.SR)
check("cold voice is unsure, not a stranger", v.kind == "unsure" and v.name == "ali", v.describe())
for _ in range(4):
    vid.learn(vid.classify(audio("cold_ali"), V.SR))
v = vid.classify(audio("cold_ali"), V.SR)
check("cold voice known after confirmations", v.kind == "known", v.describe())
check("other people unaffected", vid.classify(audio("tv"), V.SR).kind == "stranger")

# forget / role / rename
check("rename", vid.rename("ayse", "Ayşe") and vid.people()[1]["name"] == "Ayşe")
check("role", vid.set_role("Ayşe", "guest") and vid.people()[1]["role"] == "guest")
check("bad role refused", not vid.set_role("Ayşe", "admin"))
check("forget", vid.forget("Ayşe") and len(vid.people()) == 1)
check("forget unknown", not vid.forget("nobody"))

# enrolment while someone else known talks: not mixed in
vid.begin_enroll("ayse", "family")
vid.classify(audio("ali"), V.SR)              # the owner, clearly - skipped
check("owner speech not counted for another's enrolment", vid.enrolling()["seconds"] == 0)
vid.cancel_enroll()

# ── own voice ───────────────────────────────────────────────────────────────
for _ in range(5):
    vid._learn_self(audio("jarvis"))
check("own voice learned", vid.own_voice_known())
v = vid.classify(audio("jarvis"), V.SR)
check("own voice recognised", v.kind == "self", v.describe())
check("is_own_voice", vid.is_own_voice(audio("jarvis"), V.SR) is True)
check("user is not own voice", vid.is_own_voice(audio("ali"), V.SR) is False)
vid.set_voice("other-voice")
check("new assistant voice: not known yet", not vid.own_voice_known())
check("...and not dropped", vid.classify(audio("jarvis"), V.SR).kind != "self")
vid.set_voice("default")
cfg["own_voice"] = False
check("own_voice off: not dropped", vid.classify(audio("jarvis"), V.SR).kind != "self")
cfg["own_voice"] = True

# ── policy ──────────────────────────────────────────────────────────────────
S = {"strangers": "name"}
known = V.Verdict("known", name="ali", role="owner", score=0.8)
fam = V.Verdict("known", name="ayse", role="family", score=0.8)
uns = V.Verdict("unsure", name="ali", role="owner", score=0.45)
stg = V.Verdict("stranger", score=0.1)
own = V.Verdict("self", self_score=0.9)
check("owner: no note", V.decide(known, "open spotify", S, "Jarvis") == (False, ""))
check("family: named note", "ayse" in V.decide(fam, "hi", S, "Jarvis")[1])
d, n = V.decide(uns, "delete the file", S, "Jarvis")
check("unsure: answered with a note", not d and "not certain" in n)
check("own voice dropped", V.decide(own, "hello", S, "Jarvis")[0])
check("stranger without the name dropped", V.decide(stg, "what's the weather", S, "Jarvis")[0])
d, n = V.decide(stg, "Jarvis, what's the weather", S, "Jarvis")
check("stranger with the name answered as guest", not d and "guest" in n)
check("stranger follow-up in an open exchange", not V.decide(stg, "and tomorrow?", S, "Jarvis",
                                                             conversation_open=True)[0])
check("strangers always", not V.decide(stg, "hello", {"strangers": "always"}, "Jarvis")[0])
check("strangers never", V.decide(stg, "Jarvis hello", {"strangers": "never"}, "Jarvis")[0])
check("no verdict: untouched", V.decide(None, "x", S, "Jarvis") == (False, ""))

for said, want in (("Jarvis open it", True), ("jarvis'i aç", True), ("Carvis bak", True),
                   ("Jarvisçim", True), ("open the door", False), ("Harvey", False),
                   ("JARVIS!", True), ("", False)):
    check(f"says_name {said!r}", V.says_name(said, "Jarvis") is want)
check("says_name other names", V.says_name("Friday, lights", "Friday"))
check("says_name dotted name", V.says_name("Jarvis, what time is it", "J.A.R.V.I.S"))
check("says_name dotted name, no", not V.says_name("what time is it", "J.A.R.V.I.S"))
check("says_name two words", V.says_name("hey karen open it", "Karen Bot"))
check("says_name spelled out", V.says_name("J A R V I S open it", "Jarvis"))

# ── its own words coming back (core/echo.echo_of_said) ─────────────────────
from core.echo import echo_of_said  # noqa: E402
said = ["That looks like one walnut, which has about 78 calories.",
        "Let me know if you need anything else, sir."]
for heard, want in (("Let me know if you-", True), ("Sir.", True), ("sir", True),
                    ("anything else, sir", True),
                    ("That looks like one walnut which has about 78 calories", True),
                    ("Yeah", False), ("Open Spotify", False),
                    ("How many calories does a walnut have?", False),
                    ("let me know", False),           # said, but not at the end: a user's words
                    ("", False)):
    check(f"echo_of_said {heard!r}", echo_of_said(heard, said) is want)
check("echo_of_said: nothing said", not echo_of_said("sir", []))
# measured on a clipping microphone: misheard and contracted echoes
check("echo_of_said: contraction", echo_of_said("Sir, I'm an AI system.", ["Sir, I am an AI assistant."]))
check("echo_of_said: misheard end", echo_of_said("Please tell me what none of",
                                                ["Please tell me what you would like"]))
check("echo_of_said: a question about it is not an echo",
      not echo_of_said("what is an AI assistant", ["Sir, I am an AI assistant."]))

# Whisper's garbage (providers/stt_whisper._drop_repetition)
from providers.stt_whisper import _drop_repetition  # noqa: E402
check("whisper: repeated character dropped", _drop_repetition("4." + "点" * 60) == "")
check("whisper: repeated word dropped", _drop_repetition("you " * 12) == "")
check("whisper: normal sentence kept", _drop_repetition("Ha, ha, ha. That was funny.") ==
      "Ha, ha, ha. That was funny.")
check("whisper: Turkish kept", _drop_repetition("İstersen hemen yapalım") == "İstersen hemen yapalım")

# ── live segmenter ──────────────────────────────────────────────────────────
got = []
seg = V.Segmenter(lambda pcm: got.append(len(pcm)))
quiet = (rng.normal(size=1024) * 30).astype(np.int16)
loud = (np.sin(np.arange(1024) / 5.0) * 8000).astype(np.int16)
for _ in range(20):
    seg.feed(quiet)
for _ in range(25):                         # ~1.6 s of speech
    seg.feed(loud)
for _ in range(15):
    seg.feed(quiet)
time.sleep(0.2)
check("segmenter: one sentence", len(got) == 1, got)
for _ in range(6):                          # too short to judge
    seg.feed(loud)
for _ in range(15):
    seg.feed(quiet)
time.sleep(0.2)
check("segmenter: a cough is not a sentence", len(got) == 1, got)

# ── the real model, if present ──────────────────────────────────────────────
real = V.MODEL_DIR / "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
if real.exists():
    e = V.Embedder(real)
    t = np.arange(3 * V.SR) / V.SR
    x = (0.1 * np.sin(2 * np.pi * 150 * t) * (1 + np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    e.embed(x)
    t0 = time.perf_counter()
    out = e.embed(x)
    ms = (time.perf_counter() - t0) * 1000
    check("real model: a voiceprint", out is not None and out.shape == (512,))
    check("real model: unit length", out is not None and abs(np.linalg.norm(out) - 1) < 1e-3)
    check("real model: fast enough to run beside recognition", ms < 150, f"{ms:.0f} ms")
    check("real model: silence is not a voice", e.embed(np.zeros(3 * V.SR, np.float32)) is None)
    print(f"real model: {ms:.0f} ms for 3 s of audio")
    try:
        import torch
        import torchaudio.compliance.kaldi as K
        ref = K.fbank(torch.tensor(x)[None], num_mel_bins=80, dither=0.0,
                      sample_frequency=16000).numpy()
        mine, _ = V.fbank(x)
        check("features match Kaldi's", float(np.abs(mine - ref).mean()) < 1e-3)
    except ImportError:
        pass

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)

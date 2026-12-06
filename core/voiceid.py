"""
core/voiceid.py - who is speaking.

WHAT IT DOES
    Every finished sentence the microphone hears is turned into a voiceprint
    (a speaker embedding: 512 numbers describing the voice, not the words) and
    compared with the people enrolled on this computer and with the assistant's
    own voice. The answer is one of:

        known     an enrolled person, clearly           -> as today
        unsure    most like an enrolled person, but not -> talks normally; a
                  clearly (a cold, a whisper, a noisy      guarded action is
                  room, a bad microphone day)              confirmed on screen
        stranger  nobody enrolled                       -> a guest: answered
                                                           only when it says the
                                                           assistant's name (by
                                                           default), and guarded
                                                           actions are confirmed
                                                           on screen
        self      the assistant's own voice coming back  -> dropped
                  (the speakers)

    Nothing is refused outright on a voice alone. A voice can change and a
    model can be wrong, so the hard cases end at a CONFIRM button on the screen
    - the person at the computer decides - never at a closed door.

NOTHING HERE IS TUNED TO ONE PERSON
    The thresholds start from what the model needs in general (MODEL_PRIORS)
    and are then set per person from that person's own enrolment: how alike
    their own sentences are to each other. Someone whose voice varies a lot
    gets a wider band than someone who always sounds the same. Voices of
    strangers that have been heard raise the bar between "unsure" and
    "stranger", so a sibling who sounds similar is not waved through.

    It keeps following each enrolled voice: every sentence recognised with
    certainty is folded in (a bounded window beside the enrolment, which is
    never overwritten), and an "unsure" sentence the person then confirmed on
    screen is folded in too - that is how a cold voice becomes known.

THE ASSISTANT'S OWN VOICE
    Is learned by listening to what it says (the audio it plays, not the
    microphone), separately for every voice it is set to, without any
    enrolment. That is what keeps it from answering itself.

PRIVACY
    Voiceprints are kept in memory/voices.json on this computer only, are not
    recordings (a voiceprint cannot be played back), and are listed in
    .gitignore. "Forget my voice" deletes them.

THE MODEL
    CAM++ (3D-Speaker, VoxCeleb) as an ONNX file, run with onnxruntime on the
    CPU: about 25 ms for a three-second sentence, run beside speech
    recognition so it adds nothing to the reply time. Downloaded once into
    models/voice/ the first time someone enrols (about 30 MB). Which file and
    where from are settings (voice_id.model_file / model_url).
"""
from __future__ import annotations

import json
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np

_BASE = Path(__file__).resolve().parent.parent
MODEL_DIR = _BASE / "models" / "voice"
STORE = _BASE / "memory" / "voices.json"

SR = 16000
MIN_SPEECH_S = 0.8          # shorter than this says too little about a voice
ENROLL_CHUNK_S = 3.0        # enrolment speech is cut into pieces this long
BASE_KEEP = 24              # enrolment voiceprints kept per person
RECENT_KEEP = 30            # recent, adaptively learned ones
SELF_KEEP = 30
STRANGER_KEEP = 120
ENROLL_TIMEOUT_S = 240

# What each model needs before anything is learned about the people using it:
#   sure    a score this high is the same person for practically everyone
#   floor   below this it is someone else for practically everyone
# Measured per model on speech that is not anyone's on this machine
# (core/_voice_tests.py prints the distribution it rests on). Per-person
# thresholds are derived from enrolment and only ever move inside this band.
MODEL_PRIORS = {
    # Real voices, one sentence against one sentence (cosine): the same person
    # 0.44-0.92 (10th percentile 0.54), two different people -0.23-0.48
    # (90th percentile 0.26). A profile built from 20 s of enrolment scores
    # its own person higher than a single sentence does.
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx": {"sure": 0.55, "floor": 0.30,
                                                          "scale": 1.0},
    "wespeaker_en_voxceleb_resnet34_LM.onnx": {"sure": 0.60, "floor": 0.28,
                                               "scale": 32768.0},
}
_DEFAULT_PRIOR = {"sure": 0.55, "floor": 0.30, "scale": 1.0}


# ─────────────────────────────────────────────────────────────────────────────
#  Features: Kaldi-style log mel filterbank, 80 bins, 25 ms / 10 ms
# ─────────────────────────────────────────────────────────────────────────────
_FRAME, _SHIFT, _NFFT, _MELS = 400, 160, 512, 80
_EPS = float(np.finfo(np.float32).eps)       # Kaldi's floor before the log
_mel_cache: dict = {}


def _mel_bank() -> np.ndarray:
    if "m" in _mel_cache:
        return _mel_cache["m"]

    def mel(f):
        return 1127.0 * np.log(1.0 + np.asarray(f, dtype=np.float64) / 700.0)

    lo, hi = mel(20.0), mel(SR / 2.0)
    centers = np.linspace(lo, hi, _MELS + 2)
    fft_mel = mel(np.arange(_NFFT // 2 + 1) * SR / _NFFT)
    bank = np.zeros((_MELS, _NFFT // 2 + 1), dtype=np.float32)
    for i in range(_MELS):
        l, c, r = centers[i], centers[i + 1], centers[i + 2]
        up = (fft_mel - l) / (c - l)
        down = (r - fft_mel) / (r - c)
        bank[i] = np.maximum(0.0, np.minimum(up, down))
    _mel_cache["m"] = bank
    return bank


_window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(_FRAME) / (_FRAME - 1))) ** 0.85


def fbank(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(features T x 80, log energy per frame) for float32 audio at 16 kHz."""
    x = np.asarray(x, dtype=np.float32)
    if x.size < _FRAME:
        return np.zeros((0, _MELS), np.float32), np.zeros(0, np.float32)
    n = 1 + (x.size - _FRAME) // _SHIFT
    idx = np.arange(_FRAME)[None, :] + _SHIFT * np.arange(n)[:, None]
    fr = x[idx].astype(np.float64)
    fr -= fr.mean(axis=1, keepdims=True)
    energy = np.log(np.maximum((fr * fr).sum(axis=1), 1e-10))
    fr[:, 1:] -= 0.97 * fr[:, :-1]
    fr[:, 0] *= 1.0 - 0.97
    fr *= _window
    spec = np.abs(np.fft.rfft(fr, n=_NFFT)) ** 2
    feats = np.log(np.maximum(spec @ _mel_bank().T.astype(np.float64), _EPS))
    return feats.astype(np.float32), energy.astype(np.float32)


def _speech_frames(energy: np.ndarray) -> np.ndarray:
    """Which frames carry voice: well above the quietest stretch, and not far
    below the loudest. Pauses between words say nothing about a voice."""
    if energy.size == 0:
        return np.zeros(0, bool)
    floor = float(np.percentile(energy, 10))
    top = float(np.percentile(energy, 98))
    thr = max(floor + 2.0, top - 6.0)          # natural log of power: ~9 / ~26 dB
    keep = energy >= thr
    # Close short holes (a stop consonant) so the model sees whole syllables.
    if keep.any():
        k = keep.astype(np.int8)
        k = np.convolve(k, np.ones(9, np.int8), mode="same") > 0
        return k & (energy >= floor + 1.0)
    return keep


def to_float(pcm) -> np.ndarray:
    if isinstance(pcm, (bytes, bytearray, memoryview)):
        return np.frombuffer(bytes(pcm), dtype=np.int16).astype(np.float32) / 32768.0
    a = np.asarray(pcm)
    if a.dtype == np.int16:
        return a.astype(np.float32).reshape(-1) / 32768.0
    return a.astype(np.float32).reshape(-1)


def resample(x: np.ndarray, sr_from: int, sr_to: int = SR) -> np.ndarray:
    if sr_from == sr_to or x.size == 0:
        return x.astype(np.float32)
    n = int(round(x.size * sr_to / sr_from))
    t = np.linspace(0.0, x.size - 1, n)
    return np.interp(t, np.arange(x.size), x).astype(np.float32)


def _unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32).reshape(-1)
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-9 else v


def _cos(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


# ─────────────────────────────────────────────────────────────────────────────
#  The model
# ─────────────────────────────────────────────────────────────────────────────
class Embedder:
    def __init__(self, path: Path):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2          # leave the cores to speech recognition
        opts.log_severity_level = 3
        self.sess = ort.InferenceSession(str(path), sess_options=opts,
                                         providers=["CPUExecutionProvider"])
        self.input = self.sess.get_inputs()[0].name
        prior = MODEL_PRIORS.get(path.name, _DEFAULT_PRIOR)
        meta = self.sess.get_modelmeta().custom_metadata_map or {}
        if "normalize_samples" in meta:
            self.scale = 1.0 if str(meta["normalize_samples"]) == "1" else 32768.0
        else:
            self.scale = prior["scale"]
        self.name = path.name

    def speech_seconds(self, x: np.ndarray) -> float:
        _, e = fbank(x)
        return float(_speech_frames(e).sum()) * _SHIFT / SR

    def embed(self, x: np.ndarray, min_s: float = MIN_SPEECH_S) -> Optional[np.ndarray]:
        """Voiceprint of float audio at 16 kHz, or None if too little speech."""
        feats, energy = fbank(x * self.scale)
        keep = _speech_frames(energy)
        if keep.sum() * _SHIFT / SR < min_s:
            return None
        f = feats[keep]
        f = f - f.mean(axis=0, keepdims=True)
        out = self.sess.run(None, {self.input: f[None, :, :].astype(np.float32)})[0]
        return _unit(out[0])

    def embed_chunks(self, x: np.ndarray, seconds: float = ENROLL_CHUNK_S) -> list[np.ndarray]:
        """Several voiceprints from a long stretch - more evidence per minute."""
        step = int(seconds * SR)
        out = []
        for i in range(0, max(1, x.size - step // 2), step):
            e = self.embed(x[i:i + step + step // 2])
            if e is not None:
                out.append(e)
        return out


# ─────────────────────────────────────────────────────────────────────────────
#  Verdicts
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class Verdict:
    kind: str                      # known | unsure | stranger | self | none
    name: str = ""
    role: str = ""                 # owner | family | guest
    score: float = 0.0
    self_score: float = 0.0
    seconds: float = 0.0
    emb: Optional[np.ndarray] = field(default=None, repr=False)
    person_id: str = ""

    @property
    def trusted(self) -> bool:
        return self.kind == "known"

    def describe(self) -> str:
        if self.kind == "known":
            return f"{self.name} ({self.role}, {self.score:.2f})"
        if self.kind == "unsure":
            return f"probably {self.name} ({self.score:.2f}, not certain)"
        if self.kind == "self":
            return f"my own voice ({self.self_score:.2f})"
        if self.kind == "stranger":
            return f"unknown voice (closest {self.score:.2f})"
        return "not checked"


# ─────────────────────────────────────────────────────────────────────────────
#  The store and the decisions
# ─────────────────────────────────────────────────────────────────────────────
class VoiceID:
    def __init__(self, settings_fn: Callable[[], dict], log: Callable[[str], None] = print,
                 store: Path = STORE, model_dir: Path = MODEL_DIR):
        self._settings_fn = settings_fn
        self._log = log
        self._store = Path(store)
        self._model_dir = Path(model_dir)
        self._lock = threading.RLock()
        self._emb: Optional[Embedder] = None
        self._loading = False
        self.error = ""
        self._doc = self._load()
        self._enroll: Optional[dict] = None
        self.on_event: Optional[Callable[[str, dict], None]] = None
        self._self_buf: list[np.ndarray] = []
        self._self_buf_s = 0.0
        self._self_last = 0.0
        self.voice_key = "default"

    # ── settings / model ─────────────────────────────────────────────────────
    def settings(self) -> dict:
        try:
            return self._settings_fn() or {}
        except Exception:
            return {}

    def _model_path(self) -> Path:
        return self._model_dir / str(self.settings().get("model_file") or
                                     "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx")

    @property
    def prior(self) -> dict:
        return MODEL_PRIORS.get(self._model_path().name, _DEFAULT_PRIOR)

    def model_present(self) -> bool:
        p = self._model_path()
        return p.exists() and p.stat().st_size > 1_000_000

    def ready(self) -> bool:
        return self._emb is not None

    def load(self) -> bool:
        """Load the model if it is on disk. Cheap to call again."""
        if self._emb is not None:
            return True
        if not self.model_present():
            return False
        with self._lock:
            if self._emb is None:
                try:
                    self._emb = Embedder(self._model_path())
                    self.error = ""
                except Exception as e:
                    self.error = f"{type(e).__name__}: {e}"
                    self._log(f"[VoiceID] model could not be loaded: {self.error}")
                    return False
        return True

    def ensure_model(self, done: Optional[Callable[[bool, str], None]] = None) -> str:
        """Model on disk and loaded; downloads it in the background if needed.
        Returns "ready", "downloading" or "failed: ..."."""
        if self.load():
            return "ready"
        if self._loading:
            return "downloading"
        url = str(self.settings().get("model_url") or "")
        if not url:
            return "failed: no model_url set"
        self._loading = True

        def run():
            ok, why = False, ""
            try:
                ok, why = self._download(url, self._model_path())
                if ok:
                    ok = self.load()
                    why = "" if ok else self.error
            finally:
                self._loading = False
            self._log(f"[VoiceID] model {'ready' if ok else 'download failed: ' + why}")
            if done:
                try:
                    done(ok, why)
                except Exception:
                    pass

        threading.Thread(target=run, daemon=True, name="voiceid-model").start()
        return "downloading"

    def _download(self, url: str, dest: Path) -> tuple[bool, str]:
        import requests
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        try:
            with requests.get(url, stream=True, timeout=30) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        f.write(chunk)
            if part.stat().st_size < 1_000_000:
                return False, f"the file is only {part.stat().st_size} bytes"
            part.replace(dest)
            return True, ""
        except Exception as e:
            try:
                part.unlink()
            except Exception:
                pass
            return False, f"{type(e).__name__}: {e}"

    # ── store ────────────────────────────────────────────────────────────────
    def _load(self) -> dict:
        try:
            d = json.loads(self._store.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d.setdefault("people", [])
                d.setdefault("self", {})
                d.setdefault("strangers", [])
                return d
        except Exception:
            pass
        return {"version": 1, "people": [], "self": {}, "strangers": []}

    def _save(self) -> None:
        try:
            self._store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._store.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._doc, separators=(",", ":")), encoding="utf-8")
            tmp.replace(self._store)
        except Exception as e:
            self._log(f"[VoiceID] could not save voices: {e}")

    def people(self) -> list[dict]:
        with self._lock:
            return [{"id": p["id"], "name": p["name"], "role": p["role"],
                     "samples": len(p.get("base", [])) + len(p.get("recent", [])),
                     "sure": round(self._sure(p), 2), "floor": round(self._floor(p), 2)}
                    for p in self._doc["people"]]

    def has_people(self) -> bool:
        return bool(self._doc["people"])

    def _find(self, name: str) -> Optional[dict]:
        key = (name or "").strip().lower()
        for p in self._doc["people"]:
            if p["name"].lower() == key or p["id"] == name:
                return p
        return None

    def forget(self, name: str) -> bool:
        with self._lock:
            p = self._find(name)
            if p is None:
                return False
            self._doc["people"].remove(p)
            self._save()
            return True

    def set_role(self, name: str, role: str) -> bool:
        with self._lock:
            p = self._find(name)
            if p is None or role not in ("owner", "family", "guest"):
                return False
            p["role"] = role
            self._save()
            return True

    def rename(self, name: str, new: str) -> bool:
        with self._lock:
            p = self._find(name)
            if p is None or not new.strip():
                return False
            p["name"] = new.strip()
            self._save()
            return True

    # ── thresholds, per person ───────────────────────────────────────────────
    def _sure(self, p: dict) -> float:
        """Above this the sentence is this person. From how alike their own
        enrolment pieces are: mean - 2 sd of their self-similarity, kept inside
        the model's band."""
        sims = p.get("self_sims") or []
        pr = self.prior
        if len(sims) < 3:
            return pr["sure"]
        m, s = float(np.mean(sims)), float(np.std(sims))
        return float(min(pr["sure"] + 0.10, max(pr["floor"] + 0.15, m - 2.0 * s, pr["sure"] - 0.10)))

    def _floor(self, p: dict) -> float:
        """Below this it is not this person at all. Raised by strangers that
        have scored high against this person."""
        pr = self.prior
        lo = pr["floor"]
        st = [s for pid, s in self._doc.get("strangers", []) if pid == p["id"]]
        if len(st) >= 5:
            lo = max(lo, float(np.percentile(st, 90)) + 0.03)
        return float(min(lo, self._sure(p) - 0.08))

    def _score(self, p: dict, e: np.ndarray) -> float:
        base = [np.asarray(v, np.float32) for v in p.get("base", [])]
        rec = [np.asarray(v, np.float32) for v in p.get("recent", [])]
        allv = base + rec
        if not allv:
            return -1.0
        cen = _unit(np.mean(np.asarray(base or allv), axis=0))
        sims = sorted((_cos(e, v) for v in allv), reverse=True)
        top = float(np.mean(sims[:3]))
        return max(_cos(e, cen), top)

    def _self_score(self, e: np.ndarray) -> tuple[float, float]:
        """(score, threshold) of the closer of the two versions of the
        assistant's voice: as played, and as this room returns it."""
        best = (-1.0, 2.0)
        for key in (self.voice_key, self.voice_key + "|room"):
            sc, thr = self._slot_score(key, e)
            if sc - thr > best[0] - best[1]:
                best = (sc, thr)
        return best

    def _slot_score(self, key: str, e: np.ndarray) -> tuple[float, float]:
        s = self._doc.get("self", {}).get(key) or {}
        vs = [np.asarray(v, np.float32) for v in s.get("v", [])]
        if len(vs) < 3:
            return -1.0, 2.0
        arr = np.asarray(vs)
        total = arr.sum(axis=0)
        cen = _unit(total)
        sims = [_cos(a, _unit(total - a)) for a in arr]      # each against the others
        thr = max(self.prior["floor"] + 0.15, float(np.mean(sims) - 3.0 * np.std(sims)))
        return _cos(e, cen), thr

    # ── classification ───────────────────────────────────────────────────────
    def classify(self, pcm, sr: int = SR) -> Verdict:
        """Who said this. Safe to call from any thread; never raises."""
        try:
            if not self.load():
                return Verdict("none")
            x = to_float(pcm)
            if sr != SR:
                x = resample(x, sr)
            e = self._emb.embed(x)
            if e is None:
                return Verdict("none")
            seconds = self._emb.speech_seconds(x)
            with self._lock:
                v = self._judge(e, seconds)
                if self._enroll is not None and v.kind != "self":
                    self._feed_enroll(x, v)
                elif v.kind == "known" and self.settings().get("adapt", True) and seconds >= 2.0:
                    self._adapt(v.person_id, e)
                elif v.kind == "stranger" and v.person_id:
                    self._doc["strangers"].append([v.person_id, round(v.score, 3)])
                    del self._doc["strangers"][:-STRANGER_KEEP]
                    self._save()
            return v
        except Exception as ex:
            self._log(f"[VoiceID] {type(ex).__name__}: {ex}")
            return Verdict("none")

    def _judge(self, e: np.ndarray, seconds: float) -> Verdict:
        self_s, self_thr = self._self_score(e)
        best, best_s = None, -1.0
        for p in self._doc["people"]:
            s = self._score(p, e)
            if s > best_s:
                best, best_s = p, s
        own = self.settings().get("own_voice", True)
        if own and self_s >= self_thr and self_s > best_s + 0.05:
            return Verdict("self", score=best_s, self_score=self_s, seconds=seconds, emb=e)
        if best is None:
            return Verdict("none", self_score=self_s, seconds=seconds, emb=e)
        common = dict(name=best["name"], role=best["role"], score=best_s, self_score=self_s,
                      seconds=seconds, emb=e, person_id=best["id"])
        if best_s >= self._sure(best):
            return Verdict("known", **common)
        if best_s >= self._floor(best):
            return Verdict("unsure", **common)
        return Verdict("stranger", **common)

    def _adapt(self, pid: str, e: np.ndarray) -> None:
        for p in self._doc["people"]:
            if p["id"] == pid:
                p.setdefault("recent", []).append([round(float(x), 5) for x in e])
                del p["recent"][:-RECENT_KEEP]
                p["updated"] = time.time()
                self._save()
                return

    def learn(self, v: Verdict) -> bool:
        """An unsure sentence was then confirmed by the person on screen: it was
        them after all (a cold, a different microphone). Remember it."""
        if v is None or v.emb is None or not v.person_id:
            return False
        with self._lock:
            self._adapt(v.person_id, v.emb)
        self._log(f"[VoiceID] learned a new sample of {v.name}'s voice")
        return True

    # ── enrolment ────────────────────────────────────────────────────────────
    def begin_enroll(self, name: str, role: str = "owner") -> dict:
        name = (name or "").strip() or "owner"
        if role not in ("owner", "family", "guest"):
            role = "owner"
        with self._lock:
            self._enroll = {"name": name, "role": role, "audio": [], "seconds": 0.0,
                            "started": time.monotonic()}
        need = float(self.settings().get("enroll_seconds", 20))
        return {"name": name, "role": role, "seconds": need}

    def enrolling(self) -> Optional[dict]:
        en = self._enroll
        if en and time.monotonic() - en["started"] > ENROLL_TIMEOUT_S:
            self._enroll = None
            self._event("enroll_timeout", {"name": en["name"], "seconds": en["seconds"]})
            return None
        return en

    def cancel_enroll(self) -> bool:
        had = self._enroll is not None
        self._enroll = None
        return had

    def _feed_enroll(self, x: np.ndarray, v: Verdict) -> None:
        en = self.enrolling()
        if en is None:
            return
        # Someone else already enrolled, clearly: not the person being enrolled.
        if v.kind == "known" and v.name.lower() != en["name"].lower():
            return
        en["audio"].append(x)
        en["seconds"] += v.seconds
        need = float(self.settings().get("enroll_seconds", 20))
        self._event("enroll_progress", {"name": en["name"], "seconds": round(en["seconds"], 1),
                                        "need": need})
        if en["seconds"] >= need:
            self._finish_enroll(en)

    def _finish_enroll(self, en: dict) -> None:
        self._enroll = None
        embs: list[np.ndarray] = []
        for x in en["audio"]:
            embs.extend(self._emb.embed_chunks(x))
        if len(embs) < 3:
            self._event("enroll_failed", {"name": en["name"],
                                          "why": "not enough clear speech was heard"})
            return
        # Each piece against the centroid of the OTHER pieces: against a centroid
        # that contains itself every piece looks closer than a new sentence will.
        arr = np.asarray(embs)
        total = arr.sum(axis=0)
        sims = [_cos(e, _unit(total - e)) for e in arr]
        old = self._find(en["name"])
        p = old or {"id": uuid.uuid4().hex[:10], "name": en["name"], "created": time.time()}
        p.update({"role": en["role"], "base": [[round(float(x), 5) for x in e] for e in embs[-BASE_KEEP:]],
                  "recent": [] if old is None else old.get("recent", []),
                  "self_sims": [round(s, 4) for s in sims], "updated": time.time()})
        if old is None:
            self._doc["people"].append(p)
        self._save()
        self._event("enrolled", {"name": p["name"], "role": p["role"], "samples": len(embs),
                                 "sure": round(self._sure(p), 2)})

    def _event(self, kind: str, data: dict) -> None:
        self._log(f"[VoiceID] {kind}: {data}")
        cb = self.on_event
        if cb:
            try:
                cb(kind, data)
            except Exception:
                pass

    # ── the assistant's own voice ────────────────────────────────────────────
    def note_own_voice(self, pcm, sr: int, room: bool = False) -> None:
        """A slice of the assistant's voice: as played (room=False), or as the
        microphone hears it through this room's speakers (room=True) - the
        same voice, coloured by the speaker and the room, and that coloured
        version is what an echo sounds like. Collected into ~4 s stretches and
        learned in the background until well known; then a sample now and
        then follows small changes."""
        try:
            if not self.settings().get("own_voice", True) or not self.model_present():
                return
            key = self.voice_key + ("|room" if room else "")
            s = self._doc.get("self", {}).get(key) or {}
            known = len(s.get("v", [])) >= SELF_KEEP
            bufs = self.__dict__.setdefault("_self_bufs", {})
            buf = bufs.setdefault(key, {"x": [], "s": 0.0, "last": 0.0})
            if known and time.monotonic() - buf["last"] < 600:
                return
            x = to_float(pcm)
            if sr != SR:
                x = resample(x, sr)
            buf["x"].append(x)
            buf["s"] += x.size / SR
            if buf["s"] < 4.0:
                return
            data = np.concatenate(buf["x"])
            buf["x"], buf["s"], buf["last"] = [], 0.0, time.monotonic()
            threading.Thread(target=self._learn_self, args=(data, key), daemon=True,
                             name="voiceid-self").start()
        except Exception:
            pass

    def _learn_self(self, x: np.ndarray, key: str = "") -> None:
        if not self.load():
            return
        e = self._emb.embed(x)
        if e is None:
            return
        with self._lock:
            slot = self._doc.setdefault("self", {}).setdefault(key or self.voice_key, {"v": []})
            slot["v"].append([round(float(v), 5) for v in e])
            del slot["v"][:-SELF_KEEP]
            self._save()

    def set_voice(self, key: str) -> None:
        """The assistant's voice was changed: learn the new one separately."""
        self.voice_key = (key or "default").strip() or "default"
        self.__dict__["_self_bufs"] = {}

    def own_voice_known(self) -> bool:
        slots = self._doc.get("self", {})
        return any(len((slots.get(k) or {}).get("v", [])) >= 3
                   for k in (self.voice_key, self.voice_key + "|room"))

    def is_own_voice(self, pcm, sr: int = SR, min_s: float = MIN_SPEECH_S) -> Optional[bool]:
        """Quick check used while deciding an interruption: is this our voice?
        None when it cannot tell (too short, voice not learned yet)."""
        try:
            if not self.own_voice_known() or not self.load():
                return None
            x = to_float(pcm)
            if sr != SR:
                x = resample(x, sr)
            e = self._emb.embed(x, min_s)
            if e is None:
                return None
            s, thr = self._self_score(e)
            return s >= thr
        except Exception:
            return None


# ─────────────────────────────────────────────────────────────────────────────
#  Policy: what a verdict means for one sentence
# ─────────────────────────────────────────────────────────────────────────────
def says_name(text: str, name: str) -> bool:
    """Did the sentence address the assistant by name? Tolerant of the ways a
    recogniser spells a name it does not know (Jarvis, Jarvisi, Carvis...)."""
    import re
    import unicodedata

    def norm(s):
        s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
        return re.sub(r"[^a-z0-9 ]+", " ", s)

    # "J.A.R.V.I.S", "Jarvis", "jarvis-ai": the letters, not how they are written.
    compact = re.sub(r"[^a-z0-9]+", "", norm(name))
    parts = [p for p in norm(name).split() if len(p) >= 3]
    names = {compact} | ({parts[0]} if parts and len(parts[0]) < len(compact) else set())
    names.discard("")
    if not names:
        return False
    words = norm(text).split()
    if not words:
        return False
    import difflib
    for n in names:
        if n in "".join(words):
            return True
        for w in words:
            if w.startswith(n) or (n.startswith(w) and len(w) >= max(4, len(n) - 1)):
                return True
            if len(w) >= 4 and difflib.SequenceMatcher(None, w[:len(n) + 1], n).ratio() >= 0.8:
                return True
    return False


def decide(v: Verdict, text: str, settings: dict, assistant_name: str,
           conversation_open: bool = False) -> tuple[bool, str]:
    """(drop, note for the model). `conversation_open`: a stranger already
    addressed the assistant a moment ago, so a follow-up without the name is
    still part of that exchange."""
    if v is None or v.kind == "none":
        return False, ""
    if v.kind == "self":
        return True, ""
    if v.kind == "known":
        if v.role == "owner":
            return False, ""
        return False, (f"[SPEAKER: {v.name}, {v.role} - recognised by voice. Address them by "
                       f"name. Their own requests are fine; another person's private messages, "
                       f"email, files and memory are not theirs to read.]")
    if v.kind == "unsure":
        return False, (f"[SPEAKER: probably {v.name}, but the voice was not certain (a cold, "
                       f"noise, distance). Talk normally. Sensitive actions will ask for a "
                       f"confirmation on screen by themselves - do not ask for it yourself.]")
    # stranger
    policy = settings.get("strangers", "name")
    if policy == "never":
        return True, ""
    if policy == "name" and not conversation_open and not says_name(text, assistant_name):
        return True, ""
    return False, ("[SPEAKER: an unknown voice - a guest, not the owner. Be friendly and "
                   "helpful with general things (questions, weather, music, time). Do not "
                   "read out or act on the owner's private data - messages, email, files, "
                   "memories. Sensitive actions will ask the owner to confirm on screen.]")


class Segmenter:
    """Cuts a live microphone stream into sentences, for an engine that does
    not (Gemini Live streams the audio itself and never hands it back). Only
    the guarded-action check uses the result there: the audio has already
    gone to the model, so nothing can be held back."""

    def __init__(self, on_sentence: Callable[[bytes], None], sr: int = SR):
        self._cb, self._sr = on_sentence, sr
        self._levels: list[float] = []
        self._buf: list[bytes] = []
        self._speech_s = 0.0
        self._quiet_s = 0.0

    def feed(self, block) -> None:
        try:
            x = np.asarray(block, dtype=np.int16).reshape(-1)
            if x.size == 0:
                return
            sec = x.size / self._sr
            rms = float(np.sqrt(np.mean((x.astype(np.float32) / 32768.0) ** 2)))
            self._levels.append(rms)
            del self._levels[:-150]
            floor = float(np.percentile(self._levels, 10)) if len(self._levels) >= 8 else rms
            voiced = rms > max(floor * 3.0, 0.006)
            if voiced:
                self._buf.append(x.tobytes())
                self._speech_s += sec
                self._quiet_s = 0.0
            elif self._buf:
                self._buf.append(x.tobytes())
                self._quiet_s += sec
                if self._quiet_s >= 0.7:
                    pcm, speech = b"".join(self._buf), self._speech_s
                    self._buf, self._speech_s, self._quiet_s = [], 0.0, 0.0
                    if speech >= 1.0:
                        threading.Thread(target=self._cb, args=(pcm,), daemon=True,
                                         name="voiceid-live").start()
            if self._speech_s > 15.0:                 # a monologue: judge it in pieces
                pcm = b"".join(self._buf)
                self._buf, self._speech_s, self._quiet_s = [], 0.0, 0.0
                threading.Thread(target=self._cb, args=(pcm,), daemon=True,
                                 name="voiceid-live").start()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
#  One per process
# ─────────────────────────────────────────────────────────────────────────────
_inst: Optional[VoiceID] = None


def get() -> Optional[VoiceID]:
    return _inst


def start(log: Callable[[str], None] = print) -> VoiceID:
    global _inst
    if _inst is None:
        from memory.config_manager import get_voice_id
        _inst = VoiceID(get_voice_id, log=log)
        if _inst.model_present():
            threading.Thread(target=_inst.load, daemon=True, name="voiceid-load").start()
    return _inst

"""Tests for core/aec.py - run: python core/_aec_tests.py

Speech-like test signals are made here (noise shaped by moving formants, cut
into syllables), so nothing needs to be downloaded. Rooms are simulated: a
delay, a decaying impulse response, a gain, background noise, and clocks
that disagree.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import aec as A  # noqa: E402

PASS = FAIL = 0
SR = A.SR


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


def voice(seconds: float, pitch: float, seed: int, level: float = 0.1) -> np.ndarray:
    """Syllables: a pulse train at `pitch` through two resonances, with gaps."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    f0 = pitch * (1 + 0.08 * np.sin(2 * np.pi * 0.7 * t))
    phase = np.cumsum(f0 / SR)
    src = (np.mod(phase, 1.0) < 0.08).astype(np.float64) + rng.normal(size=n) * 0.05
    out = np.zeros(n)
    for f, bw in ((rng.uniform(500, 800), 80), (rng.uniform(1200, 2200), 120)):
        r = np.exp(-np.pi * bw / SR)
        a1, a2 = -2 * r * np.cos(2 * np.pi * f / SR), r * r
        y = np.zeros(n)
        for i in range(2, n):
            y[i] = src[i] - a1 * y[i - 1] - a2 * y[i - 2]
        out += y
    env = np.zeros(n)
    i = 0
    while i < n:
        syl = int(rng.uniform(0.12, 0.3) * SR)
        env[i:i + syl] = np.hanning(min(syl, n - i))
        i += syl + int(rng.uniform(0.02, 0.15) * SR)
    out *= env
    return (out / (np.sqrt(np.mean(out ** 2)) + 1e-9) * level).astype(np.float32)


JARVIS = voice(14.0, 110, 1)
USER = voice(3.0, 190, 2, level=0.12)
rng = np.random.default_rng(3)


def room(gain, delay_s, rir_ms, noise):
    rir = np.zeros(int(rir_ms * 16))
    rir[0] = 1.0
    rir[1:] = rng.normal(size=rir.size - 1) * np.exp(-np.arange(1, rir.size) / (rir.size / 4)) * 0.3
    echo = np.convolve(JARVIS, rir)[:JARVIS.size] * gain
    d = int(delay_s * SR)
    echo = np.concatenate([np.zeros(d), echo])[:JARVIS.size]
    return echo + rng.normal(size=JARVIS.size) * noise


def run(mic, offset_s=0.0, barge_at=None, user_gain=1.0):
    mic = mic.copy()
    if barge_at is not None:
        b = int(barge_at * SR)
        k = min(USER.size, mic.size - b)
        mic[b:b + k] += USER[:k] * user_gain
    c = A.EchoCanceller()
    bi = A.BargeIn(1024 / SR)
    t0 = c._t0 + 1.0
    fed, out, trig, cost = 0, np.zeros(mic.size, np.float32), [], 0.0
    blocks = 0
    for i in range(0, mic.size - 1024, 1024):
        while fed < min(mic.size, i + 8000):
            c.add_reference((JARVIS[fed:fed + 3200] * 32767).astype(np.int16).tobytes(), SR, t0 + fed / SR)
            fed += 3200
        c._last_ref = t0 + mic.size / SR
        blk = (np.clip(mic[i:i + 1024], -1, 1) * 32767).astype(np.int16)
        tt = time.perf_counter()
        e = c.process(blk, t0 + i / SR + offset_s)
        cost += time.perf_counter() - tt
        blocks += 1
        out[i:i + 1024] = e
        echo, _ = c.last_levels(1024)
        raw, ref = c.raw_levels(1024)
        if bi.feed(e, echo, raw, ref, c.coupling, c.reliable) is not None:
            trig.append(i / SR)
    return c, out, trig, cost / blocks * 1000


def erle(mic, out, a, b):
    s = slice(int(a * SR), int(b * SR))
    return 10 * np.log10(np.mean(mic[s] ** 2) / max(np.mean(out[s] ** 2), 1e-12))


# ── a desk: cancels, finds the delay, no false alarms ────────────────────────
mic = room(0.3, 0.10, 120, 0.002)
c, out, trig, ms = run(mic)
e = erle(mic, out, 6, 14)
check("desk: echo cancelled", e > 10, f"{e:.1f} dB")
check("desk: delay found", abs(c.delay - 0.10) < 0.01, c.delay)
check("desk: never interrupts itself", trig == [], trig)
check("desk: cheap", ms < 8, f"{ms:.2f} ms/block")
print(f"desk: {e:.1f} dB cancelled, {ms:.2f} ms per 64 ms block")

# Real audio callbacks arrive late by up to ~50 ms (measured). Stamped with the
# clock at the callback, the filter learned nothing (0.1 dB); stamped by
# mic_time() - samples counted, the clock only for drift - it cancels as usual.
def run_jitter(mic, jitter):
    c = A.EchoCanceller()
    t0 = c._t0 + 1.0
    rj = np.random.default_rng(5)
    for k in range(-300, 0):                      # the microphone was already running
        c.mic_time(1024, t0 + k * 1024 / SR + rj.uniform(0, jitter))
    fed, out = 0, np.zeros(mic.size, np.float32)
    for i in range(0, mic.size - 1024, 1024):
        while fed < min(mic.size, i + 8000):
            c.add_reference((JARVIS[fed:fed + 3200] * 32767).astype(np.int16).tobytes(), SR, t0 + fed / SR)
            fed += 3200
        c._last_ref = t0 + mic.size / SR
        t = c.mic_time(1024, t0 + i / SR + rj.uniform(0, jitter))
        out[i:i + 1024] = c.process((np.clip(mic[i:i + 1024], -1, 1) * 32767).astype(np.int16), t)
    return out


mic = room(0.3, 0.10, 120, 0.002)
e_j = erle(mic, run_jitter(mic, 0.05), 6, 14)
# Steady stamps give ~14 dB here; late callbacks ~8 dB (the clock still wobbles
# by a fraction of a millisecond). Before mic_time() this was ~0 dB.
check("late callbacks: still cancelled", e_j > 6, f"{e_j:.1f} dB")
print(f"late callbacks (50 ms jitter): {e_j:.1f} dB cancelled")

# clocks disagree by 60 ms: the measured delay follows
c, out, trig, _ = run(room(0.3, 0.10, 120, 0.002), offset_s=0.06)
check("offset clocks: delay includes the offset", abs(c.delay - 0.16) < 0.01, c.delay)
check("offset clocks: no false alarm", trig == [], trig)

# loud and reverberant: still no false alarms
c, out, trig, _ = run(room(0.8, 0.30, 250, 0.004))
check("loud room: never interrupts itself", trig == [], trig)

# ── interruptions ────────────────────────────────────────────────────────────
# "loud": the speakers return 40 % of their level to the microphone, and the
# person raises their voice over them, as people do. Talking over speakers that
# are louder at the microphone than the person is not detected - by design: in
# that room no decision is better than a guess.
for name, args, ug in (("desk", (0.2, 0.10, 120, 0.002), 1.0),
                       ("quiet laptop", (0.08, 0.05, 60, 0.001), 1.0),
                       ("headphones", (0.01, 0.05, 30, 0.001), 1.0),
                       ("loud", (0.4, 0.25, 200, 0.003), 2.0)):
    _, _, trig, _ = run(room(*args), barge_at=8.0, user_gain=ug)
    first = next((t for t in trig if t >= 8.0), None)
    early = [t for t in trig if t < 8.0]
    # A reverberant room that returns 40 % of the playback is slow to clear:
    # the canceller has to re-learn under the person's voice. Measured ~2.6 s;
    # the bar records that honestly rather than pretending otherwise.
    limit = 3.0 if name == "loud" else 1.2
    check(f"{name}: hears the person", first is not None and first - 8.0 < limit,
          f"{trig}")
    check(f"{name}: not before they spoke", not early, early)
    if first is not None:
        print(f"{name}: interrupted after {first - 8.0:.2f} s")

# ── bookkeeping ──────────────────────────────────────────────────────────────
c = A.EchoCanceller()
now = time.time()
c.add_reference(np.full(16000, 8000, np.int16).tobytes(), 16000, now)
check("active while playing", c.active(now + 0.5))
check("inactive later", not c.active(now + 3.0))
c.cut(now + 0.5)
idx = int(round((now + 0.7 - c._t0) * SR))
check("cut: what was never heard is forgotten", float(np.abs(c._get(idx, 1000)).max()) == 0.0)
check("cut: what was heard is kept", float(np.abs(c._get(int(round((now + 0.1 - c._t0) * SR)), 100)).max()) > 0)
blk = (np.ones(1024) * 1000).astype(np.int16)
fresh = A.EchoCanceller()
check("nothing playing: passed through", np.allclose(fresh.process(blk, time.time()), blk / 32768.0))
check("24 kHz reference resampled", A._resample(np.ones(2400, np.float32), 24000).size == 1600)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)

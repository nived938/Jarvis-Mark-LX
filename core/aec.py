"""
core/aec.py - taking the assistant's own voice out of the microphone.

WHY
    On speakers the microphone hears the assistant. Until now the answer was to
    stop listening while it talks, which also meant it could not be
    interrupted. Here the sound that was sent to the speakers is subtracted
    from the microphone, so what remains is the room - and the person in it.

HOW
    An adaptive filter learns the path from the speaker to the microphone
    (the room, the volume, the distance) and predicts the echo of everything
    played; the prediction is subtracted. It is a partitioned-block
    frequency-domain filter (the method in speex and WebRTC), 16 kHz, blocks
    of 16 ms, 256 ms of room. Nothing is tuned to a room: it learns this one
    within a sentence or two and keeps learning when the volume or the
    microphone changes.

    The two clocks do not agree to the millisecond (the speakers' buffer, the
    microphone's), so the bulk delay between them is measured from the audio
    itself (generalised cross-correlation) and the filter is placed on it.

    While the person talks over the assistant the filter stops learning - it
    would otherwise learn to cancel them.

WHAT IT COSTS
    About 1-2 ms of arithmetic per 64 ms microphone block, and only while
    something has recently been played. Nothing is buffered or delayed: a
    block comes out the moment it goes in, so a reply is not one millisecond
    later than without it.

THE INTERRUPTION DECISION (BargeIn)
    After cancellation, what is left during pure echo is a small residual.
    Speech is called when the residual stays clearly above what this room
    leaves behind for about a third of a second. When the assistant's own
    voice is known (core/voiceid), a candidate that sounds like the assistant
    is rejected, so the leftover of a loud sentence cannot interrupt it.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Optional

import numpy as np

SR = 16000
BLOCK = 256                       # 16 ms
PARTS = 16                        # 16 x 16 ms = 256 ms of room
RING_S = 8.0                      # reference kept this long
DELAY_MIN_S, DELAY_MAX_S = -0.15, 0.60   # the clocks may disagree this much
ACTIVE_FOR_S = 1.5                # cancel this long after the last sound played
ECHO_PCT = 90                     # the room's return: this percentile of recent playback
DELAY_SPAN = int(0.15 * SR)       # the echo bound also looks this far either side


def _resample(x: np.ndarray, sr_from: int) -> np.ndarray:
    if sr_from == SR or x.size == 0:
        return x
    n = int(round(x.size * SR / sr_from))
    return np.interp(np.linspace(0, x.size - 1, n), np.arange(x.size), x).astype(np.float32)


class EchoCanceller:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ring = np.zeros(int(RING_S * SR), np.float32)
        self._t0 = time.time()                 # wall time of ring sample 0 (absolute index 0)
        self._written_to = 0                   # absolute index after the last written sample
        self._last_ref = 0.0                   # wall time the last audible sample ends
        self.delay = 0.08                      # bulk delay mic-after-reference, seconds; measured
        self._delay_hist: deque = deque(maxlen=5)
        self._delay_conf = 0.0
        self._mic_hist: deque = deque(maxlen=int(1.2 * SR / BLOCK))
        self._mic_hist_t: deque = deque(maxlen=int(1.2 * SR / BLOCK))
        self._since_check = 0
        self.reset_filter()
        self._blk_echo = self._blk_err = 0.0
        self._clock_anchor: Optional[float] = None
        self._clock_count = 0
        self._clock_offsets: deque = deque(maxlen=256)   # ~16 s of blocks
        # quality
        self.erle_db = 0.0                     # echo return loss enhancement, smoothed
        self._erle_n = 0
        self.dt = False                        # double talk on the last block
        # How loud the room returns what is played, as POWER: microphone power
        # (less the room's own noise) per unit of what is sounding right now,
        # the MEDIAN over the last seconds of real playback. Learned only while
        # something clearly plays, and not just after an interruption.
        #  - A median, so a person talking over less than half of an answer
        #    does not move it, and it can not jump: an earlier least-squares
        #    fit fell to zero the moment someone talked in the assistant's
        #    pauses (the playback and the microphone then moved in opposite
        #    directions), and the next answer interrupted itself.
        #  - Noise subtracted, so quiet speakers in a noisy room are not
        #    mistaken for a loud echo (the 98th percentile of level ratios
        #    before that took the room's noise and the user's own voice for
        #    echo - and then nothing could interrupt at all).
        self._ratios: deque = deque(maxlen=int(8.0 * SR / BLOCK))   # ~8 s of playback
        self._noise_p: deque = deque(maxlen=int(6.0 * SR / BLOCK))  # mic power, nothing playing
        self._learn_after = 0.0                # wall time: no learning before (after a cut)
        self._added = 0                        # ratios learned in the last process() call
        # Is the microphone clipping while the assistant talks (speakers so
        # loud it saturates)? Then no person can be heard over it at all.
        self._clip: deque = deque(maxlen=24)   # (clipped samples, samples) per call, ~1.5 s
        self._conv_at = -1e9                   # last time the filter was converged
        self._blk_raw = self._blk_ref = 0.0
        self._blk_peak = 0.0
        self._hold = 0.0                       # playback power still ringing in the room
        self._ref_p_prev = 0.0

    # ── filter state ─────────────────────────────────────────────────────────
    def reset_filter(self) -> None:
        n = BLOCK + 1
        # Two filters (the speex / MDF arrangement): the background one learns
        # from every block; the foreground one, whose output is used, takes
        # its coefficients only while it is doing better. Someone talking over
        # the assistant drags the background filter off - it is then simply
        # not copied, and the foreground keeps cancelling the room.
        self._W = np.zeros((PARTS, n), np.complex128)      # background (adapting)
        self._Wf = np.zeros((PARTS, n), np.complex128)     # foreground (used)
        self._eb = self._ef = 1e-8                          # smoothed error powers
        self._X = np.zeros((PARTS, n), np.complex128)
        self._prev_ref = np.zeros(BLOCK, np.float64)
        self._P = np.full(n, 1e-6)

    # ── reference ────────────────────────────────────────────────────────────
    def add_reference(self, pcm, sr: int, at: float) -> None:
        """What is being played, and the wall time (time.time) it becomes
        audible. Called from the playback path; never raises."""
        try:
            x = np.frombuffer(bytes(pcm), np.int16).astype(np.float32) / 32768.0 \
                if isinstance(pcm, (bytes, bytearray, memoryview)) else \
                np.asarray(pcm, np.float32).reshape(-1) / (32768.0 if np.asarray(pcm).dtype == np.int16 else 1.0)
            x = _resample(x, sr)
            with self._lock:
                start = int(round((at - self._t0) * SR))
                n = self._ring.size
                if start < self._written_to - n:
                    return
                if start > self._written_to:          # a gap: silence was played
                    self._put(self._written_to, np.zeros(min(start - self._written_to, n), np.float32))
                self._put(start, x)
                self._written_to = max(self._written_to, start + x.size)
                self._last_ref = max(self._last_ref, at + x.size / SR)
        except Exception:
            pass

    def _put(self, start: int, x: np.ndarray) -> None:
        n = self._ring.size
        if x.size >= n:
            x, start = x[-n:], start + x.size - n
        i = start % n
        k = min(x.size, n - i)
        self._ring[i:i + k] = x[:k]
        if k < x.size:
            self._ring[:x.size - k] = x[k:]

    def _get(self, start: int, count: int) -> np.ndarray:
        """Reference samples [start, start+count) by absolute index; zeros
        where nothing (or something too old) is known."""
        n = self._ring.size
        out = np.zeros(count, np.float32)
        lo, hi = max(start, self._written_to - n), min(start + count, self._written_to)
        if hi <= lo:
            return out
        i = lo % n
        k = hi - lo
        a = min(k, n - i)
        out[lo - start:lo - start + a] = self._ring[i:i + a]
        if a < k:
            out[lo - start + a:hi - start] = self._ring[:k - a]
        return out

    def cut(self, after: Optional[float] = None) -> None:
        """Playback was stopped early: what was queued after `after` was never
        heard, so it must not be 'cancelled' out of the microphone either."""
        with self._lock:
            t = time.time() if after is None else after
            idx = int(round((t - self._t0) * SR))
            if idx < self._written_to:
                self._put(idx, np.zeros(min(self._written_to - idx, self._ring.size), np.float32))
            self._last_ref = min(self._last_ref, t)
            # The person who just talked over it is still talking: the next
            # second says more about them than about the room.
            self._learn_after = t + 1.5

    def mic_time(self, frames: int, measured: float) -> float:
        """When the first sample of this microphone block was captured, from
        the COUNT of samples received - not from the clock at the callback.

        The callback runs whenever the audio thread is scheduled: measured on a
        real machine, blocks 64 ms apart arrived up to 116 ms apart. Stamped
        with that clock, the reference moved tens of milliseconds against the
        microphone from one block to the next and the filter could learn
        nothing (0.1 dB, against 7-11 dB on the same audio with steady stamps).
        The sample count is exact; the clock only corrects slow drift, and a
        gap (the stream restarted) re-anchors it."""
        n0 = self._clock_count / SR
        if self._clock_anchor is not None and abs(measured - (self._clock_anchor + n0)) > 0.3:
            self._clock_anchor = None                  # a gap: the stream restarted
        if self._clock_anchor is None:
            self._clock_offsets.clear()
            self._clock_count, n0 = 0, 0.0
        # A callback is never early, only late: the earliest arrival over the
        # last ~16 s is the real timing. Its minimum moves only with true drift.
        self._clock_offsets.append(measured - n0)
        self._clock_anchor = min(self._clock_offsets)
        self._clock_count += int(frames)
        return self._clock_anchor + n0

    def active(self, now: Optional[float] = None) -> bool:
        """Something was played recently enough that its echo may be in the mic."""
        return (time.time() if now is None else now) < self._last_ref + ACTIVE_FOR_S

    def last_levels(self, n: int) -> tuple[float, float]:
        """(predicted echo rms, what is left rms) over the last process() call."""
        n = max(1, n)
        return float(np.sqrt(self._blk_echo / n)), float(np.sqrt(self._blk_err / n))

    @property
    def coupling(self) -> Optional[float]:
        """How loud this room returns what is played: microphone rms per unit
        of the playback sounding at that moment (median, noise taken off).
        None until about 1.6 seconds of clear playback have been heard."""
        if len(self._ratios) < 100:            # ~1.6 s of the assistant clearly talking
            return None
        return float(np.sqrt(max(float(np.percentile(self._ratios, ECHO_PCT)), 0.0)))

    def _noise_power(self) -> float:
        return float(np.percentile(self._noise_p, 30)) if self._noise_p else 0.0

    @property
    def overloaded(self) -> bool:
        """The microphone has been clipping while something plays (the last
        ~1.5 s): the speakers drown it, and what it hears is the assistant."""
        clipped = sum(c for c, _ in self._clip)
        total = sum(n for _, n in self._clip)
        return total > 0 and clipped >= 0.002 * total

    def forget_last(self) -> None:
        """The last process() call was judged to hold a person talking over the
        assistant: what it taught about the room is taken back, so however
        long somebody talks, their voice never becomes 'the room's echo'."""
        with self._lock:
            for _ in range(min(self._added, len(self._ratios))):
                self._ratios.pop()
            self._added = 0

    def echo_bound(self) -> Optional[float]:
        """The loudest echo the room can return of what was playing during the
        last process() call (rms), or None while the room is unknown."""
        c = self.coupling
        return None if c is None else c * float(np.sqrt(self._blk_peak))

    def raw_levels(self, n: int) -> tuple[float, float]:
        """(microphone rms, reference-window rms) over the last process() call."""
        n = max(1, n)
        return float(np.sqrt(self._blk_raw / n)), float(np.sqrt(self._blk_ref / n))

    @property
    def reliable(self) -> bool:
        """The filter cancels this room now: converged in the last ten seconds
        AND still cancelling (ERLE is not updated while someone talks over it,
        so a person does not take this away). Without the second half, the
        start of an answer that the filter had not caught up with yet - the
        echo barely cancelled - was taken for a person, and it stopped itself."""
        return time.monotonic() - self._conv_at < 10.0 and self.erle_db >= 6.0

    @property
    def converged(self) -> bool:
        return self._erle_n >= 20 and self.erle_db >= 8.0

    # ── microphone ───────────────────────────────────────────────────────────
    def process(self, mic, t_start: float) -> np.ndarray:
        """Cancel the echo in one microphone block whose first sample was
        captured at wall time `t_start`. Returns float32 audio, same length.
        Passes the block through untouched when nothing is playing."""
        x = (np.asarray(mic).reshape(-1).astype(np.float32) / 32768.0
             if np.asarray(mic).dtype == np.int16 else np.asarray(mic, np.float32).reshape(-1))
        if not self.active(t_start):
            try:
                self._noise_p.append(float(np.mean(x.astype(np.float64) ** 2)))
            except Exception:
                pass
            return x
        out = np.empty_like(x)
        try:
            self._clip.append((int(np.count_nonzero(np.abs(x) > 0.97)), int(x.size)))
        except Exception:
            pass
        self._blk_echo = self._blk_err = self._blk_raw = self._blk_ref = 0.0
        self._blk_peak = 0.0
        self._added = 0
        try:
            with self._lock:
                for i in range(0, x.size, BLOCK):
                    blk = x[i:i + BLOCK]
                    if blk.size < BLOCK:
                        blk = np.pad(blk, (0, BLOCK - blk.size))
                    t = t_start + i / SR
                    self._mic_hist.append(blk.copy())
                    self._mic_hist_t.append(t)
                    e = self._block(blk, t)
                    out[i:i + BLOCK] = e[:min(BLOCK, x.size - i)]
                # Re-measure the delay every half second of audio.
                self._since_check += x.size
                if self._since_check >= SR // 2:
                    self._since_check = 0
                    self._estimate_delay()
            return out
        except Exception:
            return x

    def _block(self, d: np.ndarray, t: float) -> np.ndarray:
        # The reference block that reaches the microphone at time t, given the delay.
        idx = int(round((t - self.delay - self._t0) * SR))
        ref = self._get(idx, BLOCK).astype(np.float64)
        # The reference that can still be echoing now: the filter's whole span.
        win = self._get(idx - BLOCK * (PARTS - 1), BLOCK * PARTS)
        win_rms = float(np.sqrt(np.mean(win * win)))
        raw_rms = float(np.sqrt(np.mean(d * d)))
        self._blk_raw += float(np.sum(d.astype(np.float64) ** 2))
        self._blk_ref += win_rms * win_rms * BLOCK
        Xk = np.fft.rfft(np.concatenate([self._prev_ref, ref]))
        self._prev_ref = ref
        self._X = np.roll(self._X, 1, axis=0)
        self._X[0] = Xk
        dd = d.astype(np.float64)
        yb = np.fft.irfft((self._W * self._X).sum(axis=0))[BLOCK:]
        yf = np.fft.irfft((self._Wf * self._X).sum(axis=0))[BLOCK:]
        eb = dd - yb
        e = dd - yf                                         # what goes out
        y = yf
        # Never worse than doing nothing: where the filter adds more than it
        # takes away (it has not learned this room yet, or cannot - a
        # microphone that processes the sound itself), the block goes out as
        # it came in. Its noise would otherwise hide a quiet voice.
        if float(np.mean(e * e)) > float(np.mean(dd * dd)):
            e, y = dd, np.zeros_like(dd)
        self._blk_echo += float(np.sum(y * y))
        self._blk_err += float(np.sum(e * e))

        mic_p = float(np.mean(dd * dd))
        err_p = float(np.mean(e * e))
        echo_p = float(np.mean(y * y))
        ref_p = float(np.mean(ref * ref))

        conv = self.converged
        if conv:
            self._conv_at = time.monotonic()
        # Clearly someone talking: the microphone far louder than this room
        # has ever returned for this much sound (needs no trained filter), or,
        # once trained, far louder than its prediction.
        # What is sounding at the microphone right now: the playback of THIS
        # moment (by the measured delay, 16 ms either side for its error) and
        # what still rings of the moments before (a fast-decaying hold, the
        # room's reverberation). The echo follows it syllable by syllable; a
        # mean over the window would be beaten by every syllable.
        nxt = self._get(idx + BLOCK, BLOCK).astype(np.float64)
        now_p = max(ref_p, self._ref_p_prev, float(np.mean(nxt * nxt)))
        self._ref_p_prev = ref_p
        self._hold = max(now_p, 0.8 * self._hold)
        # And in case the measured delay is off (a new device, a glitch, the
        # first second of an answer before it is re-measured): half of the
        # loudest playback within 150 ms either side still counts, so a
        # misplaced echo is never taken for a person.
        span = self._get(idx - DELAY_SPAN, 2 * DELAY_SPAN + BLOCK).astype(np.float64)
        near_p = float((span[:span.size // BLOCK * BLOCK].reshape(-1, BLOCK) ** 2).mean(axis=1).max())
        peak_p = max(self._hold, 0.5 * near_p)
        self._blk_peak = max(self._blk_peak, peak_p)
        c = self.coupling
        loud_for_ref = c is not None and raw_rms > 2.0 * c * float(np.sqrt(peak_p)) + 0.004
        self.dt = loud_for_ref or (conv and err_p > 4.0 * echo_p + 1e-7)
        # The room's return (see __init__): learned only while the assistant
        # clearly plays - a person talking in its pauses says nothing about
        # the room - and not right after an interruption.
        mp = raw_rms * raw_rms
        if peak_p < 1e-7:
            self._noise_p.append(mp)                # nothing sounding: the room itself
        elif peak_p > 1e-4 and t >= self._learn_after:
            self._ratios.append(max(mp - self._noise_power(), 0.0) / peak_p)
            self._added += 1

        if ref_p > 1e-7:
            # Compare the two filters on the same audio, ~100 ms memory.
            a = 0.85
            self._eb = a * self._eb + (1 - a) * float(np.mean(eb * eb))
            self._ef = a * self._ef + (1 - a) * err_p
            if self._eb < 0.9 * self._ef and not self.dt:
                self._Wf = self._W.copy()                   # background is better: use it
            elif self._eb > 4.0 * self._ef and conv:
                self._W = self._Wf.copy()                   # background ran off: bring it back
                self._eb = self._ef
            if not loud_for_ref:
                pw = (np.abs(self._X) ** 2).sum(axis=0)
                self._P = np.maximum(0.7 * self._P + 0.3 * pw, pw)
                E = np.fft.rfft(np.concatenate([np.zeros(BLOCK), eb]))
                mu = 0.8 if not conv else 0.5
                G = mu * E / (self._P + 0.01 * float(self._P.mean()) + 1e-9)
                self._W += np.conj(self._X) * G
                # Keep each partition a causal 16 ms of impulse response.
                w = np.fft.irfft(self._W, axis=1)
                w[:, BLOCK:] = 0.0
                self._W = np.fft.rfft(w, axis=1)
            if mic_p > 1e-7 and not self.dt:
                erle = 10.0 * np.log10(max(mic_p, 1e-12) / max(err_p, 1e-12))
                self.erle_db = 0.95 * self.erle_db + 0.05 * erle
                self._erle_n = min(self._erle_n + 1, 10_000)
                # Making it worse than doing nothing, for seconds: start over
                # (a clipping microphone, a sudden change of device).
                if self._erle_n > 150 and self.erle_db < -3.0:
                    self.reset_filter()
                    self.erle_db, self._erle_n = 0.0, 0
        return e.astype(np.float32)

    def _estimate_delay(self) -> None:
        """Where the reference sits in the microphone: GCC-PHAT over the last
        second, accepted only when the peak is clear, smoothed over a few."""
        if len(self._mic_hist) < self._mic_hist.maxlen:
            return
        mic = np.concatenate(list(self._mic_hist)).astype(np.float64)
        t_mic = self._mic_hist_t[0]
        lo, hi = int(DELAY_MIN_S * SR), int(DELAY_MAX_S * SR)
        start = int(round((t_mic - self._t0) * SR)) - hi
        ref = self._get(start, mic.size + hi - lo).astype(np.float64)
        if float(np.mean(ref * ref)) < 1e-6 or float(np.mean(mic * mic)) < 1e-8:
            return
        n = 1 << int(np.ceil(np.log2(mic.size + ref.size)))
        # c[s] = sum_k mic[k] * ref[k + s]. The window starts DELAY_MAX before
        # the microphone, so a delay of d seconds peaks at s = (DELAY_MAX - d).
        R = np.conj(np.fft.rfft(mic, n)) * np.fft.rfft(ref, n)
        cc = np.fft.irfft(R / (np.abs(R) + 1e-9), n)
        lags = np.arange(0, hi - lo + 1)
        vals = cc[lags]
        best = int(np.argmax(vals))
        peak = float(vals[best])
        rest = np.delete(vals, slice(max(0, best - 40), best + 40))
        conf = peak / (float(np.std(rest)) * 6.0 + 1e-9) if rest.size else 0.0
        if conf < 1.0:
            return
        d = (hi - lags[best]) / SR
        self._delay_hist.append(d)
        new = float(np.median(self._delay_hist))
        if abs(new - self.delay) > 0.004:
            moved = abs(new - self.delay) > 0.02
            self.delay = new
            if moved:
                self.reset_filter()            # a different alignment: relearn the room
                self._erle_n = 0
        self._delay_conf = conf


class BargeIn:
    """Decides, block by block while the assistant speaks, whether the person
    has started talking over it. Fed the echo-cancelled microphone together
    with how much echo the canceller predicted for that block.

    What the canceller leaves behind grows and shrinks with the echo itself, so
    the test is a RATIO - what is left against what was predicted - learned
    from this room's own echo-only moments; plus an absolute floor above the
    room's noise for the pauses between the assistant's words."""

    def __init__(self, block_s: float) -> None:
        self.block_s = block_s
        self._ratio_hist: deque = deque(maxlen=int(6.0 / block_s))   # left/echo during echo only
        self._noise_hist: deque = deque(maxlen=int(8.0 / block_s))   # rms in silence
        self._run = 0
        # Speech has gaps between syllables; a decision on consecutive blocks
        # alone was reset by every one of them. Votes over a short window are not.
        self._window = max(4, int(round(0.40 / block_s)))
        self._votes: deque = deque(maxlen=self._window)
        self._voiced_votes: deque = deque(maxlen=self._window)   # which of them had a pitch
        self.stats = self._new_stats()
        self._pre: deque = deque(maxlen=int(1.6 / block_s))          # cleaned audio kept
        self.last_speech = False               # the last block looked like a person
        self.overloaded = False                # the speakers drown the microphone

    def reset(self) -> None:
        self._run = 0
        self._votes.clear()
        self._voiced_votes.clear()

    def take_stats(self) -> dict:
        """What this stretch of speech looked like; starts a new one."""
        out, self.stats = self.stats, self._new_stats()
        return out

    @staticmethod
    def _new_stats() -> dict:
        return {"blocks": 0, "reliable": 0, "cancel": 0, "coupling": 0, "max_votes": 0,
                "max_ratio": 0.0, "max_raw_over": 0.0, "r_lim": 0.0, "a_lim": 0.0,
                "clipped": 0}

    def quiet_block(self, cleaned: np.ndarray) -> None:
        """A block from a moment when nothing is playing: the room's own noise."""
        self._noise_hist.append(float(np.sqrt(np.mean(cleaned * cleaned))))

    @property
    def learned(self) -> bool:
        return len(self._ratio_hist) >= int(0.6 / self.block_s)

    def _noise(self) -> float:
        """The room's own level (rms) when nothing plays."""
        return float(np.percentile(self._noise_hist, 50)) if self._noise_hist else 0.002

    @staticmethod
    def voiced(x: np.ndarray) -> bool:
        """Does this block carry a voice (a pitch, 70-400 Hz) rather than a
        click, a key on the keyboard or a rustle? Normalised autocorrelation."""
        try:
            x = np.asarray(x, np.float64).reshape(-1)
            x = x - x.mean()
            if float(np.dot(x, x)) < 1e-9:
                return False
            lo, hi = int(SR / 400), int(SR / 70)

            def periodic(y):
                y = y - y.mean()
                if y.size <= hi or float(np.dot(y, y)) < 1e-10:
                    return 0.0
                n = 1 << int(np.ceil(np.log2(2 * y.size)))
                Y = np.fft.rfft(y, n)
                ac = np.fft.irfft(Y * np.conj(Y), n)[:y.size]
                return float((ac[lo:hi] / ac[0]).max())
            # A syllable may fill only half of the block: each half too.
            h = x.size // 2
            return max(periodic(x), periodic(x[:h]), periodic(x[h:])) > 0.35
        except Exception:
            return False

    def _limits(self) -> tuple[float, float]:
        ratio = float(np.percentile(self._ratio_hist, 95)) if self._ratio_hist else 1.0
        noise = float(np.percentile(self._noise_hist, 50)) if self._noise_hist else 0.002
        return max(ratio * 2.0, 0.05), max(noise * 4.0, 0.006)

    def feed(self, cleaned: np.ndarray, echo_rms: float, raw_rms: float = 0.0,
             ref_rms: float = 0.0, coupling: Optional[float] = None,
             reliable: bool = True, echo_max: Optional[float] = None,
             mic: Optional[np.ndarray] = None) -> Optional[np.ndarray]:
        """Returns the audio of the interruption (from just before it began)
        once it is believed; None otherwise.

        Two independent ways to hear a person over the assistant:
          cancelled  what the echo canceller leaves is far above what it
                     leaves for echo alone (needs a converged canceller)
          coupling   the raw microphone holds far more than the loudest echo the
                     room can return of what is playing (`echo_max`) and than
                     the room's own noise, and it is voiced (needs no canceller
                     at all - it is what makes headphones, quiet rooms and
                     microphones that process the sound work)
        """
        left = float(np.sqrt(np.mean(cleaned * cleaned)))
        self._pre.append(cleaned)
        r_lim, a_lim = self._limits()
        # What is left, per unit of sound being played: steady for echo (it
        # moves with the playback), and far higher for a person, whose voice
        # has nothing to do with what is playing. Measured against the
        # playback rather than the filter's own prediction, which swings
        # wildly in the gaps between syllables.
        ratio = left / max(ref_rms, 1e-4) if ref_rms > 0 else left / max(echo_rms, 1e-6)
        by_cancel = reliable and self.learned and left > a_lim and ratio > r_lim
        noise = self._noise()
        bound = echo_max if echo_max is not None else (
            None if coupling is None else coupling * ref_rms)
        by_coupling = False
        if bound is not None:
            excess = raw_rms * raw_rms - noise * noise
            by_coupling = (excess > 4.0 * bound * bound + 4.0 * noise * noise
                           and raw_rms > 0.004)
        # A clipping microphone (the speakers turned up, the microphone gain
        # high) cannot be judged: clipped audio is not the playback any more,
        # no canceller removes it, and the assistant's own voice then looks
        # like a person. No decision on such a block - main.py says why once.
        # Drowned, not just loud: it clipped in three or more blocks over the
        # two seconds BEFORE this vote window. The speakers' clipping goes on
        # for seconds; a person raising their voice to interrupt clips only
        # now, in the window - and must still be heard (a per-block hold, the
        # first version of this, silenced exactly the loud "all right!").
        clipped = mic is not None and float(np.max(np.abs(mic))) >= 0.97
        hist = self.__dict__.setdefault(
            "_clip_hist", deque(maxlen=self._window + int(round(2.0 / self.block_s))))
        hist.append(clipped)
        past = list(hist)[:-self._window]
        self.overloaded = sum(past) >= 3
        if self.overloaded:
            by_cancel = by_coupling = False
            self.stats["clipped"] = self.stats.get("clipped", 0) + 1
        speech = by_cancel or by_coupling
        # Is it a voice (a pitch) rather than a click or a key? Judged over the
        # window, not block by block: a voice over the assistant's echo, through
        # a microphone that processes it, shows its pitch in only some blocks -
        # demanding it of every block made an interruption take seconds.
        voiced = speech and self.voiced(cleaned if mic is None else mic)
        # Anything louder than the room's echo is not taught to the canceller
        # as echo, voiced or not (main.py: forget_last).
        self.last_speech = speech
        self._votes.append(speech)
        self._voiced_votes.append(voiced)
        # For the stretch summary main.py prints (what it saw, why it did not act).
        st = self.stats
        st["blocks"] += 1
        st["reliable"] += int(reliable)
        st["cancel"] += int(by_cancel)
        st["coupling"] += int(by_coupling)
        st["max_votes"] = max(st["max_votes"], sum(self._votes))
        if left > a_lim:
            st["max_ratio"] = max(st["max_ratio"], ratio)
            if bound is not None:
                st["max_raw_over"] = max(st["max_raw_over"], (raw_rms * raw_rms - noise * noise) /
                                         (4.0 * bound * bound + 4.0 * noise * noise + 1e-12))
        st["r_lim"], st["a_lim"] = r_lim, a_lim
        if speech:
            self._run += 1
        else:
            # A clean echo-only sample - and only from a converged canceller:
            # what an untrained filter leaves says nothing about this room.
            # It must also look like echo: well under the bar (or, before the
            # bar exists, no louder than the echo itself) - a person talking
            # who has not yet crossed it must not lift it out of reach.
            if (self._run == 0 and reliable and ref_rms > 0.01
                    and ratio < (r_lim * 0.7 if self.learned else 1.0)):
                self._ratio_hist.append(ratio)
            self._run = 0
        # Two thirds of the last ~0.4 s, ending on speech (syllables have gaps).
        need = max(3, int(np.ceil(self._window * 0.66)))
        if (speech and len(self._votes) == self._window and sum(self._votes) >= need
                and (by_cancel or sum(self._voiced_votes) >= 3)):
            pre = list(self._pre)[-(self._window + 3):]
            self._votes.clear()
            self._run = 0
            return np.concatenate(pre)
        return None

    def context(self, seconds: float) -> np.ndarray:
        """The last `seconds` of microphone audio this detector was given."""
        k = max(1, int(round(seconds / self.block_s)))
        blocks = list(self._pre)[-k:]
        return np.concatenate(blocks) if blocks else np.zeros(0, np.float32)

    def reject(self) -> None:
        """A candidate turned out to be the assistant itself: this room leaves
        more behind than thought - raise the bar."""
        hi = float(np.percentile(self._ratio_hist, 95)) if self._ratio_hist else 0.5
        for _ in range(int(0.5 / self.block_s)):
            self._ratio_hist.append(hi * 1.5)

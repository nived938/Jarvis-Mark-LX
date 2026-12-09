"""
core/verify.py — Look-Before -> Act -> Look-After screen verification.

Tier-1 (fast, local, ~30-120ms):
  - Foreground window & JARVIS self-window protection (`guard_target_focus`)
  - Visible taskbar/desktop window matching (`find_visible_windows`)
  - UIA/accessibility snapshot & digest delta + focused field readback
  - Coarse thumbnail perceptual hash & pixel-change ratio (`mss` + `PIL`)

Tier-2 (selective semantic confirmation):
  - Multimodal `core.gemini` (`tier=gemini.FAST`, `vision=True`) comparing
    before/after screenshots when Tier-1 shows ~0 delta or when `use_vision=True`.

All helpers never raise and degrade gracefully in headless / test runs.
"""

from __future__ import annotations

import hashlib
import io
import os
import time
from dataclasses import dataclass, field
from typing import Any

from core import screenview


@dataclass
class Snapshot:
    captured_at: float = 0.0
    fg_pid: int = 0
    fg_app: str = ""
    fg_title: str = ""
    is_self: bool = False
    digest: str = ""
    stable_digest: str = ""
    pixel_hash: str = ""
    pixel_vec: bytes = b""
    thumb_bytes: bytes = b""
    windows: list[dict[str, Any]] = field(default_factory=list)
    focus_field: str | None = None


@dataclass
class TransitionResult:
    verified: bool
    tier: str
    window_changed: bool = False
    uia_changed: bool = False
    field_matched: bool | None = None
    pixel_delta: float = 0.0
    fg_app: str = ""
    fg_title: str = ""
    summary: str = ""
    vision_note: str = ""


def _capture_thumbnail(max_w: int = 960, max_h: int = 540) -> tuple[bytes, bytes, str]:
    """Return ``(jpeg_bytes, 48x48_quantised_gray, blake2b_hex)`` or empties."""
    try:
        import PIL.Image
        with screenview._mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(mon)
        img = PIL.Image.frombytes("RGB", shot.size, shot.rgb)

        # Coarse 48x48 grayscale fingerprint for noise-tolerant pixel delta.
        gray = img.convert("L").resize((48, 48), PIL.Image.BILINEAR)
        coarse = bytes((p >> 4) for p in gray.tobytes())
        phash = hashlib.blake2b(coarse, digest_size=12).hexdigest()

        # Compressed JPEG thumbnail for optional Tier-2 Vision confirmation.
        thumb = img.copy()
        thumb.thumbnail((max_w, max_h), PIL.Image.BILINEAR)
        buf = io.BytesIO()
        thumb.save(buf, format="JPEG", quality=68, optimize=True)
        return buf.getvalue(), coarse, phash
    except Exception:
        return b"", b"", ""


def _list_windows_safe() -> list[dict[str, Any]]:
    """Return visible non-JARVIS top-level windows across platforms."""
    try:
        tb = screenview.taskbar_windows()
        if tb:
            return tb
    except Exception:
        pass
    out: list[dict[str, Any]] = []
    try:
        for proc, title in screenview.all_windows():
            if not (title or "").strip():
                continue
            out.append({
                "hwnd": 0,
                "pid": 0,
                "process": proc or "",
                "title": title or "",
                "product": "",
                "minimized": False,
            })
    except Exception:
        pass
    return out


def _fold(text: str) -> str:
    try:
        from core import appidentity
        return appidentity.fold(text or "")
    except Exception:
        return "".join(ch for ch in (text or "").lower() if ch.isalnum() or ch == " ").strip()


def find_visible_windows(app_name: str) -> list[dict[str, Any]]:
    """Return visible non-JARVIS windows matching *app_name*."""
    wanted = _fold(app_name)
    if not wanted:
        return []
    candidates = [wanted]
    try:
        from core import appidentity
        alias = appidentity.ALIASES.get(wanted)
        if alias:
            candidates.extend(_fold(a) for a in alias)
    except Exception:
        pass
    tokens = [t for t in wanted.split() if len(t) >= 2]

    matched: list[dict[str, Any]] = []
    for w in _list_windows_safe():
        pid = int(w.get("pid") or 0)
        if pid:
            try:
                if screenview.is_own_pid(pid):
                    continue
            except Exception:
                pass
        hay = " ".join(
            _fold(str(w.get(k) or ""))
            for k in ("process", "title", "product")
        ).strip()
        if not hay:
            continue
        if any(c and c in hay for c in candidates) or (
            tokens and all(tok in hay for tok in tokens)
        ):
            matched.append(w)
    return matched


def guard_target_focus(
    action: str,
    x: int | None = None,
    y: int | None = None,
    allow_self: bool = False,
) -> tuple[bool, str]:
    """Refuse blind input aimed at JARVIS's own HUD/terminal unless targeted."""
    if allow_self:
        return True, ""

    # 1) Pointed coordinates: verify they don't hit JARVIS's own window rects or PID.
    if x is not None and y is not None:
        try:
            ix, iy = int(x), int(y)
            pid_at = screenview.window_pid_at(ix, iy)
            if pid_at and screenview.is_own_pid(pid_at):
                return (
                    False,
                    f"blocked {action}: coordinates ({ix}, {iy}) land on JARVIS's own window; "
                    f"focus or locate the external app first.",
                )
            for left, top, width, height in screenview.own_window_rects():
                if left <= ix <= left + width and top <= iy <= top + height:
                    return (
                        False,
                        f"blocked {action}: coordinates ({ix}, {iy}) overlap JARVIS's HUD; "
                        f"focus the target application first.",
                    )
        except Exception:
            pass
        return True, ""

    # 2) Keyboard / untargeted desktop input: refuse if JARVIS itself has focus.
    try:
        fg_pid = screenview.foreground_pid()
        if fg_pid and screenview.is_own_pid(fg_pid):
            return (
                False,
                f"blocked {action}: JARVIS's own window or terminal has keyboard focus; "
                f"focus the target application window before sending input.",
            )
    except Exception:
        pass

    return True, ""


def capture_snapshot(
    *,
    with_uia: bool = True,
    with_image: bool = True,
    budget_s: float = 0.6,
) -> Snapshot:
    """Capture a lightweight Look-Before / Look-After snapshot of desktop state."""
    snap = Snapshot(captured_at=time.monotonic())

    try:
        fg_app, fg_title, fg_pid, _ = screenview._foreground()
        snap.fg_app = fg_app or ""
        snap.fg_title = fg_title or ""
        snap.fg_pid = int(fg_pid or 0)
        if snap.fg_pid:
            snap.is_self = bool(screenview.is_own_pid(snap.fg_pid))
    except Exception:
        pass

    snap.windows = _list_windows_safe()

    if with_uia:
        try:
            view = screenview.look(budget_s=budget_s, allow_ocr=False)
            if view is not None:
                snap.fg_app = snap.fg_app or view.app
                snap.fg_title = snap.fg_title or view.title
                snap.fg_pid = snap.fg_pid or int(view.pid or 0)
                snap.digest = view.digest or ""
                snap.stable_digest = view.stable_digest or ""
                if view.source == "self":
                    snap.is_self = True
        except Exception:
            pass
        if not snap.is_self:
            try:
                snap.focus_field = screenview.focused_field_value()
            except Exception:
                pass

    if with_image:
        thumb, vec, phash = _capture_thumbnail()
        snap.thumb_bytes = thumb
        snap.pixel_vec = vec
        snap.pixel_hash = phash

    return snap


def _compute_pixel_delta(before_vec: bytes, after_vec: bytes) -> float:
    """Return fraction ``[0.0, 1.0]`` of quantised 48x48 cells that changed."""
    if not before_vec or not after_vec or len(before_vec) != len(after_vec):
        return 0.0
    changed = sum(1 for a, b in zip(before_vec, after_vec) if abs(a - b) >= 1)
    return changed / float(len(before_vec))


def _vision_verify(
    before: Snapshot,
    after: Snapshot,
    expect: str,
) -> tuple[bool | None, str]:
    """Ask ``core.gemini`` (FAST Vision) whether *expect* is confirmed visually."""
    if not after.thumb_bytes:
        return None, ""
    try:
        from google.genai import types as gtypes
        from core import gemini

        parts: list[Any] = []
        if before.thumb_bytes:
            parts.append(gtypes.Part.from_bytes(data=before.thumb_bytes, mime_type="image/jpeg"))
        parts.append(gtypes.Part.from_bytes(data=after.thumb_bytes, mime_type="image/jpeg"))

        prompt = (
            "You are verifying whether a desktop UI action succeeded.\n"
            + ("Image 1 is BEFORE the action. Image 2 is AFTER the action.\n"
               if before.thumb_bytes else "This image is AFTER the action.\n")
            + f"Expected change/effect: {expect or 'the screen reacted to the action'}.\n"
            + f"Foreground window after action: app={after.fg_app!r}, title={after.fg_title!r}.\n"
            "Respond ONLY with JSON: "
            '{"verified": true/false, "summary": "concise factual description of what happened on screen"}'
        )
        parts.append(prompt)

        resp = gemini.call(parts, tier=gemini.FAST, timeout_ms=15_000, vision=True)
        raw = (getattr(resp, "text", None) or "").strip() if resp is not None else ""
        if not raw:
            return None, ""
        parsed = gemini.parse_json(raw)
        if isinstance(parsed, dict) and "verified" in parsed:
            return bool(parsed.get("verified")), str(parsed.get("summary") or "").strip()
        upper = raw.upper()
        if "TRUE" in upper and "FALSE" not in upper:
            return True, raw[:180]
        if "FALSE" in upper:
            return False, raw[:180]
    except Exception:
        pass
    return None, ""


def verify_transition(
    before: Snapshot,
    after: Snapshot,
    *,
    expect: str = "",
    typed_text: str = "",
    app_name: str = "",
    use_vision: bool = False,
) -> TransitionResult:
    """Compare *before* and *after* snapshots to determine real screen outcome."""
    window_changed = (
        before.fg_pid != after.fg_pid
        or (before.fg_title or "").strip() != (after.fg_title or "").strip()
        or (before.fg_app or "").strip().lower() != (after.fg_app or "").strip().lower()
    )

    # Also detect newly appeared non-JARVIS visible windows.
    before_win_keys = {(int(w.get("hwnd") or 0), str(w.get("title") or "")) for w in before.windows}
    new_windows = [
        w for w in after.windows
        if (int(w.get("hwnd") or 0), str(w.get("title") or "")) not in before_win_keys
    ]
    if new_windows:
        window_changed = True

    # Focused field check (e.g. after typing).
    field_matched: bool | None = None
    if typed_text and after.focus_field is not None:
        want = typed_text.strip().lower()
        got = after.focus_field.lower()
        if want and want in got:
            field_matched = True
        elif before.focus_field is not None and after.focus_field != before.focus_field:
            field_matched = True
        else:
            field_matched = False

    # UIA / Accessibility tree digest change.
    uia_changed = bool(
        before.digest
        and after.digest
        and not before.digest.startswith("self:")
        and not after.digest.startswith("self:")
        and before.digest != after.digest
    )

    pixel_delta = _compute_pixel_delta(before.pixel_vec, after.pixel_vec)

    # Specific app launch check: did a visible window for `app_name` show up?
    matched_app_windows = find_visible_windows(app_name) if app_name else []
    visible_non_min = [w for w in matched_app_windows if not w.get("minimized")]

    tier = "none"
    verified = False
    summary_parts: list[str] = []

    if field_matched is True:
        verified = True
        tier = "tier1_field"
        summary_parts.append("focused field value reflects the input")
    elif app_name and visible_non_min:
        verified = True
        tier = "tier1_window"
        titles = ", ".join(str(w.get("title") or "")[:40] for w in visible_non_min[:2])
        summary_parts.append(f"visible window confirmed ({titles})")
    elif window_changed:
        verified = True
        tier = "tier1_window"
        summary_parts.append(f"active window changed to {after.fg_title or after.fg_app or 'new window'}")
    elif uia_changed:
        verified = True
        tier = "tier1_uia"
        summary_parts.append("accessibility tree updated")
    elif pixel_delta >= 0.015:
        verified = True
        tier = "tier1_pixel"
        summary_parts.append(f"screen changed ({pixel_delta:.1%} visual delta)")

    vision_note = ""
    if use_vision or (not verified and after.thumb_bytes and (expect or app_name)):
        vis_ok, vis_summary = _vision_verify(before, after, expect or f"{app_name} responded")
        if vis_summary:
            vision_note = vis_summary
            summary_parts.append(f"vision: {vis_summary}")
        if vis_ok is True:
            verified = True
            tier = "tier2_vision"
        elif vis_ok is False and use_vision:
            # Explicit Vision check overrides ambiguous pixel drift when requested.
            verified = False
            tier = "tier2_vision"

    if not summary_parts:
        if pixel_delta > 0:
            summary_parts.append(f"no clear confirmation (visual delta {pixel_delta:.1%})")
        else:
            summary_parts.append("screen appears unchanged after action")

    return TransitionResult(
        verified=verified,
        tier=tier,
        window_changed=window_changed,
        uia_changed=uia_changed,
        field_matched=field_matched,
        pixel_delta=round(pixel_delta, 4),
        fg_app=after.fg_app,
        fg_title=after.fg_title,
        summary="; ".join(summary_parts),
        vision_note=vision_note,
    )

"""
plugins/_image_studio_panel.py — JARVIS AI Image Studio HUD Board.

Draws directly onto the central HUD canvas via `plugins._live_panels_core.Board`,
matching the JARVIS visual identity without cluttering the main dashboard.

Features:
- Live generation/editing progress ring, stage text, and active provider badge
- Smooth high-resolution image preview inside the HUD
- Interactive split-view Before/After comparison for edited images
- Clickable variation thumbnails (V1..V4) and prompt history navigation
- Open, Copy to Clipboard, Export, Regenerate, Set Wallpaper, Delete, and Cancel
"""
from __future__ import annotations

import math
import os
import platform
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QFileDialog

from core.image_studio import STUDIO
from plugins import _live_panels_core as lb

BG   = lb.BG
TEXT = lb.TEXT
DIM  = lb.DIM
WARN = lb.WARN
HOT  = lb.HOT
OK   = (64, 230, 130)


def _q(rgb, a: int = 255) -> QColor:
    return QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]), int(a))


class ImageStudioBoard(lb.Board):
    """Interactive Image Generation & Editing Studio inside the JARVIS HUD."""

    def __init__(self, acc, parent=None):
        super().__init__(acc, parent)
        self._pix_cache: dict[tuple[str, float], QPixmap] = {}
        self._player_ref: Any = None
        self._split_ratio: float = 0.5
        self._preview_rect = QRectF(56, 175, 1020, 625)
        self._history_idx: int = 0
        self._notice: str = ""
        self._notice_until: float = 0.0

    def bind_player(self, player) -> None:
        self._player_ref = player

    def set_notice(self, msg: str, seconds: float = 4.0) -> None:
        self._notice = msg
        self._notice_until = time.time() + seconds

    def title(self) -> tuple[str, str]:
        snap = STUDIO.snapshot()
        prov = snap.get("provider") or "auto"
        return "AI IMAGE STUDIO", f"PROVIDER: {prov.upper()}"

    def animating(self) -> bool:
        st = STUDIO.snapshot().get("status", "IDLE")
        return st in ("GENERATING", "EDITING") or time.time() < self._notice_until

    def _load_pix(self, path: str) -> Optional[QPixmap]:
        if not path:
            return None
        p = Path(path)
        if not p.exists():
            return None
        try:
            mtime = p.stat().st_mtime
        except OSError:
            return None
        key = (str(p), mtime)
        pix = self._pix_cache.get(key)
        if pix is None:
            loaded = QPixmap(str(p))
            if loaded.isNull():
                return None
            if len(self._pix_cache) > 24:
                self._pix_cache.clear()
            self._pix_cache[key] = loaded
            pix = loaded
        return pix

    def _fit_rect(self, box: QRectF, w: int, h: int) -> QRectF:
        if w <= 0 or h <= 0:
            return box
        scale = min(box.width() / w, box.height() / h)
        dw, dh = w * scale, h * scale
        return QRectF(
            box.left() + (box.width() - dw) / 2,
            box.top() + (box.height() - dh) / 2,
            dw, dh,
        )

    def mousePressEvent(self, ev) -> None:
        pt = self._to_canvas(ev.position())
        snap = STUDIO.snapshot()
        if snap.get("compare_mode") and snap.get("source_image") and self._preview_rect.contains(pt):
            rel = (pt.x() - self._preview_rect.left()) / max(1.0, self._preview_rect.width())
            self._split_ratio = max(0.08, min(0.92, rel))
            self.last_input = time.time()
            self.update()
        super().mousePressEvent(ev)

    def draw(self, p: QPainter, dt: float, now: float) -> None:
        snap = STUDIO.snapshot()
        st = snap.get("status", "IDLE")

        # ── 1. Top Telemetry Bar ─────────────────────────────────────────────
        self._draw_telemetry(p, 56, 86, 1488, 74, snap, now)

        # ── 2. Main Preview / Comparison Stage (left 1020 px) ────────────────
        self._draw_preview_stage(p, self._preview_rect, snap, now)

        # ── 3. Right Sidebar: Info, Variations & History ─────────────────────
        self._draw_sidebar(p, 1094, 175, 450, 625, snap)

        # ── 4. Bottom Action Bar ─────────────────────────────────────────────
        self._draw_actions(p, 56, 818, 1488, 134, snap, st, now)

    def _draw_telemetry(self, p: QPainter, x: float, y: float, w: float, h: float,
                        snap: dict, now: float) -> None:
        st = snap.get("status", "IDLE")
        st_col = OK if st == "COMPLETED" else (
            WARN if st in ("GENERATING", "EDITING") else (HOT if st == "FAILED" else self.acc)
        )
        self.panel(p, QRectF(x, y, w, h), 0.12, active=(st in ("GENERATING", "EDITING")))

        self.text(p, x + 20, y + 14, "ENGINE STATUS", self.font("mono", 11), DIM)
        self.text(p, x + 20, y + 34, st, self.font("display", 20), st_col)

        prov = snap.get("provider") or "AUTO ROUTER"
        model = snap.get("model") or "default"
        self.text(p, x + 260, y + 14, "PROVIDER / MODEL", self.font("mono", 11), DIM)
        self.text(p, x + 260, y + 36, f"{prov} · {model}"[:34], self.font("mono", 14), TEXT)

        ar = snap.get("aspect_ratio") or "1:1"
        mode_lbl = f"{snap.get('mode', 'generate').upper()} · {ar}"
        self.text(p, x + 760, y + 14, "MODE / ASPECT", self.font("mono", 11), DIM)
        self.text(p, x + 760, y + 36, mode_lbl, self.font("mono", 14), self.acc)

        stage = snap.get("stage") or "Ready"
        if st in ("GENERATING", "EDITING"):
            stage = f"{stage} ({snap.get('elapsed', 0.0):.1f}s)"
        elif snap.get("error"):
            stage = snap["error"][:48]
        self.text(p, x + w - 20, y + 14, "STAGE", self.font("mono", 11), DIM, align="r")
        self.text(p, x + w - 20, y + 36, stage[:44], self.font("mono", 13),
                  HOT if st == "FAILED" else TEXT, align="r")

        # Thin animated progress strip along bottom of telemetry card
        pct = float(snap.get("progress") or 0.0)
        if st in ("GENERATING", "EDITING"):
            pct = max(pct, 0.25 + 0.55 * (0.5 + 0.5 * math.sin(now * 2.6)))
        if pct > 0:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_q(st_col, 210))
            p.drawRect(QRectF(x, y + h - 4, w * min(1.0, pct), 4))

    def _draw_preview_stage(self, p: QPainter, r: QRectF, snap: dict, now: float) -> None:
        self.panel(p, r, 0.08)
        st = snap.get("status", "IDLE")
        active_file = snap.get("active_file", "")
        src_file = snap.get("source_image", "")
        compare = bool(snap.get("compare_mode") and src_file and active_file)

        if st in ("GENERATING", "EDITING"):
            cx, cy = r.center().x(), r.center().y() - 20
            rad = 90.0
            p.setPen(QPen(_q(DIM, 65), 8))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), rad, rad)
            ang = (now * 210.0) % 360.0
            p.setPen(QPen(_q(WARN, 230), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(cx - rad, cy - rad, rad * 2, rad * 2), int(-ang * 16), -120 * 16)
            self.text(p, cx, cy - 12, st, self.font("display", 22), WARN, align="c", glow=True)
            self.text(p, cx, cy + 120, snap.get("stage", "Synthesizing..."),
                      self.font("mono", 15), TEXT, align="c")
            self.text(p, cx, cy + 148, f"\"{snap.get('prompt', '')[:64]}\"",
                      self.font("mono", 13), DIM, align="c")
            return

        pix = self._load_pix(active_file)
        if pix is None:
            cx, cy = r.center().x(), r.center().y()
            self.text(p, cx, cy - 26, "NO IMAGE LOADED", self.font("display", 26), self.acc, align="c")
            self.text(p, cx, cy + 14,
                      "Say: \"Jarvis, generate a futuristic city\" or \"Make this image look like a 3D render\"",
                      self.font("mono", 14), DIM, align="c")
            if st == "FAILED" and snap.get("error"):
                self.text(p, cx, cy + 54, snap["error"][:88], self.font("mono", 13), HOT, align="c")
            return

        inner = QRectF(r.left() + 14, r.top() + 14, r.width() - 28, r.height() - 28)
        target_rect = self._fit_rect(inner, pix.width(), pix.height())

        if compare:
            src_pix = self._load_pix(src_file)
            if src_pix is not None:
                split_x = r.left() + r.width() * self._split_ratio
                # Left: ORIGINAL
                p.save()
                p.setClipRect(QRectF(r.left(), r.top(), split_x - r.left(), r.height()))
                src_rect = self._fit_rect(inner, src_pix.width(), src_pix.height())
                p.drawPixmap(src_rect.toRect(), src_pix)
                p.restore()
                # Right: EDITED
                p.save()
                p.setClipRect(QRectF(split_x, r.top(), r.right() - split_x, r.height()))
                p.drawPixmap(target_rect.toRect(), pix)
                p.restore()
                # Divider line + badges
                p.setPen(QPen(_q(self.acc, 230), 2.5))
                p.drawLine(QPointF(split_x, r.top() + 8), QPointF(split_x, r.bottom() - 8))
                self.text(p, r.left() + 22, r.top() + 20, "BEFORE (ORIGINAL)",
                          self.font("mono", 12), WARN)
                self.text(p, r.right() - 22, r.top() + 20, "AFTER (EDITED)",
                          self.font("mono", 12), OK, align="r")
                self.text(p, r.center().x(), r.bottom() - 28,
                          "CLICK IMAGE TO MOVE SPLIT DIVIDER",
                          self.font("mono", 11), DIM, align="c")
                return

        p.drawPixmap(target_rect.toRect(), pix)
        if active_file:
            self.text(p, r.left() + 20, r.bottom() - 28,
                      f"{Path(active_file).name}  ({pix.width()}×{pix.height()})",
                      self.font("mono", 12), DIM)

    def _draw_sidebar(self, p: QPainter, x: float, y: float, w: float, h: float, snap: dict) -> None:
        self.panel(p, QRectF(x, y, w, h), 0.10)
        self.text(p, x + 18, y + 18, "PROMPT & DETAILS", self.font("display", 16), self.acc)

        prompt = snap.get("prompt") or "—"
        # Word-wrap into up to 4 short lines
        words = prompt.split()
        lines, cur = [], ""
        for wd in words:
            cand = f"{cur} {wd}".strip()
            if len(cand) > 42:
                lines.append(cur)
                cur = wd
            else:
                cur = cand
        if cur:
            lines.append(cur)
        for i, ln in enumerate(lines[:4]):
            self.text(p, x + 18, y + 48 + i * 22, ln, self.font("mono", 13), TEXT)

        style = snap.get("style") or "default"
        self.text(p, x + 18, y + 150, f"STYLE: {style.upper()}", self.font("mono", 12), DIM)

        # Variation selector thumbnails
        self.text(p, x + 18, y + 190, "VARIATIONS", self.font("display", 15), self.acc)
        files = snap.get("files") or []
        sel = snap.get("selected_idx", 0)
        if not files:
            self.text(p, x + 18, y + 222, "No variations generated yet.", self.font("mono", 12), DIM)
        else:
            tw, th = 94.0, 94.0
            for idx, fpath in enumerate(files[:4]):
                vx = x + 18 + idx * (tw + 12)
                vy = y + 220
                vr = QRectF(vx, vy, tw, th)
                is_sel = (idx == sel)
                over = self.hit(vr, f"var:{idx}")
                self.panel(p, vr, 0.28 if is_sel else (0.16 if over else 0.06), active=is_sel)
                vpix = self._load_pix(fpath)
                if vpix is not None:
                    fit = self._fit_rect(QRectF(vx + 4, vy + 4, tw - 8, th - 8),
                                         vpix.width(), vpix.height())
                    p.drawPixmap(fit.toRect(), vpix)
                self.text(p, vx + 6, vy + th - 18, f"V{idx + 1}",
                          self.font("mono", 11), self.acc if is_sel else TEXT)

        # Prompt history list
        self.text(p, x + 18, y + 340, "PROMPT HISTORY", self.font("display", 15), self.acc)
        history = STUDIO.manager.load_history()
        if not history:
            self.text(p, x + 18, y + 372, "History is empty.", self.font("mono", 12), DIM)
        else:
            for idx, item in enumerate(history[:5]):
                hy = y + 372 + idx * 46
                hr = QRectF(x + 14, hy, w - 28, 40)
                is_cur = (item.get("id") == snap.get("entry_id"))
                over = self.hit(hr, f"hist:{item.get('id', '')}")
                self.panel(p, hr, 0.24 if is_cur else (0.14 if over else 0.05), active=is_cur)
                p_txt = str(item.get("prompt") or "")[:32]
                meta = f"{item.get('mode', 'gen').upper()} · {item.get('created_at', '')[11:16]}"
                self.text(p, x + 24, hy + 6, p_txt, self.font("mono", 12), TEXT)
                self.text(p, x + 24, hy + 22, meta, self.font("mono", 10), DIM)

    def _draw_actions(self, p: QPainter, x: float, y: float, w: float, h: float,
                      snap: dict, st: str, now: float) -> None:
        self.panel(p, QRectF(x, y, w, h), 0.10)
        has_img = bool(snap.get("active_file"))
        has_src = bool(snap.get("source_image"))
        is_busy = st in ("GENERATING", "EDITING")

        if is_busy:
            buttons = [("btn:cancel", "CANCEL GENERATION", HOT)]
        else:
            buttons = [
                ("btn:open", "OPEN FILE", self.acc if has_img else DIM),
                ("btn:copy", "COPY IMAGE", self.acc if has_img else DIM),
                ("btn:export", "EXPORT AS", self.acc if has_img else DIM),
                ("btn:regen", "REGENERATE", OK if has_img else DIM),
                ("btn:compare", "COMPARE: ON" if snap.get("compare_mode") else "COMPARE",
                 WARN if has_src else DIM),
                ("btn:wallpaper", "SET WALLPAPER", self.acc if has_img else DIM),
                ("btn:delete", "DELETE", HOT if has_img else DIM),
            ]

        gap = 12.0
        bw = (w - 40 - gap * (len(buttons) - 1)) / max(1, len(buttons))
        bh = 50.0
        by = y + 22.0
        for i, (key, label, col) in enumerate(buttons):
            bx = x + 20 + i * (bw + gap)
            br = QRectF(bx, by, bw, bh)
            over = self.hit(br, key)
            p.setPen(QPen(_q(col, 200 if over else 110), 1.5 if over else 1))
            p.setBrush(_q(BG, 220 if over else 150))
            p.drawRect(br)
            self.text(p, bx + bw / 2, by + 16, label, self.font("display", 13),
                      col if over else TEXT, align="c")

        notice = self._notice if now < self._notice_until else (
            f"Folder: {STUDIO.manager.output_dir()}"
        )
        self.text(p, x + 20, y + 92, notice[:110], self.font("mono", 12),
                  OK if now < self._notice_until else DIM)

    def clicked(self, key: str) -> None:
        snap = STUDIO.snapshot()
        active = snap.get("active_file", "")

        if key.startswith("var:"):
            try:
                idx = int(key.split(":", 1)[1])
                picked = STUDIO.select_variation(idx)
                if picked:
                    self.set_notice(f"Selected variation {idx + 1}: {Path(picked).name}")
            except Exception:
                pass
            return

        if key.startswith("hist:"):
            eid = key.split(":", 1)[1]
            entry = STUDIO.manager.get_entry(eid)
            if entry:
                STUDIO.load_entry(entry)
                self.set_notice(f"Loaded '{entry.get('prompt', '')[:40]}'")
            return

        if key == "btn:cancel":
            STUDIO.cancel()
            self.set_notice("Cancellation requested.")
            return

        if key == "btn:compare":
            on = STUDIO.toggle_compare()
            self.set_notice("Before/After comparison enabled." if on else "Comparison off.")
            return

        if not active or not Path(active).exists():
            self.set_notice("No active image selected.")
            return

        if key == "btn:open":
            if platform.system() == "Windows":
                os.startfile(active)
            elif platform.system() == "Darwin":
                subprocess.run(["open", active], check=False)
            else:
                subprocess.run(["xdg-open", active], check=False)
            self.set_notice(f"Opened {Path(active).name}")
            return

        if key == "btn:copy":
            pix = self._load_pix(active)
            if pix is not None:
                cb = QGuiApplication.clipboard()
                if cb is not None:
                    cb.setPixmap(pix)
                    self.set_notice("Copied image to clipboard.")
            return

        if key == "btn:export":
            dest, _ = QFileDialog.getSaveFileName(
                self, "Export Generated Image", Path(active).name,
                "PNG Image (*.png);;JPEG Image (*.jpg);;All Files (*)"
            )
            if dest:
                from PIL import Image
                with Image.open(active) as im:
                    if dest.lower().endswith((".jpg", ".jpeg")) and im.mode != "RGB":
                        im = im.convert("RGB")
                    im.save(dest)
                self.set_notice(f"Exported to {Path(dest).name}")
            return

        if key == "btn:regen":
            entry = STUDIO.manager.get_entry(snap.get("entry_id", ""))
            if entry:
                STUDIO.run_job(
                    mode=entry.get("mode", "generate"),
                    prompt=entry.get("prompt", ""),
                    style=entry.get("style", ""),
                    aspect_ratio=entry.get("aspect_ratio", "1:1"),
                    width=entry.get("width"),
                    height=entry.get("height"),
                    variations=len(entry.get("files") or [1]),
                    provider=entry.get("provider", ""),
                    source_image=entry.get("source_image", ""),
                )
                self.set_notice("Regenerating image...")
            return

        if key == "btn:wallpaper":
            def _wp():
                try:
                    from actions.desktop import set_wallpaper
                    set_wallpaper(active)
                except Exception as exc:
                    print(f"[ImageStudio] wallpaper error: {exc}")
            threading.Thread(target=_wp, daemon=True).start()
            self.set_notice("Updating desktop wallpaper...")
            return

        if key == "btn:delete":
            def _do_del():
                msg = STUDIO.manager.delete_image(active)
                history = STUDIO.manager.load_history()
                if history:
                    STUDIO.load_entry(history[0])
                else:
                    with STUDIO.lock:
                        STUDIO.files = []
                        STUDIO.status = "IDLE"
                self.set_notice(msg)

            if self._player_ref is not None:
                try:
                    from core import confirm as confirm_gate
                    confirm_gate.request(
                        key=f"img_del:{Path(active).name}",
                        title="Delete Generated Image",
                        detail=f"Move '{Path(active).name}' to Recycle Bin?",
                        run=lambda: (_do_del() or f"Deleted {Path(active).name}"),
                        player=self._player_ref,
                    )
                    self.set_notice("Confirm deletion in the banner above.")
                    return
                except Exception:
                    pass
            _do_del()


def show_studio(player) -> bool:
    """Open the AI Image Studio Board on the HUD. Thread-safe."""
    return bool(lb._gui(lambda: lb._open(
        player, "image_studio", ImageStudioBoard,
        lambda b: b.bind_player(player),
    )))

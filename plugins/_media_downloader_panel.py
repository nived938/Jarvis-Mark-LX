"""
plugins/_media_downloader_panel.py — Sci-Fi YouTube & Media Downloader Board for JARVIS HUD.

Renders an animated video thumbnail preview, circular Arc Reactor download progress gauge,
live bandwidth / ETA telemetry, format chips, and interactive playback controls on the central HUD glass.
"""
from __future__ import annotations

import math
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Optional, List, Dict, Any

from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QConicalGradient, QPixmap, QImage

from plugins import _live_panels_core as lb

# UI Color Palette matching JARVIS theme
BG   = (6, 10, 16)
TEXT = (226, 238, 248)
DIM  = (118, 138, 158)
WARN = (255, 196, 64)
HOT  = (255, 84, 96)
OK   = (64, 230, 130)


def _q(rgb, a: int = 255) -> QColor:
    return QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]), int(a))


class _YtDlpSampler:
    """Thread-safe state holder for video metadata and download progress telemetry."""

    def __init__(self):
        self.lock = threading.Lock()
        self.status = "IDLE"  # IDLE, INSPECTING, DOWNLOADING, MERGING, COMPLETED, FAILED
        self.url = ""
        self.title = "No Video Loaded"
        self.uploader = "YouTube Media Engine"
        self.duration_str = "00:00"
        self.duration_s = 0.0
        self.views_str = "—"
        self.likes_str = "—"
        self.quality = "best"
        self.resolution = "—"
        self.format_note = "MP4 (Auto / Highest Available)"
        self.progress_pct = 0.0
        self.speed_bytes = 0.0
        self.speed_str = "0.0 MB/s"
        self.eta_s = 0
        self.eta_str = "--:--"
        self.downloaded_bytes = 0
        self.total_bytes = 0
        self.downloaded_str = "0 MB"
        self.total_str = "0 MB"
        self.dest_file: Optional[Path] = None
        self.thumb_url = ""
        self.thumb_pixmap: Optional[QPixmap] = None
        self.thumb_bytes: Optional[bytes] = None
        self.cancel_requested = False
        self.recent_downloads: List[Dict[str, Any]] = []

    def set_status(self, st: str) -> None:
        with self.lock:
            self.status = st

    def set_quality(self, q: str) -> None:
        with self.lock:
            self.quality = q

    def cancel(self) -> None:
        with self.lock:
            self.cancel_requested = True
            self.status = "CANCELLED"

    def update_info(self, info: Dict[str, Any], url: str = "") -> None:
        with self.lock:
            self.url = url or info.get("webpage_url") or self.url
            self.title = info.get("title") or "YouTube Video"
            self.uploader = info.get("uploader") or info.get("channel") or "Unknown Creator"
            dur = info.get("duration") or 0
            self.duration_s = float(dur)
            m, s = divmod(int(dur), 60)
            h, m = divmod(m, 60)
            self.duration_str = f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

            views = info.get("view_count")
            self.views_str = f"{views:,}" if views else "—"
            likes = info.get("like_count")
            self.likes_str = f"{likes:,}" if likes else "—"

            w = info.get("width")
            h_res = info.get("height")
            if w and h_res:
                self.resolution = f"{w}x{h_res} ({'4K UHD' if h_res >= 2160 else ('1440p QHD' if h_res >= 1440 else ('1080p FHD' if h_res >= 1080 else f'{h_res}p'))})"
            else:
                self.resolution = "Full Resolution (Source)"

            ext = info.get("ext") or "mp4"
            vcodec = info.get("vcodec") or "avc1"
            acodec = info.get("acodec") or "mp4a"
            self.format_note = f"{ext.upper()} ({vcodec.split('.')[0]} / {acodec.split('.')[0]})"

            self.thumb_url = info.get("thumbnail") or ""
            self.status = "READY"
            self.cancel_requested = False

        # Fetch thumbnail in background
        if self.thumb_url:
            threading.Thread(target=self._fetch_thumb, args=(self.thumb_url,), daemon=True).start()

    def _fetch_thumb(self, url: str) -> None:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                data = resp.read()
                with self.lock:
                    self.thumb_bytes = data
        except Exception:
            pass

    def update_progress(self, d: Dict[str, Any]) -> None:
        with self.lock:
            status = d.get("status")
            if status == "downloading":
                self.status = "DOWNLOADING"
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                self.total_bytes = total
                self.downloaded_bytes = downloaded

                if total > 0:
                    self.progress_pct = round((downloaded / total) * 100.0, 1)
                else:
                    self.progress_pct = float(d.get("_percent_str", "0").replace("%", "").strip() or 0.0)

                spd = d.get("speed") or 0.0
                self.speed_bytes = spd
                self.speed_str = f"{spd / (1024 * 1024):.1f} MB/s" if spd > 0 else "—"

                eta = d.get("eta") or 0
                self.eta_s = eta
                if eta:
                    em, es = divmod(int(eta), 60)
                    self.eta_str = f"{em:02d}:{es:02d}"
                else:
                    self.eta_str = "--:--"

                self.downloaded_str = f"{downloaded / (1024 * 1024):.1f} MB"
                self.total_str = f"{total / (1024 * 1024):.1f} MB" if total > 0 else "—"

            elif status == "finished":
                self.status = "MERGING"
                self.progress_pct = 100.0

    def mark_completed(self, path: Path) -> None:
        with self.lock:
            self.status = "COMPLETED"
            self.dest_file = path
            self.progress_pct = 100.0
            size_mb = round(path.stat().st_size / (1024 * 1024), 1) if path.exists() else 0.0
            self.recent_downloads.insert(0, {
                "title": self.title,
                "path": str(path),
                "size_mb": size_mb,
                "time": time.strftime("%H:%M:%S")
            })
            if len(self.recent_downloads) > 8:
                self.recent_downloads.pop()

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "status": self.status,
                "url": self.url,
                "title": self.title,
                "uploader": self.uploader,
                "duration": self.duration_str,
                "views": self.views_str,
                "likes": self.likes_str,
                "quality": self.quality,
                "resolution": self.resolution,
                "format_note": self.format_note,
                "progress": self.progress_pct,
                "speed": self.speed_str,
                "eta": self.eta_str,
                "downloaded": self.downloaded_str,
                "total": self.total_str,
                "dest_file": str(self.dest_file) if self.dest_file else "",
                "thumb_bytes": self.thumb_bytes,
                "recent": list(self.recent_downloads),
            }


# Singleton sampler instance
_SAMPLER = _YtDlpSampler()


class YtDlpHudBoard(lb.Board):
    """Futuristic YouTube & Media Downloader HUD Board with animated progress and controls."""

    def __init__(self, acc, parent=None):
        super().__init__(acc, parent)
        self.pulse = 0.0
        self.sweep_angle = 0.0
        self._cached_thumb: Optional[QPixmap] = None
        self._last_thumb_bytes: Optional[bytes] = None

    def on_open(self) -> None:
        pass

    def on_close(self) -> None:
        pass

    def animating(self) -> bool:
        snap = _SAMPLER.snapshot()
        return snap["status"] in ("DOWNLOADING", "MERGING", "INSPECTING")

    def title(self):
        data = _SAMPLER.snapshot()
        st = data["status"]
        q = data["quality"].upper()
        prog = f"{data['progress']:.1f}%" if st == "DOWNLOADING" else st
        return (
            "YOUTUBE & MEDIA DOWNLOADER",
            f"ENGINE: YT-DLP / FFMPEG  ·  STATE: {st} ({prog})  ·  TARGET: {q}  ·  {time.strftime('%H:%M:%S')}"
        )

    def clicked(self, key: str) -> None:
        if key.startswith("tab:"):
            _SAMPLER.set_quality(key[4:])
        elif key == "btn:folder":
            data = _SAMPLER.snapshot()
            dest = data.get("dest_file")
            if dest and os.path.exists(dest):
                subprocess.run(["explorer", "/select,", os.path.normpath(dest)], check=False)
            else:
                from core.user_dirs import folder as _user_folder
                vdir = _user_folder("Videos") or str(Path.home() / "Videos")
                os.startfile(vdir)
        elif key == "btn:cancel":
            _SAMPLER.cancel()
        elif key == "btn:play":
            data = _SAMPLER.snapshot()
            dest = data.get("dest_file")
            if dest and os.path.exists(dest):
                os.startfile(dest)

    def draw(self, p: QPainter, dt: float, now: float) -> None:
        data = _SAMPLER.snapshot()
        self.pulse = (self.pulse + dt * 2.8) % (2.0 * math.pi)
        self.sweep_angle = (self.sweep_angle + dt * 120.0) % 360.0

        # Layout (Canvas: 1600 × 1000):
        # Left: Video Thumbnail Card & Circular Progress Arc (cx=420, cy=560, r=310)
        # Right Top: Status, Quality, Codec & Bandwidth Cards (x=800, y=170, w=730)
        # Right Mid: Video Metadata & Channel Inspection (x=800, y=395, w=730)
        # Right Bottom: Interactive Controls & Recent Downloads (x=800, y=655, w=730, h=275)
        try:
            self._draw_left_display(p, 420.0, 560.0, 310.0, now, data)
        except Exception as e:
            print(f"[YtDlpBoard] Left display error: {e}")

        try:
            self._draw_status_cards(p, 800.0, 170.0, 730.0, data)
        except Exception as e:
            print(f"[YtDlpBoard] Status cards error: {e}")

        try:
            self._draw_metadata_card(p, 800.0, 395.0, 730.0, data)
        except Exception as e:
            print(f"[YtDlpBoard] Metadata error: {e}")

        try:
            self._draw_bottom_controls(p, 800.0, 655.0, 730.0, 275.0, data)
        except Exception as e:
            print(f"[YtDlpBoard] Controls error: {e}")

    # ── 1. Left Thumbnail Preview & Circular Progress ────────────────────────
    def _draw_left_display(self, p: QPainter, cx: float, cy: float, r: float, now: float, data: dict) -> None:
        st = data.get("status", "IDLE")
        is_dl = (st == "DOWNLOADING")

        # Outer Housing Ring
        p.setPen(QPen(_q(self.acc, 50), 2))
        p.setBrush(_q(BG, 230))
        p.drawEllipse(QPointF(cx, cy), r + 15, r + 15)

        # Concentric Calibration Rings
        for rad, a in [(r * 0.95, 30), (r * 0.70, 40)]:
            p.setPen(QPen(_q(self.acc, a), 1, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), rad, rad)

        # Video Thumbnail Preview Card in Center (Aspect ratio 16:9)
        card_w = 460.0
        card_h = 260.0
        card_x = cx - card_w / 2.0
        card_y = cy - card_h / 2.0 - 30.0
        card_r = QRectF(card_x, card_y, card_w, card_h)

        # Draw Video Thumbnail (if loaded)
        raw_bytes = data.get("thumb_bytes")
        if raw_bytes and raw_bytes != self._last_thumb_bytes:
            self._last_thumb_bytes = raw_bytes
            img = QImage()
            if img.loadFromData(raw_bytes):
                self._cached_thumb = QPixmap.fromImage(img)

        p.save()
        p.setPen(QPen(_q(self.acc, 80), 1.5))
        p.setBrush(_q(BG, 240))
        p.drawRect(card_r)

        if self._cached_thumb and not self._cached_thumb.isNull():
            scaled = self._cached_thumb.scaled(int(card_w - 4), int(card_h - 4),
                                              Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                              Qt.TransformationMode.SmoothTransformation)
            # Clip and draw
            p.setClipRect(card_r.adjusted(2, 2, -2, -2))
            p.drawPixmap(int(card_x + 2), int(card_y + 2), scaled)
        else:
            # Sci-Fi Placeholder Wireframe
            p.setPen(QPen(_q(self.acc, 40), 1))
            p.drawLine(QPointF(card_x, card_y), QPointF(card_x + card_w, card_y + card_h))
            p.drawLine(QPointF(card_x + card_w, card_y), QPointF(card_x, card_y + card_h))
            self.text(p, cx, cy - 36, "AWAITING VIDEO STREAM", self.font("display", 15), DIM, align="c")
            self.text(p, cx, cy - 14, "PASTE LINK OR SAY: 'DOWNLOAD THIS VIDEO'", self.font("mono", 11), self.acc, align="c")

        p.restore()

        # Thumbnail Corner Sci-Fi Brackets
        p.setPen(QPen(_q(self.acc, 200), 2.5))
        # Top-left
        p.drawLine(QPointF(card_x - 4, card_y), QPointF(card_x + 20, card_y))
        p.drawLine(QPointF(card_x, card_y - 4), QPointF(card_x, card_y + 20))
        # Top-right
        p.drawLine(QPointF(card_x + card_w - 20, card_y), QPointF(card_x + card_w + 4, card_y))
        p.drawLine(QPointF(card_x + card_w, card_y - 4), QPointF(card_x + card_w, card_y + 20))
        # Bottom-left
        p.drawLine(QPointF(card_x - 4, card_y + card_h), QPointF(card_x + 20, card_y + card_h))
        p.drawLine(QPointF(card_x, card_y + card_h - 20), QPointF(card_x, card_y + card_h + 4))
        # Bottom-right
        p.drawLine(QPointF(card_x + card_w - 20, card_y + card_h), QPointF(card_x + card_w + 4, card_y + card_h))
        p.drawLine(QPointF(card_x + card_w, card_y + card_h - 20), QPointF(card_x + card_w, card_y + card_h + 4))

        # Duration Pill on Thumbnail
        dur_str = data.get("duration", "00:00")
        if dur_str != "00:00":
            pill_r = QRectF(card_x + card_w - 74, card_y + card_h - 28, 66, 22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_q(BG, 220))
            p.drawRoundedRect(pill_r, 4, 4)
            self.text(p, card_x + card_w - 41, card_y + card_h - 24, dur_str, self.font("mono", 11), TEXT, align="c")

        # ── Circular Download Progress Gauge (Below Thumbnail) ───────────────
        pct = data.get("progress", 0.0)
        frac = min(1.0, max(0.0, pct / 100.0))

        # Outer Progress Arc (270° sweep)
        arc_r = r * 0.90
        start_angle = 225.0
        span_angle = 270.0 * frac

        # Background Track
        p.setPen(QPen(_q(self.acc, 30), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(QRectF(cx - arc_r, cy - arc_r, 2 * arc_r, 2 * arc_r), int(-45 * 16), int(-270 * 16))

        # Active Progress Fill Arc
        arc_col = OK if pct >= 100.0 else (self.acc if pct > 0 else DIM)
        p.setPen(QPen(_q(arc_col, 220), 10, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(QRectF(cx - arc_r, cy - arc_r, 2 * arc_r, 2 * arc_r), int(start_angle * 16), int(-span_angle * 16))

        # Under-Thumbnail Telemetry Strip
        gauge_y = card_y + card_h + 24.0
        if is_dl or st == "COMPLETED":
            pct_text = f"{pct:.1f}%" if pct < 100 else "100% COMPLETE"
            self.text(p, cx, gauge_y, pct_text, self.font("display", 24), arc_col, align="c", glow=True)
            sub_text = f"{data['downloaded']} / {data['total']}  ·  {data['speed']}  ·  ETA: {data['eta']}"
            self.text(p, cx, gauge_y + 30, sub_text, self.font("mono", 12), TEXT, align="c")
        else:
            self.text(p, cx, gauge_y, f"ENGINE STATUS: {st}", self.font("display", 18), self.acc, align="c")
            self.text(p, cx, gauge_y + 26, "YT-DLP STREAM PIPELINE ACTIVE", self.font("mono", 11), DIM, align="c")

    # ── 2. Top Telemetry Cards ───────────────────────────────────────────────
    def _draw_status_cards(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        cw = (w - 30) / 4.0
        ch = 190.0

        st = data.get("status", "IDLE")
        st_col = OK if st == "COMPLETED" else (WARN if st == "DOWNLOADING" else (HOT if st == "FAILED" else self.acc))

        cards = [
            ("STREAM STATUS", st, "PIPELINE ENGINE", st_col),
            ("TARGET QUALITY", data.get("quality", "best").upper(), "STREAM RESOLUTION", self.acc),
            ("CONTAINER / CODEC", "MP4 / AAC", data.get("format_note", "Default")[:20], OK),
            ("TRANSFER SPEED", data.get("speed", "0.0 MB/s"), f"ETA: {data.get('eta', '--:--')}", self.acc),
        ]

        for i, (head, val, sub, col) in enumerate(cards):
            cx = x + i * (cw + 10)
            r = QRectF(cx, y, cw, ch)
            self.panel(p, r, 0.12)
            self.text(p, cx + 16, y + 22, head, self.font("display", 13), DIM)
            self.text(p, cx + 16, y + 90, val[:14], self.font("display", 28), col)
            self.text(p, cx + 16, y + 148, sub, self.font("mono", 11), TEXT)

    # ── 3. Video Metadata & Channel Inspection ───────────────────────────────
    def _draw_metadata_card(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        h = 230.0
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.14, active=True)

        self.text(p, x + 24, y + 24, "TARGET STREAM METADATA & SPECS", self.font("display", 18), self.acc)
        self.text(p, x + w - 24, y + 24, "SOURCE: YOUTUBE / MEDIA API", self.font("mono", 13), OK, align="r")

        # Video Title
        title = data.get("title", "No Title")
        if len(title) > 60:
            title = title[:58] + "..."
        self.text(p, x + 24, y + 62, title, self.font("display", 20), TEXT)

        col_w = (w - 48) / 3.0
        metrics = [
            ("CHANNEL / CREATOR", data.get("uploader", "—")[:22]),
            ("VIDEO DURATION", data.get("duration", "00:00")),
            ("MAX STREAM RES", data.get("resolution", "Source")),
            ("TOTAL VIEWS", data.get("views", "—")),
            ("LIKE COUNT", data.get("likes", "—")),
            ("POST-PROCESSING", "FFMPEG MERGE (MP4)"),
        ]

        for idx, (lbl, val) in enumerate(metrics):
            rx = x + 24 + (idx % 3) * col_w
            ry = y + 105 + (idx // 3) * 60
            self.text(p, rx, ry, lbl, self.font("mono", 11), DIM)
            self.text(p, rx, ry + 22, val, self.font("display", 16), TEXT)

    # ── 4. Interactive Controls & Quality Selector ───────────────────────────
    def _draw_bottom_controls(self, p: QPainter, x: float, y: float, w: float, h: float, data: dict) -> None:
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.10)

        # Quality Selector Tabs Header
        self.text(p, x + 24, y + 20, "SELECT DOWNLOAD QUALITY (CLICK TO SWITCH):", self.font("display", 13), DIM)

        cur_q = data.get("quality", "best").lower()
        q_tabs = [
            ("best", "FULL QUALITY (BEST)"),
            ("1080p", "1080P FHD"),
            ("720p", "720P HD"),
            ("audio", "AUDIO MP3 (320K)"),
        ]
        tw = (w - 48 - 30) / 4.0
        th = 40.0
        ty = y + 46.0

        for i, (key, label) in enumerate(q_tabs):
            tx = x + 24 + i * (tw + 10)
            tr = QRectF(tx, ty, tw, th)
            is_active = (cur_q == key)
            over = self.hit(tr, f"tab:{key}")

            self.panel(p, tr, 0.32 if is_active else (0.18 if over else 0.08), active=is_active)
            col = self.acc if is_active else (TEXT if over else DIM)
            self.text(p, tx + tw / 2, ty + 12, label, self.font("mono", 11), col, align="c")

        # Action Buttons Row
        by = y + 104.0
        bw = (w - 48 - 30) / 4.0
        bh = 46.0

        actions = [
            ("btn:folder", "OPEN FOLDER", self.acc),
            ("btn:play", "PLAY IN HUD", OK),
            ("btn:cancel", "CANCEL TASK", HOT),
            ("btn:info", "INSPECT URL", DIM),
        ]

        for i, (key, label, col) in enumerate(actions):
            bx = x + 24 + i * (bw + 10)
            br = QRectF(bx, by, bw, bh)
            over = self.hit(br, key)

            p.setPen(QPen(_q(col, 180 if over else 100), 1.5 if over else 1))
            p.setBrush(_q(BG, 220 if over else 150))
            p.drawRect(br)
            self.text(p, bx + bw / 2, by + 14, label, self.font("display", 13), col if over else TEXT, align="c")

        # Recent Downloads / Download History
        self.text(p, x + 24, y + 170, "RECENT SAVED VIDEOS (CLICK 'OPEN FOLDER' TO REVEAL):", self.font("display", 13), DIM)
        recent = data.get("recent", [])
        if not recent:
            self.text(p, x + 24, y + 205, "No recent downloads in this session. Say: 'download <url>' to start.", self.font("mono", 12), DIM)
        else:
            for idx, item in enumerate(recent[:2]):
                ry = y + 198 + idx * 30
                rtitle = item.get("title", "Video")[:48]
                rsize = f"{item.get('size_mb', 0)} MB"
                rtime = item.get("time", "")
                self.text(p, x + 24, ry, f"▸ {rtitle}", self.font("mono", 13), TEXT)
                self.text(p, x + 540, ry, rsize, self.font("mono", 12), self.acc)
                self.text(p, x + 650, ry, rtime, self.font("mono", 12), OK)


def show_downloader(player) -> bool:
    """Open the YouTube & Media Downloader Board on the HUD."""
    return bool(lb._gui(lambda: lb._open(player, "media_downloader", YtDlpHudBoard)))

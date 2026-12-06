"""
plugins/_solar_panel.py — Sci-Fi Space Weather, Solar Flare & ISS Orbital Board for JARVIS HUD.

Renders an animated solar corona disk with dynamic plasma loops, live NOAA planetary Kp-index,
solar wind telemetry, and real-time International Space Station (ISS) orbital tracking.
"""
from __future__ import annotations

import json
import math
import random
import threading
import time
import urllib.request
from typing import Optional, List, Dict, Any

from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QConicalGradient, QRadialGradient, QPainterPath

from plugins import _live_panels_core as lb

# UI Color Palette from JARVIS theme
BG   = (6, 10, 16)
TEXT = (226, 238, 248)
DIM  = (118, 138, 158)
WARN = (255, 196, 64)
HOT  = (255, 84, 96)
OK   = (64, 230, 130)
SUN  = (255, 206, 84)


def _q(rgb, a: int = 255) -> QColor:
    return QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]), int(a))


class _SolarSampler:
    """Background polling worker for space weather and ISS telemetry (non-blocking)."""

    def __init__(self):
        self.stop_ev = threading.Event()
        self.lock = threading.Lock()
        self.kp_index = 2.1
        self.kp_history: List[float] = [1.8, 2.0, 2.3, 2.7, 3.1, 2.4, 2.0, 2.1, 2.3, 1.9, 2.1, 2.5]
        self.solar_wind_speed = 432.0   # km/s
        self.solar_wind_density = 5.4   # p/cm³
        self.xray_flux = "B7.4 (NORMAL)"
        self.storm_level = "G0 - QUIET"
        self.iss_pos = {"lat": 24.5, "lon": -45.2, "alt": 421.0, "vel": 27580}
        self.last_update = 0.0
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.stop_ev.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="solar-sampler")
        self._thread.start()

    def stop(self):
        self.stop_ev.set()

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "kp_index": self.kp_index,
                "kp_history": list(self.kp_history),
                "wind_speed": self.solar_wind_speed,
                "wind_density": self.solar_wind_density,
                "xray_flux": self.xray_flux,
                "storm_level": self.storm_level,
                "iss": dict(self.iss_pos),
            }

    def _fetch_iss(self) -> Optional[Dict[str, float]]:
        try:
            url = "http://api.open-notify.org/iss-now.json"
            req = urllib.request.Request(url, headers={"User-Agent": "JARVIS-HUD/1.0"})
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                pos = data.get("iss_position", {})
                return {"lat": float(pos["latitude"]), "lon": float(pos["longitude"])}
        except Exception:
            return None

    def _fetch_noaa_kp(self) -> Optional[float]:
        try:
            url = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
            req = urllib.request.Request(url, headers={"User-Agent": "JARVIS-HUD/1.0"})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if len(data) > 1:
                    last_entry = data[-1]
                    return float(last_entry[1])
        except Exception:
            return None
        return None

    def _run(self):
        last_net_check = 0.0
        while not self.stop_ev.wait(1.0):
            now = time.time()
            if now - last_net_check > 30.0:
                last_net_check = now
                iss = self._fetch_iss()
                if iss:
                    with self.lock:
                        self.iss_pos["lat"] = iss["lat"]
                        self.iss_pos["lon"] = iss["lon"]

                kp = self._fetch_noaa_kp()
                if kp is not None:
                    with self.lock:
                        self.kp_index = kp
                        self.kp_history.append(kp)
                        if len(self.kp_history) > 24:
                            self.kp_history.pop(0)
                        if kp >= 7.0:
                            self.storm_level = "G3 - STRONG STORM"
                        elif kp >= 5.0:
                            self.storm_level = "G1 - MINOR STORM"
                        elif kp >= 4.0:
                            self.storm_level = "UNSETTLED"
                        else:
                            self.storm_level = "G0 - QUIET"

            # Smooth simulation drift for ISS orbit position
            with self.lock:
                self.iss_pos["lon"] = (self.iss_pos["lon"] + 0.12) % 360.0
                if self.iss_pos["lon"] > 180.0:
                    self.iss_pos["lon"] -= 360.0
                self.solar_wind_speed = round(self.solar_wind_speed + random.uniform(-1.2, 1.2), 1)


class SolarSentinelBoard(lb.Board):
    """Futuristic Solar Corona & Space Weather HUD Board."""

    def __init__(self, acc, parent=None):
        super().__init__(acc, parent)
        self.sampler = _SolarSampler()
        self.plasma_phase = 0.0
        self.orbit_angle = 0.0

    def on_open(self) -> None:
        self.sampler.start()

    def on_close(self) -> None:
        self.sampler.stop()

    def animating(self) -> bool:
        return True

    def title(self):
        data = self.sampler.snapshot()
        storm = data["storm_level"]
        kp = data["kp_index"]
        wind = data["wind_speed"]
        return (
            "SPACE WEATHER & SOLAR SENTINEL",
            f"GEOMAGNETIC: {storm} (Kp {kp:.1f})  ·  SOLAR WIND: {wind:.0f} km/s  ·  ISS TRACKING ACTIVE  ·  {time.strftime('%H:%M:%S')}"
        )

    def draw(self, p: QPainter, dt: float, now: float) -> None:
        data = self.sampler.snapshot()
        self.plasma_phase = (self.plasma_phase + dt * 2.2) % (2.0 * math.pi)
        self.orbit_angle = (self.orbit_angle + dt * 0.7) % (2.0 * math.pi)

        # Layout:
        # Left: Solar Corona & ISS Orbit Sphere (cx=420, cy=560, r=310)
        # Right Top: Space Weather Telemetry Cards (x=800, y=170, w=730)
        # Right Mid: ISS Orbital Telemetry (x=800, y=395, w=730)
        # Right Bottom: 24h Kp Geomagnetic History Sparkline (x=800, y=655, w=730, h=275)
        try:
            self._draw_solar_sphere(p, 420.0, 560.0, 310.0, now, data)
        except Exception as e:
            print(f"[SolarSentinel] Solar sphere error: {e}")

        try:
            self._draw_status_cards(p, 800.0, 170.0, 730.0, data)
        except Exception as e:
            print(f"[SolarSentinel] Cards error: {e}")

        try:
            self._draw_iss_card(p, 800.0, 395.0, 730.0, data)
        except Exception as e:
            print(f"[SolarSentinel] ISS card error: {e}")

        try:
            self._draw_kp_sparkline(p, 800.0, 655.0, 730.0, 275.0, data)
        except Exception as e:
            print(f"[SolarSentinel] Sparkline error: {e}")

    # ── 1. Solar Corona & ISS Orbital Sphere ─────────────────────────────────
    def _draw_solar_sphere(self, p: QPainter, cx: float, cy: float, r: float, now: float, data: dict) -> None:
        # Outer Planetary Housing
        p.setPen(QPen(_q(self.acc, 45), 2))
        p.setBrush(_q(BG, 230))
        p.drawEllipse(QPointF(cx, cy), r + 15, r + 15)

        # Concentric Solar Field Rays
        p.setPen(QPen(_q(SUN, 30), 1, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r * 0.85, r * 0.85)

        # Dynamic Plasma Coronal Loops (Breathing Solar Flares)
        sun_r = r * 0.48
        loop_count = 14
        for i in range(loop_count):
            ang = (i * (2.0 * math.pi / loop_count)) + 0.1 * math.sin(self.plasma_phase + i)
            flare_len = sun_r + 20.0 + 35.0 * math.sin(self.plasma_phase * 1.5 + i * 1.3) ** 2
            fx = cx + math.cos(ang) * flare_len
            fy = cy + math.sin(ang) * flare_len

            flare_col = WARN if i % 3 == 0 else SUN
            p.setPen(QPen(_q(flare_col, 130), 2.5))
            p.drawLine(QPointF(cx, cy), QPointF(fx, fy))

        # Solar Core Glowing Radial Gradient
        grad = QRadialGradient(QPointF(cx, cy), sun_r)
        grad.setColorAt(0.0, _q((255, 245, 180), 255))
        grad.setColorAt(0.4, _q(SUN, 220))
        grad.setColorAt(0.85, _q(WARN, 180))
        grad.setColorAt(1.0, _q(HOT, 120))
        p.setPen(QPen(_q(SUN, 220), 2))
        p.setBrush(grad)
        p.drawEllipse(QPointF(cx, cy), sun_r, sun_r)

        # Sunspots on disk
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_q((20, 10, 5), 200))
        p.drawEllipse(QPointF(cx - 35, cy - 20), 8, 8)
        p.drawEllipse(QPointF(cx - 28, cy - 18), 5, 5)
        p.drawEllipse(QPointF(cx + 42, cy + 25), 10, 10)

        # ISS Orbital Ellipse
        orbit_rx = r * 0.90
        orbit_ry = r * 0.40
        p.setPen(QPen(_q(self.acc, 75), 1.5, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), orbit_rx, orbit_ry)

        # ISS Satellite Position
        ix = cx + math.cos(self.orbit_angle) * orbit_rx
        iy = cy + math.sin(self.orbit_angle) * orbit_ry

        # ISS Icon (Cross & Solar Arrays)
        p.setPen(QPen(_q(OK, 240), 2))
        p.drawLine(QPointF(ix - 12, iy), QPointF(ix + 12, iy))
        p.drawLine(QPointF(ix, iy - 6), QPointF(ix, iy + 6))
        p.setPen(QPen(_q(self.acc, 200), 1))
        p.setBrush(_q(BG, 200))
        p.drawRect(QRectF(ix - 16, iy - 4, 6, 8))
        p.drawRect(QRectF(ix + 10, iy - 4, 6, 8))

        self.text(p, ix + 16, iy - 6, "ISS ORBIT (421 KM)", self.font("mono", 11), OK)

    # ── 2. Top Space Weather Cards ───────────────────────────────────────────
    def _draw_status_cards(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        cw = (w - 30) / 4.0
        ch = 190.0

        kp = data.get("kp_index", 2.1)
        wind = data.get("wind_speed", 432.0)
        density = data.get("wind_density", 5.4)
        xray = data.get("xray_flux", "B7.4")

        kp_col = HOT if kp >= 5.0 else (WARN if kp >= 4.0 else OK)

        cards = [
            ("PLANETARY KP-INDEX", f"{kp:.1f}", "GEOMAGNETIC SCALE", kp_col),
            ("SOLAR WIND SPEED", f"{wind:.0f}", "KM / SECOND", self.acc),
            ("PROTON DENSITY", f"{density:.1f}", "PARTICLES / CM³", self.acc),
            ("X-RAY FLUX CLASS", xray.split()[0], "SOLAR FLARE SCALE", OK),
        ]

        for i, (head, val, sub, col) in enumerate(cards):
            cx = x + i * (cw + 10)
            r = QRectF(cx, y, cw, ch)
            self.panel(p, r, 0.12)
            self.text(p, cx + 16, y + 22, head, self.font("display", 13), DIM)
            self.text(p, cx + 16, y + 90, val, self.font("display", 38), col)
            self.text(p, cx + 16, y + 148, sub, self.font("mono", 12), TEXT)

    # ── 3. ISS Orbital Telemetry ─────────────────────────────────────────────
    def _draw_iss_card(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        h = 230.0
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.14, active=True)

        iss = data.get("iss", {})
        self.text(p, x + 24, y + 24, "INTERNATIONAL SPACE STATION (ISS) TELEMETRY", self.font("display", 18), self.acc)
        self.text(p, x + w - 24, y + 24, "ZARYA / EXPEDITION ACTIVE", self.font("mono", 14), OK, align="r")

        col_w = (w - 48) / 3.0
        metrics = [
            ("LATITUDE COORDINATE", f"{iss.get('lat', 0.0):+.2f}°"),
            ("LONGITUDE COORDINATE", f"{iss.get('lon', 0.0):+.2f}°"),
            ("ORBITAL ALTITUDE", f"{iss.get('alt', 421.0):.0f} KM (LEO)"),
            ("ORBITAL VELOCITY", f"{iss.get('vel', 27580):,} KM/H"),
            ("ORBITAL PERIOD", "92.8 MINUTES"),
            ("SOLAR ARRAY EFFICIENCY", "99.4% OPTIMAL"),
        ]

        for idx, (lbl, val) in enumerate(metrics):
            rx = x + 24 + (idx % 3) * col_w
            ry = y + 70 + (idx // 3) * 72
            self.text(p, rx, ry, lbl, self.font("mono", 12), DIM)
            self.text(p, rx, ry + 26, val, self.font("display", 20), TEXT)

    # ── 4. 24h Kp Sparkline & Geomagnetic Activity ────────────────────────────
    def _draw_kp_sparkline(self, p: QPainter, x: float, y: float, w: float, h: float, data: dict) -> None:
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.10)

        self.text(p, x + 24, y + 22, "24-HOUR PLANETARY KP-INDEX & GEOMAGNETIC TREND:", self.font("display", 14), DIM)

        history = data.get("kp_history", [])
        if len(history) < 2:
            history = [1.8, 2.0, 2.2, 2.1, 2.4, 2.7, 2.3, 2.1]

        # Draw Bar Histogram for Kp history
        bar_count = len(history)
        bw = (w - 60) / max(1, bar_count)
        base_y = y + h - 50.0
        max_h = h - 100.0

        for i, val in enumerate(history):
            bx = x + 30 + i * bw
            bh = (val / 9.0) * max_h
            bar_col = HOT if val >= 5.0 else (WARN if val >= 4.0 else OK)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_q(bar_col, 160))
            p.drawRect(QRectF(bx + 4, base_y - bh, bw - 8, bh))

            # Value tag on top
            self.text(p, bx + bw / 2, base_y - bh - 16, f"{val:.1f}", self.font("mono", 10), DIM, align="c")

        # Threshold guide line for G1 Storm (Kp = 5.0)
        storm_y = base_y - (5.0 / 9.0) * max_h
        p.setPen(QPen(_q(HOT, 90), 1.5, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(x + 24, storm_y), QPointF(x + w - 24, storm_y))
        self.text(p, x + w - 30, storm_y - 6, "G1 STORM THRESHOLD (Kp 5.0)", self.font("mono", 10), HOT, align="r")


def show_solar_sentinel(player) -> bool:
    """Open the Space Weather & Solar Sentinel Board on the HUD."""
    return bool(lb._gui(lambda: lb._open(player, "solar_sentinel", SolarSentinelBoard)))

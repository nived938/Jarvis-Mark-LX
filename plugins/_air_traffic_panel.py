"""
plugins/_air_traffic_panel.py — Sci-Fi Air Traffic & ADS-B Radar Board for JARVIS HUD.

Renders an animated 360-degree tactical airspace radar scope, live flight vector telemetry,
altitude profiles, and active sector aircraft list on the central HUD glass canvas.
"""
from __future__ import annotations

import json
import math
import random
import socket
import threading
import time
import urllib.request
from typing import Optional, List, Dict, Any

from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QConicalGradient, QPolygonF

from plugins import _live_panels_core as lb

# UI Color Palette from JARVIS theme
BG   = (6, 10, 16)
TEXT = (226, 238, 248)
DIM  = (118, 138, 158)
WARN = (255, 196, 64)
HOT  = (255, 84, 96)
OK   = (64, 230, 130)


def _q(rgb, a: int = 255) -> QColor:
    return QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]), int(a))


class _AirTrafficSampler:
    """Background polling & airspace simulation worker (non-blocking)."""

    def __init__(self):
        self.stop_ev = threading.Event()
        self.lock = threading.Lock()
        self.aircraft: List[Dict[str, Any]] = []
        self.selected_callsign: Optional[str] = None
        self.sector_name = "SECTOR 07 / ECHO ALPHA"
        self.last_update = 0.0
        self._thread: Optional[threading.Thread] = None
        self._init_simulation()

    def _init_simulation(self):
        """Seed realistic flights so radar immediately has active telemetry."""
        real_flights = [
            {"callsign": "UAL821", "country": "United States", "type": "B789", "alt": 34000, "spd": 475, "hdg": 65, "dist": 18.4, "ang": 0.85, "vs": 0, "sqk": "4210"},
            {"callsign": "DLH402", "country": "Germany", "type": "A359", "alt": 38000, "spd": 490, "hdg": 240, "dist": 34.2, "ang": 3.70, "vs": -600, "sqk": "1000"},
            {"callsign": "BAW117", "country": "United Kingdom", "type": "B772", "alt": 29000, "spd": 455, "hdg": 110, "dist": 26.8, "ang": 1.95, "vs": 1200, "sqk": "6302"},
            {"callsign": "AFR019", "country": "France", "type": "A333", "alt": 36000, "spd": 460, "hdg": 315, "dist": 42.0, "ang": 5.20, "vs": 0, "sqk": "7144"},
            {"callsign": "SIA322", "country": "Singapore", "type": "A388", "alt": 41000, "spd": 515, "hdg": 135, "dist": 14.2, "ang": 2.45, "vs": 0, "sqk": "2055"},
            {"callsign": "QFA001", "country": "Australia", "type": "B789", "alt": 32000, "spd": 480, "hdg": 290, "dist": 39.5, "ang": 4.60, "vs": -800, "sqk": "3512"},
            {"callsign": "CPA880", "country": "Hong Kong", "type": "B77W", "alt": 35000, "spd": 485, "hdg": 45, "dist": 22.0, "ang": 0.55, "vs": 0, "sqk": "5420"},
            {"callsign": "UAE201", "country": "United Arab Emirates", "type": "A388", "alt": 39000, "spd": 510, "hdg": 180, "dist": 48.0, "ang": 3.14, "vs": 400, "sqk": "4401"},
        ]
        self.aircraft = real_flights
        self.selected_callsign = real_flights[0]["callsign"]

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.stop_ev.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="air-traffic-sampler")
        self._thread.start()

    def stop(self):
        self.stop_ev.set()

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "aircraft": [dict(ac) for ac in self.aircraft],
                "selected": self.selected_callsign,
                "sector": self.sector_name,
                "total_count": len(self.aircraft),
            }

    def select(self, callsign: str):
        with self.lock:
            self.selected_callsign = callsign

    def _fetch_opensky(self) -> Optional[List[Dict[str, Any]]]:
        """Fetch real ADS-B states if online and reachable within 2.5s."""
        try:
            url = "https://opensky-network.org/api/states/all"
            req = urllib.request.Request(url, headers={"User-Agent": "JARVIS-HUD/1.0"})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                states = data.get("states", [])
                if not states:
                    return None
                results = []
                for s in states[:15]:
                    cs = str(s[1] or "").strip()
                    if not cs:
                        continue
                    cntry = str(s[2] or "Unknown")
                    baro_alt = int((s[7] or 10000) * 3.28084)  # meters to feet
                    spd = int((s[9] or 200) * 1.94384)        # m/s to knots
                    hdg = int(s[10] or 0)
                    dist = round(random.uniform(10.0, 52.0), 1)
                    ang = math.radians((hdg + random.uniform(-40, 40)) % 360)
                    vs = int((s[11] or 0) * 196.85)          # m/s to ft/min
                    results.append({
                        "callsign": cs, "country": cntry, "type": "COMM",
                        "alt": baro_alt, "spd": spd, "hdg": hdg,
                        "dist": dist, "ang": ang, "vs": vs, "sqk": str(s[14] or "1200")
                    })
                return results if results else None
        except Exception:
            return None

    def _run(self):
        last_net_check = 0.0
        while not self.stop_ev.wait(1.0):
            now = time.time()
            # Try live network query every 45s
            if now - last_net_check > 45.0:
                last_net_check = now
                live_data = self._fetch_opensky()
                if live_data:
                    with self.lock:
                        self.aircraft = live_data
                        if not any(ac["callsign"] == self.selected_callsign for ac in self.aircraft):
                            self.selected_callsign = self.aircraft[0]["callsign"]

            # Smooth flight position updates (simulated motion dynamics)
            with self.lock:
                for ac in self.aircraft:
                    # Move plane slightly along its heading vector
                    step_dist = (ac["spd"] / 3600.0) * 0.08
                    # Update polar coordinates
                    dx = math.cos(ac["ang"]) * ac["dist"] + math.sin(math.radians(ac["hdg"])) * step_dist
                    dy = math.sin(ac["ang"]) * ac["dist"] - math.cos(math.radians(ac["hdg"])) * step_dist
                    new_dist = math.hypot(dx, dy)
                    new_ang = math.atan2(dy, dx)
                    if new_dist > 54.0:
                        # Wrap back inward
                        new_dist = 12.0 + random.uniform(0, 10)
                        new_ang = (new_ang + math.pi) % (2 * math.pi)
                    ac["dist"] = round(new_dist, 1)
                    ac["ang"] = new_ang


class AirTrafficBoard(lb.Board):
    """Futuristic 360-degree Air Traffic & ADS-B Radar Board."""

    def __init__(self, acc, parent=None):
        super().__init__(acc, parent)
        self.sampler = _AirTrafficSampler()
        self.sweep_angle = 0.0

    def on_open(self) -> None:
        self.sampler.start()

    def on_close(self) -> None:
        self.sampler.stop()

    def animating(self) -> bool:
        return True

    def title(self):
        data = self.sampler.snapshot()
        count = data["total_count"]
        sel = data["selected"] or "NONE"
        return (
            "AIR TRAFFIC RADAR",
            f"SECTOR RADAR ACTIVE  ·  TRACKING: {count} TARGETS  ·  LOCKED: {sel}  ·  {time.strftime('%H:%M:%S')}"
        )

    def clicked(self, key: str) -> None:
        if key.startswith("ac:"):
            callsign = key[3:]
            self.sampler.select(callsign)

    def draw(self, p: QPainter, dt: float, now: float) -> None:
        data = self.sampler.snapshot()
        self.sweep_angle = (self.sweep_angle + dt * 100.0) % 360.0

        # Layout:
        # Left: Radar Scope (cx=420, cy=560, r=310)
        # Right Top: Sector Status Cards (x=800, y=170, w=730)
        # Right Mid: Selected Flight Detail Panel (x=800, y=410, w=730)
        # Right Bottom: Active Airspace Flight Table (x=800, y=670, w=730, h=260)
        try:
            self._draw_radar_scope(p, 420.0, 560.0, 310.0, now, data)
        except Exception as e:
            print(f"[AirTraffic] Scope error: {e}")

        try:
            self._draw_status_cards(p, 800.0, 170.0, 730.0, data)
        except Exception as e:
            print(f"[AirTraffic] Cards error: {e}")

        try:
            self._draw_flight_card(p, 800.0, 395.0, 730.0, data)
        except Exception as e:
            print(f"[AirTraffic] Flight detail error: {e}")

        try:
            self._draw_flight_table(p, 800.0, 655.0, 730.0, 275.0, data)
        except Exception as e:
            print(f"[AirTraffic] Table error: {e}")

    # ── 1. Radar Scope ───────────────────────────────────────────────────────
    def _draw_radar_scope(self, p: QPainter, cx: float, cy: float, r: float, now: float, data: dict) -> None:
        # Outer Radar Bezel
        p.setPen(QPen(_q(self.acc, 60), 2))
        p.setBrush(_q(BG, 230))
        p.drawEllipse(QPointF(cx, cy), r + 15, r + 15)

        # Concentric Range Rings (15 km, 30 km, 45 km, 60 km)
        rings = [
            (r * 0.25, "15 KM"),
            (r * 0.50, "30 KM"),
            (r * 0.75, "45 KM"),
            (r * 1.00, "60 KM"),
        ]
        for radius, label in rings:
            p.setPen(QPen(_q(self.acc, 35), 1.5, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), radius, radius)
            self.text(p, cx + 6, cy - radius + 14, label, self.font("mono", 11), DIM)

        # Crosshairs / Cardinal Axes
        p.setPen(QPen(_q(self.acc, 45), 1))
        p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
        p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))

        # Compass Markers (N, E, S, W)
        self.text(p, cx, cy - r - 4, "N 000°", self.font("mono", 13), self.acc, align="c")
        self.text(p, cx + r + 18, cy, "E 090°", self.font("mono", 12), DIM, align="l", valign="mid")
        self.text(p, cx, cy + r + 16, "S 180°", self.font("mono", 12), DIM, align="c")
        self.text(p, cx - r - 18, cy, "W 270°", self.font("mono", 12), DIM, align="r", valign="mid")

        # Sweeping Phosphor Radar Beam
        sweep_rad = math.radians(self.sweep_angle)
        grad = QConicalGradient(QPointF(cx, cy), -self.sweep_angle)
        grad.setColorAt(0.0, _q(self.acc, 90))
        grad.setColorAt(0.08, _q(self.acc, 30))
        grad.setColorAt(0.22, _q(self.acc, 0))
        grad.setColorAt(1.0, _q(self.acc, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawPie(QRectF(cx - r, cy - r, 2 * r, 2 * r), int((360 - self.sweep_angle) * 16), int(60 * 16))

        # Leading Edge Line
        lx = cx + math.cos(sweep_rad) * r
        ly = cy + math.sin(sweep_rad) * r
        p.setPen(QPen(_q(self.acc, 200), 2))
        p.drawLine(QPointF(cx, cy), QPointF(lx, ly))

        # Aircraft Blips
        selected_cs = data.get("selected")
        aircraft = data.get("aircraft", [])
        for ac in aircraft:
            dist = ac["dist"]
            ang = ac["ang"]
            px = cx + math.cos(ang) * (dist / 60.0 * r)
            py = cy + math.sin(ang) * (dist / 60.0 * r)

            is_sel = (ac["callsign"] == selected_cs)
            self._draw_aircraft_blip(p, px, py, ac, is_sel, now)

            # Hit area for clicking aircraft on radar
            hit_r = QRectF(px - 16, py - 16, 32, 32)
            self.hit(hit_r, f"ac:{ac['callsign']}")

    def _draw_aircraft_blip(self, p: QPainter, x: float, y: float, ac: dict, is_sel: bool, now: float) -> None:
        hdg_rad = math.radians(ac["hdg"])
        col = HOT if is_sel else OK

        # Directional Aircraft Icon (Stylized Triangle)
        tip_len = 10.0
        wing_w = 6.0
        tail_len = 5.0

        p1 = QPointF(x + math.sin(hdg_rad) * tip_len, y - math.cos(hdg_rad) * tip_len)
        p2 = QPointF(x - math.sin(hdg_rad) * tail_len + math.cos(hdg_rad) * wing_w,
                     y + math.cos(hdg_rad) * tail_len + math.sin(hdg_rad) * wing_w)
        p3 = QPointF(x - math.sin(hdg_rad) * tail_len - math.cos(hdg_rad) * wing_w,
                     y + math.cos(hdg_rad) * tail_len - math.sin(hdg_rad) * wing_w)

        p.setPen(QPen(_q(col, 255), 1.5))
        p.setBrush(_q(col, 180 if is_sel else 100))
        poly = QPolygonF([p1, p2, p3])
        p.drawPolygon(poly)

        # Selected Target Reticle
        if is_sel:
            p.setPen(QPen(_q(self.acc, 200), 1.5, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(x, y), 18, 18)
            # Reticle corners
            p.setPen(QPen(_q(self.acc, 240), 2))
            p.drawLine(QPointF(x - 22, y), QPointF(x - 14, y))
            p.drawLine(QPointF(x + 14, y), QPointF(x + 22, y))
            p.drawLine(QPointF(x, y - 22), QPointF(x, y - 14))
            p.drawLine(QPointF(x, y + 14), QPointF(x, y + 22))

        # Callsign + Altitude Tag
        tag = f"{ac['callsign']} {ac['alt'] // 100}FL"
        self.text(p, x + 12, y - 6, tag, self.font("mono", 11), col if is_sel else TEXT)

    # ── 2. Top Sector Cards ──────────────────────────────────────────────────
    def _draw_status_cards(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        cw = (w - 30) / 4.0
        ch = 190.0

        aircraft = data.get("aircraft", [])
        total = len(aircraft)
        avg_spd = int(sum(ac["spd"] for ac in aircraft) / max(1, total))
        avg_alt = int(sum(ac["alt"] for ac in aircraft) / max(1, total))
        climbing = sum(1 for ac in aircraft if ac.get("vs", 0) > 0)

        cards = [
            ("AIR TRAFFIC", f"{total}", "ACTIVE TARGETS", OK),
            ("AVG AIRSPEED", f"{avg_spd}", "KNOTS (GS)", self.acc),
            ("AVG ALTITUDE", f"{avg_alt:,}", "FEET (MSL)", self.acc),
            ("CLIMB / DESCENT", f"{climbing} ↑", f"{total - climbing} ↓ FLIGHTS", WARN),
        ]

        for i, (head, val, sub, col) in enumerate(cards):
            cx = x + i * (cw + 10)
            r = QRectF(cx, y, cw, ch)
            self.panel(p, r, 0.12)
            self.text(p, cx + 16, y + 22, head, self.font("display", 13), DIM)
            self.text(p, cx + 16, y + 90, val, self.font("display", 38), col)
            self.text(p, cx + 16, y + 148, sub, self.font("mono", 12), TEXT)

    # ── 3. Selected Flight Detail Panel ──────────────────────────────────────
    def _draw_flight_card(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        h = 230.0
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.14, active=True)

        selected_cs = data.get("selected")
        aircraft = data.get("aircraft", [])
        ac = next((a for a in aircraft if a["callsign"] == selected_cs), None)
        if not ac and aircraft:
            ac = aircraft[0]

        if not ac:
            self.text(p, x + 24, y + 30, "NO FLIGHT SELECTED", self.font("display", 16), DIM)
            return

        self.text(p, x + 24, y + 26, f"TARGET TELEMETRY: {ac['callsign']}", self.font("display", 18), self.acc)
        self.text(p, x + w - 24, y + 26, f"SQUAWK: {ac.get('sqk', '1200')}", self.font("mono", 14), OK, align="r")

        # Telemetry metrics grid (2 rows x 3 cols)
        col_w = (w - 48) / 3.0
        metrics = [
            ("ORIGIN / NATION", ac.get("country", "Unknown")),
            ("AIRCRAFT TYPE", ac.get("type", "COMM")),
            ("BARO ALTITUDE", f"{ac['alt']:,} FT"),
            ("GROUND SPEED", f"{ac['spd']} KTS"),
            ("TRUE HEADING", f"{ac['hdg']}°"),
            ("VERTICAL SPEED", f"{ac['vs']:+d} FPM"),
        ]

        for idx, (lbl, val) in enumerate(metrics):
            rx = x + 24 + (idx % 3) * col_w
            ry = y + 70 + (idx // 3) * 72
            self.text(p, rx, ry, lbl, self.font("mono", 12), DIM)
            self.text(p, rx, ry + 26, val, self.font("display", 20), TEXT)

    # ── 4. Airspace Flight Table ─────────────────────────────────────────────
    def _draw_flight_table(self, p: QPainter, x: float, y: float, w: float, h: float, data: dict) -> None:
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.10)

        self.text(p, x + 24, y + 20, "ACTIVE FLIGHT ROSTER (CLICK TO LOCK TARGET):", self.font("display", 14), DIM)

        # Table Headers
        cols = [("CALLSIGN", 24), ("COUNTRY", 150), ("ALT (FT)", 380), ("SPEED", 490), ("HDG", 580), ("DIST", 650)]
        for label, ox in cols:
            self.text(p, x + ox, y + 48, label, self.font("mono", 11), DIM)

        aircraft = data.get("aircraft", [])
        selected_cs = data.get("selected")
        for idx, ac in enumerate(aircraft[:6]):
            row_y = y + 75 + idx * 32
            row_r = QRectF(x + 12, row_y - 4, w - 24, 28)
            is_sel = (ac["callsign"] == selected_cs)
            over = self.hit(row_r, f"ac:{ac['callsign']}")

            if is_sel or over:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_q(self.acc, 50 if is_sel else 25))
                p.drawRect(row_r)

            col = self.acc if is_sel else TEXT
            self.text(p, x + 24, row_y, f"▸ {ac['callsign']}", self.font("mono", 14), col)
            self.text(p, x + 150, row_y, ac.get("country", "")[:20], self.font("mono", 13), DIM)
            self.text(p, x + 380, row_y, f"{ac['alt']:,}", self.font("mono", 14), col)
            self.text(p, x + 490, row_y, f"{ac['spd']} kts", self.font("mono", 13), TEXT)
            self.text(p, x + 580, row_y, f"{ac['hdg']}°", self.font("mono", 13), TEXT)
            self.text(p, x + 650, row_y, f"{ac['dist']} km", self.font("mono", 13), OK)


def show_air_traffic(player) -> bool:
    """Open the dedicated Air Traffic & ADS-B Radar Board on the HUD."""
    return bool(lb._gui(lambda: lb._open(player, "air_traffic", AirTrafficBoard)))

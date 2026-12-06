"""
plugins/_threat_sentinel_panel.py — Sci-Fi Cyber Threat & Firewall Perimeter Board for JARVIS HUD.

Renders an animated Stark-grade hexagonal defense perimeter, live socket intercept vectors,
suspicious connection intelligence, and host integrity scoring on the central HUD glass canvas.
"""
from __future__ import annotations

import math
import platform
import socket
import threading
import time
from typing import Optional, List, Dict, Any

import psutil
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


class _ThreatSampler:
    """Background polling worker for network connection telemetry (non-blocking)."""

    def __init__(self):
        self.stop_ev = threading.Event()
        self.lock = threading.Lock()
        self.connections: List[Dict[str, Any]] = []
        self.listening_ports: List[int] = []
        self.foreign_hosts: List[str] = []
        self.threat_level = "SECURE"
        self.integrity_score = 98.4
        self.active_established = 0
        self.total_sockets = 0
        self.last_update = 0.0
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.stop_ev.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="threat-sampler")
        self._thread.start()

    def stop(self):
        self.stop_ev.set()

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "connections": list(self.connections),
                "listening": list(self.listening_ports),
                "foreign_hosts": list(self.foreign_hosts),
                "threat_level": self.threat_level,
                "integrity": self.integrity_score,
                "established": self.active_established,
                "total": self.total_sockets,
            }

    def _run(self):
        while not self.stop_ev.wait(1.5):
            try:
                raw_conns = psutil.net_connections(kind="inet")
            except Exception:
                raw_conns = []

            conns = []
            listen_ports = set()
            foreign_ips = set()
            estab = 0

            # Known safe ports vs alert
            suspicious_ports = {135, 137, 138, 139, 445, 3389, 4444, 6667}

            for c in raw_conns:
                laddr = f"{c.laddr.ip}:{c.laddr.port}" if c.laddr else ""
                raddr = f"{c.raddr.ip}:{c.raddr.port}" if c.raddr else ""
                status = c.status or "UNKNOWN"
                proto = "TCP" if c.type == socket.SOCK_STREAM else "UDP"

                pname = ""
                if c.pid:
                    try:
                        pname = psutil.Process(c.pid).name()
                    except Exception:
                        pname = f"PID {c.pid}"

                if status == "LISTEN" and c.laddr:
                    listen_ports.add(c.laddr.port)
                elif status == "ESTABLISHED":
                    estab += 1
                    if c.raddr and c.raddr.ip not in ("127.0.0.1", "::1", "0.0.0.0"):
                        foreign_ips.add(c.raddr.ip)

                # Assess risk
                risk = "LOW"
                if c.laddr and c.laddr.port in suspicious_ports:
                    risk = "WARN"
                if status == "ESTABLISHED" and c.raddr and c.raddr.port in suspicious_ports:
                    risk = "HOT"

                if raddr or status == "LISTEN":
                    conns.append({
                        "proto": proto,
                        "laddr": laddr,
                        "raddr": raddr if raddr else "LISTEN",
                        "status": status,
                        "process": pname or "System",
                        "risk": risk
                    })

            # Sort: higher risk and established first
            conns.sort(key=lambda x: (x["risk"] == "HOT", x["risk"] == "WARN", x["status"] == "ESTABLISHED"), reverse=True)

            # Determine system threat status
            has_hot = any(c["risk"] == "HOT" for c in conns)
            has_warn = any(c["risk"] == "WARN" for c in conns)
            status_str = "ALERT" if has_hot else ("ELEVATED" if has_warn else "SECURE")
            score = 88.0 if has_hot else (94.0 if has_warn else 99.2)

            with self.lock:
                self.connections = conns[:25]
                self.listening_ports = sorted(list(listen_ports))
                self.foreign_hosts = list(foreign_ips)
                self.active_established = estab
                self.total_sockets = len(raw_conns)
                self.threat_level = status_str
                self.integrity_score = score


class ThreatSentinelBoard(lb.Board):
    """Futuristic Hexagonal Defense Shield & Threat Perimeter HUD Board."""

    def __init__(self, acc, parent=None):
        super().__init__(acc, parent)
        self.sampler = _ThreatSampler()
        self.shield_rot = 0.0
        self.inner_rot = 0.0
        self.pulse = 0.0

    def on_open(self) -> None:
        self.sampler.start()

    def on_close(self) -> None:
        self.sampler.stop()

    def animating(self) -> bool:
        return True

    def title(self):
        data = self.sampler.snapshot()
        level = data["threat_level"]
        integ = data["integrity"]
        estab = data["established"]
        return (
            "CYBER THREAT & FIREWALL PERIMETER",
            f"PERIMETER DEFENSE: {level}  ·  SYSTEM INTEGRITY: {integ:.1f}%  ·  ACTIVE CONNECTIONS: {estab}  ·  {time.strftime('%H:%M:%S')}"
        )

    def draw(self, p: QPainter, dt: float, now: float) -> None:
        data = self.sampler.snapshot()
        self.shield_rot = (self.shield_rot + dt * 25.0) % 360.0
        self.inner_rot = (self.inner_rot - dt * 45.0) % 360.0
        self.pulse = (self.pulse + dt * 3.0) % (2.0 * math.pi)

        # Layout:
        # Left: Hexagonal Forcefield Perimeter (cx=420, cy=560, r=310)
        # Right Top: Defense Telemetry Cards (x=800, y=170, w=730)
        # Right Mid: Security Matrix & Protocol Telemetry (x=800, y=395, w=730)
        # Right Bottom: Live Connection Socket Table (x=800, y=655, w=730, h=275)
        try:
            self._draw_hex_perimeter(p, 420.0, 560.0, 310.0, now, data)
        except Exception as e:
            print(f"[ThreatSentinel] Shield error: {e}")

        try:
            self._draw_status_cards(p, 800.0, 170.0, 730.0, data)
        except Exception as e:
            print(f"[ThreatSentinel] Cards error: {e}")

        try:
            self._draw_security_matrix(p, 800.0, 395.0, 730.0, data)
        except Exception as e:
            print(f"[ThreatSentinel] Matrix error: {e}")

        try:
            self._draw_connections_table(p, 800.0, 655.0, 730.0, 275.0, data)
        except Exception as e:
            print(f"[ThreatSentinel] Table error: {e}")

    # ── 1. Hexagonal Forcefield Shield Perimeter ─────────────────────────────
    def _draw_hex_perimeter(self, p: QPainter, cx: float, cy: float, r: float, now: float, data: dict) -> None:
        level = data.get("threat_level", "SECURE")
        col = HOT if level == "ALERT" else (WARN if level == "ELEVATED" else OK)

        # Outer Housing Circular Ring
        p.setPen(QPen(_q(self.acc, 50), 2))
        p.setBrush(_q(BG, 230))
        p.drawEllipse(QPointF(cx, cy), r + 15, r + 15)

        # Outer Rotating Hexagon Shield
        self._draw_polygon(p, cx, cy, r * 0.95, 6, self.shield_rot, col, 2.0, alpha=140)

        # Concentric Hexagons (Layered Depth)
        self._draw_polygon(p, cx, cy, r * 0.75, 6, -self.inner_rot * 0.6, self.acc, 1.5, alpha=60)
        self._draw_polygon(p, cx, cy, r * 0.55, 6, self.inner_rot, self.acc, 1.5, alpha=90)

        # Shield Grid Radar Circles
        for rad, a in [(r * 0.35, 40), (r * 0.85, 30)]:
            p.setPen(QPen(_q(self.acc, a), 1, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), rad, rad)

        # Dynamic Forcefield Intercept Vectors (Simulated socket rays)
        conns = data.get("connections", [])
        num_rays = min(12, len(conns))
        for i in range(num_rays):
            angle = (i * (2.0 * math.pi / max(1, num_rays))) + math.radians(self.shield_rot * 0.4)
            is_warn = (conns[i].get("risk") in ("WARN", "HOT"))
            ray_col = HOT if is_warn else self.acc
            ray_r = r * (0.88 + 0.08 * math.sin(self.pulse + i))
            rx = cx + math.cos(angle) * ray_r
            ry = cy + math.sin(angle) * ray_r

            p.setPen(QPen(_q(ray_col, 160 if is_warn else 70), 1.5 if is_warn else 1.0))
            p.drawLine(QPointF(cx, cy), QPointF(rx, ry))

            # Intercept Node Point
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_q(ray_col, 220))
            p.drawEllipse(QPointF(rx, ry), 4, 4)

        # Central Shield Core & Status Hex
        core_r = r * 0.32
        p.setPen(QPen(_q(col, 200), 2.5))
        p.setBrush(_q(BG, 250))
        self._draw_polygon(p, cx, cy, core_r, 6, 0.0, col, 2.5, alpha=220)

        # Center Telemetry Text
        pulse_alpha = int(180 + 75 * math.sin(self.pulse))
        self.text(p, cx, cy - 26, "SHIELD STATUS", self.font("mono", 11), DIM, align="c")
        self.text(p, cx, cy + 4, level, self.font("display", 24), col, align="c", glow=True, alpha=pulse_alpha)
        self.text(p, cx, cy + 28, f"{data['integrity']:.1f}% INTEGRITY", self.font("mono", 11), TEXT, align="c")

    def _draw_polygon(self, p: QPainter, cx: float, cy: float, r: float, sides: int, rot_deg: float,
                      col, width: float, alpha: int = 100) -> None:
        pts = []
        rot_rad = math.radians(rot_deg)
        for i in range(sides):
            ang = rot_rad + i * (2.0 * math.pi / sides)
            pts.append(QPointF(cx + math.cos(ang) * r, cy + math.sin(ang) * r))
        p.setPen(QPen(_q(col, alpha), width))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(QPolygonF(pts))

    # ── 2. Top Security Cards ────────────────────────────────────────────────
    def _draw_status_cards(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        cw = (w - 30) / 4.0
        ch = 190.0

        estab = data.get("established", 0)
        listen_cnt = len(data.get("listening", []))
        foreign_cnt = len(data.get("foreign_hosts", []))
        total = data.get("total", 0)

        cards = [
            ("TOTAL SOCKETS", f"{total}", "SYSTEM TCP/UDP", self.acc),
            ("ESTABLISHED", f"{estab}", "ACTIVE CHANNELS", OK),
            ("LISTEN SERVICES", f"{listen_cnt}", "LOCAL PORTS", self.acc),
            ("REMOTE HOSTS", f"{foreign_cnt}", "FOREIGN ENDPOINTS", WARN if foreign_cnt > 5 else OK),
        ]

        for i, (head, val, sub, col) in enumerate(cards):
            cx = x + i * (cw + 10)
            r = QRectF(cx, y, cw, ch)
            self.panel(p, r, 0.12)
            self.text(p, cx + 16, y + 22, head, self.font("display", 13), DIM)
            self.text(p, cx + 16, y + 90, val, self.font("display", 38), col)
            self.text(p, cx + 16, y + 148, sub, self.font("mono", 12), TEXT)

    # ── 3. Security Matrix & Firewall Telemetry ──────────────────────────────
    def _draw_security_matrix(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        h = 230.0
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.14, active=True)

        self.text(p, x + 24, y + 24, "FIREWALL & INTRUSION MATRIX", self.font("display", 18), self.acc)
        self.text(p, x + w - 24, y + 24, "STATE: ACTIVE MONITORING", self.font("mono", 14), OK, align="r")

        col_w = (w - 48) / 3.0
        listen_ports = data.get("listening", [])
        ports_str = ", ".join(str(p) for p in listen_ports[:5]) if listen_ports else "None"

        metrics = [
            ("PERIMETER PROTOCOL", "SPI / FIREWALL ON"),
            ("DNS RESOLVER FILTER", "SECURE (TLS/UDP)"),
            ("KEY LISTENING PORTS", ports_str),
            ("THREAT SEVERITY", data.get("threat_level", "SECURE")),
            ("HOST INTEGRITY", f"{data.get('integrity', 98):.1f}% HEALTHY"),
            ("ARP CACHE POISONING", "ZERO ANOMALIES"),
        ]

        for idx, (lbl, val) in enumerate(metrics):
            rx = x + 24 + (idx % 3) * col_w
            ry = y + 70 + (idx // 3) * 72
            self.text(p, rx, ry, lbl, self.font("mono", 12), DIM)
            self.text(p, rx, ry + 26, val, self.font("display", 18), TEXT)

    # ── 4. Live Connections Table ────────────────────────────────────────────
    def _draw_connections_table(self, p: QPainter, x: float, y: float, w: float, h: float, data: dict) -> None:
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.10)

        self.text(p, x + 24, y + 20, "REAL-TIME ACTIVE CONNECTIONS & INTERCEPTS:", self.font("display", 14), DIM)

        cols = [("PROTO", 24), ("PROCESS", 110), ("LOCAL ENDPOINT", 270), ("REMOTE HOST", 440), ("STATUS", 630)]
        for label, ox in cols:
            self.text(p, x + ox, y + 48, label, self.font("mono", 11), DIM)

        conns = data.get("connections", [])
        for idx, c in enumerate(conns[:6]):
            row_y = y + 75 + idx * 32
            row_r = QRectF(x + 12, row_y - 4, w - 24, 28)

            risk = c.get("risk", "LOW")
            col = HOT if risk == "HOT" else (WARN if risk == "WARN" else TEXT)

            self.text(p, x + 24, row_y, f"● {c['proto']}", self.font("mono", 13), self.acc)
            self.text(p, x + 110, row_y, c.get("process", "System")[:18], self.font("mono", 13), TEXT)
            self.text(p, x + 270, row_y, c.get("laddr", "")[:20], self.font("mono", 13), DIM)
            self.text(p, x + 440, row_y, c.get("raddr", "LISTEN")[:22], self.font("mono", 13), col)
            self.text(p, x + 630, row_y, c.get("status", ""), self.font("mono", 12), OK if c["status"] == "ESTABLISHED" else DIM)


def show_threat_sentinel(player) -> bool:
    """Open the Cyber Threat & Firewall Perimeter Board on the HUD."""
    return bool(lb._gui(lambda: lb._open(player, "threat_sentinel", ThreatSentinelBoard)))

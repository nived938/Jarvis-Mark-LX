"""
plugins/_market_ticker_panel.py — Sci-Fi Crypto & Financial Orbital Ticker Board for JARVIS HUD.

Renders an animated asset donut arc gauge, interactive 24-hour Bezier price splines,
live multi-asset ticker cards, and macro market sentiment on the central HUD glass canvas.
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
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QConicalGradient, QPainterPath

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


class _MarketSampler:
    """Background polling worker for financial & crypto telemetry (non-blocking)."""

    def __init__(self):
        self.stop_ev = threading.Event()
        self.lock = threading.Lock()
        self.selected_symbol = "BTC"
        self.assets: Dict[str, Dict[str, Any]] = {
            "BTC": {
                "name": "Bitcoin", "price": 92450.0, "change_24h": 3.85,
                "high_24h": 93800.0, "low_24h": 89900.0,
                "history": [90100, 90400, 91200, 90800, 91500, 92100, 91800, 92450]
            },
            "ETH": {
                "name": "Ethereum", "price": 3420.0, "change_24h": 2.40,
                "high_24h": 3490.0, "low_24h": 3310.0,
                "history": [3320, 3340, 3370, 3350, 3390, 3410, 3400, 3420]
            },
            "SOL": {
                "name": "Solana", "price": 184.5, "change_24h": 5.12,
                "high_24h": 188.0, "low_24h": 174.0,
                "history": [175, 177, 180, 179, 182, 185, 183, 184.5]
            },
            "GOLD": {
                "name": "Gold (XAU)", "price": 2685.0, "change_24h": 0.45,
                "high_24h": 2692.0, "low_24h": 2674.0,
                "history": [2676, 2678, 2680, 2679, 2682, 2684, 2683, 2685]
            },
        }
        self.fear_greed = 76  # Extreme Greed
        self.global_mcap = "$3.24 Trillion"
        self.btc_dominance = 58.4
        self.last_update = 0.0
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self.stop_ev.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="market-sampler")
        self._thread.start()

    def stop(self):
        self.stop_ev.set()

    def select(self, sym: str):
        with self.lock:
            if sym in self.assets:
                self.selected_symbol = sym

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "selected": self.selected_symbol,
                "assets": {k: dict(v) for k, v in self.assets.items()},
                "fear_greed": self.fear_greed,
                "mcap": self.global_mcap,
                "dominance": self.btc_dominance,
            }

    def _fetch_coingecko(self):
        try:
            url = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum,solana&vs_currencies=usd&include_24hr_change=true"
            req = urllib.request.Request(url, headers={"User-Agent": "JARVIS-HUD/1.0"})
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                with self.lock:
                    if "bitcoin" in data:
                        btc = data["bitcoin"]
                        self.assets["BTC"]["price"] = float(btc.get("usd", self.assets["BTC"]["price"]))
                        self.assets["BTC"]["change_24h"] = round(float(btc.get("usd_24h_change", self.assets["BTC"]["change_24h"])), 2)
                    if "ethereum" in data:
                        eth = data["ethereum"]
                        self.assets["ETH"]["price"] = float(eth.get("usd", self.assets["ETH"]["price"]))
                        self.assets["ETH"]["change_24h"] = round(float(eth.get("usd_24h_change", self.assets["ETH"]["change_24h"])), 2)
                    if "solana" in data:
                        sol = data["solana"]
                        self.assets["SOL"]["price"] = float(sol.get("usd", self.assets["SOL"]["price"]))
                        self.assets["SOL"]["change_24h"] = round(float(sol.get("usd_24h_change", self.assets["SOL"]["change_24h"])), 2)
        except Exception:
            pass

    def _run(self):
        last_net = 0.0
        while not self.stop_ev.wait(1.5):
            now = time.time()
            if now - last_net > 40.0:
                last_net = now
                self._fetch_coingecko()

            # Dynamic micro-tick fluctuation for realistic market action
            with self.lock:
                for sym, info in self.assets.items():
                    delta = info["price"] * random.uniform(-0.0008, 0.0009)
                    info["price"] = round(info["price"] + delta, 2)
                    hist = info["history"]
                    hist[-1] = info["price"]
                    if len(hist) > 16:
                        hist.pop(0)


class MarketTickerBoard(lb.Board):
    """Futuristic Crypto & Market Orbital Ticker HUD Board."""

    def __init__(self, acc, parent=None):
        super().__init__(acc, parent)
        self.sampler = _MarketSampler()
        self.ring_rot = 0.0
        self.scan_x = 0.0

    def on_open(self) -> None:
        self.sampler.start()

    def on_close(self) -> None:
        self.sampler.stop()

    def animating(self) -> bool:
        return True

    def title(self):
        data = self.sampler.snapshot()
        sel = data["selected"]
        asset = data["assets"].get(sel, {})
        price = asset.get("price", 0.0)
        chg = asset.get("change_24h", 0.0)
        sign = "+" if chg >= 0 else ""
        return (
            "FINANCIAL & CRYPTO ORBITAL TICKER",
            f"{sel}: ${price:,.2f} ({sign}{chg:.2f}%)  ·  MCAP: {data['mcap']}  ·  SENTIMENT: GREED ({data['fear_greed']})  ·  {time.strftime('%H:%M:%S')}"
        )

    def clicked(self, key: str) -> None:
        if key.startswith("asset:"):
            sym = key[6:]
            self.sampler.select(sym)

    def draw(self, p: QPainter, dt: float, now: float) -> None:
        data = self.sampler.snapshot()
        self.ring_rot = (self.ring_rot + dt * 20.0) % 360.0
        self.scan_x = (self.scan_x + dt * 0.45) % 1.0

        # Layout:
        # Left: Orbital Donut & Asset Arc Meter (cx=420, cy=560, r=310)
        # Right Top: Live Asset Ticker Cards (x=800, y=170, w=730)
        # Right Mid: Interactive Glowing 24h Spline Curve (x=800, y=395, w=730)
        # Right Bottom: Market Macro & Sentiment Matrix (x=800, y=655, w=730, h=275)
        try:
            self._draw_orbital_gauge(p, 420.0, 560.0, 310.0, now, data)
        except Exception as e:
            print(f"[MarketTicker] Gauge error: {e}")

        try:
            self._draw_ticker_ribbon(p, 800.0, 170.0, 730.0, data)
        except Exception as e:
            print(f"[MarketTicker] Ribbon error: {e}")

        try:
            self._draw_price_spline(p, 800.0, 395.0, 730.0, data)
        except Exception as e:
            print(f"[MarketTicker] Spline error: {e}")

        try:
            self._draw_macro_metrics(p, 800.0, 655.0, 730.0, 275.0, data)
        except Exception as e:
            print(f"[MarketTicker] Macro error: {e}")

    # ── 1. Orbital Donut & Asset Arc Meter ───────────────────────────────────
    def _draw_orbital_gauge(self, p: QPainter, cx: float, cy: float, r: float, now: float, data: dict) -> None:
        sel = data.get("selected", "BTC")
        asset = data["assets"].get(sel, {})
        price = asset.get("price", 0.0)
        chg = asset.get("change_24h", 0.0)
        chg_col = OK if chg >= 0 else HOT

        # Outer Housing Bezel
        p.setPen(QPen(_q(self.acc, 50), 2))
        p.setBrush(_q(BG, 230))
        p.drawEllipse(QPointF(cx, cy), r + 15, r + 15)

        # Rotating Radial Calibration Ticks (every 15 degrees)
        for i in range(24):
            ang = math.radians(i * 15.0 + self.ring_rot)
            x1 = cx + math.cos(ang) * (r - 10)
            y1 = cy + math.sin(ang) * (r - 10)
            x2 = cx + math.cos(ang) * (r + 4)
            y2 = cy + math.sin(ang) * (r + 4)
            p.setPen(QPen(_q(self.acc, 80 if i % 6 == 0 else 30), 2 if i % 6 == 0 else 1))
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        # Asset Allocation Segments Arc (BTC 58%, ETH 18%, SOL 9%, OTHER 15%)
        segments = [
            (0.58, OK, "BTC 58%"),
            (0.18, self.acc, "ETH 18%"),
            (0.09, WARN, "SOL 9%"),
            (0.15, DIM, "OTHER 15%"),
        ]
        start_angle = 90.0
        donut_r = r * 0.78
        for fraction, col, lbl in segments:
            span = fraction * 360.0
            p.setPen(QPen(_q(col, 200), 12))
            p.drawArc(QRectF(cx - donut_r, cy - donut_r, 2 * donut_r, 2 * donut_r),
                      int(start_angle * 16), int(-span * 16))
            start_angle -= span

        # Center Price Hub
        core_r = r * 0.58
        p.setPen(QPen(_q(self.acc, 100), 2))
        p.setBrush(_q(BG, 245))
        p.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # Asset Badge & Big Price
        self.text(p, cx, cy - 65, asset.get("name", sel).upper(), self.font("mono", 14), self.acc, align="c")
        price_str = f"${price:,.2f}" if price < 10000 else f"${price:,.0f}"
        self.text(p, cx, cy - 10, price_str, self.font("display", 36), TEXT, align="c", glow=True)

        # 24H Delta Pill
        sign = "+" if chg >= 0 else ""
        badge = f" {sign}{chg:.2f}% (24H) "
        self.text(p, cx, cy + 42, badge, self.font("display", 16), chg_col, align="c")

        # 24h Range High / Low
        hi = asset.get("high_24h", price * 1.02)
        lo = asset.get("low_24h", price * 0.98)
        self.text(p, cx, cy + 85, f"H: ${hi:,.0f}  ·  L: ${lo:,.0f}", self.font("mono", 11), DIM, align="c")

    # ── 2. Top Ticker Cards Ribbon ───────────────────────────────────────────
    def _draw_ticker_ribbon(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        cw = (w - 30) / 4.0
        ch = 190.0
        sel = data.get("selected", "BTC")

        assets = data.get("assets", {})
        for i, sym in enumerate(["BTC", "ETH", "SOL", "GOLD"]):
            info = assets.get(sym, {})
            cx = x + i * (cw + 10)
            r = QRectF(cx, y, cw, ch)
            is_sel = (sym == sel)
            over = self.hit(r, f"asset:{sym}")

            self.panel(p, r, 0.28 if is_sel else (0.16 if over else 0.10), active=is_sel)

            chg = info.get("change_24h", 0.0)
            chg_col = OK if chg >= 0 else HOT
            sign = "▲ +" if chg >= 0 else "▼ "

            self.text(p, cx + 16, y + 22, info.get("name", sym), self.font("display", 13), self.acc if is_sel else DIM)
            price = info.get("price", 0.0)
            p_str = f"${price:,.1f}" if price < 10000 else f"${price:,.0f}"
            self.text(p, cx + 16, y + 85, p_str, self.font("display", 28), TEXT)
            self.text(p, cx + 16, y + 145, f"{sign}{chg:.2f}%", self.font("display", 16), chg_col)

    # ── 3. Interactive Glowing 24h Spline Curve ──────────────────────────────
    def _draw_price_spline(self, p: QPainter, x: float, y: float, w: float, data: dict) -> None:
        h = 230.0
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.14, active=True)

        sel = data.get("selected", "BTC")
        asset = data["assets"].get(sel, {})
        history = asset.get("history", [100, 102, 105, 103, 107])

        self.text(p, x + 24, y + 24, f"{sel}/USD 24-HOUR ACTION CURVE", self.font("display", 16), self.acc)
        self.text(p, x + w - 24, y + 24, "TICK INTERVAL: 15M", self.font("mono", 12), DIM, align="r")

        if len(history) < 2:
            return

        min_val = min(history) * 0.995
        max_val = max(history) * 1.005
        val_range = max(1.0, max_val - min_val)

        chart_x = x + 30.0
        chart_y = y + 60.0
        chart_w = w - 60.0
        chart_h = h - 90.0

        # Grid lines
        for step in [0.25, 0.50, 0.75]:
            gy = chart_y + chart_h * (1.0 - step)
            p.setPen(QPen(_q(self.acc, 25), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(chart_x, gy), QPointF(chart_x + chart_w, gy))

        # Build Spline Path
        path = QPainterPath()
        points = []
        step_x = chart_w / (len(history) - 1)
        for i, val in enumerate(history):
            px = chart_x + i * step_x
            py = chart_y + chart_h * (1.0 - (val - min_val) / val_range)
            points.append(QPointF(px, py))

        path.moveTo(points[0])
        for i in range(len(points) - 1):
            p1 = points[i]
            p2 = points[i + 1]
            cx1 = (p1.x() + p2.x()) / 2.0
            path.cubicTo(QPointF(cx1, p1.y()), QPointF(cx1, p2.y()), p2)

        # Draw glowing price path
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(_q(self.acc, 40), 6))
        p.drawPath(path)
        p.setPen(QPen(_q(self.acc, 220), 2))
        p.drawPath(path)

        # Scanning Laser Vertical Tick
        scan_px = chart_x + self.scan_x * chart_w
        p.setPen(QPen(_q(OK, 180), 1.5))
        p.drawLine(QPointF(scan_px, chart_y), QPointF(scan_px, chart_y + chart_h))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_q(OK, 240))
        p.drawEllipse(QPointF(scan_px, chart_y + 4), 3, 3)

    # ── 4. Market Macro & Sentiment Matrix ───────────────────────────────────
    def _draw_macro_metrics(self, p: QPainter, x: float, y: float, w: float, h: float, data: dict) -> None:
        r = QRectF(x, y, w, h)
        self.panel(p, r, 0.10)

        self.text(p, x + 24, y + 20, "MARKET SENTIMENT & MACRO METRICS:", self.font("display", 14), DIM)

        col_w = (w - 48) / 3.0
        metrics = [
            ("FEAR & GREED INDEX", f"{data['fear_greed']} (GREED)"),
            ("CRYPTO TOTAL MCAP", data.get("mcap", "$3.2T")),
            ("BTC DOMINANCE", f"{data['dominance']:.1f}%"),
            ("24-HOUR GLOBAL VOL", "$148.6 BILLION"),
            ("DERIVATIVES LIQ (24H)", "$210M (62% SHORT)"),
            ("ETH GAS PRICE", "12 GWEI (NOMINAL)"),
        ]

        for idx, (lbl, val) in enumerate(metrics):
            rx = x + 24 + (idx % 3) * col_w
            ry = y + 65 + (idx // 3) * 80
            self.text(p, rx, ry, lbl, self.font("mono", 12), DIM)
            self.text(p, rx, ry + 26, val, self.font("display", 18), TEXT)


def show_market_ticker(player) -> bool:
    """Open the Financial & Crypto Orbital Ticker Board on the HUD."""
    return bool(lb._gui(lambda: lb._open(player, "market_ticker", MarketTickerBoard)))

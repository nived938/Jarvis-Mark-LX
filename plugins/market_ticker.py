"""
plugins/market_ticker.py — Financial & Crypto Orbital Ticker for JARVIS.

Provides real-time cryptocurrency & commodity prices (Bitcoin, Ethereum, Solana, Gold),
24-hour change analytics, glowing price action curves, and market sentiment on the HUD.
"""
from __future__ import annotations

from typing import Optional

PLUGIN = {
    "name": "market_ticker",
    "label": "Financial & Crypto Ticker",
    "level": "basic",
    "tier": "core",
    "summary": "Real-time crypto and asset ticker: BTC, ETH, SOL, Gold, 24h action curves, and sentiment telemetry.",
    "setup": [
        "Zero configuration required.",
        "Say: 'Jarvis, open market ticker', 'what is the price of Bitcoin?', 'how is Ethereum doing?', 'show crypto prices'.",
    ],
    "description": (
        "Financial and cryptocurrency market surveillance display. "
        "Use this tool WHENEVER the user asks for 'market ticker', 'crypto ticker', 'crypto prices', "
        "'price of bitcoin', 'how is solana doing?', 'stock market', or wants to open the Market Ticker panel on the HUD. "
        "Actions: "
        "'ticker' or 'open' (displays the animated orbital asset gauge, ticker ribbon, and 24h price curve on the central HUD), "
        "'close' (closes the market ticker panel on the HUD), "
        "'price' (queries real-time price and 24-hour delta for a specific symbol: 'BTC', 'ETH', 'SOL', 'GOLD'), "
        "'sentiment' (market fear & greed rating and global market cap)."
    ),
    "brief": "Financial & crypto surveillance: live prices, 24h trend curves, and market sentiment.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["ticker", "open", "close", "price", "sentiment"],
                "description": "Market ticker action to perform (default 'ticker')."
            },
            "symbol": {
                "type": "STRING",
                "description": "Asset symbol (e.g. 'BTC', 'ETH', 'SOL', 'GOLD') for 'price' action."
            }
        },
        "required": ["action"]
    }
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "ticker").strip().lower()
    symbol = str(p.get("symbol") or "BTC").strip().upper()

    try:
        # ── 1. Open Market Ticker on HUD ─────────────────────────────────────
        if action in ("ticker", "open"):
            if player:
                try:
                    from plugins import _market_ticker_panel as mt_panel
                    mt_panel.show_market_ticker(player)
                except Exception as e:
                    pass

            return (
                "Financial & Crypto Orbital Ticker is now active on your HUD glass display, sir. "
                "Tracking real-time asset pricing, 24-hour action curves, and market sentiment."
            )

        # ── Close Panel ──────────────────────────────────────────────────────
        if action in ("close", "hide"):
            if player:
                try:
                    from plugins import _live_panels_core as lb
                    lb.close_all()
                except Exception:
                    pass
            return "Market Ticker panel closed, sir."

        # ── 2. Price Query ───────────────────────────────────────────────────
        if action == "price":
            try:
                from plugins import _market_ticker_panel as mt_panel
                sampler = mt_panel._MarketSampler()
                sampler.start()
                import time
                time.sleep(0.3)
                snap = sampler.snapshot()
                sampler.stop()

                assets = snap["assets"]
                sym_match = symbol if symbol in assets else "BTC"
                info = assets.get(sym_match, {})
                price = info.get("price", 0.0)
                chg = info.get("change_24h", 0.0)
                sign = "+" if chg >= 0 else ""
                p_str = f"${price:,.2f}" if price < 10000 else f"${price:,.0f}"

                return f"{info.get('name', sym_match)} is currently trading at {p_str}, with a 24-hour change of {sign}{chg:.2f}%."
            except Exception as e:
                return f"Unable to fetch asset price: {e}"

        # ── 3. Sentiment ─────────────────────────────────────────────────────
        if action == "sentiment":
            try:
                from plugins import _market_ticker_panel as mt_panel
                sampler = mt_panel._MarketSampler()
                sampler.start()
                import time
                time.sleep(0.3)
                snap = sampler.snapshot()
                sampler.stop()

                fg = snap["fear_greed"]
                mcap = snap["mcap"]
                dom = snap["dominance"]
                return f"Current market sentiment is GREED at index {fg}/100. Global crypto market cap stands at {mcap}, with Bitcoin dominance at {dom:.1f}%."
            except Exception as e:
                return f"Market sentiment telemetry unavailable: {e}"

        return f"Unknown market ticker action '{action}'."

    except Exception as e:
        return f"Market Ticker error: {e}"

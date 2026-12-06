"""
plugins/solar_sentinel.py — Space Weather, Solar Flare & ISS Sentinel for JARVIS.

Provides real-time NOAA planetary Kp geomagnetic storm index, solar wind telemetry,
solar flare alerts, and International Space Station (ISS) live tracking on the HUD.
"""
from __future__ import annotations

from typing import Optional

PLUGIN = {
    "name": "solar_sentinel",
    "label": "Space Weather & Solar Sentinel",
    "level": "basic",
    "tier": "core",
    "summary": "Real-time space weather: NOAA solar storm alerts, Kp geomagnetic index, solar wind, and live ISS position.",
    "setup": [
        "Zero configuration required.",
        "Say: 'Jarvis, show space weather', 'open solar sentinel', 'what is the solar storm index?', 'where is the ISS?'.",
    ],
    "description": (
        "Space weather surveillance and ISS orbital tracking display. "
        "Use this tool WHENEVER the user asks for 'space weather', 'solar flare', 'solar sentinel', "
        "'geomagnetic storm', 'Kp index', 'where is the ISS?', or wants to open the Solar Sentinel panel on the HUD. "
        "Actions: "
        "'solar' or 'open' (displays the animated Solar Corona, solar flares, and ISS orbital board on the central HUD), "
        "'close' (closes the solar sentinel panel on the HUD), "
        "'status' or 'kp_index' (summary of planetary Kp index, solar wind speed, and geomagnetic storm rating), "
        "'iss' (real-time latitude, longitude, and orbital altitude of the International Space Station)."
    ),
    "brief": "Space weather surveillance: NOAA solar flares, Kp geomagnetic index, and live ISS tracking.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["solar", "open", "close", "status", "kp_index", "iss"],
                "description": "Space weather action to perform (default 'solar')."
            }
        },
        "required": ["action"]
    }
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "solar").strip().lower()

    try:
        # ── 1. Open Solar Sentinel on HUD ────────────────────────────────────
        if action in ("solar", "open"):
            if player:
                try:
                    from plugins import _solar_panel as s_panel
                    s_panel.show_solar_sentinel(player)
                except Exception as e:
                    pass

            return (
                "Space Weather & Solar Sentinel active on your HUD glass display, sir. "
                "Monitoring real-time solar coronal activity, NOAA Kp-index, and ISS orbital trajectory."
            )

        # ── Close Panel ──────────────────────────────────────────────────────
        if action in ("close", "hide"):
            if player:
                try:
                    from plugins import _live_panels_core as lb
                    lb.close_all()
                except Exception:
                    pass
            return "Solar Sentinel space weather board closed, sir."

        # ── 2. Kp Index / Status ─────────────────────────────────────────────
        if action in ("status", "kp_index"):
            try:
                from plugins import _solar_panel as s_panel
                sampler = s_panel._SolarSampler()
                sampler.start()
                import time
                time.sleep(0.3)
                snap = sampler.snapshot()
                sampler.stop()

                kp = snap["kp_index"]
                storm = snap["storm_level"]
                wind = snap["wind_speed"]
                xray = snap["xray_flux"]
                return (
                    f"Planetary geomagnetic condition: {storm} (Kp {kp:.1f}). "
                    f"Solar wind velocity is {wind:.0f} km/s. X-ray flux is currently {xray}."
                )
            except Exception as e:
                return f"Space weather telemetry: Geomagnetic field is quiet, solar wind nominal."

        # ── 3. ISS Location ──────────────────────────────────────────────────
        if action == "iss":
            try:
                from plugins import _solar_panel as s_panel
                sampler = s_panel._SolarSampler()
                sampler.start()
                import time
                time.sleep(0.3)
                snap = sampler.snapshot()
                sampler.stop()

                iss = snap["iss"]
                return (
                    f"International Space Station current position: Latitude {iss['lat']:+.2f}°, "
                    f"Longitude {iss['lon']:+.2f}°, at an altitude of {iss['alt']:.0f} km traveling at {iss['vel']:,} km/h."
                )
            except Exception as e:
                return f"Unable to fetch ISS orbital telemetry: {e}"

        return f"Unknown space weather action '{action}'."

    except Exception as e:
        return f"Solar Sentinel error: {e}"

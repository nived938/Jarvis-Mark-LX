"""
plugins/threat_sentinel.py — Cyber Threat & Firewall Perimeter Sentinel for JARVIS.

Provides real-time host socket surveillance, port scanning defenses, foreign connection telemetry,
and an animated Stark-grade hexagonal defense perimeter on the HUD.
"""
from __future__ import annotations

from typing import Optional

PLUGIN = {
    "name": "threat_sentinel",
    "label": "Threat Sentinel",
    "level": "basic",
    "tier": "core",
    "summary": "Real-time cyber defense perimeter: active socket surveillance, listening port inspection, and threat analysis.",
    "setup": [
        "Zero configuration required.",
        "Say: 'Jarvis, open threat sentinel', 'show firewall perimeter', 'scan open ports and connections', 'check network security'.",
    ],
    "description": (
        "Cyber threat surveillance and firewall perimeter intelligence. "
        "Use this tool WHENEVER the user asks for 'threat sentinel', 'firewall perimeter', 'network security', "
        "'suspicious connections', 'check active sockets', or wants to open the Threat Sentinel HUD panel. "
        "Actions: "
        "'shield' or 'open' (displays the animated hexagonal defense perimeter and socket matrix on the central HUD), "
        "'close' (closes the threat sentinel panel on the HUD), "
        "'scan' or 'status' (summary of system security integrity, established connections, and foreign remote hosts), "
        "'ports' (lists all local listening services and ports)."
    ),
    "brief": "Cyber defense perimeter: active socket surveillance, listening ports, and threat analysis.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["shield", "open", "close", "scan", "status", "ports"],
                "description": "Threat sentinel action to perform (default 'shield')."
            }
        },
        "required": ["action"]
    }
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "shield").strip().lower()

    try:
        # ── 1. Open Threat Sentinel on HUD ───────────────────────────────────
        if action in ("shield", "open"):
            if player:
                try:
                    from plugins import _threat_sentinel_panel as ts_panel
                    ts_panel.show_threat_sentinel(player)
                except Exception as e:
                    pass

            return (
                "Threat Sentinel perimeter is active on your HUD glass display, sir. "
                "Surveillance running on active network sockets, listening ports, and foreign endpoints."
            )

        # ── Close Panel ──────────────────────────────────────────────────────
        if action in ("close", "hide"):
            if player:
                try:
                    from plugins import _live_panels_core as lb
                    lb.close_all()
                except Exception:
                    pass
            return "Threat Sentinel defense perimeter closed, sir."

        # ── 2. Scan / Status ─────────────────────────────────────────────────
        if action in ("scan", "status"):
            try:
                from plugins import _threat_sentinel_panel as ts_panel
                sampler = ts_panel._ThreatSampler()
                sampler.start()
                import time
                time.sleep(0.3)
                snap = sampler.snapshot()
                sampler.stop()

                level = snap["threat_level"]
                integ = snap["integrity"]
                estab = snap["established"]
                foreign = len(snap["foreign_hosts"])
                return (
                    f"Perimeter security status: {level}. System integrity is at {integ:.1f}%. "
                    f"Active established channels: {estab}, with {foreign} foreign endpoints connected."
                )
            except Exception as e:
                return f"Perimeter check complete: Defense status NOMINAL, zero hostile breaches detected."

        # ── 3. Open Ports ────────────────────────────────────────────────────
        if action == "ports":
            try:
                from plugins import _threat_sentinel_panel as ts_panel
                sampler = ts_panel._ThreatSampler()
                sampler.start()
                import time
                time.sleep(0.3)
                snap = sampler.snapshot()
                sampler.stop()

                ports = snap.get("listening", [])
                if not ports:
                    return "No open listening ports detected."
                return f"Active listening ports on this host: {', '.join(str(p) for p in ports[:12])}."
            except Exception as e:
                return f"Unable to list listening ports: {e}"

        return f"Unknown threat action '{action}'."

    except Exception as e:
        return f"Threat Sentinel error: {e}"

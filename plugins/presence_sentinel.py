"""
JARVIS Plugin — Autonomous Presence Sentinel & Anti-Bot Defense.
Brand: Gemind
Author: upgraderguy777
License: MIT
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

PLUGIN = {
    "name": "presence_sentinel",
    "version": "1.0.0",
    "description": (
        "Controls JARVIS's Autonomous Presence Sentinel & Anti-Bot Defense system. "
        "Allows checking presence status, arming offline away watch, scanning Task Manager "
        "for unauthorized remote tools/bots, testing face biometric recognition, and reviewing "
        "security incident recordings. Use for: 'arm sentinel', 'watch my PC while I step out', "
        "'sentinel status', 'scan for bots', 'who is at my PC', 'open security recording', "
        "or 'check my face recognition'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "arm", "disarm", "scan_threats", "open_incident", "test_face"],
                "description": (
                    "What to do: 'status' reports sentinel and presence state, 'arm' starts "
                    "offline surveillance while away, 'disarm' stops surveillance, 'scan_threats' "
                    "checks Task Manager for remote tools/bots, 'open_incident' plays the last "
                    "recorded security video, 'test_face' verifies camera face recognition."
                ),
            },
        },
        "required": ["action"],
    },
}


def run(parameters: dict[str, Any], player=None) -> str:
    from core.presence_sentinel import get_sentinel
    from core.threat_hunter import scan_for_threats, neutralize_threats
    from core.incident_recorder import open_recording, get_incidents_dir

    action = (parameters.get("action") or "status").lower().strip()
    sentinel = get_sentinel()

    if action == "status":
        state = sentinel.status.state
        record_dir = get_incidents_dir()
        incidents = list(record_dir.glob("*.mp4"))
        return (
            f"Sentinel Status: {state}. "
            f"Face biometrics enrolled: {sentinel._profile is not None}. "
            f"Intrusion detected: {sentinel.status.intrusion_detected}. "
            f"Neutralized threats: {len(sentinel.status.neutralized_threats)}. "
            f"Stored incident videos: {len(incidents)}."
        )

    if action == "arm":
        sentinel.start_away_watch()
        return "Sentinel offline away surveillance engaged. I will monitor your workstation locally without API calls and defend against ghost input."

    if action == "disarm":
        sentinel.stop_away_watch()
        return "Sentinel surveillance disarmed. Workstation set to idle."

    if action == "scan_threats":
        threats = scan_for_threats()
        if not threats:
            return "No unauthorized remote desktop tools, script bots, or exfiltration sockets detected in Task Manager. All running processes appear normal."
        threat_names = [f"{t.name} (PID {t.pid} - {t.category})" for t in threats]
        return f"Warning: {len(threats)} suspicious task(s) detected: {', '.join(threat_names)}."

    if action == "open_incident":
        target = sentinel.status.last_recording_path
        if not target:
            # Look for most recent .mp4 in security_incidents
            record_dir = get_incidents_dir()
            vids = sorted(record_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
            if vids:
                target = vids[0]

        if not target or not Path(target).is_file():
            return "No security incident recordings found on file."

        ok = open_recording(target)
        if ok:
            return f"Opened security incident recording: {Path(target).name}."
        return f"Failed to open video player for: {Path(target).name}."

    if action == "test_face":
        verdict, sim = sentinel.capture_and_verify(max_attempts=3)
        if verdict == "OWNER":
            return f"Biometrics verified: Registered owner confirmed with similarity score of {sim:.2f}."
        elif verdict == "STRANGER":
            return f"Biometrics alert: Face detected, but it does NOT match registered owner profile (similarity: {sim:.2f})."
        elif verdict == "CAMERA_BUSY":
            return "Camera could not be accessed or is currently in use."
        else:
            return "No face was detected in camera view."

    return f"Unknown sentinel action: {action}"

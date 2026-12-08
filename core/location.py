"""
core/location.py — Privacy-first location resolution for JARVIS.

Never continuously tracks location in the background. Only resolves location
when explicitly requested by a user action or configured permission, and always
tags the result with its precision level:
  - "precise"     : OS device location services (after explicit permission)
  - "approximate" : IP-based coarse city/region estimate
  - "manual"      : User-entered coordinates or place name
"""
from __future__ import annotations

import json
import platform
import re
import subprocess
import urllib.parse
from typing import Any, Callable, Optional

from memory.config_manager import get_plugin_config, save_plugin_config

PLUGIN_NS = "nearby_places"

PRECISION_PRECISE = "precise"
PRECISION_APPROXIMATE = "approximate"
PRECISION_MANUAL = "manual"

PERMISSION_ASK = "ask"
PERMISSION_GRANTED = "granted"
PERMISSION_DENIED = "denied"


def get_location_permission() -> str:
    cfg = get_plugin_config(PLUGIN_NS) or {}
    val = str(cfg.get("location_permission") or PERMISSION_ASK).strip().lower()
    return val if val in (PERMISSION_ASK, PERMISSION_GRANTED, PERMISSION_DENIED) else PERMISSION_ASK


def set_location_permission(state: str) -> str:
    norm = (state or PERMISSION_ASK).strip().lower()
    if norm not in (PERMISSION_ASK, PERMISSION_GRANTED, PERMISSION_DENIED):
        norm = PERMISSION_ASK
    save_plugin_config(PLUGIN_NS, {"location_permission": norm})
    return norm


def parse_coordinates(text: str) -> Optional[tuple[float, float]]:
    parts = re.findall(r"[+-]?\d+(?:[.,]\d+)?", text or "")
    if len(parts) == 4 and all(re.fullmatch(r"[+-]?\d+", p) for p in parts):
        parts = [f"{parts[0]}.{parts[1]}", f"{parts[2]}.{parts[3]}"]
    if len(parts) != 2:
        return None
    rest = re.sub(r"[+-]?\d+(?:[.,]\d+)?", "", text)
    if re.search(r"[^\s,;°NSEWnsew]", rest):
        return None
    try:
        lat, lon = (float(p.replace(",", ".")) for p in parts)
    except ValueError:
        return None
    if re.search(r"[Ss]", rest):
        lat = -abs(lat)
    if re.search(r"[Ww]", rest):
        lon = -abs(lon)
    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return lat, lon
    return None


def geocode_manual(query: str, timeout: float = 8.0) -> Optional[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return None
    coords = parse_coordinates(q)
    if coords:
        lat, lon = coords
        return {
            "lat": lat,
            "lon": lon,
            "label": f"{lat:.4f}, {lon:.4f}",
            "precision": PRECISION_MANUAL,
            "source": "manual_coordinates",
            "accuracy_m": None,
        }
    import requests
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": q, "format": "jsonv2", "limit": 1},
            headers={"User-Agent": "Jarvis-NearbyPlacesRadar/1.0"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        items = resp.json()
        if not items:
            return None
        first = items[0]
        return {
            "lat": float(first["lat"]),
            "lon": float(first["lon"]),
            "label": str(first.get("display_name") or q)[:90],
            "precision": PRECISION_MANUAL,
            "source": "manual_geocoded",
            "accuracy_m": None,
        }
    except Exception:
        return None


def device_location(timeout: float = 8.0) -> Optional[dict[str, Any]]:
    """Query OS precise location services (Windows WinRT Geolocator). Returns None if unavailable."""
    if platform.system() != "Windows":
        return None
    ps_script = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$null = [Windows.Devices.Geolocation.Geolocator,Windows.Devices.Geolocation,ContentType=WindowsRuntime]; "
        "$geo = New-Object Windows.Devices.Geolocation.Geolocator; "
        "$geo.DesiredAccuracyInMeters = 50; "
        "$op = $geo.GetGeopositionAsync(); "
        "$t0 = Get-Date; "
        "while ($op.Status -eq 'Started' -and ((Get-Date) - $t0).TotalSeconds -lt 7) { Start-Sleep -Milliseconds 100 }; "
        "if ($op.Status -eq 'Completed') { "
        "  $p = $op.GetResults().Coordinate; "
        "  @{lat=$p.Point.Position.Latitude; lon=$p.Point.Position.Longitude; acc=$p.Accuracy} | ConvertTo-Json -Compress "
        "}"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        raw = (res.stdout or "").strip()
        if res.returncode != 0 or not raw.startswith("{"):
            return None
        data = json.loads(raw)
        lat = float(data["lat"])
        lon = float(data["lon"])
        acc = float(data["acc"]) if data.get("acc") is not None else None
        return {
            "lat": lat,
            "lon": lon,
            "label": f"{lat:.4f}, {lon:.4f}",
            "precision": PRECISION_PRECISE,
            "source": "windows_geolocator",
            "accuracy_m": acc,
        }
    except Exception:
        return None


def ip_location(timeout: float = 5.0) -> Optional[dict[str, Any]]:
    """Coarse IP-based fallback location, always marked precision='approximate'."""
    import requests
    for url in ("https://ipapi.co/json/", "http://ip-api.com/json/"):
        try:
            r = requests.get(url, headers={"User-Agent": "Jarvis-NearbyPlacesRadar/1.0"}, timeout=timeout)
            if r.status_code != 200:
                continue
            d = r.json()
            lat = d.get("latitude") if "latitude" in d else d.get("lat")
            lon = d.get("longitude") if "longitude" in d else d.get("lon")
            if lat is None or lon is None:
                continue
            city = str(d.get("city") or "").strip()
            country = str(d.get("country_name") or d.get("country") or "").strip()
            label = ", ".join(x for x in (city, country) if x) or f"{float(lat):.3f}, {float(lon):.3f}"
            return {
                "lat": float(lat),
                "lon": float(lon),
                "label": label,
                "precision": PRECISION_APPROXIMATE,
                "source": "ip_geolocation",
                "accuracy_m": 5000.0,
            }
        except Exception:
            continue
    return None


def resolve_user_location(
    manual_query: str = "",
    *,
    player: Any = None,
    allow_ip_fallback: bool = True,
    on_permission_granted: Optional[Callable[[], str]] = None,
) -> tuple[Optional[dict[str, Any]], str]:
    """Resolve user location respecting privacy permissions.

    Returns (location_dict_or_None, status_or_guidance_message).
    """
    # 1. Explicit manual location in this command
    if (manual_query or "").strip():
        loc = geocode_manual(manual_query)
        if loc:
            return loc, "ok"
        return None, f"Could not find location '{manual_query}'."

    cfg = get_plugin_config(PLUGIN_NS) or {}
    saved_manual = str(cfg.get("manual_location") or "").strip()
    if saved_manual:
        loc = geocode_manual(saved_manual)
        if loc:
            return loc, "ok"

    # 2. Precise device location (permission-gated)
    perm = get_location_permission()
    if perm == PERMISSION_GRANTED:
        dev = device_location()
        if dev:
            return dev, "ok"
    elif perm == PERMISSION_ASK and player is not None and on_permission_granted is not None:
        try:
            from core import confirm as confirm_gate
            def _approve() -> str:
                set_location_permission(PERMISSION_GRANTED)
                return on_permission_granted()
            msg = confirm_gate.request(
                key="nearby_places:location_permission",
                title="Allow Device Location",
                detail="Allow JARVIS to access your device's precise location for Nearby Places Radar?",
                run=_approve,
            )
            return None, msg
        except Exception:
            pass

    # 3. Saved Planet Watch / Aircraft Report location (manual)
    for ns in ("planet_watch", "aircraft_report"):
        other = str((get_plugin_config(ns) or {}).get("location") or "").strip()
        if other:
            loc = geocode_manual(other)
            if loc:
                return loc, "ok"

    # 4. Approximate IP geolocation (only when not denied)
    if perm != PERMISSION_DENIED and allow_ip_fallback:
        approx = ip_location()
        if approx:
            return approx, "ok"

    return None, (
        "Location is unavailable. Provide a city/address (e.g. 'near Kadıköy, Istanbul'), "
        "set a manual location in Plugin Settings, or grant device location permission."
    )

"""
Plugin — Home Assistant, Google Home, Alexa & Smart Light (Tuya) Control.

Connects to a Home Assistant Core server via its REST API (/api/states,
/api/services/<domain>/<service>, /api/conversation/process) to discover and
control lights, switches, fans, covers, locks, thermostats, scenes, sensors,
Google Home / Nest / Chromecast speakers, and Alexa / Echo devices.

Backward-compatible: if no Home Assistant URL/token is configured, it falls
back to direct Tuya / Smart Life bulb control via `tinytuya`.
"""
from __future__ import annotations

import colorsys
import re
import threading
import time
from typing import Any, Optional

from memory.config_manager import get_assistant_name, get_plugin_config, save_plugin_config

_NS = "home_assistant"
_REGIONS = ("eu", "us", "eu-w", "us-e", "in", "sg", "cn")

_DEFAULT_API_KEY    = "PUT_YOUR_TUYA_API_KEY_HERE"
_DEFAULT_API_SECRET = "PUT_YOUR_TUYA_API_SECRET_HERE"
_DEFAULT_REGION     = "eu"
_DEFAULT_DEVICE_ID  = "PUT_YOUR_TUYA_DEVICE_ID_HERE"

_COLORS: dict[str, tuple[int, int, int]] = {
    "red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255),
    "white": (255, 255, 255), "warm white": (255, 200, 120), "cool white": (200, 220, 255),
    "yellow": (255, 220, 0), "orange": (255, 100, 0), "pink": (255, 80, 150),
    "purple": (150, 0, 255), "cyan": (0, 220, 255), "teal": (0, 180, 160),
    "magenta": (255, 0, 200), "coral": (255, 80, 60), "lavender": (180, 130, 255),
    "gold": (255, 180, 0), "lime": (120, 255, 0), "indigo": (60, 0, 200),
    "space": (10, 10, 80), "ocean": (0, 80, 180), "forest": (20, 100, 30),
    "sunset": (255, 60, 20), "sunrise": (255, 160, 40), "midnight": (5, 5, 30),
    "fire": (255, 50, 0), "ice": (180, 230, 255), "rose": (255, 60, 100),
    "neon": (0, 255, 100), "galaxy": (40, 0, 120), "romantic": (180, 20, 60),
    "focus": (200, 220, 255), "relax": (255, 180, 80), "sleep": (30, 5, 5),
    "party": (255, 0, 200), "study": (210, 230, 255), "movie": (10, 10, 40),
    "morning": (255, 200, 80), "cozy": (255, 140, 40), "cyberpunk": (0, 255, 180),
    "candy": (255, 100, 180),
}
_ALIASES: dict[str, str] = {
    "crimson": "red", "scarlet": "red", "sky": "ice", "navy": "midnight",
    "dark blue": "midnight", "emerald": "forest", "mint": "neon", "turquoise": "teal",
    "violet": "purple", "lilac": "lavender", "amber": "gold", "peach": "coral",
    "fuchsia": "magenta", "warm": "warm white", "cool": "cool white",
    "night": "sleep", "day": "morning", "calm": "relax", "chill": "relax",
    "energetic": "neon", "love": "romantic", "nature": "forest", "happy": "yellow",
}

_HA_ACTIONS = [
    "on", "off", "toggle", "color", "brightness", "white", "status", "list",
    "temperature", "mode", "scene", "play", "pause", "stop", "next", "previous",
    "volume", "mute", "announce", "google_command", "assist", "lock", "unlock",
]

PLUGIN = {
    "level": "advanced",
    "label": "Home Assistant (Google Home / Alexa / Tuya)",
    "summary": "Controls your smart home via Home Assistant (lights, switches, climate, scenes, locks, Google Home, Alexa) or direct Tuya bulb.",
    "guarded": True,
    "setup": [
        "Option A (Full Smart Home — Google Home, Alexa, Lights, Climate, Scenes): In Home Assistant → Profile → Security, create a Long-Lived Access Token. Enter your Home Assistant URL (e.g. http://homeassistant.local:8123) and token below, then press CONNECT & TEST.",
        "Option B (Single Tuya / Smart Life Bulb): Leave Home Assistant blank and enter your Tuya Access ID, Secret, Region, and Device ID.",
    ],
    "name": "home_assistant",
    "description": (
        "Controls the user's smart home via Home Assistant (lights, switches, fans, covers, locks, "
        "thermostats, scenes, sensors, Google Home / Nest / Chromecast speakers, and Alexa / Echo devices) "
        "or a direct Tuya smart light. Use for turning devices on/off, setting light colors/brightness, "
        "adjusting thermostat temperature/mode, activating scenes, locking/unlocking doors, controlling "
        "media playback/volume on Google Home or Alexa, making TTS announcements ('announce'), sending "
        "commands to Google Assistant SDK ('google_command'), or querying Home Assistant Assist ('assist')."
    ),
    "brief": (
        "Smart home control (Home Assistant, Google Home, Alexa, Tuya): devices on/off, lights, "
        "thermostat, scenes, media playback/volume, TTS announcements, and Google Assistant commands."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "What to do: on, off, toggle, color, brightness, white, status, list, "
                    "temperature, mode, scene, play, pause, stop, next, previous, volume, mute, "
                    "announce, google_command, assist, lock, unlock."
                ),
                "enum": _HA_ACTIONS,
            },
            "target": {
                "type": "STRING",
                "description": "Device, room, scene, or speaker name (e.g. 'living room light', 'kitchen speaker', 'echo dot', 'bedroom AC')."
            },
            "domain": {
                "type": "STRING",
                "description": "Optional Home Assistant domain filter (light, switch, media_player, climate, scene, lock, fan, cover, sensor)."
            },
            "color": {
                "type": "STRING",
                "description": "Colour or mood name in English, e.g. 'red', 'blue', 'ocean', 'sunset', 'movie', 'focus'."
            },
            "brightness": {
                "type": "INTEGER",
                "description": "Brightness 1-100."
            },
            "warmth": {
                "type": "STRING",
                "description": "For 'white': 'warm', 'neutral', or 'cool'."
            },
            "temperature": {
                "type": "NUMBER",
                "description": "Target thermostat temperature for 'temperature'."
            },
            "mode": {
                "type": "STRING",
                "description": "HVAC mode for 'mode' (e.g. 'heat', 'cool', 'auto', 'off') or 'mute' true/false."
            },
            "volume": {
                "type": "INTEGER",
                "description": "Speaker volume 0-100 for 'volume'."
            },
            "message": {
                "type": "STRING",
                "description": "Text to speak for 'announce', or command text for 'google_command' / 'assist'."
            },
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": _NS,
    "title": "🏠  HOME ASSISTANT / GOOGLE HOME / ALEXA / TUYA",
    "fields": [
        {"key": "ha_url", "label": "Home Assistant URL", "type": "text",
         "placeholder": "http://homeassistant.local:8123  or  http://localhost:8123"},
        {"key": "ha_token", "label": "Home Assistant Long-Lived Access Token", "type": "password",
         "placeholder": "Home Assistant → Profile → Security → Create Token"},
        {"key": "tts_entity", "label": "Default TTS entity (optional, for Google Home announcements)", "type": "text",
         "placeholder": "e.g. tts.google_en_com  (blank = auto-detect)"},
        {"key": "api_key", "label": "Tuya Fallback — API Key (Access ID)", "type": "password",
         "placeholder": "Only if not using Home Assistant server"},
        {"key": "api_secret", "label": "Tuya Fallback — API Secret", "type": "password",
         "placeholder": "Only if not using Home Assistant server"},
        {"key": "region", "label": "Tuya Fallback — Data Center Region", "type": "choice",
         "options": list(_REGIONS), "default": "eu"},
        {"key": "device_id", "label": "Tuya Fallback — Device ID", "type": "text",
         "placeholder": "Only if not using Home Assistant server"},
    ],
    "action": {"label": "CONNECT & TEST", "run": lambda values: _test_connection(values or {})},
}


# ── colour helpers (pure — unit-testable) ────────────────────────────────────

def _resolve_color(query: str):
    q = (query or "").lower().strip()
    if q in _COLORS:
        return q, _COLORS[q]
    if q in _ALIASES:
        tgt = _ALIASES[q]
        return tgt, _COLORS[tgt]
    for name, rgb in _COLORS.items():
        if name in q or q in name:
            return name, rgb
    for alias, target in _ALIASES.items():
        if alias in q or q in alias:
            return target, _COLORS.get(target)
    return None, None


def _rgb_to_hsv_tuya(r: int, g: int, b: int, brightness: int | None = None) -> dict:
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    v_val = max(100, int(brightness * 10)) if brightness else max(100, int(v * 1000))
    return {"h": int(h * 360), "s": int(s * 1000), "v": v_val}


def _looks_unset(v: str) -> bool:
    u = (v or "").strip().upper()
    return (not u) or any(tok in u for tok in ("PUT", "YOUR", "HERE", "XXXX"))


# ── Home Assistant REST Client ───────────────────────────────────────────────

_HA_CACHE_LOCK = threading.Lock()
_HA_CACHE: dict[str, Any] = {"at": 0.0, "url": "", "states": []}
_HA_CACHE_TTL = 10.0


def _ha_cfg(values: Optional[dict] = None) -> dict[str, str]:
    cfg = get_plugin_config(_NS) or {}
    merged = {**cfg, **{k: v for k, v in (values or {}).items() if v is not None}}
    url = str(merged.get("ha_url") or "").strip().rstrip("/")
    token = str(merged.get("ha_token") or "").strip()
    tts_entity = str(merged.get("tts_entity") or "").strip()
    return {"ha_url": url, "ha_token": token, "tts_entity": tts_entity}


def _ha_enabled(cfg: Optional[dict[str, str]] = None) -> bool:
    c = cfg or _ha_cfg()
    return bool(c["ha_url"] and c["ha_token"] and not _looks_unset(c["ha_token"]))


def _ha_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _ha_request(method: str, base_url: str, token: str, path: str,
                payload: Optional[dict] = None, timeout: float = 8.0):
    import requests
    url = f"{base_url}{path}"
    resp = requests.request(
        method, url, headers=_ha_headers(token), json=payload, timeout=timeout
    )
    if resp.status_code == 401:
        raise RuntimeError("Home Assistant rejected the access token (401 Unauthorized).")
    if resp.status_code == 404:
        raise RuntimeError(f"Home Assistant endpoint or service not found: {path}")
    resp.raise_for_status()
    return resp.json() if resp.content else None


def _ha_states(base_url: str, token: str, force: bool = False) -> list[dict]:
    now = time.monotonic()
    with _HA_CACHE_LOCK:
        if (not force and _HA_CACHE["url"] == base_url
                and (now - _HA_CACHE["at"]) < _HA_CACHE_TTL and _HA_CACHE["states"]):
            return _HA_CACHE["states"]
    data = _ha_request("GET", base_url, token, "/api/states", timeout=8.0)
    states = data if isinstance(data, list) else []
    with _HA_CACHE_LOCK:
        _HA_CACHE["at"] = time.monotonic()
        _HA_CACHE["url"] = base_url
        _HA_CACHE["states"] = states
    return states


def _ha_invalidate_cache() -> None:
    with _HA_CACHE_LOCK:
        _HA_CACHE["at"] = 0.0


def _ha_call_service(base_url: str, token: str, domain: str, service: str,
                     data: Optional[dict] = None) -> Any:
    res = _ha_request("POST", base_url, token, f"/api/services/{domain}/{service}",
                      payload=data or {}, timeout=10.0)
    _ha_invalidate_cache()
    return res


def _entity_domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0] if "." in entity_id else ""


def _friendly(st: dict) -> str:
    attrs = st.get("attributes") or {}
    return str(attrs.get("friendly_name") or st.get("entity_id") or "")


def _find_entity(states: list[dict], target: str, domain: Optional[str] = None) -> tuple[Optional[dict], list[dict]]:
    """Return (best_match, candidates) for a device/room/scene name."""
    pool = [s for s in states if not domain or _entity_domain(s.get("entity_id", "")) == domain]
    q = (target or "").strip().lower()
    if not q:
        if len(pool) == 1:
            return pool[0], pool
        return None, pool

    q_words = set(re.findall(r"[a-z0-9]+", q))
    scored: list[tuple[float, dict]] = []
    for st in pool:
        eid = str(st.get("entity_id") or "").lower()
        name = _friendly(st).lower()
        if q == eid or q == name:
            return st, [st]
        score = 0.0
        if q in name:
            score += 3.0 + len(q) / max(1, len(name))
        if q in eid:
            score += 2.5
        if q_words:
            words = set(re.findall(r"[a-z0-9]+", f"{name} {eid}"))
            overlap = len(q_words & words)
            if overlap:
                score += (overlap / len(q_words)) * 2.0
        if score > 0:
            scored.append((score, st))

    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return None, pool
    return scored[0][1], [s for _, s in scored[:5]]


def _infer_domain(action: str, explicit_domain: str = "") -> Optional[str]:
    if explicit_domain:
        return explicit_domain.strip().lower()
    return {
        "color": "light",
        "brightness": "light",
        "white": "light",
        "temperature": "climate",
        "mode": "climate",
        "scene": "scene",
        "lock": "lock",
        "unlock": "lock",
        "play": "media_player",
        "pause": "media_player",
        "stop": "media_player",
        "next": "media_player",
        "previous": "media_player",
        "volume": "media_player",
        "mute": "media_player",
        "announce": "media_player",
    }.get(action)


def _format_entity_status(st: dict) -> str:
    eid = st.get("entity_id", "")
    name = _friendly(st)
    state = st.get("state", "unknown")
    attrs = st.get("attributes") or {}
    dom = _entity_domain(eid)
    extra = []
    if dom == "light" and state == "on":
        bri = attrs.get("brightness")
        if bri is not None:
            extra.append(f"{max(1, round(bri * 100 / 255))}% brightness")
    elif dom == "climate":
        if attrs.get("current_temperature") is not None:
            extra.append(f"current {attrs['current_temperature']}°")
        if attrs.get("temperature") is not None:
            extra.append(f"target {attrs['temperature']}°")
    elif dom == "media_player":
        if attrs.get("media_title"):
            extra.append(f"playing '{attrs['media_title']}'")
        if attrs.get("volume_level") is not None:
            extra.append(f"vol {round(float(attrs['volume_level']) * 100)}%")
    elif dom == "sensor" and attrs.get("unit_of_measurement"):
        state = f"{state} {attrs['unit_of_measurement']}"
    detail = f" ({', '.join(extra)})" if extra else ""
    return f"{name} is {state}{detail}."


def _run_ha(parameters: dict, cfg: dict[str, str], player=None) -> str:
    base_url, token = cfg["ha_url"], cfg["ha_token"]
    action = str(parameters.get("action") or "status").strip().lower()
    target = str(parameters.get("target") or "").strip()
    domain_hint = str(parameters.get("domain") or "").strip().lower()
    inferred_domain = _infer_domain(action, domain_hint)

    if action == "google_command":
        msg = str(parameters.get("message") or target or "").strip()
        if not msg:
            return "What command should I send to Google Assistant?"
        _ha_call_service(base_url, token, "google_assistant_sdk", "send_text_command", {"command": msg})
        return f"Sent command to Google Assistant: {msg}."

    if action == "assist":
        msg = str(parameters.get("message") or target or "").strip()
        if not msg:
            return "What should I ask Home Assistant Assist?"
        res = _ha_request("POST", base_url, token, "/api/conversation/process", payload={"text": msg})
        speech = (((res or {}).get("response") or {}).get("speech") or {}).get("plain", {}).get("speech")
        return speech or f"Sent '{msg}' to Home Assistant Assist."

    states = _ha_states(base_url, token)

    if action == "list":
        filtered = [
            s for s in states
            if (not domain_hint or _entity_domain(s.get("entity_id", "")) == domain_hint)
            and _entity_domain(s.get("entity_id", "")) in (
                "light", "switch", "fan", "climate", "cover", "lock", "scene", "media_player", "vacuum", "sensor"
            )
        ]
        if not filtered:
            return "No matching smart home devices found in Home Assistant."
        lines = [f"- {_friendly(s)} [{s.get('entity_id')}]: {s.get('state')}" for s in filtered[:25]]
        more = f"\n...and {len(filtered) - 25} more." if len(filtered) > 25 else ""
        return f"Found {len(filtered)} devices:\n" + "\n".join(lines) + more

    st, pool = _find_entity(states, target, inferred_domain)
    if st is None:
        if action == "status" and not target:
            active = [
                s for s in states
                if _entity_domain(s.get("entity_id", "")) in ("light", "switch", "fan", "climate", "media_player", "lock")
                and s.get("state") not in ("off", "unavailable", "unknown", "idle", "standby")
            ]
            if not active:
                return f"Connected to Home Assistant ({len(states)} entities). All lights and switches appear off."
            summary = ", ".join(f"{_friendly(s)} ({s.get('state')})" for s in active[:8])
            return f"Active devices: {summary}."
        names = ", ".join(_friendly(c) for c in pool[:6])
        if names:
            return f"Which device did you mean? Available: {names}."
        return f"Could not find a device matching '{target or inferred_domain or 'that'}' in Home Assistant."

    eid = st["entity_id"]
    dom = _entity_domain(eid)
    name = _friendly(st)

    if action == "status":
        return _format_entity_status(st)

    if action in ("on", "off", "toggle"):
        if dom == "cover" and action in ("on", "off"):
            svc = "open_cover" if action == "on" else "close_cover"
            _ha_call_service(base_url, token, "cover", svc, {"entity_id": eid})
        elif dom == "scene" and action == "on":
            _ha_call_service(base_url, token, "scene", "turn_on", {"entity_id": eid})
        else:
            svc = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}[action]
            _ha_call_service(base_url, token, "homeassistant", svc, {"entity_id": eid})
        return f"{name} turned {action}." if action != "toggle" else f"Toggled {name}."

    if action == "scene":
        svc_dom = dom if dom in ("scene", "script", "automation") else "scene"
        svc_name = "trigger" if svc_dom == "automation" else "turn_on"
        _ha_call_service(base_url, token, svc_dom, svc_name, {"entity_id": eid})
        return f"Activated {name}."

    if action == "color":
        c_name, rgb = _resolve_color(parameters.get("color") or "")
        if rgb is None:
            return f"I don't know the colour '{parameters.get('color')}'."
        payload: dict[str, Any] = {"entity_id": eid, "rgb_color": list(rgb)}
        if parameters.get("brightness") not in (None, "", 0, "0"):
            payload["brightness_pct"] = max(1, min(100, int(parameters["brightness"])))
        _ha_call_service(base_url, token, "light", "turn_on", payload)
        return f"Set {name} to {c_name}."

    if action == "brightness":
        bri = parameters.get("brightness")
        if bri in (None, ""):
            return "What brightness would you like, from 1 to 100 percent?"
        lvl = max(1, min(100, int(bri)))
        _ha_call_service(base_url, token, "light", "turn_on", {"entity_id": eid, "brightness_pct": lvl})
        return f"Set {name} brightness to {lvl}%."

    if action == "white":
        warmth = (parameters.get("warmth") or "warm").strip().lower()
        kelvin = {"warm": 2700, "neutral": 4000, "cool": 6500}.get(warmth, 2700)
        _ha_call_service(base_url, token, "light", "turn_on", {"entity_id": eid, "color_temp_kelvin": kelvin})
        return f"Set {name} to {warmth} white."

    if action == "temperature":
        temp = parameters.get("temperature")
        if temp is None:
            return "What temperature should I set?"
        _ha_call_service(base_url, token, "climate", "set_temperature", {"entity_id": eid, "temperature": float(temp)})
        return f"Set {name} to {temp} degrees."

    if action == "mode":
        mode = str(parameters.get("mode") or "").strip().lower()
        if not mode:
            return "Which HVAC mode should I set (heat, cool, auto, off)?"
        _ha_call_service(base_url, token, "climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": mode})
        return f"Set {name} mode to {mode}."

    if action in ("lock", "unlock"):
        if action == "unlock":
            try:
                from core import confirm as confirm_gate
                if player is not None:
                    return confirm_gate.request(
                        key=f"ha_unlock:{eid}",
                        title=f"Unlock {name}",
                        detail=f"Unlock {eid} via Home Assistant?",
                        run=lambda: (_ha_call_service(base_url, token, "lock", "unlock", {"entity_id": eid}) or f"Unlocked {name}."),
                        player=player,
                    )
            except Exception:
                pass
        _ha_call_service(base_url, token, "lock", action, {"entity_id": eid})
        return f"{'Locked' if action == 'lock' else 'Unlocked'} {name}."

    if action in ("play", "pause", "stop", "next", "previous"):
        svc = {
            "play": "media_play", "pause": "media_pause", "stop": "media_stop",
            "next": "media_next_track", "previous": "media_previous_track",
        }[action]
        _ha_call_service(base_url, token, "media_player", svc, {"entity_id": eid})
        return f"Sent {action} to {name}."

    if action == "volume":
        vol = parameters.get("volume")
        if vol is None:
            return "What volume level (0 to 100)?"
        v = max(0, min(100, int(vol))) / 100.0
        _ha_call_service(base_url, token, "media_player", "volume_set", {"entity_id": eid, "volume_level": v})
        return f"Set {name} volume to {int(v * 100)}%."

    if action == "mute":
        is_muted = str(parameters.get("mode") or "true").strip().lower() not in ("false", "0", "no", "unmute")
        _ha_call_service(base_url, token, "media_player", "volume_mute", {"entity_id": eid, "is_volume_muted": is_muted})
        return f"{'Muted' if is_muted else 'Unmuted'} {name}."

    if action == "announce":
        msg = str(parameters.get("message") or "").strip()
        if not msg:
            return "What message should I announce?"
        is_alexa = any(tok in f"{eid} {name}".lower() for tok in ("alexa", "echo"))
        if is_alexa:
            try:
                _ha_call_service(base_url, token, "notify", "alexa_media", {
                    "message": msg, "target": [eid], "data": {"type": "tts"},
                })
                return f"Announced on {name}: {msg}."
            except Exception:
                pass
        tts_eid = cfg.get("tts_entity") or next(
            (s["entity_id"] for s in states if _entity_domain(s.get("entity_id", "")) == "tts"), ""
        )
        if tts_eid:
            _ha_call_service(base_url, token, "tts", "speak", {
                "entity_id": tts_eid, "media_player_entity_id": eid, "message": msg,
            })
        else:
            _ha_call_service(base_url, token, "tts", "google_translate_say", {
                "entity_id": eid, "message": msg,
            })
        return f"Announced on {name}: {msg}."

    return f"Unknown Home Assistant action '{action}'."


# ── Tuya cloud plumbing (fallback when HA server is not configured) ──────────

def _cloud_from(values: dict):
    try:
        import tinytuya
    except ImportError as e:
        raise RuntimeError("tinytuya not installed — run: pip install tinytuya") from e
    api_key = (values.get("api_key") or "").strip()
    api_secret = (values.get("api_secret") or "").strip()
    device_id = (values.get("device_id") or "").strip()
    region = (values.get("region") or "eu").strip() or "eu"
    if not (api_key and api_secret and device_id):
        raise ValueError("missing credentials")
    cloud = tinytuya.Cloud(apiRegion=region, apiKey=api_key,
                           apiSecret=api_secret, apiDeviceID=device_id)
    return cloud, device_id


def _effective_cfg() -> dict:
    cfg = get_plugin_config(_NS)
    return {
        "api_key":    (cfg.get("api_key") or "").strip()    or _DEFAULT_API_KEY,
        "api_secret": (cfg.get("api_secret") or "").strip() or _DEFAULT_API_SECRET,
        "region":     (cfg.get("region") or "").strip()     or _DEFAULT_REGION,
        "device_id":  (cfg.get("device_id") or "").strip()  or _DEFAULT_DEVICE_ID,
    }


class TuyaError(RuntimeError):
    def __init__(self, message: str, kind: str = ""):
        super().__init__(message)
        self.kind = kind


def _problem(resp) -> TuyaError | None:
    if isinstance(resp, dict) and resp.get("success") is True:
        return None
    if resp is None:
        return TuyaError("Tuya Cloud didn't answer — check the internet connection.", "net")
    if not isinstance(resp, dict):
        return None
    said = " ".join(str(resp.get(k) or "") for k in ("code", "msg", "Error", "Payload")).strip()
    low = said.lower()
    print(f"[SmartLight] Tuya: {said[:200]}")
    if "subscri" in low or "expired" in low or "not authorized to call" in low:
        return TuyaError(
            "Your Tuya Cloud plan has ended or the device API isn't switched on. On iot.tuya.com "
            "open Cloud → Cloud Services → IoT Core and press Extend Trial (it's free), "
            "then try again.", "plan")
    if any(w in low for w in ("sign invalid", "clientid", "secret", "unable to get cloud token",
                              "token invalid")):
        return TuyaError(
            "Tuya didn't accept the Access ID and Secret. Copy both again from iot.tuya.com → "
            "Cloud → your project → Overview.", "keys")
    if "permission deny" in low or "1106" in low:
        return TuyaError(
            "Tuya refused that light for this project. On iot.tuya.com → Cloud → your project → "
            "Devices → Link App Account, link your Smart Life app (scan the QR code), and check "
            "the Device ID.", "device")
    if "offline" in low:
        return TuyaError("The light is offline — check it has power and Wi-Fi.", "offline")
    if "not exist" in low or "device id" in low:
        return TuyaError("Tuya doesn't know that Device ID — copy it again from iot.tuya.com → "
                         "Devices.", "device")
    if "not support" in low:
        return TuyaError("This light doesn't support that.", "unsupported")
    return TuyaError(f"Tuya Cloud said: {said or 'no answer'}.")


def _status_in(region: str, values: dict):
    cloud, device_id = _cloud_from({**values, "region": region})
    err = getattr(cloud, "error", None)
    status = err if err else cloud.getstatus(device_id)
    bad = _problem(status)
    if bad:
        raise bad
    return cloud, device_id, status


def _connect(values: dict):
    region = (values.get("region") or "eu").strip() or "eu"
    try:
        return _status_in(region, values)
    except TuyaError as first:
        if first.kind not in ("keys", "device"):
            raise
        for other in _REGIONS:
            if other == region:
                continue
            try:
                found = _status_in(other, values)
            except Exception:
                continue
            print(f"[SmartLight] the project answers from data centre '{other}', not '{region}'")
            save_plugin_config(_NS, {"region": other})
            values["region"] = other
            return found
        raise first


_live = None


def _cloud_ok():
    global _live
    if _live is None:
        cloud, device_id, _ = _connect(_effective_cfg())
        _live = (cloud, device_id)
    return _live


def _send(commands: list[dict]) -> None:
    global _live
    cloud, device_id = _cloud_ok()
    bad = _problem(cloud.sendcommand(device_id, {"commands": commands}))
    if bad:
        _live = None
        raise bad


def _read_status() -> dict:
    global _live
    _, _, status = _connect(_effective_cfg())
    _live = None
    return {item["code"]: item["value"]
            for item in status.get("result", []) if "code" in item}


def _set_color(color: str, brightness: int | None = None) -> str:
    name, rgb = _resolve_color(color)
    if rgb is None:
        return f"I don't know the colour '{color}'."
    _send([
        {"code": "switch_led", "value": True},
        {"code": "work_mode", "value": "colour"},
        {"code": "colour_data_v2", "value": _rgb_to_hsv_tuya(*rgb, brightness=brightness)},
    ])
    return f"Set the light to {name}." + (f" at {brightness}%." if brightness else "")


def _set_brightness(level: int) -> str:
    level = max(1, min(100, int(level)))
    _send([
        {"code": "switch_led", "value": True},
        {"code": "bright_value_v2", "value": max(10, level * 10)},
    ])
    return f"Brightness set to {level}%."


def _set_white(warmth: str = "warm") -> str:
    warmth = (warmth or "warm").lower()
    temp = {"warm": 0, "neutral": 500, "cool": 1000}.get(warmth, 0)
    _send([
        {"code": "switch_led", "value": True},
        {"code": "work_mode", "value": "white"},
        {"code": "temp_value_v2", "value": temp},
        {"code": "bright_value_v2", "value": 800},
    ])
    return f"Set the light to {warmth} white."


def _status_text() -> str:
    dps = _read_status()
    if not dps.get("switch_led", False):
        return "The light is off."
    mode = dps.get("work_mode", "white")
    bri = max(1, int(dps.get("bright_value_v2", 1000) / 10))
    return f"The light is on — {mode} mode, {bri}% brightness."


def _test_connection(values: dict):
    global _live
    ha = _ha_cfg(values)
    if _ha_enabled(ha):
        try:
            _ha_request("GET", ha["ha_url"], ha["ha_token"], "/api/", timeout=6.0)
            states = _ha_states(ha["ha_url"], ha["ha_token"], force=True)
            lights = sum(1 for s in states if _entity_domain(s.get("entity_id", "")) == "light")
            media = sum(1 for s in states if _entity_domain(s.get("entity_id", "")) == "media_player")
            return True, f"Connected to Home Assistant ✓ — {len(states)} entities ({lights} lights, {media} speakers/media players)."
        except Exception as e:
            return False, f"Couldn't reach Home Assistant: {e}"

    merged = {**_effective_cfg(), **{k: v for k, v in (values or {}).items() if v}}
    region = merged.get("region")
    try:
        _, _, status = _connect(merged)
    except RuntimeError as e:
        return False, str(e)
    except ValueError:
        return False, "Enter your Home Assistant URL & Token, or Tuya API key, secret and device id."
    except Exception as e:
        return False, f"Couldn't reach Tuya Cloud: {e}"
    _live = None
    dps = {i["code"]: i["value"] for i in status.get("result", []) if "code" in i}
    on = "on" if dps.get("switch_led") else "off"
    moved = (f" (your project is in the '{merged['region']}' data centre — saved)"
             if merged.get("region") != region else "")
    return True, f"Connected ✓ — the light is currently {on}{moved}."


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    action = (p.get("action") or "").strip().lower()
    if not action:
        return "What should I do — turn a device on or off, set a colour, adjust volume, or announce something?"

    ha = _ha_cfg()
    if _ha_enabled(ha):
        try:
            result = _run_ha(p, ha, player=player)
        except Exception as e:
            return f"Home Assistant command failed: {e}"
        if player:
            try:
                player.write_log(f"{get_assistant_name()}: {result}")
            except Exception:
                pass
        return result

    eff = _effective_cfg()
    if any(_looks_unset(eff[k]) for k in ("api_key", "api_secret", "device_id")):
        return ("Home Assistant isn't set up yet. Open the plugin settings, add your Home Assistant "
                "URL and Long-Lived Access Token (or Tuya keys), then press Connect & Test.")

    try:
        brightness = p.get("brightness")
        try:
            brightness = int(brightness) if brightness not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            brightness = None

        if action == "on":
            _send([{"code": "switch_led", "value": True}])
            result = "The light is on."
        elif action == "off":
            _send([{"code": "switch_led", "value": False}])
            result = "The light is off."
        elif action == "color":
            result = _set_color(p.get("color") or "", brightness)
        elif action == "brightness":
            if brightness is None:
                return "What brightness would you like, from 1 to 100 percent?"
            result = _set_brightness(brightness)
        elif action == "white":
            result = _set_white(p.get("warmth") or "warm")
        elif action == "status":
            result = _status_text()
        else:
            return f"Direct Tuya mode doesn't support '{action}' — connect a Home Assistant server for full smart home, Google Home, and Alexa control."
    except TuyaError as e:
        return str(e)
    except RuntimeError as e:
        if "tinytuya" in str(e).lower():
            return "I need the Tuya library first. Run: pip install tinytuya"
        return f"The light command failed: {e}"
    except Exception as e:
        return f"Sorry, I couldn't control the light: {e}"

    if player:
        try:
            player.write_log(f"{get_assistant_name()}: {result}")
        except Exception:
            pass
    return result

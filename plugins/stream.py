"""
plugins/stream.py — Live IPTV, Movies, FM Radio & Custom Stream Player for JARVIS.

Powered by the open iptv-org/iptv catalog (https://github.com/iptv-org/iptv):
  • Global index:         https://iptv-org.github.io/iptv/index.m3u (11,000+ channels)
  • Country playlists:    https://iptv-org.github.io/iptv/countries/{code}.m3u
  • Category playlists:   https://iptv-org.github.io/iptv/categories/{cat}.m3u
  • Metadata API:         https://iptv-org.github.io/api/countries.json
  • FM Radio directory:   Radio-Browser open API + live search + fallback stations
  • Custom tab:           User-added .m3u playlists & direct stream URLs

Renders the ◆ MEDIA live HUD overlay on the central HUD (with ⛶ EXPAND + ✕ CLOSE)
using a fast virtualized QListView model so filtering 11,000+ channels stays instant.
Quietly auto-mutes JARVIS's microphone while open with sound enabled, and restores
the microphone on mute, stop, close, or manual F4 override.
"""
from __future__ import annotations

import http.server
import json
import os
import re
import ssl
import sys
import threading
import time
import types
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from memory.config_manager import get_plugin_config

_NS = "stream"
try:
    from core.paths import data_dir as _data_dir
except ImportError:
    _data_dir = lambda: Path(__file__).resolve().parent.parent

BASE_DIR = _data_dir()
CACHE_FILE = BASE_DIR / "memory" / "stream_iptv_cache.json"
CUSTOM_FILE = BASE_DIR / "memory" / "stream_custom.json"

_IPTV_BASE = "https://iptv-org.github.io/iptv"
_IPTV_API = "https://iptv-org.github.io/api"
_RB_HOSTS = (
    "https://de1.api.radio-browser.info",
    "https://fr1.api.radio-browser.info",
    "https://nl1.api.radio-browser.info",
)
_UA = "JARVIS-Stream/1.0 (+https://github.com/iptv-org/iptv)"
_CACHE_TTL = 6 * 3600

_FALLBACK_IPTV: list[dict[str, str]] = [
    {"name": "NASA TV Public (1080p)", "url": "https://ntv1.akamaized.net/hls/live/2014075/NASA-NTV1-HLS/master.m3u8", "group": "Science", "country": "USA"},
    {"name": "NASA TV Media (1080p)", "url": "https://ntv2.akamaized.net/hls/live/2013923/NASA-NTV2-HLS/master.m3u8", "group": "Science", "country": "USA"},
    {"name": "DW English (1080p)", "url": "https://dwamdstream102.akamaized.net/hls/live/2015525/dwstream102/index.m3u8", "group": "News", "country": "Germany"},
    {"name": "France 24 English (1080p)", "url": "https://live.france24.com/hls/live/2037218-b/F24_EN_HI_HLS/master.m3u8", "group": "News", "country": "France"},
    {"name": "Al Jazeera English (720p)", "url": "https://live-hls-web-aje.getaj.net/AJE/index.m3u8", "group": "News", "country": "Qatar"},
    {"name": "NHK World Japan (1080p)", "url": "https://nhkwlive-ojp.akamaized.net/hls/live/2003459/nhkwlive-ojp-en/index.m3u8", "group": "News", "country": "Japan"},
]

_FALLBACK_MOVIES: list[dict[str, str]] = [
    {"name": "Blender Open Movies Showcase", "url": "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4", "group": "Movies", "country": "Global"},
    {"name": "Sintel Open Movie (HD)", "url": "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/Sintel.mp4", "group": "Movies", "country": "Global"},
    {"name": "Tears of Steel (HD)", "url": "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/TearsOfSteel.mp4", "group": "Movies", "country": "Global"},
]

_FALLBACK_RADIO: list[dict[str, str]] = [
    {"name": "SomaFM Groove Salad (128k)", "url": "https://ice1.somafm.com/groovesalad-128-mp3", "group": "Ambient / Electronic", "country": "USA"},
    {"name": "SomaFM Drone Zone (128k)", "url": "https://ice1.somafm.com/dronezone-128-mp3", "group": "Space / Ambient", "country": "USA"},
    {"name": "SomaFM DEF CON Radio (128k)", "url": "https://ice1.somafm.com/defcon-128-mp3", "group": "Electronic", "country": "USA"},
    {"name": "Radio Paradise Main (128k)", "url": "https://stream.radioparadise.com/aac-128", "group": "Eclectic Rock", "country": "USA"},
    {"name": "FIP Nationale (128k)", "url": "https://icecast.radiofrance.fr/fip-midfi.mp3", "group": "Eclectic / Jazz", "country": "France"},
    {"name": "France Info (128k)", "url": "https://icecast.radiofrance.fr/franceinfo-midfi.mp3", "group": "News", "country": "France"},
]

_COMMON_COUNTRY_NAMES = {
    "all": "All Countries",
    "ae": "UAE United Arab Emirates",
    "au": "Australia",
    "bd": "Bangladesh",
    "br": "Brazil",
    "ca": "Canada",
    "cn": "China",
    "de": "Germany",
    "es": "Spain",
    "fr": "France",
    "gb": "UK United Kingdom Britain",
    "id": "Indonesia",
    "in": "India",
    "it": "Italy",
    "jp": "Japan",
    "kr": "South Korea",
    "lk": "Sri Lanka",
    "my": "Malaysia",
    "np": "Nepal",
    "ph": "Philippines Filipino",
    "pk": "Pakistan",
    "qa": "Qatar",
    "ru": "Russia",
    "sa": "Saudi Arabia",
    "sg": "Singapore",
    "th": "Thailand",
    "tr": "Turkey",
    "ua": "Ukraine",
    "uk": "UK United Kingdom Britain",
    "us": "USA United States America",
    "vn": "Vietnam",
}

_COUNTRY_ALIASES = {
    "all": ("all", "ALL"),
    "global": ("all", "ALL"),
    "world": ("all", "ALL"),
    "india": ("in", "INDIA"),
    "indian": ("in", "INDIA"),
    "in": ("in", "INDIA"),
    "philippines": ("ph", "FILIPINO"),
    "filipino": ("ph", "FILIPINO"),
    "ph": ("ph", "FILIPINO"),
    "usa": ("us", "USA"),
    "us": ("us", "USA"),
    "america": ("us", "USA"),
    "uk": ("gb", "UK"),
    "gb": ("gb", "UK"),
    "britain": ("gb", "UK"),
    "france": ("fr", "FRANCE"),
    "fr": ("fr", "FRANCE"),
    "germany": ("de", "GERMANY"),
    "de": ("de", "GERMANY"),
    "japan": ("jp", "JAPAN"),
    "jp": ("jp", "JAPAN"),
    "korea": ("kr", "KOREA"),
    "kr": ("kr", "KOREA"),
    "canada": ("ca", "CANADA"),
    "ca": ("ca", "CANADA"),
    "australia": ("au", "AUSTRALIA"),
    "au": ("au", "AUSTRALIA"),
    "brazil": ("br", "BRAZIL"),
    "br": ("br", "BRAZIL"),
    "spain": ("es", "SPAIN"),
    "es": ("es", "SPAIN"),
    "italy": ("it", "ITALY"),
    "it": ("it", "ITALY"),
    "uae": ("ae", "UAE"),
    "ae": ("ae", "UAE"),
    "malaysia": ("my", "MALAYSIA"),
    "my": ("my", "MALAYSIA"),
    "singapore": ("sg", "SINGAPORE"),
    "sg": ("sg", "SINGAPORE"),
    "pakistan": ("pk", "PAKISTAN"),
    "pk": ("pk", "PAKISTAN"),
    "bangladesh": ("bd", "BANGLADESH"),
    "bd": ("bd", "BANGLADESH"),
}

_CATEGORIES = (
    "movies", "news", "sports", "music", "entertainment", "documentary",
    "kids", "animation", "comedy", "science", "education", "lifestyle",
    "business", "classic", "travel", "cooking", "weather", "general",
)


# ─────────────────────────────────────────────────────────────────────────────
# Plugin Metadata & Settings Schema
# ─────────────────────────────────────────────────────────────────────────────

PLUGIN = {
    "level": "basic",
    "starts_on": True,
    "label": "IPTV & Media Stream",
    "summary": "Live IPTV channels from iptv-org, movies, FM radio and custom M3U streams inside the HUD.",
    "setup": [
        "No API key or login needed — pulls live open streams from github.com/iptv-org/iptv.",
        "Say: \"Open IPTV\", \"Play Asianet\", \"Show Indian channels\", \"Show IPTV movies\", or \"Close it\".",
    ],
    "name": "stream",
    "brief": (
        "Opens the live HUD Media/IPTV player (11,000+ iptv-org channels, movies, FM radio, custom URLs) "
        "and controls channel playback, filtering, tabs, and volume."
    ),
    "description": (
        "Live IPTV & streaming media player powered by iptv-org/iptv (all worldwide TV channels, "
        "country & category feeds, movies, FM radio, and custom M3U/stream URLs). "
        "Use action='open' to show the player, action='play' with 'channel' or 'query' to tune a channel "
        "or country/category, action='browse' to switch tabs/country/category (e.g. country='in' or "
        "category='sports'), action='pause'/'resume'/'stop'/'next'/'prev'/'mute'/'unmute'/'set_volume' "
        "for playback, action='add_custom' with 'url' (and optional 'name') to add a stream, "
        "action='refresh' to reload playlists, or action='close' to close it."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "'open' show the media player, 'play' play a matching channel/URL, "
                    "'browse' switch tab/country/category, 'pause', 'resume', 'stop', "
                    "'next', 'prev', 'mute', 'unmute', 'set_volume', 'refresh', "
                    "'add_custom', 'remove_custom', or 'close'."
                ),
                "enum": [
                    "open", "play", "browse", "pause", "resume", "stop",
                    "next", "prev", "mute", "unmute", "set_volume",
                    "refresh", "add_custom", "remove_custom", "close",
                ],
            },
            "channel": {
                "type": "STRING",
                "description": "Channel or station name to play or filter for (e.g. 'NDTV', 'Asianet', 'NASA', 'DW').",
            },
            "query": {
                "type": "STRING",
                "description": "Search/filter text in the channel list (supports channel name, group, or country).",
            },
            "country": {
                "type": "STRING",
                "description": "IPTV country code or name (e.g. 'all', 'in', 'ph', 'us', 'gb').",
            },
            "category": {
                "type": "STRING",
                "description": "IPTV category (e.g. 'movies', 'news', 'sports', 'music', 'kids', 'documentary').",
            },
            "tab": {
                "type": "STRING",
                "description": "Which tab to show: 'fm_radio', 'iptv_country', 'iptv_movies', or 'custom'.",
                "enum": ["fm_radio", "iptv_country", "iptv_movies", "custom"],
            },
            "url": {
                "type": "STRING",
                "description": "Direct stream or .m3u/.m3u8 URL (for play or add_custom).",
            },
            "name": {
                "type": "STRING",
                "description": "Display label when adding a custom stream URL.",
            },
            "volume": {
                "type": "INTEGER",
                "description": "Volume percentage 0..100 (for set_volume).",
            },
        },
        "required": [],
    },
}

PLUGIN_SETTINGS = {
    "namespace": _NS,
    "title": "📺  IPTV & STREAM PLAYER",
    "fields": [
        {
            "key": "default_country",
            "label": "Default IPTV feed ('all' for all 11,000+ channels, or country code like 'in', 'ph', 'us', 'gb')",
            "type": "text",
            "placeholder": "all",
            "default": "all",
        },
        {
            "key": "default_category",
            "label": "Third tab IPTV category (default: movies)",
            "type": "choice",
            "options": list(_CATEGORIES),
            "default": "movies",
        },
        {
            "key": "default_volume",
            "label": "Initial stream volume (%)",
            "type": "text",
            "placeholder": "65",
            "default": "65",
        },
        {
            "key": "mute_jarvis_on_open",
            "label": "Auto-mute JARVIS microphone when stream sound is on",
            "type": "toggle",
            "default": True,
        },
        {
            "key": "custom_m3u_url",
            "label": "Optional custom .m3u playlist URL (for CUSTOM tab)",
            "type": "text",
            "placeholder": "https://example.com/playlist.m3u",
        },
    ],
}


# ─────────────────────────────────────────────────────────────────────────────
# Configuration & M3U Parsing Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _cfg() -> dict[str, Any]:
    stored = get_plugin_config(_NS) or {}
    country_raw = str(stored.get("default_country") or "all").strip().lower()
    code, label = _resolve_country(country_raw)
    cat = str(stored.get("default_category") or "movies").strip().lower()
    if cat not in _CATEGORIES:
        cat = "movies"
    try:
        vol = max(0, min(100, int(stored.get("default_volume") or 65)))
    except (TypeError, ValueError):
        vol = 65
    auto_mute = stored.get("mute_jarvis_on_open")
    if auto_mute is None:
        auto_mute = True
    elif not isinstance(auto_mute, bool):
        auto_mute = str(auto_mute).strip().lower() not in ("0", "false", "no", "off")
    return {
        "country_code": code,
        "country_label": label,
        "category": cat,
        "volume": vol,
        "auto_mute": bool(auto_mute),
        "custom_m3u_url": str(stored.get("custom_m3u_url") or "").strip(),
    }


def _resolve_country(raw: str) -> tuple[str, str]:
    s = (raw or "all").strip().lower()
    if not s or s in ("all", "global", "world", "*"):
        return "all", "ALL"
    if s in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[s]
    # Also resolve against loaded iptv-org country map if available
    cmap = _country_map_snapshot()
    for code, cname in cmap.items():
        if s == code or s == cname.lower():
            return code, cname.upper()[:14]
    if re.fullmatch(r"[a-z]{2}", s):
        return s, s.upper()
    return "all", "ALL"


def _country_code_from_tvg_id(tvg_id: str) -> str:
    # Example: "AndTV.in@International" -> "in"
    if not tvg_id or "." not in tvg_id:
        return ""
    after_dot = tvg_id.split(".", 1)[1].split("@", 1)[0].strip().lower()
    if len(after_dot) == 2 and after_dot.isalpha():
        return after_dot
    return ""


def _enrich_item(item: dict[str, str], country_map: dict[str, str]) -> dict[str, str]:
    tvg_id = item.get("id") or ""
    cc = item.get("country_code") or _country_code_from_tvg_id(tvg_id)
    cname = item.get("country") or country_map.get(cc) or _COMMON_COUNTRY_NAMES.get(cc, cc.upper())
    name = item.get("name") or ""
    group = item.get("group") or ""
    item["country_code"] = cc
    item["country"] = cname
    item["_q"] = f"{name} {group} {cname} {cc} {tvg_id}".lower()
    return item


def parse_m3u(text: str, default_group: str = "IPTV", limit: int = 50000,
              country_map: Optional[dict[str, str]] = None) -> list[dict[str, str]]:
    """Parse an Extended M3U playlist (#EXTINF + #EXTVLCOPT headers) cleanly."""
    items: list[dict[str, str]] = []
    if not text:
        return items
    cmap = country_map if country_map is not None else _COMMON_COUNTRY_NAMES
    pending_name = ""
    pending_group = default_group
    pending_logo = ""
    pending_ua = ""
    pending_ref = ""
    pending_id = ""
    pending_country = ""
    attr_re = re.compile(r'([\w-]+)="([^"]*)"')

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            pending_name = ""
            pending_group = default_group
            pending_logo = ""
            pending_ua = ""
            pending_ref = ""
            pending_id = ""
            pending_country = ""
            if "," in line:
                header, title = line.split(",", 1)
                pending_name = title.strip()
                attrs = dict(attr_re.findall(header))
                pending_group = attrs.get("group-title") or default_group
                pending_logo = attrs.get("tvg-logo") or ""
                pending_id = attrs.get("tvg-id") or ""
                pending_country = attrs.get("tvg-country") or ""
            continue
        if line.startswith("#EXTVLCOPT:"):
            opt = line[11:].strip()
            low = opt.lower()
            if low.startswith("http-user-agent="):
                pending_ua = opt.split("=", 1)[1].strip()
            elif low.startswith("http-referrer="):
                pending_ref = opt.split("=", 1)[1].strip()
            continue
        if line.startswith("#"):
            continue
        if re.match(r"^(https?|rtsp|rtmp)://", line, re.IGNORECASE):
            name = pending_name or line.rsplit("/", 1)[-1].split("?")[0] or "Stream"
            entry: dict[str, str] = {
                "name": name,
                "url": line,
                "group": pending_group,
                "logo": pending_logo,
                "id": pending_id,
                "ua": pending_ua,
                "referrer": pending_ref,
                "country_code": pending_country.lower() if len(pending_country) == 2 else "",
                "country": pending_country if len(pending_country) > 2 else "",
            }
            items.append(_enrich_item(entry, cmap))
            pending_name = ""
            pending_ua = ""
            pending_ref = ""
            if len(items) >= limit:
                break
    return items


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _http_get(url: str, timeout: float = 16.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _load_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _save_json(path: Path, data: Any) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# Playlist Fetching & Local Cache
# ─────────────────────────────────────────────────────────────────────────────

_catalog_lock = threading.Lock()
_catalog_cache: dict[str, dict[str, Any]] = {}
_country_map: dict[str, str] = dict(_COMMON_COUNTRY_NAMES)
_country_list: list[tuple[str, str]] = []


def _country_map_snapshot() -> dict[str, str]:
    with _catalog_lock:
        return dict(_country_map)


def _ensure_country_metadata() -> list[tuple[str, str]]:
    """Fetch iptv-org api/countries.json once (cached) for global country names & picker."""
    global _country_list
    now = time.time()
    with _catalog_lock:
        if not _catalog_cache:
            disk = _load_json(CACHE_FILE, {})
            if isinstance(disk, dict):
                _catalog_cache.update(disk)
        meta = _catalog_cache.get("_meta:countries")
        if isinstance(meta, dict) and (now - float(meta.get("ts") or 0)) < 7 * 86400:
            rows = meta.get("items") or []
            if rows:
                for c, n in rows:
                    _country_map.setdefault(c, n)
                _country_list = [(str(c), str(n)) for c, n in rows]
                return list(_country_list)

    try:
        raw = json.loads(_http_get(f"{_IPTV_API}/countries.json", timeout=10.0))
        rows = []
        if isinstance(raw, list):
            for entry in raw:
                code = str(entry.get("code") or "").strip().lower()
                name = str(entry.get("name") or "").strip()
                if code and name:
                    rows.append((code, name))
                    _country_map[code] = name
        if rows:
            rows.sort(key=lambda x: x[1].lower())
            with _catalog_lock:
                _country_list = rows
                _catalog_cache["_meta:countries"] = {"ts": now, "items": rows}
                _save_json(CACHE_FILE, _catalog_cache)
            return list(rows)
    except Exception:
        pass
    return [(k, v) for k, v in sorted(_COMMON_COUNTRY_NAMES.items(), key=lambda kv: kv[1]) if k != "all"]


def _cache_key(kind: str, param: str) -> str:
    return f"{kind}:{param.lower()}"


def _fetch_iptv_country(code: str, force: bool = False) -> list[dict[str, str]]:
    _ensure_country_metadata()
    url = f"{_IPTV_BASE}/index.m3u" if code == "all" else f"{_IPTV_BASE}/countries/{code}.m3u"
    return _fetch_m3u_cached(_cache_key("country", code), url, default_group=code.upper(),
                             fallback=_FALLBACK_IPTV, force=force)


def _fetch_iptv_category(cat: str, force: bool = False) -> list[dict[str, str]]:
    _ensure_country_metadata()
    url = f"{_IPTV_BASE}/categories/{cat}.m3u"
    return _fetch_m3u_cached(_cache_key("category", cat), url, default_group=cat.title(),
                             fallback=_FALLBACK_MOVIES if cat == "movies" else _FALLBACK_IPTV,
                             force=force)


def _fetch_m3u_cached(key: str, url: str, default_group: str,
                      fallback: list[dict[str, str]], force: bool = False) -> list[dict[str, str]]:
    now = time.time()
    cmap = _country_map_snapshot()
    with _catalog_lock:
        if not _catalog_cache:
            disk = _load_json(CACHE_FILE, {})
            if isinstance(disk, dict):
                _catalog_cache.update(disk)
        entry = _catalog_cache.get(key)
        if not force and isinstance(entry, dict) and (now - float(entry.get("ts") or 0)) < _CACHE_TTL:
            items = entry.get("items") or []
            if items:
                return [_enrich_item(dict(it), cmap) if "_q" not in it else it for it in items]

    try:
        text = _http_get(url, timeout=22.0)
        parsed = parse_m3u(text, default_group=default_group, limit=50000, country_map=cmap)
        if parsed:
            with _catalog_lock:
                _catalog_cache[key] = {"ts": now, "items": parsed}
                _save_json(CACHE_FILE, _catalog_cache)
            return parsed
    except Exception as exc:
        print(f"[Stream] fetch {url} failed: {exc}")

    with _catalog_lock:
        entry = _catalog_cache.get(key)
        if isinstance(entry, dict) and entry.get("items"):
            return [_enrich_item(dict(it), cmap) for it in entry["items"]]
    return [_enrich_item(dict(it), cmap) for it in fallback]


def _rb_fetch(path: str, timeout: float = 10.0) -> list[dict[str, Any]]:
    for host in _RB_HOSTS:
        try:
            raw = json.loads(_http_get(host + path, timeout=timeout))
            if isinstance(raw, list) and raw:
                return raw
        except Exception:
            continue
    return []


def _parse_rb_rows(raw: list[dict[str, Any]], limit: int = 1500) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for row in raw:
        url = str(row.get("url_resolved") or row.get("url") or "").strip()
        name = str(row.get("name") or "").strip()
        if not url or not name or url in seen_urls or not re.match(r"^https?://", url, re.IGNORECASE):
            continue
        seen_urls.add(url)
        br = row.get("bitrate")
        codec = str(row.get("codec") or "").upper()
        tag = f" ({codec} {br}k)" if br else (f" ({codec})" if codec else "")
        country = str(row.get("country") or "").strip()
        tags = str(row.get("tags") or "").strip()
        entry = {
            "name": f"{name}{tag}",
            "url": url,
            "group": country or "FM Radio",
            "country": country,
            "logo": str(row.get("favicon") or ""),
            "_q": f"{name} {country} {tags} {codec}".lower(),
        }
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def _fetch_orfm_fm(force: bool = False) -> list[dict[str, str]]:
    """Fetch Indian & Kerala FM directory from onlineradiofm.in (reuses plugins.radio or self-fetches)."""
    rad = sys.modules.get("plugins.radio")
    if rad is not None and callable(getattr(rad, "_fetch_orfm_directory", None)):
        try:
            rows = rad._fetch_orfm_directory(force=force)
            return [
                {
                    "name": r["name"],
                    "url": r["url"],
                    "group": r.get("state") or "India FM",
                    "country": "India",
                    "_q": r.get("_q", r["name"].lower()),
                }
                for r in rows
            ]
        except Exception:
            pass
    import concurrent.futures
    slug_re = re.compile(r'href=["\'](?:https?://onlineradiofm\.in/)?stations/([a-z0-9-]+)["\'][^>]*>(.*?)</a>', re.I | re.S)
    tag_re = re.compile(r"<[^>]+>")

    def _scrape(u: str) -> list[tuple[str, str]]:
        try:
            html = _http_get(u, timeout=10.0)
            return [
                (m.group(1).strip().lower(), " ".join(tag_re.sub(" ", m.group(2)).split()))
                for m in slug_re.finditer(html)
                if m.group(1).strip() and tag_re.sub(" ", m.group(2)).strip().lower() != "india"
            ]
        except Exception:
            return []

    urls = ["https://onlineradiofm.in/kerala"] + [
        f"https://onlineradiofm.in/stations?page={p}" if p > 1 else "https://onlineradiofm.in/stations"
        for p in range(1, 18)
    ]
    kerala: set[str] = set()
    by_slug: dict[str, str] = {}
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            res = list(ex.map(_scrape, urls))
        for s, t in res[0]:
            kerala.add(s)
            by_slug.setdefault(s, t)
        for rows in res[1:]:
            for s, t in rows:
                by_slug.setdefault(s, t)
    except Exception:
        pass
    return [
        {
            "name": t,
            "url": f"orfm://{s}",
            "group": "Kerala" if s in kerala else "India FM",
            "country": "India",
            "_q": f"{t} india {'kerala malayalam' if s in kerala else ''} {s.replace('-', ' ')}".lower(),
        }
        for s, t in by_slug.items()
    ]


def _resolve_orfm_url(url: str) -> str:
    if not url.startswith("orfm://"):
        return url
    rad = sys.modules.get("plugins.radio")
    if rad is not None and callable(getattr(rad, "resolve_orfm_url", None)):
        res = rad.resolve_orfm_url(url)
        if res:
            return res
    slug = url[7:].strip("/")
    if not slug:
        return ""
    try:
        html = _http_get(f"https://onlineradiofm.in/stations/{slug}", timeout=10.0)
        m = re.search(r'var\s+FILE\s*=\s*["\']([^"\']+)["\']', html)
        if m:
            return re.sub(r'^https?://vobook\.ru/(?=https?://)', '', m.group(1).strip(), flags=re.I)
    except Exception:
        pass
    return ""


def _fetch_fm_radio(force: bool = False, query: str = "") -> list[dict[str, str]]:
    q = (query or "").strip()
    if q:
        enc = urllib.parse.urlencode({"limit": "200", "order": "clickcount", "reverse": "true", "name": q})
        rows = _rb_fetch("/json/stations/search?" + enc, timeout=8.0)
        if not rows:
            enc2 = urllib.parse.urlencode({"limit": "200", "order": "clickcount", "reverse": "true", "country": q})
            rows = _rb_fetch("/json/stations/search?" + enc2, timeout=8.0)
        orfm = _fetch_orfm_fm(force=False)
        terms = [t for t in q.lower().split() if t]
        orfm_hits = [s for s in orfm if all(t in s["_q"] for t in terms)]
        return orfm_hits + _parse_rb_rows(rows, limit=250)

    key = "fm_radio:top1500_v2"
    now = time.time()
    with _catalog_lock:
        if not _catalog_cache:
            disk = _load_json(CACHE_FILE, {})
            if isinstance(disk, dict):
                _catalog_cache.update(disk)
        entry = _catalog_cache.get(key)
        if not force and isinstance(entry, dict) and (now - float(entry.get("ts") or 0)) < _CACHE_TTL:
            if entry.get("items"):
                return list(entry["items"])

    raw = _rb_fetch("/json/stations/topclick/1500", timeout=14.0)
    rb_items = _parse_rb_rows(raw, limit=1500)
    orfm_items = _fetch_orfm_fm(force=force)
    out = orfm_items + rb_items
    if out:
        with _catalog_lock:
            _catalog_cache[key] = {"ts": now, "items": out}
            _save_json(CACHE_FILE, _catalog_cache)
        return out
    return [_enrich_item(dict(it), _COMMON_COUNTRY_NAMES) for it in _FALLBACK_RADIO]


def _load_custom_streams(conf: dict[str, Any], force: bool = False) -> list[dict[str, str]]:
    saved = _load_json(CUSTOM_FILE, [])
    cmap = _country_map_snapshot()
    items: list[dict[str, str]] = []
    if isinstance(saved, list):
        for x in saved:
            if isinstance(x, dict) and x.get("url"):
                items.append(_enrich_item({
                    "name": str(x.get("name") or x["url"]),
                    "url": str(x["url"]),
                    "group": str(x.get("group") or "Custom"),
                    "ua": str(x.get("ua") or ""),
                    "referrer": str(x.get("referrer") or ""),
                }, cmap))
    m3u_url = conf.get("custom_m3u_url") or ""
    if m3u_url:
        extra = _fetch_m3u_cached(_cache_key("custom_m3u", m3u_url), m3u_url,
                                  default_group="Custom M3U", fallback=[], force=force)
        seen = {i["url"] for i in items}
        for e in extra:
            if e["url"] not in seen:
                items.append(e)
    return items


def _add_custom_stream(url: str, name: str = "") -> tuple[bool, str]:
    url = str(url or "").strip()
    if not re.match(r"^(https?|rtsp|rtmp)://", url, re.IGNORECASE):
        return False, "Please provide a valid http:// or https:// stream URL."
    saved = _load_json(CUSTOM_FILE, [])
    if not isinstance(saved, list):
        saved = []
    label = (name or "").strip() or url.rsplit("/", 1)[-1].split("?")[0] or "Custom Stream"
    saved = [x for x in saved if isinstance(x, dict) and x.get("url") != url]
    saved.insert(0, {"name": label, "url": url, "group": "Custom"})
    _save_json(CUSTOM_FILE, saved)
    return True, label


def _remove_custom_stream(query: str) -> bool:
    q = (query or "").strip().lower()
    if not q:
        return False
    saved = _load_json(CUSTOM_FILE, [])
    if not isinstance(saved, list):
        return False
    kept = [x for x in saved if q not in str(x.get("name", "")).lower() and q != str(x.get("url", "")).lower()]
    if len(kept) == len(saved):
        return False
    _save_json(CUSTOM_FILE, kept)
    return True


# ─────────────────────────────────────────────────────────────────────────────
# Local Header-Relay Proxy (only for IPTV streams needing User-Agent/Referer)
# ─────────────────────────────────────────────────────────────────────────────

class _HeaderRelay:
    """Tiny local HTTP proxy translating custom IPTV headers for QMediaPlayer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._port = 0
        self._targets: dict[str, dict[str, str]] = {}

    def ensure_started(self) -> int:
        with self._lock:
            if self._server is not None:
                return self._port
            relay = self

            class _Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *_args):
                    return

                def do_GET(self):
                    parsed = urllib.parse.urlparse(self.path)
                    qs = urllib.parse.parse_qs(parsed.query)
                    token = (qs.get("t") or [""])[0]
                    meta = relay._targets.get(token)
                    if not meta:
                        self.send_error(404)
                        return
                    target_url = meta["url"]
                    headers = {"User-Agent": meta.get("ua") or _UA}
                    if meta.get("referrer"):
                        headers["Referer"] = meta["referrer"]
                    try:
                        req = urllib.request.Request(target_url, headers=headers)
                        with urllib.request.urlopen(req, timeout=12.0, context=_ssl_context()) as upstream:
                            ct = upstream.headers.get("Content-Type") or "application/vnd.apple.mpegurl"
                            data = upstream.read() if "mpegurl" in ct.lower() or target_url.lower().endswith(".m3u8") else None
                            self.send_response(upstream.status)
                            if data is not None:
                                base_url = upstream.geturl()
                                text = data.decode("utf-8", errors="replace")
                                rewritten = relay._rewrite_hls(text, base_url, meta.get("ua", ""), meta.get("referrer", ""))
                                body = rewritten.encode("utf-8")
                                self.send_header("Content-Type", ct)
                                self.send_header("Content-Length", str(len(body)))
                                self.end_headers()
                                self.wfile.write(body)
                            else:
                                self.send_header("Content-Type", ct)
                                self.end_headers()
                                while True:
                                    chunk = upstream.read(32768)
                                    if not chunk:
                                        break
                                    self.wfile.write(chunk)
                    except Exception:
                        try:
                            self.send_error(502)
                        except Exception:
                            pass

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            srv.daemon_threads = True
            self._server = srv
            self._port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True, name="iptv-relay").start()
            return self._port

    def _register(self, url: str, ua: str, referrer: str) -> str:
        import hashlib
        tok = hashlib.sha1(f"{url}|{ua}|{referrer}".encode("utf-8")).hexdigest()[:16]
        with self._lock:
            if len(self._targets) > 500:
                self._targets.clear()
            self._targets[tok] = {"url": url, "ua": ua, "referrer": referrer}
        return tok

    def _rewrite_hls(self, text: str, base_url: str, ua: str, referrer: str) -> str:
        port = self.ensure_started()
        out = []
        for raw in text.splitlines():
            s = raw.strip()
            if s and not s.startswith("#"):
                abs_u = urllib.parse.urljoin(base_url, s)
                tok = self._register(abs_u, ua, referrer)
                out.append(f"http://127.0.0.1:{port}/stream?t={tok}")
            else:
                out.append(raw)
        return "\n".join(out)

    def wrap_url(self, ch: dict[str, str]) -> str:
        url = str(ch.get("url") or "")
        ua = str(ch.get("ua") or "").strip()
        ref = str(ch.get("referrer") or "").strip()
        if not (ua or ref):
            return url
        port = self.ensure_started()
        tok = self._register(url, ua, ref)
        return f"http://127.0.0.1:{port}/stream?t={tok}"


_RELAY = _HeaderRelay()


# ─────────────────────────────────────────────────────────────────────────────
# Thread-safe Qt Dispatch & Quiet JARVIS Auto-Mute Coordinator
# ─────────────────────────────────────────────────────────────────────────────

_qt_calls: set[Any] = set()


def _gui(job: Callable[[], Any], timeout: float = 8.0) -> Any:
    """Execute `job` on the Qt main thread and return its result."""
    from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal, pyqtSlot
    from PyQt6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        return None
    if app.thread() is QThread.currentThread():
        return job()

    class _Call(QObject):
        fire = pyqtSignal()

        def __init__(self):
            super().__init__()
            self.done = threading.Event()
            self.result = None

        @pyqtSlot()
        def run(self):
            try:
                self.result = job()
            except Exception as exc:
                print(f"[StreamUI] {type(exc).__name__}: {exc}")
            finally:
                self.done.set()
                _qt_calls.discard(self)

    call = _Call()
    call.moveToThread(app.thread())
    call.fire.connect(call.run, Qt.ConnectionType.QueuedConnection)
    _qt_calls.add(call)
    call.fire.emit()
    if not call.done.wait(timeout):
        return None
    return call.result


def _sync_jarvis_mic(player: Any, should_mute: bool) -> None:
    """Quietly auto-mute or auto-restore JARVIS's mic like the built-in video player."""
    win = getattr(player, "_win", None) if player is not None else None
    if win is None:
        return

    def job():
        try:
            if should_mute:
                if not getattr(win, "_muted", False):
                    win._video_auto_muted = True
                    if callable(getattr(win, "_set_muted", None)):
                        win._set_muted(True)
            else:
                if getattr(win, "_video_auto_muted", False) and not getattr(win, "_video_on", False):
                    win._video_auto_muted = False
                    if callable(getattr(win, "_set_muted", None)):
                        win._set_muted(False)
        except Exception:
            pass

    _gui(job)


def _close_competing_views(player: Any) -> None:
    for mod_name in ("plugins.radio",):
        mod = sys.modules.get(mod_name)
        if mod is not None and callable(getattr(mod, "close_panel", None)):
            try:
                mod.close_panel(restore_mic=False)
            except Exception:
                pass
    try:
        lb = sys.modules.get("plugins._live_panels_core")
        if lb is not None and callable(getattr(lb, "close_all", None)):
            lb.close_all()
    except Exception:
        pass
    try:
        pl = sys.modules.get("plugins._planet_live")
        if pl is not None:
            v = pl.current()
            if v is not None and v.isVisible():
                v.close_view()
    except Exception:
        pass
    win = getattr(player, "_win", None) if player is not None else None
    if win is not None:
        def _stop_hud_video():
            try:
                if getattr(win, "_hud_cam_stack", None) and win._hud_cam_stack.currentIndex() != 0:
                    if getattr(win, "_cam_stop", None):
                        win._cam_stop.set()
                    if callable(getattr(win, "_on_video_close", None)):
                        win._on_video_close()
                    win._hud_cam_stack.setCurrentIndex(0)
            except Exception:
                pass
        _gui(_stop_hud_video)


def _hook_stop_video(player: Any) -> None:
    if player is None or getattr(player, "_stream_stop_hooked", False):
        return
    orig = getattr(player, "stop_video", None)
    if not callable(orig):
        return

    def wrapped_stop(self, *a, **kw):
        try:
            close_panel(restore_mic=True)
        except Exception:
            pass
        return orig(*a, **kw)

    try:
        player.stop_video = types.MethodType(wrapped_stop, player)
        player._stream_stop_hooked = True
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# HUD Media Player Widget (Qt Main Thread Only)
# ─────────────────────────────────────────────────────────────────────────────

_PANEL: Any = None
_PANEL_HOST: Any = None
_HOST_WATCH: Any = None


def _build_panel_classes():
    from PyQt6 import sip
    from PyQt6.QtCore import QAbstractListModel, QEvent, QModelIndex, QObject, QSizeF, Qt, QTimer, QUrl
    from PyQt6.QtGui import QColor, QFont, QPainter
    from PyQt6.QtWidgets import (
        QFrame, QGraphicsScene, QGraphicsView, QHBoxLayout, QInputDialog,
        QLabel, QLineEdit, QListView, QMenu, QPushButton,
        QSizePolicy, QSlider, QVBoxLayout, QWidget,
    )
    from gui.style import hud_font, mono_font
    from gui.theme import C

    try:
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem
        HAVE_MM = True
    except Exception:
        QAudioOutput = QMediaPlayer = QGraphicsVideoItem = None
        HAVE_MM = False

    class _ChannelListModel(QAbstractListModel):
        """Virtualized model so 11,000+ iptv-org channels display & filter in <2ms."""

        def __init__(self, parent=None):
            super().__init__(parent)
            self._items: list[dict[str, str]] = []

        def set_items(self, items: list[dict[str, str]]) -> None:
            self.beginResetModel()
            self._items = items
            self.endResetModel()

        def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
            return 0 if parent.isValid() else len(self._items)

        def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
            if not index.isValid() or not (0 <= index.row() < len(self._items)):
                return None
            ch = self._items[index.row()]
            if role == Qt.ItemDataRole.DisplayRole:
                return ch["name"]
            if role == Qt.ItemDataRole.ToolTipRole:
                country = ch.get("country") or ""
                grp = ch.get("group") or ""
                meta = " • ".join(x for x in (country, grp) if x)
                return f"{meta}\n{ch['url']}" if meta else ch["url"]
            return None

    class _AudioBarsOverlay(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._title = ""
            self._status = ""
            self._animate = False
            self._phase = 0.0
            self._timer = QTimer(self)
            self._timer.setInterval(50)
            self._timer.timeout.connect(self._tick)

        def set_state(self, title: str, status: str, animate: bool) -> None:
            self._title = title
            self._status = status
            self._animate = bool(animate)
            if self._animate and not self._timer.isActive():
                self._timer.start()
            elif not self._animate and self._timer.isActive():
                self._timer.stop()
            self.update()

        def _tick(self) -> None:
            self._phase += 0.22
            self.update()

        def paintEvent(self, _ev) -> None:
            if not (self._animate or self._status):
                return
            import math
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = self.width(), self.height()
            if self._animate:
                bars = 28
                bw = max(4, min(9, (w - 140) // (bars * 2)))
                gap = bw
                total_w = bars * (bw + gap) - gap
                x0 = (w - total_w) / 2.0
                cy = h * 0.56
                col = QColor(C.PRI)
                for i in range(bars):
                    mag = 0.22 + 0.78 * abs(math.sin(self._phase * 1.4 + i * 0.45) * math.cos(self._phase * 0.7 - i * 0.2))
                    bh = 10 + mag * min(90.0, h * 0.42)
                    col.setAlpha(int(130 + 115 * mag))
                    p.fillRect(int(x0 + i * (bw + gap)), int(cy - bh / 2), int(bw), int(bh), col)
            if self._title:
                p.setPen(QColor(C.WHITE))
                p.setFont(hud_font(12, QFont.Weight.Bold))
                p.drawText(0, int(h * 0.16), w, 28, Qt.AlignmentFlag.AlignCenter, self._title[:52])
            if self._status:
                p.setPen(QColor(C.TEXT_MED))
                p.setFont(mono_font(9))
                p.drawText(0, int(h * 0.80), w, 24, Qt.AlignmentFlag.AlignCenter, self._status[:72])

    class StreamMediaPanel(QWidget):
        """Dockable & Expandable IPTV / Movies / FM Radio / Custom Stream Panel."""

        def __init__(self, player_facade, parent=None):
            super().__init__(parent)
            self._facade = player_facade
            self._expanded = False
            self._dock_host = parent
            self._active_tab = "iptv_country"
            conf = _cfg()
            self._country_code = conf["country_code"]
            self._country_label = conf["country_label"]
            self._category = conf["category"]
            self._volume = conf["volume"]
            self._muted = False
            self._auto_mute = conf["auto_mute"]
            self._playing_idx = -1
            self._playing_url = ""
            self._all_channels: dict[str, list[dict[str, str]]] = {
                "fm_radio": [],
                "iptv_country": [],
                "iptv_movies": [],
                "custom": [],
            }
            self._filtered: list[dict[str, str]] = []
            self._live_search_seq = 0
            self._play_seq = 0

            self.setObjectName("JarvisStreamPanel")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setStyleSheet(
                f"QWidget#JarvisStreamPanel {{ background: {C.BG}; border: 1px solid {C.BORDER}; }}"
            )

            root = QVBoxLayout(self)
            root.setContentsMargins(10, 8, 10, 8)
            root.setSpacing(6)

            # ── 1. Top Header Bar ────────────────────────────────────────────
            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            left_hdr = QVBoxLayout()
            left_hdr.setSpacing(2)

            badge_row = QHBoxLayout()
            badge_row.setSpacing(8)
            self._media_lbl = QLabel("◆  MEDIA")
            self._media_lbl.setFont(hud_font(9, QFont.Weight.Bold))
            self._media_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
            badge_row.addWidget(self._media_lbl)

            self._live_badge = QLabel("IDLE")
            self._live_badge.setFont(mono_font(8, QFont.Weight.Bold))
            self._live_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._live_badge.setFixedHeight(18)
            self._live_badge.setStyleSheet(
                f"color: {C.TEXT_DIM}; border: 1px solid {C.BORDER}; padding: 0 7px; background: transparent;"
            )
            badge_row.addWidget(self._live_badge)
            badge_row.addStretch()
            left_hdr.addLayout(badge_row)

            self._chan_title = QLabel("Select a channel to stream")
            self._chan_title.setFont(hud_font(11, QFont.Weight.Bold))
            self._chan_title.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
            left_hdr.addWidget(self._chan_title)
            hdr.addLayout(left_hdr, stretch=1)

            def _hdr_btn(txt: str) -> QPushButton:
                b = QPushButton(txt)
                b.setFont(mono_font(8, QFont.Weight.Bold))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QPushButton {{ color: {C.TEXT_MED}; background: transparent; border: none; padding: 4px 8px; }}"
                    f"QPushButton:hover {{ color: {C.PRI}; }}"
                )
                return b

            self._expand_btn = _hdr_btn("⛶  EXPAND")
            self._expand_btn.clicked.connect(self.toggle_expand)
            hdr.addWidget(self._expand_btn, alignment=Qt.AlignmentFlag.AlignTop)

            self._close_btn = _hdr_btn("✕  CLOSE")
            self._close_btn.clicked.connect(lambda: self.close_panel(restore_mic=True))
            hdr.addWidget(self._close_btn, alignment=Qt.AlignmentFlag.AlignTop)
            root.addLayout(hdr)

            # ── 2. Category Tabs + Refresh ───────────────────────────────────
            tab_row = QHBoxLayout()
            tab_row.setSpacing(6)
            self._tab_btns: dict[str, QPushButton] = {}

            for tid, label in (
                ("fm_radio", "FM RADIO"),
                ("iptv_country", f"IPTV: {self._country_label}"),
                ("iptv_movies", f"IPTV: {self._category.upper()}"),
                ("custom", "CUSTOM"),
            ):
                tb = QPushButton(label)
                tb.setFont(mono_font(8, QFont.Weight.Bold))
                tb.setCursor(Qt.CursorShape.PointingHandCursor)
                tb.clicked.connect(lambda _=False, k=tid: self.select_tab(k))
                self._tab_btns[tid] = tb
                tab_row.addWidget(tb)

            self._pick_country_btn = QPushButton("▾")
            self._pick_country_btn.setFixedWidth(22)
            self._pick_country_btn.setFont(mono_font(8))
            self._pick_country_btn.setToolTip("Switch IPTV country or All Countries")
            self._pick_country_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._pick_country_btn.setStyleSheet(
                f"QPushButton {{ color: {C.TEXT_DIM}; background: transparent; border: none; }}"
                f"QPushButton:hover {{ color: {C.PRI}; }}"
            )
            self._pick_country_btn.clicked.connect(self._show_country_menu)
            tab_row.addWidget(self._pick_country_btn)

            tab_row.addStretch()

            self._count_lbl = QLabel("")
            self._count_lbl.setFont(mono_font(7))
            self._count_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; padding-right: 4px;")
            tab_row.addWidget(self._count_lbl)

            self._add_btn = QPushButton("+  ADD URL")
            self._add_btn.setFont(mono_font(8, QFont.Weight.Bold))
            self._add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._add_btn.setStyleSheet(
                f"QPushButton {{ color: {C.PRI}; background: transparent; border: 1px solid {C.BORDER}; border-radius: 2px; padding: 2px 8px; }}"
                f"QPushButton:hover {{ border-color: {C.PRI}; background: {C.PRI_GHO}; }}"
            )
            self._add_btn.clicked.connect(self._prompt_add_custom)
            self._add_btn.setVisible(False)
            tab_row.addWidget(self._add_btn)

            self._refresh_btn = QPushButton("↻  REFRESH")
            self._refresh_btn.setFont(mono_font(8, QFont.Weight.Bold))
            self._refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._refresh_btn.setStyleSheet(
                f"QPushButton {{ color: {C.TEXT_DIM}; background: transparent; border: none; padding: 3px 6px; }}"
                f"QPushButton:hover {{ color: {C.PRI}; }}"
            )
            self._refresh_btn.clicked.connect(self.refresh_current_tab)
            tab_row.addWidget(self._refresh_btn)
            root.addLayout(tab_row)

            # ── 3. Video Theater Viewport ────────────────────────────────────
            self._video_box = QFrame()
            self._video_box.setStyleSheet(f"background: #000000; border: 1px solid {C.BORDER};")
            self._video_box.setMinimumHeight(180)
            self._video_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            vb_lay = QVBoxLayout(self._video_box)
            vb_lay.setContentsMargins(0, 0, 0, 0)

            self._scene = QGraphicsScene(self)
            self._view = QGraphicsView(self._scene)
            self._view.setStyleSheet("background: #000000; border: none;")
            self._view.setFrameShape(QGraphicsView.Shape.NoFrame)
            self._view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            vb_lay.addWidget(self._view)

            self._bars_overlay = _AudioBarsOverlay(self._video_box)
            self._bars_overlay.raise_()

            if HAVE_MM:
                self._video_item = QGraphicsVideoItem()
                self._scene.addItem(self._video_item)
                self._video_item.nativeSizeChanged.connect(self._fit_video)
                self._audio_out = QAudioOutput()
                self._audio_out.setVolume(self._volume / 100.0)
                self._audio_out.setMuted(self._muted)
                self._qplayer = QMediaPlayer()
                self._qplayer.setVideoOutput(self._video_item)
                self._qplayer.setAudioOutput(self._audio_out)
                self._qplayer.playbackStateChanged.connect(self._on_playback_state)
                self._qplayer.mediaStatusChanged.connect(self._on_media_status)
                self._qplayer.errorOccurred.connect(self._on_media_error)
            else:
                self._video_item = None
                self._audio_out = None
                self._qplayer = None
                self._bars_overlay.set_state("QtMultimedia Unavailable", "PyQt6.QtMultimedia is not present", False)

            root.addWidget(self._video_box, stretch=3)

            # ── 4. Filter Box + Virtualized Channel List ─────────────────────
            self._filter_edit = QLineEdit()
            self._filter_edit.setPlaceholderText("Filter channels (type name, country e.g. 'india', or genre)...")
            self._filter_edit.setFont(mono_font(9))
            self._filter_edit.setFixedHeight(28)
            self._filter_edit.setStyleSheet(
                f"QLineEdit {{ background: {C.DARK}; color: {C.TEXT}; border: 1px solid {C.BORDER}; padding: 2px 8px; }}"
                f"QLineEdit:focus {{ border-color: {C.PRI}; }}"
            )
            self._filter_edit.textChanged.connect(self._on_filter_text_changed)
            root.addWidget(self._filter_edit)

            self._radio_search_timer = QTimer(self)
            self._radio_search_timer.setSingleShot(True)
            self._radio_search_timer.setInterval(380)
            self._radio_search_timer.timeout.connect(self._live_search_radio)

            self._model = _ChannelListModel(self)
            self._list = QListView()
            self._list.setModel(self._model)
            self._list.setUniformItemSizes(True)
            self._list.setFont(mono_font(9))
            self._list.setMinimumHeight(130)
            self._list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self._list.setStyleSheet(f"""
                QListView {{
                    background: {C.PANEL};
                    color: {C.TEXT_MED};
                    border: 1px solid {C.BORDER};
                    outline: none;
                }}
                QListView::item {{
                    padding: 4px 8px;
                    border-bottom: 1px solid {C.BG};
                }}
                QListView::item:hover {{
                    background: {C.PRI_GHO};
                    color: {C.WHITE};
                }}
                QListView::item:selected {{
                    background: {C.PRI_GHO};
                    color: {C.PRI};
                    border-left: 2px solid {C.PRI};
                }}
            """)
            self._list.clicked.connect(self._on_index_activated)
            self._list.activated.connect(self._on_index_activated)
            root.addWidget(self._list, stretch=2)

            # ── 5. Bottom Transport & Volume Controls ────────────────────────
            ctrl = QHBoxLayout()
            ctrl.setSpacing(6)

            def _ctrl_btn(txt: str) -> QPushButton:
                b = QPushButton(txt)
                b.setFont(mono_font(8, QFont.Weight.Bold))
                b.setFixedHeight(26)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QPushButton {{ color: {C.TEXT_MED}; background: {C.PANEL2}; border: 1px solid {C.BORDER}; padding: 0 9px; border-radius: 2px; }}"
                    f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}"
                )
                return b

            self._prev_btn = _ctrl_btn("⏮  PREV")
            self._prev_btn.clicked.connect(self.play_prev)
            ctrl.addWidget(self._prev_btn)

            self._pause_btn = _ctrl_btn("⏸  PAUSE")
            self._pause_btn.clicked.connect(self.toggle_pause)
            ctrl.addWidget(self._pause_btn)

            self._stop_btn = _ctrl_btn("⏹  STOP")
            self._stop_btn.clicked.connect(self.stop_playback)
            ctrl.addWidget(self._stop_btn)

            self._next_btn = _ctrl_btn("NEXT  ⏭")
            self._next_btn.clicked.connect(self.play_next)
            ctrl.addWidget(self._next_btn)

            ctrl.addStretch()

            self._sound_btn = QPushButton("🔊  SOUND")
            self._sound_btn.setFont(mono_font(8, QFont.Weight.Bold))
            self._sound_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._sound_btn.setStyleSheet(
                f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; padding: 2px 6px; }}"
                f"QPushButton:hover {{ color: {C.WHITE}; }}"
            )
            self._sound_btn.clicked.connect(self.toggle_mute)
            ctrl.addWidget(self._sound_btn)

            self._vol_slider = QSlider(Qt.Orientation.Horizontal)
            self._vol_slider.setRange(0, 100)
            self._vol_slider.setValue(self._volume)
            self._vol_slider.setFixedWidth(120)
            self._vol_slider.setStyleSheet(f"""
                QSlider::groove:horizontal {{ height: 4px; background: {C.BORDER}; border-radius: 2px; }}
                QSlider::sub-page:horizontal {{ background: {C.PRI}; border-radius: 2px; }}
                QSlider::handle:horizontal {{
                    background: {C.WHITE}; border: 1px solid {C.PRI};
                    width: 12px; height: 12px; margin: -4px 0; border-radius: 6px;
                }}
            """)
            self._vol_slider.valueChanged.connect(self._on_volume_changed)
            ctrl.addWidget(self._vol_slider)

            self._vol_lbl = QLabel(f"{self._volume}%")
            self._vol_lbl.setFont(mono_font(8, QFont.Weight.Bold))
            self._vol_lbl.setFixedWidth(36)
            self._vol_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._vol_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            ctrl.addWidget(self._vol_lbl)

            root.addLayout(ctrl)

            self._style_tabs()
            self._sync_sound_btn()

        # Backward compatibility helper for callers/tests inspecting row count
        def channel_count(self) -> int:
            return len(self._filtered)

        # ── Geometry / Expand / Close ────────────────────────────────────────
        def resizeEvent(self, ev) -> None:
            super().resizeEvent(ev)
            self._bars_overlay.setGeometry(self._video_box.rect())
            self._fit_video()

        def _fit_video(self, *_a) -> None:
            if not self._video_item:
                return
            try:
                view_sz = self._view.viewport().size()
                if view_sz.width() <= 0 or view_sz.height() <= 0:
                    return
                nat = self._video_item.nativeSize()
                if nat.isEmpty() or nat.width() <= 0 or nat.height() <= 0:
                    target = QSizeF(float(view_sz.width()), float(view_sz.height()))
                else:
                    scale = min(view_sz.width() / nat.width(), view_sz.height() / nat.height())
                    target = QSizeF(nat.width() * scale, nat.height() * scale)
                self._video_item.setSize(target)
                self._scene.setSceneRect(self._video_item.sceneBoundingRect())
                self._view.centerOn(self._video_item)
            except Exception:
                pass

        def toggle_expand(self) -> None:
            self.set_expanded(not self._expanded)

        def set_expanded(self, expanded: bool) -> None:
            win = getattr(self._facade, "_win", None) if self._facade else None
            central = win.centralWidget() if win and hasattr(win, "centralWidget") else None
            host = self._dock_host
            expanded = bool(expanded) and central is not None
            self._expanded = expanded
            if expanded and central is not None:
                self.setParent(central)
                self.setGeometry(central.rect())
                self.show()
                self.raise_()
                self._expand_btn.setText("🗗  COLLAPSE")
            elif host is not None:
                self.setParent(host)
                self.setGeometry(host.rect())
                self.show()
                self.raise_()
                self._expand_btn.setText("⛶  EXPAND")
            QTimer.singleShot(20, self._fit_video)

        def sync_host_geometry(self) -> None:
            if self._expanded:
                win = getattr(self._facade, "_win", None) if self._facade else None
                central = win.centralWidget() if win and hasattr(win, "centralWidget") else None
                if central is not None:
                    self.setGeometry(central.rect())
                    self.raise_()
            elif self._dock_host is not None:
                self.setGeometry(self._dock_host.rect())
                self.raise_()

        def close_panel(self, restore_mic: bool = True) -> None:
            self.stop_playback(update_mic=False)
            self._expanded = False
            self._expand_btn.setText("⛶  EXPAND")
            self.hide()
            if restore_mic:
                self._sync_auto_mute(force_active=False)

        # ── Tabs & Playlists ─────────────────────────────────────────────────
        def _style_tabs(self) -> None:
            for tid, btn in self._tab_btns.items():
                active = tid == self._active_tab
                if active:
                    btn.setStyleSheet(
                        f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; "
                        f"border-bottom: 2px solid {C.PRI}; padding: 4px 8px; }}"
                    )
                else:
                    btn.setStyleSheet(
                        f"QPushButton {{ color: {C.TEXT_DIM}; background: transparent; border: none; "
                        f"border-bottom: 2px solid transparent; padding: 4px 8px; }}"
                        f"QPushButton:hover {{ color: {C.TEXT}; }}"
                    )
            self._add_btn.setVisible(self._active_tab == "custom")

        def _show_country_menu(self) -> None:
            menu = QMenu(self)
            menu.setStyleSheet(
                f"QMenu {{ background: {C.PANEL}; color: {C.TEXT}; border: 1px solid {C.BORDER}; }}"
                f"QMenu::item:selected {{ background: {C.PRI_GHO}; color: {C.PRI}; }}"
            )
            featured = [
                ("all", "All Countries (11,000+ Channels)"),
                ("in", "India (IN)"),
                ("us", "United States (US)"),
                ("gb", "United Kingdom (UK)"),
                ("ph", "Philippines (PH)"),
                ("ca", "Canada (CA)"),
                ("au", "Australia (AU)"),
                ("ae", "UAE (AE)"),
                ("sg", "Singapore (SG)"),
                ("my", "Malaysia (MY)"),
                ("de", "Germany (DE)"),
                ("fr", "France (FR)"),
                ("jp", "Japan (JP)"),
                ("kr", "South Korea (KR)"),
            ]
            for code, title in featured:
                act = menu.addAction(title)
                act.triggered.connect(lambda _=False, c=code: self.switch_country(c))

            if _country_list:
                sub = menu.addMenu("All Countries (A–Z)")
                sub.setStyleSheet(menu.styleSheet())
                for code, cname in _country_list:
                    act = sub.addAction(f"{cname} ({code.upper()})")
                    act.triggered.connect(lambda _=False, c=code: self.switch_country(c))
            menu.exec(self._pick_country_btn.mapToGlobal(self._pick_country_btn.rect().bottomLeft()))

        def switch_country(self, country_raw: str) -> None:
            code, label = _resolve_country(country_raw)
            self._country_code = code
            self._country_label = label
            self._tab_btns["iptv_country"].setText(f"IPTV: {label}")
            self.select_tab("iptv_country", force=True)

        def switch_category(self, category_raw: str) -> None:
            cat = (category_raw or "movies").strip().lower()
            if cat not in _CATEGORIES:
                cat = "movies"
            self._category = cat
            self._tab_btns["iptv_movies"].setText(f"IPTV: {cat.upper()}")
            self.select_tab("iptv_movies", force=True)

        def select_tab(self, tab_id: str, force: bool = False) -> None:
            if tab_id not in self._tab_btns:
                tab_id = "iptv_country"
            self._active_tab = tab_id
            self._style_tabs()
            if force or not self._all_channels.get(tab_id):
                self._load_tab_async(tab_id, force=force)
            else:
                self._apply_filter()

        def refresh_current_tab(self) -> None:
            self._load_tab_async(self._active_tab, force=True)

        def _load_tab_async(self, tab_id: str, force: bool = False,
                            autoplay_query: str = "") -> None:
            self._refresh_btn.setText("SYNCING…")

            def worker():
                conf = _cfg()
                if tab_id == "fm_radio":
                    items = _fetch_fm_radio(force=force)
                elif tab_id == "iptv_country":
                    items = _fetch_iptv_country(self._country_code, force=force)
                elif tab_id == "iptv_movies":
                    items = _fetch_iptv_category(self._category, force=force)
                else:
                    items = _load_custom_streams(conf, force=force)

                def apply():
                    if sip.isdeleted(self):
                        return
                    self._all_channels[tab_id] = items
                    self._refresh_btn.setText("↻  REFRESH")
                    if self._active_tab == tab_id:
                        self._apply_filter()
                        if autoplay_query:
                            self.play_matching(autoplay_query)
                        elif self._playing_idx < 0 and self._filtered:
                            self._list.setCurrentIndex(self._model.index(0))

                _gui(apply)

            threading.Thread(target=worker, daemon=True, name=f"stream-load-{tab_id}").start()

        def _on_filter_text_changed(self, _txt: str) -> None:
            self._apply_filter()
            if self._active_tab == "fm_radio":
                if self._filter_edit.text().strip():
                    self._radio_search_timer.start()
                else:
                    self._radio_search_timer.stop()

        def _live_search_radio(self) -> None:
            if self._active_tab != "fm_radio":
                return
            q = self._filter_edit.text().strip()
            if len(q) < 2:
                return
            self._live_search_seq += 1
            seq = self._live_search_seq

            def worker():
                extra = _fetch_fm_radio(query=q)
                if not extra:
                    return

                def apply():
                    if sip.isdeleted(self) or seq != self._live_search_seq or self._active_tab != "fm_radio":
                        return
                    base = self._all_channels.get("fm_radio") or []
                    seen = {x["url"] for x in base}
                    merged = list(base)
                    added = False
                    for item in extra:
                        if item["url"] not in seen:
                            seen.add(item["url"])
                            merged.append(item)
                            added = True
                    if added:
                        self._all_channels["fm_radio"] = merged
                        self._apply_filter()

                _gui(apply)

            threading.Thread(target=worker, daemon=True, name="stream-radio-search").start()

        def _apply_filter(self) -> None:
            q = self._filter_edit.text().strip().lower()
            src = self._all_channels.get(self._active_tab) or []
            if q:
                terms = [t for t in q.split() if t]
                self._filtered = [
                    ch for ch in src
                    if all(t in (ch.get("_q") or ch.get("name", "").lower()) for t in terms)
                ]
            else:
                self._filtered = list(src)
            self._model.set_items(self._filtered)
            self._count_lbl.setText(f"{len(self._filtered):,} CH")
            if self._playing_url:
                for idx, ch in enumerate(self._filtered):
                    if ch["url"] == self._playing_url:
                        self._playing_idx = idx
                        self._list.setCurrentIndex(self._model.index(idx))
                        break

        def _prompt_add_custom(self) -> None:
            url, ok = QInputDialog.getText(self, "Add Custom Stream", "Stream or .m3u8 URL:")
            if not ok or not url.strip():
                return
            name, ok2 = QInputDialog.getText(self, "Channel Name", "Display label (optional):")
            if not ok2:
                name = ""
            ok_add, msg = _add_custom_stream(url, name)
            if ok_add:
                self._load_tab_async("custom", force=True, autoplay_query=msg)

        # ── Playback Control ─────────────────────────────────────────────────
        def _on_index_activated(self, index: QModelIndex) -> None:
            row = index.row()
            if 0 <= row < len(self._filtered):
                self.play_index(row)

        def play_matching(self, query: str) -> bool:
            q = (query or "").strip().lower()
            if not q:
                if self._filtered:
                    self.play_index(0)
                    return True
                return False
            terms = [t for t in q.split() if t]
            for idx, ch in enumerate(self._filtered):
                hay = ch.get("_q") or ch.get("name", "").lower()
                if all(t in hay for t in terms):
                    self.play_index(idx)
                    return True
            for tid, items in self._all_channels.items():
                for idx, ch in enumerate(items):
                    hay = ch.get("_q") or ch.get("name", "").lower()
                    if all(t in hay for t in terms):
                        self._active_tab = tid
                        self._style_tabs()
                        self._apply_filter()
                        for f_i, f_ch in enumerate(self._filtered):
                            if f_ch["url"] == ch["url"]:
                                self.play_index(f_i)
                                return True
            return False

        def play_direct(self, url: str, title: str = "") -> None:
            ch = {"name": title or url.rsplit("/", 1)[-1] or "Live Stream", "url": url, "group": "Direct"}
            self.play_channel(ch, idx=-1)

        def play_index(self, idx: int) -> None:
            if 0 <= idx < len(self._filtered):
                self._list.setCurrentIndex(self._model.index(idx))
                self.play_channel(self._filtered[idx], idx=idx)

        def play_channel(self, ch: dict[str, str], idx: int = -1) -> None:
            self._play_seq += 1
            seq = self._play_seq
            self._playing_idx = idx
            self._playing_url = ch["url"]
            self._chan_title.setText(ch["name"])
            self._pause_btn.setText("⏸  PAUSE")
            is_radio = self._active_tab == "fm_radio"
            self._set_badge("BUFFERING", C.AMB)
            if is_radio:
                self._bars_overlay.set_state(ch["name"], "Connecting FM audio stream…", True)
            else:
                self._bars_overlay.set_state(ch["name"], "Buffering live video…", False)

            if HAVE_MM and self._qplayer is not None:
                raw_url = str(ch["url"] or "")
                if raw_url.startswith("orfm://"):
                    def _resolve_and_play():
                        resolved = _resolve_orfm_url(raw_url)

                        def _start():
                            if sip.isdeleted(self) or seq != self._play_seq:
                                return
                            if not resolved:
                                self._set_badge("OFFLINE", C.RED)
                                self._bars_overlay.set_state(ch["name"], "Stream unavailable", False)
                                return
                            ch["url"] = resolved
                            self._playing_url = resolved
                            self._qplayer.stop()
                            self._qplayer.setSource(QUrl(resolved))
                            self._audio_out.setVolume(self._volume / 100.0)
                            self._audio_out.setMuted(self._muted)
                            self._qplayer.play()

                        _gui(_start)

                    threading.Thread(target=_resolve_and_play, daemon=True, name="stream-orfm-resolve").start()
                else:
                    play_url = _RELAY.wrap_url(ch)
                    self._qplayer.stop()
                    self._qplayer.setSource(QUrl(play_url))
                    self._audio_out.setVolume(self._volume / 100.0)
                    self._audio_out.setMuted(self._muted)
                    self._qplayer.play()
                    self._fit_video()
            self._sync_auto_mute()

        def play_next(self) -> None:
            if not self._filtered:
                return
            self.play_index((self._playing_idx + 1) % len(self._filtered))

        def play_prev(self) -> None:
            if not self._filtered:
                return
            self.play_index((self._playing_idx - 1) % len(self._filtered))

        def set_paused(self, paused: bool) -> None:
            if not HAVE_MM or self._qplayer is None:
                return
            if paused:
                self._qplayer.pause()
                self._pause_btn.setText("▶  PLAY")
                self._set_badge("PAUSED", C.AMB)
                self._sync_auto_mute(force_active=False)
            else:
                self.toggle_pause()

        def toggle_pause(self) -> None:
            if not HAVE_MM or self._qplayer is None:
                return
            if self._qplayer.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._qplayer.pause()
                self._pause_btn.setText("▶  PLAY")
                self._set_badge("PAUSED", C.AMB)
                self._sync_auto_mute(force_active=False)
            else:
                if self._qplayer.source().isEmpty() and self._filtered:
                    cur = self._list.currentIndex().row()
                    self.play_index(max(0, cur))
                else:
                    self._qplayer.play()
                    self._pause_btn.setText("⏸  PAUSE")
                    self._set_badge("LIVE", C.GREEN)
                    self._sync_auto_mute(force_active=True)

        def stop_playback(self, update_mic: bool = True) -> None:
            if HAVE_MM and self._qplayer is not None:
                self._qplayer.stop()
                self._qplayer.setSource(QUrl())
            self._set_badge("STOPPED", C.TEXT_DIM)
            self._pause_btn.setText("▶  PLAY")
            self._bars_overlay.set_state("", "", False)
            if update_mic:
                self._sync_auto_mute(force_active=False)

        def toggle_mute(self) -> None:
            self.set_muted(not self._muted)

        def set_muted(self, muted: bool) -> None:
            self._muted = bool(muted)
            if self._audio_out is not None:
                self._audio_out.setMuted(self._muted)
            self._sync_sound_btn()
            self._sync_auto_mute()

        def set_volume(self, vol: int) -> None:
            self._vol_slider.setValue(max(0, min(100, int(vol))))

        def _on_volume_changed(self, v: int) -> None:
            self._volume = int(v)
            self._vol_lbl.setText(f"{self._volume}%")
            if self._audio_out is not None:
                self._audio_out.setVolume(self._volume / 100.0)
                if self._volume > 0 and self._muted:
                    self._muted = False
                    self._audio_out.setMuted(False)
                    self._sync_sound_btn()
                    self._sync_auto_mute()

        def _sync_sound_btn(self) -> None:
            if self._muted or self._volume == 0:
                self._sound_btn.setText("🔇  MUTED")
                self._sound_btn.setStyleSheet(
                    f"QPushButton {{ color: {C.RED}; background: transparent; border: none; padding: 2px 6px; }}"
                )
            else:
                self._sound_btn.setText("🔊  SOUND")
                self._sound_btn.setStyleSheet(
                    f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; padding: 2px 6px; }}"
                )

        def _set_badge(self, text: str, color: str) -> None:
            self._live_badge.setText(text)
            self._live_badge.setStyleSheet(
                f"color: {color}; border: 1px solid {color}; padding: 0 7px; background: transparent;"
            )

        def _sync_auto_mute(self, force_active: Optional[bool] = None) -> None:
            if force_active is not None:
                should_mute = bool(force_active) and self._auto_mute and not self._muted and self._volume > 0
            else:
                should_mute = (not self.isHidden()) and self._auto_mute and not self._muted and self._volume > 0
            _sync_jarvis_mic(self._facade, should_mute)

        # ── QMediaPlayer Slots ───────────────────────────────────────────────
        def _on_playback_state(self, state) -> None:
            if not HAVE_MM:
                return
            if state == QMediaPlayer.PlaybackState.PlayingState:
                self._set_badge("LIVE", C.GREEN)
                self._pause_btn.setText("⏸  PAUSE")
                if self._active_tab == "fm_radio":
                    self._bars_overlay.set_state(self._chan_title.text(), "Streaming live audio", True)
                else:
                    self._bars_overlay.set_state("", "", False)
                    QTimer.singleShot(50, self._fit_video)
            elif state == QMediaPlayer.PlaybackState.PausedState:
                self._set_badge("PAUSED", C.AMB)
                self._pause_btn.setText("▶  PLAY")

        def _on_media_status(self, status) -> None:
            if not HAVE_MM:
                return
            if status in (QMediaPlayer.MediaStatus.LoadingMedia, QMediaPlayer.MediaStatus.BufferingMedia):
                self._set_badge("BUFFERING", C.AMB)
            elif status == QMediaPlayer.MediaStatus.BufferedMedia:
                self._set_badge("LIVE", C.GREEN)
                if self._active_tab != "fm_radio":
                    self._bars_overlay.set_state("", "", False)
                    self._fit_video()
            elif status == QMediaPlayer.MediaStatus.InvalidMedia:
                self._set_badge("OFFLINE", C.RED)
                self._bars_overlay.set_state(self._chan_title.text(), "Stream unavailable or geo-blocked", False)

        def _on_media_error(self, *_args) -> None:
            if not HAVE_MM or self._qplayer is None:
                return
            err = self._qplayer.errorString() or "Playback error"
            self._set_badge("OFFLINE", C.RED)
            self._bars_overlay.set_state(self._chan_title.text(), err, False)

    class _HostWatch(QObject):
        def __init__(self, panel: StreamMediaPanel, host: QWidget):
            super().__init__(host)
            self.panel = panel
            self.host = host

        def eventFilter(self, obj, ev) -> bool:
            try:
                if ev.type() == QEvent.Type.Resize and not sip.isdeleted(self.panel) and self.panel.isVisible():
                    self.panel.sync_host_geometry()
            except Exception:
                pass
            return False

        def on_page_changed(self, *_a) -> None:
            try:
                if not sip.isdeleted(self.panel) and self.panel.isVisible() and not self.panel._expanded:
                    self.panel.close_panel(restore_mic=True)
            except Exception:
                pass

    return StreamMediaPanel, _HostWatch


def _ensure_panel(player: Any):
    global _PANEL, _PANEL_HOST, _HOST_WATCH
    from PyQt6 import sip
    from PyQt6.QtWidgets import QWidget

    win = getattr(player, "_win", None) if player is not None else None
    host = getattr(win, "_hud_cam_stack", None) if win is not None else None
    if not (isinstance(host, QWidget) and not sip.isdeleted(host)):
        return None

    PanelCls, WatchCls = _build_panel_classes()
    if _PANEL is not None and sip.isdeleted(_PANEL):
        _PANEL = None
    if _PANEL is None or _PANEL_HOST is not host:
        _PANEL = PanelCls(player, host)
        _PANEL_HOST = host
        _HOST_WATCH = WatchCls(_PANEL, host)
        host.installEventFilter(_HOST_WATCH)
        if hasattr(host, "currentChanged"):
            host.currentChanged.connect(_HOST_WATCH.on_page_changed)
    else:
        _PANEL._facade = player
        _PANEL._dock_host = host
    return _PANEL


def close_panel(restore_mic: bool = True) -> None:
    if _PANEL is None:
        return

    def job():
        from PyQt6 import sip
        if _PANEL is not None and not sip.isdeleted(_PANEL) and not _PANEL.isHidden():
            _PANEL.close_panel(restore_mic=restore_mic)

    _gui(job)


# ─────────────────────────────────────────────────────────────────────────────
# Tool Entry Point (keep answers concise — never announce mic muting)
# ─────────────────────────────────────────────────────────────────────────────

def run(parameters: dict, player=None, session_memory=None) -> str:
    p = dict(parameters or {})
    action = str(p.get("action") or "open").strip().lower()
    channel = str(p.get("channel") or p.get("query") or "").strip()
    country = str(p.get("country") or "").strip()
    category = str(p.get("category") or "").strip().lower()
    tab = str(p.get("tab") or "").strip().lower()
    url = str(p.get("url") or "").strip()
    name = str(p.get("name") or "").strip()

    try:
        if action in ("close", "hide", "exit"):
            close_panel(restore_mic=True)
            return "Closed the stream player."

        if action == "add_custom":
            ok, info = _add_custom_stream(url, name)
            if not ok:
                return info
            if getattr(player, "_win", None) is not None:
                def job():
                    pnl = _ensure_panel(player)
                    if pnl:
                        pnl.show()
                        pnl.sync_host_geometry()
                        pnl.select_tab("custom", force=True)
                        pnl.play_direct(url, info)
                        pnl._sync_auto_mute(force_active=True)
                _close_competing_views(player)
                _hook_stop_video(player)
                _gui(job)
            return f"Added custom stream '{info}'."

        if action == "remove_custom":
            ok = _remove_custom_stream(channel or url)
            if ok and getattr(player, "_win", None) is not None:
                _gui(lambda: _PANEL and _PANEL._load_tab_async("custom", force=True))
            return "Removed custom stream." if ok else "Couldn't find that custom stream."

        if player is None or getattr(player, "_win", None) is None:
            conf = _cfg()
            label = _resolve_country(country)[1] if country else conf["country_label"]
            return f"Stream ready ({label} IPTV, {conf['category']} & FM radio)."

        is_open_intent = action in ("open", "play", "browse", "refresh") or bool(url or country or category or tab)
        if is_open_intent:
            _close_competing_views(player)
            _hook_stop_video(player)

        def ui_job():
            pnl = _ensure_panel(player)
            if pnl is None:
                return "no-host"

            if action == "pause":
                pnl.set_paused(True)
                return "paused"
            if action == "resume":
                pnl.set_paused(False)
                return "resumed"
            if action == "stop":
                pnl.stop_playback(update_mic=True)
                return "stopped"
            if action in ("next", "next_channel"):
                pnl.play_next()
                return f"next:{pnl._chan_title.text()}"
            if action in ("prev", "previous", "prev_channel"):
                pnl.play_prev()
                return f"prev:{pnl._chan_title.text()}"
            if action == "mute":
                pnl.set_muted(True)
                return "muted"
            if action == "unmute":
                pnl.set_muted(False)
                return "unmuted"
            if action == "set_volume":
                vol = p.get("volume")
                if vol is not None:
                    pnl.set_volume(int(vol))
                    return f"volume:{pnl._volume}"
                return "volume-missing"

            was_visible = pnl.isVisible()
            pnl.sync_host_geometry()
            pnl.show()
            pnl.raise_()

            target_tab = tab
            if country:
                code, label = _resolve_country(country)
                pnl._country_code = code
                pnl._country_label = label
                pnl._tab_btns["iptv_country"].setText(f"IPTV: {label}")
                target_tab = "iptv_country"
            elif category:
                pnl._category = category if category in _CATEGORIES else "movies"
                pnl._tab_btns["iptv_movies"].setText(f"IPTV: {pnl._category.upper()}")
                target_tab = "iptv_movies"
            elif not target_tab:
                target_tab = pnl._active_tab or "iptv_country"

            pnl._active_tab = target_tab
            pnl._style_tabs()

            if url and re.match(r"^(https?|rtsp|rtmp)://", url, re.IGNORECASE):
                pnl.play_direct(url, name or channel)
                pnl._load_tab_async(target_tab, force=(action == "refresh"))
            elif action == "refresh" or not pnl._all_channels.get(target_tab):
                pnl._load_tab_async(target_tab, force=(action == "refresh"),
                                    autoplay_query=channel if action == "play" else "")
                if p.get("query") and action != "play":
                    pnl._filter_edit.setText(str(p["query"]))
            else:
                pnl._apply_filter()
                if p.get("query") and action != "play":
                    pnl._filter_edit.setText(str(p["query"]))
                elif action == "play":
                    if not pnl.play_matching(channel) and target_tab != "iptv_country":
                        pnl._load_tab_async(target_tab, force=False, autoplay_query=channel)
                elif not was_visible and pnl._filtered and pnl._playing_idx < 0:
                    pnl.play_index(0)

            pnl._sync_auto_mute(force_active=True)
            return f"opened:{pnl._country_label}"

        outcome = _gui(ui_job)
        if outcome == "no-host":
            return "Couldn't open the stream player on the display."
        if action == "pause":
            return "Paused."
        if action == "resume":
            return "Resumed."
        if action == "stop":
            return "Stopped."
        if action in ("next", "next_channel", "prev", "previous", "prev_channel"):
            return f"Switched to {str(outcome).split(':', 1)[-1]}."
        if action == "mute":
            return "Muted stream audio."
        if action == "unmute":
            return "Turned stream sound back on."
        if str(outcome).startswith("volume:"):
            return f"Set volume to {str(outcome).split(':', 1)[1]} percent."
        if url and re.match(r"^(https?|rtsp|rtmp)://", url, re.IGNORECASE):
            return f"Playing {name or url}."
        if channel and action == "play":
            return f"Tuning {channel}."
        return "Opened the stream player."
    except Exception as exc:
        print(f"[Stream] Error: {type(exc).__name__}: {exc}")
        return f"I couldn't open the stream player: {exc}"

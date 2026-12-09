"""
plugins/radio.py — Circular J.A.R.V.I.S RADIO HUD Plugin for JARVIS.

Provides global live FM & internet radio discovery via Radio-Browser
(1,500+ top stations + live online search by station name, country, or genre,
with local cache + persistent favorites + offline curated fallback), rendered
in a circular holographic tuner UI on the central HUD:
  • Header:    AUDIO CORE // MARK LX   |   AUDIO CORE ONLINE + EXPAND / CLOSE
  • Left:      FREQ. DIRECTIVE live search, FAVORITES / QUICK ACCESS, STATIONS / SPECTRUM
  • Center:    Rotating QPainter tuner dial, compass ticks, needle, live waveform
  • Right:     OUTPUT 43% volume gauge + slider, SYSTEM STATUS, 01–04 diagnostics
  • Bottom:    |<  ▶  ||  >|  transport rings, STOP / ARRAY, SIGNAL / CODEC / COUNTRY

Quietly auto-mutes JARVIS's microphone when open with sound active (matching
the built-in video player) and restores it on mute, pause, stop, close, or F4.
"""
from __future__ import annotations

import json
import math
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

_NS = "radio"
try:
    from core.paths import data_dir as _data_dir
except ImportError:
    _data_dir = lambda: Path(__file__).resolve().parent.parent

BASE_DIR = _data_dir()
CACHE_FILE = BASE_DIR / "memory" / "radio_cache.json"
FAVS_FILE = BASE_DIR / "memory" / "radio_favorites.json"

_RB_HOSTS = (
    "https://de1.api.radio-browser.info",
    "https://fr1.api.radio-browser.info",
    "https://nl1.api.radio-browser.info",
)
_UA = "JARVIS-Radio/1.0 (desktop-assistant)"
_CACHE_TTL = 6 * 3600

_DEFAULT_STATIONS: list[dict[str, Any]] = [
    {"name": "FIP Nationale", "url": "https://icecast.radiofrance.fr/fip-midfi.mp3", "country": "FRANCE", "codec": "MP3", "bitrate": 128, "tags": "eclectic,jazz"},
    {"name": "France Info", "url": "https://icecast.radiofrance.fr/franceinfo-midfi.mp3", "country": "FRANCE", "codec": "MP3", "bitrate": 128, "tags": "news"},
    {"name": "France Culture", "url": "https://icecast.radiofrance.fr/franceculture-midfi.mp3", "country": "FRANCE", "codec": "MP3", "bitrate": 128, "tags": "culture,talk"},
    {"name": "Radio Paradise Main", "url": "https://stream.radioparadise.com/aac-128", "country": "USA", "codec": "AAC", "bitrate": 128, "tags": "rock,eclectic"},
    {"name": "SomaFM Groove Salad", "url": "https://ice1.somafm.com/groovesalad-128-mp3", "country": "USA", "codec": "MP3", "bitrate": 128, "tags": "ambient,chill"},
    {"name": "SomaFM Drone Zone", "url": "https://ice1.somafm.com/dronezone-128-mp3", "country": "USA", "codec": "MP3", "bitrate": 128, "tags": "ambient,space"},
    {"name": "SomaFM DEF CON Radio", "url": "https://ice1.somafm.com/defcon-128-mp3", "country": "USA", "codec": "MP3", "bitrate": 128, "tags": "electronic"},
    {"name": "SomaFM Lush", "url": "https://ice1.somafm.com/lush-128-mp3", "country": "USA", "codec": "MP3", "bitrate": 128, "tags": "electronic,vocals"},
    {"name": "Classic FM UK", "url": "https://media-ice.musicradio.com/ClassicFMMP3", "country": "UK", "codec": "MP3", "bitrate": 128, "tags": "classical"},
    {"name": "Jazz24 Seattle", "url": "https://live.wostreaming.net/direct/ppm-jazz24mp3-ibc1", "country": "USA", "codec": "MP3", "bitrate": 128, "tags": "jazz"},
    {"name": "BBC World Service", "url": "https://stream.live.vc.bbcmedia.co.uk/bbc_world_service", "country": "UK", "codec": "MP3", "bitrate": 96, "tags": "news"},
    {"name": "Nightwave Plaza", "url": "https://radio.plaza.one/mp3", "country": "GLOBAL", "codec": "MP3", "bitrate": 128, "tags": "vaporwave,synth"},
]


# ─────────────────────────────────────────────────────────────────────────────
# Plugin Metadata & Settings
# ─────────────────────────────────────────────────────────────────────────────

PLUGIN = {
    "level": "basic",
    "starts_on": True,
    "label": "JARVIS Radio HUD",
    "summary": "Circular HUD tuner for global live FM & internet radio stations with favorites and waveform analyzer.",
    "setup": [
        "No API key required — searches global stations via Radio-Browser.",
        "Say: \"Open radio\", \"Play jazz radio\", \"Next station\", \"Add to favorites\", or \"Close it\".",
    ],
    "name": "radio",
    "brief": (
        "Opens the circular J.A.R.V.I.S RADIO HUD tuner and searches, plays, pauses, stops, "
        "favorites, or switches global FM/internet radio stations."
    ),
    "description": (
        "Opens and controls the circular J.A.R.V.I.S RADIO HUD tuner (1,500+ global FM & internet radio "
        "stations, live search by name/country/genre, favorites, waveform analyzer, and playback transport). "
        "Use action='open' to show the tuner, action='play' with 'station'/'query'/'country'/'genre' "
        "to tune a station, action='search' to load matching stations, action='favorite'/'unfavorite' "
        "to bookmark the active station, action='next'/'prev'/'pause'/'resume'/'stop'/'mute'/'unmute'/"
        "'set_volume'/'refresh'/'close' for playback and HUD control."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "'open' open radio HUD, 'play' find and play a station, 'search' search stations, "
                    "'pause', 'resume', 'stop', 'next', 'prev', 'favorite', 'unfavorite', "
                    "'mute', 'unmute', 'set_volume', 'refresh', or 'close'."
                ),
                "enum": [
                    "open", "play", "search", "pause", "resume", "stop",
                    "next", "prev", "favorite", "unfavorite",
                    "mute", "unmute", "set_volume", "refresh", "close",
                ],
            },
            "station": {
                "type": "STRING",
                "description": "Station name to play or search for (e.g. 'Mirchi', 'Club FM', 'FIP', 'BBC').",
            },
            "query": {
                "type": "STRING",
                "description": "Free-text search / filter term across station names, countries, and genres.",
            },
            "country": {
                "type": "STRING",
                "description": "Optional country filter (e.g. 'India', 'France', 'United States').",
            },
            "genre": {
                "type": "STRING",
                "description": "Optional music/genre tag (e.g. 'jazz', 'rock', 'news', 'malayalam', 'lofi').",
            },
            "volume": {
                "type": "INTEGER",
                "description": "Output volume 0..100.",
            },
        },
        "required": [],
    },
}

PLUGIN_SETTINGS = {
    "namespace": _NS,
    "title": "📻  J.A.R.V.I.S RADIO HUD",
    "fields": [
        {
            "key": "default_country",
            "label": "Preferred country for default station directory (blank = global + India blend)",
            "type": "text",
            "placeholder": "e.g. India, France, United States (blank = global top)",
        },
        {
            "key": "default_volume",
            "label": "Initial output volume (%)",
            "type": "text",
            "placeholder": "43",
            "default": "43",
        },
        {
            "key": "auto_mute",
            "label": "Auto-mute JARVIS microphone when radio audio is on",
            "type": "toggle",
            "default": True,
        },
    ],
}


def _cfg() -> dict[str, Any]:
    stored = get_plugin_config(_NS) or {}
    try:
        vol = max(0, min(100, int(stored.get("default_volume") or 43)))
    except (TypeError, ValueError):
        vol = 43
    am = stored.get("auto_mute")
    if am is None:
        am = True
    elif not isinstance(am, bool):
        am = str(am).strip().lower() not in ("0", "false", "no", "off")
    return {
        "country": str(stored.get("default_country") or "").strip(),
        "volume": vol,
        "auto_mute": bool(am),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Station Directory, Live Search & Favorites Persistence
# ─────────────────────────────────────────────────────────────────────────────

def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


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


def _normalize_stations(raw_list: list[dict[str, Any]], limit: int = 2000) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in raw_list:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url_resolved") or row.get("url") or "").strip()
        name = str(row.get("name") or "").strip()
        if not url or not name or url in seen or not re.match(r"^https?://", url, re.IGNORECASE):
            continue
        seen.add(url)
        try:
            br = int(row.get("bitrate") or 0)
        except (TypeError, ValueError):
            br = 0
        country = (str(row.get("country") or row.get("countrycode") or "GLOBAL").strip() or "GLOBAL").upper()[:28]
        state = str(row.get("state") or "").strip()[:32]
        codec = (str(row.get("codec") or "MP3").strip() or "MP3").upper()[:10]
        tags = str(row.get("tags") or "")[:90]
        lang = str(row.get("language") or "")[:40]
        ok_flag = 1 if row.get("lastcheckok", 1) else 0
        out.append({
            "name": name[:64],
            "url": url,
            "country": country,
            "state": state,
            "codec": codec,
            "bitrate": br,
            "tags": tags,
            "ok": ok_flag,
            "_q": f"{name} {country} {state} {tags} {lang} {codec}".lower(),
        })
        if len(out) >= limit:
            break
    # Prioritize online-verified stations first while keeping all regional entries
    out.sort(key=lambda s: -int(s.get("ok", 1)))
    return out


_dir_lock = threading.Lock()
_dir_cache: dict[str, Any] = {}


def _rb_get(path: str, timeout: float = 12.0) -> list[dict[str, Any]]:
    for host in _RB_HOSTS:
        try:
            req = urllib.request.Request(host + path, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, list) and data:
                return data
        except Exception:
            continue
    return []


def fetch_countries(force: bool = False) -> list[tuple[str, int]]:
    """Return list of (country_name, station_count) from Radio-Browser (cached 7 days)."""
    now = time.time()
    with _dir_lock:
        if not _dir_cache:
            disk = _load_json(CACHE_FILE, {})
            if isinstance(disk, dict):
                _dir_cache.update(disk)
        hit = _dir_cache.get("v3|countries")
        if not force and isinstance(hit, dict) and (now - float(hit.get("ts") or 0)) < 7 * 86400:
            rows = hit.get("items") or []
            if rows:
                return [(str(c), int(n)) for c, n in rows]

    raw = _rb_get("/json/countries?order=stationcount&reverse=true", timeout=10.0)
    out: list[tuple[str, int]] = []
    seen: set[str] = set()
    for row in raw:
        cname = str(row.get("name") or "").strip()
        if not cname or cname.lower() in seen:
            continue
        seen.add(cname.lower())
        try:
            cnt = int(row.get("stationcount") or 0)
        except (TypeError, ValueError):
            cnt = 0
        if cnt > 0:
            out.append((cname, cnt))
    if out:
        with _dir_lock:
            _dir_cache["v3|countries"] = {"ts": now, "items": out}
            _save_json(CACHE_FILE, _dir_cache)
        return out
    return [
        ("India", 806), ("The United States Of America", 4000), ("France", 2000),
        ("United Kingdom", 1500), ("Germany", 3000), ("United Arab Emirates", 80),
        ("Canada", 800), ("Australia", 500), ("Japan", 300),
    ]


def _fetch_orfm_directory(force: bool = False) -> list[dict[str, Any]]:
    """Fetch Indian & Kerala FM directory (~760+ stations) from onlineradiofm.in (cached 7 days)."""
    import concurrent.futures
    now = time.time()
    with _dir_lock:
        if not _dir_cache:
            disk = _load_json(CACHE_FILE, {})
            if isinstance(disk, dict):
                _dir_cache.update(disk)
        hit = _dir_cache.get("v4|orfm:dir")
        if not force and isinstance(hit, dict) and (now - float(hit.get("ts") or 0)) < 7 * 86400:
            items = hit.get("items") or []
            if items:
                return list(items)

    slug_re = re.compile(r'href=["\'](?:https?://onlineradiofm\.in/)?stations/([a-z0-9-]+)["\'][^>]*>(.*?)</a>', re.I | re.S)
    tag_re = re.compile(r"<[^>]+>")

    def _scrape(url: str) -> list[tuple[str, str]]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/128.0"})
            with urllib.request.urlopen(req, timeout=10.0, context=_ssl_context()) as resp:
                html = resp.read().decode("utf-8", errors="replace")
            found = []
            for m in slug_re.finditer(html):
                slug = m.group(1).strip().lower()
                title = " ".join(tag_re.sub(" ", m.group(2)).split())
                if slug and title and title.lower() != "india":
                    found.append((slug, title))
            return found
        except Exception:
            return []

    kerala_slugs: set[str] = set()
    stations_by_slug: dict[str, str] = {}
    urls = ["https://onlineradiofm.in/kerala"] + [
        f"https://onlineradiofm.in/stations?page={p}" if p > 1 else "https://onlineradiofm.in/stations"
        for p in range(1, 18)
    ]
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(_scrape, urls))
        for slug, title in results[0]:
            kerala_slugs.add(slug)
            stations_by_slug.setdefault(slug, title)
        for page_rows in results[1:]:
            for slug, title in page_rows:
                stations_by_slug.setdefault(slug, title)
    except Exception:
        pass

    out: list[dict[str, Any]] = []
    for slug, title in stations_by_slug.items():
        is_kl = slug in kerala_slugs
        state = "Kerala" if is_kl else ""
        tags = "kerala,malayalam,fm,india" if is_kl else "fm,india"
        out.append({
            "name": title[:64],
            "url": f"orfm://{slug}",
            "country": "INDIA",
            "state": state,
            "codec": "FM",
            "bitrate": 128,
            "tags": tags,
            "ok": 1,
            "_q": f"{title} india {state} {tags} {slug.replace('-', ' ')}".lower(),
        })
    if out:
        with _dir_lock:
            _dir_cache["v4|orfm:dir"] = {"ts": now, "items": out}
            _save_json(CACHE_FILE, _dir_cache)
    return out


def resolve_orfm_url(url_or_ref: str) -> str:
    """Resolve an `orfm://<slug>` reference from onlineradiofm.in to its live audio URL."""
    raw_ref = str(url_or_ref or "").strip()
    if not raw_ref.startswith("orfm://"):
        return raw_ref
    slug = raw_ref[7:].strip("/")
    if not slug:
        return ""
    ckey = f"v4|orfm_url:{slug}"
    now = time.time()
    with _dir_lock:
        hit = _dir_cache.get(ckey)
        if isinstance(hit, dict) and (now - float(hit.get("ts") or 0)) < 12 * 3600 and hit.get("url"):
            return str(hit["url"])
    try:
        req = urllib.request.Request(
            f"https://onlineradiofm.in/stations/{slug}",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/128.0"},
        )
        with urllib.request.urlopen(req, timeout=10.0, context=_ssl_context()) as resp:
            html = resp.read().decode("utf-8", errors="replace")
        m = re.search(r'var\s+FILE\s*=\s*["\']([^"\']+)["\']', html)
        if m:
            resolved = re.sub(r'^https?://vobook\.ru/(?=https?://)', '', m.group(1).strip(), flags=re.I)
            if re.match(r"^https?://", resolved, re.I):
                with _dir_lock:
                    _dir_cache[ckey] = {"ts": now, "url": resolved}
                    _save_json(CACHE_FILE, _dir_cache)
                return resolved
    except Exception:
        pass
    return ""


def fetch_stations(query: str = "", country: str = "", genre: str = "",
                   force: bool = False) -> list[dict[str, Any]]:
    """Fetch global + country/state/tag stations + Indian FM directory with local cache."""
    conf = _cfg()
    cty = (country or "").strip()
    tag = (genre or "").strip()
    q = (query or "").strip()
    if cty.lower() in ("all", "all countries", "global", "*"):
        cty = ""
    elif not (cty or tag or q) and conf["country"]:
        cty = conf["country"]

    cache_key = f"v4|q={q.lower()}|c={cty.lower()}|t={tag.lower()}"
    now = time.time()
    with _dir_lock:
        if not _dir_cache:
            disk = _load_json(CACHE_FILE, {})
            if isinstance(disk, dict):
                _dir_cache.update(disk)
        hit = _dir_cache.get(cache_key)
        if not force and isinstance(hit, dict) and (now - float(hit.get("ts") or 0)) < _CACHE_TTL:
            if hit.get("items"):
                return list(hit["items"])

    raw_rows: list[dict[str, Any]] = []
    if q or cty or tag:
        base_params: dict[str, str] = {
            "limit": "2000" if (cty and not q and not tag) else "500",
            "order": "clickcount",
            "reverse": "true",
        }
        if cty:
            base_params["country"] = cty
        if tag:
            base_params["tag"] = tag

        p_main = dict(base_params)
        if q:
            p_main["name"] = q
        raw_rows.extend(_rb_get("/json/stations/search?" + urllib.parse.urlencode(p_main), timeout=12.0))

        if q:
            for extra_key in ("state", "tag", "language"):
                p_extra = dict(base_params)
                p_extra["limit"] = "300"
                p_extra[extra_key] = q
                raw_rows.extend(_rb_get("/json/stations/search?" + urllib.parse.urlencode(p_extra), timeout=8.0))
            if not cty:
                raw_rows.extend(_rb_get(
                    "/json/stations/search?" + urllib.parse.urlencode(
                        {"limit": "400", "order": "clickcount", "reverse": "true", "country": q}
                    ), timeout=8.0
                ))
    else:
        raw_rows.extend(_rb_get("/json/stations/topclick/1500", timeout=14.0))

    stations = _normalize_stations(raw_rows, limit=2000)

    # Merge onlineradiofm.in Indian & Kerala FM directory when browsing global/India or searching
    if not cty or "india" in cty.lower():
        orfm = _fetch_orfm_directory(force=force)
        if q or tag:
            terms = [t for t in f"{q} {tag}".lower().split() if t]
            orfm = [s for s in orfm if all(t in s.get("_q", "") for t in terms)]
        if orfm:
            seen_names = {re.sub(r"[^a-z0-9]+", "", s["name"].lower()) for s in stations}
            merged = list(orfm)
            for s in stations:
                k = re.sub(r"[^a-z0-9]+", "", s["name"].lower())
                if k not in seen_names or s["url"].startswith("http"):
                    merged.append(s)
            # Deduplicate exact URLs while keeping onlineradiofm Kerala/India hits accessible
            seen_u: set[str] = set()
            uniq: list[dict[str, Any]] = []
            for s in merged:
                if s["url"] not in seen_u:
                    seen_u.add(s["url"])
                    uniq.append(s)
            stations = uniq

    if stations:
        with _dir_lock:
            _dir_cache[cache_key] = {"ts": now, "items": stations}
            _save_json(CACHE_FILE, _dir_cache)
        return stations

    items = _normalize_stations(_DEFAULT_STATIONS)
    if q or cty or tag:
        ql, cl, tl = q.lower(), cty.lower(), tag.lower()
        filtered = [
            s for s in items
            if (not ql or ql in s["_q"])
            and (not cl or cl in s["country"].lower())
            and (not tl or tl in s["tags"].lower())
        ]
        if filtered:
            return filtered
    return items


def load_favorites() -> list[dict[str, Any]]:
    data = _load_json(FAVS_FILE, None)
    if isinstance(data, list) and data:
        return _normalize_stations(data)
    return _normalize_stations(_DEFAULT_STATIONS[:3])


def save_favorite(station: dict[str, Any], remove: bool = False) -> list[dict[str, Any]]:
    favs = load_favorites()
    url = str(station.get("url") or "")
    if not url:
        return favs
    favs = [f for f in favs if f.get("url") != url]
    if not remove:
        favs.insert(0, station)
    _save_json(FAVS_FILE, favs)
    return favs


# ─────────────────────────────────────────────────────────────────────────────
# Thread-safe Qt Dispatch & Quiet Auto-Mute Coordinator
# ─────────────────────────────────────────────────────────────────────────────

_qt_calls: set[Any] = set()


def _gui(job: Callable[[], Any], timeout: float = 8.0) -> Any:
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
                print(f"[RadioUI] {type(exc).__name__}: {exc}")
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
    for mod_name in ("plugins.stream",):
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
    if player is None or getattr(player, "_radio_stop_hooked", False):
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
        player._radio_stop_hooked = True
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
# Circular J.A.R.V.I.S RADIO HUD Widget (Qt Main Thread Only)
# ─────────────────────────────────────────────────────────────────────────────

_PANEL: Any = None
_PANEL_HOST: Any = None
_HOST_WATCH: Any = None


def _build_radio_classes():
    from PyQt6 import sip
    from PyQt6.QtCore import QAbstractListModel, QEvent, QModelIndex, QObject, QPointF, QRectF, Qt, QTimer, QUrl
    from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
    from PyQt6.QtWidgets import (
        QComboBox, QCompleter, QFrame, QHBoxLayout, QInputDialog, QLabel,
        QLineEdit, QListView, QListWidget, QListWidgetItem, QPushButton,
        QSizePolicy, QSlider, QVBoxLayout, QWidget,
    )
    from gui.style import hud_font, mono_font
    from gui.theme import C, APP_VERSION

    try:
        from PyQt6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
        HAVE_MM = True
    except Exception:
        QAudioOutput = QMediaMetaData = QMediaPlayer = None
        HAVE_MM = False

    class _StationListModel(QAbstractListModel):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._items: list[dict[str, Any]] = []

        def set_items(self, items: list[dict[str, Any]]) -> None:
            self.beginResetModel()
            self._items = items
            self.endResetModel()

        def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
            return 0 if parent.isValid() else len(self._items)

        def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
            if not index.isValid() or not (0 <= index.row() < len(self._items)):
                return None
            st = self._items[index.row()]
            if role == Qt.ItemDataRole.DisplayRole:
                return st["name"]
            if role == Qt.ItemDataRole.ToolTipRole:
                return f"{st['country']} • {st['codec']} {st['bitrate']} kbps\n{st['url']}"
            return None

    class _CircularDialWidget(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.setMinimumSize(260, 260)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self._station_name = "READY"
            self._status_text = "STANDBY"
            self._sub_text = "Select a station or ask JARVIS"
            self._timer_text = "--:-- / ∞"
            self._playing = False
            self._buffering = False
            self._target_angle = -60.0
            self._needle_angle = -60.0
            self._phase = 0.0
            self._timer = QTimer(self)
            self._timer.setInterval(45)
            self._timer.timeout.connect(self._tick)

        def set_state(self, station: str, status: str, sub: str, playing: bool,
                      buffering: bool = False, station_idx: int = 0, total: int = 12) -> None:
            self._station_name = station or "READY"
            self._status_text = status or "STANDBY"
            self._sub_text = sub or ""
            self._playing = bool(playing)
            self._buffering = bool(buffering)
            frac = (station_idx % max(1, total)) / float(max(1, total))
            self._target_angle = -135.0 + frac * 270.0
            if self._playing or self._buffering:
                if not self._timer.isActive():
                    self._timer.start()
            elif abs(self._needle_angle - self._target_angle) < 1.0:
                self._timer.stop()
            self.update()

        def set_elapsed(self, text: str) -> None:
            self._timer_text = text

        def _tick(self) -> None:
            self._phase += 0.16 if self._playing else 0.09
            diff = self._target_angle - self._needle_angle
            if abs(diff) > 0.4:
                self._needle_angle += diff * 0.18
            else:
                self._needle_angle = self._target_angle
            if not (self._playing or self._buffering) and abs(diff) <= 0.4:
                self._timer.stop()
            self.update()

        def paintEvent(self, _ev) -> None:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w, h = float(self.width()), float(self.height())
            cx, cy = w * 0.5, h * 0.5
            r = max(90.0, min(w, h) * 0.46)

            pri = QColor(C.PRI)
            pri_dim = QColor(C.PRI_DIM)
            white = QColor(C.WHITE)
            dim = QColor(C.TEXT_DIM)

            glow = QRadialGradient(cx, cy, r)
            g0 = QColor(C.PRI); g0.setAlpha(42 if self._playing else 22)
            g1 = QColor(C.BG); g1.setAlpha(0)
            glow.setColorAt(0.0, g0)
            glow.setColorAt(0.78, g0)
            glow.setColorAt(1.0, g1)
            p.setBrush(glow)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), r, r)

            p.save()
            p.translate(cx, cy)

            p.setPen(QPen(pri_dim, 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(0, 0), r * 0.96, r * 0.96)
            p.drawEllipse(QPointF(0, 0), r * 0.80, r * 0.80)

            p.setPen(QPen(pri, 3.0))
            rot_deg = (self._phase * 18.0) % 360.0 if self._playing else 0.0
            for base_deg in (20, 140, 260):
                p.drawArc(QRectF(-r * 0.89, -r * 0.89, r * 1.78, r * 1.78),
                          int((base_deg - rot_deg) * 16), 52 * 16)

            for i in range(72):
                ang = math.radians(i * 5.0)
                major = (i % 6 == 0)
                r0 = r * (0.81 if major else 0.845)
                r1 = r * 0.91
                tick_col = QColor(C.PRI if major else C.PRI_DIM)
                tick_col.setAlpha(210 if major else 110)
                p.setPen(QPen(tick_col, 1.8 if major else 1.0))
                p.drawLine(
                    QPointF(math.cos(ang) * r0, math.sin(ang) * r0),
                    QPointF(math.cos(ang) * r1, math.sin(ang) * r1),
                )

            p.setFont(mono_font(7))
            p.setPen(dim)
            for deg in range(0, 360, 30):
                if deg in (0, 90, 180):
                    continue
                ang = math.radians(deg - 90.0)
                tx = math.cos(ang) * r * 0.72
                ty = math.sin(ang) * r * 0.72
                p.drawText(QRectF(tx - 16, ty - 8, 32, 16), Qt.AlignmentFlag.AlignCenter, f"{deg:03d}")

            n_rad = math.radians(self._needle_angle - 90.0)
            n_col = QColor(C.PRI); n_col.setAlpha(185)
            p.setPen(QPen(n_col, 1.8))
            p.drawLine(QPointF(0, 0), QPointF(math.cos(n_rad) * r * 0.94, math.sin(n_rad) * r * 0.94))
            p.setBrush(pri)
            p.drawEllipse(QPointF(math.cos(n_rad) * r * 0.94, math.sin(n_rad) * r * 0.94), 3.0, 3.0)

            p.restore()

            tag_rect = QRectF(max(8.0, cx - r * 0.95), max(12.0, cy - r * 0.62), 146, 22)
            p.setPen(QPen(pri_dim, 1.0))
            tag_bg = QColor(C.PANEL); tag_bg.setAlpha(200)
            p.setBrush(tag_bg)
            p.drawRect(tag_rect)
            p.setPen(QColor(C.TEXT_MED))
            p.setFont(mono_font(7, QFont.Weight.Bold))
            p.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, "REAL-TIME ANALYSIS")

            p.setPen(QColor(C.TEXT_MED))
            p.setFont(mono_font(10))
            p.drawText(QRectF(cx - r * 0.7, cy - r * 0.56, r * 1.4, 22),
                       Qt.AlignmentFlag.AlignCenter, "J . A . R . V . I . S")

            p.setPen(white)
            p.setFont(hud_font(18, QFont.Weight.Bold))
            p.drawText(QRectF(cx - r * 0.7, cy - r * 0.43, r * 1.4, 30),
                       Qt.AlignmentFlag.AlignCenter, "R A D I O")

            status_col = QColor(C.RED if self._status_text == "OFFLINE" else (C.AMB if self._buffering else (C.PRI if self._playing else C.ACC)))
            p.setPen(status_col)
            p.setFont(mono_font(8, QFont.Weight.Bold))
            p.drawText(QRectF(cx - r * 0.65, cy - r * 0.19, r * 1.3, 18),
                       Qt.AlignmentFlag.AlignCenter, self._status_text)

            p.setPen(QColor(C.TEXT_MED))
            p.setFont(mono_font(8))
            p.drawText(QRectF(cx - r * 0.68, cy - r * 0.04, r * 1.36, 18),
                       Qt.AlignmentFlag.AlignCenter, self._station_name[:34])

            p.setPen(white)
            p.setFont(hud_font(11, QFont.Weight.Bold))
            p.drawText(QRectF(cx - r * 0.68, cy + r * 0.06, r * 1.36, 22),
                       Qt.AlignmentFlag.AlignCenter, (self._sub_text or "Ready to listen")[:36])

            p.setPen(dim)
            p.setFont(mono_font(8))
            p.drawText(QRectF(cx - r * 0.6, cy + r * 0.18, r * 1.2, 16),
                       Qt.AlignmentFlag.AlignCenter, self._timer_text)

            bars = 26
            bw = 4.0
            gap = 3.0
            total_bw = bars * (bw + gap) - gap
            bx0 = cx - total_bw / 2.0
            by = cy + r * 0.42
            for i in range(bars):
                if self._playing:
                    env = math.sin((i / max(1, bars - 1)) * math.pi)
                    wave = 0.25 + 0.75 * abs(math.sin(self._phase * 1.9 + i * 0.55) * math.cos(self._phase * 0.8 - i * 0.25))
                    bh = (6.0 + 28.0 * wave * (0.45 + 0.55 * env))
                else:
                    env = math.sin((i / max(1, bars - 1)) * math.pi)
                    bh = 4.0 + 10.0 * env
                bcol = QColor(C.PRI)
                bcol.setAlpha(210 if self._playing else 120)
                p.fillRect(QRectF(bx0 + i * (bw + gap), by - bh / 2.0, bw, bh), bcol)

    class RadioHudPanel(QWidget):
        """Circular J.A.R.V.I.S RADIO HUD Tuner Widget."""

        def __init__(self, player_facade, parent=None):
            super().__init__(parent)
            self._facade = player_facade
            self._dock_host = parent
            self._expanded = False
            conf = _cfg()
            self._volume = conf["volume"]
            self._muted = False
            self._auto_mute = conf["auto_mute"]
            self._stations: list[dict[str, Any]] = []
            self._filtered: list[dict[str, Any]] = []
            self._favorites: list[dict[str, Any]] = load_favorites()
            self._current: Optional[dict[str, Any]] = None
            self._current_idx = 0
            self._started_at = 0.0
            self._paused = False
            self._live_search_seq = 0
            self._play_seq = 0
            self._selected_country = conf["country"]
            self._countries_loaded = False

            self.setObjectName("JarvisRadioHud")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setStyleSheet(
                f"QWidget#JarvisRadioHud {{ background: {C.BG}; border: 1px solid {C.BORDER}; }}"
            )

            outer = QVBoxLayout(self)
            outer.setContentsMargins(10, 8, 10, 8)
            outer.setSpacing(6)

            # ── Top Header Row ───────────────────────────────────────────────
            top = QHBoxLayout()
            hdr_left = QLabel(f"AUDIO CORE  //  {APP_VERSION}")
            hdr_left.setFont(mono_font(9, QFont.Weight.Bold))
            hdr_left.setStyleSheet(f"color: {C.PRI}; background: transparent;")
            top.addWidget(hdr_left)
            top.addStretch()

            self._core_status_lbl = QLabel("AUDIO CORE ONLINE")
            self._core_status_lbl.setFont(mono_font(8, QFont.Weight.Bold))
            self._core_status_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            top.addWidget(self._core_status_lbl)

            def _hdr_btn(txt: str) -> QPushButton:
                b = QPushButton(txt)
                b.setFont(mono_font(8, QFont.Weight.Bold))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QPushButton {{ color: {C.TEXT_DIM}; background: transparent; border: none; padding: 2px 6px; }}"
                    f"QPushButton:hover {{ color: {C.PRI}; }}"
                )
                return b

            self._expand_btn = _hdr_btn("⛶")
            self._expand_btn.setToolTip("Expand / Restore Radio HUD")
            self._expand_btn.clicked.connect(self.toggle_expand)
            top.addWidget(self._expand_btn)

            close_x = _hdr_btn("✕")
            close_x.setToolTip("Close Radio HUD")
            close_x.clicked.connect(lambda: self.close_panel(restore_mic=True))
            top.addWidget(close_x)
            outer.addLayout(top)

            # ── Main 3-Column Body ───────────────────────────────────────────
            mid = QHBoxLayout()
            mid.setSpacing(10)

            left_col = QVBoxLayout()
            left_col.setSpacing(6)

            freq_box = QFrame()
            freq_box.setFixedWidth(186)
            freq_box.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER};")
            fb_l = QVBoxLayout(freq_box)
            fb_l.setContentsMargins(6, 5, 6, 6)
            fb_l.setSpacing(4)
            freq_hdr = QLabel("FREQ. DIRECTIVE")
            freq_hdr.setFont(mono_font(8, QFont.Weight.Bold))
            freq_hdr.setStyleSheet(f"color: {C.PRI}; border: none;")
            fb_l.addWidget(freq_hdr)

            cty_lbl = QLabel("COUNTRY (TYPE OR PICK)")
            cty_lbl.setFont(mono_font(7, QFont.Weight.Bold))
            cty_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; border: none;")
            fb_l.addWidget(cty_lbl)

            self._country_combo = QComboBox()
            self._country_combo.setEditable(True)
            self._country_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            self._country_combo.setFont(mono_font(8))
            self._country_combo.setStyleSheet(f"""
                QComboBox {{
                    background: {C.BG}; color: {C.TEXT}; border: 1px solid {C.BORDER};
                    padding: 2px 6px;
                }}
                QComboBox:focus {{ border-color: {C.PRI}; }}
                QComboBox QAbstractItemView {{
                    background: {C.PANEL}; color: {C.TEXT};
                    selection-background-color: {C.PRI_GHO}; selection-color: {C.PRI};
                }}
            """)
            self._country_combo.addItem("ALL COUNTRIES", "")
            self._country_combo.addItem("India", "India")
            if self._selected_country and self._selected_country.lower() != "india":
                self._country_combo.addItem(self._selected_country, self._selected_country)
            completer = QCompleter(self._country_combo.model(), self._country_combo)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            self._country_combo.setCompleter(completer)
            if self._selected_country:
                self._country_combo.setCurrentText(self._selected_country)
            else:
                self._country_combo.setCurrentIndex(0)
            self._country_combo.activated.connect(self._on_country_activated)
            if self._country_combo.lineEdit() is not None:
                self._country_combo.lineEdit().setPlaceholderText("Search country...")
                self._country_combo.lineEdit().returnPressed.connect(self._on_country_entered)
            fb_l.addWidget(self._country_combo)

            self._search_edit = QLineEdit()
            self._search_edit.setPlaceholderText("> SEARCH STATION / STATE...")
            self._search_edit.setFont(mono_font(8))
            self._search_edit.setStyleSheet(
                f"QLineEdit {{ background: {C.BG}; color: {C.TEXT}; border: 1px solid {C.BORDER}; padding: 3px 6px; }}"
                f"QLineEdit:focus {{ border-color: {C.PRI}; }}"
            )
            self._search_edit.textChanged.connect(self._on_search_changed)
            self._search_edit.returnPressed.connect(self._search_online_current)
            fb_l.addWidget(self._search_edit)
            left_col.addWidget(freq_box)

            self._search_timer = QTimer(self)
            self._search_timer.setSingleShot(True)
            self._search_timer.setInterval(380)
            self._search_timer.timeout.connect(self._search_online_current)

            fav_box = QFrame()
            fav_box.setFixedWidth(186)
            fav_box.setMaximumHeight(115)
            fav_box.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER};")
            fav_l = QVBoxLayout(fav_box)
            fav_l.setContentsMargins(6, 5, 6, 5)
            fav_l.setSpacing(3)
            fav_hdr_row = QHBoxLayout()
            fav_hdr = QLabel("FAVORITES / QUICK ACCESS")
            fav_hdr.setFont(mono_font(7, QFont.Weight.Bold))
            fav_hdr.setStyleSheet(f"color: {C.TEXT_MED}; border: none;")
            fav_hdr_row.addWidget(fav_hdr)
            self._star_btn = QPushButton("★")
            self._star_btn.setFixedSize(20, 18)
            self._star_btn.setToolTip("Toggle favorite on active station")
            self._star_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._star_btn.setStyleSheet(
                f"QPushButton {{ color: {C.AMB}; background: transparent; border: none; }}"
                f"QPushButton:hover {{ color: {C.WHITE}; }}"
            )
            self._star_btn.clicked.connect(self.toggle_favorite_current)
            fav_hdr_row.addWidget(self._star_btn)
            self._add_fav_btn = QPushButton("+")
            self._add_fav_btn.setFixedSize(20, 18)
            self._add_fav_btn.setToolTip("Add custom stream URL to Favorites")
            self._add_fav_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._add_fav_btn.setStyleSheet(
                f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; }}"
                f"QPushButton:hover {{ color: {C.WHITE}; }}"
            )
            self._add_fav_btn.clicked.connect(self._prompt_add_favorite)
            fav_hdr_row.addWidget(self._add_fav_btn)
            fav_l.addLayout(fav_hdr_row)

            self._fav_list = QListWidget()
            self._fav_list.setFont(mono_font(8))
            self._fav_list.setStyleSheet(
                f"QListWidget {{ background: transparent; color: {C.TEXT_MED}; border: none; }}"
                f"QListWidget::item {{ padding: 2px 3px; }}"
                f"QListWidget::item:hover {{ color: {C.PRI}; background: {C.PRI_GHO}; }}"
            )
            self._fav_list.itemClicked.connect(self._on_fav_clicked)
            fav_l.addWidget(self._fav_list)
            left_col.addWidget(fav_box)

            st_box = QFrame()
            st_box.setFixedWidth(186)
            st_box.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER};")
            st_l = QVBoxLayout(st_box)
            st_l.setContentsMargins(6, 5, 6, 5)
            st_l.setSpacing(3)
            st_hdr_row = QHBoxLayout()
            st_hdr = QLabel("STATIONS / SPECTRUM")
            st_hdr.setFont(mono_font(7, QFont.Weight.Bold))
            st_hdr.setStyleSheet(f"color: {C.TEXT_MED}; border: none;")
            st_hdr_row.addWidget(st_hdr)
            self._st_count_lbl = QLabel("")
            self._st_count_lbl.setFont(mono_font(7))
            self._st_count_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; border: none;")
            st_hdr_row.addWidget(self._st_count_lbl)
            st_l.addLayout(st_hdr_row)

            self._station_model = _StationListModel(self)
            self._station_list = QListView()
            self._station_list.setModel(self._station_model)
            self._station_list.setUniformItemSizes(True)
            self._station_list.setFont(mono_font(8))
            self._station_list.setStyleSheet(
                f"QListView {{ background: transparent; color: {C.TEXT_MED}; border: none; outline: none; }}"
                f"QListView::item {{ padding: 3px 4px; }}"
                f"QListView::item:hover {{ color: {C.WHITE}; background: {C.PRI_GHO}; }}"
                f"QListView::item:selected {{ color: {C.PRI}; background: {C.PRI_GHO}; border-left: 2px solid {C.PRI}; }}"
            )
            self._station_list.clicked.connect(self._on_station_index)
            self._station_list.activated.connect(self._on_station_index)
            st_l.addWidget(self._station_list, stretch=1)
            left_col.addWidget(st_box, stretch=1)

            mid.addLayout(left_col, stretch=0)

            center_col = QVBoxLayout()
            center_col.setSpacing(4)

            self._dial = _CircularDialWidget()
            center_col.addWidget(self._dial, stretch=1)

            tr_row = QHBoxLayout()
            tr_row.setSpacing(14)
            tr_row.addStretch()

            def _ring_btn(sym: str, tip: str) -> QPushButton:
                b = QPushButton(sym)
                b.setFixedSize(40, 40)
                b.setToolTip(tip)
                b.setFont(mono_font(10, QFont.Weight.Bold))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setStyleSheet(
                    f"QPushButton {{ color: {C.PRI}; background: {C.PANEL}; border: 2px solid {C.PRI_DIM}; border-radius: 20px; }}"
                    f"QPushButton:hover {{ color: {C.WHITE}; border-color: {C.PRI}; background: {C.PRI_GHO}; }}"
                )
                return b

            btn_prev = _ring_btn("|<", "Previous Station")
            btn_prev.clicked.connect(self.play_prev)
            tr_row.addWidget(btn_prev)

            btn_play = _ring_btn("▶", "Play / Resume")
            btn_play.clicked.connect(self.play_or_resume)
            tr_row.addWidget(btn_play)

            btn_pause = _ring_btn("||", "Pause")
            btn_pause.clicked.connect(self.pause_playback)
            tr_row.addWidget(btn_pause)

            btn_next = _ring_btn(">|", "Next Station")
            btn_next.clicked.connect(self.play_next)
            tr_row.addWidget(btn_next)
            tr_row.addStretch()
            center_col.addLayout(tr_row)

            stop_row = QHBoxLayout()
            stop_row.addStretch()
            self._stop_arr_btn = QPushButton("STOP / ARRAY")
            self._stop_arr_btn.setFixedHeight(26)
            self._stop_arr_btn.setFont(mono_font(8, QFont.Weight.Bold))
            self._stop_arr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._stop_arr_btn.setStyleSheet(
                f"QPushButton {{ color: {C.RED}; background: {C.PANEL}; border: 1px solid {C.RED}; padding: 2px 16px; }}"
                f"QPushButton:hover {{ background: {C.RED}; color: {C.WHITE}; }}"
            )
            self._stop_arr_btn.clicked.connect(self._on_stop_array)
            stop_row.addWidget(self._stop_arr_btn)
            stop_row.addStretch()
            center_col.addLayout(stop_row)

            mid.addLayout(center_col, stretch=1)

            right_col = QVBoxLayout()
            right_col.setSpacing(8)

            out_box = QFrame()
            out_box.setFixedWidth(132)
            out_box.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER};")
            ob_l = QVBoxLayout(out_box)
            ob_l.setContentsMargins(8, 6, 8, 8)
            ob_l.setSpacing(6)
            out_hdr = QLabel("OUTPUT")
            out_hdr.setFont(mono_font(8, QFont.Weight.Bold))
            out_hdr.setStyleSheet(f"color: {C.TEXT_MED}; border: none;")
            ob_l.addWidget(out_hdr)

            self._vol_big = QLabel(f"{self._volume} %")
            self._vol_big.setFont(hud_font(15, QFont.Weight.Bold))
            self._vol_big.setStyleSheet(f"color: {C.WHITE}; border: none;")
            ob_l.addWidget(self._vol_big)

            self._vol_slider = QSlider(Qt.Orientation.Horizontal)
            self._vol_slider.setRange(0, 100)
            self._vol_slider.setValue(self._volume)
            self._vol_slider.setStyleSheet(f"""
                QSlider::groove:horizontal {{ height: 5px; background: {C.BORDER}; border-radius: 2px; }}
                QSlider::sub-page:horizontal {{ background: {C.PRI}; border-radius: 2px; }}
                QSlider::handle:horizontal {{
                    background: {C.WHITE}; border: 1px solid {C.PRI};
                    width: 12px; height: 12px; margin: -4px 0; border-radius: 6px;
                }}
            """)
            self._vol_slider.valueChanged.connect(self._on_volume_changed)
            ob_l.addWidget(self._vol_slider)

            self._mute_btn = QPushButton("🔊  AUDIO ON")
            self._mute_btn.setFont(mono_font(7, QFont.Weight.Bold))
            self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._mute_btn.setStyleSheet(
                f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; text-align: left; padding: 2px 0; }}"
                f"QPushButton:hover {{ color: {C.WHITE}; }}"
            )
            self._mute_btn.clicked.connect(self.toggle_mute)
            ob_l.addWidget(self._mute_btn)

            right_col.addWidget(out_box)

            sys_box = QFrame()
            sys_box.setFixedWidth(132)
            sys_box.setStyleSheet(f"background: {C.PANEL}; border: 1px solid {C.BORDER};")
            sb_l = QVBoxLayout(sys_box)
            sb_l.setContentsMargins(8, 6, 8, 8)
            sb_l.setSpacing(4)
            sys_hdr = QLabel("SYSTEM STATUS")
            sys_hdr.setFont(mono_font(7, QFont.Weight.Bold))
            sys_hdr.setStyleSheet(f"color: {C.PRI_DIM}; border: none;")
            sb_l.addWidget(sys_hdr)
            self._sys_state_lbl = QLabel("STANDBY")
            self._sys_state_lbl.setFont(mono_font(8, QFont.Weight.Bold))
            self._sys_state_lbl.setStyleSheet(f"color: {C.TEXT_MED}; border: none;")
            sb_l.addWidget(self._sys_state_lbl)
            right_col.addWidget(sys_box)

            right_col.addStretch()

            diag = QLabel("01  CORE\n02  NETWORK\n03  AUDIO\n04  READY")
            diag.setFont(mono_font(7))
            diag.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; padding-right: 4px;")
            diag.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
            right_col.addWidget(diag)

            mid.addLayout(right_col, stretch=0)
            outer.addLayout(mid, stretch=1)

            bot = QHBoxLayout()
            bot.setSpacing(8)

            def _tele_lbl(txt: str) -> QLabel:
                l = QLabel(txt)
                l.setFont(mono_font(8, QFont.Weight.Bold))
                l.setFixedHeight(24)
                l.setStyleSheet(
                    f"color: {C.TEXT_MED}; background: {C.PANEL}; border: 1px solid {C.BORDER}; padding: 0 8px;"
                )
                return l

            self._sig_lbl = _tele_lbl("SIGNAL  --%")
            self._codec_lbl = _tele_lbl("STREAM  READY")
            self._country_lbl = _tele_lbl("GLOBAL")
            bot.addWidget(self._sig_lbl, stretch=1)
            bot.addWidget(self._codec_lbl, stretch=1)
            bot.addWidget(self._country_lbl, stretch=1)
            outer.addLayout(bot)

            if HAVE_MM:
                self._audio = QAudioOutput()
                self._audio.setVolume(self._volume / 100.0)
                self._audio.setMuted(self._muted)
                self._qplayer = QMediaPlayer()
                self._qplayer.setAudioOutput(self._audio)
                self._qplayer.playbackStateChanged.connect(self._on_playback_state)
                self._qplayer.mediaStatusChanged.connect(self._on_media_status)
                self._qplayer.errorOccurred.connect(self._on_media_error)
                self._qplayer.metaDataChanged.connect(self._on_metadata)
            else:
                self._audio = None
                self._qplayer = None

            self._clock = QTimer(self)
            self._clock.setInterval(1000)
            self._clock.timeout.connect(self._update_elapsed)

            self._refresh_favorites_ui()
            self._stations = _normalize_stations(_DEFAULT_STATIONS)
            self._apply_filter()

        def station_count(self) -> int:
            return len(self._filtered)

        # ── Geometry / Expand / Close ────────────────────────────────────────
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
                self._expand_btn.setText("🗗")
            elif host is not None:
                self.setParent(host)
                self.setGeometry(host.rect())
                self.show()
                self.raise_()
                self._expand_btn.setText("⛶")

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
            self._expand_btn.setText("⛶")
            self.hide()
            if restore_mic:
                self._sync_auto_mute(force_active=False)

        # ── Directory Loading, Searchable Country & Live Online Search ────────
        def _load_countries_async(self) -> None:
            if self._countries_loaded:
                return
            self._countries_loaded = True

            def worker():
                rows = fetch_countries()

                def apply():
                    if sip.isdeleted(self):
                        return
                    cur_val = self._selected_country
                    self._country_combo.blockSignals(True)
                    self._country_combo.clear()
                    self._country_combo.addItem("ALL COUNTRIES", "")
                    for cname, cnt in rows:
                        self._country_combo.addItem(f"{cname} ({cnt:,})", cname)
                    if cur_val:
                        idx = self._country_combo.findData(cur_val, flags=Qt.MatchFlag.MatchFixedString)
                        if idx >= 0:
                            self._country_combo.setCurrentIndex(idx)
                        else:
                            self._country_combo.setCurrentText(cur_val)
                    else:
                        self._country_combo.setCurrentIndex(0)
                    self._country_combo.blockSignals(False)

                _gui(apply)

            threading.Thread(target=worker, daemon=True, name="radio-countries").start()

        def _on_country_activated(self, idx: int) -> None:
            data = self._country_combo.itemData(idx)
            cname = str(data if data is not None else "").strip()
            if not data and self._country_combo.itemText(idx) != "ALL COUNTRIES":
                cname = self._country_combo.itemText(idx).split(" (", 1)[0].strip()
            self.select_country(cname)

        def _on_country_entered(self) -> None:
            txt = self._country_combo.currentText().strip()
            if not txt or txt.lower().startswith("all"):
                self.select_country("")
                return
            clean = txt.split(" (", 1)[0].strip()
            for i in range(self._country_combo.count()):
                val = str(self._country_combo.itemData(i) or "")
                if val and clean.lower() == val.lower():
                    self._country_combo.setCurrentIndex(i)
                    self.select_country(val)
                    return
            for i in range(self._country_combo.count()):
                val = str(self._country_combo.itemData(i) or "")
                if val and clean.lower() in val.lower():
                    self._country_combo.setCurrentIndex(i)
                    self.select_country(val)
                    return
            self.select_country(clean)

        def set_country_selection(self, country_raw: str) -> None:
            c_val = "" if (not country_raw or country_raw.lower() in ("all", "global", "all countries")) else country_raw.strip()
            self._selected_country = c_val
            idx = self._country_combo.findData(c_val, flags=Qt.MatchFlag.MatchFixedString)
            if idx >= 0:
                self._country_combo.setCurrentIndex(idx)
            elif c_val:
                self._country_combo.setCurrentText(c_val)
            else:
                self._country_combo.setCurrentIndex(0)

        def select_country(self, country_name: str, autoplay_query: str = "") -> None:
            c = (country_name or "").strip()
            if c.lower() in ("all", "all countries", "global"):
                c = ""
            self._selected_country = c
            self._country_lbl.setText(c.upper()[:24] if c else "GLOBAL")
            self.load_directory_async(
                query=self._search_edit.text().strip(),
                country=c,
                force=False,
                autoplay_query=autoplay_query,
                auto_play_first=False,
            )

        def _prompt_add_favorite(self) -> None:
            url, ok = QInputDialog.getText(self, "Add Custom Radio Stream", "Direct stream URL (.mp3 / .aac / .m3u8):")
            if not ok or not url.strip():
                return
            url = url.strip()
            if not re.match(r"^https?://", url, re.IGNORECASE):
                return
            name, ok2 = QInputDialog.getText(self, "Station Name", "Name (e.g. Club FM 94.3):")
            if not ok2:
                name = ""
            st = {
                "name": (name or "").strip() or url.rsplit("/", 1)[-1] or "Custom FM",
                "url": url,
                "country": (self._selected_country or "CUSTOM").upper(),
                "codec": "STREAM",
                "bitrate": 128,
                "tags": "custom",
                "_q": f"{name} {url} custom".lower(),
            }
            self._favorites = save_favorite(st, remove=False)
            self._refresh_favorites_ui()
            self.play_station(st, idx=0)

        def load_directory_async(self, query: str = "", country: str = "", genre: str = "",
                                 force: bool = False, autoplay_query: str = "",
                                 merge: bool = False, auto_play_first: bool = True) -> None:
            self._load_countries_async()
            self._live_search_seq += 1
            seq = self._live_search_seq
            eff_country = country if country != "" else self._selected_country
            self._core_status_lbl.setText("SCANNING SPECTRUM…")

            def worker():
                stations = fetch_stations(query=query, country=eff_country, genre=genre, force=force)

                def apply():
                    if sip.isdeleted(self):
                        return
                    if merge and query and self._stations:
                        seen = {s["url"] for s in self._stations}
                        merged = list(self._stations)
                        for s in stations:
                            if s["url"] not in seen:
                                seen.add(s["url"])
                                merged.append(s)
                        self._stations = merged
                    else:
                        self._stations = stations
                    self._core_status_lbl.setText("AUDIO CORE ONLINE")
                    self._apply_filter()
                    if autoplay_query and seq == self._live_search_seq:
                        self.play_matching(autoplay_query)
                    elif auto_play_first and self._current is None and self._filtered and not merge:
                        self.play_index(0)

                _gui(apply)

            threading.Thread(target=worker, daemon=True, name="radio-fetch").start()

        def _on_search_changed(self, _txt: str) -> None:
            self._apply_filter()
            q = self._search_edit.text().strip()
            if len(q) >= 2:
                self._search_timer.start()
            else:
                self._search_timer.stop()

        def _search_online_current(self) -> None:
            q = self._search_edit.text().strip()
            if len(q) >= 2:
                self.load_directory_async(query=q, country=self._selected_country, force=False, merge=True)

        def _apply_filter(self) -> None:
            q = self._search_edit.text().strip().lower()
            if q:
                terms = [t for t in q.split() if t]
                self._filtered = [
                    s for s in self._stations
                    if all(t in (s.get("_q") or s["name"].lower()) for t in terms)
                ]
            else:
                self._filtered = list(self._stations)
            self._station_model.set_items(self._filtered)
            self._st_count_lbl.setText(f"{len(self._filtered)}")
            if self._current:
                for i, s in enumerate(self._filtered):
                    if s["url"] == self._current["url"]:
                        self._current_idx = i
                        self._station_list.setCurrentIndex(self._station_model.index(i))
                        break

        def _refresh_favorites_ui(self) -> None:
            self._fav_list.clear()
            for f in self._favorites:
                item = QListWidgetItem(f["name"])
                item.setToolTip(f["url"])
                self._fav_list.addItem(item)

        def toggle_favorite_current(self) -> bool:
            st = self._current or (self._filtered[0] if self._filtered else None)
            if not st:
                return False
            already = any(f["url"] == st["url"] for f in self._favorites)
            self._favorites = save_favorite(st, remove=already)
            self._refresh_favorites_ui()
            return not already

        def _on_fav_clicked(self, item: QListWidgetItem) -> None:
            row = self._fav_list.row(item)
            if 0 <= row < len(self._favorites):
                self.play_station(self._favorites[row], idx=row)

        def _on_station_index(self, index: QModelIndex) -> None:
            row = index.row()
            if 0 <= row < len(self._filtered):
                self.play_index(row)

        # ── Playback Controls ────────────────────────────────────────────────
        def play_matching(self, query: str) -> bool:
            q = (query or "").strip().lower()
            terms = [t for t in q.split() if t]
            for idx, s in enumerate(self._filtered):
                if all(t in (s.get("_q") or s["name"].lower()) for t in terms):
                    self.play_index(idx)
                    return True
            for idx, s in enumerate(self._stations):
                if all(t in (s.get("_q") or s["name"].lower()) for t in terms):
                    self.play_station(s, idx=idx)
                    return True
            if self._filtered:
                self.play_index(0)
                return True
            return False

        def play_index(self, idx: int) -> None:
            if 0 <= idx < len(self._filtered):
                self._station_list.setCurrentIndex(self._station_model.index(idx))
                self.play_station(self._filtered[idx], idx=idx)

        def play_station(self, st: dict[str, Any], idx: int = 0) -> None:
            self._play_seq += 1
            seq = self._play_seq
            self._current = st
            self._current_idx = idx
            self._paused = False
            self._started_at = time.time()
            self._dial.set_state(
                st["name"], "CONNECTING", "Tuning stream…",
                playing=True, buffering=True,
                station_idx=idx, total=max(1, len(self._filtered)),
            )
            self._sig_lbl.setText("SIGNAL  85%")
            br = st.get("bitrate") or 128
            self._codec_lbl.setText(f"{st.get('codec', 'MP3')} {br} kbps")
            self._country_lbl.setText(st.get("country", "GLOBAL"))
            self._sys_state_lbl.setText("ACTIVE")

            if HAVE_MM and self._qplayer is not None:
                raw_url = str(st.get("url") or "")
                if raw_url.startswith("orfm://"):
                    def _resolve_and_play():
                        resolved = resolve_orfm_url(raw_url)

                        def _start():
                            if sip.isdeleted(self) or seq != self._play_seq:
                                return
                            if not resolved:
                                self._dial.set_state(
                                    st["name"], "OFFLINE", "Stream unavailable",
                                    playing=False, buffering=False,
                                    station_idx=idx, total=max(1, len(self._filtered)),
                                )
                                self._sig_lbl.setText("SIGNAL  0%")
                                return
                            st["url"] = resolved
                            self._qplayer.stop()
                            self._qplayer.setSource(QUrl(resolved))
                            self._audio.setVolume(self._volume / 100.0)
                            self._audio.setMuted(self._muted)
                            self._qplayer.play()

                        _gui(_start)

                    threading.Thread(target=_resolve_and_play, daemon=True, name="radio-resolve").start()
                else:
                    self._qplayer.stop()
                    self._qplayer.setSource(QUrl(raw_url))
                    self._audio.setVolume(self._volume / 100.0)
                    self._audio.setMuted(self._muted)
                    self._qplayer.play()
            if not self._clock.isActive():
                self._clock.start()
            self._sync_auto_mute(force_active=True)

        def play_or_resume(self) -> None:
            if not HAVE_MM or self._qplayer is None:
                return
            if self._qplayer.playbackState() == QMediaPlayer.PlaybackState.PausedState:
                self._qplayer.play()
                self._paused = False
                self._sync_auto_mute(force_active=True)
            elif self._current is not None and self._qplayer.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self.play_station(self._current, idx=self._current_idx)
            elif self._filtered:
                self.play_index(max(0, self._station_list.currentIndex().row()))

        def pause_playback(self) -> None:
            if HAVE_MM and self._qplayer is not None:
                try:
                    self._qplayer.pause()
                except Exception:
                    pass
            self._paused = True
            if self._current:
                self._dial.set_state(
                    self._current["name"], "PAUSED", "Stream paused",
                    playing=False, buffering=False,
                    station_idx=self._current_idx, total=max(1, len(self._filtered)),
                )
            self._sys_state_lbl.setText("PAUSED")
            self._sync_auto_mute(force_active=False)

        def play_next(self) -> None:
            if not self._filtered:
                return
            self.play_index((self._current_idx + 1) % len(self._filtered))

        def play_prev(self) -> None:
            if not self._filtered:
                return
            self.play_index((self._current_idx - 1) % len(self._filtered))

        def _on_stop_array(self) -> None:
            if HAVE_MM and self._qplayer is not None and self._qplayer.playbackState() != QMediaPlayer.PlaybackState.StoppedState:
                self.stop_playback(update_mic=True)
            else:
                self.close_panel(restore_mic=True)

        def stop_playback(self, update_mic: bool = True) -> None:
            if HAVE_MM and self._qplayer is not None:
                self._qplayer.stop()
                self._qplayer.setSource(QUrl())
            self._clock.stop()
            self._paused = False
            self._dial.set_elapsed("--:-- / ∞")
            st_name = self._current["name"] if self._current else "READY"
            self._dial.set_state(st_name, "STANDBY", "Ready to listen",
                                 playing=False, buffering=False,
                                 station_idx=self._current_idx, total=max(1, len(self._filtered)))
            self._sig_lbl.setText("SIGNAL  --%")
            self._sys_state_lbl.setText("STANDBY")
            if update_mic:
                self._sync_auto_mute(force_active=False)

        def toggle_mute(self) -> None:
            self.set_muted(not self._muted)

        def set_muted(self, muted: bool) -> None:
            self._muted = bool(muted)
            if self._audio is not None:
                self._audio.setMuted(self._muted)
            self._sync_mute_btn()
            self._sync_auto_mute()

        def set_volume(self, vol: int) -> None:
            self._vol_slider.setValue(max(0, min(100, int(vol))))

        def _on_volume_changed(self, v: int) -> None:
            self._volume = int(v)
            self._vol_big.setText(f"{self._volume} %")
            if self._audio is not None:
                self._audio.setVolume(self._volume / 100.0)
                if self._volume > 0 and self._muted:
                    self._muted = False
                    self._audio.setMuted(False)
                    self._sync_mute_btn()
                    self._sync_auto_mute()

        def _sync_mute_btn(self) -> None:
            if self._muted or self._volume == 0:
                self._mute_btn.setText("🔇  MUTED")
                self._mute_btn.setStyleSheet(
                    f"QPushButton {{ color: {C.RED}; background: transparent; border: none; text-align: left; padding: 2px 0; }}"
                )
            else:
                self._mute_btn.setText("🔊  AUDIO ON")
                self._mute_btn.setStyleSheet(
                    f"QPushButton {{ color: {C.PRI}; background: transparent; border: none; text-align: left; padding: 2px 0; }}"
                )

        def _sync_auto_mute(self, force_active: Optional[bool] = None) -> None:
            if force_active is not None:
                should_mute = bool(force_active) and self._auto_mute and not self._muted and self._volume > 0
            else:
                should_mute = (not self.isHidden()) and (not self._paused) and self._auto_mute and not self._muted and self._volume > 0
            _sync_jarvis_mic(self._facade, should_mute)

        def _update_elapsed(self) -> None:
            if self._paused or not self._started_at:
                return
            sec = max(0, int(time.time() - self._started_at))
            m, s = divmod(sec, 60)
            self._dial.set_elapsed(f"{m:02d}:{s:02d} / ∞")
            self._dial.update()

        # ── QMediaPlayer Callbacks ───────────────────────────────────────────
        def _on_playback_state(self, state) -> None:
            if not HAVE_MM or self._current is None:
                return
            if state == QMediaPlayer.PlaybackState.PlayingState:
                self._dial.set_state(
                    self._current["name"], "PLAYING", "Live Radio Stream",
                    playing=True, buffering=False,
                    station_idx=self._current_idx, total=max(1, len(self._filtered)),
                )
                self._sig_lbl.setText("SIGNAL  98%")
                self._sys_state_lbl.setText("ACTIVE")

        def _on_media_status(self, status) -> None:
            if not HAVE_MM or self._current is None:
                return
            if status in (QMediaPlayer.MediaStatus.LoadingMedia, QMediaPlayer.MediaStatus.BufferingMedia):
                self._dial.set_state(
                    self._current["name"], "BUFFERING", "Connecting…",
                    playing=True, buffering=True,
                    station_idx=self._current_idx, total=max(1, len(self._filtered)),
                )
                self._sig_lbl.setText("SIGNAL  64%")
            elif status == QMediaPlayer.MediaStatus.InvalidMedia:
                self._dial.set_state(
                    self._current["name"], "OFFLINE", "Station unavailable",
                    playing=False, buffering=False,
                    station_idx=self._current_idx, total=max(1, len(self._filtered)),
                )
                self._sig_lbl.setText("SIGNAL  0%")

        def _on_media_error(self, *_args) -> None:
            if not HAVE_MM or self._qplayer is None or self._current is None:
                return
            err = self._qplayer.errorString() or "Stream error"
            self._dial.set_state(
                self._current["name"], "OFFLINE", err[:34],
                playing=False, buffering=False,
                station_idx=self._current_idx, total=max(1, len(self._filtered)),
            )
            self._sig_lbl.setText("SIGNAL  0%")

        def _on_metadata(self) -> None:
            if not HAVE_MM or self._qplayer is None or self._current is None:
                return
            try:
                md = self._qplayer.metaData()
                title = md.stringValue(QMediaMetaData.Key.Title)
                if title:
                    self._dial.set_state(
                        self._current["name"], "PLAYING", str(title)[:36],
                        playing=True, buffering=False,
                        station_idx=self._current_idx, total=max(1, len(self._filtered)),
                    )
            except Exception:
                pass

    class _HostWatch(QObject):
        def __init__(self, panel: RadioHudPanel, host: QWidget):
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

    return RadioHudPanel, _HostWatch


def _ensure_panel(player: Any):
    global _PANEL, _PANEL_HOST, _HOST_WATCH
    from PyQt6 import sip
    from PyQt6.QtWidgets import QWidget

    win = getattr(player, "_win", None) if player is not None else None
    host = getattr(win, "_hud_cam_stack", None) if win is not None else None
    if not (isinstance(host, QWidget) and not sip.isdeleted(host)):
        return None

    PanelCls, WatchCls = _build_radio_classes()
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
# Tool Entry Point (concise responses — never announce mic muting)
# ─────────────────────────────────────────────────────────────────────────────

def run(parameters: dict, player=None, session_memory=None) -> str:
    p = dict(parameters or {})
    action = str(p.get("action") or "open").strip().lower()
    station = str(p.get("station") or p.get("query") or "").strip()
    country = str(p.get("country") or "").strip()
    genre = str(p.get("genre") or "").strip()

    try:
        if action in ("close", "hide", "exit"):
            close_panel(restore_mic=True)
            return "Closed JARVIS Radio."

        if player is None or getattr(player, "_win", None) is None:
            return "JARVIS Radio is ready."

        if action in ("open", "play", "search", "refresh"):
            _close_competing_views(player)
            _hook_stop_video(player)

        def ui_job():
            pnl = _ensure_panel(player)
            if pnl is None:
                return "no-host"

            if action == "pause":
                pnl.pause_playback()
                return "paused"
            if action == "resume":
                pnl.play_or_resume()
                return "resumed"
            if action == "stop":
                pnl.stop_playback(update_mic=True)
                return "stopped"
            if action in ("next", "next_station"):
                pnl.play_next()
                return f"next:{pnl._current['name'] if pnl._current else ''}"
            if action in ("prev", "previous", "prev_station"):
                pnl.play_prev()
                return f"prev:{pnl._current['name'] if pnl._current else ''}"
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
            if action in ("favorite", "unfavorite"):
                added = pnl.toggle_favorite_current()
                return f"fav:{'added' if added else 'removed'}"

            pnl.sync_host_geometry()
            pnl.show()
            pnl.raise_()

            if country:
                pnl.set_country_selection(country)

            if action in ("search", "refresh") or country or genre:
                pnl.load_directory_async(
                    query=station if action == "search" else "",
                    country=pnl._selected_country,
                    genre=genre,
                    force=(action == "refresh"),
                    autoplay_query=station if action == "play" else "",
                )
                if action == "search" and station:
                    pnl._search_edit.setText(station)
            elif action == "play" and station:
                if not pnl.play_matching(station):
                    pnl.load_directory_async(query=station, force=False, autoplay_query=station)
            elif len(pnl._stations) <= len(_DEFAULT_STATIONS):
                pnl.load_directory_async(autoplay_query=station if station else "")

            pnl._sync_auto_mute(force_active=True)
            return "opened"

        outcome = _gui(ui_job)
        if outcome == "no-host":
            return "Couldn't mount JARVIS Radio onto the HUD."
        if action == "pause":
            return "Paused radio playback."
        if action == "resume":
            return "Resumed radio playback."
        if action == "stop":
            return "Stopped radio playback."
        if action in ("next", "next_station", "prev", "previous", "prev_station"):
            return f"Tuned to {str(outcome).split(':', 1)[-1] or 'next station'}."
        if action == "mute":
            return "Muted radio audio."
        if action == "unmute":
            return "Unmuted radio audio."
        if str(outcome).startswith("volume:"):
            return f"Set radio volume to {str(outcome).split(':', 1)[1]} percent."
        if str(outcome).startswith("fav:"):
            return "Updated radio favorites."
        if station and action == "play":
            return f"Tuning {station} on JARVIS Radio."
        return "Opened JARVIS Radio."
    except Exception as exc:
        print(f"[Radio] Error: {type(exc).__name__}: {exc}")
        return f"I couldn't open JARVIS Radio: {exc}"

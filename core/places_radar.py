"""
core/places_radar.py — Nearby Places Discovery, Filtering, Caching & Navigation.

Queries OpenStreetMap's Overpass API for real-world places across 13 categories
and extracts only actually present metadata (never inventing missing fields).
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from core import paths

CACHE_FILE = paths.memory_dir() / "places_radar_cache.json"
CACHE_TTL_S = 600.0  # 10 minutes
DEFAULT_RADIUS_M = 3000
MIN_RADIUS_M = 250
MAX_RADIUS_M = 50_000

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)

# Category definitions: key -> (label, color_hex, overpass_filters, aliases)
CATEGORIES: dict[str, dict[str, Any]] = {
    "hospital": {
        "label": "Hospitals & Clinics",
        "color": "#ff4d6d",
        "filters": ['["amenity"~"^(hospital|clinic)$"]', '["healthcare"="clinic"]'],
        "aliases": ("hospital", "hospitals", "clinic", "clinics", "emergency", "medical", "doctor"),
    },
    "pharmacy": {
        "label": "Pharmacies",
        "color": "#2ec4b6",
        "filters": ['["amenity"="pharmacy"]'],
        "aliases": ("pharmacy", "pharmacies", "chemist", "drugstore", "medicine"),
    },
    "police": {
        "label": "Police Stations",
        "color": "#3a86ff",
        "filters": ['["amenity"="police"]'],
        "aliases": ("police", "police station", "police stations", "cop", "precinct"),
    },
    "fire_station": {
        "label": "Fire Stations",
        "color": "#ff6b35",
        "filters": ['["amenity"="fire_station"]'],
        "aliases": ("fire", "fire station", "fire stations", "firefighter", "fire brigade"),
    },
    "fuel": {
        "label": "Fuel Stations",
        "color": "#ffbe0b",
        "filters": ['["amenity"="fuel"]'],
        "aliases": ("fuel", "gas", "gas station", "gas stations", "petrol", "petrol pump", "diesel"),
    },
    "ev_charging": {
        "label": "EV Charging Stations",
        "color": "#00f5d4",
        "filters": ['["amenity"="charging_station"]'],
        "aliases": ("ev", "ev charging", "charging", "charging station", "charger", "tesla", "supercharger"),
    },
    "atm_bank": {
        "label": "ATMs & Banks",
        "color": "#8ac926",
        "filters": ['["amenity"~"^(atm|bank)$"]'],
        "aliases": ("atm", "atms", "bank", "banks", "cash", "cash machine"),
    },
    "restaurant_cafe": {
        "label": "Restaurants & Cafes",
        "color": "#fb5607",
        "filters": ['["amenity"~"^(restaurant|cafe|fast_food)$"]'],
        "aliases": ("restaurant", "restaurants", "cafe", "cafes", "coffee", "food", "eat", "dining"),
    },
    "hotel": {
        "label": "Hotels",
        "color": "#8338ec",
        "filters": ['["tourism"~"^(hotel|motel|guest_house)$"]'],
        "aliases": ("hotel", "hotels", "motel", "lodging", "stay", "accommodation"),
    },
    "supermarket": {
        "label": "Supermarkets",
        "color": "#06d6a0",
        "filters": ['["shop"~"^(supermarket|grocery)$"]'],
        "aliases": ("supermarket", "supermarkets", "grocery", "groceries", "mart"),
    },
    "shopping_centre": {
        "label": "Shopping Centres",
        "color": "#ff006e",
        "filters": ['["shop"~"^(mall|department_store)$"]'],
        "aliases": ("mall", "malls", "shopping", "shopping centre", "shopping center", "shopping mall"),
    },
    "parking": {
        "label": "Parking Locations",
        "color": "#4ea8de",
        "filters": ['["amenity"="parking"]'],
        "aliases": ("parking", "car park", "garage", "parking lot"),
    },
    "transit": {
        "label": "Public Transport Stations",
        "color": "#ffd166",
        "filters": ['["public_transport"="station"]', '["railway"~"^(station|halt|subway_entrance)$"]', '["amenity"="bus_station"]'],
        "aliases": ("transit", "transport", "public transport", "station", "metro", "subway", "train", "bus station"),
    },
}

_cache_lock = threading.Lock()
_mem_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def normalize_category(raw: str) -> Optional[str]:
    q = (raw or "").strip().lower()
    if not q or q in ("all", "any", "everything"):
        return None
    if q in CATEGORIES:
        return q
    for key, info in CATEGORIES.items():
        if q in info["aliases"] or q == info["label"].lower():
            return key
    for key, info in CATEGORIES.items():
        if any(alias in q for alias in info["aliases"]):
            return key
    return None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def format_distance(dist_m: float) -> str:
    if dist_m < 1000:
        return f"{int(round(dist_m))} m"
    return f"{dist_m / 1000.0:.2f} km"


def _infer_category_from_tags(tags: dict[str, Any], requested_cat: Optional[str] = None) -> str:
    if requested_cat and requested_cat in CATEGORIES:
        return requested_cat
    am = str(tags.get("amenity") or "").lower()
    hc = str(tags.get("healthcare") or "").lower()
    tm = str(tags.get("tourism") or "").lower()
    sh = str(tags.get("shop") or "").lower()
    pt = str(tags.get("public_transport") or "").lower()
    rw = str(tags.get("railway") or "").lower()

    if am in ("hospital", "clinic") or hc == "clinic":
        return "hospital"
    if am == "pharmacy":
        return "pharmacy"
    if am == "police":
        return "police"
    if am == "fire_station":
        return "fire_station"
    if am == "fuel":
        return "fuel"
    if am == "charging_station":
        return "ev_charging"
    if am in ("atm", "bank"):
        return "atm_bank"
    if am in ("restaurant", "cafe", "fast_food"):
        return "restaurant_cafe"
    if tm in ("hotel", "motel", "guest_house"):
        return "hotel"
    if sh in ("supermarket", "grocery"):
        return "supermarket"
    if sh in ("mall", "department_store"):
        return "shopping_centre"
    if am == "parking":
        return "parking"
    if pt == "station" or rw in ("station", "halt", "subway_entrance") or am == "bus_station":
        return "transit"
    return "other"


def extract_place(el: dict[str, Any], user_lat: float, user_lon: float,
                  requested_cat: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Extract only real, present OSM fields — never invent missing attributes."""
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lon = el.get("lon") or (el.get("center") or {}).get("lon")
    if lat is None or lon is None:
        return None
    lat, lon = float(lat), float(lon)
    tags = el.get("tags") or {}
    cat_key = _infer_category_from_tags(tags, requested_cat)
    cat_info = CATEGORIES.get(cat_key, {"label": "Place", "color": "#5ad2ff"})

    name = (tags.get("name") or tags.get("brand") or tags.get("operator") or "").strip()
    if not name:
        name = cat_info["label"].rstrip("s")

    addr_parts = [
        tags.get("addr:housenumber"),
        tags.get("addr:street"),
        tags.get("addr:suburb") or tags.get("addr:district"),
        tags.get("addr:city") or tags.get("addr:town"),
    ]
    address = ", ".join(str(x).strip() for x in addr_parts if x and str(x).strip()) or None
    if not address and tags.get("addr:full"):
        address = str(tags["addr:full"]).strip()

    opening_hours = (tags.get("opening_hours") or "").strip() or None
    phone = (tags.get("phone") or tags.get("contact:phone") or "").strip() or None
    email = (tags.get("email") or tags.get("contact:email") or "").strip() or None
    website = (tags.get("website") or tags.get("contact:website") or "").strip() or None
    rating = (tags.get("stars") or tags.get("rating") or "").strip() or None

    dist = haversine_m(user_lat, user_lon, lat, lon)
    return {
        "id": f"{el.get('type', 'node')}:{el.get('id', '')}",
        "name": name,
        "category_key": cat_key,
        "category": cat_info["label"],
        "color": cat_info["color"],
        "lat": lat,
        "lon": lon,
        "distance_m": round(dist, 1),
        "distance_text": format_distance(dist),
        "address": address,
        "opening_hours": opening_hours,
        "phone": phone,
        "email": email,
        "website": website,
        "rating": rating,
    }


def _build_overpass_query(lat: float, lon: float, radius_m: int, category: Optional[str]) -> str:
    cats = [category] if (category and category in CATEGORIES) else list(CATEGORIES.keys())
    clauses = []
    for key in cats:
        for flt in CATEGORIES[key]["filters"]:
            clauses.append(f"nwr{flt}(around:{radius_m},{lat:.5f},{lon:.5f});")
    body = "".join(clauses)
    return f"[out:json][timeout:18];({body});out center 80;"


def _cache_key(lat: float, lon: float, radius_m: int, category: Optional[str]) -> str:
    return f"{lat:.3f},{lon:.3f}|{radius_m}|{category or 'all'}"


def _load_disk_cache() -> dict[str, Any]:
    if not CACHE_FILE.exists():
        return {}
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_disk_cache(data: dict[str, Any]) -> None:
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        # Keep cache bounded to 40 entries
        if len(data) > 40:
            oldest = sorted(data.items(), key=lambda kv: kv[1].get("at", 0.0))[:len(data) - 40]
            for k, _ in oldest:
                data.pop(k, None)
        tmp = CACHE_FILE.with_name(CACHE_FILE.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def fetch_nearby_places(
    lat: float,
    lon: float,
    *,
    category: str = "",
    query: str = "",
    radius_m: int = DEFAULT_RADIUS_M,
    limit: int = 30,
    timeout: float = 18.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Discover real nearby places from Overpass API with caching & offline fallback.

    Returns (places_list, meta_dict). Never raises.
    """
    import requests

    cat_key = normalize_category(category)
    rad = max(MIN_RADIUS_M, min(MAX_RADIUS_M, int(radius_m or DEFAULT_RADIUS_M)))
    ckey = _cache_key(lat, lon, rad, cat_key)
    now = time.time()

    raw_places: Optional[list[dict[str, Any]]] = None
    stale_places: Optional[list[dict[str, Any]]] = None
    from_cache = False

    with _cache_lock:
        hit = _mem_cache.get(ckey)
        if hit and (now - hit[0]) < CACHE_TTL_S:
            raw_places = hit[1]
            from_cache = True
        elif hit:
            stale_places = hit[1]
        if raw_places is None:
            disk = _load_disk_cache()
            dhit = disk.get(ckey)
            if isinstance(dhit, dict) and (now - float(dhit.get("at", 0))) < CACHE_TTL_S:
                raw_places = dhit.get("places") or []
                _mem_cache[ckey] = (float(dhit["at"]), raw_places)
                from_cache = True
            elif isinstance(dhit, dict) and dhit.get("places"):
                stale_places = dhit["places"]

    error_msg = ""
    if raw_places is None:
        ql = _build_overpass_query(lat, lon, rad, cat_key)
        last_err = ""
        for ep in OVERPASS_ENDPOINTS:
            try:
                resp = requests.post(
                    ep,
                    data={"data": ql},
                    headers={"User-Agent": "Jarvis-NearbyPlacesRadar/1.0"},
                    timeout=timeout,
                )
                if resp.status_code == 429:
                    last_err = "Overpass API rate-limited (429)."
                    continue
                resp.raise_for_status()
                elements = resp.json().get("elements") or []
                seen_ids: set[str] = set()
                parsed: list[dict[str, Any]] = []
                for el in elements:
                    item = extract_place(el, lat, lon, cat_key)
                    if item and item["id"] not in seen_ids:
                        seen_ids.add(item["id"])
                        parsed.append(item)
                parsed.sort(key=lambda x: x["distance_m"])
                raw_places = parsed
                with _cache_lock:
                    _mem_cache[ckey] = (now, parsed)
                    disk = _load_disk_cache()
                    disk[ckey] = {"at": now, "places": parsed}
                    _save_disk_cache(disk)
                break
            except Exception as e:
                last_err = str(e)
                continue

        if raw_places is None:
            if stale_places is not None:
                raw_places = stale_places
                from_cache = True
                error_msg = f"Using cached results (network unavailable: {last_err[:80]})"
            else:
                return [], {
                    "ok": False,
                    "error": f"Could not reach map places service: {last_err}",
                    "category": cat_key,
                    "radius_m": rad,
                    "cached": False,
                }

    # Apply keyword filter if requested
    q = (query or "").strip().lower()
    results = raw_places
    if q:
        results = [
            p for p in raw_places
            if q in p["name"].lower()
            or q in p["category"].lower()
            or (p.get("address") and q in p["address"].lower())
        ]

    # Recompute exact distance relative to current (lat, lon)
    for p in results:
        d = haversine_m(lat, lon, p["lat"], p["lon"])
        p["distance_m"] = round(d, 1)
        p["distance_text"] = format_distance(d)
    results.sort(key=lambda x: x["distance_m"])

    return results[:max(1, int(limit or 30))], {
        "ok": True,
        "error": error_msg,
        "category": cat_key,
        "radius_m": rad,
        "cached": from_cache,
        "total_found": len(results),
    }


def build_navigation_url(
    dest_lat: float,
    dest_lon: float,
    origin_lat: Optional[float] = None,
    origin_lon: Optional[float] = None,
    provider: str = "openstreetmap",
) -> str:
    prov = (provider or "openstreetmap").strip().lower()
    if prov == "google":
        params = {"api": "1", "destination": f"{dest_lat:.6f},{dest_lon:.6f}"}
        if origin_lat is not None and origin_lon is not None:
            params["origin"] = f"{origin_lat:.6f},{origin_lon:.6f}"
        return "https://www.google.com/maps/dir/?" + urllib.parse.urlencode(params)
    if origin_lat is not None and origin_lon is not None:
        return (
            f"https://www.openstreetmap.org/directions?engine=fossgis_osrm_car"
            f"&route={origin_lat:.6f}%2C{origin_lon:.6f}%3B{dest_lat:.6f}%2C{dest_lon:.6f}"
        )
    return f"https://www.openstreetmap.org/?mlat={dest_lat:.6f}&mlon={dest_lon:.6f}#map=16/{dest_lat:.6f}/{dest_lon:.6f}"


def fetch_route_points(
    origin_lat: float, origin_lon: float, dest_lat: float, dest_lon: float, timeout: float = 5.0
) -> list[tuple[float, float]]:
    """Fetch road polyline via public OSRM, falling back to a direct 2-point line."""
    import requests
    try:
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{origin_lon:.5f},{origin_lat:.5f};{dest_lon:.5f},{dest_lat:.5f}"
            f"?overview=full&geometries=geojson"
        )
        r = requests.get(url, timeout=timeout)
        if r.status_code == 200:
            routes = r.json().get("routes") or []
            if routes:
                coords = (routes[0].get("geometry") or {}).get("coordinates") or []
                pts = [(float(c[1]), float(c[0])) for c in coords if len(c) >= 2]
                if len(pts) >= 2:
                    return pts
    except Exception:
        pass
    return [(origin_lat, origin_lon), (dest_lat, dest_lon)]

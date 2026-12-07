"""
plugins/nearby_places.py — Nearby Places Radar for JARVIS.

Discovers real-world nearby places across 13 categories (hospitals, pharmacies,
police, fire stations, fuel, EV charging, ATMs/banks, restaurants/cafes,
hotels, supermarkets, shopping centres, parking, public transport), plots them
on JARVIS's existing Planet Watch map, and provides route navigation.
"""
from __future__ import annotations

import threading
import webbrowser
from typing import Any, Optional

from core.location import (
    PERMISSION_ASK,
    PERMISSION_DENIED,
    PERMISSION_GRANTED,
    PLUGIN_NS,
    get_location_permission,
    resolve_user_location,
    set_location_permission,
)
from core.places_radar import (
    CATEGORIES,
    DEFAULT_RADIUS_M,
    build_navigation_url,
    fetch_nearby_places,
    fetch_route_points,
    normalize_category,
)
from memory.config_manager import get_plugin_config

PLUGIN_SETTINGS = {
    "namespace": PLUGIN_NS,
    "title": "📍  NEARBY PLACES RADAR",
    "fields": [
        {"key": "location_permission", "label": "Device precise location permission",
         "type": "choice", "options": [PERMISSION_ASK, PERMISSION_GRANTED, PERMISSION_DENIED],
         "default": PERMISSION_ASK},
        {"key": "manual_location", "label": "Manual location override (city, address, or lat, lon)",
         "type": "text", "placeholder": "Blank = use device/IP location when permitted"},
        {"key": "default_radius_m", "label": "Default search radius (metres)",
         "type": "choice", "options": ["1000", "3000", "5000", "10000", "20000"],
         "default": "3000"},
        {"key": "map_provider", "label": "External turn-by-turn navigation service",
         "type": "choice", "options": ["openstreetmap", "google"], "default": "openstreetmap"},
    ],
}

PLUGIN = {
    "name": "nearby_places",
    "label": "Nearby Places Radar",
    "level": "basic",
    "tier": "core",
    "guarded": True,
    "summary": "Discover nearby hospitals, fuel, EV chargers, ATMs, restaurants, hotels, transit & more on JARVIS's map.",
    "setup": [
        "Zero API keys required (uses OpenStreetMap Overpass & Nominatim).",
        "Say: 'Jarvis, find the nearest hospital', 'Find fuel stations near me', 'Show nearby ATMs', or 'Find the nearest EV charging station'.",
    ],
    "description": (
        "Nearby Places Radar: discovers real-world places near the user's current or manually specified "
        "location, displays them as interactive pins on the Planet Watch map, and provides route navigation. "
        "Supports: hospital/clinic, pharmacy, police, fire_station, fuel, ev_charging, atm_bank, "
        "restaurant_cafe, hotel, supermarket, shopping_centre, parking, transit. "
        "Actions: 'find' / 'nearest' (search nearby places), 'select' (inspect one place by name/index), "
        "'navigate' (draw route on map + open directions), 'filter' (filter last results), "
        "'categories' (list categories), 'permission' (set location permission: granted/denied/ask)."
    ),
    "brief": (
        "Find nearby real-world places (hospital, pharmacy, police, fire, fuel, EV, ATM, food, hotel, "
        "supermarket, mall, parking, transit) on the map and get directions."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["find", "nearest", "search", "select", "navigate", "filter", "categories", "permission"],
                "description": "Action to perform (default 'find').",
            },
            "category": {
                "type": "STRING",
                "description": "Place category: hospital, pharmacy, police, fire_station, fuel, ev_charging, atm_bank, restaurant_cafe, hotel, supermarket, shopping_centre, parking, transit, or 'all'.",
            },
            "query": {
                "type": "STRING",
                "description": "Optional keyword filter (e.g. 'Shell', 'Starbucks', '24/7').",
            },
            "location": {
                "type": "STRING",
                "description": "Optional manual location override (city, address, or 'lat, lon').",
            },
            "radius_m": {
                "type": "INTEGER",
                "description": "Search radius in metres (250–50000).",
            },
            "radius_km": {
                "type": "NUMBER",
                "description": "Search radius in kilometres (e.g. 5).",
            },
            "place_name": {
                "type": "STRING",
                "description": "Place name for 'select' or 'navigate'.",
            },
            "index": {
                "type": "INTEGER",
                "description": "1-based index from last results for 'select' or 'navigate'.",
            },
            "permission_state": {
                "type": "STRING",
                "enum": ["granted", "denied", "ask"],
                "description": "For action='permission': set precise device location permission.",
            },
        },
        "required": [],
    },
}

_state_lock = threading.Lock()
_last_state: dict[str, Any] = {"location": None, "places": [], "selected": None, "radius_m": DEFAULT_RADIUS_M}


def _format_place_details(pl: dict[str, Any]) -> str:
    lines = [f"{pl['name']} ({pl['category']}) — {pl['distance_text']}"]
    if pl.get("address"):
        lines.append(f"Address: {pl['address']}")
    if pl.get("opening_hours"):
        lines.append(f"Hours: {pl['opening_hours']}")
    if pl.get("phone"):
        lines.append(f"Phone: {pl['phone']}")
    if pl.get("rating"):
        lines.append(f"Rating: {pl['rating']}")
    if pl.get("website"):
        lines.append(f"Website: {pl['website']}")
    return "\n".join(lines)


def _to_map_pin(pl: dict[str, Any], origin: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    pin = dict(pl)
    pin["label"] = pl["name"][:28]
    if origin:
        pin["origin"] = {"lat": origin["lat"], "lon": origin["lon"]}
    return pin


def _push_to_map(player, loc: dict[str, Any], places: list[dict[str, Any]],
                 radius_m: int, lines: Optional[list[dict]] = None,
                 selected: Optional[dict[str, Any]] = None) -> None:
    if player is None:
        return
    try:
        from plugins import planet_watch as pw
        pins = [_to_map_pin(pl, origin=loc) for pl in places[:30]]
        span_km = max(1.0, (radius_m / 1000.0) * 1.35)
        card = [
            ("big", "#5ad2ff", f"NEARBY RADAR ({len(places)})"),
            ("mid", "#eaf6ff", f"Location: {loc['label']} [{loc['precision']}]"),
        ]
        if selected:
            card.append(("mid", selected.get("color") or "#5ad2ff",
                         f"{selected['name']} · {selected['distance_text']}"))
            if selected.get("address"):
                card.append(("small", "#8ea6b8", selected["address"][:55]))
        pw.show_pins_on_map(
            player,
            center_lat=selected["lat"] if selected else loc["lat"],
            center_lon=selected["lon"] if selected else loc["lon"],
            span_km=2.0 if selected else span_km,
            pins=pins,
            radius_m=float(radius_m),
            lines=lines or [],
            card_lines=card,
            home={"lat": loc["lat"], "lon": loc["lon"], "label": f"You ({loc['precision']})"},
        )
    except Exception as exc:
        print(f"[NearbyPlaces] map update error: {exc}")


def _pick_place(place_name: str = "", index: Any = None) -> Optional[dict[str, Any]]:
    with _state_lock:
        places = list(_last_state.get("places") or [])
        selected = _last_state.get("selected")
    if not places:
        return selected
    if index is not None:
        try:
            idx = int(index) - 1
            if 0 <= idx < len(places):
                return places[idx]
        except (TypeError, ValueError):
            pass
    if place_name:
        q = place_name.strip().lower()
        for pl in places:
            if q in pl["name"].lower():
                return pl
    return selected or places[0]


def _run_search(parameters: dict[str, Any], player=None) -> str:
    cfg = get_plugin_config(PLUGIN_NS) or {}
    action = str(parameters.get("action") or "find").strip().lower()
    category = str(parameters.get("category") or "").strip()
    query = str(parameters.get("query") or "").strip()
    manual_loc = str(parameters.get("location") or "").strip()

    if parameters.get("radius_m") is not None:
        radius_m = int(parameters["radius_m"])
    elif parameters.get("radius_km") is not None:
        radius_m = int(float(parameters["radius_km"]) * 1000)
    else:
        radius_m = int(cfg.get("default_radius_m") or DEFAULT_RADIUS_M)

    loc, status = resolve_user_location(
        manual_loc,
        player=player,
        on_permission_granted=lambda: _run_search(parameters, player=player),
    )
    if loc is None:
        return status

    if player and hasattr(player, "write_log"):
        player.write_log(
            f"Nearby Radar: Searching {category or 'all categories'} within {radius_m}m "
            f"({loc['precision']} location: {loc['label']})"
        )

    places, meta = fetch_nearby_places(
        loc["lat"], loc["lon"],
        category=category,
        query=query,
        radius_m=radius_m,
        limit=30,
    )
    if not meta.get("ok"):
        return f"Nearby Places Radar error ({loc['precision']} location): {meta.get('error')}"

    with _state_lock:
        _last_state["location"] = loc
        _last_state["places"] = places
        _last_state["radius_m"] = meta["radius_m"]
        _last_state["selected"] = places[0] if places else None

    if not places:
        _push_to_map(player, loc, [], meta["radius_m"])
        return (
            f"No matching places found within {meta['radius_m'] / 1000:.1f} km of "
            f"{loc['label']} ({loc['precision']} location)."
        )

    selected = places[0] if action == "nearest" else None
    _push_to_map(player, loc, places, meta["radius_m"], selected=selected)

    if player and hasattr(player, "show_content"):
        header = f"NEARBY PLACES ({loc['precision'].upper()}: {loc['label']})"
        body = "\n\n".join(f"{i}. {_format_place_details(pl)}" for i, pl in enumerate(places[:10], 1))
        player.show_content(header, body)

    nearest = places[0]
    cache_note = " (cached)" if meta.get("cached") else ""
    if action == "nearest":
        return (
            f"Nearest {nearest['category'].rstrip('s').lower()} ({loc['precision']} location): "
            f"{_format_place_details(nearest)}{cache_note}"
        )

    top_names = ", ".join(f"{pl['name']} ({pl['distance_text']})" for pl in places[:4])
    return (
        f"Found {meta.get('total_found', len(places))} places within {meta['radius_m'] / 1000:.1f} km "
        f"({loc['precision']} location: {loc['label']}){cache_note}. Closest: {top_names}."
    )


def run(parameters: dict[str, Any], player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "find").strip().lower()

    try:
        if action == "categories":
            cats = ", ".join(f"{k} ({v['label']})" for k, v in CATEGORIES.items())
            return f"Supported Nearby Places Radar categories: {cats}."

        if action == "permission":
            state = str(p.get("permission_state") or "").strip().lower()
            if not state:
                return f"Current device location permission is '{get_location_permission()}'."
            saved = set_location_permission(state)
            return f"Device location permission set to '{saved}'."

        if action == "filter":
            with _state_lock:
                loc = _last_state.get("location")
                places = list(_last_state.get("places") or [])
                rad = int(_last_state.get("radius_m") or DEFAULT_RADIUS_M)
            if not places or not loc:
                return "No active places loaded yet. Ask me to find nearby places first."
            cat = normalize_category(str(p.get("category") or ""))
            q = str(p.get("query") or "").strip().lower()
            filtered = [
                pl for pl in places
                if (not cat or pl.get("category_key") == cat)
                and (not q or q in pl["name"].lower() or (pl.get("address") and q in pl["address"].lower()))
            ]
            _push_to_map(player, loc, filtered, rad)
            if not filtered:
                return "No places in the current results match that filter."
            return f"Filtered to {len(filtered)} place(s). Closest: {filtered[0]['name']} ({filtered[0]['distance_text']})."

        if action == "select":
            pl = _pick_place(str(p.get("place_name") or ""), p.get("index"))
            if not pl:
                return "No place found to select. Search for nearby places first."
            with _state_lock:
                _last_state["selected"] = pl
                loc = _last_state.get("location")
                places = list(_last_state.get("places") or [pl])
                rad = int(_last_state.get("radius_m") or DEFAULT_RADIUS_M)
            if loc:
                _push_to_map(player, loc, places, rad, selected=pl)
            if player and hasattr(player, "show_content"):
                player.show_content(pl["name"], _format_place_details(pl))
            return _format_place_details(pl)

        if action == "navigate":
            pl = _pick_place(str(p.get("place_name") or ""), p.get("index"))
            if not pl:
                return "No destination selected. Find a nearby place first."
            with _state_lock:
                loc = _last_state.get("location")
                places = list(_last_state.get("places") or [pl])
                rad = int(_last_state.get("radius_m") or DEFAULT_RADIUS_M)
            cfg = get_plugin_config(PLUGIN_NS) or {}
            prov = str(cfg.get("map_provider") or "openstreetmap")
            if loc:
                pts = fetch_route_points(loc["lat"], loc["lon"], pl["lat"], pl["lon"])
                lines = [pts]
                _push_to_map(player, loc, places, rad, lines=lines, selected=pl)
                url = build_navigation_url(pl["lat"], pl["lon"], loc["lat"], loc["lon"], provider=prov)
            else:
                url = build_navigation_url(pl["lat"], pl["lon"], provider=prov)
            try:
                webbrowser.open(url)
            except Exception:
                pass
            return f"Route to {pl['name']} ({pl['distance_text']}) plotted on the map and opened in {prov}."

        if action in ("find", "nearest", "search"):
            return _run_search(p, player=player)

        return f"Unknown Nearby Places Radar action '{action}'."

    except Exception as e:
        return f"Nearby Places Radar error: {e}"

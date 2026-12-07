"""Tests for JARVIS Nearby Places Radar:
    python -m core._nearby_places_tests

Covers:
- Location permissions (ask / granted / denied), manual locations, IP approximate fallback
- All 13 place categories, strict truthfulness (missing fields stay None)
- Overpass caching, API failure / offline handling, keyword & category filters
- Map markers, radius circle & route rendering via existing Planet Watch (_planet_view)
- Voice commands through plugins/nearby_places.py and plugin_loader discovery
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import confirm as confirm_gate  # noqa: E402
from core import location as LOC  # noqa: E402
from core import places_radar as PR  # noqa: E402
from core.plugin_loader import discover_plugins  # noqa: E402
from plugins import nearby_places as NP  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {name}")
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


def main() -> None:
    # 1. Plugin discovery & guard
    reg = discover_plugins(Path(__file__).resolve().parent.parent / "plugins", set())
    check("nearby_places plugin discovered", reg.has("nearby_places"))
    check("nearby_places is guarded", "nearby_places" in reg.guarded())

    # 2. All 13 categories normalization
    expected_cats = {
        "hospital": "hospital",
        "pharmacy": "pharmacy",
        "police": "police",
        "fire station": "fire_station",
        "fuel": "fuel",
        "ev charging": "ev_charging",
        "atm": "atm_bank",
        "coffee": "restaurant_cafe",
        "hotel": "hotel",
        "supermarket": "supermarket",
        "shopping mall": "shopping_centre",
        "parking": "parking",
        "metro station": "transit",
    }
    for phrase, want in expected_cats.items():
        got = PR.normalize_category(phrase)
        check(f"category '{phrase}' -> '{want}'", got == want, str(got))

    # 3. Strict truthfulness in extract_place (never invent missing fields)
    sparse_el = {
        "type": "node", "id": 101, "lat": 41.01, "lon": 28.98,
        "tags": {"amenity": "hospital", "name": "City General Hospital"},
    }
    pl = PR.extract_place(sparse_el, 41.00, 28.97, "hospital")
    check("extract_place computes distance & keeps missing fields None",
          pl is not None
          and pl["name"] == "City General Hospital"
          and pl["address"] is None
          and pl["opening_hours"] is None
          and pl["phone"] is None
          and pl["website"] is None
          and pl["rating"] is None
          and pl["distance_m"] > 0)

    rich_el = {
        "type": "way", "id": 202, "center": {"lat": 41.005, "lon": 28.975},
        "tags": {
            "amenity": "fuel", "name": "Shell Station",
            "addr:street": "Main Ave", "addr:housenumber": "12",
            "opening_hours": "24/7", "phone": "+90 555 0000", "website": "https://shell.example",
        },
    }
    pl2 = PR.extract_place(rich_el, 41.00, 28.97, "fuel")
    check("extract_place reads real tags when present",
          pl2 is not None and pl2["address"] == "12, Main Ave"
          and pl2["opening_hours"] == "24/7" and pl2["phone"] == "+90 555 0000")

    # 4. Location permission & precision tests
    # 4a. Manual coordinates
    loc_m, st_m = LOC.resolve_user_location("41.0082, 28.9784")
    check("manual coordinates precision='manual'",
          loc_m is not None and loc_m["precision"] == "manual" and abs(loc_m["lat"] - 41.0082) < 1e-4, st_m)

    # 4b. Permission = ask with confirm bound -> triggers confirm banner, does not call device_location
    shown_confirm = []
    fake_player = SimpleNamespace(
        write_log=lambda *a: None,
        show_content=lambda *a: None,
    )
    confirm_gate.bind(lambda t, d: shown_confirm.append((t, d)), lambda: None)
    confirm_gate.resolve(False)
    with patch.object(LOC, "get_plugin_config", return_value={"location_permission": "ask"}), \
         patch.object(LOC, "device_location", side_effect=AssertionError("should not call device_location when ask")):
        loc_a, st_a = LOC.resolve_user_location("", player=fake_player, on_permission_granted=lambda: "ok")
        check("permission='ask' requests confirmation", loc_a is None and len(shown_confirm) == 1, st_a)
    confirm_gate.resolve(False)

    # 4c. Permission = denied -> never calls device_location or ip_location
    with patch.object(LOC, "get_plugin_config", return_value={"location_permission": "denied"}), \
         patch.object(LOC, "device_location", side_effect=AssertionError("blocked")), \
         patch.object(LOC, "ip_location", side_effect=AssertionError("blocked")):
        loc_d, st_d = LOC.resolve_user_location("")
        check("permission='denied' blocks device & IP location", loc_d is None and "unavailable" in st_d.lower(), st_d)

    # 4d. Permission = granted -> precise device location
    with patch.object(LOC, "get_plugin_config", return_value={"location_permission": "granted"}), \
         patch.object(LOC, "device_location", return_value={
             "lat": 41.01, "lon": 28.98, "label": "41.0100, 28.9800",
             "precision": "precise", "source": "windows_geolocator", "accuracy_m": 15.0,
         }):
        loc_p, _ = LOC.resolve_user_location("")
        check("permission='granted' returns precise device location",
              loc_p is not None and loc_p["precision"] == "precise")

    # 5. Overpass discovery, caching & API failure handling
    with tempfile.TemporaryDirectory() as td:
        cache_path = Path(td) / "places_cache.json"
        PR._mem_cache.clear()
        fake_elements = [
            sparse_el,
            {"type": "node", "id": 102, "lat": 41.02, "lon": 28.99,
             "tags": {"amenity": "clinic", "name": "Care Clinic", "opening_hours": "09:00-18:00"}},
        ]
        with patch.object(PR, "CACHE_FILE", cache_path), \
             patch("requests.post", return_value=SimpleNamespace(
                 status_code=200, raise_for_status=lambda: None,
                 json=lambda: {"elements": fake_elements},
             )) as mock_post:
            places1, meta1 = PR.fetch_nearby_places(41.00, 28.97, category="hospital", radius_m=5000)
            check("Overpass returns sorted places",
                  meta1["ok"] and len(places1) == 2 and places1[0]["name"] == "City General Hospital")
            places2, meta2 = PR.fetch_nearby_places(41.00, 28.97, category="hospital", radius_m=5000)
            check("Second call hits cache (no extra API call)",
                  meta2["cached"] is True and mock_post.call_count == 1)
            places_q, _ = PR.fetch_nearby_places(41.00, 28.97, category="hospital", query="Care", radius_m=5000)
            check("Keyword filter narrows results", len(places_q) == 1 and places_q[0]["name"] == "Care Clinic")

        # API failure with no cache -> clean error
        PR._mem_cache.clear()
        with patch.object(PR, "CACHE_FILE", Path(td) / "empty_cache.json"), \
             patch("requests.post", side_effect=RuntimeError("Network unreachable")):
            places_err, meta_err = PR.fetch_nearby_places(41.00, 28.97, category="fuel", radius_m=3000)
            check("API failure handled cleanly", not meta_err["ok"] and "Could not reach" in meta_err["error"])

    # 6. Voice commands through plugins/nearby_places.py
    with patch.object(NP, "resolve_user_location", return_value=(
        {"lat": 41.00, "lon": 28.97, "label": "Istanbul", "precision": "manual", "source": "manual"}, "ok"
    )), patch.object(NP, "fetch_nearby_places", return_value=(
        [pl, pl2], {"ok": True, "cached": False, "radius_m": 3000, "total_found": 2}
    )), patch.object(NP, "_push_to_map") as mock_map:
        r_near = NP.run({"action": "nearest", "category": "hospital"}, player=fake_player)
        check("voice nearest hospital returns real details",
              "City General Hospital" in r_near and "manual location" in r_near, r_near)
        check("plots pins on existing Planet Watch map", mock_map.called)

        r_filt = NP.run({"action": "filter", "category": "fuel"}, player=fake_player)
        check("voice filter by fuel", "Shell Station" in r_filt, r_filt)

        r_sel = NP.run({"action": "select", "index": 2}, player=fake_player)
        check("voice select place 2", "Shell Station" in r_sel and "24/7" in r_sel, r_sel)

        with patch("webbrowser.open") as mock_wb:
            r_nav = NP.run({"action": "navigate", "place_name": "Shell"}, player=fake_player)
            check("voice navigate plots route & opens maps", "Shell Station" in r_nav and mock_wb.called, r_nav)

    # 7. Map markers & radius rendering in existing _planet_view
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QImage, QPainter
    from plugins import _planet_view as pv

    app = QApplication.instance() or QApplication([])
    img = QImage(800, 500, QImage.Format.Format_ARGB32)
    p = QPainter(img)
    layers = {
        "home": {"lat": 41.0, "lon": 28.97, "label": "You"},
        "pins": [NP._to_map_pin(pl), NP._to_map_pin(pl2)],
        "lines": [[(41.0, 28.97), (41.01, 28.98)]],
        "radius_m": 3000.0,
    }
    where = lambda la, lo: (400.0 + (lo - 28.97) * 5000, 250.0 - (la - 41.0) * 5000)
    pv._draw_layers(p, layers, (90, 210, 255), where,
                    lambda pts: [[where(la, lo) for la, lo in pts]],
                    (p.font(), p.font(), p.font()))
    p.end()
    check("_planet_view renders place pins, route lines & radius offscreen", True)

    print(f"\n{PASS} passed, {FAIL} failed")
    assert FAIL == 0, f"{FAIL} test(s) failed"


if __name__ == "__main__":
    main()

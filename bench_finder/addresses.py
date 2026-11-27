"""Bench addresses from the street they are on (PDOK Locatieserver, Dutch BAG/NWB).

Google's reverse geocode names the nearest building's address point, which on a
corner or a quay is often a building round the corner (Lauriergracht 146 for a
bench on the Elandsgracht, 2026-11-18). Here the street is the nearest named
road (NWB), and the number the nearest BAG address on that street.

    uv run python -m bench_finder.addresses fetch      # cache data/pdok_addresses.jsonl
    uv run python -m bench_finder.addresses compare    # how many differ from Google
    uv run python -m bench_finder.addresses places     # park/square names (osm_context cache)

Off the street (more than 25 m from a road) a bench is named after the OSM park
or square it is in ("Westerpark", not "Haarlemmerweg 8C"), else the nearest
street without a number. Amsterdam, 2026-11-27: 722 of 1,726 off-street benches
sit in a named park or square.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from typing import TYPE_CHECKING

import aiohttp

from bench_finder.coverage import city_cache


if TYPE_CHECKING:
    from pathlib import Path


CACHE = city_cache("data/pdok_addresses.jsonl")  # keyed by bench id
PLACES = city_cache("data/osm_places.json")  # bench id -> park/square name
API = "https://api.pdok.nl/bzk/locatieserver/search/v3_1/reverse"
NUMBER_MAX_M = 40.0  # farther than this, name the street only ("Vondelpark" paths)


def load(cache: Path = CACHE) -> dict[int, dict]:
    out: dict[int, dict] = {}
    if cache.exists():
        for line in cache.read_text().splitlines():
            r = json.loads(line)
            out[r["id"]] = r
    return out


ON_STREET_M = 25.0  # nearer than this the bench is on the street; else in a park/square


def address(r: dict, google: str | None = None, place: str | None = None) -> str | None:
    """'Elandsgracht 148', or 'Elandsgracht' when no number on it is close.

    Off the street (a park, a square behind buildings): the named park or square
    it is in, else the nearest street without a number. Google's name is the
    last resort, unless it is a plus code ('9V5F+V2 Amsterdam')."""
    street = r.get("street")
    off_street = r.get("street_m") is None or r["street_m"] > ON_STREET_M
    if off_street and place:
        return place
    if not street:
        return google if google and "+" not in google else None
    if off_street:
        return street
    for a in r.get("addresses", []):
        n = str(a.get("number") or "")
        # Bridges carry their own register numbers ("Halvemaansbrug 0221").
        if a["street"] == street and a["m"] <= NUMBER_MAX_M and not n.startswith("0"):
            return f"{street} {n}{a.get('letter') or ''}"
    return street


async def _get(session, lat: float, lng: float, kind: str, rows: int) -> list[dict]:
    params = {
        "lat": lat,
        "lon": lng,
        "type": kind,
        "rows": rows,
        "fl": "straatnaam,huisnummer,huisletter,afstand",
    }
    for attempt in range(4):
        try:
            async with session.get(API, params=params) as r:
                r.raise_for_status()
                return (await r.json())["response"]["docs"]
        except (TimeoutError, aiohttp.ClientError):
            await asyncio.sleep(2**attempt)
    raise RuntimeError("PDOK unreachable")


async def _fetch(db: str) -> dict:
    from bench_finder.vantage import load_benches

    done = load()
    todo = [b for b in load_benches(db) if b.id not in done]
    sem = asyncio.Semaphore(6)
    stats = {"todo": len(todo), "fetched": 0, "failed": 0}
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=30),
        headers={"User-Agent": "bench-finder"},
    ) as session:

        async def one(b) -> None:
            async with sem:
                try:
                    roads = await _get(session, b.lat, b.lng, "weg", 1)
                    addrs = await _get(session, b.lat, b.lng, "adres", 15)
                except RuntimeError:
                    stats["failed"] += 1
                    return
            rec = {
                "id": b.id,
                "street": roads[0].get("straatnaam") if roads else None,
                "street_m": round(roads[0]["afstand"], 1) if roads else None,
                "addresses": [
                    {
                        "street": a.get("straatnaam"),
                        "number": a.get("huisnummer"),
                        "letter": a.get("huisletter"),
                        "m": round(a["afstand"], 1),
                    }
                    for a in addrs
                ],
            }
            with CACHE.open("a") as f:
                f.write(json.dumps(rec) + "\n")
            stats["fetched"] += 1
            if stats["fetched"] % 500 == 0:
                print(stats, flush=True)

        await asyncio.gather(*(one(b) for b in todo))
    return stats


def _place_kind(t: dict) -> str | None:
    if t.get("leisure") in ("park", "garden", "nature_reserve"):
        return "park"
    if t.get("leisure") == "playground":
        return "playground"
    if t.get("place") == "square" or (
        t.get("highway") == "pedestrian" and t.get("area") == "yes"
    ):
        return "square"
    if t.get("landuse") in ("recreation_ground", "village_green"):
        return "park"
    return None


def places(db: str) -> dict:
    """Name each bench after the named park or square it stands in (smallest
    wins; a playground only when nothing else contains it)."""
    from pyproj import Transformer
    from shapely.geometry import LineString, Point, Polygon
    from shapely.ops import polygonize, unary_union
    from shapely.strtree import STRtree

    from bench_finder.osm_context import CACHE as CONTEXT
    from bench_finder.vantage import load_benches

    tr = Transformer.from_crs(4326, 28992, always_xy=True)
    polys, names = [], []
    for el in json.loads(CONTEXT.read_text()):
        tags = el.get("tags", {})
        kind = _place_kind(tags)
        if not tags.get("name") or not kind:
            continue
        geoms = (
            [el["geometry"]]
            if "geometry" in el
            else [
                m["geometry"]
                for m in el.get("members", [])
                if m.get("role") in ("outer", "") and m.get("geometry")
            ]
        )
        rings = [[tr.transform(q["lon"], q["lat"]) for q in g if q] for g in geoms if g]
        if el["type"] == "relation":
            found = list(
                polygonize(unary_union([LineString(r) for r in rings if len(r) > 1]))
            )
        else:
            found = [Polygon(r) for r in rings if len(r) >= 4 and r[0] == r[-1]]
        for poly in found:
            polys.append(poly if poly.is_valid else poly.buffer(0))
            names.append((kind == "playground", tags["name"]))
    tree = STRtree(polys)
    out: dict[str, str] = {}
    for b in load_benches(db):
        pt = Point(*tr.transform(b.lng, b.lat))
        hits = [
            (names[i][0], polys[i].area, names[i][1])
            for i in tree.query(pt)
            if polys[i].contains(pt)
        ]
        if hits:
            out[str(b.id)] = min(hits)[2]
    PLACES.write_text(json.dumps(out, ensure_ascii=False))
    return {"benches_in_named_place": len(out), "cache": str(PLACES)}


def load_places(path: Path = PLACES) -> dict[int, str]:
    return (
        {int(k): v for k, v in json.loads(path.read_text()).items()}
        if path.exists()
        else {}
    )


def compare(db: str) -> dict:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    google = dict(
        conn.execute("SELECT bench_candidate_id, street_name FROM reverse_geocodes")
    )
    conn.close()
    stats = {"benches": 0, "same_street": 0, "other_street": 0, "no_google": 0}
    examples = []
    import random

    rng = random.Random(2)
    for bid, r in load().items():
        old = google.get(bid)
        new = address(r, old)
        if not new:
            continue
        stats["benches"] += 1
        if not old:
            stats["no_google"] += 1
        elif old == new or old.startswith(
            new.split(" ")[0] if False else new.rsplit(" ", 1)[0]
        ):
            stats["same_street"] += 1
        else:
            stats["other_street"] += 1
            examples.append((bid, old, new))
    return {**stats, "examples": rng.sample(examples, min(20, len(examples)))}


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("cmd", choices=["fetch", "compare", "places"])
    ap.add_argument("--db", default="data/benches.db")
    a = ap.parse_args()
    if a.cmd == "fetch":
        print(asyncio.run(_fetch(a.db)))
    elif a.cmd == "places":
        print(places(a.db))
    else:
        for k, v in compare(a.db).items():
            print(k, v)


if __name__ == "__main__":
    main()

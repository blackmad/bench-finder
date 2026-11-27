"""What is around a bench, from OpenStreetMap: free features for "looks at".

Flash-Lite told us what each Amsterdam bench looks at (water, park, playground,
square, quiet or busy street, courtyard). Most of that is in OSM: the water,
the park, the playground, the road classes, how built-up it is. ``fetch`` pulls
those layers for the coverage box tile by tile (Overpass mirrors) into one
cache per city; ``features`` turns them into numbers per bench, in RD metres.

    uv run python -m bench_finder.osm_context fetch      # BENCH_CITY picks the city
"""

from __future__ import annotations

import argparse
import json
import math
import time
from typing import TYPE_CHECKING

import numpy as np
from pyproj import Transformer
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from bench_finder.coverage import CITY, COVERAGE_BBOX, city_cache


if TYPE_CHECKING:
    from pathlib import Path

CACHE = city_cache("data/osm_context.json")

# Area layers: Overpass filters per layer (ways and multipolygon relations).
AREAS = {
    "water": ['nwr["natural"="water"]', 'nwr["waterway"="riverbank"]'],
    "park": [
        'nwr["leisure"~"^(park|garden|nature_reserve)$"]',
        'nwr["landuse"~"^(grass|recreation_ground|village_green|meadow|forest)$"]',
        'nwr["natural"~"^(wood|grassland|scrub)$"]',
    ],
    "playground": ['nwr["leisure"="playground"]'],
    "square": [
        'nwr["place"="square"]',
        'nwr["highway"="pedestrian"]["area"="yes"]',
        'nwr["area:highway"="pedestrian"]',
    ],
}
# Line layers: highway classes.
ROADS = {
    "busy": "trunk|trunk_link|primary|primary_link|secondary|secondary_link|tertiary|tertiary_link",
    "quiet": "residential|living_street|unclassified|service",
    "path": "footway|cycleway|path|pedestrian|steps|bridleway",
}
RADII = (15, 30, 60)


def _query(box: tuple[float, float, float, float]) -> str:
    w, s, e, n = box
    bb = f"({s},{w},{n},{e})"
    areas = "".join(f"{f}{bb};" for fs in AREAS.values() for f in fs)
    roads = "|".join(ROADS.values())
    return (
        "[out:json][timeout:240];"
        f"({areas}way[\"highway\"~\"^({roads})$\"]{bb};);out geom tags;"
        f"way[\"building\"]{bb};out center;"
    )


def fetch(
    box: tuple[float, float, float, float] = COVERAGE_BBOX,
    grid: int = 4,
    cache: Path = CACHE,
) -> dict:
    from bench_finder.clients.overpass_client import post_with_mirrors
    from bench_finder.import_osm import tiles

    seen: dict[tuple[str, int], dict] = {}
    for k, t in enumerate(tiles(box, grid), 1):
        els = post_with_mirrors(_query(t), timeout=300)["elements"]
        for el in els:
            seen[(el["type"], el["id"])] = el
        print(f"tile {k}/{grid * grid}: {len(els)} elements", flush=True)
        time.sleep(2)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(list(seen.values())))
    return {"elements": len(seen), "cache": str(cache)}


def _layer(tags: dict) -> str | None:
    import re

    for name, filters in AREAS.items():
        for f in filters:
            for k, v in re.findall(r'\["([^"]+)"(?:=|~)"([^"]+)"\]', f):
                val = tags.get(k)
                if val is None:
                    break
                if not re.fullmatch(v.strip("^$"), val):
                    break
            else:
                return name
    return None


def _road_class(hw: str | None) -> str | None:
    for name, kinds in ROADS.items():
        if hw in kinds.split("|"):
            return name
    return None


class Context:
    """The cached layers as shapely geometries in RD New (EPSG:28992) metres."""

    def __init__(self, cache: Path = CACHE) -> None:
        self.tr = Transformer.from_crs(4326, 28992, always_xy=True)
        els = json.loads(cache.read_text())
        areas: dict[str, list] = {k: [] for k in AREAS}
        roads: dict[str, list] = {k: [] for k in ROADS}
        buildings = []
        for el in els:
            tags = el.get("tags", {})
            if "building" in tags and "center" in el:
                c = el["center"]
                buildings.append(self.tr.transform(c["lon"], c["lat"]))
                continue
            rings = self._rings(el)
            if not rings:
                continue
            road = _road_class(tags.get("highway"))
            layer = _layer(tags)
            if road and layer != "square":
                roads[road].extend(LineString(r) for r in rings if len(r) > 1)
            elif layer and el["type"] == "relation":
                # A multipolygon's outer ring is often split over many ways.
                lines = [LineString(r) for r in rings if len(r) > 1]
                areas[layer].extend(polygonize(unary_union(lines)))
            elif layer:
                for r in rings:
                    if len(r) >= 4 and r[0] == r[-1]:
                        p = Polygon(r)
                        areas[layer].append(p if p.is_valid else p.buffer(0))
        self.areas = {k: (v, STRtree(v)) for k, v in areas.items() if v}
        self.roads = {k: (v, STRtree(v)) for k, v in roads.items() if v}
        self.buildings = np.array(buildings) if buildings else np.zeros((0, 2))

    def _rings(self, el: dict) -> list[list[tuple[float, float]]]:
        geoms = [el["geometry"]] if "geometry" in el else []
        geoms += [  # multipolygon outers (inner rings ignored)
            m["geometry"]
            for m in el.get("members", [])
            if m.get("role") in ("outer", "") and m.get("geometry")
        ]
        return [
            [self.tr.transform(q["lon"], q["lat"]) for q in g if q] for g in geoms if g
        ]

    def features(self, lat: float, lng: float) -> dict[str, float]:
        x, y = self.tr.transform(lng, lat)
        p = Point(x, y)
        out: dict[str, float] = {}
        for name in AREAS:
            geoms, tree = self.areas.get(name, ([], None))
            near = [geoms[i] for i in tree.query(p.buffer(max(RADII)))] if tree else []
            for r in RADII:
                disc = p.buffer(r, quad_segs=8)
                inter = sum(g.intersection(disc).area for g in near if g.intersects(disc))
                out[f"{name}_frac{r}"] = min(inter / disc.area, 1.0)
            out[f"{name}_in"] = float(any(g.contains(p) for g in near))
            d = min((g.distance(p) for g in near), default=200.0)
            out[f"{name}_dist"] = math.log1p(min(d, 200.0))
        for name in ROADS:
            geoms, tree = self.roads.get(name, ([], None))
            near = [geoms[i] for i in tree.query(p.buffer(200))] if tree else []
            d = min((g.distance(p) for g in near), default=200.0)
            out[f"road_{name}_dist"] = math.log1p(min(d, 200.0))
        if len(self.buildings):
            d2 = ((self.buildings - (x, y)) ** 2).sum(axis=1)
            for r in (30, 60):
                out[f"buildings{r}"] = math.log1p(int((d2 <= r * r).sum()))
        return out


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--grid", type=int, default=4)
    a = ap.parse_args()
    if a.cmd == "fetch":
        print(CITY, fetch(grid=a.grid))


if __name__ == "__main__":
    main()

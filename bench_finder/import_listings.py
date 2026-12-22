"""Import benches scraped from another map, with where each one came from.

The input is a snapshot (``bench_finder.scrape_maps`` writes them): what one map listed
on one day.

    {"source": "DE_BUURT", "source_url": "https://...", "retrieved_at": "2026-12-22T13:00:00+00:00",
     "listings": [{"external_id": "42", "lat": 52.37, "lng": 4.89,
                   "url": "https://...", "name": "...", "raw": {...}}]}

``url``, ``name``, ``raw`` (the record as the map gave it) and ``tags`` (OSM-style, added
to the candidate's own) are optional. A snapshot whose positions are better than most can
set a smaller ``dedupe_m``, so that a bench next to a known one is not merged into it.

A listing within ``dedupe_m`` (default ``DEDUPE_M``) of a known candidate is merged into the nearest one; the others
become ``bench_candidates`` rows, pending, under one new search. Either way the listing
gets a ``bench_candidate_sources`` row, so every bench keeps all the maps that list it.
Re-running a snapshot adds nothing.

    uv run python -m bench_finder.migrate
    uv run python -m bench_finder.import_listings SNAPSHOT.json [--dry-run] [--bbox amsterdam]

Then ``bench-finder fetch-images --search-id N``, as for any search.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from bench_finder.coverage import CITY, parse_bbox
from bench_finder.import_bgt import DEDUPE_M, metres
from bench_finder.models.enums import DataSource


def _cell(lat: float, lng: float) -> tuple[int, int]:
    return round(lat * 1000), round(lng * 1000)


class _Nearby:
    """Known candidates by position."""

    def __init__(self) -> None:
        self.grid: dict[tuple[int, int], list[tuple[int, float, float]]] = defaultdict(
            list
        )

    def add(self, cid: int, lat: float, lng: float) -> None:
        self.grid[_cell(lat, lng)].append((cid, lat, lng))

    def nearest(
        self, lat: float, lng: float, within: float
    ) -> tuple[int, float] | None:
        """(candidate id, metres) of the closest one nearer than ``within``."""
        y, x = _cell(lat, lng)
        found = [
            (metres((lat, lng), (plat, plng)), cid)
            for dy in (-1, 0, 1)
            for dx in (-1, 0, 1)
            for cid, plat, plng in self.grid.get((y + dy, x + dx), ())
        ]
        if not found:
            return None
        d, cid = min(found)
        return (cid, d) if d < within else None


def run(
    db: str,
    snapshot: dict,
    bbox: tuple[float, float, float, float] | None = None,
    dry_run: bool = False,
) -> dict:
    source = DataSource(snapshot["source"]).name
    source_url = snapshot["source_url"]
    retrieved = (
        datetime.fromisoformat(snapshot["retrieved_at"])
        .astimezone(UTC)
        .isoformat(sep=" ")
    )
    listings = snapshot["listings"]
    within = snapshot.get("dedupe_m", DEDUPE_M)
    if not 0 < within <= DEDUPE_M:  # the grid only holds neighbours this close
        raise ValueError(f"dedupe_m must be above 0 and at most {DEDUPE_M}")
    ids = [str(x["external_id"]) for x in listings]
    if len(set(ids)) != len(ids):
        raise ValueError("snapshot repeats an external_id")

    conn = sqlite3.connect(db, timeout=300)
    try:
        nearby = _Nearby()
        for row in conn.execute("SELECT id, lat, lng FROM bench_candidates"):
            nearby.add(*row)
        seen = {
            e
            for (e,) in conn.execute(
                "SELECT external_id FROM bench_candidate_sources WHERE source=?",
                (source,),
            )
        }
        if bbox:
            w, s, e, n = bbox
            inside = [x for x in listings if s <= x["lat"] <= n and w <= x["lng"] <= e]
        else:
            inside = listings
        todo = [x for x in inside if str(x["external_id"]) not in seen]

        # One transaction: a dry run does the same work and rolls it back.
        now = datetime.now(UTC).isoformat(sep=" ")
        search_id = None
        created = merged = 0
        for x in todo:
            lat, lng, ext = x["lat"], x["lng"], str(x["external_id"])
            hit = nearby.nearest(lat, lng, within)
            if hit:
                cid, dist = hit
                merged += 1
            else:
                if search_id is None:
                    search_id = conn.execute(
                        "INSERT INTO searches (query, start_lat, start_lng, search_radius, "
                        "created_at, status) VALUES (?, ?, ?, 0, ?, 'completed')",
                        (f"listings-{source.lower()}", lat, lng, now),
                    ).lastrowid
                cid = conn.execute(
                    "INSERT INTO bench_candidates (search_id, provider_id, lat, lng, tags, "
                    "source, external_id, created_at, status) "
                    "VALUES (?,?,?,?,?,?,?,?,'PENDING')",
                    (
                        search_id,
                        f"{source.lower()}_{ext}",
                        lat,
                        lng,
                        json.dumps(
                            {
                                **x.get("tags", {}),
                                "amenity": "bench",
                                "source": source_url,
                            }
                        ),
                        source,
                        ext,
                        now,
                    ),
                ).lastrowid
                dist = 0.0
                nearby.add(cid, lat, lng)
                created += 1
            conn.execute(
                "INSERT INTO bench_candidate_sources (bench_candidate_id, source, external_id, "
                "source_url, listing_url, name, lat, lng, distance_m, created_candidate, raw, "
                "retrieved_at, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid,
                    source,
                    ext,
                    source_url,
                    x.get("url"),
                    x.get("name"),
                    lat,
                    lng,
                    round(dist, 2),
                    hit is None,
                    json.dumps(x.get("raw"), ensure_ascii=False),
                    retrieved,
                    now,
                ),
            )
        if dry_run:
            conn.rollback()
            search_id = None
        else:
            conn.commit()
    finally:
        conn.close()
    return {
        "source": source,
        "listed": len(listings),
        "outside_box": len(listings) - len(inside),
        "already_imported": len(inside) - len(todo),
        "merged": merged,
        "new": created,
        "search_id": search_id,
        "dry_run": dry_run,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("snapshot", type=Path)
    ap.add_argument("--db", default="data/benches.db")
    ap.add_argument(
        "--bbox", default=CITY, help="a city, 'all', or west,south,east,north"
    )
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    print(run(a.db, json.loads(a.snapshot.read_text()), parse_bbox(a.bbox), a.dry_run))


if __name__ == "__main__":
    main()

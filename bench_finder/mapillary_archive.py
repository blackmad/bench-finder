"""Turn the archived Mapillary candidates into a snapshot for ``import_listings``.

The October 2025 Mapillary search saved one row per (photo, detected bench) at the
photo's camera position. ``quarantine`` later moved those rows to ``data/archive.db``.
Here each Mapillary map feature becomes one listing at the feature's own position
(``geometry_encoded``), a median 16 m from the camera, with every photo that showed it
and the best confidence of the old, unaimed Street View detection kept in ``raw``.
``retrieved_at`` is the last day of that search; each photo has its own ``found_at``.

    uv run python -m bench_finder.mapillary_archive      # data/listings/mapillary_2025-10-20.json
    uv run python -m bench_finder.import_listings data/listings/mapillary_2025-10-20.json --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path

from bench_finder.models.enums import DataSource


ARCHIVE = Path("data/archive.db")
OUT = Path("data/listings")
SOURCE_URL = "https://graph.mapillary.com"
_FILE_RE = re.compile(r"^bench_(mapillary_\d+_\d+)_heading")


def snapshot(archive: str) -> dict:
    conn = sqlite3.connect(f"file:{archive}?mode=ro", uri=True)
    try:
        # The archived images carry the wrong bench_candidate_id; the filename is right.
        best: dict[str, float] = {}
        for filename, conf in conn.execute(
            "SELECT i.filename, d.max_confidence FROM images i "
            "JOIN detections d ON d.image_id = i.id "
            "WHERE i.filename LIKE 'bench_mapillary%'"
        ):
            m = _FILE_RE.match(filename)
            if m:
                best[m[1]] = max(best.get(m[1], 0.0), conf or 0.0)
        rows = conn.execute(
            "SELECT provider_id, external_id, lat, lng, tags, created_at FROM benches "
            "WHERE source='MAPILLARY' ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        raise RuntimeError(f"{archive}: no Mapillary candidates")

    features: dict[str, dict] = {}
    for provider_id, feature_id, cam_lat, cam_lng, tags_json, found_at in rows:
        tags = json.loads(tags_json)
        lng, lat = json.loads(tags["geometry_encoded"])
        photo = {
            "image_id": tags["image_id"],
            "camera_lat": cam_lat,
            "camera_lng": cam_lng,
            "found_at": found_at,
            "url": f"https://www.mapillary.com/app/?pKey={tags['image_id']}",
            "old_confidence": best.get(
                provider_id
            ),  # None: never went through detection
        }
        f = features.setdefault(
            feature_id,
            {
                "external_id": feature_id,
                "lat": lat,
                "lng": lng,
                "url": photo["url"],
                "raw": {"object_value": tags["detection_value"], "photos": []},
            },
        )
        f["raw"]["photos"].append(photo)
    return {
        "source": DataSource.MAPILLARY.value,
        "source_url": SOURCE_URL,
        "retrieved_at": max(r[5] for r in rows).replace(" ", "T") + "+00:00",
        "listings": list(features.values()),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--archive", default=str(ARCHIVE))
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args()
    snap = snapshot(a.archive)
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / f"mapillary_{snap['retrieved_at'][:10]}.json"
    path.write_text(json.dumps(snap, ensure_ascii=False, indent=1))
    print(f"{len(snap['listings'])} listings -> {path}")


if __name__ == "__main__":
    main()

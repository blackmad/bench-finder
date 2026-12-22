"""Archived Mapillary rows become one listing per bench, at the bench's own position."""

import json
import sqlite3

from bench_finder.import_listings import run
from bench_finder.mapillary_archive import snapshot
from bench_finder.migrate import migrate


def _archive(tmp_path):
    path = str(tmp_path / "archive.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE benches (id INTEGER, provider_id, external_id, lat, lng, tags, source, created_at);"
        "CREATE TABLE images (id INTEGER, filename);"
        "CREATE TABLE detections (image_id INTEGER, max_confidence REAL);"
    )
    for i, (image, feature, geometry) in enumerate(
        [
            ("11", "f1", [4.9, 52.37]),
            ("12", "f1", [4.9, 52.37]),
            ("13", "f2", [4.91, 52.38]),
        ]
    ):
        tags = {
            "image_id": image,
            "detection_value": "object--bench",
            "geometry_encoded": json.dumps(geometry),
        }
        conn.execute(
            "INSERT INTO benches VALUES (?,?,?,52.3702,4.9002,?,'MAPILLARY',?)",
            (
                i,
                f"mapillary_{image}_0",
                feature,
                json.dumps(tags),
                f"2025-10-{8 + i:02d} 08:00:00",
            ),
        )
    conn.execute("INSERT INTO images VALUES (1, 'bench_mapillary_11_0_heading_90.jpg')")
    conn.execute("INSERT INTO detections VALUES (1, 0.8)")
    conn.commit()
    conn.close()
    return path


def test_one_listing_per_feature_at_the_bench(tmp_path):
    snap = snapshot(_archive(tmp_path))
    assert snap["retrieved_at"] == "2025-10-10T08:00:00+00:00"
    f1, f2 = snap["listings"]
    assert (f1["external_id"], f1["lat"], f1["lng"]) == ("f1", 52.37, 4.9)
    assert [p["old_confidence"] for p in f1["raw"]["photos"]] == [0.8, None]
    assert [p["image_id"] for p in f2["raw"]["photos"]] == ["13"]


def test_snapshot_imports_with_provenance(tmp_path):
    db = str(tmp_path / "b.db")
    migrate(db)
    assert run(db, snapshot(_archive(tmp_path)))["new"] == 2
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT source, count(*) FROM bench_candidate_sources GROUP BY 1"
    ).fetchall() == [("MAPILLARY", 2)]

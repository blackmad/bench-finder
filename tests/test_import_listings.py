"""Scraped listings keep their provenance, whether they add a bench or match one."""

import json
import sqlite3

import pytest

from bench_finder.import_listings import run
from bench_finder.migrate import DEFAULT_DIR, migrate


AMSTERDAM = (4.62, 52.26, 5.15, 52.53)


def _snapshot(*listings, source="DE_BUURT"):
    return {
        "source": source,
        "source_url": "https://example.org/map",
        "retrieved_at": "2026-12-22T14:00:00+01:00",
        "listings": [
            {
                "external_id": e,
                "lat": lat,
                "lng": lng,
                "url": f"https://example.org/{e}",
                "name": f"bench {e}",
                "raw": {"id": e, "note": "één"},
            }
            for e, lat, lng in listings
        ],
    }


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "b.db")
    migrate(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO searches (id, query, start_lat, start_lng, search_radius, created_at, status) "
        "VALUES (1, 'q', 52.37, 4.9, 0, '2026-01-01', 'completed')"
    )
    conn.execute(
        "INSERT INTO bench_candidates (id, search_id, provider_id, lat, lng, source, created_at, status) "
        "VALUES (1, 1, 'osm_1', 52.37, 4.9, 'OSM', '2026-01-01', 'PENDING')"
    )
    conn.commit()
    conn.close()
    return path


def _rows(db, sql):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_new_and_matched_listings_both_keep_provenance(db):
    # 'a' is about 5 m from the OSM bench; 'b' is new; 'c' is a second pin on 'b'
    snap = _snapshot(
        ("a", 52.37005, 4.9), ("b", 52.38, 4.9), ("c", 52.38005, 4.9), ("d", 51.0, 4.9)
    )
    got = run(db, snap, AMSTERDAM)
    assert (got["new"], got["merged"], got["outside_box"]) == (1, 2, 1)

    rows = _rows(
        db,
        "SELECT external_id, bench_candidate_id, created_candidate, lat, retrieved_at, raw "
        "FROM bench_candidate_sources ORDER BY external_id",
    )
    new_id = rows[1][1]
    assert [r[:4] for r in rows] == [
        ("a", 1, 0, 52.37005),
        ("b", new_id, 1, 52.38),
        ("c", new_id, 0, 52.38005),
    ]
    assert rows[0][4] == "2026-12-22 13:00:00+00:00"
    assert "één" in rows[0][5]
    assert _rows(
        db, "SELECT source, external_id, status FROM bench_candidates WHERE id > 1"
    ) == [("DE_BUURT", "b", "PENDING")]


def test_second_run_and_dry_run_add_nothing(db):
    snap = _snapshot(("b", 52.38, 4.9))
    count = "SELECT (SELECT COUNT(*) FROM searches), (SELECT COUNT(*) FROM bench_candidates), (SELECT COUNT(*) FROM bench_candidate_sources)"
    assert run(db, snap, dry_run=True)["new"] == 1
    assert _rows(db, count) == [(1, 1, 0)]
    run(db, snap)
    assert run(db, snap)["already_imported"] == 1
    assert _rows(db, count) == [(2, 2, 1)]


def test_two_maps_listing_one_bench_give_two_rows(db):
    run(db, _snapshot(("7", 52.38, 4.9)))
    run(db, _snapshot(("7", 52.38, 4.9), source="GOOGLE_LIST"))
    assert _rows(
        db,
        "SELECT source, COUNT(DISTINCT bench_candidate_id) FROM bench_candidate_sources GROUP BY 1",
    ) == [("DE_BUURT", 1), ("GOOGLE_LIST", 1)]
    assert _rows(db, "SELECT COUNT(*) FROM bench_candidates") == [(2,)]


def test_unknown_source_is_refused(db):
    with pytest.raises(ValueError, match="NOPE"):
        run(db, _snapshot(("1", 52.38, 4.9), source="NOPE"))


def test_migration_matches_the_model(db, tmp_path):
    old = sqlite3.connect(tmp_path / "old.db")
    old.executescript((DEFAULT_DIR / "004_candidate_provenance.sql").read_text())
    info = "SELECT name, \"notnull\" FROM pragma_table_info('bench_candidate_sources')"
    assert old.execute(info).fetchall() == _rows(db, info)


def test_a_smaller_dedupe_distance_keeps_neighbours_apart(db):
    # 'a' is about 5 m from the OSM bench, 'b' about 1 m
    snap = _snapshot(("a", 52.37005, 4.9), ("b", 52.37001, 4.9))
    snap["dedupe_m"] = 3
    snap["listings"][0]["tags"] = {"name": "Klimaatbankje"}
    got = run(db, snap, AMSTERDAM)
    assert (got["new"], got["merged"]) == (1, 1)
    ((tags,),) = _rows(
        db, "SELECT tags FROM bench_candidates WHERE provider_id='de_buurt_a'"
    )
    assert json.loads(tags) == {
        "name": "Klimaatbankje",
        "amenity": "bench",
        "source": "https://example.org/map",
    }


def test_dedupe_distance_cannot_exceed_the_default(db):
    with pytest.raises(ValueError, match="dedupe_m"):
        run(db, {**_snapshot(("a", 52.37, 4.9)), "dedupe_m": 50}, AMSTERDAM)

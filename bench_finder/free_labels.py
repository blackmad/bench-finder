"""Free "looks at" and bench type for benches no paid model labelled (Utrecht).

Models are trained on Amsterdam against Flash-Lite's labels (``looks_at_eval``,
measured 2026-11-27 by 5-fold cross-validation):

  looks at, photos + OSM    71% agree (75% on the 89% it is confident about)
  looks at, OSM only        62% agree (78% on the 53% it is confident about)
  bench type, photos        86% agree (always "backrest": 81%)

A bench gets "looks at" only when the model is confident (>= ``MIN_CONF``),
from photos + OSM when it has a confirmed photo, else from OSM alone. Bench type
comes from photos; OSM's ``backrest`` tag decides backrest vs backless when the
two disagree (the tag matches Flash-Lite 94% / 83%). Only empty fields are
filled; what was written is kept in ``free_labels`` so a rerun can replace it.

    uv run python -m bench_finder.free_labels train            # Amsterdam -> data/*_model.json
    BENCH_CITY=utrecht uv run python -m bench_finder.free_labels apply
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from bench_finder.coverage import CITY, COVERAGE_BBOX
from bench_finder.looks_at_eval import img_features, osm_features, predict
from bench_finder.looks_at_eval import train as train_model


MIN_CONF = 0.6
MODELS = {  # name -> (target, feature sets)
    "looks_at_full": ("looks_at", ["osm", "img"]),
    "looks_at_osm": ("looks_at", ["osm"]),
    "type": ("type", ["img"]),
}
MODEL_DIR = Path("data/free_models")
AMSTERDAM_CONTEXT = Path("data/osm_context.json")


def train(db: str) -> dict:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, (target, sets) in MODELS.items():
        r = train_model(
            db, sets, target, MODEL_DIR / f"{name}.json", context=AMSTERDAM_CONTEXT
        )
        out[name] = r["benches"]
    return out


def _load(name: str) -> dict:
    m = json.loads((MODEL_DIR / f"{name}.json").read_text())
    return {
        **m,
        "w": np.array(m["w"]),
        "mu": np.array(m["mu"]),
        "sd": np.array(m["sd"]),
    }


def _predict(
    model: dict, feats: dict[str, dict[int, dict[str, float]]], ids: list[int]
):
    """bench id -> (label, confidence) for benches every feature set covers."""
    have = [i for i in ids if all(i in feats[s] for s in model["features"])]
    if not have:
        return {}
    rows = []
    for i in have:
        flat = {
            f"{s}:{k}": v for s in model["features"] for k, v in feats[s][i].items()
        }
        rows.append([flat.get(n, 0.0) for n in model["names"]])
    p = predict(model, np.array(rows, dtype=float))
    return {
        i: (model["classes"][int(k)], float(c))
        for i, k, c in zip(have, p.argmax(1), p.max(1), strict=True)
    }


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS free_labels (bench_candidate_id INTEGER PRIMARY KEY, "
        "faces_category TEXT, faces_conf REAL, faces_model TEXT, bench_type TEXT, "
        "type_conf REAL, updated_at TEXT)"
    )


def apply(db: str, bbox=COVERAGE_BBOX, dry_run: bool = False) -> dict:
    w, s, e, n = bbox
    if dry_run:  # read-only: never competes with a running pipeline step for the lock
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS free_labels (bench_candidate_id INTEGER, "
            "faces_category TEXT, bench_type TEXT)"
        )
    else:
        conn = sqlite3.connect(db, timeout=60)
        _ensure_table(conn)
    rows = conn.execute(
        "SELECT c.id, c.lat, c.lng, c.tags, a.faces_category, a.bench_type, "
        "f.faces_category, f.bench_type FROM bench_candidates c "
        "LEFT JOIN bench_attributes a ON a.bench_candidate_id = c.id "
        "LEFT JOIN free_labels f ON f.bench_candidate_id = c.id "
        "WHERE c.lat BETWEEN ? AND ? AND c.lng BETWEEN ? AND ?",
        (s, n, w, e),
    ).fetchall()
    # Fill a field only if it is empty or holds what this step wrote last time.
    need_faces = [
        r[0] for r in rows if r[4] is None or (r[6] is not None and r[4] == r[6])
    ]
    need_type = [
        r[0] for r in rows if r[5] is None or (r[7] is not None and r[5] == r[7])
    ]
    todo = sorted(set(need_faces) | set(need_type))
    where = {r[0]: (r[1], r[2]) for r in rows}
    tags = {r[0]: json.loads(r[3]) if r[3] else {} for r in rows}
    feats = {
        "osm": osm_features({i: where[i] for i in todo}),
        "img": img_features({i: where[i] for i in todo}),
    }
    full = _predict(_load("looks_at_full"), feats, need_faces)
    osm_only = _predict(_load("looks_at_osm"), feats, need_faces)
    btype = _predict(_load("type"), feats, need_type)

    stats = {
        "benches": len(rows),
        "faces_from_photos": 0,
        "faces_from_osm": 0,
        "faces_unsure": 0,
        "type": 0,
        "type_from_tag": 0,
    }
    now = datetime.now(UTC).isoformat()
    writes = []
    for i in todo:
        faces = conf = model = None
        if i in need_faces:
            for name, got in (("photos+osm", full.get(i)), ("osm", osm_only.get(i))):
                if got:
                    if got[1] >= MIN_CONF:
                        faces, conf, model = got[0], got[1], name
                    break  # the photo model's doubt is not overruled by OSM alone
            if faces:
                stats[
                    "faces_from_photos" if model == "photos+osm" else "faces_from_osm"
                ] += 1
            else:
                stats["faces_unsure"] += 1
        kind = tconf = None
        if i in need_type and i in btype:
            kind, tconf = btype[i]
            tag = tags[i].get("backrest")
            if tag == "yes" and kind == "backless":
                kind = "backrest"
                stats["type_from_tag"] += 1
            elif tag == "no" and kind == "backrest":
                kind = "backless"
                stats["type_from_tag"] += 1
            stats["type"] += 1
        if faces or kind:
            writes.append((i, faces, conf, model, kind, tconf))
    if dry_run:
        return stats
    for i, faces, conf, model, kind, tconf in writes:
        conn.execute(
            "INSERT OR REPLACE INTO free_labels VALUES (?,?,?,?,?,?,?)",
            (i, faces, conf, model, kind, tconf, now),
        )
        conn.execute(
            "INSERT INTO bench_attributes (bench_candidate_id, axis_only, updated_at) "
            "VALUES (?, 0, ?) ON CONFLICT(bench_candidate_id) DO NOTHING",
            (i, now),
        )
        if faces and i in need_faces:
            conn.execute(
                "UPDATE bench_attributes SET faces_category = ?, updated_at = ? "
                "WHERE bench_candidate_id = ?",
                (faces, now, i),
            )
        if kind and i in need_type:
            conn.execute(
                "UPDATE bench_attributes SET bench_type = ?, backrest = ?, updated_at = ? "
                "WHERE bench_candidate_id = ?",
                (kind, int(kind == "backrest"), now, i),
            )
    conn.commit()
    stats["written"] = len(writes)
    return stats


def main() -> None:
    from bench_finder.coverage import parse_bbox

    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("cmd", choices=["train", "apply"])
    ap.add_argument("--db", default="data/benches.db")
    ap.add_argument("--bbox", default=CITY)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.cmd == "train":
        print(train(a.db))
    else:
        print(apply(a.db, parse_bbox(a.bbox) or COVERAGE_BBOX, a.dry_run))


if __name__ == "__main__":
    main()

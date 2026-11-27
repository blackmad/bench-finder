"""Can free features replace Flash-Lite's "looks at" and bench type? Train on Amsterdam, measure.

The reference is Flash-Lite's fused answer per Amsterdam bench
(``bench_attributes.faces_category``, or ``bench_type`` with ``--target type``),
the label the site shows today. A small
softmax regression (numpy, standardised features, L2) is trained on free
features and scored by 5-fold cross-validation against it: overall agreement,
per-category precision/recall, and agreement when only confident answers count.

Feature sets (``--features``, comma-separated):
  osm    what is around the pin (``bench_finder.osm_context``; fetch the cache first)
  img    the mean SigLIP embedding of the bench's confirmed photos (``bench_finder.embed``)

    uv run python -m bench_finder.looks_at_eval measure --features osm
    uv run python -m bench_finder.looks_at_eval train --features osm      # writes the model
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np


MODEL = Path("data/looks_at_model.json")
TARGETS = {"looks_at": "faces_category", "type": "bench_type"}
LEGACY = {"street": "residential_street"}  # v1 label, same meaning
AMSTERDAM = "amsterdam"


def reference(db: str, target: str = "looks_at") -> dict[int, tuple[float, float, str]]:
    """bench id -> (lat, lng, Flash-Lite's label) for Amsterdam benches."""
    from bench_finder.coverage import CITIES

    col = TARGETS[target]
    w, s, e, n = CITIES[AMSTERDAM]
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = conn.execute(
        f"SELECT c.id, c.lat, c.lng, a.{col} FROM bench_candidates c "
        "JOIN bench_attributes a ON a.bench_candidate_id = c.id "
        f"WHERE a.{col} IS NOT NULL AND a.{col} != '' "
        "AND c.lat BETWEEN ? AND ? AND c.lng BETWEEN ? AND ?",
        (s, n, w, e),
    ).fetchall()
    return {i: (lat, lng, LEGACY.get(f, f)) for i, lat, lng, f in rows}


FEATURE_CACHE = Path("data/osm_features.json")  # bench id -> features (ids are unique)


def osm_features(
    benches: dict[int, tuple[float, float]], context: Path | None = None
) -> dict[int, dict[str, float]]:
    """Features per bench, cached by id; ``context`` is the OSM layer cache to read."""
    from bench_finder.osm_context import CACHE, Context

    cache = (
        {int(k): v for k, v in json.loads(FEATURE_CACHE.read_text()).items()}
        if FEATURE_CACHE.exists()
        else {}
    )
    todo = [i for i in benches if i not in cache]
    if todo:
        ctx = Context(context or CACHE)
        for i in todo:
            cache[i] = ctx.features(*benches[i])
        FEATURE_CACHE.write_text(json.dumps(cache))
    return {i: cache[i] for i in benches}


def img_features(
    benches: dict[int, tuple[float, float]], _context: Path | None = None
) -> dict[int, dict[str, float]]:
    from bench_finder.embed import gated_images, load

    ids, emb = load()
    row = {int(i): k for k, i in enumerate(ids)}
    per: dict[int, list[np.ndarray]] = {}
    for iid, bid, _ in gated_images("data/benches.db", None):
        if bid in benches and iid in row:
            per.setdefault(bid, []).append(emb[row[iid]])
    out = {}
    for bid, vs in per.items():
        m = np.mean(vs, axis=0)
        m /= np.linalg.norm(m) + 1e-9
        out[bid] = {f"e{k}": float(v) for k, v in enumerate(m)}
    return out


LOADERS = {"osm": osm_features, "img": img_features}


def matrix(
    benches: dict[int, tuple[float, float]],
    sets: list[str],
    context: Path | None = None,
) -> tuple[list[int], list[str], np.ndarray]:
    per: dict[int, dict[str, float]] = {i: {} for i in benches}
    for name in sets:
        for i, f in LOADERS[name](benches, context).items():
            per[i].update({f"{name}:{k}": v for k, v in f.items()})
    # Only benches every feature set covers (img: benches with a confirmed photo).
    ids = [
        i
        for i in benches
        if all(any(k.startswith(f"{n}:") for k in per[i]) for n in sets)
    ]
    names = sorted({k for i in ids for k in per[i]})
    x = np.array([[per[i].get(k, 0.0) for k in names] for i in ids], dtype=float)
    return ids, names, x


def fit(
    x: np.ndarray, y: np.ndarray, k: int, l2: float = 1e-3, steps: int = 600
) -> dict:
    """Softmax regression by full-batch gradient descent with Adam."""
    mu, sd = x.mean(0), x.std(0) + 1e-9
    z = np.hstack([(x - mu) / sd, np.ones((len(x), 1))])
    w = np.zeros((z.shape[1], k))
    onehot = np.eye(k)[y]
    m = v = np.zeros_like(w)
    for t in range(1, steps + 1):
        p = _softmax(z @ w)
        g = z.T @ (p - onehot) / len(z) + l2 * np.vstack([w[:-1], np.zeros((1, k))])
        m = 0.9 * m + 0.1 * g
        v = 0.999 * v + 0.001 * g * g
        w -= 0.05 * (m / (1 - 0.9**t)) / (np.sqrt(v / (1 - 0.999**t)) + 1e-8)
    return {"w": w, "mu": mu, "sd": sd}


def _softmax(a: np.ndarray) -> np.ndarray:
    a = a - a.max(1, keepdims=True)
    e = np.exp(a)
    return e / e.sum(1, keepdims=True)


def predict(model: dict, x: np.ndarray) -> np.ndarray:
    z = np.hstack([(x - model["mu"]) / model["sd"], np.ones((len(x), 1))])
    return _softmax(z @ model["w"])


def measure(
    db: str, sets: list[str], target: str = "looks_at", folds: int = 5, seed: int = 7
) -> dict:
    ref = reference(db, target)
    ids, names, x = matrix({i: r[:2] for i, r in ref.items()}, sets)
    classes = sorted({ref[i][2] for i in ids})
    y = np.array([classes.index(ref[i][2]) for i in ids])
    order = np.random.default_rng(seed).permutation(len(ids))
    prob = np.zeros((len(ids), len(classes)))
    for f in range(folds):
        test = order[f::folds]
        train = np.setdiff1d(order, test)
        prob[test] = predict(fit(x[train], y[train], len(classes)), x[test])
    pred = prob.argmax(1)
    conf = prob.max(1)
    out: dict = {
        "benches": len(ids),
        "features": len(names),
        "agreement": round(float((pred == y).mean()), 3),
        "majority_baseline": round(float(np.bincount(y).max() / len(y)), 3),
    }
    for cut in (0.5, 0.6, 0.7):
        keep = conf >= cut
        out[f"confident>={cut}"] = {
            "share": round(float(keep.mean()), 3),
            "agreement": round(float((pred[keep] == y[keep]).mean()), 3)
            if keep.any()
            else None,
        }
    per = {}
    for c, name in enumerate(classes):
        tp = int(((pred == c) & (y == c)).sum())
        per[name] = {
            "n": int((y == c).sum()),
            "recall": round(tp / max(int((y == c).sum()), 1), 2),
            "precision": round(tp / max(int((pred == c).sum()), 1), 2),
        }
    out["per_category"] = per
    cm = np.zeros((len(classes), len(classes)), dtype=int)
    for a, b in zip(y, pred, strict=True):
        cm[a, b] += 1
    out["confusion_rows_flashlite_cols_model"] = {
        classes[i]: dict(zip(classes, map(int, cm[i]), strict=True))
        for i in range(len(classes))
    }
    return out


def train(
    db: str,
    sets: list[str],
    target: str = "looks_at",
    path: Path | None = None,
    context: Path | None = None,
) -> dict:
    ref = reference(db, target)
    path = path or MODEL.with_name(f"{target}_model.json")
    ids, names, x = matrix({i: r[:2] for i, r in ref.items()}, sets, context)
    classes = sorted({ref[i][2] for i in ids})
    y = np.array([classes.index(ref[i][2]) for i in ids])
    m = fit(x, y, len(classes))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "features": sets,
                "names": names,
                "classes": classes,
                "w": m["w"].tolist(),
                "mu": m["mu"].tolist(),
                "sd": m["sd"].tolist(),
                "trained_on": len(ids),
            }
        )
    )
    return {"model": str(path), "benches": len(ids), "features": len(names)}


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("cmd", choices=["measure", "train"])
    ap.add_argument("--db", default="data/benches.db")
    ap.add_argument("--features", default="osm")
    ap.add_argument("--target", choices=sorted(TARGETS), default="looks_at")
    ap.add_argument("--out", type=Path, help="also write the result here")
    a = ap.parse_args()
    sets = a.features.split(",")
    result = (
        measure(a.db, sets, a.target)
        if a.cmd == "measure"
        else train(a.db, sets, a.target)
    )
    print(json.dumps(result, indent=1))
    if a.out:
        a.out.write_text(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()

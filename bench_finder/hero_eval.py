"""Can a free scorer choose the lead photo as well as Haiku? Measured on the owner's picks.

The test is ``hero_pick agree``'s: for each bench the owner gave a lead photo
(review page), offer the same gallery and count how often the scorer picks the
owner's photo. Haiku got 130 of 247, the publish ranking 98, chance ~60.
Galleries are treated as unordered sets (publish puts owner picks first).

Scorers, all on SigLIP 2 embeddings (``bench_finder.embed``; missing gallery
photos are embedded here):
  zeroshot  similarity to "a clear photo of a public bench" minus a bad-photo prompt
  learned   a linear scorer trained on the owner's picks (choose-one-of-gallery
            softmax), 5-fold cross-validated over benches

    uv run --group detect-extra python -m bench_finder.hero_eval [--device cpu]
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np


GOOD = [
    "a clear photo of a public bench",
    "a park bench seen clearly up close",
    "a street photo with an empty bench in the middle",
]
BAD = [
    "a blurry photo where the bench is far away",
    "a bench hidden behind a car, a hedge or a pole",
    "a photo of a road with no bench",
]


def galleries(gallery_size: int) -> list[dict]:
    from bench_finder.hero_pick import owner_picks
    from bench_finder.publish.build import _resolve, select_images
    from bench_finder.publish.images import render_source
    from bench_finder.recut import connect_ro

    picks = owner_picks()
    _, _, chosen = select_images(
        connect_ro("data/benches.db"), Path("images"), True, gallery_size=gallery_size
    )
    out = []
    for bid, want in sorted(picks.items()):
        imgs = (chosen.get(bid) or ([], False))[0]
        if len(imgs) < 2 or want not in {i["id"] for i in imgs}:
            continue
        out.append(
            {
                "bench": bid,
                "want": want,
                "ids": [i["id"] for i in imgs],
                "paths": [
                    render_source(p, faded=False) if (p := _resolve(i, Path("images"))) else None
                    for i in imgs
                ],
            }
        )
    return out


def embeddings(benches: list[dict], device: str) -> dict[int, np.ndarray]:
    from bench_finder.embed import CACHE, Siglip, load

    ids, emb = load()
    have = {int(i): emb[k] for k, i in enumerate(ids)}
    todo = [
        (i, p)
        for b in benches
        for i, p in zip(b["ids"], b["paths"], strict=True)
        if i not in have and p and Path(p).is_file()
    ]
    if todo:
        model = Siglip(device)
        for k in range(0, len(todo), 32):
            chunk = todo[k : k + 32]
            for (i, _), v in zip(chunk, model.images([Path(p) for _, p in chunk]), strict=True):
                have[i] = v
        all_ids = np.array(list(have), dtype=int)
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        np.savez(CACHE, ids=all_ids, emb=np.vstack([have[i] for i in all_ids]).astype(np.float16))
    return have


def _fit_choice(groups: list[tuple[np.ndarray, int]], l2: float, steps: int = 400) -> np.ndarray:
    """w maximising sum log softmax(X w)[want] over galleries (Adam)."""
    d = groups[0][0].shape[1]
    w = np.zeros(d)
    m = v = np.zeros(d)
    for t in range(1, steps + 1):
        g = l2 * w
        for x, want in groups:
            s = x @ w
            p = np.exp(s - s.max())
            p /= p.sum()
            g = g + (x.T @ p - x[want]) / len(groups)
        m = 0.9 * m + 0.1 * g
        v = 0.999 * v + 0.001 * g * g
        w = w - 0.05 * (m / (1 - 0.9**t)) / (np.sqrt(v / (1 - 0.999**t)) + 1e-8)
    return w


def run(device: str, gallery_size: int = 6, folds: int = 5, seed: int = 7) -> dict:
    from bench_finder.embed import Siglip

    benches = galleries(gallery_size)
    emb = embeddings(benches, device)
    usable = [b for b in benches if all(i in emb for i in b["ids"])]
    groups = [
        (np.stack([emb[i] for i in b["ids"]]), b["ids"].index(b["want"])) for b in usable
    ]
    chance = sum(1 / len(x) for x, _ in groups)

    text = Siglip(device).texts(GOOD + BAD)
    direction = text[: len(GOOD)].mean(0) - text[len(GOOD) :].mean(0)
    zs = sum(int(np.argmax(x @ direction) == want) for x, want in groups)

    order = np.random.default_rng(seed).permutation(len(groups))
    learned = {}
    for l2 in (1e-3, 1e-2, 1e-1):
        hits = 0
        for f in range(folds):
            test = set(order[f::folds].tolist())
            w = _fit_choice([g for k, g in enumerate(groups) if k not in test], l2)
            hits += sum(int(np.argmax(groups[k][0] @ w) == groups[k][1]) for k in test)
        learned[f"l2={l2}"] = hits
    return {
        "benches": len(groups),
        "photos_per_gallery": round(float(np.mean([len(x) for x, _ in groups])), 1),
        "chance": round(chance),
        "zeroshot": zs,
        "learned_cv": learned,
        "reference (hero_pick agree, 247 benches)": {"haiku": 130, "ranking": 98},
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--device", default=os.getenv("TORCH_DEVICE", "mps"))
    ap.add_argument("--gallery-size", type=int, default=6)
    a = ap.parse_args()
    print(json.dumps(run(a.device, a.gallery_size), indent=1))


if __name__ == "__main__":
    main()

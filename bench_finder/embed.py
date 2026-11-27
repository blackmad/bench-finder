"""SigLIP 2 image embeddings of the photos that show their bench, cached per image id.

Free, local features for what Flash-Lite and Haiku did: "looks at" and bench
type (a classifier on a bench's mean embedding, ``looks_at_eval``) and lead-photo
choice (text-prompt scores per photo). Photos are the ones ``label_views`` would
label: SAM 3 >= 0.6, or yolo11x-seg >= 0.25 where SAM 3 never ran.

    uv run --group detect-extra python -m bench_finder.embed run [--bbox amsterdam] [--device cpu]
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path

import numpy as np


MODEL_ID = "google/siglip2-base-patch16-224"
CACHE = Path("data/embeddings/siglip2-base-patch16-224.npz")
SAM3_MIN, YOLO_MIN = 0.6, 0.25


def gated_images(
    db: str, bbox: tuple[float, float, float, float] | None
) -> list[tuple[int, int, str]]:
    """(image id, bench id, filepath) for photos where the target bench was detected."""
    from bench_finder.label_views import GATED_SQL

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = conn.execute(
        f"SELECT g.id, g.bench_candidate_id, i.filepath, c.lat, c.lng FROM ({GATED_SQL}) g "
        "JOIN images i ON i.id = g.id JOIN bench_candidates c ON c.id = g.bench_candidate_id "
        "WHERE i.filepath IS NOT NULL",
        (SAM3_MIN, YOLO_MIN),
    ).fetchall()
    conn.close()
    if bbox:
        w, s, e, n = bbox
        rows = [r for r in rows if s <= r[3] <= n and w <= r[4] <= e]
    return [(i, b, f) for i, b, f, _, _ in rows]


def load(cache: Path = CACHE) -> tuple[np.ndarray, np.ndarray]:
    """(image ids, L2-normalised embeddings)."""
    if not cache.exists():
        return np.zeros(0, dtype=int), np.zeros((0, 768), dtype=np.float32)
    d = np.load(cache)
    return d["ids"], d["emb"].astype(np.float32)


class Siglip:
    def __init__(self, device: str) -> None:
        import torch
        from transformers import AutoModel, AutoProcessor

        self.torch = torch
        self.device = device
        self.model = AutoModel.from_pretrained(MODEL_ID).to(device).eval()
        self.proc = AutoProcessor.from_pretrained(MODEL_ID)

    def images(self, paths: list[Path]) -> np.ndarray:
        from PIL import Image

        ims = [Image.open(p).convert("RGB") for p in paths]
        x = self.proc(images=ims, return_tensors="pt").to(self.device)
        with self.torch.no_grad():
            f = self.model.get_image_features(**x)
        f = f / f.norm(dim=-1, keepdim=True)
        return f.float().cpu().numpy()

    def texts(self, prompts: list[str]) -> np.ndarray:
        x = self.proc(text=prompts, padding="max_length", return_tensors="pt").to(self.device)
        with self.torch.no_grad():
            f = self.model.get_text_features(**x)
        f = f / f.norm(dim=-1, keepdim=True)
        return f.float().cpu().numpy()


def run(
    db: str,
    images_root: Path,
    bbox: tuple[float, float, float, float] | None,
    device: str,
    batch: int = 32,
    cache: Path = CACHE,
) -> dict:
    ids, emb = load(cache)
    done = set(ids.tolist())
    todo = [
        (i, images_root / Path(f).name)
        for i, _, f in gated_images(db, bbox)
        if i not in done
    ]
    todo = [(i, p) for i, p in todo if p.is_file()]
    model = Siglip(device)
    new_ids, new_emb = [], []
    for k in range(0, len(todo), batch):
        chunk = todo[k : k + batch]
        new_emb.append(model.images([p for _, p in chunk]))
        new_ids += [i for i, _ in chunk]
        if (k // batch) % 20 == 0:
            print(f"{k + len(chunk)}/{len(todo)}", flush=True)
        if (k // batch) % 100 == 99 or k + batch >= len(todo):  # save as we go
            ids = np.concatenate([ids, np.array(new_ids, dtype=int)])
            emb = np.vstack([emb, *new_emb]) if new_emb else emb
            new_ids, new_emb = [], []
            cache.parent.mkdir(parents=True, exist_ok=True)
            np.savez(cache, ids=ids, emb=emb.astype(np.float16))
    return {"embedded": len(todo), "total": len(ids), "cache": str(cache)}


def main() -> None:
    from bench_finder.coverage import CITY, parse_bbox

    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("cmd", choices=["run"])
    ap.add_argument("--db", default="data/benches.db")
    ap.add_argument("--images-root", type=Path, default=Path("images"))
    ap.add_argument("--bbox", default=CITY)
    ap.add_argument("--device", default=os.getenv("TORCH_DEVICE", "mps"))
    a = ap.parse_args()
    print(run(a.db, a.images_root, parse_bbox(a.bbox), a.device))


if __name__ == "__main__":
    main()

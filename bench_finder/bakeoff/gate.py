"""Which fast detector should gate the street sweep before SAM 3?

Compares stock YOLO models, a fine-tuned YOLO and SAM 3 / 3.1 on whole-panorama
views (``bench_finder.sweep``), where benches are small and off to one side.
Everything is written under ``--out``; the database and ``data/sweep`` are only read.

    uv run python -m bench_finder.bakeoff.gate views  --out DIR --area kvv --panos 250
    uv run python -m bench_finder.bakeoff.gate views  --out DIR --area dacosta --panos 150
    uv run python -m bench_finder.bakeoff.gate label  --out DIR --area kvv --model sam3
    uv run python -m bench_finder.bakeoff.gate export --out DIR         # training set
    uv run python -m bench_finder.bakeoff.gate train  --out DIR --weights models/yolo26m.pt
    uv run python -m bench_finder.bakeoff.gate label  --out DIR --area dacosta --model sam3.1
    uv run python -m bench_finder.bakeoff.gate score  --out DIR --area dacosta --truth truth.json

Training labels are SAM 3's boxes: photos aimed at known benches (from the database)
and every view of the ``kvv`` sample. Benches from sites that opt out of AI training
(``NO_TRAINING``) are left out, and so is everything near the test area. ``truth.json``
is {view: [[x1, y1, x2, y2], ...]}: the boxes a person or Claude confirmed as benches.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

from bench_finder.bakeoff.detectors import COCO_BENCH
from bench_finder.memory_guard import LIMIT_GB, Guard, lasting_gb


TEST_AREA = "dacosta"
TEST_PAD_DEG = 0.0015  # keep training photos at least ~100 m from the test area
NO_TRAINING = ("DE_BUURT",)  # de-buurt.nl opts out of AI training
LABEL_MIN = 0.5  # a SAM 3 box at or above this is a bench
CLEAR_MAX = 0.2  # boxes between CLEAR_MAX and LABEL_MIN: unsure, so skip the photo
VAL_SHARE = 0.1
VIEW_VAL_SHARE = 0.2  # of the street-view panoramas, whose benches are the small ones
CELL_DEG = 0.005  # validation is split by ~400 m map cell, not by photo
IOU = 0.3
THRESHOLDS = (0.01, 0.02, 0.05, 0.1, 0.25, 0.5)


def iou(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1])
    return w * h / (area - w * h)


def usable(boxes: list[tuple[float, list[float]]]) -> list[list[float]] | None:
    """The bench boxes of a SAM 3-labelled photo, or None if any box is unsure."""
    if any(CLEAR_MAX <= c < LABEL_MIN for c, _ in boxes):
        return None
    return [b for c, b in boxes if c >= LABEL_MIN]


def yolo_label(boxes: list[list[float]], w: int, h: int) -> str:
    lines = []
    for left, top, right, bottom in boxes:
        x1, x2 = max(0.0, left), min(float(w), right)
        y1, y2 = max(0.0, top), min(float(h), bottom)
        if x2 - x1 < 1 or y2 - y1 < 1:
            continue
        lines.append(
            f"{COCO_BENCH} {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} {(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}"
        )
    return "\n".join(lines)


def in_test_area(lat: float, lng: float) -> bool:
    from bench_finder.sweep import AREAS

    w, s, e, n = AREAS[TEST_AREA]
    p = TEST_PAD_DEG
    return w - p <= lng <= e + p and s - p <= lat <= n + p


def gate_scores(
    dets: dict[str, list], truth: dict[str, list], thresholds=THRESHOLDS
) -> list[dict]:
    """Per threshold: the share of true-bench views the gate passes on (with a box on
    a real bench) and the share of all views it flags, which is SAM 3's workload."""
    keys = sorted(dets)
    bench = [k for k in keys if truth.get(k)]
    out = []
    for t in thresholds:
        kept = {k: [b for c, b in dets[k] if c >= t] for k in keys}
        found = sum(
            any(iou(b, g) >= IOU for b in kept[k] for g in truth[k]) for k in bench
        )
        out.append(
            {
                "threshold": t,
                "bench_views": len(bench),
                "found": found,
                "recall": found / len(bench) if bench else 0.0,
                "flagged": sum(bool(v) for v in kept.values()) / max(1, len(keys)),
            }
        )
    return out


def view_dir(out: Path, area: str) -> Path:
    return out / "views" / area


def views(out: Path, area: str, panos: int, sweep_root: Path) -> dict:
    """Render all headings of ``panos`` random panoramas that are already cached."""
    import numpy as np
    from PIL import Image

    from bench_finder.core.pano_geometry import render_aimed_view
    from bench_finder.sweep import FOV, HEADINGS, VIEW_PX

    cached = sorted((sweep_root / area / "equirect").glob("*.jpg"))
    random.Random(11).shuffle(cached)
    d = view_dir(out, area)
    d.mkdir(parents=True, exist_ok=True)
    for p in cached[:panos]:
        paths = {h: d / f"{p.stem}_{h}.jpg" for h in HEADINGS}
        if all(x.exists() for x in paths.values()):
            continue
        arr = np.asarray(Image.open(p).convert("RGB"))
        for h, x in paths.items():
            v = render_aimed_view(
                arr,
                center_compass_deg=0.0,
                aim_bearing_deg=h,
                fov_deg=FOV,
                out_size=VIEW_PX,
            )
            Image.fromarray(v).save(x, quality=88)
    return {"panos": min(panos, len(cached)), "views": len(list(d.glob("*.jpg")))}


def label(
    out: Path, area: str, model: str, weights_dir: Path, device: str, floor: float
) -> dict:
    """Run a detector (a ``bakeoff.detectors`` name, or a .pt file trained here) on
    every view; resumable."""
    from bench_finder.bakeoff import detectors

    f = (
        out
        / f"dets_{area}_{Path(model).stem if model.endswith('.pt') else model}.jsonl"
    )
    done = {json.loads(x)["view"] for x in f.open()} if f.exists() else set()
    todo = [p for p in sorted(view_dir(out, area).glob("*.jpg")) if p.stem not in done]
    t0 = time.time()
    if model.endswith(".pt"):
        from ultralytics import YOLO

        yolo = YOLO(model)

        def run(p):
            b = yolo.predict(
                str(p),
                conf=floor,
                classes=[COCO_BENCH],
                device=device,
                verbose=False,
            )[0].boxes
            found = list(zip(b.conf.tolist(), b.xyxy.tolist(), strict=True))
            detectors.free_gpu_cache()
            return found
    else:
        detectors.CONF_FLOOR = floor
        det = detectors.MODELS[model]
        det.load(weights_dir, device)

        def run(p):
            return [(x.conf, [x.x1, x.y1, x.x2, x.y2]) for x in det.detect(p)]

    guard = Guard()
    with f.open("a") as fh:
        for i, p in enumerate(todo, 1):
            boxes = [(round(c, 4), [round(v, 1) for v in b]) for c, b in run(p)]
            fh.write(json.dumps({"view": p.stem, "boxes": boxes}) + "\n")
            fh.flush()
            guard.check()
            if i % 100 == 0:
                print(
                    f"{i}/{len(todo)}, {(time.time() - t0) / i:.2f} s/view", flush=True
                )
    return {"file": str(f), "views": len(todo), "seconds": round(time.time() - t0)}


def load_dets(f: Path) -> dict[str, list]:
    return {r["view"]: r["boxes"] for r in map(json.loads, f.open())}


def export(
    out: Path, db: str, images_root: Path, area: str, limit: int, seed: int = 5
) -> dict:
    """Write a YOLO dataset (images are symlinks, to save disk). Benches keep COCO's
    class number, so training starts from what the stock model knows about benches."""
    from PIL import Image
    from ultralytics.utils import ASSETS, YAML

    names = YAML.load(ASSETS.parent / "cfg/datasets/coco.yaml")["names"]
    ds = out / "dataset"
    if ds.exists():
        shutil.rmtree(ds)  # an earlier export; only links and labels
    for split in ("train", "val"):
        (ds / "images" / split).mkdir(parents=True, exist_ok=True)
        (ds / "labels" / split).mkdir(parents=True, exist_ok=True)
    n: dict[str, int] = defaultdict(int)

    def put(name: str, src: Path, boxes: list[list[float]], split: str) -> None:
        with Image.open(src) as im:
            w, h = im.size
        link = ds / "images" / split / f"{name}.jpg"
        if not link.exists():
            link.symlink_to(src.resolve())
        (ds / "labels" / split / f"{name}.txt").write_text(yolo_label(boxes, w, h))
        n[f"{split}_{'bench' if boxes else 'empty'}"] += 1

    conn = sqlite3.connect(f"file:{Path(db).resolve()}?mode=ro", uri=True)
    marks = ",".join("?" * len(NO_TRAINING))
    listed = ""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'bench_candidate_sources'"
    ).fetchone():
        listed = (
            "AND c.id NOT IN (SELECT bench_candidate_id FROM bench_candidate_sources "
            f"WHERE source IN ({marks}))"
        )
    rows = conn.execute(
        f"""SELECT i.id, i.filepath, c.lat, c.lng, d.id FROM images i
            JOIN bench_candidates c ON c.id = i.bench_candidate_id
            JOIN detections d ON d.image_id = i.id AND d.model_id = 'sam3'
            WHERE i.kind = 'aimed' AND i.filepath IS NOT NULL
              AND c.source NOT IN ({marks}) {listed}""",
        NO_TRAINING * (2 if listed else 1),
    ).fetchall()
    gold = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT image_id FROM image_annotations WHERE annotator LIKE 'oracle:%'"
        )
    }
    random.Random(seed).shuffle(rows)
    taken = 0
    for iid, fp, lat, lng, did in rows:
        if taken >= limit:
            break
        if iid in gold or in_test_area(lat, lng):
            continue
        src = Path(fp)
        src = src if src.is_absolute() else images_root / src
        if not src.is_file():
            continue
        boxes = usable(
            [
                (c, [b["x1"], b["y1"], b["x2"], b["y2"]])
                for c, b in (
                    (c, json.loads(b))
                    for c, b in conn.execute(
                        "SELECT confidence, bbox FROM detection_items WHERE detection_id = ?",
                        (did,),
                    )
                )
            ]
        )
        if boxes is None:
            continue
        cell = random.Random(f"{int(lat / CELL_DEG)},{int(lng / CELL_DEG)}")
        put(f"aimed_{iid}", src, boxes, "val" if cell.random() < VAL_SHARE else "train")
        taken += 1
    conn.close()
    for view, raw in load_dets(out / f"dets_{area}_sam3.jsonl").items():
        boxes = usable(raw)
        if boxes is not None:
            pano = random.Random(view.rsplit("_", 1)[0])  # all views of one together
            split = "val" if pano.random() < VIEW_VAL_SHARE else "train"
            put(f"sweep_{view}", view_dir(out, area) / f"{view}.jpg", boxes, split)
    (ds / "data.yaml").write_text(
        f"path: {ds.resolve()}\ntrain: images/train\nval: images/val\nnames:\n"
        + "".join(f"  {k}: {v}\n" for k, v in names.items())
    )
    return dict(n)


def _stop_if_large(_trainer) -> None:
    used = lasting_gb(LIMIT_GB)
    if used > LIMIT_GB:
        raise SystemExit(
            f"training is using {used:.1f} GB (limit {LIMIT_GB:g} GB): stopped; "
            "continue from the last finished epoch with --resume"
        )


def train(
    out: Path,
    weights: str,
    epochs: int,
    batch: int,
    imgsz: int,
    device: str,
    lr: float = 1e-4,
    resume: bool = False,
) -> None:
    from ultralytics import YOLO

    name = f"{Path(weights).stem}-bench"
    if resume:
        model = YOLO(str(out / "runs" / name / "weights" / "last.pt"))
        model.add_callback("on_train_batch_end", _stop_if_large)
        model.train(resume=True)
        return
    model = YOLO(weights)
    model.add_callback("on_train_batch_end", _stop_if_large)
    model.train(
        data=str(out / "dataset" / "data.yaml"),
        epochs=epochs,
        batch=batch,
        imgsz=imgsz,
        device=device,
        project=str(out.resolve() / "runs"),
        name=name,
        workers=2,
        exist_ok=True,
        # Ultralytics' automatic choice (0.002) wrecked the stock model within an epoch.
        optimizer="AdamW",
        lr0=lr,
        warmup_bias_lr=0.0,
        scale=0.7,  # sweep benches are smaller than the aimed photos'
        close_mosaic=2,
        plots=False,
    )


def score(out: Path, area: str, truth_file: Path) -> None:
    truth = json.loads(truth_file.read_text())
    print(f"{'model':<28}{'thr':>6}{'found':>10}{'recall':>8}{'flagged':>9}")
    for f in sorted(out.glob(f"dets_{area}_*.jsonl")):
        name = f.stem.removeprefix(f"dets_{area}_")
        for r in gate_scores(load_dets(f), truth):
            print(
                f"{name:<28}{r['threshold']:>6.2f}"
                f"{r['found']:>6}/{r['bench_views']:<3}{r['recall']:>8.2f}{r['flagged']:>9.2f}"
            )


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("cmd", choices=["views", "label", "export", "train", "score"])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--area", default="kvv")
    ap.add_argument("--panos", type=int, default=150)
    ap.add_argument("--sweep-root", type=Path, default=Path("data/sweep"))
    ap.add_argument("--db", default="data/benches.db")
    ap.add_argument("--images-root", type=Path, default=Path("."))
    ap.add_argument("--model", default="sam3")
    ap.add_argument("--weights-dir", type=Path, default=Path("models"))
    ap.add_argument("--floor", type=float, default=0.01)
    ap.add_argument("--limit", type=int, default=5000)
    ap.add_argument("--weights", default="models/yolo26m.pt")
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--device", default="mps")
    ap.add_argument("--truth", type=Path)
    ap.add_argument("--resume", action="store_true", help="continue training")
    a = ap.parse_args()
    if a.cmd == "views":
        print(views(a.out, a.area, a.panos, a.sweep_root))
    elif a.cmd == "label":
        print(label(a.out, a.area, a.model, a.weights_dir.resolve(), a.device, a.floor))
    elif a.cmd == "export":
        print(export(a.out, a.db, a.images_root, a.area, a.limit))
    elif a.cmd == "train":
        train(a.out, a.weights, a.epochs, a.batch, a.imgsz, a.device, a.lr, a.resume)
    else:
        if not a.truth:
            ap.error("score needs --truth")
        score(a.out, a.area, a.truth)


if __name__ == "__main__":
    main()

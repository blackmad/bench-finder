"""Memory-safe, scoped replacement for hero_fade.masks in heroes_new.py.

YOLO and SAM 3 run in separate processes. YOLO results are kept; SAM 3 only
processes remaining misses. Default is a read-only dry run.
"""
import argparse
import glob
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from bench_finder import hero_fade

DB = 'data/benches.db'
ROOT = Path('images')
SAM3_MIN = 0.5
MANUAL = {14500, 14711, 14998}
HELD = {14380, 14564, 14817, 14831, 14895, 14969, 14975, 14989}

ap = argparse.ArgumentParser()
ap.add_argument('--stage', choices=('yolo', 'sam'), required=True)
ap.add_argument('--write', action='store_true')
ap.add_argument('--batch-index', type=int, default=0)
ap.add_argument('--batch-size', type=int, default=100)
ap.add_argument('--limit', type=int)
a = ap.parse_args()
assert a.batch_size > 0 and a.batch_index >= 0 and (a.limit is None or a.limit > 0)

approved = {i for f in glob.glob('data/approved/*.json') for i in json.load(open(f))['approved']}
conn = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
photo = {r[0] for r in conn.execute(
    "SELECT DISTINCT i.bench_candidate_id FROM images i JOIN detections d ON d.image_id=i.id "
    "AND d.model_id='sam3' JOIN detection_items t ON t.detection_id=d.id "
    "WHERE i.capture_success=1 AND t.is_target=1 AND t.confidence>=?", (SAM3_MIN,))}
conn.close()
ids = sorted(approved & photo)
assert len(ids) == 1178
assert not (set(ids) & (MANUAL | HELD))
start = a.batch_index * a.batch_size
scope = set(ids[start:start + a.batch_size])
assert not (scope & (MANUAL | HELD))


def heroes_for(scope):
    conn = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    ours = {r[0] for r in conn.execute('SELECT id, bench_candidate_id FROM images') if r[1] in scope}
    conn.close()
    return [(i, p) for i, p in hero_fade._heroes(DB, ROOT) if i in ours]


def pending(heroes):
    conn = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    rows = conn.execute('SELECT image_id, source, created_at FROM hero_masks').fetchall()
    conn.close()
    done = {(i, s): datetime.fromisoformat(t).timestamp() for i, s, t in rows}
    out = [(i, p) for i, p in heroes
           if (i, str(p)) not in done or p.stat().st_mtime > done[(i, str(p))]]
    return out if a.limit is None else out[:a.limit]


heroes = heroes_for(scope)
todo = pending(heroes)
print('stage=', a.stage, 'batch_index=', a.batch_index, 'batch_benches=', len(scope),
      'batch_heroes=', len(heroes), 'pending_selected=', len(todo),
      'manual_excluded=', sorted(MANUAL), 'held_excluded=', sorted(HELD), flush=True)
assert not (scope & (MANUAL | HELD))
if not a.write:
    print('DRY RUN: no database rows written', flush=True)
    raise SystemExit(0)
if not todo:
    print('nothing pending', flush=True)
    raise SystemExit(0)

from bench_finder.bakeoff.detectors import free_gpu_cache
from bench_finder.memory_guard import Guard

conn = sqlite3.connect(DB, timeout=120)
conn.execute(hero_fade.SCHEMA)
guard = Guard(can_restart=False)
found = 0
try:
    if a.stage == 'yolo':
        from ultralytics import YOLO
        from types import SimpleNamespace
        yolo = YOLO('models/yolo11x-seg.pt')

        def detect(src):
            res = yolo.predict(str(src), conf=0.05, classes=[13],
                               device='mps', verbose=False)[0]
            if res.masks is None:
                return []
            return [SimpleNamespace(conf=float(b.conf),
                                    poly=[(float(x), float(y)) for x, y in xy])
                    for b, xy in zip(res.boxes, res.masks.xyn, strict=True)]
    else:
        from bench_finder.bakeoff.detectors import MODELS
        free_gpu_cache()  # fresh process: hand back anything held before SAM 3 loads
        sam = MODELS['sam3']
        sam.load(Path('models'), 'mps')

        def detect(src):
            return sam.detect(src)

    for n, (image_id, src) in enumerate(todo, 1):
        detection = hero_fade.pick(detect(src))
        if detection is not None:
            found += 1
            conn.execute(
                'INSERT OR REPLACE INTO hero_masks VALUES (?,?,?,?,?)',
                (image_id, str(src), json.dumps(detection.poly), detection.conf,
                 datetime.now(UTC).isoformat()),
            )
            conn.commit()
        free_gpu_cache()
        guard.check()
        if n % 10 == 0 or n == len(todo):
            print('processed=', n, 'of=', len(todo), 'with_outline=', found, flush=True)
finally:
    conn.close()
print('stage_complete=', a.stage, 'processed=', len(todo), 'with_outline=', found, flush=True)

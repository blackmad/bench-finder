"""Resumable, memory-bounded re-centring for the approved aerial batch.

Selects only pending jobs, smallest image ID first. Apple defaults to 1024 px;
Google and Amsterdam default to 2048 px. Default is a read-only dry run.
"""
import argparse
import glob
import json
import sqlite3
from pathlib import Path

from bench_finder import recentre, recut

DB = 'data/benches.db'
ROOT = Path('images')
MANUAL = {14500, 14711, 14998}
HELD = {14380, 14564, 14817, 14831, 14895, 14969, 14975, 14989}

ap = argparse.ArgumentParser()
ap.add_argument('--source', choices=('google', 'apple', 'amsterdam'), required=True)
ap.add_argument('--limit', type=int, default=20)
ap.add_argument('--out-px', type=int)
ap.add_argument('--min-conf', type=float, default=0.5)
ap.add_argument('--write', action='store_true')
a = ap.parse_args()
assert a.limit > 0 and 0.0 <= a.min_conf <= 1.0
selected_out_px = a.out_px or (1024 if a.source == 'apple' else recut.HIRES_PX)
assert selected_out_px > 0

approved = {i for f in glob.glob('data/approved/*.json') for i in json.load(open(f))['approved']}
conn = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
photo = {r[0] for r in conn.execute(
    "SELECT DISTINCT i.bench_candidate_id FROM images i JOIN detections d ON d.image_id=i.id "
    "AND d.model_id='sam3' JOIN detection_items t ON t.detection_id=d.id "
    "WHERE i.capture_success=1 AND t.is_target=1 AND t.confidence>=0.5")}
conn.close()
ids = approved & photo
assert len(ids) == 1178
assert not (ids & (MANUAL | HELD))

jobs, boxes = recentre._hero_jobs(DB, ROOT, a.min_conf)
jobs = [j for j in jobs if j.bench_id in ids and j.source == a.source]
assert not ({j.bench_id for j in jobs} & (MANUAL | HELD))

def output(job):
    return recut.output_path(ROOT / 'centred', job)

pending = [j for j in jobs if not output(j).is_file() or output(j).stat().st_size == 0]
selected = pending[:a.limit]
selected_ids = {j.image_id for j in selected}
selected_boxes = {i: b for i, b in boxes.items() if i in selected_ids}
print('source=', a.source, 'source_jobs=', len(jobs), 'pending_before=', len(pending),
      'selected=', len(selected), 'out_px=', selected_out_px, 'min_conf=', a.min_conf, flush=True)
print('selected_jobs=', [(j.bench_id, j.image_id) for j in selected], flush=True)
if not a.write:
    print('DRY RUN: no images written', flush=True)
    raise SystemExit(0)
if not selected:
    print('nothing pending', flush=True)
    raise SystemExit(0)

recentre._hero_jobs = lambda db, images_root, min_conf=0.0: (selected, selected_boxes)
original_run = recut.run
async def bounded_run(job_batch, out_dir, *, concurrency=1, requested_px=recut.HIRES_PX):
    return await original_run(job_batch, out_dir, concurrency=1, out_px=selected_out_px)
recut.run = bounded_run
print('result=', recentre.run_all(DB, ROOT, 0.5, 1), flush=True)
remaining = [j for j in pending if not output(j).is_file() or output(j).stat().st_size == 0]
print('pending_after=', len(remaining), 'remaining_jobs=', [(j.bench_id, j.image_id) for j in remaining[:10]], flush=True)

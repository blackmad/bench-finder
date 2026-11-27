"""Local progress page for the long chains (``data/gaps.sh`` and friends).

    uv run python -m bench_finder.dashboard [--log data/gaps.log] [--port 8899]
    open http://localhost:8899

    # scripts/utrecht_local.sh (step markers in data/utrecht_steps, counts in the city box)
    uv run python -m bench_finder.dashboard --log data/utrecht.log \
        --script scripts/utrecht_local.sh --steps data/utrecht_steps --city utrecht

Each refresh reads the chain log for the steps (``== name date`` headers), counts
the running step's progress straight from the database and image folders (the
log only keeps a tail), and turns the last ~15 minutes of samples into a rate
and an estimated finish. Read-only; it never touches the jobs.
"""

from __future__ import annotations

import argparse
import html
import re
import sqlite3
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


DB = "data/benches.db"
IMAGES = Path("images")
HEADER = re.compile(
    r"^== (.+?) (\w{3} \w{3} +\d+ [\d:]+ \w+ \d{4}|\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)$"
)
RUN = "==== "  # utrecht_local.sh: a (re)run starts; earlier lines belong to older runs
BBOX: tuple[float, float, float, float] | None = None  # --city: count only inside it
STEPS_DIR: Path | None = None  # --steps: <name>.done markers of finished steps
WINDOW_S = 15 * 60
# Rough minutes per step, from tonight's sizes (Apple M-series, SAM 3 ~1.8 s and
# Qwen ~3.6 s per image). Steps not listed get DEFAULT_MIN. A running step with a
# measured rate uses that instead.
GUESS_MIN = {
    # utrecht_local.sh (Utrecht, 2026-11-27: ~4,600 benches)
    "sam3 verify": 1,
    "draft publish": 10,
    "vantage far": 30,
    "yolo": 10,
    "occlusion": 1,  # skipped without Ollama
    "recut": 20,
    "addresses": 3,
    "stops": 1,
    "platforms": 1,
    "mark stops": 1,
    "places": 2,
    "embed": 15,
    "free labels": 5,
    "vantage": 60,
    "wide": 25,
    "yolo outlines": 60,
    "sam3": 60,
    "recentre": 30,
    "local occlusion": 180,
    "hero masks": 150,
    "fade": 10,
    "publish": 25,
    "triage": 5,
    "bgt import": 10,
    "fetch images": 180,
}
DEFAULT_MIN = 15


def guess_s(step: str) -> float:
    s = step.lower().replace("_", " ")
    return 60 * next((m for k, m in GUESS_MIN.items() if s.startswith(k)), DEFAULT_MIN)


def _q(sql: str, *args) -> int:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    try:
        return int(conn.execute(sql, args).fetchone()[0] or 0)
    finally:
        conn.close()


def _files(pattern: str, sub: str = "") -> int:
    d = IMAGES / sub if sub else IMAGES
    return sum(1 for _ in d.glob(pattern)) if d.exists() else 0


OCC_TODO = """SELECT COUNT(DISTINCT i.id) FROM images i
  JOIN detections d ON d.image_id=i.id AND d.model_id='sam3' AND d.detection_success=1
  JOIN detection_items di ON di.detection_id=d.id AND di.is_target=1 AND di.confidence>=0.6
  WHERE i.kind='aimed' AND NOT EXISTS (SELECT 1 FROM image_annotations a
  WHERE a.image_id=i.id AND a.label_type='occluded')"""


def counter(step: str) -> tuple[int, int | None] | None:
    """(done, total or None) for a step, by the start of its name."""
    s = step.lower().replace("_", " ")
    if BBOX:
        return city_counter(s)
    if s.startswith("vantage"):
        f = Path("data/vantage_done.txt")
        done = len(f.read_text().split()) if f.exists() else 0
        return done, _q("SELECT COUNT(*) FROM bench_candidates")
    if s.startswith("wide"):
        return _files("aimed_*_amsterdam_wide.jpg"), None
    if s.startswith("yolo outlines"):
        todo = _q(
            "SELECT COUNT(DISTINCT d.image_id) FROM detections d JOIN detection_items di "
            "ON di.detection_id = d.id WHERE d.model_id = 'yolo11x-seg' AND di.polygon IS NULL"
        )
        done = (
            _q(
                "SELECT COUNT(DISTINCT d.image_id) FROM detections d WHERE d.model_id = 'yolo11x-seg'"
            )
            - todo
        )
        return done, done + todo
    if s.startswith("sam3"):
        # YOLO runs first on views it hasn't seen, then SAM 3 on what YOLO missed.
        from bench_finder.detect_aimed import todo_images

        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
        try:
            left = len(todo_images(conn, None, "yolo11x-seg")) + len(
                todo_images(conn, None, "sam3")
            )
            done = conn.execute(
                "SELECT COUNT(*) FROM detections WHERE model_id IN ('sam3', 'yolo11x-seg')"
            ).fetchone()[0]
        finally:
            conn.close()
        return done, done + left
    if s.startswith("recentre"):
        return _files("*.jpg", "centred"), None
    if s.startswith("local occlusion"):
        done = _q(
            "SELECT COUNT(*) FROM image_annotations WHERE annotator LIKE 'ollama/%' AND label_type='occluded'"
        )
        return done, done + _q(OCC_TODO)
    if s.startswith("hero masks"):
        try:
            done = _q("SELECT COUNT(*) FROM hero_masks")
        except sqlite3.OperationalError:
            done = 0
        return done, _files("*.jpg", "centred") or None
    if s.startswith("fade"):
        try:
            total = _q("SELECT COUNT(*) FROM hero_masks")
        except sqlite3.OperationalError:
            total = None
        return _files("*.jpg", "faded"), total
    if s.startswith("fetch images"):
        total = _q("SELECT COUNT(*) FROM bench_candidates WHERE source='BGT'")
        pending = _q(
            "SELECT COUNT(*) FROM bench_candidates WHERE source='BGT' AND status='PENDING'"
        )
        return total - pending, total
    return None


def _city_ids() -> set[int]:
    w, s_, e, n = BBOX  # type: ignore[misc]
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    try:
        return {
            r[0]
            for r in conn.execute(
                "SELECT id FROM bench_candidates WHERE lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?",
                (s_, n, w, e),
            )
        }
    finally:
        conn.close()


def _done_ids(name: str) -> set[int]:
    f = Path(DB).with_name(name)
    return {int(x) for x in f.read_text().split()} if f.exists() else set()


def city_counter(s: str) -> tuple[int, int | None] | None:
    """Counters for utrecht_local.sh's steps, inside the city box."""
    w, s_, e, n = BBOX  # type: ignore[misc]
    box = "c.lat BETWEEN ? AND ? AND c.lng BETWEEN ? AND ?"
    args = (s_, n, w, e)
    if s.startswith("fetch images"):
        total = _q(f"SELECT COUNT(*) FROM bench_candidates c WHERE {box}", *args)
        pending = _q(
            f"SELECT COUNT(*) FROM bench_candidates c WHERE {box} AND c.status='PENDING'",
            *args,
        )
        return total - pending, total
    if s.startswith(("yolo", "sam3")) and "verify" not in s:
        from bench_finder.detect_aimed import todo_images

        model = "sam3" if s.startswith("sam3") else "yolo11x-seg"
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
        try:
            left = len(todo_images(conn, BBOX, model))
        finally:
            conn.close()
        done = _q(
            "SELECT COUNT(DISTINCT d.image_id) FROM detections d JOIN images i ON i.id = d.image_id "
            f"JOIN bench_candidates c ON c.id = i.bench_candidate_id WHERE d.model_id = ? AND {box}",
            model,
            *args,
        )
        return done, done + left
    if s.startswith("vantage far"):
        return len(_done_ids("vantage_photoless_far80_done.txt") & _city_ids()), None
    if s.startswith("vantage"):
        ids = _city_ids()
        return len(_done_ids("vantage_done.txt") & ids), len(ids)
    if s.startswith("embed"):
        from bench_finder.embed import CACHE

        try:
            import numpy as np

            return len(np.load(CACHE)["ids"]), None
        except (OSError, KeyError):
            return None
    if s.startswith("recentre"):
        return _files("*.jpg", "centred"), None
    if s.startswith("hero masks"):
        try:
            return _q("SELECT COUNT(*) FROM hero_masks"), None
        except sqlite3.OperationalError:
            return None
    return None


samples: dict[str, deque] = {}


def rate_per_s(step: str, done: int) -> float | None:
    q = samples.setdefault(step, deque())
    now = time.time()
    q.append((now, done))
    while q and now - q[0][0] > WINDOW_S:
        q.popleft()
    if len(q) < 2 or q[-1][0] - q[0][0] < 30:
        return None
    r = (q[-1][1] - q[0][1]) / (q[-1][0] - q[0][0])
    return r if r > 0 else None


def parse_log(log: Path) -> tuple[list[tuple[str, datetime, list[str]]], bool]:
    steps: list[tuple[str, datetime, list[str]]] = []
    if not log.exists():
        return steps, False
    lines = log.read_text(errors="replace").splitlines()
    runs = [k for k, line in enumerate(lines) if line.startswith(RUN)]
    for line in lines[runs[-1] if runs else 0 :]:
        m = HEADER.match(line)
        if m:
            when = (
                datetime.strptime(m[2], "%Y-%m-%d %H:%M:%S")
                if m[2][0].isdigit()
                else datetime.strptime(
                    re.sub(" +", " ", m[2]), "%a %b %d %H:%M:%S %Z %Y"
                )
            )
            steps.append((m[1], when, []))
        elif steps:
            steps[-1][2].append(line)
    finished = bool(steps) and steps[-1][0].startswith("done")
    if STEPS_DIR and steps:  # marker scripts: done when the last step left its marker
        finished = (STEPS_DIR / f"{steps[-1][0]}.done").exists() and steps[-1][
            0
        ] == "publish"
    return steps, finished


STEP = re.compile(r'echo "== (.+?) \$\(date\)"|^\s*step (\w+)\s')
FUNC = re.compile(r"^(\w+)\(\) *\{")


def plan(script: Path) -> list[str]:
    """Step names in the order the chain script runs them, functions expanded."""
    if not script.exists():
        return []
    funcs: dict[str, list[str]] = {}
    main: list[str] = []
    cur: list[str] | None = None
    for line in script.read_text().splitlines():
        m = FUNC.match(line.strip())
        if m:
            cur = funcs.setdefault(m[1], [])
            continue
        if cur is not None and line.strip() == "}":
            cur = None
            continue
        target = cur if cur is not None else main
        step = STEP.search(line)
        if step:
            target.append(step[1] or step[2])
        elif cur is None and line.strip() in funcs:
            target.append("@" + line.strip())
    out: list[str] = []
    for item in main:
        out.extend(funcs[item[1:]] if item.startswith("@") else [item])
    return [s for s in out if s != "done"]


def fmt_dur(s: float) -> str:
    s = int(s)
    return (
        f"{s // 3600}h {s % 3600 // 60:02d}m"
        if s >= 3600
        else f"{s // 60}m {s % 60:02d}s"
    )


def page(log: Path, script: Path) -> str:
    e = html.escape
    steps, finished = parse_log(log)
    planned = plan(script)
    now = datetime.now()
    rows, card = [], ""
    left_s = 0.0  # time still to go for the running step
    run_row: int | None = None
    for k, (name, start, out) in enumerate(steps):
        end = steps[k + 1][1] if k + 1 < len(steps) else None
        running = end is None and not finished
        elapsed = ((end or now) - start).total_seconds()
        dur = fmt_dur(elapsed)
        last = e(out[-1][:140]) if out else ""
        if running:
            left_s = max(guess_s(name) - elapsed, 60)
        rows.append(
            f"<tr class={'run' if running else ''}><td>{e(name)}</td>"
            f"<td>{start:%H:%M}</td><td>{dur}{' …' if running else ''}</td><td><small>{{progress}}</small></td></tr>"
            if running
            else f"<tr><td>{e(name)}</td><td>{start:%H:%M}</td><td>{dur}</td><td><small>{last}</small></td></tr>"
        )
        run_row = len(rows) - 1 if running else None
        if running:
            c = None
            try:
                c = counter(name)
            except sqlite3.OperationalError as err:
                card = f"<p>database busy ({e(str(err))}); retrying next refresh</p>"
            if c:
                done, total = c
                r = rate_per_s(name, done)
                bits = [f"<b>{done:,}</b>" + (f" of {total:,}" if total else "")]
                if r:
                    bits.append(f"{r * 60:,.1f}/min")
                if r and total and total > done:
                    left_s = (total - done) / r
                    eta = time.time() + left_s
                    bits.append(
                        f"finishes ≈ <b>{datetime.fromtimestamp(eta):%H:%M}</b> (in {fmt_dur((total - done) / r)})"
                    )
                elif not r:
                    bits.append("measuring rate…")
                pct = f"{100 * done / total:.1f}" if total else "0"
                card = (
                    f"<h2>{e(name)}</h2><div class=bar><i style='width:{pct}%'></i></div>"
                    f"<p>{' · '.join(bits)}</p>"
                )
            elif not card:
                card = f"<h2>{e(name)}</h2><p>running for {dur}; no counter for this step</p>"
    if steps and not finished and run_row is not None:
        prog = (
            re.sub(r"<[^>]+>", "", card.split("<p>", 1)[1].split("</p>")[0])
            if "<p>" in card
            else ""
        )
        rows[run_row] = rows[run_row].replace("{progress}", e(prog))
    if STEPS_DIR:  # what has no marker and hasn't started in this run
        seen = {name for name, _, _ in steps}
        upcoming = [
            n
            for n in planned
            if n not in seen and not (STEPS_DIR / f"{n}.done").exists()
        ]
        upcoming = [] if finished else upcoming
    else:
        upcoming = [] if finished else planned[len(steps) :]
    t = time.time() + left_s
    for n in upcoming:
        g = guess_s(n)
        start_at, t = datetime.fromtimestamp(t), t + g
        rows.append(
            f"<tr class=todo><td>{e(n.split(' $')[0])}</td><td>≈ {start_at:%H:%M}</td>"
            f"<td>≈ {fmt_dur(g)}</td><td></td></tr>"
        )
    if planned and not finished:
        end_at = datetime.fromtimestamp(t)
        day = "" if end_at.date() == now.date() else f"{end_at:%a} "
        card = (
            f"<p class=all>All {len(planned)} steps done ≈ <b>{day}{end_at:%H:%M}</b> "
            f"(in {fmt_dur(t - time.time())}) · step {len(steps)} of {len(planned)} · "
            "<small>later steps are rough guesses</small></p>" + card
        )
    tail = "\n".join(steps[-1][2][-6:]) if steps else ""
    status = "finished" if finished else ("running" if steps else "not started")
    return (
        "<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=20>"
        "<title>Bench jobs</title><style>body{font:14px system-ui;margin:20px;background:#f7f0e1;color:#2b261e;max-width:980px}"
        "table{border-collapse:collapse;width:100%}td{padding:4px 8px;border-bottom:1px solid #ddd2bd;vertical-align:top}"
        "p.all{font-size:16px}tr.run{background:#fffdf8;font-weight:600}tr.todo{color:#9a8f7c}.bar{height:10px;background:#ddd2bd;border-radius:5px;overflow:hidden}"
        ".bar i{display:block;height:100%;background:#4f8a5b}pre{background:#fffdf8;padding:8px;white-space:pre-wrap;font-size:12px}"
        "small{color:#675d4d;font-weight:400}</style>"
        f"<h1>{e(log.name)} · {status}</h1><p><small>refreshes every 20 s · {now:%H:%M:%S}</small></p>"
        f"{card}<table>{''.join(rows)}</table><h3>Log tail</h3><pre>{e(tail)}</pre>"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--log", type=Path, default=Path("data/gaps.log"))
    ap.add_argument(
        "--script", type=Path, help="the chain script (default: the log's .sh)"
    )
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--steps", type=Path, help="step marker directory (<name>.done)")
    ap.add_argument("--city", help="count progress only inside this city's box")
    a = ap.parse_args()
    global BBOX, STEPS_DIR  # noqa: PLW0603 -- set once from the command line
    STEPS_DIR = a.steps
    if a.city:
        from bench_finder.coverage import parse_bbox

        BBOX = parse_bbox(a.city)

    class H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = page(a.log, a.script or a.log.with_suffix(".sh")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    print(f"http://localhost:{a.port}")
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()

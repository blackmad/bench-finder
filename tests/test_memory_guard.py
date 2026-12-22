import os
import subprocess
import sys

import pytest

from bench_finder import memory_guard
from bench_finder.memory_guard import Guard


def test_footprint_is_measured():
    assert 0.001 < memory_guard.footprint_gb() < 50


def test_stays_quiet_under_the_limit(monkeypatch):
    monkeypatch.setattr(memory_guard, "footprint_gb", lambda: 1.0)
    Guard(limit_gb=2).check()


def test_ignores_a_momentary_jump(monkeypatch):
    readings = iter([10.2, 7.4])
    monkeypatch.setattr(memory_guard, "footprint_gb", lambda: next(readings))
    monkeypatch.setattr(memory_guard, "RECHECK_S", 0)
    Guard(limit_gb=10).check()


def test_stops_when_a_restart_cannot_help(monkeypatch):
    monkeypatch.setattr(memory_guard, "footprint_gb", lambda: 3.0)
    with pytest.raises(SystemExit, match="would not help"):
        Guard(limit_gb=2).check()
    g = Guard(limit_gb=2, can_restart=False)
    g.photos = memory_guard.MIN_PHOTOS
    with pytest.raises(SystemExit, match="run the same command again"):
        g.check()


def test_restart_carries_on_where_it_left_off(tmp_path):
    job = tmp_path / "job.py"
    job.write_text(
        "import sys, os\n"
        "from pathlib import Path\n"
        "from bench_finder import memory_guard as m\n"
        "m.MIN_PHOTOS = 2\n"
        "m.RECHECK_S = 0\n"
        "f = Path(sys.argv[1])\n"
        "n = len(f.read_text()) if f.exists() else 0\n"
        "g = m.Guard(limit_gb=1)\n"
        "print('start', n, os.getpid(), flush=True)\n"
        "for i in range(n, 7):\n"
        "    m.footprint_gb = lambda: g.photos * 0.4\n"
        "    f.write_text('x' * (i + 1))\n"
        "    g.check()\n"
        "print('end')\n"
    )
    r = subprocess.run(
        [sys.executable, str(job), str(tmp_path / "saved")],
        env={**os.environ, "PYTHONPATH": os.getcwd()},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    starts = [x.split() for x in r.stdout.splitlines() if x.startswith("start")]
    assert [s[1] for s in starts] == ["0", "3", "6"]
    assert len({s[2] for s in starts}) == 1  # same process id throughout
    assert r.stdout.strip().endswith("end")

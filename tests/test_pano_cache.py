import asyncio
import hashlib
import io
import sqlite3

import pytest
from PIL import Image

from bench_finder import pano_cache, sweep


BASE = "https://t1.data.amsterdam.nl/panorama/2025/06/16/run/pano_1/equirectangular/panorama_"


def jpeg(colour: str, width: int = 80) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (width, width // 2), colour).save(b, "JPEG")
    return b.getvalue()


@pytest.fixture
def drives(tmp_path, monkeypatch):
    mirror, files = tmp_path / "mirror", tmp_path / "files"
    (mirror / "packs/2025").mkdir(parents=True)
    files.mkdir()
    first, wanted = jpeg("red"), jpeg("blue")
    (mirror / "packs/2025/0000.pack").write_bytes(first + wanted)
    conn = sqlite3.connect(mirror / "index.sqlite")
    conn.execute("CREATE TABLE image (path, size, pack, offset, bytes)")
    conn.execute(
        "INSERT INTO image VALUES ('2025/06/16/run/pano_1', 8000, '2025/0000.pack', ?, ?)",
        (len(first), len(wanted)),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(pano_cache, "MIRROR", mirror)
    monkeypatch.setattr(pano_cache, "FILES", files)
    return files, wanted


def test_reads_from_the_mirror_pack(drives):
    _, wanted = drives
    assert pano_cache.read(BASE + "8000.jpg") == wanted
    assert pano_cache.read(BASE + "4000.jpg") is None
    assert pano_cache.read_any(BASE + "4000.jpg") == wanted


def test_falls_back_to_loose_files_and_skips_cut_off_ones(drives):
    files, _ = drives
    url = BASE.replace("pano_1", "pano_2") + "8000.jpg"
    f = files / f"{hashlib.sha1(url.encode()).hexdigest()}.jpg"
    whole = jpeg("green")
    f.write_bytes(whole[:-20])
    assert pano_cache.read(url) is None
    f.write_bytes(whole)
    assert pano_cache.read(url) == whole


def test_no_drives_means_none(tmp_path, monkeypatch):
    monkeypatch.setattr(pano_cache, "MIRROR", tmp_path / "none")
    monkeypatch.setattr(pano_cache, "FILES", tmp_path / "none")
    assert pano_cache.read_any(BASE + "4000.jpg") is None
    assert pano_cache.read_any("https://example.com/x.jpg") is None


def test_sweep_uses_the_mirror_without_downloading(drives, tmp_path):
    out = tmp_path / "eq.jpg"
    arr = asyncio.run(sweep._fetch(None, BASE + "4000.jpg", out))
    assert arr.shape == (2000, 4000, 3)
    assert arr[0, 0, 2] > 200  # the blue one

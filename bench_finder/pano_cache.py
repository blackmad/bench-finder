"""Read the city panoramas already on David's drives instead of downloading them.

Looks in the mirror's packs, then in the shared folder of loose files, and returns
None when neither has the picture. It never downloads and never writes.

* Mirror (``PANO_MIRROR``): JPEGs end to end in ``packs/...``; ``index.sqlite`` table
  ``image`` (path, size, pack, offset, bytes) says where each one is. The copy is
  still running, so the index is opened read-only but not ``immutable``.
* Loose files (``PANO_FILES``): named sha1(the 8000/4000 px image URL) + ``.jpg``.

    read("https://t1.data.amsterdam.nl/panorama/2025/.../panorama_4000.jpg")
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from pathlib import Path


MIRROR = Path(os.getenv("PANO_MIRROR", "/Volumes/Extreme SSD/amsterdam-panoramas"))
FILES = Path(os.getenv("PANO_FILES", "/Volumes/CanalPanoCache/pand-reference"))
URL = re.compile(
    r"^(https://[^/]+/panorama/(?P<path>.+)/equirectangular/panorama_)(?P<size>\d+)\.jpg$"
)
JPEG_START, JPEG_END = b"\xff\xd8", b"\xff\xd9"


def _whole(b: bytes) -> bytes | None:
    return (
        b if b.startswith(JPEG_START) and b.rstrip(b"\0").endswith(JPEG_END) else None
    )


def _from_mirror(path: str, size: int) -> bytes | None:
    index = MIRROR / "index.sqlite"
    if not index.is_file():
        return None
    try:
        conn = sqlite3.connect(
            f"{index.resolve().as_uri()}?mode=ro", uri=True, timeout=10
        )
        try:
            row = conn.execute(
                "SELECT pack, offset, bytes FROM image WHERE path = ? AND size = ?",
                (path, size),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        with (MIRROR / "packs" / row[0]).open("rb") as f:
            f.seek(row[1])
            return _whole(f.read(row[2]))
    except (sqlite3.Error, OSError):  # drive unplugged, or the index is mid-write
        return None


def _from_files(url: str) -> bytes | None:
    try:
        name = hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()
        return _whole((FILES / f"{name}.jpg").read_bytes())
    except OSError:
        return None


def read(url: str) -> bytes | None:
    """The cached JPEG for a panorama image URL at exactly that size, or None."""
    m = URL.match(url)
    if not m:
        return None
    return _from_mirror(m["path"], int(m["size"])) or _from_files(url)


def read_any(url: str) -> bytes | None:
    """Like ``read``, but settles for the 8000 px version, which most copies are."""
    m = URL.match(url)
    if not m:
        return None
    return read(url) or (read(f"{m[1]}8000.jpg") if int(m["size"]) < 8000 else None)

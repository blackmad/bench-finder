"""Keep long model runs from filling the Mac's memory.

SAM 3 on the Mac's GPU held more memory with every photo (29 GB after about 2,000 on
2026-12-22, which ran the machine out of memory). ``Sam3Detector`` now hands it back
after each photo and stays near 8.5 GB; this is the safety net if something grows
again. Don't set the limit under 10 GB: a fresh SAM 3.1 already needs 8 to 9. A resumable job calls ``Guard.check()`` after each photo it has saved. Above the limit
the process replaces itself with a fresh copy of the same command, which frees
everything, and the job carries on where it left off.

The size is macOS's "physical footprint", as in Activity Monitor: it counts GPU
memory, which RSS mostly leaves out.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time


LIMIT_GB = float(os.getenv("BENCH_MEMORY_GB", "10"))
RECHECK_S = 1.0  # SAM 3 can jump by 2-3 GB for a moment on one photo
MIN_PHOTOS = 20  # over the limit sooner than this: restarting would not help


def lasting_gb(limit_gb: float) -> float:
    """The footprint, measured again after a moment if it is over ``limit_gb``."""
    used = footprint_gb()
    if used > limit_gb:
        time.sleep(RECHECK_S)
        used = min(used, footprint_gb())
    return used


def footprint_gb() -> float:
    """This process's memory in GB (0.0 if the system won't say)."""
    if sys.platform == "darwin":
        # struct rusage_info_v0: a 16-byte uuid, then uint64s; [7] is ri_phys_footprint
        buf = (ctypes.c_uint64 * 12)()
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        if lib.proc_pid_rusage(os.getpid(), 0, ctypes.byref(buf)) != 0:
            return 0.0
        return buf[2 + 7] / 1e9
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e9
    except OSError:
        return 0.0


class Guard:
    def __init__(self, limit_gb: float = LIMIT_GB, can_restart: bool = True) -> None:
        self.limit_gb, self.can_restart, self.photos = limit_gb, can_restart, 0

    def check(self) -> None:
        """Call when everything done so far is saved."""
        self.photos += 1
        used = lasting_gb(self.limit_gb)
        if used <= self.limit_gb:
            return
        what = f"using {used:.1f} GB after {self.photos} photos (limit {self.limit_gb:g} GB)"
        if self.photos < MIN_PHOTOS:
            raise SystemExit(f"{what}: stopped, a restart would not help")
        if not self.can_restart:
            raise SystemExit(f"{what}: stopped, run the same command again to continue")
        print(f"{what}: restarting to free it", flush=True)
        sys.stderr.flush()
        os.execv(sys.executable, sys.orig_argv)

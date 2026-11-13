#!/usr/bin/env python3
"""Measure what one frame of Beacon costs.

Renders 600 frames offscreen, 100 in each state, in the order the tour uses.
Each state starts with its 1.2 s crossfade from the one before (drawn live,
the most expensive case) and then runs settled (cached layers). Three
sessions are open, so the bezel markers are drawn too. A frame here is what
the app does per frame: step the animation, then render_scene into a
window-sized image.

Run:  QT_QPA_PLATFORM=offscreen python3 tools/bench_render.py [--dpr 2]
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

import beacon as B

FRAMES_PER_STATE = 100
DT = 1 / 60


def fleet_for(state: str) -> list:
    """Three open sessions; the last one carries the state being shown."""
    return [{"_key": "a", "project": "atlas", "effective_state": "working", "ts": 1.0},
            {"_key": "b", "project": "tidepool", "effective_state": "idle", "ts": 2.0},
            {"_key": "c", "project": "ledger", "effective_state": state, "ts": 3.0}]


def bench(dpr: float) -> list:
    img = QImage(round(B.WIN * dpr), round(B.WIN * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    lens = B.Lens("resting")
    now = 1000.0
    times = []
    for state in B.STATES:
        lens.poll(state, fleet_for(state), now, arm=False)   # like Force state
        for _ in range(FRAMES_PER_STATE):
            t0 = time.perf_counter()
            lens.tick(DT, now)
            img.fill(Qt.transparent)
            p = QPainter(img)
            B.render_scene(p, lens.pal, lens.A, lens.row.visible(), None)
            p.end()
            times.append((time.perf_counter() - t0) * 1000)
            now += DT
    return times


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dpr", type=float, nargs="*", default=[1.0, 2.0],
                    help="device pixel ratios to test (default: 1 2)")
    args = ap.parse_args()
    QApplication([])
    for dpr in args.dpr:
        B._cache.clear()
        times = bench(dpr)
        settled = [t for i, t in enumerate(times) if i % FRAMES_PER_STATE >= 75]
        print(f"{dpr:g}x: {len(times)} frames  mean {statistics.mean(times):.2f} ms  "
              f"p95 {sorted(times)[int(len(times) * .95)]:.2f} ms  "
              f"worst {max(times):.2f} ms  (settled frames: mean "
              f"{statistics.mean(settled):.2f} ms)  budget at 60 fps: 16.7 ms")


if __name__ == "__main__":
    main()

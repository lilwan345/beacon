#!/usr/bin/env python3
"""Measure what one frame of Beacon costs, for each scene.

Lens: renders 600 frames offscreen, 100 in each state, in the order the tour
uses. Each state starts with its 1.2 s crossfade from the one before (drawn
live, the most expensive case) and then runs settled (cached layers). Three
sessions are open, so the bezel markers are drawn too.

Doorway: the same 600 frames with three live sessions, the middle one
carrying the state (so asking really arms for a second and then makes its
entrance, and the other doors dim). Doors that are still come from cached
layers; moving ones are drawn live.

A frame here is what the app does per frame: step the animation (Lens.tick,
then the scene's step), then render the scene into a window-sized image.
"Settled" is the mean of the last 25 frames of each state; "held" is the
mean of 60 frames of each state's held look, 1.5 s after it settled.

Run:  QT_QPA_PLATFORM=offscreen python3 tools/bench_render.py [--dpr 1 2]
                                                              [--scene lens doorway]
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


def _canvas(scene, dpr: float) -> QImage:
    w, h = scene.size()
    img = QImage(round(w * dpr), round(h * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    return img


def _frame(img: QImage, scene, lens) -> None:
    img.fill(Qt.transparent)
    p = QPainter(img)
    scene.paint(p, lens, None)
    p.end()


def bench(dpr: float) -> list:
    """The lens (unchanged from before scenes, through LensScene)."""
    scene = B.LensScene()
    img = _canvas(scene, dpr)
    lens = B.Lens("resting")
    now = 1000.0
    times = []
    for state in B.STATES:
        lens.poll(fleet_for(state), now, forced=state)   # like Force state
        for _ in range(FRAMES_PER_STATE):
            t0 = time.perf_counter()
            lens.tick(DT, now)
            _frame(img, scene, lens)
            times.append((time.perf_counter() - t0) * 1000)
            now += DT
    return times


def bench_doorway(dpr: float) -> tuple:
    """(tour frames, {state: held frame mean}) for the Doorway."""
    import scene_doorway as D
    scene = D.DoorwayScene()
    img = _canvas(scene, dpr)
    lens = B.Lens("resting")
    scene.sync(lens, None, snap=True)
    now, next_poll = 1000.0, 1000.0
    times = []
    for state in B.STATES:
        fleet = [] if state == "resting" else fleet_for(state)
        for _ in range(FRAMES_PER_STATE):
            t0 = time.perf_counter()
            if now >= next_poll:                         # detection polls every 0.5 s
                lens.poll(fleet, now)
                scene.sync(lens)
                next_poll += B.POLL_S
            lens.tick(DT, now)
            scene.step(DT, lens, False)
            _frame(img, scene, lens)
            times.append((time.perf_counter() - t0) * 1000)
            now += DT
    held = {}
    for state in B.STATES:
        s = D.held_sim(state, 3)
        s.run(1.5)
        scene.row = s.row
        hs = []
        for _ in range(60):
            t0 = time.perf_counter()
            s.lens.tick(DT, s.now)
            s.row.step(DT, s.lens)
            _frame(img, scene, s.lens)
            hs.append((time.perf_counter() - t0) * 1000)
            s.now += DT
        held[state] = statistics.mean(hs)
    return times, held


def report(name: str, dpr: float, times: list) -> None:
    settled = [t for i, t in enumerate(times) if i % FRAMES_PER_STATE >= 75]
    print(f"{name} {dpr:g}x: {len(times)} frames  mean {statistics.mean(times):.2f} ms  "
          f"p95 {sorted(times)[int(len(times) * .95)]:.2f} ms  "
          f"worst {max(times):.2f} ms  (settled frames: mean "
          f"{statistics.mean(settled):.2f} ms)  budget at 60 fps: 16.7 ms")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dpr", type=float, nargs="*", default=[1.0, 2.0],
                    help="device pixel ratios to test (default: 1 2)")
    ap.add_argument("--scene", nargs="*", default=sorted(B.SCENES), choices=sorted(B.SCENES),
                    help="scenes to test (default: all)")
    args = ap.parse_args()
    QApplication([])
    for name in sorted(args.scene, key=lambda n: n != "lens"):
        for dpr in args.dpr:
            if name == "lens":
                B._cache.clear()
                report("lens   ", dpr, bench(dpr))
            else:
                import scene_doorway as D
                D._cache.clear()
                times, held = bench_doorway(dpr)
                report("doorway", dpr, times)
                print("         held frames (3 sessions): " + "  ".join(
                    f"{st} {ms:.2f}" for st, ms in held.items()) + " ms")


if __name__ == "__main__":
    main()

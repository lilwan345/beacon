"""Reference renders of the Lens scene, used to prove it stays pixel-identical.

`cases(render)` draws a fixed set of lens frames (every held state at 1x and
2x, the Size zooms, markers with a hover, live crossfades and the asking
entrance) through `render(painter, pal, A, markers, hover_id)` and yields
(name, sha256 of the raw pixels). tests/golden/lens.json holds the hashes
taken from `beacon.render_scene` before scenes existed.

The hashes depend on the Qt raster engine, so after a PySide6 upgrade (and
only then) regenerate them:

    QT_QPA_PLATFORM=offscreen python3 tests/lens_cases.py --update
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import beacon as B  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "golden" / "lens.json"

FLEET3 = [("a", "atlas", "working"), ("b", "tidepool", "idle"), ("c", "ledger", "asking")]
FLEET5 = [("a", "atlas", "working"), ("b", "tidepool", "done"), ("c", "ledger", "asking"),
          ("d", "quill", "confused"), ("e", "harbor", "idle")]


def _fleet(spec) -> list:
    return [{"_key": k, "project": f, "effective_state": s, "ts": float(i)}
            for i, (k, f, s) in enumerate(spec)]


def _row(spec) -> "B.MarkerRow":
    recs = _fleet(spec)
    row = B.MarkerRow()
    win = B.winning_asking(recs)
    row.sync(B.marker_sessions(recs), B.overall_state(recs) == "asking",
             win["_key"] if win else None, snap=True)
    return row


def _hash(render, pal, A, markers=(), hover=None, dpr=1.0, zoom=1.0) -> str:
    from PySide6.QtGui import QImage, QPainter
    side = round(B.WIN * zoom * dpr)
    img = QImage(side, side, QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(0)
    p = QPainter(img)
    p.scale(zoom, zoom)                   # what the window does for the Size setting
    render(p, pal, A, list(markers), hover)
    p.end()
    return hashlib.sha256(bytes(img.constBits())[: img.sizeInBytes()]).hexdigest()


def _run(lens, secs, now, fleet=None, dt=1 / 60):
    t = 0.0
    next_poll = 0.0
    while t < secs - 1e-9:
        if fleet is not None and t >= next_poll - 1e-9:
            lens.poll(fleet, now + t)
            next_poll += B.POLL_S
        lens.tick(dt, now + t)
        t += dt
    return now + t


def cases(render):
    """Yield (name, hash) for every reference frame."""
    for st in B.STATES:
        for dpr in (1.0, 2.0):
            yield f"held-{st}@{dpr:g}", _hash(render, dict(B.PALETTES[st]), B.held_anim(st),
                                              dpr=dpr)
    for st in ("asking", "working", "resting"):
        for zoom, dpr in ((1.5, 1.0), (2.0, 2.0), (1.5, 2.0)):
            yield (f"zoom-{st}-{zoom:g}@{dpr:g}",
                   _hash(render, dict(B.PALETTES[st]), B.held_anim(st), dpr=dpr, zoom=zoom))
    row3, row5 = _row(FLEET3), _row(FLEET5)
    for dpr in (1.0, 2.0):
        yield f"fleet3-hover@{dpr:g}", _hash(render, dict(B.PALETTES["asking"]),
                                             B.held_anim("asking"), row3.visible(), "c", dpr)
        yield f"fleet5@{dpr:g}", _hash(render, dict(B.PALETTES["asking"]),
                                       B.held_anim("asking"), row5.visible(), None, dpr)
    noask = [(k, f, "confused" if s == "asking" else s) for k, f, s in FLEET5]
    yield "fleet5-noask@2", _hash(render, dict(B.PALETTES["confused"]),
                                  B.held_anim("confused"), _row(noask).visible(), "b", 2.0)
    # live crossfades (drawn without caches) and a running confused flicker
    for a, b in (("working", "asking"), ("idle", "done"), ("asking", "resting"),
                 ("working", "confused")):
        lens = B.Lens(a, [])
        _run(lens, 1.5, 1000.0)
        lens.commit(b, 1001.5)
        for secs in (0.2, 0.5, 0.9):
            _run(lens, secs - lens.fade_secs, 1001.5 + lens.fade_secs)
            yield (f"fade-{a}-{b}-{secs:g}",
                   _hash(render, dict(lens.pal), B.Anim(**vars(lens.A)), dpr=2.0))
    # the full asking entrance with three sessions, through the real Lens
    before = [(k, f, "working" if k == "c" else s) for k, f, s in FLEET3]
    lens = B.Lens("working", _fleet(before))
    lens.A.phi = 1.2
    now = _run(lens, 1.5, 1000.0, _fleet(before))
    t0 = now
    for i, upto in enumerate((0.6, 1.2, 1.5, 1.9, 2.4, 4.0)):
        now = _run(lens, upto - (now - t0), now, _fleet(FLEET3))
        yield (f"entrance-{i}", _hash(render, dict(lens.pal), B.Anim(**vars(lens.A)),
                                      lens.row.visible(), None, 2.0))


def main() -> None:
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    hashes = dict(cases(B.render_scene))
    if "--update" in sys.argv:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(hashes, indent=1, sort_keys=True) + "\n")
        print(f"wrote {len(hashes)} hashes to {GOLDEN}")
    else:
        want = json.loads(GOLDEN.read_text())
        bad = [k for k, v in hashes.items() if want.get(k) != v]
        print(f"{len(hashes) - len(bad)}/{len(hashes)} match" + (f"; differ: {bad}" if bad else ""))


if __name__ == "__main__":
    main()

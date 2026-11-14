#!/usr/bin/env python3
"""Render Beacon's states to PNGs for the README and for design review.

Offscreen and deterministic: it imports Beacon's own `render_scene` (and the
window-free `Lens` for the asking sequence), so what you see here is exactly
what the app draws. Every image is written twice: name.png at 1x and
name@2x.png at 2x device pixels.

    assets/state-<state>.png  each state's held look at real size (150 x 150 pt,
                          transparent background, so it sits on any page)
    assets/states.png     all six states, 2x zoom, labelled (README hero)
    assets/asking.png     the asking moment at 3x zoom
    assets/fleet.png      three sessions, one asking, with the hover label

With --compare DIR it also writes, into DIR, the same frames over a dark
terminal, a white document and a busy wallpaper, plus the asking sequence,
the hover label and the marker classes, to compare side by side with the
design mockup's screenshots.

--scene doorway renders the Doorway scene instead (scene_doorway.py), into
assets/doorway/:

    state-<state>.png  each state's held look at real size (the slab only,
                       transparent background)
    states.png         all six states at 2.2x, labelled (README image)
    asking.png         the asking moment at 3x
    fleet.png          three sessions, the middle one asking, with its label

and with --compare DIR the frames of the mockup's shots/ folder (same names).

Run:  QT_QPA_PLATFORM=offscreen python3 tools/render_shots.py [--scene lens|doorway]
                                                              [--compare DIR]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QImage, QPainter, QColor, QFont, QRadialGradient, QLinearGradient
from PySide6.QtWidgets import QApplication

import beacon as B

ASSETS = ROOT / "assets"

DARK = QColor(30, 30, 30)            # a dark terminal
WHITE = QColor(255, 255, 255)        # a white document
CARD = QColor(22, 22, 24)

CAPTIONS = {
    "working": "a soft beam sweeps, once every 6 s",
    "asking": "the beam turns to you",
    "idle": "one steady lamp, completely still",
    "done": "a silver dawn on the horizon",
    "confused": "fog; the lamp stutters, then holds",
    "resting": "no session open",
}

# Demo sessions, in session-key order (the same folders as the mockup).
FLEET3 = [("a", "atlas", "working"), ("b", "tidepool", "idle"), ("c", "ledger", "asking")]
FLEET5_ALL = [("a", "atlas", "working"), ("b", "tidepool", "done"), ("c", "ledger", "asking"),
              ("d", "quill", "confused"), ("e", "harbor", "idle")]


# ------------------------------------------------------------------ helpers
def fleet(spec) -> list:
    return [{"_key": k, "project": folder, "effective_state": st, "ts": float(i)}
            for i, (k, folder, st) in enumerate(spec)]


def held_row(spec) -> B.MarkerRow:
    """A marker row already settled for these sessions."""
    recs = fleet(spec)
    row = B.MarkerRow()
    win = B.winning_asking(recs)
    row.sync(B.marker_sessions(recs), B.overall_state(recs) == "asking",
             win["_key"] if win else None, snap=True)
    return row


def canvas(w: float, h: float, dpr: float, bg=None) -> QImage:
    """A w x h pt image at dpr device pixels per pt."""
    img = QImage(round(w * dpr), round(h * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(bg if bg is not None else Qt.transparent)
    return img


def busy_wallpaper(p: QPainter, rect: QRectF) -> None:
    """The mockup's 'busy wallpaper': a diagonal blue-pink gradient under
    soft orange, teal, purple and yellow blobs."""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    g = QLinearGradient(x, y + h, x + w, y)
    g.setColorAt(0, QColor(27, 77, 140))
    g.setColorAt(1, QColor(200, 50, 90))
    p.fillRect(rect, g)
    # (centre x %, centre y %, radius x %, radius y %, colour, stop) back to front
    blobs = [(.35, .85, .40, .50, (245, 213, 71), .60), (.70, .90, .70, .70, (123, 63, 228), .60),
             (.92, .92, .45, .45, (255, 154, 60), .70), (.80, .20, .50, .60, (43, 209, 196), .62),
             (.18, .30, .60, .70, (255, 138, 61), .60)]
    for cx, cy, rx, ry, rgb, stop in blobs:
        p.save()
        p.translate(x + cx * w, y + cy * h)
        p.scale(rx * w, ry * h)
        rg = QRadialGradient(0, 0, 1)
        rg.setColorAt(0, QColor(*rgb))
        rg.setColorAt(stop, QColor(rgb[0], rgb[1], rgb[2], 0))
        p.fillRect(QRectF(-1, -1, 2, 2), rg)
        p.restore()


def draw_lens(p: QPainter, cx: float, cy: float, zoom: float, state: str,
              A: B.Anim = None, pal: dict = None, row: B.MarkerRow = None,
              hover: str = None) -> None:
    """Draw the object with its centre at (cx, cy), zoomed; with `hover`,
    also the hover label for that marker."""
    A = A or B.held_anim(state)
    pal = pal or dict(B.PALETTES[state])
    markers = row.visible() if row else []
    p.save()
    p.translate(cx - B.CX * zoom, cy - B.CY * zoom)
    p.scale(zoom, zoom)
    B.render_scene(p, pal, A, markers, hover)
    if hover and row:
        m = row.marks[hover]
        gap, y = B.label_anchor(m, A.sc)
        width = B.label_width(m.folder, B.STATE_WORD[m.state])
        B.render_label(p, B.CX - gap - width, y, m.folder, B.STATE_WORD[m.state])
    p.restore()


def text(p: QPainter, rect: QRectF, s: str, px: float, colour: QColor,
         bold: bool = False) -> None:
    f = QFont()
    f.setFamilies([".AppleSystemUIFont", "Helvetica Neue", "Helvetica"])
    f.setPixelSize(round(px))
    f.setWeight(QFont.DemiBold if bold else QFont.Normal)
    p.setFont(f)
    p.setPen(colour)
    p.drawText(rect, Qt.AlignHCenter | Qt.AlignVCenter, s)


def save(img_for_dpr, name: str, folder: Path) -> None:
    """Render at 1x and 2x and save name.png and name@2x.png."""
    folder.mkdir(parents=True, exist_ok=True)
    for dpr, suffix in ((1, ""), (2, "@2x")):
        img = img_for_dpr(dpr)
        path = folder / f"{name}{suffix}.png"
        img.save(str(path))
        print(f"wrote {path}  {img.width()}x{img.height()}")


def painted(w: float, h: float, bg, paint):
    """A function dpr -> image, for save()."""
    def make(dpr):
        img = canvas(w, h, dpr, bg)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        paint(p)
        p.end()
        return img
    return make


# ------------------------------------------------------------------- frames
def asking_sequence(times=(0.5, 1.2, 1.5, 1.9, 2.4, 3.0, 4.0)) -> list:
    """(time, palette, anim, row) snapshots of the asking entrance from
    working with three sessions. Times are from the first poll that reads
    asking; detection polls every 0.5 s and frames run at 60 fps."""
    before = [(k, f, "working" if k == "c" else s) for k, f, s in FLEET3]
    lens = B.Lens("working", fleet(before))
    lens.A.phi = 1.2
    dt, t, now = 1 / 60, -1.5, 1000.0          # settle 1.5 s in working first
    shots, next_poll = [], -1.5
    want_times = list(times)
    while want_times:
        if t >= next_poll - 1e-9:
            recs = fleet(FLEET3 if t >= -1e-9 else before)
            lens.poll(recs, now + t)
            next_poll += B.POLL_S
        lens.tick(dt, now + t)
        t += dt
        if t >= want_times[0] - 1e-9:
            A = B.Anim(**vars(lens.A))
            row = B.MarkerRow()
            row.marks = {k: B.Marker(**vars(m)) for k, m in lens.row.marks.items()}
            row.order = list(lens.row.order)
            shots.append((want_times.pop(0), dict(lens.pal), A, row))
    return shots


# ----------------------------------------------------------------- outputs
def per_state(state: str):
    return painted(B.WIN, B.WIN, None, lambda p: draw_lens(p, B.CX, B.CY, 1, state))


def states_grid(bg=CARD):
    tile_w, tile_h, zoom, cols = 300.0, 330.0, 2.0, 3

    def paint(p):
        for i, st in enumerate(B.STATES):
            x, y = (i % cols) * tile_w, (i // cols) * tile_h
            draw_lens(p, x + tile_w / 2, y + 150, zoom, st)
            text(p, QRectF(x, y + 280, tile_w, 22), st.capitalize(), 16,
                 QColor(238, 240, 245), bold=True)
            text(p, QRectF(x, y + 302, tile_w, 18), CAPTIONS[st], 12.5, QColor(140, 144, 152))
    return painted(tile_w * cols, tile_h * 2 + 10, bg, paint)


def single(state: str, zoom: float, row=None, hover=None, size=(460.0, 460.0), bg=CARD,
           backdrop=None, A=None, pal=None):
    w, h = size

    def paint(p):
        if backdrop:
            backdrop(p, QRectF(0, 0, w, h))
        # with a hover label, push the lens right so the label fits on its left
        cx = w / 2
        if hover:
            m = row.marks[hover]
            gap, _ = B.label_anchor(m, (A or B.held_anim(state)).sc)
            room = zoom * (gap + B.label_width(m.folder, B.STATE_WORD[m.state])) + 12
            cx = max(w - zoom * (B.R_OUT + 3), room)
        draw_lens(p, cx, h / 2, zoom, state, A=A, pal=pal, row=row, hover=hover)
    return painted(w, h, bg, paint)


def background_strip(backdrop_name: str):
    """Every state at real size and at 2.6x over one background."""
    bg = {"dark": DARK, "light": WHITE, "busy": None}[backdrop_name]
    w, h = 6 * 180.0, 360.0 + 170.0

    def paint(p):
        if backdrop_name == "busy":
            busy_wallpaper(p, QRectF(0, 0, w, h))
        for i, st in enumerate(B.STATES):
            draw_lens(p, i * 180 + 90, 180, 1.45, st)      # 1.45x: fits a 180 pt tile
            draw_lens(p, i * 180 + 90, 445, 1, st)
    return painted(w, h, bg, paint)


def sequence_strip():
    shots = asking_sequence()
    w, h = 7 * 270.0, 470.0

    def paint(p):
        for i, (t, pal, A, row) in enumerate(shots):
            cx = i * 270 + 135
            draw_lens(p, cx, 150, 2.2, "asking", A=A, pal=pal, row=row)
            draw_lens(p, cx, 385, 1, "asking", A=A, pal=pal, row=row)
            text(p, QRectF(cx - 60, 448, 120, 18), f"+{t:.1f} s", 12, QColor(200, 202, 208))
    return painted(w, h, DARK, paint)


def main() -> None:
    ap = argparse.ArgumentParser(description="Render Beacon's states to PNGs.")
    ap.add_argument("--scene", choices=sorted(B.SCENES), default="lens",
                    help="which scene to render (default: lens)")
    ap.add_argument("--compare", type=Path, metavar="DIR",
                    help="also write the design-review frames into DIR")
    args = ap.parse_args()
    QApplication([])
    if args.scene == "doorway":
        import render_doorway_shots as RD
        RD.assets(ASSETS / "doorway")
        if args.compare:
            RD.compare_shots(args.compare)
        return
    for st in B.STATES:
        save(per_state(st), f"state-{st}", ASSETS)
    save(states_grid(), "states", ASSETS)
    save(single("asking", 3), "asking", ASSETS)
    save(single("asking", 3, row=held_row(FLEET3), hover="c", size=(700.0, 440.0)),
         "fleet", ASSETS)

    if args.compare:
        compare_shots(args.compare)


def compare_shots(out: Path) -> None:
    """For comparing with the mockup's shots/ (same backgrounds, same frames)."""
    save(background_strip("dark"), "states-dark", out)
    save(background_strip("light"), "states-light", out)
    save(background_strip("busy"), "states-busy", out)
    for st in B.STATES:
        save(single(st, 3, size=(440.0, 440.0), bg=DARK), f"{st}-3x", out)
    save(single("asking", 3, size=(440.0, 440.0), bg=WHITE), "asking-light", out)
    save(single("asking", 3, size=(440.0, 440.0), bg=None, backdrop=busy_wallpaper),
         "asking-busy", out)
    save(single("asking", 2, row=held_row(FLEET3), hover="c", size=(560.0, 440.0), bg=DARK),
         "hover", out)
    save(single("asking", 3, row=held_row(FLEET5_ALL), size=(440.0, 440.0), bg=DARK),
         "markers", out)
    noask = [(k, f, "confused" if s == "asking" else s) for k, f, s in FLEET5_ALL]
    save(single("confused", 3, row=held_row(noask), size=(440.0, 440.0), bg=DARK),
         "markers-noask", out)
    save(sequence_strip(), "asking-sequence", out)


if __name__ == "__main__":
    main()

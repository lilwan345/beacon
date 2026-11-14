"""The Doorway scene's shots, for tools/render_shots.py --scene doorway.

Offscreen and deterministic: every frame comes from scene_doorway's own
Sim (the real Lens plus a DoorRow on a made-up clock) and render_doorway,
so what you see is exactly what the app draws.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QRectF, QSize
from PySide6.QtGui import QImage, QPainter, QColor

import beacon as B
import scene_doorway as D
import render_shots as RS

TERM = QColor(30, 30, 30)            # the mockup's terminal (#1e1e1e)
DESK_DARK = QColor(42, 44, 49)
WHITE = QColor(255, 255, 255)
PAGE = QColor(0, 0, 0)
MUTED = QColor(140, 140, 146)

CAPTIONS = {
    "working": "a bright line; shadows drift",
    "asking": "the door opens toward you",
    "idle": "a dim line, still",
    "done": "left a crack open",
    "confused": "the door falls ajar",
    "resting": "no session open",
}


# ------------------------------------------------------------------ drawing
def draw_slab(p: QPainter, row: D.DoorRow, right: float, top: float, zoom: float,
              hover: str = None, mirrored: bool = False, left: float = None) -> None:
    """Draw the window so the slab's screen edge sits at x = `right` (or,
    mirrored, at x = `left`), with the window top at `top`, zoomed."""
    p.save()
    if mirrored:
        p.translate(left, top)
    else:
        p.translate(right - D.WIN_W * zoom, top)
    p.scale(zoom, zoom)
    D.render_doorway(p, row, hover, mirrored)
    p.restore()


def draw_label(p: QPainter, row: D.DoorRow, key: str, right: float, top: float,
               zoom: float, xmin: float, xmax: float, mirrored: bool = False,
               left: float = None) -> None:
    """The hover label above the slab, centred on the door (SPEC §8)."""
    d = row.door(key)
    word = B.STATE_WORD[d.state]
    width = B.label_width(d.folder, word)
    x = (left + (D.WIN_W - d.x) * zoom) if mirrored else (right - (D.WIN_W - d.x) * zoom)
    x0 = max(xmin, min(x - width / 2, xmax - width))
    B.render_label(p, x0, top - D.LABEL_GAP - B.LABEL_H / 2, d.folder, word)


def slab_tile(row: D.DoorRow, zoom: float, bg=None, hover=None):
    """A function dpr -> image of just the slab (the window's empty part
    cropped away), for save()."""
    import math
    w, h = math.ceil(row.sw) * zoom, D.SH * zoom
    return RS.painted(w, h, bg, lambda p: draw_slab(p, row, w, 0, zoom, hover))


def text(p, rect, s, px, colour, bold=False, align=Qt.AlignHCenter | Qt.AlignVCenter):
    from PySide6.QtGui import QFont
    f = QFont()
    f.setFamilies([".AppleSystemUIFont", "Helvetica Neue", "Helvetica"])
    f.setPixelSize(round(px))
    f.setWeight(QFont.DemiBold if bold else QFont.Normal)
    p.setFont(f)
    p.setPen(colour)
    p.drawText(rect, align, s)


# ------------------------------------------------------------- the assets
def states_grid(bg=RS.CARD):
    tile_w, tile_h, zoom = 172.0, 300.0, 2.2
    rows = {st: D.held_row(st, 1) for st in B.STATES}

    def paint(p):
        for i, st in enumerate(B.STATES):
            x = i * tile_w
            w = rows[st].sw * zoom
            draw_slab(p, rows[st], x + (tile_w + w) / 2, 14, zoom)
            text(p, QRectF(x, 14 + D.SH * zoom + 10, tile_w, 20), st.capitalize(), 14,
                 QColor(238, 240, 245), bold=True)
            text(p, QRectF(x, 14 + D.SH * zoom + 30, tile_w, 18), CAPTIONS[st], 11,
                 QColor(140, 144, 152))
    return RS.painted(tile_w * 6, tile_h, bg, paint)


def single(row: D.DoorRow, zoom: float, size, bg=RS.CARD, hover=None, backdrop=None,
           mirrored=False):
    """The slab flush right (or left) in a pane, vertically centred, with
    the hover label above it when `hover` is given."""
    w, h = size

    def paint(p):
        if backdrop:
            backdrop(p, QRectF(0, 0, w, h))
        top = (h - D.SH * zoom) / 2 + (18 if hover else 0)
        draw_slab(p, row, w, top, zoom, hover, mirrored, left=0)
        if hover:
            draw_label(p, row, hover, w, top, zoom, 6, w - 6, mirrored, left=0)
    return RS.painted(w, h, bg, paint)


def assets(folder: Path) -> None:
    for st in B.STATES:
        RS.save(slab_tile(D.held_row(st, 1), 1), f"state-{st}", folder)
    RS.save(states_grid(), "states", folder)
    RS.save(single(D.held_row("asking", 1), 3, (300.0, 380.0)), "asking", folder)
    RS.save(single(D.held_row("asking", 3), 2.4, (420.0, 330.0), hover="c"), "fleet", folder)


# ------------------------------------------------------- compare (shots/)
# The mockup's desk content, so the real-size frames are judged next to
# busy content (rule 4), not only over flat colour.
TERMINAL = [("~/projects/ledger \u276f claude", (222, 224, 230)),
            ("  Reading src/reconcile.py", (140, 142, 148)),
            ("  Reading tests/test_reconcile.py", (140, 142, 148)),
            ("  Updating the matcher so refunds pair with their original charge.", (222, 224, 230)),
            ("  \u2713 Edited src/reconcile.py  (+18 \u22126)", (120, 200, 130)),
            ("  Running pytest -q", (140, 142, 148)),
            ("  42 passed in 1.84s", (120, 200, 130)),
            ("  Next I want to run the migration against the staging copy.", (222, 224, 230)),
            ("  Bash(python manage.py migrate --database staging)", (140, 142, 148)),
            ("  Allow this command?  1 Yes   2 Yes, always   3 No", (222, 224, 230)),
            ("  refund matching: 214 pairs, 3 unmatched (all under $2)", (140, 142, 148)),
            ("  staging copy restored from 09:12 snapshot", (140, 142, 148)),
            ("  migration 0042_refund_link touches 2 tables", (140, 142, 148))]
DOCUMENT = ["Net revenue grew 6.2% quarter over quarter. Most of the lift came from repeat",
            "buyers in the home category, while average order value stayed flat.",
            "",
            "Refund timing moved about $41k from September into October. Once refunds are",
            "matched to their original charge, the September dip disappears and the trend",
            "reads as a steady climb.",
            "",
            "Two things are still open. First, the marketplace fee change landed mid-quarter, so",
            "July is not directly comparable. Second, the staging ledger has not been reconciled",
            "against the bank file yet.",
            "",
            "The table below splits the change into volume, price and mix. Volume explains",
            "roughly two thirds of the movement; mix explains most of the rest."]


def _mono(p: QPainter, px: float) -> None:
    from PySide6.QtGui import QFont
    f = QFont()
    f.setFamilies(["Menlo", "SF Mono", "Monaco", "Courier"])
    f.setPixelSize(round(px))
    p.setFont(f)


def desk_content(p: QPainter, win: QRectF, bg: str) -> None:
    """Terminal output or a document inside the desk pane's window."""
    if bg == "dark":
        _mono(p, 12)
        for i, (line, col) in enumerate(TERMINAL):
            p.setPen(QColor(*col))
            p.drawText(QRectF(win.x() + 15, win.y() + 12 + i * 19.2, 700, 18),
                       Qt.AlignLeft | Qt.AlignVCenter, line)
    else:
        text(p, QRectF(win.x() + 64, win.y() + 36, 600, 30), "Q3 revenue bridge", 23,
             QColor(30, 30, 32), bold=True, align=Qt.AlignLeft | Qt.AlignVCenter)
        for i, line in enumerate(DOCUMENT):
            text(p, QRectF(win.x() + 64, win.y() + 78 + i * 22, 620, 20), line, 13.5,
                 QColor(40, 40, 44), align=Qt.AlignLeft | Qt.AlignVCenter)


def menubar_labels(p: QPainter, x: float, y: float, w: float, bg: str) -> None:
    col = QColor(235, 235, 240) if bg != "light" else QColor(30, 30, 32)
    app = {"dark": "Terminal", "light": "Pages", "busy": "Finder"}[bg]
    cx = x + 12
    for i, item in enumerate((app, "Shell", "Edit", "View")):
        width = 58 if i == 0 else 44
        text(p, QRectF(cx, y, width, 24), item, 13, col, bold=i == 0,
             align=Qt.AlignLeft | Qt.AlignVCenter)
        cx += width + (10 if i == 0 else 0)
    text(p, QRectF(x + w - 120, y, 108, 24), "Fri 9:41", 13, col,
         align=Qt.AlignRight | Qt.AlignVCenter)


def desk_pane(p: QPainter, x: float, y: float, row: D.DoorRow, bg: str, mirrored=False,
              hover=None) -> None:
    """The mockup's left pane: a 712 x 520 crop of a screen's edge with the
    window at real size, 330 pt below the crop's top."""
    w, h = 712.0, 520.0
    p.save()
    p.setClipRect(QRectF(x, y, w, h))
    if bg == "busy":
        RS.busy_wallpaper(p, QRectF(x, y, w, h))
    else:
        p.fillRect(QRectF(x, y, w, h), DESK_DARK if bg == "dark" else QColor(217, 221, 227))
        win = QRectF(x + (-40 if mirrored else 28), y + 44, w - 28 + 40, h)
        p.fillRect(win, TERM if bg == "dark" else WHITE)
        bar = QColor(43, 43, 43) if bg == "dark" else QColor(242, 242, 242)
        p.fillRect(QRectF(win.x(), win.y(), win.width(), 28), bar)
        for i, col in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(*col))
            p.drawEllipse(QRectF(win.x() + 12 + i * 20, win.y() + 8, 12, 12))
        desk_content(p, QRectF(win.x(), win.y() + 28, win.width(), win.height() - 28), bg)
    menubar = {"dark": QColor(30, 30, 32), "light": QColor(246, 246, 246),
               "busy": QColor(255, 255, 255, 70)}[bg]
    p.fillRect(QRectF(x, y, w, 24), menubar)
    menubar_labels(p, x, y, w, bg)
    draw_slab(p, row, x + w, y + 330, 1, hover, mirrored, left=x)
    if hover:
        draw_label(p, row, hover, x + w, y + 330, 1, x + 6, x + w - 6, mirrored, left=x)
    p.restore()


def zoom_pane(p: QPainter, x: float, y: float, row: D.DoorRow, bg: str, zk: float = 3.0,
              mirrored=False, hover=None) -> None:
    w, h = 440.0, 520.0
    p.save()
    p.setClipRect(QRectF(x, y, w, h))
    if bg == "busy":
        RS.busy_wallpaper(p, QRectF(x, y, w, h))
    else:
        p.fillRect(QRectF(x, y, w, h), TERM if bg == "dark" else WHITE)
    draw_slab(p, row, x + w, y + (h - D.SH * zk) / 2, zk, hover, mirrored, left=x)
    p.restore()


def shot(row: D.DoorRow, bg="dark", mirrored=False, hover=None, cap_l=None, cap_z=None):
    """The mockup's 1200 x 590 shot layout: real size on the left, 3x right."""
    import math
    zk = min(3.0, 420 / max(row.sw, 1))

    def paint(p):
        desk_pane(p, 24, 24, row, bg, mirrored, hover)
        zoom_pane(p, 752, 24, row, bg, zk, mirrored, hover)
        edge = "left" if mirrored else "right"
        text(p, QRectF(24, 552, 712, 16), cap_l or f"Actual size, {edge} edge (Qt render)", 12,
             MUTED, align=Qt.AlignLeft | Qt.AlignVCenter)
        text(p, QRectF(752, 552, 440, 16), cap_z or f"Same frame at {zk:g}x (Qt render)", 12,
             MUTED, align=Qt.AlignLeft | Qt.AlignVCenter)
    return RS.painted(1200.0, 590.0, PAGE, paint)


def blurred(img: QImage, radius_px: float) -> QImage:
    """A cheap stand-in for a Gaussian blur: scale down smoothly and back up."""
    f = max(1.0, radius_px * 1.6)
    small = img.scaled(QSize(max(1, round(img.width() / f)), max(1, round(img.height() / f))),
                       Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return small.scaled(img.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


def overview():
    """All six states at 2.2x, then real size (1 and 3 sessions over a dark
    terminal, 3 over white) and blurred (the corner of the eye)."""
    one = {st: D.held_row(st, 1) for st in B.STATES}
    three = {st: D.held_row(st, 3) for st in B.STATES}

    def make(dpr):
        img = RS.canvas(1200.0, 1000.0, dpr, TERM)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        x = 40.0
        for st in B.STATES:
            row = one[st]
            draw_slab(p, row, x + row.sw * 2.2, 28, 2.2)
            text(p, QRectF(x, 28 + D.SH * 2.2 + 4, row.sw * 2.2, 18), st.capitalize(), 12,
                 QColor(220, 222, 228))
            x += 151
        caps = [(303, "Actual size, one session, over a dark terminal", one, TERM, 320),
                (447, "Actual size, three sessions, over a dark terminal", three, TERM, 464),
                (592, "Actual size, three sessions, over a white document", three, WHITE, 620)]
        for cy, cap, rows, bg, top in caps:
            text(p, QRectF(40, cy - 8, 800, 16), cap, 12, MUTED, align=Qt.AlignLeft | Qt.AlignVCenter)
            x = 40.0
            for st in B.STATES:
                row = rows[st]
                if bg == WHITE:
                    p.fillRect(QRectF(x - 14, top - 10, row.sw + 28, D.SH + 20), WHITE)
                draw_slab(p, row, x + row.sw, top, 1)
                x += max(row.sw, 56) + 14 if rows is three else 70
        text(p, QRectF(40, 749, 800, 16), "Actual size, one and three sessions, blurred "
             "(scaled down and up, standing in for the corner of the eye)", 12, MUTED,
             align=Qt.AlignLeft | Qt.AlignVCenter)
        for top, rows in ((775, one), (880, three)):
            strip = RS.canvas(1200.0, 110.0, dpr, TERM)
            q = QPainter(strip)
            q.setRenderHint(QPainter.Antialiasing, True)
            x = 40.0
            for st in B.STATES:
                row = rows[st]
                draw_slab(q, row, x + row.sw, 3, 1)
                x += max(row.sw, 56) + 14 if rows is three else 70
            q.end()
            soft = blurred(strip, 2.2 * dpr)
            soft.setDevicePixelRatio(dpr)
            p.drawImage(QRectF(0, top, 1200, 110), soft)
        p.end()
        return img
    return make


def sequence(times=(0.5, 1.0, 1.08, 1.16, 1.24, 1.32, 1.42, 1.55, 1.75, 2.1, 2.6, 4.0)):
    """(t, theta, row snapshot) of the asking entrance from working with
    three sessions; t is from the first poll that reads asking."""
    import copy
    s = D.Sim(D.demo_fleet("working", 3))
    s.run(1.5)
    s.set(D.demo_fleet("asking", 3))
    t0 = s.now
    out = []
    for t in times:
        s.run(t - (s.now - t0))
        out.append((t, s.row.door("c").theta, copy.deepcopy(s.row)))
    bell = s.bells[0][1] - t0 if s.bells else float("nan")
    return out, bell


def sequence_shot():
    """The mockup's asking-sequence.png layout: 2x tiles in a 4 x 3 grid, then
    the same frames at real size."""
    frames, bell = sequence()

    def paint(p):
        k = 2.0
        for i, (t, theta, row) in enumerate(frames):
            x, y = 40 + (i % 4) * 252, 28 + (i // 4) * 253
            draw_slab(p, row, x + row.sw * k, y, k)
            text(p, QRectF(x, y + D.SH * k + 6, row.sw * k, 16), f"+{t:.2f} s {theta:.0f}°", 12,
                 QColor(200, 202, 208))
        text(p, QRectF(40, 779, 1150, 16), f"Actual size: the same frames. Bell (the beam first "
             f"faces you, the door first reaches 70°): +{bell:.2f} s. Times are from the first "
             "asking poll; asking arms for 1.0 s.", 12, MUTED, align=Qt.AlignLeft | Qt.AlignVCenter)
        for i, (t, theta, row) in enumerate(frames):
            draw_slab(p, row, 40 + (i % 9) * 122 + row.sw, 805 + (i // 9) * 114, 1)
    return RS.painted(1200.0, 1080.0, TERM, paint)


def hero_card(p: QPainter, rect: QRectF) -> None:
    """The mockup's hero framing: a rounded terminal-coloured card."""
    p.setPen(Qt.NoPen)
    p.setBrush(TERM)
    p.drawRoundedRect(rect, 12, 12)


def compare_shots(out: Path) -> None:
    """The mockup's shots/, rendered by Qt (same names, same layout)."""
    for st in B.STATES:
        RS.save(shot(D.held_row(st, 1)), st, out)
    ask = D.held_row("asking", 1)
    RS.save(shot(ask, "light"), "asking-light", out)
    RS.save(shot(ask, "busy"), "asking-busy", out)
    RS.save(shot(D.held_row("asking", 3)), "sessions-3", out)
    RS.save(shot(D.held_row("asking", 5)), "sessions-5", out)
    RS.save(shot(D.held_row("asking", 3), hover="c"), "hover", out)
    RS.save(shot(D.held_row("asking", 3), "light", mirrored=True), "edge-left", out)
    RS.save(single(ask, 3, (440.0, 520.0), bg=PAGE, backdrop=hero_card), "asking-hero", out)
    RS.save(overview(), "overview", out)
    RS.save(sequence_shot(), "asking-sequence", out)

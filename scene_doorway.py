"""Doorway: Beacon's second scene.

A matte black slab of wall set flush into a screen edge, with one plain door
per Claude Code session. You read it like a quiet house at night, by the
light under each door:

    working   a bright cool line under the shut door and a wide pool on the
              floor lip; two soft shadows drift across them (someone moving)
    asking    the door swings out toward you and the doorway fills with amber
              light; a fan of light runs out over the floor lip. Then it is
              still, apart from seven faint dust motes
    idle      the same line, dimmer, and a small pool. Completely still
    done      the line flashes once; the door is left a crack open, with a
              cool strip of light on the latch side
    confused  the line flickers out and the door drops inward, ajar
    resting   no session open: one door, no light, the wall dims

The build specification (every number below) is SPEC.md in the design folder
beacon-redesign/free/final/. The state logic is Beacon's own Lens, unchanged:
DoorRow reads Lens.fleet, Lens.shown and the lens's beam (Lens.A), and every
click goes through Lens.click_session.

`render_doorway(painter, row, hover_key, mirrored)` is a pure function of a
DoorRow, so tools and tests draw it offscreen; `held_row()` builds a DoorRow
that shows a state's representative frame.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from math import sin, cos, exp, sqrt, floor, ceil, pi, radians
from typing import Optional

from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, QRect
from PySide6.QtGui import (
    QPainter, QColor, QLinearGradient, QRadialGradient, QImage, QPolygonF,
    QPainterPath, QPen, QRegion, QPixmap, QGuiApplication, QTransform,
)

import beacon as B

# ------------------------------------------------------------------ geometry
WIN_W, SH = 160.0, 104.0      # the window = the widest slab (five doors) x the slab height
LIP = 6.0                     # floor lip
FY = SH - LIP                 # the floor line, y = 98
EYE_DY, DIST = 30.0, 120.0    # the one shared eye: 30 pt above the floor, 120 pt in front
GAP = 0.7                     # reveal gap around the leaf (top and latch side)
UNDER = 1.6                   # the gap under the door: the line of light
THICK = 1.6                   # leaf thickness
HINGE_INSET = 0.3             # the hinge axis sits this far inside the hinge jamb
OPEN_DEG, OVER_DEG = 70.0, 10.0   # asking: the leaf's swing and its overshoot range
U_MIN, U_MAX = 0.9, 2.0       # clamp of the beam's turn that maps onto the swing (rad)
AJAR_DEG, SAG_DEG = 36.0, 1.1 # confused: the leaf drops inward and sags
CRACK_DEG, CRACK_W = 3.0, 1.1 # done: out a crack; extra width of the latch-side light
PRESS_DEG = 1.2               # a press pushes the leaf in this much
ZS = 22.0                     # depth of the (abstract) light source behind a doorway
HEAL_S = 1.0                  # the pale trace under a door after asking ends
SINK_DELAY = 0.35             # a leaving door puts its light out for this long, then sinks
RISE_DELAY = 0.25             # a new door waits this long (the slab widens), then rises
MOTE_A = 0.15                 # peak alpha of a dust mote (the settled shimmer)
MOTE_R = 1.2                  # a mote is a soft dot this wide (pt), so a sub-pixel
                              # drift never flips a device pixel by its full contrast
LATCH0, LATCH1 = 0.12, 0.30   # the leaf stays latched for LATCH0 s of A.t_ask (light first)
NEAR = 8.0                    # pointer this close to the slab freezes the layout
WALL_REST = 0.55              # wall brightness while resting
MAX_DOORS = 5
DEFAULT_BOTTOM = 86           # default: window bottom this far above the usable bottom
LABEL_GAP = 8.0               # hover label: this far above (or below) the window
FORCED = "~forced"            # the one door Tour and Force state show
REST = "~rest"                # a resting door made when no door exists

# door count -> (door width, gap between doors, door height, side margin)
LAYOUT = {1: (22.0, 0.0, 82.0, 17.0),
          2: (20.0, 14.0, 80.0, 16.0),
          3: (18.0, 13.0, 78.0, 16.0),
          4: (17.0, 12.0, 74.0, 16.0),
          5: (16.0, 12.0, 70.0, 16.0)}


def slab_w(n: int) -> float:
    w, gap, _, m = LAYOUT[n]
    return n * w + (n - 1) * gap + 2 * m


# -------------------------------------------------------------------- colour
AMBER = B.AMBER               # the one accent, asking only (the fan's outer stop)
HOT = (255, 224, 184)         # the hottest amber: threshold, arris catch, leaf-edge catch
DOORWAY = ((0.0, (240, 132, 44)), (0.42, (255, 158, 66)), (0.78, (255, 186, 110)),
           (0.95, (255, 212, 160)), (1.0, HOT))
JAMB = (206, 96, 24)          # jamb depth over the lit doorway
COOL = (226, 234, 250)        # the line under a door, the pool, the bounce, done's crack
WALL_T, WALL_B = (23, 23, 25), (16, 16, 18)
LIP_T, LIP_B = (34, 34, 37), (21, 21, 23)
ROOM = (5, 5, 6)              # the dark room behind an opening
KNUCKLE = (6, 6, 7)
LEAF_OUT = ((0.0, (7, 7, 8)), (0.55, (20, 20, 22)), (1.0, (36, 36, 39)))
LEAF_EDGE = (34, 34, 37)
CONF_BAND, CONF_ARRIS = (150, 153, 160), (196, 199, 206)
MOTE = (255, 248, 236)
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)

# per-state targets of one door
LOOK = {"working": dict(line=1.0, spill=1.0, shadow=1.0, crack=0.0),
        "asking": dict(line=1.0, spill=0.0, shadow=0.0, crack=0.0),
        "idle": dict(line=0.55, spill=0.22, shadow=0.0, crack=0.0),
        "done": dict(line=1.0, spill=1.2, shadow=0.0, crack=1.0),
        "confused": dict(line=0.0, spill=0.0, shadow=0.0, crack=0.0),
        "resting": dict(line=0.0, spill=0.0, shadow=0.0, crack=0.0)}

SUBSTEP = B.SUBSTEP
_col = B._col
_clamp = B._clamp
_mix = B._mix
_grey = B._grey


def smooth(a: float, b: float, x: float) -> float:
    t = _clamp((x - a) / (b - a))
    return t * t * (3 - 2 * t)


def _mul(c, m: float) -> tuple:
    return (c[0] * m, c[1] * m, c[2] * m)


def hash1(i: float) -> float:
    x = sin(127.1 * i + 311.7) * 43758.5453
    return x - floor(x)


def vnoise(t: float) -> float:
    """1D value noise: smooth and never repeating."""
    i = floor(t)
    f = t - i
    u = f * f * (3 - 2 * f)
    return hash1(i) + (hash1(i + 1) - hash1(i)) * u


def mulberry32(seed: int):
    """The mockup's generator, bit for bit, so motes and grain land alike."""
    state = [seed & 0xFFFFFFFF]

    def nxt() -> float:
        a = state[0] = (state[0] + 0x6D2B79F5) & 0xFFFFFFFF
        t = ((a ^ (a >> 15)) * (1 | a)) & 0xFFFFFFFF
        t = ((t + (((t ^ (t >> 7)) * (61 | t)) & 0xFFFFFFFF)) & 0xFFFFFFFF) ^ t
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296
    return nxt


def _motes(seed: int) -> list:
    """(u, v, f, p1, p2, p3) for the seven motes of a door, drawn once."""
    r = mulberry32(11 + seed)
    out = []
    for _ in range(7):
        u, v, f = r(), r(), 0.6 + 0.8 * r()
        out.append((u, v, f, r() * 6.28, r() * 6.28, r() * 6.28))
    return out


def _ease(x: float, target: float, rate: float, dt: float, eps: float = 2e-3) -> float:
    """Ease toward target at `rate` per second; lands exactly once close, so a
    settled look is bit-identical from frame to frame."""
    x += (target - x) * (1 - exp(-rate * dt))
    return target if abs(x - target) < eps else x


def _spring(x: float, v: float, target: float, k: float, zeta: float, dt: float,
            eps: float = 2e-3) -> tuple:
    x, v = B.spring_step(x, v, target, k, zeta, dt)
    if abs(x - target) < eps and abs(v) < eps * 10:
        return target, 0.0
    return x, v


# ---------------------------------------------------------------------- doors
class Door:
    """One session's door: the springs and eases that draw it. DoorRow
    decides its state; render_doorway only reads it."""

    def __init__(self, key: str, folder: str, state: str, seed: int):
        L = LOOK[state]
        self.id, self.folder, self.state, self.seed = key, folder, state, seed
        self.rec: dict = {}
        self.x = self.x_t = WIN_W - 28
        self.x_v = 0.0
        self.w = self.w_t = 22.0
        self.dh = self.dh_t = 82.0
        self.live = True
        self.rise, self.rise_v = 0.0, 0.0
        self.rise_delay, self.sink_delay = RISE_DELAY, 0.0
        self.rest = False             # the resting door (no session behind it)
        self.line, self.spill, self.shadow = L["line"], L["spill"], L["shadow"]
        self.warm, self.heal, self.flash, self.dim = 0.0, 0.0, 0.0, 1.0
        self.theta, self.theta_v = 0.0, 0.0
        self.crack, self.crack_v = L["crack"], 0.0
        self.ajar, self.ajar_v = (1.0 if state == "confused" else 0.0), 0.0
        self.press, self.press_v, self.pressed = 0.0, 0.0, False
        self.hinge = self.hinge_t = 1
        self.t_in = 99.0              # seconds in the current state
        self.T = seed * 31.7          # shadow clock: runs only while working
        self.M = 0.0                  # mote clock: runs only while asking
        self.motes = _motes(seed)
        self.mote_clip = None         # (key, path): the motes' clip over a cached door

    def __getstate__(self) -> dict:
        # copies (tools snapshot rows) leave the cached clip path behind
        st = self.__dict__.copy()
        st["mote_clip"] = None
        return st

    @property
    def inert(self) -> bool:
        """The resting door and the forced door take no hover and no click."""
        return self.rest or self.id == FORCED

    def leave(self) -> None:
        if self.live:
            self.live, self.sink_delay = False, SINK_DELAY
            self.set_state("resting")

    def set_state(self, s: str) -> None:
        if s == self.state:
            return
        prev, self.state, self.t_in = self.state, s, 0.0
        if s == "done":
            self.flash = 1.0
        if prev == "asking":
            self.heal = 1.0

    def snap_look(self) -> None:
        L = LOOK[self.state]
        self.line, self.spill, self.shadow = L["line"], L["spill"], L["shadow"]
        self.crack, self.crack_v = L["crack"], 0.0
        self.ajar, self.ajar_v = (1.0 if self.state == "confused" else 0.0), 0.0
        asking = self.state == "asking"
        self.warm = 1.0 if asking else 0.0
        self.theta, self.theta_v = (OPEN_DEG if asking else 0.0), 0.0
        self.flash = self.heal = 0.0
        self.t_in = 99.0

    # ----- targets
    def theta_target(self) -> float:
        return OPEN_DEG if self.state == "asking" else 0.0

    def ajar_target(self) -> float:
        if self.state != "confused":
            return 0.0
        return 0.45 if self.t_in < 0.3 else 1.0

    def warm_target(self) -> float:
        return 1.0 if self.state == "asking" else 0.0

    def step(self, dt: float, row: "DoorRow", A: "B.Anim") -> None:
        self.t_in += dt
        st = self.state
        L = LOOK[st]
        asking = st == "asking"
        self.line = _ease(self.line, L["line"], 6 if st == "confused" else 4, dt)
        self.spill = _ease(self.spill, L["spill"], 3, dt)
        self.shadow = _ease(self.shadow, L["shadow"], 1.5, dt, 0.01)   # < 1 level of shadow left
        self.warm = _ease(self.warm, 1.0 if asking else 0.0, 9 if asking else 3, dt)
        self.dim = _ease(self.dim, 0.38 if row.asking_any and not asking else 1.0, 3, dt)
        self.flash *= exp(-2.2 * dt)
        if self.flash < 2e-3:
            self.flash = 0.0
        self.heal = max(0.0, self.heal - dt / HEAL_S)
        self.T += dt * self.shadow
        if asking:
            self.M += dt
        # the leaf. The door that made the entrance follows the lens's own beam:
        # 70 degrees exactly when the beam first faces you (the bell), then the
        # beam's overshoot and settle.
        if asking and row.entrance_key == self.id and not A.quiet and A.target is not None:
            u = A.target - A.phi
            if A.caught and abs(u) < 1e-3 and abs(A.phi_v) < 1e-3:
                th = OPEN_DEG                 # the beam has settled (Lens.is_settled)
            else:
                U = row.entrance_u
                x = min(1.0, u / U)
                th = (OPEN_DEG * (1 - x) ** 2 if u >= 0
                      else OPEN_DEG + OVER_DEG * math.tanh(-u * 2 * OPEN_DEG / (U * OVER_DEG)))
            th *= smooth(LATCH0, LATCH1, A.t_ask)
            self.theta_v = (th - self.theta) / dt if dt > 0 else 0.0
            self.theta = th
        elif asking:                          # a quiet entrance, or a second asking door
            latched = row.entrance_key == self.id and A.t_ask < LATCH0
            self.theta, self.theta_v = _spring(self.theta, self.theta_v,
                                               0.0 if latched else OPEN_DEG, 144, 1.0, dt, 0.02)
        else:                                 # closes after asking
            self.theta, self.theta_v = _spring(self.theta, self.theta_v, 0.0, 90, 0.95, dt, 0.02)
        self.crack, self.crack_v = _spring(self.crack, self.crack_v, L["crack"], 220,
                                           0.42 if st == "done" else 0.9, dt)
        self.ajar, self.ajar_v = _spring(self.ajar, self.ajar_v, self.ajar_target(), 170,
                                         0.5 if st == "confused" else 0.95, dt)
        self.press, self.press_v = _spring(self.press, self.press_v,
                                           1.0 if self.pressed else 0.0, 400, 0.7, dt)
        # a new door rises out of the floor lip, a gone one sinks into it
        if not self.live and self.sink_delay > 0:
            self.sink_delay -= dt
        if self.rise_delay > 0:
            self.rise_delay -= dt
        else:
            up = self.live or self.sink_delay > 0
            self.rise, self.rise_v = _spring(self.rise, self.rise_v, 1.0 if up else 0.0,
                                             90, 1.0, dt, 1e-3)
        if not row.frozen:                    # the layout holds under the pointer
            self.x, self.x_v = _spring(self.x, self.x_v, self.x_t, 60, 0.9, dt)
            self.w = _ease(self.w, self.w_t, 6, dt)
            self.dh = _ease(self.dh, self.dh_t, 6, dt)
        # the hinge may only change sides while the door is fully shut
        if abs(self.theta) + abs(self.crack) + abs(self.ajar) < 0.01:
            self.hinge = self.hinge_t

    def settled(self, row: "DoorRow") -> bool:
        """True when nothing on this door moves (motes aside)."""
        L = LOOK[self.state]
        if (self.rise_delay > 0 or self.sink_delay > 0 or self.rise not in (0.0, 1.0)
                or self.rise_v or self.x != self.x_t or self.x_v or self.w != self.w_t
                or self.dh != self.dh_t or self.hinge != self.hinge_t):
            return False
        if (self.line != L["line"] or self.spill != L["spill"] or self.shadow != L["shadow"]
                or self.warm != self.warm_target() or self.flash or self.heal
                or self.dim != (0.38 if row.asking_any and self.state != "asking" else 1.0)):
            return False
        if (self.theta != self.theta_target() or self.theta_v or self.crack != L["crack"]
                or self.crack_v or self.ajar != self.ajar_target() or self.ajar_v
                or self.press != (1.0 if self.pressed else 0.0) or self.press_v):
            return False
        if self.state == "confused" and self.t_in < 0.55:
            return False                      # the flicker
        if self.state == "asking" and self.t_in < 2.2:
            return False                      # the motes are still fading in
        return True


def door_sessions(fleet: list, current=()) -> list:
    """The sessions that get a door, in session-key order: marker_sessions'
    rule with a minimum of one (one door per session, at most five)."""
    if not fleet:
        return []
    win = B.winning_asking(fleet)

    def rank(r):
        if r is win:
            return 0
        if r["effective_state"] == "asking":
            return 1
        return 2 if r["_key"] in current else 3
    chosen = sorted(fleet, key=lambda r: (rank(r), r["_key"]))[:MAX_DOORS]
    return sorted(chosen, key=lambda r: r["_key"])


class DoorRow:
    """The doors on the slab and the slab itself, with no window attached.
    sync(lens) after every poll; step(dt, lens) after every Lens.tick."""

    def __init__(self):
        self.doors: list = []
        self.sw = self.sw_t = slab_w(1)
        self.sw_v = 0.0
        self.mask_w = self.sw_t       # the click mask's width (widens at once, narrows on settle)
        self.wl = WALL_REST           # wall brightness
        self.wl_t = WALL_REST
        self.frozen = False           # pointer near the slab: hold the layout
        self.shown = "resting"        # Lens.shown at the last sync
        self.entrance_key: Optional[str] = None
        self.entrance_u = U_MAX
        self.asking_any = False
        self.seed_n = 1

    @property
    def ex(self) -> float:
        """The eye's x: the slab's centre (follows the sprung width)."""
        return WIN_W - self.sw / 2

    def door(self, key: str) -> Optional[Door]:
        return next((d for d in self.doors if d.id == key), None)

    def live_doors(self) -> list:
        return sorted((d for d in self.doors if d.live), key=lambda d: d.x)

    # ----- polls
    def sync(self, lens: "B.Lens", forced: Optional[str] = None, snap: bool = False) -> bool:
        """Take the latest poll from the lens. Returns True if a door was
        added, removed or changed state."""
        before = [(d.id, d.state, d.live, d.rest) for d in self.doors]
        shown = lens.shown
        if shown == "asking" and self.shown != "asking":
            # the entrance: which door makes it, and how far the beam will turn
            if forced is not None:
                self.entrance_key = FORCED
            else:
                win = B.winning_asking(lens.fleet)
                self.entrance_key = win["_key"] if win else None
            A = lens.A
            target = A.target
            if target is None:                # what step_anim will choose on its next step
                target = math.ceil((A.phi + 0.9) / (2 * pi)) * 2 * pi
            self.entrance_u = _clamp(target - A.phi, U_MIN, U_MAX)
        self.shown = shown
        if forced is not None:
            sessions = [{"_key": FORCED, "project": "", "effective_state": forced}]
        else:
            sessions = self._sessions(lens)
        if not sessions:
            self._rest()
        else:
            rest = next((d for d in self.doors if d.live and d.rest), None)
            for rec in sessions:
                key = rec["_key"]
                st = rec.get("effective_state", "idle")
                d = next((q for q in self.doors if q.id == key and q.live), None)
                if st == "asking" and shown != "asking":
                    # nothing changes on the slab before the lens commits
                    st = d.state if d is not None and d.state != "asking" else "working"
                if d is None and rest is not None:
                    d, rest = rest, None      # the first session takes over the resting door
                    d.id, d.rest = key, False
                if d is None:
                    d = Door(key, "", st, self.seed_n * 3 + 1)
                    self.seed_n += 1
                    self.doors.append(d)
                d.folder = rec.get("project") or "session"
                d.rec, d.live, d.rest = rec, True, False
                d.set_state(st)
            keys = {r["_key"] for r in sessions}
            for d in self.doors:
                if d.id not in keys:
                    d.leave()
        self.wl_t = WALL_REST if shown == "resting" else 1.0
        self.layout()
        if snap:
            self.doors = [d for d in self.doors if d.live]
            for d in self.doors:
                d.rise, d.rise_v, d.rise_delay, d.sink_delay = 1.0, 0.0, 0.0, 0.0
                d.x, d.x_v, d.w, d.dh, d.hinge = d.x_t, 0.0, d.w_t, d.dh_t, d.hinge_t
                d.snap_look()
            self.layout()
            self.sw, self.sw_v, self.mask_w = self.sw_t, 0.0, self.sw_t
            self.wl = self.wl_t
            self.asking_any = any(d.state == "asking" for d in self.doors)
            for d in self.doors:
                d.dim = 0.38 if self.asking_any and d.state != "asking" else 1.0
        return before != [(d.id, d.state, d.live, d.rest) for d in self.doors]

    def _sessions(self, lens: "B.Lens") -> list:
        """The sessions that get a door. With two or more sessions they are
        exactly the lens's live markers, so a door click (resolved through
        Lens.click_session and the lens's markers) always finds its session,
        even with more than five sessions or right after a scene switch."""
        marks = lens.row.marks
        keys = {k for k, m in marks.items() if m.live}
        if keys:
            return [r for r in lens.fleet if r["_key"] in keys]
        return door_sessions(lens.fleet, [d.id for d in self.doors if d.live])

    def _rest(self) -> None:
        """No session: one door stays (the live one nearest the slab centre)
        and takes the resting look; the others go dark and sink."""
        keep = next((d for d in self.doors if d.live and d.rest), None)
        if keep is None:
            eye = WIN_W - self.sw_t / 2
            cands = sorted((d for d in self.doors if d.live), key=lambda d: abs(d.x_t - eye))
            keep = cands[0] if cands else None
        if keep is None:
            keep = Door(REST, "", "resting", 3)
            keep.rise_delay = 0.0
            self.doors.append(keep)
        keep.rest = True
        keep.set_state("resting")
        for d in self.doors:
            if d is not keep:
                d.leave()

    def layout(self) -> None:
        """Slots for the doors. A leaving door keeps its slot until it has
        mostly sunk, then the row closes up. Held under the pointer."""
        if self.frozen:
            return
        self.doors.sort(key=lambda d: d.id)
        live = [d for d in self.doors if d.live]
        going = [d for d in self.doors if not d.live and d.rise > 0.15]
        slots = sorted(live + going[:max(0, MAX_DOORS - len(live))], key=lambda d: d.id)
        n = max(1, min(MAX_DOORS, len(slots)))
        w, gap, dh, m = LAYOUT[n]
        self.sw_t = slab_w(n)
        if self.sw_t > self.mask_w:
            self.mask_w = self.sw_t           # widen the click mask at once
        left, eye = WIN_W - self.sw_t, WIN_W - self.sw_t / 2
        for i, d in enumerate(slots):
            d.x_t, d.w_t, d.dh_t = left + m + w / 2 + i * (w + gap), w, dh
            d.hinge_t = -1 if d.x_t < eye - 0.01 else 1
            if d.rise == 0 and d.rise_delay > 0:   # not up yet: start in its slot
                d.x, d.w, d.dh, d.hinge = d.x_t, d.w_t, d.dh_t, d.hinge_t

    # ----- frames
    def step(self, dt: float, lens: "B.Lens", frozen: bool = False) -> None:
        if self.frozen and not frozen:
            self.frozen = False
            self.layout()                     # the held layout is applied on leave
        self.frozen = frozen
        self.layout()
        dt = min(max(0.0, dt), B.MAX_DT)
        n = max(1, math.ceil(dt / SUBSTEP - 1e-9))
        h = dt / n
        for _ in range(n):
            self.asking_any = any(d.live and d.state == "asking" for d in self.doors)
            self.wl = _ease(self.wl, self.wl_t, 3, h, 1e-3)
            if not self.frozen:
                self.sw, self.sw_v = _spring(self.sw, self.sw_v, self.sw_t, 60, 0.9, h)
                if self.sw > WIN_W:           # the overshoot never leaves the window
                    self.sw, self.sw_v = WIN_W, min(0.0, self.sw_v)
            for d in self.doors:
                d.step(h, self, lens.A)
            count = len(self.doors)
            self.doors = [d for d in self.doors
                          if d.live or d.rise > 0.004 or d.rise_delay > 0]
            if len(self.doors) != count:
                self.layout()
        if self.sw == self.sw_t:
            self.mask_w = self.sw_t           # narrow the click mask once settled

    def entrance_active(self, lens: "B.Lens") -> bool:
        """The entrance door is still following the beam."""
        A = lens.A
        if lens.shown != "asking" or A.quiet:
            return False
        if A.target is None:
            return True
        return not (A.caught and abs(A.target - A.phi) < 1e-3 and abs(A.phi_v) < 1e-3
                    and A.t_ask >= LATCH1)

    def busy(self, lens: "B.Lens") -> bool:
        """True while anything but the shadows and the motes still moves."""
        if self.sw != self.sw_t or self.sw_v or self.wl != self.wl_t:
            return True
        if self.entrance_active(lens) and self.door(self.entrance_key or "") is not None:
            return True
        return any(not d.settled(self) for d in self.doors)


# ------------------------------------------------------------------ hit areas
def columns(row: DoorRow) -> list:
    """(door, x0, x1): each live door owns the full slab height from the
    midpoint to its left neighbour (or the slab's inner edge) to the midpoint
    to its right neighbour (or the screen edge). Docked right, window pt."""
    live = row.live_doors()
    out = []
    for i, d in enumerate(live):
        lo = WIN_W - row.sw if i == 0 else (live[i - 1].x + d.x) / 2
        hi = WIN_W if i == len(live) - 1 else (d.x + live[i + 1].x) / 2
        out.append((d, lo, hi))
    return out


def door_at(row: DoorRow, x: float, y: float, mirrored: bool = False) -> Optional[Door]:
    """The live door whose column holds window point (x, y), or None."""
    if mirrored:
        x = WIN_W - x
    if y < 0 or y > SH or x < WIN_W - row.sw or x > WIN_W:
        return None
    for d, lo, hi in columns(row):
        if lo <= x < hi or (hi == WIN_W and x == WIN_W):
            return d
    return None


# ------------------------------------------------------------------ rendering
def _lin(x0, y0, x1, y1, stops) -> QLinearGradient:
    g = QLinearGradient(x0, y0, x1, y1)
    for o, c in stops:
        g.setColorAt(o, c)
    return g


def _poly(pts) -> QPolygonF:
    return QPolygonF([QPointF(X, Y) for X, Y, *_ in pts])


def shadow_mod(d: Door, xn: float) -> float:
    """Line brightness at xn (-1 .. +1 across the door): the passing shadows
    of someone moving in the room."""
    if d.shadow < 0.002:
        return 1.0
    m = 1.0
    for j in (0, 1):
        pres = smooth(0.42, 0.66, vnoise(0.21 * d.T + 13.1 * d.seed + 71.3 * j))
        pos = (2 * vnoise(0.33 * d.T + 5.3 * d.seed + 37.9 * j) - 1) * 1.6
        m -= 0.86 * d.shadow * pres * exp(-((xn - pos) / 0.46) ** 2)
    return max(0.1, m)


class Leaf:
    """The leaf's geometry from the one shared eye (SPEC §1)."""

    def __init__(self, d: Door, ex: float):
        self.L, self.R = d.x - d.w / 2, d.x + d.w / 2
        self.top = FY - d.dh
        self.s = s = d.hinge
        self.hx = self.R - HINGE_INSET if s > 0 else self.L + HINGE_INSET
        fx = self.L + GAP if s > 0 else self.R - GAP
        self.y0 = self.top + GAP
        self.Wd = abs(self.hx - fx)
        self.H = (FY - UNDER) - self.y0
        self.phi = radians(d.theta + CRACK_DEG * d.crack - AJAR_DEG * d.ajar - PRESS_DEG * d.press)
        psi = radians(SAG_DEG * d.ajar)
        self.c, self.sn = cos(self.phi), sin(self.phi)
        self.cp, self.sp = cos(psi), sin(psi)
        self.ex, self.ey = ex, FY - EYE_DY
        Wd, H = self.Wd, self.H
        self.outer = [self.P(0, 0, 0), self.P(Wd, 0, 0), self.P(Wd, H, 0), self.P(0, H, 0)]
        self.edge = [self.P(Wd, 0, 0), self.P(Wd, H, 0), self.P(Wd, H, 1), self.P(Wd, 0, 1)]

    def proj(self, x: float, y: float, z: float) -> tuple:
        f = DIST / (DIST - z)
        return (self.ex + (x - self.ex) * f, self.ey + (y - self.ey) * f, x, z)

    def P(self, u: float, v: float, t: float) -> tuple:
        uu = u * self.cp - v * self.sp        # the sag turns the leaf in its own plane
        vv = v * self.cp + u * self.sp
        x = self.hx - self.s * (uu * self.c + t * THICK * self.sn)
        z = uu * self.sn - t * THICK * self.c
        return self.proj(x, self.y0 + vv, z)


_pool_imgs: dict = {}


def _draw_pool(p: QPainter, d: Door, k: float, a: float, r: float) -> None:
    """The pool of light on the floor lip: a horizontal profile (with the
    shadows) times a depth falloff, in a lip-sized layer (DestinationIn).
    The layer is built on the device pixel grid, under the painter's own
    transform (mirror included), and blitted 1:1, so a pool looks the same
    drawn live, into a cached layer, or mirrored."""
    dev = p.device()
    dpr = dev.devicePixelRatioF() if dev is not None else 1.0
    t = p.worldTransform() * QTransform.fromScale(dpr, dpr)
    box = t.mapRect(QRectF(d.x - r, FY, 2 * r, LIP))
    X0, Y0 = floor(box.left()), floor(box.top())
    pw, ph = max(1, ceil(box.right()) - X0), max(1, ceil(box.bottom()) - Y0)
    img = _pool_imgs.get((pw, ph))
    if img is None:
        if len(_pool_imgs) > 16:
            _pool_imgs.clear()
        img = _pool_imgs[(pw, ph)] = QImage(pw, ph, QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    q = QPainter(img)
    q.setRenderHint(QPainter.Antialiasing, True)
    q.setWorldTransform(t * QTransform.fromTranslate(-X0, -Y0))
    q.translate(d.x - r, FY)
    g = QLinearGradient(0, 0, 2 * r, 0)
    half = d.w / 2
    for i in range(17):
        xr = i / 8 - 1
        lat = exp(-((xr / 0.62) ** 2)) * (1 - abs(xr) ** 6)
        g.setColorAt(i / 16, _col(COOL, a * lat * shadow_mod(d, _clamp(xr * r / half, -1.6, 1.6))))
    q.fillRect(QRectF(0, 0, 2 * r, LIP), g)
    q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    q.fillRect(QRectF(0, 0, 2 * r, LIP), _lin(0, 0, 0, LIP, (
        (0, _col(BLACK, 1)), (0.45, _col(BLACK, .55)), (1, _col(BLACK, .22)))))
    q.end()
    p.save()
    p.resetTransform()
    p.drawImage(QRectF(X0 / dpr, Y0 / dpr, pw / dpr, ph / dpr), img)
    p.restore()


def _draw_motes(p: QPainter, d: Door, G: Leaf) -> None:
    """Seven dust motes drifting in the doorway light: the only motion once
    asking has settled."""
    settle = smooth(1.0, 2.2, d.t_in) if d.state == "asking" else 0.0
    if settle <= 0.01:
        return
    s, w = G.s, d.w
    latch_x = G.L if s > 0 else G.R
    mw = w * 0.62
    box = QRectF(G.L + 0.8 if s > 0 else G.R - 0.8 - mw, G.top + 4, mw, d.dh - 6)
    p.save()
    p.setClipRect(box, Qt.IntersectClip)
    M = d.M
    for u, v, f, p1, p2, p3 in d.motes:
        mx = latch_x + s * (1.5 + 0.55 * u * w) + 1.6 * sin(0.11 * f * M + p1)
        my = (G.top + 10 + v * (d.dh - 18) + 4 * sin(0.05 * f * M + p2)
              - 2 * sin(0.031 * M + p1))
        ma = settle * MOTE_A * (0.5 + 0.5 * sin(0.19 * f * M + p3))
        if ma < 0.02:
            continue
        # a mote fades out as it nears the box's edge, so the clip never cuts it
        edge = min(mx - box.left(), box.right() - mx, my - box.top(), box.bottom() - my)
        a = _clamp(d.warm * ma) * smooth(0.0, MOTE_R, edge)
        if a < 0.004:
            continue
        g = QRadialGradient(mx, my, MOTE_R)
        g.setColorAt(0, _col(MOTE, a))
        g.setColorAt(0.45, _col(MOTE, a * 0.6))
        g.setColorAt(1, _col(MOTE, 0))
        p.setBrush(g)
        p.drawEllipse(QPointF(mx, my), MOTE_R, MOTE_R)
    p.restore()


def draw_door(p: QPainter, d: Door, row: DoorRow, k: float, hovered: bool,
              motes: bool = True) -> None:
    """One door, in the order of SPEC §2.1. motes=False leaves the motes out
    (they are drawn over a cached door)."""
    if d.rise <= 0.002:
        return
    G = Leaf(d, row.ex)
    L, R, top, s, hx = G.L, G.R, G.top, G.s, G.hx
    wl = row.wl
    open_ = _clamp(G.phi / radians(OPEN_DEG), 0, 1.2)
    latch_x = L if s > 0 else R
    drop = (1 - d.rise) * (d.dh + 4)
    p.save()
    if drop > 0.01:                           # rising out of / sinking into the floor lip
        p.setClipRect(QRectF(0, 0, WIN_W, FY), Qt.IntersectClip)
        p.translate(0, drop)

    # 1. the opening: the dark room behind the reveals
    p.fillRect(QRectF(L, top, d.w, d.dh), _col(_mul(ROOM, wl)))

    # 2. asking: the doorway full of light, drawn at full strength and revealed
    #    by the leaf; leaving, it passes through grey
    warm = d.warm
    fill_a = max(smooth(0, 0.3, warm), _clamp(d.theta / 8))
    if fill_a > 0.003:
        def fc(c):
            return _mix(_grey(c), c, warm)
        p.setOpacity(fill_a)
        p.fillRect(QRectF(L, top, d.w, d.dh),
                   _lin(0, top, 0, FY, [(o, _col(fc(c))) for o, c in DOORWAY]))
        p.setOpacity(1.0)
        jc = fc(JAMB)
        p.fillRect(QRectF(L if s > 0 else R - 3.2, top, 3.2, d.dh),
                   _lin(latch_x, 0, latch_x + s * 3.2, 0,
                        ((0, _col(jc, .42 * fill_a)), (1, _col(jc, 0)))))
        p.fillRect(QRectF(L, top, d.w, 5),
                   _lin(0, top, 0, top + 5, ((0, _col(jc, .28 * fill_a)), (1, _col(jc, 0)))))
        if motes:
            _draw_motes(p, d, G)

    # 3. the line under the door
    flick = 1.0
    if d.state == "confused" and d.t_in < 0.55:
        flick = 1.0 if hash1(floor(d.t_in * 24) + 9 * d.seed) > 0.45 else 0.2
    line_a = _clamp(max(d.line * d.dim * flick * (1 + 0.35 * d.flash), 0.85 * d.heal))
    line_a *= 1 - warm * fill_a               # asking: the lit doorway is the threshold light
    line_c = _mix(COOL, HOT, warm)
    x0, x1 = L + GAP, R - GAP
    if line_a > 0.003:
        lc = _mix(line_c, WHITE, 0.35 * d.flash)
        g = QLinearGradient(x0, 0, x1, 0)
        for i in range(13):
            edge = min(1.0, min(i, 12 - i) / 1.2 + 0.35)
            g.setColorAt(i / 12, _col(lc, line_a * shadow_mod(d, i / 6 - 1) * edge))
        p.fillRect(QRectF(x0, FY - UNDER, x1 - x0, UNDER), g)

    # 4. the pool on the floor lip and a faint bounce on the foot of the wall
    sa = d.spill * d.line * d.dim * flick * (1 + 0.5 * d.flash) * (1 - warm) * d.rise
    if sa > 0.003:
        r = d.w / 2 + 5 + 12 * min(1.2, d.spill)
        _draw_pool(p, d, k, _clamp(0.95 * sa), r)
        br = d.w / 2 + 6 + 9 * d.spill
        p.save()
        p.setClipRect(QRectF(0, 0, WIN_W, FY - UNDER), Qt.IntersectClip)
        p.translate(d.x, FY)
        p.scale(1, 0.55)
        bg = QRadialGradient(0, 0, br)
        bg.setColorAt(0, _col(COOL, 0.10 * sa))
        bg.setColorAt(0.5, _col(COOL, 0.04 * sa))
        bg.setColorAt(1, _col(COOL, 0))
        p.fillRect(QRectF(-br, -br, 2 * br, br), bg)
        p.restore()

    # 5. asking: the fan of light on the floor lip, cut by the leaf and by the
    #    slab's bottom edge
    if warm > 0.01 and open_ > 0.02:
        zB = DIST * (1 - (FY - G.ey) / (SH - G.ey)) + 2
        sx = (L + R) / 2
        fb = G.P(G.Wd, G.H, 0)                # the leaf's free bottom corner

        def ray(x, z):
            return sx + (x - sx) * (zB + ZS) / (z + ZS)
        pts = [(latch_x, FY), (hx, FY), (fb[0], max(FY, fb[1] + UNDER))]
        if fb[3] < zB:
            pts.append(G.proj(ray(fb[2], max(0.01, fb[3])), FY, zB))
        pts.append(G.proj(ray(latch_x, 0), FY, zB))
        fa = warm * _clamp(open_ * 1.4)
        p.save()
        p.setClipRect(QRectF(0, FY, WIN_W, LIP), Qt.IntersectClip)
        p.setBrush(_lin(0, FY, 0, SH, (
            (0, _col(HOT, fa)), (0.35, _col(_mix(HOT, (255, 190, 118), fa), fa * 0.95)),
            (1, _col(_mix(HOT, AMBER, fa), fa * 0.82)))))
        p.drawPolygon(_poly(pts))
        p.restore()

    # 6. the arris where the wall turns into the reveal; hovered: brighter;
    #    asking: the latch arris, lintel and floor nosing catch the light
    ha = 2.6 if hovered else 1.0
    p.fillRect(QRectF(L - 0.5, top - 0.5, d.w + 1, 0.5), _col(WHITE, 0.05 * wl * ha))
    side = _col(WHITE, 0.03 * wl * ha)
    p.fillRect(QRectF(L - 0.5, top, 0.5, d.dh), side)
    p.fillRect(QRectF(R, top, 0.5, d.dh), side)
    ch = warm * _clamp(open_ * 2)
    if ch > 0.01:
        p.fillRect(QRectF(L - 0.5 if s > 0 else R, top, 0.5, d.dh), _lin(0, top, 0, FY, (
            (0, _col(HOT, 0.10 * ch)), (0.7, _col(HOT, 0.30 * ch)), (1, _col(HOT, 0.6 * ch)))))
        p.fillRect(QRectF(L - 0.5, top - 0.5, d.w + 1, 0.5), _col(HOT, 0.12 * ch))
        nr = d.w / 2 + 12
        p.fillRect(QRectF(d.x - nr, FY, 2 * nr, 0.5), _lin(d.x - nr, 0, d.x + nr, 0, (
            (0, _col(HOT, 0)), (0.3, _col(HOT, 0.55 * ch)), (0.7, _col(HOT, 0.55 * ch)),
            (1, _col(HOT, 0)))))

    # 7. the hinge knuckle: no light leaks on the hinge side
    if fill_a > 0.003:
        if s > 0:
            p.fillRect(QRectF(hx - 0.2, top, R - hx + 0.2, d.dh), _col(KNUCKLE))
        else:
            p.fillRect(QRectF(L, top, hx - L + 0.2, d.dh), _col(KNUCKLE))

    # 8. the leaf's outer face; swung in, it is seen only through the opening
    p.save()
    if G.phi < 0:
        p.setClipRect(QRectF(L, top, d.w, d.dh), Qt.IntersectClip)
    outer = _poly(G.outer)
    p.setBrush(_lin(0, top, 0, FY, ((0, _col(_mul(WALL_T, wl))), (1, _col(_mul(WALL_B, wl))))))
    p.drawPolygon(outer)
    if open_ > 0.002:                         # swung out: neutral, never brown
        h, f = G.outer[0], G.outer[1]
        p.setOpacity(_clamp(open_ * 4))
        p.setBrush(_lin(h[0], 0, f[0], 0, [(o, _col(c)) for o, c in LEAF_OUT]))
        p.drawPolygon(outer)
        p.setOpacity(1.0)
    if G.phi < 0:
        p.setBrush(_col(BLACK, 0.42 * d.ajar))
        p.drawPolygon(outer)
        if d.ajar > 0.02:                     # confused: the free side catches a dull grey
            a, b, h = G.outer[1], G.outer[2], G.outer[0]
            aj = _clamp(d.ajar)
            p.setBrush(_lin(h[0], 0, a[0], 0, ((0, _col(CONF_BAND, 0)),
                                                (0.45, _col(CONF_BAND, 0.06 * aj)),
                                                (1, _col(CONF_BAND, 0.5 * aj)))))
            p.drawPolygon(outer)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(_col(CONF_ARRIS, 0.95 * aj), 1.3, Qt.SolidLine, Qt.FlatCap))
            p.drawLine(QPointF(a[0], a[1]), QPointF(b[0], b[1]))
            p.setPen(Qt.NoPen)
    p.restore()

    # 9. the leaf's thickness on its free edge, once it swings toward you
    fe = G.edge[0]
    facing = -s * G.c * (G.ex - fe[2]) + G.sn * (DIST - fe[3])
    if G.phi > radians(4) and facing > 0:
        vis = _clamp(open_ * 3)
        edge = _poly(G.edge)
        p.setOpacity(vis)
        p.setBrush(_col(LEAF_EDGE))
        p.drawPolygon(edge)
        if warm > 0.01:
            e = G.edge
            im, om = (e[2][0] + e[3][0]) / 2, (e[0][0] + e[1][0]) / 2
            p.setOpacity(vis * warm)
            p.setBrush(_lin(im, 0, om, 0, ((0, _col(HOT, 1)), (0.5, _col((255, 204, 156), 0.7)),
                                           (1, _col((196, 190, 184), 0)))))
            p.drawPolygon(edge)
            p.setBrush(_lin(0, e[0][1], 0, top + 14, ((0, _col((30, 30, 33), .92)),
                                                      (1, _col((30, 30, 33), 0)))))
            p.drawPolygon(edge)
        p.setOpacity(1.0)

    # 10. the hinge seam
    if open_ > 0.06:
        a, b = G.outer[0], G.outer[3]
        p.setPen(QPen(_col(BLACK, 0.8 * _clamp(open_ * 4)), 0.7, Qt.SolidLine, Qt.FlatCap))
        p.drawLine(QPointF(a[0], a[1]), QPointF(b[0], b[1]))
        p.setPen(Qt.NoPen)

    # 11. the latch-side light: done's held crack, asking's first sliver
    crack_a = _clamp(d.crack, 0, 1.3) * d.dim
    pre_a = warm * (1 - _clamp(open_ * 3))
    la = max(crack_a * 0.95, pre_a)
    if la > 0.01:
        cw = GAP + CRACK_W * _clamp(d.crack, 0, 1.3) * (1 - warm) + 0.15 * pre_a
        cc = _mix(COOL, HOT, warm)
        p.fillRect(QRectF(L if s > 0 else R - cw, top + GAP, cw, d.dh - GAP - UNDER),
                   _lin(0, top, 0, FY, ((0, _col(cc, la * 0.42)), (0.6, _col(cc, la * 0.75)),
                                        (1, _col(cc, la)))))
    p.restore()


def _draw_wall(p: QPainter, sw: float, wl: float) -> None:
    """Wall, floor lip and its lines (SPEC §2, layers 1 and 2)."""
    sl = WIN_W - sw
    p.fillRect(QRectF(sl, 0, sw, FY), _lin(0, 0, 0, FY, ((0, _col(_mul(WALL_T, wl))),
                                                          (1, _col(_mul(WALL_B, wl))))))
    p.fillRect(QRectF(sl, FY, sw, LIP), _lin(0, FY, 0, SH, ((0, _col(_mul(LIP_T, wl))),
                                                             (1, _col(_mul(LIP_B, wl))))))
    p.fillRect(QRectF(sl, FY - 0.4, sw, 0.4), _col(BLACK, .55))       # wall meets floor
    p.fillRect(QRectF(sl, FY, sw, 0.5), _col(WHITE, 0.06 * wl))       # the nosing
    p.fillRect(QRectF(sl, SH - 0.6, sw, 0.6), _col(BLACK, .9))        # the slab's bottom edge


def _draw_edges(p: QPainter, sw: float, wl: float) -> None:
    """The slab's own edges (not on the screen-edge side): a black hairline,
    then a faint catch of light (SPEC §2, layer 5)."""
    sl = WIN_W - sw
    p.fillRect(QRectF(sl, 0, 0.5, SH), _col(BLACK, .9))
    p.fillRect(QRectF(sl, 0, sw, 0.5), _col(BLACK, .9))
    p.fillRect(QRectF(sl + 0.5, 0.5, 0.5, SH - 1.1),
               _lin(0, 0, 0, SH, ((0, _col(WHITE, 0.10 * wl)), (1, _col(WHITE, 0.03 * wl)))))
    p.fillRect(QRectF(sl + 1, 0.5, sw - 1, 0.5),
               _lin(sl, 0, WIN_W, 0, ((0, _col(WHITE, 0.10 * wl)), (1, _col(WHITE, 0.05 * wl)))))


_GRAIN: list = []
_grain_pix: dict = {}                 # device pixel ratio -> the tile as a pixmap


def _grain_tile() -> QImage:
    """64 x 64 device pixels of fixed dither from mulberry32(7): a third
    black at alpha 5, a third white at alpha 4. Qt does not dither 8-bit
    gradients and the wall spans only seven levels."""
    if not _GRAIN:
        img = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
        img.fill(0)
        r = mulberry32(7)
        for y in range(64):
            for x in range(64):
                v = r()
                if v < 0.34:
                    img.setPixel(x, y, 0x05000000)
                elif v > 0.66:
                    img.setPixel(x, y, 0x04040404)
        _GRAIN.append(img)
    return _GRAIN[0]


def _draw_grain(p: QPainter, slab: QRectF) -> None:
    """The dither, tiled in device pixels from the device origin, so it is
    identical every frame and at every position."""
    p.save()
    rect = p.worldTransform().mapRect(slab)
    dev = p.device()
    dpr = dev.devicePixelRatioF() if dev is not None else 1.0
    p.resetTransform()
    p.setClipRect(rect, Qt.IntersectClip)
    tile = _grain_pix.get(dpr)
    if tile is None:
        if len(_grain_pix) > 4:
            _grain_pix.clear()
        tile = _grain_pix[dpr] = QPixmap.fromImage(_grain_tile())
        tile.setDevicePixelRatio(dpr)
    t = 64 / dpr
    x0, y0 = floor(rect.x() / t) * t, floor(rect.y() / t) * t
    p.drawTiledPixmap(QRectF(x0, y0, rect.right() - x0 + t, rect.bottom() - y0 + t), tile)
    p.restore()


# ---- caching: the wall and every door that is not moving are drawn once.
# One layer per slot (the wall, or one door seed), replaced when its key
# changes, and at most CACHE_MAX slots kept, least recently used dropped first.
CACHE_MAX = 2 * MAX_DOORS + 2
_cache: "OrderedDict" = OrderedDict()


def _layer(slot, key: tuple, x0: float, x1: float, k: float, build,
           mirrored: bool = False) -> tuple:
    """(image, x0, mirrored) of a full-height strip x0 .. x1 (pt) drawn at k
    device px per pt. x0 is snapped to the device pixel grid so a blit is
    1:1. Mirrored (docked left), the strip is built under the same mirror the
    window draws with, so a cached door looks exactly like a live one."""
    hit = _cache.get(slot)
    if hit is not None and hit[0] == key:
        _cache.move_to_end(slot)
        return hit[1]
    if mirrored:                              # the strip in unmirrored window pt
        x0, x1 = WIN_W - x1, WIN_W - x0
    x0 = floor(x0 * k) / k
    img = QImage(max(1, ceil((x1 - x0) * k)), ceil(SH * k), QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    q = QPainter(img)
    q.setRenderHint(QPainter.Antialiasing, True)
    q.setPen(Qt.NoPen)
    q.scale(k, k)
    q.translate(-x0, 0)
    if mirrored:
        q.translate(WIN_W, 0)
        q.scale(-1, 1)
    build(q)
    q.end()
    _cache[slot] = (key, (img, x0, mirrored))
    _cache.move_to_end(slot)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)
    return img, x0, mirrored


def _blit(p: QPainter, hit: tuple, k: float) -> None:
    img, x0, mirrored = hit
    if mirrored:                              # undo the window's mirror: the layer has it
        p.save()
        p.translate(WIN_W, 0)
        p.scale(-1, 1)
    p.drawImage(QRectF(x0, 0, img.width() / k, img.height() / k), img)
    if mirrored:
        p.restore()


def _door_key(d: Door, row: DoorRow, k: float, hovered: bool) -> tuple:
    return (k, d.seed, d.state, d.x, d.w, d.dh, d.hinge, d.theta, d.crack, d.ajar, d.press,
            d.line, d.spill, d.warm, d.dim, d.rise, row.wl, row.sw, hovered)


def _device_scale(p: QPainter) -> float:
    return round(B._device_scale(p), 3)


def _on_grid(p: QPainter, k: float) -> bool:
    """True when the painter maps pt to device pixels by k (mirrored or not)
    with the window origin on a device pixel, so a cached layer blits 1:1.
    The window always is; an offscreen tool may draw at a fractional offset,
    and then everything is drawn live instead."""
    t = p.worldTransform()
    dev = p.device()
    dpr = dev.devicePixelRatioF() if dev is not None else 1.0
    if abs(t.m12()) > 1e-9 or abs(t.m21()) > 1e-9:
        return False
    if abs(abs(t.m11()) * dpr - k) > 1e-6 or abs(abs(t.m22()) * dpr - k) > 1e-6:
        return False
    dx, dy = t.dx() * dpr, t.dy() * dpr
    return abs(dx - round(dx)) < 1e-6 and abs(dy - round(dy)) < 1e-6 and abs(k * WIN_W - round(k * WIN_W)) < 1e-6


def render_doorway(p: QPainter, row: DoorRow, hover_key: Optional[str] = None,
                   mirrored: bool = False) -> None:
    """Draw the slab for one frame. A pure function of the row (no widget,
    no clock), in window pt; give the painter a device pixel ratio or a scale
    for sharper output. Docked left, the whole drawing is mirrored."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.setPen(Qt.NoPen)
    k = _device_scale(p)
    if mirrored:
        p.translate(WIN_W, 0)
        p.scale(-1, 1)
    sw, wl = row.sw, row.wl
    sl = WIN_W - sw
    slab = QRectF(sl, 0, sw, SH)
    p.setClipRect(slab, Qt.IntersectClip)
    cache = _on_grid(p, k)
    # 1-2. wall and floor lip: cached once the slab width and the wall have settled
    if cache and sw == row.sw_t and wl == row.wl_t:
        _blit(p, _layer("wall", (k, sw, wl, mirrored), sl, WIN_W, k,
                        lambda q: _draw_wall(q, sw, wl), mirrored), k)
    else:
        _draw_wall(p, sw, wl)
    # 3. doors, the asking ones last (a swung-out leaf is never covered)
    order = sorted(row.doors, key=lambda d: d.state == "asking")
    still = cache and sw == row.sw_t
    for d in order:
        hovered = d.id == hover_key and not d.inert
        # a working door's shadows drift on the shadow clock, so it is
        # always drawn live (its key would not change while they move)
        if still and d.settled(row) and d.rise == 1.0 and d.shadow <= 0.002:
            hit = _layer(("door", d.seed), _door_key(d, row, k, hovered) + (mirrored,),
                         max(sl, d.x - d.w / 2 - 60), min(WIN_W, d.x + d.w / 2 + 60), k,
                         lambda q, d=d: _draw_door_clipped(q, d, row, k, hovered, slab),
                         mirrored)
            _blit(p, hit, k)
            if d.state == "asking":
                _draw_motes_over(p, d, row)
        else:
            draw_door(p, d, row, k, hovered)
    # 4. grain; 5. the slab's edges
    _draw_grain(p, slab)
    _draw_edges(p, sw, wl)
    p.restore()


def _draw_door_clipped(q: QPainter, d: Door, row: DoorRow, k: float, hovered: bool,
                       slab: QRectF) -> None:
    q.setClipRect(slab)
    draw_door(q, d, row, k, hovered, motes=False)


def _draw_motes_over(p: QPainter, d: Door, row: DoorRow) -> None:
    """The motes of a cached asking door, kept off the leaf and its edge
    (they are drawn after the door, but belong behind the leaf)."""
    G = Leaf(d, row.ex)
    key = (d.theta, d.crack, d.ajar, d.press, d.x, d.w, d.dh, d.hinge, row.ex)
    if d.mote_clip is None or d.mote_clip[0] != key:   # the door is still: build once
        behind = QPainterPath()
        behind.addRect(QRectF(G.L, G.top, d.w, d.dh))
        leaf = QPainterPath()
        leaf.addPolygon(_poly(G.outer))
        leaf.addPolygon(_poly(G.edge))
        leaf.setFillRule(Qt.WindingFill)
        d.mote_clip = (key, behind.subtracted(leaf.simplified()))
    p.save()
    p.setClipPath(d.mote_clip[1], Qt.IntersectClip)
    _draw_motes(p, d, G)
    p.restore()


def dirty_rect(row: DoorRow, lens: "B.Lens", mirrored: bool = False) -> Optional[QRectF]:
    """What moves once everything else has settled: the working doors'
    lines and pools (y 88 .. 104), and the asking doors' openings (motes)."""
    rect = QRectF()
    for d in row.doors:
        if d.state == "working" and d.shadow > 0.002:
            r = d.w / 2 + 5 + 12 * min(1.2, d.spill) + 1
            rect = rect.united(QRectF(d.x - r, 88, 2 * r, SH - 88))
        elif d.state == "asking":
            rect = rect.united(QRectF(d.x - d.w / 2 - 1, FY - d.dh - 1, d.w + 2, d.dh + 2))
    if rect.isNull():
        return None
    rect = rect.intersected(QRectF(WIN_W - row.sw, 0, row.sw, SH))
    if mirrored:
        rect = QRectF(WIN_W - rect.right(), rect.y(), rect.width(), rect.height())
    return rect


# ------------------------------------------------------------- demo / held
# The mockup's demo sessions: "ledger" carries the state; with more sessions
# the others hold their own states. Used by tools, tests and the README shots.
DEMO = {1: [("c", "ledger", None)],
        2: [("b", "atlas", "working"), ("c", "ledger", None)],
        3: [("b", "atlas", "working"), ("c", "ledger", None), ("d", "quill", "idle")],
        4: [("a", "mercury", "idle"), ("b", "atlas", "working"), ("c", "ledger", None),
            ("d", "quill", "done")],
        5: [("a", "mercury", "idle"), ("b", "atlas", "working"), ("c", "ledger", None),
            ("d", "quill", "confused"), ("e", "harbor", "idle")]}
FROM = {"working": "idle", "asking": "working", "idle": "working", "done": "working",
        "confused": "working", "resting": "idle"}
HOLD = {"working": 1.5, "asking": 4.0, "idle": 2.5, "done": 2.4, "confused": 2.0,
        "resting": 3.0}


def demo_fleet(state: str, n: int, quiet_others: bool = False) -> list:
    """Lens fleet records for the demo: n sessions, "ledger" in `state`."""
    if state == "resting":
        return []
    out = []
    for i, (key, folder, st) in enumerate(DEMO[n]):
        st = state if st is None else ("idle" if quiet_others else st)
        out.append({"_key": key, "project": folder, "effective_state": st, "ts": float(i)})
    return out


class Sim:
    """A Lens and a DoorRow driven together on a made-up clock: polls every
    0.5 s (Lens.poll, then DoorRow.sync) and frames at 60 fps (Lens.tick,
    then DoorRow.step), exactly as the window does."""

    def __init__(self, fleet: list, phi: float = 1.2, now: float = 1000.0):
        self.now = now
        state = B.overall_state(fleet)
        self.lens = B.Lens(state, fleet)
        self.lens.A.phi = phi
        self.row = DoorRow()
        self.fleet, self.forced = list(fleet), None
        self.row.sync(self.lens, None, snap=True)
        self.next_poll = now
        self.bells: list = []
        self.lens.play = lambda name: self.bells.append((name, self.now)) if name == "bell" else None

    def set(self, fleet: list, forced: Optional[str] = None) -> None:
        self.fleet, self.forced = list(fleet), forced

    def run(self, secs: float, dt: float = 1 / 60, each=None) -> None:
        end = self.now + secs - 1e-9
        while self.now < end:
            if self.now >= self.next_poll - 1e-9:
                self.lens.poll(self.fleet, self.now, self.forced)
                self.row.sync(self.lens, self.forced)
                self.next_poll += B.POLL_S
            self.lens.tick(dt, self.now, self.row.frozen)
            self.row.step(dt, self.lens, self.row.frozen)
            self.now += dt
            if each is not None:
                each(self)


def held_sim(state: str, n: int = 1, sim: Optional[float] = None, frm: Optional[str] = None,
             quiet_others: bool = False) -> Sim:
    """A state's representative frame: start settled in a neighbouring state,
    switch, and hold (the mockup's heldWorld)."""
    s = Sim(demo_fleet(frm or FROM[state], n, quiet_others))
    s.run(1.5)
    s.set(demo_fleet(state, n, quiet_others))
    s.run(HOLD[state] if sim is None else sim)
    if state == "working" and sim is None:
        # advance the shadow clock to a moment where a shadow crosses the demo door
        d = s.row.door("c")
        for _ in range(4000):
            lowest, x = 1.0, -0.6
            while x <= 0.6:                   # the mockup's loop, float steps and all
                lowest = min(lowest, shadow_mod(d, x))
                x += 0.2
            if lowest < 0.55:
                break
            s.run(1 / 30, 1 / 30)
    return s


def held_row(state: str, n: int = 1, **kw) -> DoorRow:
    return held_sim(state, n, **kw).row


# ---------------------------------------------------------------------- scene
class DoorwayScene(B.Scene):
    """The Doorway as a Beacon scene (see B.Scene for the interface)."""
    name, title = "doorway", "Doorway"

    def __init__(self):
        self.row = DoorRow()
        self.edge = "right"           # docked to this screen edge; left = mirrored

    @property
    def mirrored(self) -> bool:
        return self.edge == "left"

    # ----- window
    def size(self) -> tuple:
        return WIN_W, SH

    def mask_rect(self) -> QRectF:
        """The click mask in window pt: the slab, rounded out to whole pt."""
        x0 = max(0, floor(WIN_W - max(self.row.sw, self.row.mask_w)))
        r = QRectF(x0, 0, WIN_W - x0, SH)
        if self.mirrored:
            r = QRectF(0, 0, WIN_W - x0, SH)
        return r

    def mask(self, zoom: float) -> QRegion:
        r = self.mask_rect()
        return QRegion(QRect(floor(r.x() * zoom), 0, ceil(r.width() * zoom), ceil(SH * zoom)))

    def mask_key(self) -> tuple:
        return (self.row.mask_w, self.edge)

    # ----- position
    def _x_for(self, g: QRect, w: int) -> int:
        return g.x() if self.edge == "left" else g.x() + g.width() - w

    def default_position(self, g: QRect, w: int, h: int) -> tuple:
        self.edge = "right"
        return self._x_for(g, w), g.y() + g.height() - DEFAULT_BOTTOM - h

    def keep_visible(self, x: int, y: int, g: QRect, zoom: float, w: int, h: int) -> tuple:
        return self._x_for(g, w), max(g.top(), min(y, g.bottom() + 1 - h))

    def drop(self, x: int, y: int, g: QRect, zoom: float, w: int, h: int) -> tuple:
        """Snap flush to the nearer vertical screen edge."""
        self.edge = "left" if x + w / 2 < g.center().x() else "right"
        return self.keep_visible(x, y, g, zoom, w, h)

    def resized(self, pos: tuple, old_zoom: float, zoom: float, old_size: tuple,
                size: tuple) -> tuple:
        """Stay on the same edge with the window's bottom where it was."""
        return pos[0], pos[1] + old_size[1] - size[1]

    def restore_position(self, saved: dict, g: QRect, w: int, h: int) -> Optional[tuple]:
        d = saved.get("doorway")
        if not isinstance(d, dict):
            return None
        try:
            y = int(d["y"])
        except (KeyError, TypeError, ValueError):
            return None
        self.edge = "left" if d.get("edge") == "left" else "right"
        try:                                  # back on the screen it was saved on
            scr = QGuiApplication.screenAt(QPoint(int(d["x"]) + w // 2, y + h // 2))
            if scr is not None:
                g = scr.availableGeometry()
        except (KeyError, TypeError, ValueError):
            pass
        return self._x_for(g, w), y

    def position_record(self, x: int, y: int) -> dict:
        return {"doorway": {"edge": self.edge, "x": x, "y": y}}

    # ----- state
    def sync(self, lens: "B.Lens", forced: Optional[str] = None, snap: bool = False) -> bool:
        return self.row.sync(lens, forced, snap)

    def step(self, dt: float, lens: "B.Lens", pointer_near: bool) -> None:
        self.row.step(dt, lens, pointer_near)

    def frame(self, lens: "B.Lens", busy: bool) -> tuple:
        if busy or self.row.busy(lens):
            return 60, None
        rect = dirty_rect(self.row, lens, self.mirrored)
        return (30, rect) if rect is not None else (0, None)

    # ----- drawing
    def markers(self, lens: "B.Lens"):
        return self.row

    def render(self, p: QPainter, pal: dict, A: "B.Anim", markers=(),
               hover_id: Optional[str] = None) -> None:
        """Same inputs as render_scene; `markers` is the DoorRow (the doors
        are this scene's markers). pal and A are not used: the row has read
        them already."""
        render_doorway(p, markers if isinstance(markers, DoorRow) else self.row,
                       hover_id, self.mirrored)

    # ----- pointer
    def pointer_near(self, x: float, y: float) -> bool:
        if self.mirrored:
            x = WIN_W - x
        return x >= WIN_W - self.row.sw - NEAR and -NEAR <= y <= SH + NEAR

    def hover_key(self, x: float, y: float, lens: "B.Lens") -> Optional[str]:
        d = door_at(self.row, x, y, self.mirrored)
        return d.id if d is not None and not d.inert else None

    def press_target(self, x: float, y: float, lens: "B.Lens") -> tuple:
        d = door_at(self.row, x, y, self.mirrored)
        if d is None or d.inert:
            return None, None                 # the resting or forced door: nothing at all
        if len([q for q in self.row.doors if q.live and not q.inert]) == 1:
            return "lens", None               # one door: it is the only session
        return "marker", d.id

    def set_pressed(self, lens: "B.Lens", kind: Optional[str], key: Optional[str],
                    down: bool) -> None:
        if kind is None:
            for d in self.row.doors:
                d.pressed = False
            return
        if kind == "lens":
            live = [q for q in self.row.doors if q.live and not q.inert]
            key = live[0].id if live else None
        for d in self.row.doors:
            d.pressed = down and d.id == key

    # ----- hover label
    def label_text(self, lens: "B.Lens", key: str) -> Optional[tuple]:
        d = self.row.door(key)
        if d is None or not d.live or d.inert:
            return None
        return d.folder, B.STATE_WORD.get(d.state, d.state)

    def place_label(self, label: "B.HoverLabel", key: str, lens: "B.Lens", origin: QPointF,
                    zoom: float, scr: Optional[QRect], alpha: float) -> None:
        """Above the slab, centred on the door; below it if the window is
        near the top of the screen."""
        d = self.row.door(key)
        x = WIN_W - d.x if self.mirrored else d.x
        cx = origin.x() + x * zoom
        top, bottom = origin.y(), origin.y() + SH * zoom
        below = scr is not None and top - scr.top() < 38
        y_mid = (bottom + LABEL_GAP + B.LABEL_H / 2) if below else (top - LABEL_GAP - B.LABEL_H / 2)
        lo = scr.left() + 6 if scr is not None else -1e9
        hi = scr.right() + 1 - 6 if scr is not None else 1e9
        label.place_above(d.folder, B.STATE_WORD.get(d.state, d.state), cx, y_mid,
                          1 if below else -1, alpha, lo, hi)

"""Web scenes: Ferro and Heliostat (and a stand-in page for tests).

These scenes are not painted with QPainter. Each one is a single WebGL2 page
in web/<key>/index.html, loaded with ?embed=1 into a transparent
QWebEngineView that fills the Beacon window while the scene is active. The
state logic stays Beacon's own Lens: this file turns the lens's sessions into
the page's setFleet() list, sends it only when it changes, and asks the page
(beacon.info()) where the object and each session are, so the window knows
where a click or a hover lands.

The page contract (what a page must provide) is in README.md, "Web scenes".

How the window copes with a 420 pt square that is mostly empty:

  * The web view itself never takes the mouse (WA_TransparentForMouseEvents),
    so Beacon's own drag, click, right-click and hover code keeps working.
  * The whole NSWindow ignores the mouse, so clicks fall through to the apps
    underneath, except while the pointer is over the object or a session's
    hit rect. A cheap timer checks the global cursor position (every 33 ms
    near the window, every 200 ms far from it) and flips
    NSWindow.ignoresMouseEvents. No mask is used, so nothing the page draws
    (glow, the rising column) is ever clipped.

Nothing here imports Qt WebEngine until a web scene is attached to a window,
so Lens and Doorway users never load it.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, QRect, QEvent, QObject, QUrl
from PySide6.QtGui import QRegion, QCursor, QGuiApplication, QMouseEvent
from PySide6.QtWidgets import QApplication

import beacon as B

log = B.log

WEB_DIR = Path(__file__).resolve().parent / "web"
DESIGN = 420.0                # the pages' design size: the window is DESIGN x DESIGN pt at Size 1
FORCED = "~forced"            # the one session Tour and Force state show
HIT_PAD = 4.0                 # pt around the object that still catches the mouse
CURSOR_NEAR_MS = 33           # cursor check while the pointer is near the window...
CURSOR_FAR_MS = 200           # ...and while it is far away
NEAR_PT = 160.0               # "near" = within this many pt of the window
INFO_IDLE_MS = 1000           # ask the page where things are this often while it animates
# ...and every 150 ms for 3.6 s after a change, while the object changes shape
# (Ferro's column climbs for about 2.2 s): a click on the rising column must
# land on it, and one call is a few hundred bytes of JSON.
INFO_AFTER_FLEET_MS = tuple(range(150, 3601, 150))
INFO_AFTER_RESIZE_MS = (100, 400, 1000)
READY_POLL_MS = 100
READY_TIMEOUT_MS = 8000       # a page that is not ready by then has failed
LABEL_GAP = 8.0               # hover label: this far above the session's hit rect
LABEL_LEVEL = 1001            # its NSWindow level: just above Beacon's window (1000)
FIRST_FRAME_MS = 80           # after the first setFleet: time for the page to draw it
SHOW_WAIT_MAX_MS = 1500       # a scene switch fades in by then even if the page is slow
LOST_GRACE_MS = 3000          # a page whose WebGL context stays lost this long has failed


# ------------------------------------------------------------------ problems
def web_engine_problem() -> Optional[str]:
    """Why Qt WebEngine can't be used here, or None if it can."""
    try:
        import PySide6.QtWebEngineWidgets  # noqa: F401
        import PySide6.QtWebEngineCore  # noqa: F401
    except Exception as e:                    # noqa: BLE001 - any import failure
        return f"Qt WebEngine is not available ({e})"
    return None


def preload() -> None:
    """Call before the QApplication exists when Beacon starts in a web scene.
    Qt WebEngine wants to be imported (or AA_ShareOpenGLContexts set) first."""
    web_engine_problem()


# ------------------------------------------------------------------- fleet
def fleet_payload(lens: "B.Lens", forced: Optional[str], looks: dict) -> list:
    """The list for the page's setFleet: [{key, state, folder}], in display
    order. The same sessions, order and cap as the lens markers (the Doorway
    reads them the same way), so a click resolved by Lens.click_session
    always finds its session. With one session there are no markers: it is
    the only session.

    An asking session shows as asking only once the lens itself commits to
    asking (after arming); until then it keeps its last look. `looks` (key ->
    last non-asking state) remembers that look and is updated in place.
    The exception is a question that was already waiting when Beacon
    started: the lens gives it a quiet entrance, and the page's quiet
    equivalent is to show it from its first setFleet, which snaps to the
    settled look instead of playing the rise.
    Tour and Force state show one made-up session, or none for resting.
    """
    if forced is not None:
        return [] if forced == "resting" else [{"key": FORCED, "state": forced, "folder": ""}]
    marks = {k: m for k, m in lens.row.marks.items() if m.live}
    if marks:                                 # 2+ sessions: exactly the lens markers
        out = [{"key": k, "state": marks[k].state, "folder": marks[k].folder}
               for k in sorted(marks)]       # marker order is key order
    else:
        out = [{"key": r["_key"], "state": r.get("effective_state", "idle"),
                "folder": r.get("project") or "session"} for r in lens.fleet[:1]]
    for e in out:
        if _waiting_since_start(lens, e["key"]):
            e["state"] = "asking"
        elif e["state"] == "asking" and lens.shown != "asking":
            e["state"] = looks.get(e["key"], "working")
        elif e["state"] != "asking":
            looks[e["key"]] = e["state"]
        if e["state"] not in B.SESSION_STATES:
            e["state"] = "idle"
    keys = {e["key"] for e in out}
    for k in [k for k in looks if k not in keys]:
        del looks[k]
    return out


def _waiting_since_start(lens: "B.Lens", key: str) -> bool:
    """Is this session asking the same question it was asking when Beacon
    started (and you have not clicked it yet)?"""
    r = next((r for r in lens.raw_fleet if r["_key"] == key), None)
    return (r is not None and r.get("effective_state") == "asking"
            and (key, r.get("ts")) in lens.waiting_at_start
            and lens.acked.get(key) != r.get("ts"))


class PageLink:
    """Calls into the page. Before the page is ready, calls are remembered
    (only the latest of each kind) and sent once it is. A value equal to the
    last one sent is not sent again."""

    def __init__(self, run_js: Callable[[str], None]):
        self.run_js = run_js
        self.ready = False
        self.fleet: Optional[list] = None     # latest wanted values
        self.aim: Optional[tuple] = None
        self.paused: Optional[bool] = None
        self._sent: dict = {}                 # kind -> value last sent

    def set_fleet(self, fleet: list) -> bool:
        """Returns True if the fleet changed (and was sent, or will be)."""
        if fleet == self.fleet:
            return False
        self.fleet = [dict(e) for e in fleet]
        self._flush("fleet")
        return True

    def set_aim(self, dx: float, dy: float) -> None:
        self.aim = (round(dx, 2), round(dy, 2))   # finer than this never shows
        self._flush("aim")

    def set_paused(self, flag: bool) -> None:
        self.paused = bool(flag)
        self._flush("paused")

    def mark_ready(self) -> None:
        """The page can take calls: send everything remembered, aim first so
        the first fleet already faces the right way, pause last."""
        self.ready = True
        for kind in ("aim", "fleet", "paused"):
            self._flush(kind)

    def _flush(self, kind: str) -> None:
        value = {"fleet": self.fleet, "aim": self.aim, "paused": self.paused}[kind]
        if not self.ready or value is None or self._sent.get(kind) == value:
            return
        self._sent[kind] = value
        if kind == "fleet":
            self.run_js(f"window.beacon.setFleet({json.dumps(value)})")
        elif kind == "aim":
            self.run_js(f"window.beacon.setAim({value[0]}, {value[1]})")
        else:
            self.run_js(f"window.beacon.setPaused({'true' if value else 'false'})")


# ------------------------------------------------------------------- mouse
def _rect(d) -> Optional[tuple]:
    try:
        r = tuple(float(d[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    return r if r[2] >= 0 and r[3] >= 0 and all(math.isfinite(v) for v in r) else None


def _inside(r: tuple, x: float, y: float, pad: float = 0.0) -> bool:
    return r[0] - pad <= x <= r[0] + r[2] + pad and r[1] - pad <= y <= r[1] + r[3] + pad


class MouseGate:
    """Where the solid object and each session are, in window pt at Size 1,
    and what that means for the pointer. Rects are (x, y, w, h)."""

    def __init__(self, object_rect: tuple):
        self.object = object_rect
        self.hits: list = []                  # [(key, rect)]
        self.known = False                    # True once the page has said

    def update(self, info: dict, viewport_w: float) -> bool:
        """Take one beacon.info() result. Its rects are CSS px at the current
        viewport, which is DESIGN x zoom wide. Returns False if unusable."""
        if not isinstance(info, dict) or not viewport_w or viewport_w <= 0:
            return False
        unit = viewport_w / DESIGN            # CSS px per pt at Size 1
        obj = _rect(info.get("object"))
        if obj is None:
            return False
        self.object = tuple(v / unit for v in obj)
        hits = []
        for h in info.get("hits") or []:
            r = _rect(h) if isinstance(h, dict) else None
            if r is not None and isinstance(h.get("key"), str):
                hits.append((h["key"], tuple(v / unit for v in r)))
        self.hits = hits
        self.known = True
        return True

    def wants(self, x: float, y: float) -> bool:
        """Should the window take the mouse with the pointer at (x, y)?"""
        if _inside(self.object, x, y, HIT_PAD):
            return True
        return any(_inside(r, x, y, HIT_PAD) for _, r in self.hits)

    def key_at(self, x: float, y: float) -> Optional[str]:
        """The session under (x, y): of the hit rects that hold it
        (unpadded), the smallest. Heliostat's asking slice covers most of the
        disc, so its box contains the slim slices' boxes; the smallest box
        is the slice actually under the pointer."""
        under = [(r[2] * r[3], i, key) for i, (key, r) in enumerate(self.hits)
                 if _inside(r, x, y)]
        return min(under)[2] if under else None

    def rect_of(self, key: str) -> tuple:
        return next((r for k, r in self.hits if k == key), self.object)


def aim_vector(win: QRectF, screen: QRectF) -> tuple:
    """Unit vector (y down) from the window centre toward the screen centre."""
    dx = screen.center().x() - win.center().x()
    dy = screen.center().y() - win.center().y()
    n = math.hypot(dx, dy)
    if n < 1.0:
        return -0.7071, -0.7071               # dead centre: the contract's default
    return dx / n, dy / n


def _nswindow(widget):
    """The widget's NSWindow, or None off macOS / offscreen / without pyobjc."""
    if QGuiApplication.platformName() != "cocoa":
        return None
    try:
        import objc
        return objc.objc_object(c_void_p=int(widget.winId())).window()
    except Exception:                         # noqa: BLE001 - pyobjc missing or API change
        return None


def _buttons_down() -> bool:
    """Any mouse button held anywhere (not just over our window)."""
    try:
        from AppKit import NSEvent
        return NSEvent.pressedMouseButtons() != 0
    except Exception:                         # noqa: BLE001
        return QGuiApplication.mouseButtons() != Qt.NoButton


# ------------------------------------------------------------------- scene
class WebScene(B.Scene):
    """A scene drawn by a web page (see the module docstring)."""
    key = ""                                  # folder under web/
    anchor = (0.5, 1.0)                       # the object's point that stays put
    margin = 0.0                              # default: this far from the screen edges (pt)
    snap_bottom = False                       # a drop near the bottom edge sits on it
    floor_below = False                       # the page lights the desk under the object
    guess = (70.0, 70.0, 280.0, 280.0)        # object rect until the page says
    # The pages are designed at 420 pt, almost three lens windows, so Small
    # was still huge. Half that: Small is a 210 pt window, Large the old Small.
    base_zoom = 0.5

    def __init__(self):
        problem = web_engine_problem()
        if problem is None and not self.page_path().is_file():
            problem = f"{self.page_path()} is missing"
        if problem is not None:
            raise RuntimeError(problem)       # make_scene falls back to the lens
        self.gate = MouseGate(self.guess)
        self.link = PageLink(self._run_js)
        self.looks: dict = {}
        self.window = None
        self.view = None
        self.page = None
        self._at_default = False              # placed by default_position, not by hand
        self._placed_from_info = False        # re-placed once the page said where the object is
        self._capturing: Optional[bool] = None
        self._had_shadow = True
        self._watch = None                    # created in attach
        self._cursor_timer = None
        self._info_timer = None
        self._hidden = False
        self._asleep = False
        self._failed = False
        self._ready_wait = 0
        self._sleep_watch: list = []
        self._attached_at = 0.0               # time.monotonic() at attach
        self._drawn = False                   # the page has had time to draw its first fleet
        self._lost_since: Optional[float] = None   # the page said its WebGL context is lost

    # Leaving this scene: the window needs a new NSWindow (see detach).
    fresh_window_after = True

    @classmethod
    def page_path(cls) -> Path:
        return WEB_DIR / cls.key / "index.html"

    @classmethod
    def page_url(cls) -> QUrl:
        url = QUrl.fromLocalFile(str(cls.page_path()))
        url.setQuery("embed=1")
        return url

    # ----- window
    def size(self) -> tuple:
        return DESIGN, DESIGN

    def mask(self, zoom: float) -> QRegion:
        return QRegion()                      # no mask: the page's glow is never clipped

    # ----- position
    def _kept(self) -> tuple:
        """What must stay on the screen, in window pt at Size 1: the object,
        plus (floor_below) everything under it down to the window's bottom
        edge, where Ferro draws its contact shadow and its asking spill."""
        x, y, w, h = self.gate.object
        if self.floor_below:
            h = DESIGN - y
        return x, y, w, h

    def _anchor_pt(self) -> tuple:
        """The anchor point of the kept rect, in window pt at Size 1."""
        x, y, w, h = self._kept()
        return x + self.anchor[0] * w, y + self.anchor[1] * h

    def default_position(self, g: QRect, w: int, h: int) -> tuple:
        zoom = w / DESIGN
        ax, ay = self.anchor
        sx = g.x() + ax * g.width() + (1 - 2 * ax) * self.margin
        sy = g.y() + ay * g.height() + (1 - 2 * ay) * self.margin
        px, py = self._anchor_pt()
        self._at_default = True
        return round(sx - px * zoom), round(sy - py * zoom)

    def keep_visible(self, x: int, y: int, g: QRect, zoom: float, w: int, h: int) -> tuple:
        """The object stays on the screen; the empty margins may hang off."""
        ox, oy, ow, oh = (v * zoom for v in self._kept())
        x = max(g.left() - ox, min(x, g.right() + 1 - ox - ow))
        y = max(g.top() - oy, min(y, g.bottom() + 1 - oy - oh))
        return round(x), round(y)

    def drop(self, x: int, y: int, g: QRect, zoom: float, w: int, h: int) -> tuple:
        self._at_default = False
        if self.snap_bottom:
            kx, ky, kw, kh = self._kept()
            bottom = y + (ky + kh) * zoom
            if abs(bottom - (g.bottom() + 1)) <= 24 * zoom:
                y = round(g.bottom() + 1 - (ky + kh) * zoom)
        return self.keep_visible(x, y, g, zoom, w, h)

    def resized(self, pos: tuple, old_zoom: float, zoom: float, old_size: tuple,
                size: tuple) -> tuple:
        """Keep the object's anchor point where it is on the screen."""
        px, py = self._anchor_pt()
        return round(pos[0] + px * (old_zoom - zoom)), round(pos[1] + py * (old_zoom - zoom))

    def restore_position(self, saved: dict, g: QRect, w: int, h: int) -> Optional[tuple]:
        d = saved.get(self.name)
        if not isinstance(d, dict):
            return None
        try:
            x, y = int(d["x"]), int(d["y"])
        except (KeyError, TypeError, ValueError):
            return None
        self._at_default = False
        return x, y                           # Beacon keeps it on the screen it is on

    def position_record(self, x: int, y: int) -> dict:
        return {self.name: {"x": x, "y": y}}

    # ----- state
    def sync(self, lens: "B.Lens", forced: Optional[str] = None, snap: bool = False) -> bool:
        changed = self.link.set_fleet(fleet_payload(lens, forced, self.looks))
        if changed:
            for ms in INFO_AFTER_FLEET_MS:    # the object moves while it changes
                QTimer.singleShot(ms, self._ask_info)
        return changed

    def frame(self, lens: "B.Lens", busy: bool) -> tuple:
        """The page draws itself. Frames run here only while the lens is
        still moving (its beam rings the bell, which stays in Python) or the
        hover label springs, and the window itself is never repainted (an
        empty rect)."""
        if busy:
            return 60, QRectF()
        if not B.is_settled(lens.shown, lens.fade_secs, lens.A):
            return 30, QRectF()
        return 0, QRectF()

    # ----- drawing: the page does it all
    def render(self, p, pal, A, markers=(), hover_id=None) -> None:
        pass

    def paint(self, p, lens, hover_id) -> None:
        pass

    # ----- pointer (x, y in window pt at Size 1)
    def _live(self) -> list:
        return [e for e in (self.link.fleet or []) if e["key"] != FORCED]

    def hover_key(self, x: float, y: float, lens: "B.Lens") -> Optional[str]:
        key = self.gate.key_at(x, y)
        return key if any(e["key"] == key for e in self._live()) else None

    def press_target(self, x: float, y: float, lens: "B.Lens") -> tuple:
        live = self._live()
        key = self.gate.key_at(x, y)
        if key is not None and any(e["key"] == key for e in live):
            return ("lens", None) if len(live) == 1 else ("marker", key)
        if live and _inside(self.gate.object, x, y, HIT_PAD):
            return "lens", None               # the object: the session that needs you
        return None, None

    # ----- hover label: above the session's hit rect
    def label_text(self, lens: "B.Lens", key: str) -> Optional[tuple]:
        e = next((e for e in self._live() if e["key"] == key), None)
        if e is None:
            return None
        return e["folder"], B.STATE_WORD.get(e["state"], e["state"])

    def place_label(self, label, key: str, lens: "B.Lens", origin: QPointF,
                    zoom: float, scr: Optional[QRect], alpha: float) -> None:
        text = self.label_text(lens, key)
        if text is None:
            return
        x, y, w, h = self.gate.rect_of(key)
        cx = origin.x() + (x + w / 2) * zoom
        top, bottom = origin.y() + y * zoom, origin.y() + (y + h) * zoom
        below = scr is not None and top - scr.top() < 38
        y_mid = (bottom + LABEL_GAP + B.LABEL_H / 2) if below else (top - LABEL_GAP - B.LABEL_H / 2)
        lo = scr.left() + 6 if scr is not None else -1e9
        hi = scr.right() + 1 - 6 if scr is not None else 1e9
        label.place_above(text[0], text[1], cx, y_mid, 1 if below else -1, alpha, lo, hi)
        # The label often sits over the drawn object (Heliostat's disc), inside
        # this window. Both windows float at the same level and Beacon brings
        # its own window to the front every half second, which would hide the
        # label behind the object: keep the label one level higher.
        ns = _nswindow(label)
        if ns is not None and ns.level() != LABEL_LEVEL:
            ns.setLevel_(LABEL_LEVEL)

    # ----- hosting
    def attach(self, window) -> None:
        """Put the page into the window (called once the window has its
        size and position)."""
        self.window = window
        self._attached_at = time.monotonic()
        self._drawn = False
        try:
            self._make_view()
        except Exception as e:                # noqa: BLE001 - anything at all: fall back
            self._fail(f"could not create the web view ({e})")
            return
        self._watch = _WindowWatch(self)
        window.installEventFilter(self._watch)
        self._cursor_timer = QTimer(self.view)
        self._cursor_timer.setSingleShot(True)
        self._cursor_timer.timeout.connect(self._check_pointer)
        self._info_timer = QTimer(self.view)
        self._info_timer.setInterval(INFO_IDLE_MS)
        self._info_timer.timeout.connect(self._ask_info)
        self._set_capturing(False)            # clicks fall through until the pointer is on the object
        ns = _nswindow(window)
        if ns is not None:
            # macOS draws a window shadow from the content's alpha and does not
            # follow the animation, so it leaves a grey ghost of the glow.
            # The pages draw their own shadow.
            self._had_shadow = bool(ns.hasShadow())
            ns.setHasShadow_(False)
        self._hidden = not window.isVisible()
        self._watch_screen_sleep()
        self._update_pause()
        self._send_aim()
        self._cursor_timer.start(CURSOR_FAR_MS)

    def detach(self) -> None:
        """Drop the page completely (switching to another scene)."""
        if self.window is None:
            return
        window, self.window = self.window, None
        for timer in (self._cursor_timer, self._info_timer):
            if timer is not None:
                timer.stop()
        if self._watch is not None:
            window.removeEventFilter(self._watch)
            self._watch = None
        self._unwatch_screen_sleep()
        ns = _nswindow(window)
        if ns is not None:
            # ignoresMouseEvents is NOT set back to NO here. A window that has
            # never had the flag set lets clicks through its transparent pixels
            # (the Lens's mask relies on that); setting NO by hand makes it take
            # every click in its rectangle. Beacon gives the window a fresh
            # NSWindow instead (fresh_window_after below).
            ns.setHasShadow_(self._had_shadow)
        self._capturing = None
        if self.view is not None:
            view, self.view, self.page = self.view, None, None
            view.hide()                       # a hidden page stops drawing at once...
            view.setParent(None)              # ...leaves the window before it is recreated...
            view.deleteLater()                # ...and goes (with its page) on the next loop turn
        self.link.ready = False
        self._drawn = False

    def _make_view(self) -> None:
        from PySide6.QtGui import QColor
        from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineSettings
        from PySide6.QtWebEngineWidgets import QWebEngineView

        profile = QWebEngineProfile.defaultProfile()   # off the record in Qt 6: no disk writes
        _guard_profile(profile)
        view = QWebEngineView(self.window)
        page = _page_class()(profile, view)
        S = QWebEngineSettings.WebAttribute
        for name, on in SETTINGS.items():
            attr = getattr(S, name, None)     # older Qt lacks some of these
            if attr is not None:
                page.settings().setAttribute(attr, on)
        page.allowed = self.page_url()
        page.setBackgroundColor(QColor(0, 0, 0, 0))
        view.setPage(page)
        view.setAttribute(Qt.WA_TranslucentBackground)
        view.setAttribute(Qt.WA_TransparentForMouseEvents)   # Beacon's own mouse code decides
        view.setStyleSheet("background: transparent")
        view.setFocusPolicy(Qt.NoFocus)
        view.setContextMenuPolicy(Qt.NoContextMenu)
        view.setAcceptDrops(False)
        view.setGeometry(0, 0, self.window.width(), self.window.height())
        page.loadFinished.connect(self._loaded)
        page.renderProcessTerminated.connect(self._renderer_stopped)
        self.view, self.page = view, page
        page.load(self.page_url())
        view.show()

    def _renderer_stopped(self, *_) -> None:
        if self.page is not None:             # not when we dropped the page ourselves
            self._fail("the page's renderer stopped")

    def _run_js(self, js: str) -> None:
        if self.page is not None:
            self.page.runJavaScript(js, 0)

    def _loaded(self, ok: bool) -> None:
        if self.page is None:
            return
        if not ok:
            self._fail("the page did not load")
            return
        probe = "!!document.createElement('canvas').getContext('webgl2')"
        self.page.runJavaScript(probe, 0, self._got_webgl2)

    def _got_webgl2(self, ok) -> None:
        if self.page is None:
            return
        if ok is not True:
            self._fail("WebGL2 is not available")
            return
        self._ready_wait = 0
        self._poll_ready()

    def _poll_ready(self) -> None:
        if self.page is None:
            return
        self.page.runJavaScript("!!(window.beacon && window.beacon.ready === true)", 0,
                                self._got_ready)

    def _got_ready(self, ready) -> None:
        if self.page is None or self.link.ready:
            return
        if ready is True:
            self.link.mark_ready()
            self._ask_info()
            QTimer.singleShot(FIRST_FRAME_MS, self._first_frame_drawn)
            return
        self._ready_wait += READY_POLL_MS
        if self._ready_wait >= READY_TIMEOUT_MS:
            self._fail("the page never set beacon.ready")
            return
        QTimer.singleShot(READY_POLL_MS, self._poll_ready)

    def _first_frame_drawn(self) -> None:
        if self.page is not None:
            self._drawn = True

    def ready_to_show(self) -> bool:
        """After a scene switch the window fades in only once the page has
        drawn (or has taken too long), so the object fades in like the
        Lens and the Doorway instead of popping in at full opacity."""
        waited = (time.monotonic() - self._attached_at) * 1000
        return self._drawn or self._failed or self.page is None or waited >= SHOW_WAIT_MAX_MS

    def _fail(self, why: str) -> None:
        """Say so on one line and go back to the lens."""
        if self._failed:
            return
        self._failed = True
        log.warning("Beacon: the %s scene failed (%s); using the lens", self.title, why)
        window = self.window
        if window is not None and hasattr(window, "set_scene"):
            QTimer.singleShot(0, lambda: window.set_scene(B.DEFAULT_SCENE))

    # ----- where the object is
    def _ask_info(self) -> None:
        if self.page is None or not self.link.ready or self.link.paused:
            return
        self.page.runJavaScript(
            "JSON.stringify({info: window.beacon.info(), vw: window.innerWidth})", 0,
            self._got_info)

    def _got_info(self, text) -> None:
        if self.page is None or not isinstance(text, str):
            return
        try:
            d = json.loads(text)
            ok = self.gate.update(d["info"], float(d["vw"]))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            return
        self._watch_lost(d["info"].get("lost") is True)
        first = not self._placed_from_info
        self._placed_from_info = True
        if first and self._at_default and self.window is not None:
            # The guess was only a guess: now place the real object.
            w = self.window
            w.move(*w._keep_visible(*w._default_position(w.screen())))
        fps = d["info"].get("fps", 0) if isinstance(d["info"], dict) else 0
        animating = isinstance(fps, (int, float)) and fps > 0
        if animating and not self._info_timer.isActive():
            self._info_timer.start()
        elif not animating:
            self._info_timer.stop()           # settled: the object holds still
        self._check_pointer()

    def _watch_lost(self, lost: bool) -> None:
        """A GPU reset (sleep, a display plugged in) can take the page's WebGL
        context away. The page rebuilds it when it comes back; if it is still
        gone after LOST_GRACE_MS, the scene would stay invisible, so give up
        and go back to the lens."""
        if not lost:
            self._lost_since = None
            return
        now = time.monotonic()
        if self._lost_since is None:
            self._lost_since = now
            QTimer.singleShot(LOST_GRACE_MS + 200, self._ask_info)   # look again then
        elif (now - self._lost_since) * 1000 >= LOST_GRACE_MS:
            self._fail("its WebGL context was lost and did not come back")

    # ----- pointer: take the mouse only over the object
    def _check_pointer(self) -> None:
        w = self.window
        if w is None or self.view is None:
            return
        zoom = w.width() / DESIGN
        pos = QCursor.pos()
        x, y = (pos.x() - w.x()) / zoom, (pos.y() - w.y()) / zoom
        want = w.isVisible() and self.gate.wants(x, y)
        if want != self._capturing and not _buttons_down():   # never mid-press
            self._set_capturing(want)
        gap = max(w.x() - pos.x(), pos.x() - w.x() - w.width(),
                  w.y() - pos.y(), pos.y() - w.y() - w.height(), 0)
        near = self._capturing or gap <= NEAR_PT
        if not self._hidden:
            self._cursor_timer.start(CURSOR_NEAR_MS if near else CURSOR_FAR_MS)

    def _set_capturing(self, on: bool) -> None:
        self._capturing = on
        ns = _nswindow(self.window)
        if ns is not None:
            ns.setIgnoresMouseEvents_(not on)
        if self.window is None:
            return
        if on:
            # The pointer may already be resting on the object, and macOS sends
            # no move until it moves again: hand Beacon one now for the hover.
            self._hand_over_pointer()
        else:
            # The window no longer sees the pointer: clear the hover as a leave would.
            QApplication.sendEvent(self.window, QEvent(QEvent.Leave))

    def _spurious_leave(self) -> bool:
        """A Leave from macOS while the pointer is still on the object. It
        comes a moment after the window starts taking the mouse (macOS
        re-checks its tracking areas) and would clear the hover label with no
        move to bring it back. When the pointer really leaves, the cursor
        check stops the capture and sends its own Leave."""
        w = self.window
        if w is None or not self._capturing:
            return False
        zoom = w.width() / DESIGN
        pos = QCursor.pos()
        return self.gate.wants((pos.x() - w.x()) / zoom, (pos.y() - w.y()) / zoom)

    def _hand_over_pointer(self) -> None:
        """Send Beacon a mouse move at the cursor, as if it had just moved."""
        if self.window is None:
            return
        g = QPointF(QCursor.pos())
        QApplication.sendEvent(self.window, QMouseEvent(
            QEvent.MouseMove, self.window.mapFromGlobal(g), g,
            Qt.NoButton, Qt.NoButton, Qt.NoModifier))

    # ----- window events
    def _window_event(self, ev) -> None:
        t = ev.type()
        if t == QEvent.Resize and self.view is not None:
            self.view.setGeometry(0, 0, self.window.width(), self.window.height())
            for ms in INFO_AFTER_RESIZE_MS:
                QTimer.singleShot(ms, self._ask_info)
        elif t == QEvent.Move:
            self._send_aim()
        elif t in (QEvent.Show, QEvent.Hide):
            self._hidden = t == QEvent.Hide
            self._update_pause()
            if not self._hidden:
                self._send_aim()
                self._cursor_timer.start(CURSOR_FAR_MS)

    def _send_aim(self) -> None:
        w = self.window
        if w is None:
            return
        scr = w.screen()
        if scr is None:
            return
        self.link.set_aim(*aim_vector(QRectF(w.geometry()), QRectF(scr.availableGeometry())))

    def _update_pause(self) -> None:
        paused = self._hidden or self._asleep
        self.link.set_paused(paused)
        if paused:
            self._lost_since = None           # a GPU reset during sleep gets a fresh grace period
        else:
            self._ask_info()

    def _watch_screen_sleep(self) -> None:
        """macOS: pause while the displays sleep."""
        if QGuiApplication.platformName() != "cocoa":
            return
        try:
            from AppKit import NSWorkspace
            from Foundation import NSOperationQueue
            centre = NSWorkspace.sharedWorkspace().notificationCenter()
            queue = NSOperationQueue.mainQueue()
            for name, asleep in (("NSWorkspaceScreensDidSleepNotification", True),
                                 ("NSWorkspaceScreensDidWakeNotification", False)):
                self._sleep_watch.append(centre.addObserverForName_object_queue_usingBlock_(
                    name, None, queue, lambda _n, a=asleep: self._set_asleep(a)))
        except Exception as e:                # noqa: BLE001 - pyobjc missing: just never pause
            log.debug("Beacon: no screen-sleep watch (%r)", e)

    def _unwatch_screen_sleep(self) -> None:
        if not self._sleep_watch:
            return
        try:
            from AppKit import NSWorkspace
            centre = NSWorkspace.sharedWorkspace().notificationCenter()
            for obs in self._sleep_watch:
                centre.removeObserver_(obs)
        except Exception:                     # noqa: BLE001
            pass
        self._sleep_watch = []

    def _set_asleep(self, asleep: bool) -> None:
        self._asleep = asleep
        if self.window is not None:
            self._update_pause()


class _WindowWatch(QObject):
    """Passes the window's resize, move, show and hide to the scene, and
    drops the Leave macOS sends when the window starts taking the mouse."""
    WANTED = (QEvent.Resize, QEvent.Move, QEvent.Show, QEvent.Hide)

    def __init__(self, scene: WebScene):
        super().__init__()
        self.scene = scene

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() in self.WANTED:
            self.scene._window_event(ev)
        elif ev.type() == QEvent.Leave:
            return self.scene._spurious_leave()   # True: Beacon never sees it
        return False


# Everything a scene page needs is JavaScript and WebGL; the rest is off.
SETTINGS = {
    "JavascriptEnabled": True, "WebGLEnabled": True, "Accelerated2dCanvasEnabled": True,
    "JavascriptCanOpenWindows": False, "JavascriptCanAccessClipboard": False,
    "JavascriptCanPaste": False, "LocalStorageEnabled": False,
    "LocalContentCanAccessRemoteUrls": False, "LocalContentCanAccessFileUrls": False,
    "PluginsEnabled": False, "FullScreenSupportEnabled": False, "ScreenCaptureEnabled": False,
    "HyperlinkAuditingEnabled": False, "ErrorPageEnabled": False,
    "FocusOnNavigationEnabled": False, "PdfViewerEnabled": False, "DnsPrefetchEnabled": False,
    "NavigateOnDropEnabled": False, "AutoLoadIconsForPage": False, "TouchIconsEnabled": False,
    "ScrollAnimatorEnabled": False, "SpatialNavigationEnabled": False,
    "AllowRunningInsecureContent": False, "AllowGeolocationOnInsecureOrigins": False,
    "WebRTCPublicInterfacesOnly": True, "PlaybackRequiresUserGesture": True,
}

_PAGE_CLASS = None
_INTERCEPTOR = None


def _page_class():
    """A QWebEnginePage that stays on its one local file. Built on first use
    so importing this module never imports Qt WebEngine."""
    global _PAGE_CLASS
    if _PAGE_CLASS is None:
        from PySide6.QtWebEngineCore import QWebEnginePage

        class ScenePage(QWebEnginePage):
            allowed: Optional[QUrl] = None

            def acceptNavigationRequest(self, url, nav_type, is_main_frame):
                # only the scene's own page, never a link, a drop or a redirect
                return (self.allowed is not None and url.isLocalFile()
                        and url.toLocalFile() == self.allowed.toLocalFile())

            def createWindow(self, _type):
                return None

            def javaScriptConsoleMessage(self, level, message, line, source):
                log.debug("Beacon web page: %s (%s:%s)", message, source, line)

        _PAGE_CLASS = ScenePage
    return _PAGE_CLASS


def request_allowed(url: QUrl) -> bool:
    """May a page load this URL? Only files inside web/, plus the data: and
    blob: URLs a page makes for itself. Nothing from the network."""
    if url.scheme() in ("data", "blob"):
        return True
    if not url.isLocalFile():
        return False
    return Path(url.toLocalFile()).resolve().is_relative_to(WEB_DIR.resolve())


def _guard_profile(profile) -> None:
    """Block every request that is not a file inside web/ (no network at all)."""
    global _INTERCEPTOR
    if _INTERCEPTOR is not None:
        return
    from PySide6.QtWebEngineCore import QWebEngineUrlRequestInterceptor, QWebEngineProfile

    class LocalOnly(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            if not request_allowed(info.requestUrl()):
                info.block(True)

    _INTERCEPTOR = LocalOnly()
    profile.setUrlRequestInterceptor(_INTERCEPTOR)
    profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
    profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)


# ------------------------------------------------------------------ the scenes
class FerroScene(WebScene):
    """Ferro: a ferrofluid pool in a basalt vessel near the bottom edge."""
    name, title, key = "ferro", "Ferro", "ferro"
    # As in the concept, the window's bottom edge sits on the screen's, so
    # the vessel stands about 45 pt up and its gold spill lands on the desk.
    anchor = (0.5, 1.0)
    snap_bottom = True
    floor_below = True
    guess = (70.0, 290.0, 280.0, 75.0)        # the vessel, until the page says


class HeliostatScene(WebScene):
    """Heliostat: a round instrument of hexagonal mirrors in a corner."""
    name, title, key = "heliostat", "Heliostat", "heliostat"
    anchor = (1.0, 1.0)                       # bottom-right corner, kept at the margin
    margin = 16.0
    guess = (62.5, 54.4, 326.0, 333.9)        # the disc as the page draws it (info() at 420 px)


class StubScene(WebScene):
    """The stand-in page in web/_stub: plain shapes, for tests and the
    harness. Not in the Scene menu."""
    name, title, key = "stub", "Stub", "_stub"
    anchor = (0.5, 1.0)
    snap_bottom = True
    guess = (90.0, 342.0, 240.0, 52.0)

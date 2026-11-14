#!/usr/bin/env python3
"""Run one Beacon scene on its own, on the built-in display, for a few seconds.

It never touches ~/.beacon, the session folder or the running Beacon: prefs,
window.json and sessions live in a temporary folder, the sessions come from
the command line, clicks are recorded instead of focusing a terminal, and no
sound plays. It saves screencapture frames to a folder and quits by itself
(at most 12 s).

    python3 tools/web_harness.py --scene stub --script "0:idle,working 3:asking,working 7:" \
        --shots 1,2.5,5,8 --out /tmp/frames

    --scene      stub (web/_stub), ferro, heliostat, lens or doorway
    --script     "t:state,state,...  t:..." - the sessions from time t on (one
                 state per session; nothing after the colon = no session)
    --size       small | medium | large
    --shots      seconds at which to save a frame (window + 40 pt around it)
    --mouse      synthesise clicks and a drag with Quartz events (needs the
                 Accessibility permission): a click on the empty corner, a
                 click on the object, a drag of the object
    --resize-at  "t:size" - change Size at time t
    --switch-at  "t:scene" - switch scene at time t (e.g. back to lens)
    --measure    print memory and CPU of this process and its Qt WebEngine
                 helpers (ps every 1.5 s from 3 s on), and for a web scene
                 how many frames per second the page really draws
    --secs       how long to run; script, shot and event times count from the
                 moment the window is shown, and the run ends early if needed
                 so the whole process stays under 12 s (startup takes ~1.5 s)
    --desk       checker (default: shows transparency holes) or dark (the
                 concepts' dark desktop, for comparing with their shots)

A desk window (a grey checkerboard) is shown under Beacon so transparency is
visible in the frames and clicks that fall through land somewhere we can see.
The script prints one JSON report at the end. Each shot also records what
the page said at that moment (beacon.info(), canvas size, visibility) and
the NSWindow's state (level, alpha, whether it is in front of the desk).
With --mouse it logs every capture flip and Beacon's enter, leave and move
events, and takes one extra frame just before the click on the object.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MAX_SECS = 12.0
REPORT: dict = {"events": []}
T0 = time.monotonic()


def note(kind: str, **kw) -> None:
    REPORT["events"].append({"t": round(time.monotonic() - T0, 2), "kind": kind, **kw})


def parse_script(text: str) -> list:
    """'0:idle,working 3:asking' -> [(0.0, ['idle', 'working']), (3.0, ['asking'])]"""
    steps = []
    for part in text.split():
        t, _, states = part.partition(":")
        steps.append((float(t), [s for s in states.split(",") if s]))
    return sorted(steps)


def fleet_at(steps: list, t: float) -> list:
    states = []
    for when, sts in steps:
        if when <= t:
            states = sts
    return states


# ----------------------------------------------------------- Quartz via ctypes
class _Pt(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def _quartz():
    cg = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _Pt, ctypes.c_uint32]
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CFRelease.argtypes = [ctypes.c_void_p]
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = _Pt
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGWarpMouseCursorPosition.argtypes = [_Pt]
    cg.AXIsProcessTrusted.restype = ctypes.c_bool
    return cg


MOVE, DOWN, UP, DRAG = 5, 1, 2, 6     # kCGEventMouseMoved, LeftMouseDown, LeftMouseUp, LeftMouseDragged


def mouse(cg, kind: int, x: float, y: float) -> None:
    e = cg.CGEventCreateMouseEvent(None, kind, _Pt(x, y), 0)
    cg.CGEventPost(0, e)
    cg.CFRelease(e)


def cursor(cg) -> tuple:
    e = cg.CGEventCreate(None)
    p = cg.CGEventGetLocation(e)
    cg.CFRelease(e)
    return p.x, p.y


# ------------------------------------------------------------------- measuring
def proc_sample(pid: int) -> list:
    """[(pid, rss KB, cpu seconds, name)] for pid and its children."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,time=,comm="],
                         capture_output=True, text=True).stdout
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5:
            continue
        p, pp, rss, cpu, comm = int(parts[0]), int(parts[1]), int(parts[2]), parts[3], parts[4]
        if p == pid or pp == pid:
            *hm, s = cpu.split(":")             # [[h:]m:]s.ss
            secs = float(s) + sum(int(x) * 60 ** (i + 1) for i, x in enumerate(reversed(hm)))
            rows.append((p, rss, secs, os.path.basename(comm)))
    return rows


def gpu_sample() -> dict:
    """{pid: GPU nanoseconds used so far} for every process, from the GPU
    driver's per-client accounting (ioreg; no special permission needed)."""
    import re
    out = subprocess.run(["ioreg", "-r", "-c", "AGXDeviceUserClient", "-w", "0", "-l"],
                         capture_output=True, text=True).stdout
    used: dict = {}
    for block in out.split("+-o "):
        m = re.search(r'"IOUserClientCreator" = "pid (\d+),', block)
        if m:
            ns = sum(int(x) for x in re.findall(r'"accumulatedGPUTime"=(\d+)', block))
            used[int(m.group(1))] = used.get(int(m.group(1)), 0) + ns
    return used


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scene", default="stub")
    ap.add_argument("--script", default="0:working")
    ap.add_argument("--size", default="small")
    ap.add_argument("--shots", default="")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "beacon-harness"))
    ap.add_argument("--mouse", action="store_true")
    ap.add_argument("--resize-at", default="")
    ap.add_argument("--switch-at", default="")
    ap.add_argument("--measure", action="store_true")
    ap.add_argument("--secs", type=float, default=10.0)
    ap.add_argument("--desk", choices=("checker", "dark"), default="checker")
    args = ap.parse_args()
    secs = min(MAX_SECS - 0.5, args.secs)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    steps = parse_script(args.script)

    # A watchdog: whatever happens, this process is gone by MAX_SECS.
    threading.Timer(MAX_SECS, lambda: os._exit(3)).start()

    import beacon as B
    import scene_web as SW

    # ----- everything Beacon would write goes to a temporary folder
    home = Path(tempfile.mkdtemp(prefix="beacon-harness-"))
    B.HOME, B.SOUND_DIR = home, home / "sounds"
    B.PREFS_JSON, B.WINDOW_JSON = home / "prefs.json", home / "window.json"
    B.SESSIONS_DIR = home / "sessions"
    B.ensure_sounds = lambda: {}
    B.SCENES.setdefault("stub", ("Stub", "scene_web:StubScene"))
    B.PREFS_JSON.write_text(json.dumps({"scene": args.scene, "size": args.size,
                                        "version": B.PREFS_VERSION}))

    def fake_sessions(now=None):
        t = time.monotonic() - T0
        return [{"_key": f"s{i}", "project": f"project-{i}", "effective_state": st,
                 "ts": 1000.0 + i} for i, st in enumerate(fleet_at(steps, t))]
    B.live_sessions = fake_sessions
    B.focus_session = lambda rec: note("focus", key=rec.get("_key"))

    B.prepare_web_engine(B.load_prefs())
    from PySide6.QtCore import Qt, QTimer, QRect
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)

    builtin = next((s for s in app.screens() if s.geometry().x() == 0), None)
    if builtin is None:
        print(json.dumps({"error": "no built-in display (a screen at x = 0)"}))
        os._exit(2)
    g = builtin.availableGeometry()

    class Desk(QWidget):
        """A checkerboard under Beacon: shows transparency and records the
        clicks that fall through."""
        def __init__(self, rect: QRect):
            super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint)
            self.setGeometry(rect)

        def paintEvent(self, ev):
            p = QPainter(self)
            if args.desk == "dark":               # the concepts' dark desktop colour
                p.fillRect(self.rect(), QColor(12, 13, 16))
                p.end()
                return
            for y in range(0, self.height(), 20):
                for x in range(0, self.width(), 20):
                    p.fillRect(x, y, 20, 20, QColor(150, 150, 150) if (x + y) // 20 % 2
                               else QColor(105, 105, 105))
            p.end()

        def mousePressEvent(self, ev):
            note("desk-click", x=round(ev.globalPosition().x()), y=round(ev.globalPosition().y()))

    class HarnessBeacon(B.Beacon):
        def mousePressEvent(self, ev):
            note("beacon-press", x=round(ev.globalPosition().x()), y=round(ev.globalPosition().y()))
            super().mousePressEvent(ev)

        def enterEvent(self, ev):
            note("beacon-enter")
            super().enterEvent(ev)

        def leaveEvent(self, ev):
            note("beacon-leave", hover=self._hover_pending)
            super().leaveEvent(ev)

        def mouseMoveEvent(self, ev):
            super().mouseMoveEvent(ev)
            if args.mouse:
                note("beacon-move", x=round(ev.position().x()), y=round(ev.position().y()),
                     spontaneous=ev.spontaneous(), hover=self._hover_pending)

    w = HarnessBeacon()
    w.menu = None
    w.move(*w._keep_visible(*w._default_position(builtin)))
    REPORT["scene"] = w.scene_name
    if isinstance(w.scene, SW.WebScene):          # log every call into the page
        link = w.scene.link
        send = link.run_js
        link.run_js = lambda js: (note("js", call=js[:160]), send(js))
        if args.mouse:                            # and every time the window starts or stops taking the mouse
            flip = w.scene._set_capturing
            w.scene._set_capturing = lambda on: (note("capturing", on=on), flip(on))
    desk = Desk(QRect())

    def place_desk() -> None:
        """Put the desk under the window (60 pt around it, kept on the screen)."""
        top, bottom = max(g.top(), w.y() - 60), min(g.bottom() + 1, w.y() + w.height() + 60)
        left, right = max(g.left(), w.x() - 60), min(g.right() + 1, w.x() + w.width() + 60)
        desk.setGeometry(left, top, right - left, bottom - top)
    place_desk()
    desk.show()
    # Like Beacon's own window: on every Space and never hidden when this app
    # is not active, one level below Beacon so it stays underneath.
    B._float_above_all(desk)
    ns = SW._nswindow(desk)
    if ns is not None:
        ns.setLevel_(999)
    w.show()
    w.raise_()
    first_ns = SW._nswindow(w)
    first_window = [int(first_ns.windowNumber()) if first_ns is not None else -1]

    # Script times, shot times and event times all count from here, not
    # from process start (importing Qt WebEngine takes a second or so).
    global T0
    started = T0
    T0 = time.monotonic()
    timers = []

    def at(t: float, fn) -> None:
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(fn)
        timer.start(int(t * 1000))
        timers.append(timer)

    captures = []

    def shot(i: int, t: float) -> None:
        place_desk()                              # the window may have moved or changed size
        m = 40
        path = out / f"frame-{i:02d}-{t:04.1f}s.png"
        # Not waited for here: a blocking capture would stall the event loop,
        # and with it the web view's frames, for a third of a second.
        captures.append(subprocess.Popen(
            ["screencapture", "-x", "-R",
             f"{w.x() - m},{w.y() - m},{w.width() + 2 * m},{w.height() + 2 * m}", str(path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        info = None
        if isinstance(w.scene, SW.WebScene):
            info = {"object": [round(v, 1) for v in w.scene.gate.object],
                    "hits": [(k, [round(v, 1) for v in r]) for k, r in w.scene.gate.hits],
                    "capturing": w.scene._capturing}
        # Is the window really on screen, and in front of the desk? (A run once
        # captured only the desk; this records enough to tell why if it recurs.)
        ns, desk_ns = SW._nswindow(w), SW._nswindow(desk)
        shown = None
        if ns is not None:
            from AppKit import NSWindow
            order = list(NSWindow.windowNumbersWithOptions_(1))    # all apps, front to back
            num, desk_num = ns.windowNumber(), desk_ns.windowNumber() if desk_ns else -1
            shown = {"alpha": round(float(ns.alphaValue()), 2), "visible": bool(ns.isVisible()),
                     "occlusion_visible": bool(ns.occlusionState() & 2), "level": int(ns.level()),
                     "number": int(num), "same_window": int(num) == first_window[0],
                     "ignores_mouse": bool(ns.ignoresMouseEvents()),
                     "in_front_of_desk": (num in order and desk_num in order
                                          and order.index(num) < order.index(desk_num))}
        note("shot", file=str(path), window=[w.x(), w.y(), w.width(), w.height()],
             scene=w.scene_name, gate=info, opacity=round(w.windowOpacity(), 2), ns=shown)
        if isinstance(w.scene, SW.WebScene) and w.scene.page is not None:
            # What the page itself says at this moment (state, size, canvas).
            probe = """JSON.stringify({info: window.beacon && window.beacon.info(),
                vis: document.visibilityState, vw: innerWidth, vh: innerHeight,
                dpr: devicePixelRatio, canvases: [...document.querySelectorAll('canvas')].map(
                  c => [c.width, c.height, c.clientWidth, c.clientHeight])})"""
            w.scene.page.runJavaScript(probe, 0, lambda r, t=t: note("page", t_shot=t, said=r))

    for i, t in enumerate(float(s) for s in args.shots.split(",") if s):
        at(t, lambda i=i, t=t: shot(i, t))
    if args.resize_at:
        t, _, size = args.resize_at.partition(":")
        at(float(t), lambda: (w.set_size(size), place_desk(),
                              note("resize", size=size, window=[w.x(), w.y(), w.width(), w.height()])))
    if args.switch_at:
        t, _, name = args.switch_at.partition(":")
        at(float(t), lambda: (w.set_scene(name), note("switch", to=name)))
        # the new scene has its own size and place once the fade-out is over
        at(float(t) + 0.3, place_desk)

    if args.mouse:
        cg = _quartz()
        REPORT["accessibility"] = bool(cg.AXIsProcessTrusted())
        start = cursor(cg)

        def obj_centre():
            if not isinstance(w.scene, SW.WebScene):
                # Lens or Doorway: the middle of the scene's own click mask
                r = w.scene.mask(w.zoom).boundingRect()
                if r.isEmpty():
                    r = w.rect()
                return w.x() + r.center().x(), w.y() + r.center().y()
            z = w.width() / SW.DESIGN
            x, y, ow, oh = w.scene.gate.object
            return w.x() + (x + ow / 2) * z, w.y() + (y + oh * 0.7) * z

        def on_desk(x: float, y: float) -> bool:
            """Only ever click where the harness's own windows are."""
            ok = desk.geometry().contains(round(x), round(y))
            if not ok:
                note("skipped", why="point not over the harness desk", x=round(x), y=round(y))
            return ok

        def step(n: int) -> None:
            place_desk()
            if n == 0:                                # the empty corner: should fall through
                x, y = w.x() + 15, w.y() + 15
                if not on_desk(x, y):
                    return
                mouse(cg, MOVE, x, y)
                at(0.35, lambda: (mouse(cg, DOWN, x, y), mouse(cg, UP, x, y),
                                  note("clicked", where="empty corner", x=x, y=y)))
            elif n == 1:                              # the object: Beacon should get it
                x, y = obj_centre()
                if not on_desk(x, y):
                    return
                mouse(cg, MOVE, x, y)
                at(0.35, lambda: (shot(90, time.monotonic() - T0),   # the hover label, just before the click
                                  note("before-click", capturing=getattr(w.scene, "_capturing", None),
                                       label=w.label.isVisible() and (w.label.folder, w.label.word),
                                       hover=[w._hover_pending, w._hover_id, round(w._hover_a, 2)],
                                       label_at=[w.label.x(), w.label.y(), w.label.width(), w.label.height()],
                                       window=[w.x(), w.y(), w.width(), w.height()]),
                                  mouse(cg, DOWN, x, y), mouse(cg, UP, x, y),
                                  note("clicked", where="object", x=round(x), y=round(y))))
            elif n == 2:                              # drag the object 90 pt left, 40 up
                x, y = obj_centre()
                if not (on_desk(x, y) and on_desk(x - 90, y - 40)):
                    return
                before = (w.x(), w.y())
                mouse(cg, MOVE, x, y)

                def drag():
                    mouse(cg, DOWN, x, y)
                    for k in range(1, 11):
                        mouse(cg, DRAG, x - 9 * k, y - 4 * k)
                        time.sleep(0.015)
                        app.processEvents()
                    mouse(cg, UP, x - 90, y - 40)
                    QTimer.singleShot(150, lambda: note(
                        "dragged", before=before, after=(w.x(), w.y()),
                        saved=json.loads(B.WINDOW_JSON.read_text()) if B.WINDOW_JSON.exists() else None))
                at(0.35, drag)
            elif n == 3:
                cg.CGWarpMouseCursorPosition(_Pt(*start))
                return
            at(1.0, lambda: step(n + 1))
        at(max(2.5, secs - 5.5), lambda: step(0))
        at(secs - 0.2, lambda: cg.CGWarpMouseCursorPosition(_Pt(*start)))

    if args.measure:
        samples = []
        t = 3.0
        while t < secs - 0.4:
            at(t, lambda t=t: samples.append((time.monotonic(), proc_sample(os.getpid()), gpu_sample())))
            t += 1.5
        REPORT["measure"] = samples
        if isinstance(w.scene, SW.WebScene):
            # Count frames the page draws: draw calls made while the canvas
            # itself (framebuffer null) is the target, about one per frame.
            count_js = """(() => { if (window.__frames) return; window.__frames = {n: 0, t0: performance.now()};
                const P = WebGL2RenderingContext.prototype;
                for (const name of ['drawArrays', 'drawElements', 'drawArraysInstanced', 'drawElementsInstanced']) {
                  const real = P[name];
                  P[name] = function (...a) {
                    if (this.getParameter(this.FRAMEBUFFER_BINDING) === null) window.__frames.n++;
                    return real.apply(this, a); };
                } })()"""
            read_js = ("JSON.stringify({n: window.__frames.n, secs: (performance.now() - window.__frames.t0) / 1000,"
                       " target: window.beacon.info().fps})")

            def page_js(js, cb=None):
                if w.scene.page is not None:
                    w.scene.page.runJavaScript(js, 0, cb or (lambda _r: None))
            at(3.0, lambda: page_js(count_js))
            at(secs - 0.4, lambda: page_js(read_js, lambda r: REPORT.__setitem__("page_frames", r)))

    # Quit in time for the watchdog, which counts from process start.
    at(min(secs, MAX_SECS - 0.8 - (T0 - started)), app.quit)
    app.exec()
    for c in captures:
        c.wait(timeout=5)

    if args.measure and len(REPORT["measure"]) >= 2:
        # CPU % of one core per process for each interval between samples
        rows = REPORT["measure"]
        per = {}
        for (t1, a, _), (t2, b, _) in zip(rows, rows[1:]):
            before = {p: c for p, _, c, _ in a}
            for p, rss, c, name in b:
                if p in before:
                    per.setdefault((p, name), []).append(100 * (c - before[p]) / (t2 - t1))
        last = {p: rss for p, rss, _, _ in rows[-1][1]}
        # GPU busy time as % of the measured window, over the whole run
        (ta, _, ga), (tb, _, gb) = rows[0], rows[-1]
        gpu_pct = {p: round(100 * (gb.get(p, 0) - ga.get(p, 0)) / 1e9 / (tb - ta), 1) for p in gb}
        REPORT["measure"] = [{"pid": p, "name": name, "rss_mb": round(last[p] / 1024, 1),
                              "cpu_pct": round(sum(v) / len(v), 1),
                              "cpu_pct_each": [round(x, 1) for x in v],
                              "gpu_pct": gpu_pct.get(p, 0.0)}
                             for (p, name), v in per.items()]
        ws = subprocess.run(["pgrep", "-x", "WindowServer"], capture_output=True, text=True).stdout.split()
        if ws:
            REPORT["windowserver_gpu_pct"] = gpu_pct.get(int(ws[0]), 0.0)
        pf = REPORT.get("page_frames")
        pf = REPORT["page_frames"] = json.loads(pf) if isinstance(pf, str) else pf
        if isinstance(pf, dict) and pf.get("secs"):
            pf["fps"] = round(pf["n"] / pf["secs"], 1)
    REPORT["final_scene"] = w.scene_name
    REPORT["window_json"] = (json.loads(B.WINDOW_JSON.read_text())
                             if B.WINDOW_JSON.exists() else None)
    print(json.dumps(REPORT, indent=1))
    sys.stdout.flush()
    os._exit(0)                               # skip WebEngine's slow teardown


if __name__ == "__main__":
    main()

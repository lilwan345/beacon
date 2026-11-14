# Web scenes

Ferro and Heliostat are Beacon scenes drawn by WebGL2 pages rather than by
QPainter. This file is the contract between a page and the host
(`scene_web.py`), how the host works, and what it costs.

## The page contract

A page is one self-contained file, `web/<key>/index.html`, loaded from
`file://` with `?embed=1`. In embed mode:

1. `html` and `body` are fully transparent, margin 0, `overflow: hidden`.
   Only the object, its own light and its own shadow or spill are drawn: no
   mock desktop, controls, captions or background. No network requests.
2. One canvas fills the viewport. The design size is 420 x 420 CSS px; the
   host makes the window 420 x zoom square (zoom 1.0, 1.5 or 2.0 from the
   Size menu), so the page scales its drawing to the viewport and follows
   `resize`. Backing store = CSS size x max(devicePixelRatio, 2), up to about
   1700 px a side. Output is valid premultiplied alpha.
3. `window.beacon` exists once the page can take calls:
   - `beacon.ready` — `true`
   - `beacon.setFleet(list)` — `[{key, state, folder}]`, state one of
     `working | asking | idle | done | confused`, in display order. `[]` means
     resting. Plays the same transitions as the demo; the first call after
     load snaps to each state's settled look. Copes with 0 to 6 entries.
   - `beacon.setAim(dx, dy)` — unit vector (y down) from the window centre
     toward the centre of the screen. Default (-0.7, -0.7).
   - `beacon.setPaused(flag)` — `true` stops all drawing and timers; `false`
     resumes with a redraw.
   - `beacon.info()` — `{state, fps, size: {w, h}, object: {x, y, w, h},
     hits: [{key, x, y, w, h}]}` in CSS px at the current viewport. `object`
     is the solid thing (not its glow); `hits` has one rect per session.
4. The page throttles its own frame rate by state and does no work (or
   nearly none) when resting or settled.
5. Without `?embed=1` the page behaves as the original concept page.

`web/_stub/index.html` implements this with plain shapes. Use it to test the
host, or as a starting point for a new web scene.

## How the host works

**Hosting.** A web scene adds two hooks to the `Scene` interface, `attach`
and `detach`. On `attach` it puts a `QWebEngineView` over the whole Beacon
window: transparent page background, no context menu, no focus, no drops,
JavaScript and WebGL on and everything else off (`SETTINGS` in
`scene_web.py`). The page may only navigate to its own file, and a request
interceptor blocks every URL that is not a file inside `web/`. The default
profile is used; in Qt 6 it is off the record, so nothing is written to
disk. On `detach` (choosing another scene) the view is hidden, taken out
of the window and deleted, and its renderer process exits. The window then
gets a new native window (`Beacon._fresh_native_window`, while it is faded
out): the web scene set `NSWindow.ignoresMouseEvents` by hand, and macOS has
no way back to a window's starting state, in which clicks pass through
transparent pixels. Setting the flag back to NO instead makes the window
take every click in its square, which broke the Lens's and the Doorway's
click-through until restart. On a switch into a web scene the window stays
at opacity 0 until the page is ready and has had 80 ms to draw its first
fleet (at most 1.5 s), so the object fades in like the other scenes. The window's own `paintEvent` draws nothing
for a web scene, and its frame timer runs only while the lens still has to
move (so the bell rings at the same moment as in the lens) or the hover
label springs.

Qt WebEngine needs `AA_ShareOpenGLContexts` before the `QApplication`
exists. `main()` always sets it (it costs nothing until a web view exists)
and imports Qt WebEngine early only if Beacon starts in a web scene. Lens
and Doorway users never load it unless they pick a web scene.

**Mouse.** The window is a 420 pt square that is mostly empty, and a mask
would clip the glow, so a web scene uses no mask. The web view ignores the
mouse (`WA_TransparentForMouseEvents`), so Beacon's own click, drag,
right-click and hover code is unchanged. The NSWindow itself ignores the
mouse (`ignoresMouseEvents`, through pyobjc), so clicks fall through to the
apps underneath, except while the pointer is over the object or a session's
hit rect (plus 4 pt). A timer reads the cursor position every 33 ms when the
pointer is within 160 pt of the window and every 200 ms otherwise, and flips
the flag; it never flips it while a button is held. When the window starts
taking the mouse it hands Beacon one synthetic move, so the hover label
appears even if the pointer stops right there. A moment later macOS
re-checks the window's tracking areas and Qt delivers a Leave although the
pointer has not moved; the scene drops a Leave that arrives while the
pointer is still on the object (a real one comes from the cursor check when
the pointer goes). The hover label often sits over the drawn object, inside
the Beacon window, so its NSWindow is kept one level above Beacon's (1001),
or Beacon's twice-a-second bring-to-front would hide it behind Heliostat's
disc. The rects come from `beacon.info()`, read once the page is ready,
every 150 ms for 3.6 s after each fleet change (Ferro's column climbs for
about 2.2 s, and a click on it must land), after a resize, and every second
while the page reports fps > 0.

The macOS window shadow is turned off while a web scene is attached: it is
computed from the content's alpha, does not follow the animation, and left
a grey ghost of the glow.

**State.** The fleet is the lens's own reading of the sessions: with two or
more sessions, exactly the live lens markers (key order, at most five, an
asking session never left out); with one, that session. A session shows as
asking only once the lens commits to asking (after its one-second arming);
until then it keeps its last look. Tour and Force state send one made-up
session (`~forced`), or none for resting. `setFleet` is called only when
the list changes. Calls made before the page is ready are kept (the latest
of each kind) and sent when it is. Clicks go through `Lens.click_session`
as in the other scenes: a session's hit rect is that session's marker (or
"the lens" when there is only one session), the rest of the object is the
lens, and empty space does nothing. Sound stays in Python.

**Geometry.** `size()` is 420 x 420; Size rescales the window and the page
follows. Ferro's default puts the bottom centre of the vessel on the bottom
edge of the usable screen, centred; a drop within 24 pt of that edge snaps
back onto it. Heliostat's default puts the disc in the bottom-right corner,
16 pt from both edges. Until the page reports where its object is, the
host uses a guess, then re-places the window once if it is still at its
default. The object, not the window, is kept on screen, so the empty
margins may hang off an edge. A Size change keeps the object's anchor
(Ferro: vessel bottom centre; Heliostat: disc bottom-right) in place. Each
web scene saves its position under its own key in `~/.beacon/window.json`
(`{"ferro": {"x": .., "y": ..}}`), next to the lens's and the Doorway's.
`setAim` is sent whenever the window moves.

**Cost.** The page is paused when the window is hidden and while the
displays sleep (NSWorkspace screens-sleep notifications). Each page sets
its own frame rate by state (`info().fps`); see the table below.

**Failure.** If Qt WebEngine can't be imported, or the page file is missing,
the scene can't be created and Beacon starts the lens instead. If the page
fails to load, has no WebGL2, never sets `beacon.ready` within 8 s, or its
renderer dies, the scene prints one line on stderr and the window switches
back to the lens. A GPU reset (sleep and wake, a display plugged in) can
take a page's WebGL context away. Both pages then draw nothing, report
`lost: true` in `info()`, and rebuild everything when the context comes
back; if it is still lost after 3 s, the scene gives up the same way. Either way the lens is remembered as the scene.

## What it costs

**Frame rates the pages draw** (headless Chrome, 840 CSS px at 2x = 1680 px
canvas, frames counted from WebGL draw calls, GPU ms per frame timed with
`readPixels`; 2026-11-14 after the frame-rate fixes):

| state | Ferro | Heliostat |
|---|---|---|
| resting | 0 fps | 0 fps |
| idle | 7.6 fps, 3.3 ms | 21.8 fps (12, and 30 during each glint), 3.1 ms |
| working | 30 fps, 6.1 ms | 30 fps, 3.2 ms (was 60) |
| asking, first 24 s / 90 s | 60 fps, 11.1 ms | 60 fps, 2.6 ms |
| asking, left open | 35 fps after 90 s (30, plus 60 around each flash at the tip) | 30 fps after 24 s (the hold) |
| done, settled | 0 fps | 0 fps |
| confused | 30 fps, 5.4 ms | 30 fps, 3.2 ms (was 39) |

A question can stay open for hours (an asking session only ends when you
answer or the process goes), which is why asking slows down once its
entrance is long over. The look does not change; only the smoothness of the
steady motion. When the last session closes, Ferro keeps drawing at 30 fps
until its light springs have arrived (about 6 s), then stops.

**Process cost, with the screen locked** (`tools/web_harness.py --measure`,
Size large, one session, 2026-11-14 04:10). The screen was locked during
these runs, and every figure, the Lens's too, came out about twice the
unlocked ones below, so compare them only with each other. Old and new
Heliostat working were run back to back: 46.6 % CPU and 40 % GPU at 57 fps
before, 33–35 % CPU and 20–22 % GPU at 29 fps after.

| scene | resting | idle | working | asking (entrance) |
|---|---|---|---|---|
| Lens | 125 MB, 1.3 % | 126 MB, 1.1 % | 129 MB, 47.9 % | 157 MB, 18.4 % |
| Ferro | 421 MB, 2.0 % | 427 MB, 13.3 %, GPU 7 % | 430 MB, 31.9 %, GPU 27 % | 433 MB, 51.4 %, GPU 52 % |
| Heliostat | 422 MB, 1.4 % | 425 MB, 24.6 %, GPU 14 % | 426 MB, 34.1 %, GPU 22 % | 428 MB, 45.0 %, GPU 36 % |

**Process cost, screen unlocked, before the frame-rate fixes** (same
harness, taken by the integration pass):

`tools/web_harness.py --measure`, M4 Pro, built-in display at 2x, Size
large (840 pt window, 1680 px canvas: the same pixel count as Size large on
a 1x display), one session, three 1.5 s intervals after 3 s. Memory and CPU
are summed over the Python process and its `QtWebEngineProcess` helper (Qt
WebEngine runs the GPU work inside the Python process); CPU is % of one
core. GPU is the Python process's share of GPU time (from `ioreg`). fps is
what the page really drew. Each run also has the harness's desk window.

| scene | resting | idle | working | asking | done, settled |
|---|---|---|---|---|---|
| Lens | 123 MB, 0.7 % | 125 MB, 0.7 % | | | |
| Ferro | 423 MB, 1.4 %, 0 fps | 426 MB, 6.2 %, 7 fps, GPU 1 % | 429 MB, 15.1 %, 30 fps, GPU 5 % | 431 MB, 24.8 %, 59 fps, GPU 18 % | 425 MB, 1.6 %, 0 fps |
| Heliostat | 423 MB, 0.9 %, 0 fps | 426 MB, 13.4 %, 21 fps, GPU 4 % | 427 MB, 24.8 %, 59 fps, GPU 13 % | 428 MB, 24.6 %, 59 fps, GPU 14 % | 424 MB, 1.2 %, 0 fps |

Heliostat working now draws half as many frames, so its unlocked figure
should land near Ferro's working (about 15 %); that has not been
re-measured on an unlocked screen yet.

So a web scene adds about 300 MB, of which about 120 MB is the renderer
process and the rest Qt WebEngine's libraries and GPU work in the Python
process. When the page draws nothing (resting, settled done) the web scene
costs 0.2–0.9 % more than the lens, from Qt WebEngine's own threads in the
Python process; the renderer is at 0.0 %. Heliostat's idle runs at about
21 fps by design (12 fps, and 30 fps during each glint). After switching
back to the lens the renderer process exits, but the ~150 MB loaded into
the Python process stays until Beacon restarts. These numbers were taken
with the page versions in `web/` on 2026-11-14 and will move as the pages
change; rerun the harness to update them.

## Checking it on a real screen

```bash
python3 tools/web_harness.py --scene stub --script "0:idle,working 3:asking,working" \
    --shots 2,6 --out /tmp/beacon-frames
python3 tools/web_harness.py --scene ferro --script "0:working" --measure
python3 tools/web_harness.py --scene stub --mouse        # synthesised clicks and a drag
# leaving a web scene must leave the Lens click-through: the "empty corner"
# click must end as desk-click, not be swallowed
python3 tools/web_harness.py --scene heliostat --switch-at 1.5:lens --mouse
```

The harness uses a temporary folder for prefs, window.json and sessions,
places the window on the built-in display, draws a checkerboard "desk"
under it, and quits within 12 s. `--mouse` moves the real pointer (it needs
the Accessibility permission) and only clicks over the harness's own
windows.

# BEACON — a tiny lighthouse for your AI

> When Claude needs you, the beacon turns to you.
> 它需要你时,光会转向你。

<p align="center">
  <img src="assets/states@2x.png" alt="Beacon's six states — working, asking, idle, done, confused, resting" width="860">
</p>

A small dark glass lens, 112 pt across, that floats above all your windows
(even fullscreen apps) and mirrors your **Claude Code** state in real time.
Inside it, one lighthouse stands on a low rock at sea at night. Not a pet and
not a dashboard — **a calm object you read from the corner of your eye**.

| Claude Code | In the lens |
|---|---|
| **working** | a near-black navy night; a soft white beam sweeps round once every 6 s |
| **asking** | **black; the beam swings round, settles facing you, and lays an amber path of light across the water toward you. One bell.** |
| **idle** | dark slate; one steady lamp and a crisp horizon. Completely still |
| **done** | a crisp silver dawn along the horizon for a few seconds |
| **confused** | a thin grey fog; the lamp stutters for a moment, then holds dim |
| **resting** | no session open: lamp off, a few fixed stars, the lens dims and shrinks a little |

### The moment that matters — *asking*

When Claude hits a question or a permission prompt, the beam stops sweeping,
swings round and **settles facing you** on a spring, the lamp's halo tightens
and heats up, and an amber path of light unrolls across the water straight
down to you. The bezel warms right under it, and a ship's bell rings once, at
the moment the beam faces you. Then it is still. No pulsing, no breathing, no
repeating sound — just a faint shimmer on the water until you answer.

<p align="center">
  <img src="assets/asking@2x.png" alt="The asking state — the beam turns to you and lays an amber path across the water" width="440">
</p>

### Several sessions at once — markers on the bezel

With two or more Claude Code sessions open, each one gets a small capsule
marker set into the lower arc of the bezel: a white capsule while it works, a
short dim dot while it waits for you, amber when it needs you. The lens still
shows the overall state; the markers tell you **which** session it is. When
one starts asking, the whole row turns like a bezel ring until its marker
sits at 6 o'clock, right under the amber path, so beam, path and marker all
point the same way. **Hover** a marker to see its folder, **click** it to jump
straight to that session's terminal.

<p align="center">
  <img src="assets/fleet@2x.png" alt="Three sessions as markers on the bezel; the asking one sits at 6 o'clock under the light path, with its hover label" width="560">
</p>

### Scenes — Lens or Doorway

The lens is one look. **Scene ▸ Doorway** in the menu-bar menu swaps it for
a second one, live, with a short fade: a matte black slab of wall set flush
into the right (or, after a drag, left) edge of the screen, with one plain
door per session. You read it like a quiet house at night, by the light
under each door: a bright line and drifting shadows while Claude works, a
dimmer line when it's idle, the door left a crack open when a turn is done,
ajar and dark on an error. When Claude needs you, that door swings open
toward you and the doorway fills with amber light, landing on the same
moment as the bell. Same states, same arming, same clicks; only the look
changes. The choice is remembered, and Size works for both.

<p align="center">
  <img src="assets/doorway/states@2x.png" alt="The Doorway scene's six states — working, asking, idle, done, confused, resting" width="860">
</p>

Each scene is a small object (`Scene` in `beacon.py`) that owns its window
size, click mask, screen position, drawing and hit areas, so the state logic
(`Lens`) never changes for a new look. The Doorway lives in
`scene_doorway.py`.

### Web scenes — Ferro and Heliostat

Two more looks in the same Scene menu are drawn by WebGL2 pages instead of
QPainter. **Ferro** is a pool of black ferrofluid in a basalt vessel sitting
on the bottom edge of the screen; when Claude needs you it climbs into a
spire that turns to face you and flashes gold. **Heliostat** is a round
instrument of hexagonal mirrors in the bottom-right corner; when Claude
needs you every mirror tips dark, then they turn back from the rim inward
until the centre one aims the sun at you. One magnet (Ferro) or one slice
of the disc (Heliostat) per session. Clicks, hover labels, the bell, Size
and dragging work as in the other scenes.

The pages live in `web/ferro/` and `web/heliostat/` and run in a transparent
Qt WebEngine view inside the Beacon window (`scene_web.py`), so they need
PySide6 with Qt WebEngine (the normal `pip install PySide6` includes it).
They cost more than the lens: about 300 MB more memory (about 420 MB in all
against the lens's 125 MB; some 150 MB of it stays loaded until Beacon
restarts, even after you go back to the lens), 6–13 % of one core when
idle, and roughly 15–25 % while working or during a question's
entrance, where the lens uses about 1 % at rest (measured on an M4 Pro
MacBook at Size large; details in [docs/WEB_SCENES.md](docs/WEB_SCENES.md)).
A question left open slows to about 30 fps after its entrance. Choosing
Lens or Doorway again drops the page. If Qt WebEngine or WebGL2 is missing,
or a page fails to load, Beacon prints one line and goes back to the lens.
Design rule 5 below (all light clipped to the object) is the lens's and the
Doorway's; the web scenes keep their glow, which is why they are allowed to
spill outside the object.

## Design

1. **The metaphor is the function.** A lighthouse exists to signal
   "you're needed here." The asking moment isn't an emote — it's the
   building doing the one thing lighthouses do: it turns its light on you.
2. **Black first, one accent.** Every state is a near-black night; amber
   means *asking* and appears nowhere else. Each state differs from every
   other in at least two of brightness, the shape of the light and the kind
   of motion, never by colour alone, so idle vs resting and working vs idle
   read in peripheral vision.
3. **Calm.** Idle and resting don't move at all (and cost no CPU: drawing
   stops). Asking settles and goes still. States crossfade over 1.2 s, and
   motion is springs settling, never a loop.
4. **Never a false alarm.** Asking has to hold for a full second before the
   lens reacts, so a prompt that resolves itself plays nothing. Asking again
   within 30 s is a quiet entrance with no bell, and there is never more than
   one bell a minute. A question stops calling as soon as you approve it (the
   approved command starts), click it, or its Claude Code process quits.
5. **Light-background safety by construction.** Every glow is clipped to the
   glass or the bezel. The only thing outside the object is a faint black
   shadow, so it looks right over a white page, a dark terminal or a busy
   wallpaper (a test checks every state for this).
6. **Reads your real agent state.** A small Claude Code hook
   (`hooks/beacon_hook.py`) writes one JSON file per session to
   `~/.ai-desktop-toy/sessions/`; Beacon aggregates across concurrent
   sessions: asking is sticky, a transcript-freshness guard kills false
   "asking", and priority runs asking > confused > working > done > idle >
   resting. Every rule and timeout is in [docs/STATE_RULES.md](docs/STATE_RULES.md).
7. **Precision over recall.** Only a real permission prompt or a question to
   you becomes *asking*, and only an API error ending the turn becomes
   *confused*; a failing test or an idle reminder never cries wolf. One false
   alarm and an ambient tool gets closed for good.

## Run

**Requires:** macOS · Python 3.9+ · PySide6 and pyobjc (`pip install -r requirements.txt`)

```bash
python3 hooks/install.py   # once: registers the hook in ~/.claude/settings.json
./run.sh                   # or: python3 beacon.py
```

The installer backs up `settings.json` first, leaves your other hooks alone,
and is safe to re-run (`--dry-run` to preview, `--uninstall` to remove). New
Claude Code sessions pick the hook up. If other hooks already write
`~/.ai-desktop-toy/sessions/`, it leaves them in charge and changes nothing.
To try it safely first: `python3 hooks/install.py --dry-run --settings <a copy>`.

- **Drag** to move (position persists to `~/.beacon/window.json`). It
  starts in the bottom-right corner
- **Click the lens** to jump to the session that needs you. With exactly one
  session open, it jumps to that one; otherwise, when nothing is asking, a
  click does nothing at all. **Click a marker** to jump to that session.
  Clicking a session that needs you also tells Beacon you're on your way, so
  the amber goes out
- **Hover a marker** to see its folder name and state. The row holds still
  while your pointer is near, so a click lands on the marker you aimed at
- **Menu-bar icon** (a small monochrome ring that mirrors the state; the
  reliable controls, since an accessory window never gets key focus on
  macOS): Show/Hide · Live · **Tour** (cycles all six states, 6 s each) ·
  **Force state** submenu · **Sound** (alerts only — the default, one bell
  when Claude needs you · all — plus a soft chime when a turn is done · off;
  remembered) · Quit. The current mode is ticked
- Keys (`1-6` force working, asking, idle, done, confused, resting; `0` live,
  `T` tour, `ESC` hide) exist but only work where the window can take focus

## Stopping it

```bash
pkill -f beacon.py
```

## Files

```
beacon.py   everything: state detection, sound synth, palettes, the lens
            animation, renderer, widget. Stdlib + PySide6 (+ pyobjc on macOS
            to float above all).
scene_web.py  hosts the web scenes (Ferro, Heliostat) in a Qt WebEngine view
web/        the scene pages: ferro/, heliostat/, and _stub/ (a plain stand-in
            page for tests and tools/web_harness.py)
docs/       STATE_RULES.md — what triggers each state, and every timeout
            WEB_SCENES.md — the page contract and how the host works
hooks/      beacon_hook.py (the Claude Code hook, stdlib only) + install.py
run.sh      launcher
tools/      render_shots.py — regenerates the README images offscreen
            (--compare DIR also writes the design-review frames)
            bench_render.py — measures the cost of a frame (about 1 ms)
            web_harness.py — runs one scene alone on the built-in display
            for a few seconds with made-up sessions, saves frames, exits
tests/      headless tests: detection, markers, clicks, the asking entrance,
            sound, glow safety, hook, installer (pytest)
assets/     the rendered state images
~/.beacon/  its own prefs + generated sounds (where it writes; a click on a
            VS Code session also writes ~/.ai-desktop-toy/focus_request.json)
```

Run the tests with `QT_QPA_PLATFORM=offscreen python3 -m pytest tests/`
(needs `pip install pytest`).

## If this were a real product (next)

- The question itself in the hover label ("Bash: npm run build"). That means
  writing command text to disk, so it needs secrets stripped out first.
- A light-mode bezel for people who keep a white desktop.

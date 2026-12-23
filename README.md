# BEACON, a tiny lighthouse for your AI

> When Claude needs you, the beacon turns to you.
> 它需要你时,光会转向你。

[![tests](https://github.com/lilwan345/beacon/actions/workflows/tests.yml/badge.svg)](https://github.com/lilwan345/beacon/actions/workflows/tests.yml)
![macOS](https://img.shields.io/badge/platform-macOS-lightgrey)
![Python](https://img.shields.io/badge/python-3.9%2B-3776ab)
![PySide6](https://img.shields.io/badge/UI-PySide6-41cd52)
[![MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

<p align="center">
  <img src="assets/demo.gif" alt="Beacon: a white beam sweeps while Claude works, then the light turns amber and faces you" width="480">
</p>

When Claude Code stops to ask you something it just waits, and if you're in
another window you might not notice for a while. Beacon is a little lighthouse
in a black glass lens that floats above all your windows (even fullscreen
apps) and shows what your agent is doing. When the agent needs you, the light
turns toward you.

<p align="center">
  <img src="assets/states@2x.png" alt="Beacon's six states: working, asking, idle, done, confused, resting" width="860">
</p>

| Claude Code | In the lens |
|---|---|
| **working** | a dark navy night, a soft white beam sweeps round every 6 seconds |
| **asking** | **black. The beam swings round to face you and lays an amber path across the water, and a ship's bell rings once** |
| **idle** | one steady lamp and a clear horizon, completely still |
| **done** | a silver dawn along the horizon for a few seconds |
| **confused** | thin grey fog, the lamp stutters and then holds dim |
| **resting** | no session open. Lamp off, a few stars, and the lens dims a little |

### The moment that matters: *asking*

When Claude hits a question or a permission prompt, the beam stops sweeping
and **turns to face you**. The lamp heats up, an amber path of light runs
across the water straight down to you, and the bell rings once. Then it just
stays like that until you answer. Which is kind of exactly what lighthouses
are for.

<p align="center">
  <img src="assets/asking@2x.png" alt="The asking state: the beam turns to you and lays an amber path across the water" width="440">
</p>

### A few sessions at once

If you have two or more Claude Code sessions going, each one gets its own
little marker on the rim: white while it works, a dim dot while it waits for
you, amber when it needs you. The lens still shows the overall state and the
markers tell you **which** session it is. When one starts asking, the row turns
until its marker sits right under the light. **Hover** a marker to see its
folder, **click** it to jump to that session's terminal.

<p align="center">
  <img src="assets/fleet@2x.png" alt="Three sessions as markers on the rim, the asking one right under the light with its label" width="560">
</p>

### Other looks

The lens is the default. The **Scene** menu has three more, and they all follow
the same rules, sounds and clicks:

- **Doorway**, a black slab on the edge of the screen with one door per
  session. When Claude needs you, that door swings open and the light spills
  out.
- **Ferro**, a pool of black ferrofluid that climbs into a spire and turns to
  you.
- **Heliostat**, a disc of small mirrors that aims the sun at you.

Ferro and Heliostat are WebGL pages, so they're heavier: about 300 MB more
memory than the lens. Numbers are in [docs/WEB_SCENES.md](docs/WEB_SCENES.md).

<p align="center">
  <img src="assets/doorway/states@2x.png" alt="The Doorway scene's six states" width="860">
</p>

## How it works

```mermaid
flowchart LR
    A["Claude Code<br/>lifecycle events"] -- "event JSON on stdin" --> B["hooks/beacon_hook.py"]
    B -- "one file per session,<br/>atomic write" --> C["~/.ai-desktop-toy/sessions/*.json"]
    C -- "polled" --> D["effective state per session<br/>(staleness windows +<br/>transcript-freshness guard)"]
    D -- "asking > confused > working<br/>> done > idle > resting" --> E["light in the lens +<br/>one marker per session"]
```

The hook only uses Python's standard library, prints nothing and always exits
0, so even if it has a bug it can't get in Claude's way. Each session's raw
state gets turned into an *effective* one. A "working" file with no new
activity fades to idle. An "asking" file keeps counting until the transcript
shows that question was answered, or you click it, or that session closes.
Every rule and timeout is in [docs/STATE_RULES.md](docs/STATE_RULES.md).

## Why it looks like this

1. **The metaphor is the function.** A lighthouse is literally there to say
   "you're needed here". So the asking moment isn't a cute animation, it's the
   building doing its one job.
2. **Black first, one color.** Every state is a dark night, and amber only ever
   means Claude needs you. The states also differ in shape and motion, so you
   can tell them apart without relying on color.
3. **Calm.** It's an object, not a pet. Idle and resting don't move at all, and
   asking settles and goes still. You glance at it from the corner of your eye
   and it never begs for attention.
4. **Safe on light backgrounds.** Every glow in the lens stays on the glass or
   the rim. Nothing bright ever touches your wallpaper, so it can't leave a
   halo on a white page.
5. **Precision over recall.** Only a real permission prompt or a question to
   you counts as *asking*, and only an API error that ends the turn counts as
   *confused*. A failing test or an idle reminder never sets it off. One false
   alarm and people close an ambient tool for good. A prompt also has to hold for
   a full second before the light turns.

## Run

**You need:** macOS · Python 3.9+ · PySide6 and pyobjc (`pip install -r requirements.txt`)

```bash
python3 hooks/install.py   # once: registers the hook in ~/.claude/settings.json
./run.sh                   # or: python3 beacon.py
```

The installer backs up `settings.json` first, doesn't touch your other hooks
and is fine to run more than once (`--dry-run` to preview, `--uninstall` to
remove it). New Claude Code sessions pick up the hook. If some other hook is
already writing `~/.ai-desktop-toy/sessions/`, it leaves that one in charge and
changes nothing.

- **Drag** it to move it (the position gets saved in `~/.beacon/window.json`)
- **Click the lens** to jump to the session that needs you. **Click a marker**
  to jump to that one instead. If nothing is asking and you have a few sessions
  open, a click does nothing
- **Menu-bar icon** (a small ring) is the reliable way to control it, because on
  macOS an accessory window never gets keyboard focus: Show/Hide · Live ·
  **Tour** (cycles through all six states, 6s each, so you can watch the whole
  thing hands-free) · **Force state** · **Scene** · **Size** · **Sound** (alerts
  only · all · off, it remembers) · Quit. The current mode has a check mark
- Keys (`1-6` force, `0` live, `T` tour, `ESC` hide) exist but they only work
  where the window can get focus

## Stopping it

```bash
pkill -f beacon.py
```

## Files

```
beacon.py         state detection, sound, the lens and the window
scene_doorway.py  the Doorway look
scene_web.py      runs the WebGL looks in a Qt WebEngine view
web/              the WebGL pages: ferro/, heliostat/
hooks/            beacon_hook.py (the Claude Code hook, stdlib only) + install.py
docs/             STATE_RULES.md and WEB_SCENES.md
tools/            render_shots.py regenerates the README images offscreen
tests/            headless tests (pytest)
assets/           the rendered images
run.sh            launcher
~/.beacon/        its own prefs + generated sounds. A click on a VS Code session
                  also writes ~/.ai-desktop-toy/focus_request.json
```

Run the tests with `QT_QPA_PLATFORM=offscreen python3 -m pytest tests/` (needs
`pip install pytest`). The 258 tests don't need a screen. They cover state
detection, the false-alarm guard, markers and clicks, all the looks, the hook,
and that the installer keeps a backup, can run twice safely and uninstalls
cleanly. CI runs them on every push, except two exact pixel comparisons that only
run on a Mac.

## If I keep going

- Show the question itself when you hover, like "Bash: npm run build". That
  means writing command text to disk, so secrets would have to come out first.
- A light rim for people who keep a white desktop.

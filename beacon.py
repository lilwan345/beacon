#!/usr/bin/env python3
"""BEACON — a small lighthouse lens for your AI agent.

A dark glass lens, 112 pt across, floats above your windows (even full-screen
ones). Inside it one lighthouse stands on a low rock at sea at night, and the
scene mirrors your Claude Code state, read from the small JSON files Claude
Code hooks write to ~/.ai-desktop-toy/sessions/ (hooks/beacon_hook.py;
`python3 hooks/install.py` sets them up).

    working   a near-black navy night; a soft white beam sweeps once every 6 s
    asking    black; the beam swings round, settles facing you on a spring,
              and lays an amber path of light across the water toward you.
              One bell. Then it is still, apart from a faint shimmer.
    idle      dark slate; one steady lamp and a crisp horizon. Completely still
    done      a crisp silver dawn band along the horizon, for a few seconds
    confused  a thin grey fog; the lamp stutters for 2.5 s, then holds dim
    resting   no session open: lamp off, a few fixed stars, the lens dims

With 2+ sessions open, each one gets a small capsule marker on the lower arc
of the bezel. The asking session's marker turns to 6 o'clock, right under the
amber path, so beam, path and marker all point the same way.

Design rules (the detection rules are in docs/STATE_RULES.md):
  * One accent colour. Amber means "asking" and appears nowhere else.
  * Black first. Each state differs from every other in at least two of
    brightness, shape of the light and motion, never by hue alone.
  * Nothing luminous leaves the object: light is clipped to the glass and the
    bezel, and the only pixels outside the bezel are a faint black shadow.
  * Calm: idle and resting do not move at all, and asking is still once it
    has settled. No pulsing, no breathing, no repeating sound.

Click a marker to jump to that session's terminal. Click the lens to jump to
the session that needs you (or the only one there is). Drag to move.

The lens is one scene. Scene > Doorway in the menu swaps in a second look
from scene_doorway.py (a slab of wall with one door per session) that runs
on the same state logic; see the "scenes" section below. Ferro and
Heliostat are two more scenes drawn by WebGL2 pages in web/, hosted by
scene_web.py (docs/WEB_SCENES.md).
Keys (when focused): 1-6 force a state, 0 live, T tour, Esc hide.

Self-contained: stdlib + PySide6 (+ pyobjc on macOS). Writes to ~/.beacon/,
plus ~/.ai-desktop-toy/focus_request.json when you click a VS Code session.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave as wavemod
from dataclasses import dataclass, field
from datetime import datetime
from math import sin, cos, pi, exp, sqrt
from pathlib import Path
from typing import Callable, Iterator, Optional

from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, QRect
from PySide6.QtGui import (
    QPainter, QColor, QBrush, QPen, QLinearGradient, QRadialGradient,
    QConicalGradient, QPainterPath, QFont, QFontDatabase, QFontMetricsF,
    QPixmap, QIcon, QImage, QRegion, QAction, QActionGroup, QGuiApplication,
    QPolygonF, QCursor,
)
from PySide6.QtWidgets import QApplication, QWidget, QSystemTrayIcon, QMenu

if __name__ == "__main__":
    # Scenes in other files `import beacon`: make that this very module, not
    # a second copy of it (run.sh starts Beacon as `python3 beacon.py`).
    sys.modules.setdefault("beacon", sys.modules[__name__])

# ---------------------------------------------------------------- paths / geo
SESSIONS_DIR = Path.home() / ".ai-desktop-toy" / "sessions"   # shared truth
HOME = Path.home() / ".beacon"
SOUND_DIR = HOME / "sounds"
WINDOW_JSON = HOME / "window.json"
PREFS_JSON = HOME / "prefs.json"

# Everything is in points (pt), Qt's logical pixels.
WIN = 150                    # the window is WIN x WIN pt and never resizes
W = H = WIN                  # (older tools size their images from W and H)
CX, CY = 75.0, 74.0          # centre of the object inside the window
R_OUT = 56.0                 # outer edge of the bezel: the object is 112 pt across
R_FACE = 55.25               # bezel face; the last 0.75 pt outside it is a dark hairline
R_MARK = 52.4                # centre line of the session markers
R_GROOVE = 49.5              # black groove between bezel and glass (48.5 .. 49.5)
R_GLASS = 48.5               # the glass: the whole scene lives inside this circle
MASK_R = 64.6                # click mask: R_MARK x 1.07 (peak of the asking pop) + 8 + 0.5
NEAR_R = R_OUT + 8           # pointer this close to the centre freezes the marker row

# Scene geometry, in units of R_GLASS, relative to the lens centre, y down.
HOR = 0.14                   # horizon
TOWER_TOP, TOWER_BASE = -0.33, 0.125
TOWER_W_BOT, TOWER_W_TOP = 0.16, 0.105
LANTERN_TOP = TOWER_TOP - 0.11          # -0.44
LAMP_Y = TOWER_TOP - 0.055              # -0.385, the lamp centre

STATES = ["working", "asking", "idle", "done", "confused", "resting"]

# ------------------------------------------------------------------ detection
# One JSON file per Claude Code session: {"state", "ts", "transcript", ...},
# written by hooks/beacon_hook.py (or an older script that shares the folder).
# Each file's raw state becomes an *effective* state using timeouts and the
# session's transcript (Claude Code's running .jsonl log). The plain-English
# version of every rule below is docs/STATE_RULES.md; keep the two in sync.
#
#   resting   no live session at all (the overall state when nothing is left)
#   idle      a session is open but nothing is happening
#   working / asking / done / confused   as the hook reported, with guards
SESSION_STATES = ("idle", "working", "asking", "done", "confused")

ANSWER_GRACE_SEC = 0.5        # a transcript message this long after an event = a reply
EVENT_STALE_SEC = 6.0         # "done" / "confused" show this long, then idle
WORKING_QUIET_SEC = 120.0     # working, but no event or transcript write for this long -> idle
TOOL_RUNNING_SEC = 600.0      # ...unless a tool is running (Bash may take up to 10 min)
ASKING_STALE_SEC = 86400.0    # an unanswered question is dropped after a day
SESSION_STALE_SEC = 7200.0    # Beacon-hook file with no activity for 2 h = crashed session
LEGACY_STALE_SEC = 1800.0     # older-script file (never deleted on exit): live for 30 min
TRANSCRIPT_TAIL_BYTES = 65536 # how much of the end of a transcript we read
INTERRUPT_MARK = "[Request interrupted by user"   # what Claude Code logs on Esc

_PRIORITY = {"asking": 3, "confused": 2.5, "working": 2, "done": 1.5,
             "idle": 1, "resting": 0}

# Caches so a poll every 0.5 s stays cheap: a file is only re-read when its
# (inode, mtime, size) changes. The hook replaces files atomically, so every
# write gives a new inode.
_record_cache: dict = {}      # session file path -> (signature, record or None)
_tail_cache: dict = {}        # transcript path   -> (signature, (last_msg_ts, interrupted))
_tail_lines: dict = {}        # transcript path -> (signature, the tail's lines)
_answered: dict = {}          # session key -> id of the waiting call whose result was seen


def _signature(st: os.stat_result) -> tuple:
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _valid_record(d) -> Optional[dict]:
    """The record if it looks like a session file, else None.

    Extra fields are fine (other tools add their own). Fields added later
    ("project", "event", "pid") may be missing in files from older hooks.
    """
    if not isinstance(d, dict) or d.get("state") not in SESSION_STATES:
        return None
    try:
        ts = float(d["ts"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(ts):
        return None
    rec = dict(d)
    rec["ts"] = ts
    transcript = rec.get("transcript")
    rec["transcript"] = transcript if isinstance(transcript, str) else ""
    cwd = rec.get("cwd") if isinstance(rec.get("cwd"), str) else ""
    if not isinstance(rec.get("project"), str) or not rec.get("project"):
        rec["project"] = os.path.basename(cwd.rstrip("/")) if cwd else ""
    return rec


def _read_records() -> list:
    """Every valid session record in SESSIONS_DIR, re-reading only changed files."""
    try:
        entries = [e for e in os.scandir(SESSIONS_DIR)
                   if e.name.endswith(".json") and not e.name.startswith(".")]
    except OSError:                                  # folder missing or unreadable
        _record_cache.clear()
        return []
    records, seen = [], set()
    for entry in entries:
        try:
            sig = _signature(entry.stat())
        except OSError:
            continue
        seen.add(entry.path)
        cached = _record_cache.get(entry.path)
        if cached is None or cached[0] != sig:
            try:
                with open(entry.path, encoding="utf-8") as f:
                    rec = _valid_record(json.load(f))
            except (OSError, ValueError):            # ValueError covers bad JSON
                rec = None
            cached = (sig, rec)
            _record_cache[entry.path] = cached
        if cached[1] is not None:
            rec = dict(cached[1])                    # callers may modify their copy
            rec["_key"] = str(rec.get("session") or Path(entry.path).stem)
            records.append(rec)
    for path in list(_record_cache):                 # forget deleted files
        if path not in seen:
            del _record_cache[path]
    return records


def _parse_iso(stamp) -> Optional[float]:
    """'2026-11-13T02:11:43.002Z' -> epoch seconds, or None."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _is_interrupt(entry: dict) -> bool:
    """True for the user-side line Claude Code writes when you press Esc.

    Only the message's own text counts, never a tool result, so a command
    that merely prints this phrase can't fake an interrupt.
    """
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.startswith(INTERRUPT_MARK)
    if isinstance(content, list):
        return any(isinstance(b, dict) and b.get("type") == "text"
                   and str(b.get("text", "")).startswith(INTERRUPT_MARK)
                   for b in content)
    return False


def _transcript_tail(path: str, st: os.stat_result) -> tuple:
    """(time of the last user/assistant message, time of the last user-type
    line, was the last message an Esc interrupt?).

    Reads only the end of the file, and only when the file has changed.
    Bookkeeping lines (titles, modes, snapshots) are skipped: they get written
    at odd times and say nothing about whether you answered. A time is None
    if no such line is found in the tail.
    """
    sig = _signature(st)
    cached = _tail_cache.get(path)
    if cached and cached[0] == sig:
        return cached[1]
    last_msg, last_user, interrupted = None, None, False
    try:
        with open(path, "rb") as f:
            f.seek(max(0, st.st_size - TRANSCRIPT_TAIL_BYTES))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    _tail_lines[path] = (sig, lines)
    found_msg = False
    for line in reversed(lines):                     # newest first
        try:
            entry = json.loads(line)
        except ValueError:                           # e.g. the cut-off first line
            continue
        if not isinstance(entry, dict) or entry.get("type") not in ("user", "assistant"):
            continue
        if not found_msg:                            # the newest message of either kind
            found_msg = True
            last_msg, interrupted = _parse_iso(entry.get("timestamp")), _is_interrupt(entry)
        if entry.get("type") == "user":              # the newest user-type line
            last_user = _parse_iso(entry.get("timestamp"))
            break
    result = (last_msg, last_user, interrupted)
    _tail_cache[path] = (sig, result)
    return result


def _has_tool_result(path: str, st: os.stat_result, tool_id: str) -> bool:
    """True if the end of the transcript holds the result of this tool call:
    the one thing that proves the call that was waiting for you got its
    answer. Other user-type lines (results of other calls, notices from
    background agents) say nothing about it."""
    if not tool_id:
        return False
    _transcript_tail(path, st)                       # reads the tail if it changed
    cached = _tail_lines.get(path)
    if not cached or cached[0] != _signature(st):
        return False
    marks = ('"tool_use_id":"%s"' % tool_id, '"tool_use_id": "%s"' % tool_id)
    return any('"type":"user"' in line.replace('"type": "user"', '"type":"user"')
               and (marks[0] in line or marks[1] in line) for line in cached[1])


# ----- is the session's Claude Code process still running?
def _session_pid(rec: dict) -> Optional[int]:
    """The pid of the Claude Code process behind a session file, if the file
    says. Beacon's hook writes "pid"; the older script writes "ppids", a
    comma list of ancestors whose first entry is Claude Code."""
    raw = rec.get("pid")
    if raw is None and isinstance(rec.get("ppids"), str):
        raw = rec["ppids"].split(",")[0]
    try:
        pid = int(raw)
    except (TypeError, ValueError):
        return None
    return pid if pid > 1 else None


def _pid_alive(pid: int) -> bool:
    """True if a process with this pid exists (signal 0 only checks)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:                                  # e.g. it exists but is not ours
        return True
    return True


# ----- has a permission prompt been approved?
# Approving a prompt writes nothing anywhere until the approved command ends:
# no hook event and no transcript line. For Bash, the command you approved is
# a new child process of Claude Code, started through Claude Code's shell
# snapshot, so its arrival is the only sign you have answered. Listing
# processes takes 30-40 ms, so it runs in a background thread and never
# stalls a frame. If Claude Code ever starts commands differently, this
# simply finds nothing and asking ends at the PostToolUse event as before.
BASH_TOOL_MARK = "/shell-snapshots/"
PS_REFRESH_SEC = 1.5


def _etime_seconds(etime: str) -> int:
    """ps elapsed time '[[dd-]hh:]mm:ss' -> seconds."""
    days, _, rest = etime.rpartition("-")
    secs = 0
    for part in rest.split(":"):
        secs = secs * 60 + int(part)
    return secs + (int(days) * 86400 if days else 0)


class _CommandWatch:
    """A list of the Bash commands Claude Code is running, refreshed in the
    background at most every PS_REFRESH_SEC while someone asks for it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._rows: list = []        # (Claude Code pid, start time) per command
        self._taken = 0.0            # when the list was made
        self._running = False

    def started_after(self, pid: int, ts: float) -> bool:
        """True if Claude Code `pid` started a Bash command after `ts`.
        ps reports whole seconds, so a command must start a full second
        after the prompt to count: one already running never does."""
        self._refresh_soon()
        with self._lock:
            return self._taken > ts and any(p == pid and start >= ts + 1.0
                                            for p, start in self._rows)

    def _refresh_soon(self) -> None:
        with self._lock:
            if self._running or time.time() - self._taken < PS_REFRESH_SEC:
                return
            self._running = True
        threading.Thread(target=self._refresh, daemon=True).start()

    def _refresh(self) -> None:
        now, rows = time.time(), []
        try:
            out = subprocess.run(["ps", "-A", "-o", "ppid=,etime=,command="],
                                 capture_output=True, text=True, timeout=2).stdout
            for line in out.splitlines():
                parts = line.split(None, 2)
                if len(parts) == 3 and BASH_TOOL_MARK in parts[2]:
                    rows.append((int(parts[0]), now - _etime_seconds(parts[1])))
        except (OSError, ValueError, subprocess.SubprocessError):
            rows = []
        with self._lock:
            self._rows, self._taken, self._running = rows, now, False


_commands = _CommandWatch()


def _approval_may_show(ask: Optional[dict], rec: dict) -> bool:
    """May a newly started Bash command be read as "you approved the prompt"?

    Only when the thing waiting is a Bash permission prompt and no subagent
    is running. A question to you is never answered by a command starting,
    and a background agent's command would look exactly like an approved one.
    Files that don't say what is waiting (older hooks) keep the old reading.
    """
    if ask is None:
        return True
    return str(ask.get("tool") or "") == "Bash" and not rec.get("agents")


def _effective_state(rec: dict, now: float) -> Optional[str]:
    """What one session file means right now, or None if it is not live."""
    state, ts = rec["state"], rec["ts"]
    age = now - ts
    if age > ASKING_STALE_SEC:                       # long dead: skip the stat
        return None
    pid = _session_pid(rec)
    if pid is not None and not _pid_alive(pid):
        return None                                  # Claude Code has quit or crashed

    # What the transcript tells us (all optional: older files may lack it).
    tmtime, last_msg, last_user, interrupted = 0.0, None, None, False
    if rec["transcript"]:
        try:
            st = os.stat(rec["transcript"])
            tmtime = st.st_mtime
            last_msg, last_user, interrupted = _transcript_tail(rec["transcript"], st)
        except OSError:
            pass
    # An answer to a prompt always writes a user-type line (the tool result,
    # or the interrupt text). Claude's own lines can keep streaming in after a
    # prompt opens, so they never count as an answer.
    answered = last_user is not None and last_user > ts + ANSWER_GRACE_SEC
    interrupted = interrupted and answered           # Esc pressed after this event
    # When the hook says WHICH call is waiting, only that call's own result
    # (or Esc) is an answer. Without this, anything a background agent or a
    # neighbouring tool call writes would end the question before you saw it.
    ask = rec.get("ask") if isinstance(rec.get("ask"), dict) else None
    ask_id = str(ask.get("id") or "") if ask else ""
    if state == "asking" and ask_id:
        key = str(rec.get("_key") or rec.get("session") or "")
        got_result = _answered.get(key) == ask_id    # seen once: it stays answered
        if not got_result and rec["transcript"]:
            try:
                got_result = _has_tool_result(rec["transcript"], os.stat(rec["transcript"]), ask_id)
            except OSError:
                pass
            if got_result:                           # the result will scroll out of the tail
                _answered[key] = ask_id
        answered = got_result or interrupted
    # Two kinds of "recent": any write at all keeps the session alive, but only
    # a real message (or an event) counts as work. Claude Code also appends
    # bookkeeping lines to an open, waiting session.
    last_activity = max(ts, tmtime)
    last_work = max(ts, last_msg if last_msg is not None else tmtime)
    # Is the session still open? Beacon's own hook deletes the file on
    # SessionEnd, so its files only need a long crash timeout. Files from
    # older scripts are never deleted, so they get a shorter one.
    has_event = bool(rec.get("event"))
    stale_after = SESSION_STALE_SEC if has_event else LEGACY_STALE_SEC

    if state == "asking":
        if not answered:
            if pid is None:
                # Nothing proves the session is still open: give it no longer
                # than any other quiet session.
                return "asking" if now - last_activity <= stale_after else None
            if _approval_may_show(ask, rec) and _commands.started_after(pid, ts):
                return "working"                     # approved: the command runs
            return "asking"                          # still waiting for you
        state = "working"                            # answered: judge it as work
    if state == "working":
        if interrupted:
            eff = "idle"                             # Esc: no Stop event will come
        else:
            # A tool may run for minutes. Older-script files don't say which
            # event wrote them, so they always get the long allowance.
            tool_may_run = rec.get("event") == "PreToolUse" or not has_event
            limit = TOOL_RUNNING_SEC if tool_may_run else WORKING_QUIET_SEC
            eff = "working" if now - last_work <= limit else "idle"
    elif state in ("done", "confused"):
        eff = state if age <= EVENT_STALE_SEC else "idle"
    else:
        eff = "idle"

    if now - last_activity > stale_after:
        return None
    return eff


def _effective_states(now: float) -> Iterator[tuple]:
    """(effective state, record) for every live session."""
    records = _read_records()
    in_use = {rec["transcript"] for rec in records}
    for path in list(_tail_cache):                   # forget transcripts no file names
        if path not in in_use:
            del _tail_cache[path]
            _tail_lines.pop(path, None)
    keys = {rec["_key"] for rec in records}
    for key in list(_answered):                      # forget sessions that have gone
        if key not in keys:
            del _answered[key]
    for rec in records:
        eff = _effective_state(rec, now)
        if eff is not None:
            yield eff, rec


def detect_state() -> str:
    """The overall state right now (a shorthand used by the tests)."""
    return overall_state(live_sessions())


def live_sessions(now: Optional[float] = None) -> list:
    """Every live session record (+ 'effective_state'), ordered by session key."""
    now = time.time() if now is None else now
    recs = []
    for eff, d in _effective_states(now):
        r = dict(d)
        r["effective_state"] = eff
        recs.append(r)
    return sorted(recs, key=lambda r: r["_key"])


def overall_state(fleet: list) -> str:
    """The highest-priority state among present sessions; resting if none."""
    if not fleet:
        return "resting"
    return max((r["effective_state"] for r in fleet), key=lambda s: _PRIORITY.get(s, 0))


# ---------------------------------------------------------------------- focus
# Clicking a session marker (or the lens, when it is asking) jumps to that
# session's terminal. NON-DESTRUCTIVE: only raises/selects existing windows; never opens
# folders or creates tabs. iTerm2 by session UUID, Terminal.app by tty, other
# apps by bundle id. For VS Code it also writes focus_request.json, which a
# companion extension can watch to focus the exact integrated-terminal pane.
FOCUS_REQUEST = os.path.expanduser("~/.ai-desktop-toy/focus_request.json")

_ITERM_SCPT = """
on run argv
    set targetID to item 1 of argv
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if (id of s) is targetID then
                        select s
                        select t
                        select w
                        activate
                        return true
                    end if
                end repeat
            end repeat
        end repeat
    end tell
    return false
end run
"""

_TERMINAL_SCPT = """
on run argv
    set targetTTY to item 1 of argv
    tell application "Terminal"
        repeat with w in windows
            repeat with t in tabs of w
                if (tty of t) is targetTTY then
                    set selected of t to true
                    set frontmost of w to true
                    activate
                    return true
                end if
            end repeat
        end repeat
    end tell
    return false
end run
"""


def _spawn(args) -> None:
    try:
        subprocess.Popen(args, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _write_focus_request(data: dict) -> bool:
    """Write focus_request.json atomically (temp file, then rename), so the
    extension watching it never reads half a file."""
    folder = os.path.dirname(FOCUS_REQUEST)
    try:
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp, FOCUS_REQUEST)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return True
    except OSError:
        return False


def focus_session(rec: dict) -> bool:
    """Bring the session's terminal to the front. Thread-safe; never raises."""
    if not rec:
        return False
    term = (rec.get("term") or "").strip()
    cwd = (rec.get("cwd") or "").strip()
    app_id = (rec.get("app_id") or "").strip()
    iterm_id = (rec.get("iterm_id") or "").strip()
    tty = (rec.get("tty") or "").strip()
    try:
        if term == "vscode":
            wrote = _write_focus_request({"cwd": (rec.get("start_cwd") or cwd), "ppids": rec.get("ppids", ""),
                                          "session": str(rec.get("session", "")),
                                          "ts": time.time()})
            if app_id:
                _spawn(["open", "-b", app_id])
            return wrote or bool(app_id)
        if term == "iTerm.app" and iterm_id:
            _spawn(["osascript", "-e", _ITERM_SCPT, iterm_id])
            return True
        if term == "Apple_Terminal" and tty:
            _spawn(["osascript", "-e", _TERMINAL_SCPT, tty])
            return True
        if app_id:
            _spawn(["open", "-b", app_id])
            return True
    except Exception:
        return False
    return False


# --------------------------------------------------------------------- sounds
# Only two sounds exist. The bell rings once when the beam first faces you in
# a full asking entrance; the chime (only in "All") marks a finished turn.
# There are no ambient sounds: no sea, ticks, thunder or gulls.
GAIN = 0.20
SR = 44100


def _write_wav(path: Path, samples) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wavemod.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        buf = bytearray(len(samples) * 2)
        for i, s in enumerate(samples):
            struct.pack_into("<h", buf, i * 2,
                             max(-32767, min(32767, int(s * 32767))))
        w.writeframes(bytes(buf))


def _gen_bell(dur=1.7):
    """One strike of a ship's bell: 620 Hz with inharmonic partials."""
    n = int(SR * dur)
    partials = [(1.0, 1.00, 2.2), (2.74, 0.45, 3.0), (4.07, 0.20, 4.2)]
    out = []
    for i in range(n):
        t = i / SR
        s = sum(a * exp(-t * d) * sin(2 * pi * 620 * m * t) for m, a, d in partials)
        out.append(s * 0.55 * GAIN)
    return out


def _gen_chime(dur=1.2):
    """A soft single chime for a finished turn (sound mode "All" only)."""
    n = int(SR * dur)
    out = []
    for i in range(n):
        t = i / SR
        attack = min(1.0, t / 0.01)
        s = sin(2 * pi * 880 * t) + 0.3 * sin(2 * pi * 1760 * t)
        out.append(0.28 * attack * exp(-t * 3.5) * s * GAIN)
    return out


SOUND_GENS = {"bell": _gen_bell, "chime": _gen_chime}
# Tray > Sound. "alerts" is the default: one bell when Claude needs you.
SOUND_MODES = {"alerts": "Alerts only (one bell when Claude needs you)",
               "all": "All (bell, plus a soft chime when a turn is done)",
               "off": "Off"}
DEFAULT_SOUND = "alerts"

# How big the whole object is drawn. All geometry in this file is in points at
# size 1.0 (the lens is 112 pt across); the window simply zooms the drawing, so
# every size is equally sharp. Chosen from the menu-bar menu and remembered,
# and the same zoom applies to every scene.
SIZES = {"small": ("Small (1×)", 1.0),
         "medium": ("Medium (1.5×)", 1.5),
         "large": ("Large (2×)", 2.0)}
DEFAULT_SIZE = "small"
BELL_GAP_S = 60.0             # never two bells within this long


def sound_allowed(mode: str, name: str) -> bool:
    if mode == "all":
        return name in ("bell", "chime")
    if mode == "alerts":
        return name == "bell"
    return False


def load_prefs() -> dict:
    try:
        d = json.loads(PREFS_JSON.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(d: dict) -> None:
    try:
        HOME.mkdir(parents=True, exist_ok=True)
        PREFS_JSON.write_text(json.dumps(d))
    except OSError:
        pass


PREFS_VERSION = 2


def migrate_prefs(d: dict) -> tuple:
    """(prefs, changed). Version 1 defaulted to every sound; move "all" to
    "alerts" once, so later choosing "All" again sticks."""
    d = dict(d)
    if d.get("version", 1) >= PREFS_VERSION:
        return d, False
    if d.get("sound") == "all":
        d["sound"] = "alerts"
    d["version"] = PREFS_VERSION
    return d, True


def ensure_sounds() -> dict:
    paths = {}
    for name, gen in SOUND_GENS.items():
        p = SOUND_DIR / f"{name}.wav"
        if not p.exists():
            _write_wav(p, gen())
        paths[name] = p
    return paths


def play(paths: dict, name: str) -> None:
    p = paths.get(name)
    if p is not None:
        try:
            subprocess.Popen(["afplay", str(p)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


# ------------------------------------------------------------------- palettes
# Every state is one set of numbers, and a state change crossfades between two
# of them. Colours are (r, g, b) 0-255; the rest are alphas, sizes and rates.
#   sky_top, sky_hor     sky gradient, top of the glass -> horizon
#   sea_top, sea_bot     sea gradient, horizon -> bottom of the glass
#   hor, hor_a, line_a   horizon glow colour, glow alpha, hairline alpha
#   tower, rim, rim_a    silhouette colour, and how far its right edge is lit
#   lamp, lamp_a, halo   lamp colour, brightness, glow radius (pt)
#   flare                1 = the halo heats up when the beam faces you
#   beam, beam_a, beam_sp, beam_w   beam colour, alpha, sweep (rad/s), width
#   path_a               the amber path of light on the water (asking)
#   fog_a, star_a        fog (confused), fixed stars (resting)
#   glint, glint_a       sea glints
#   sea_mo               speed of the sea clock (0 = the sea is frozen)
#   warm                 amber warmth on the bezel at 6 o'clock (asking)
#   flick                1 = the lamp stutters (confused)
#   bezel                bezel brightness
#   scale                size of the whole object (a spring target, not blended)
AMBER = (255, 159, 64)        # the one accent: asking only
WHITE = (238, 243, 255)

PALETTES = {
    "working": dict(
        sky_top=(4, 6, 12), sky_hor=(10, 17, 33), sea_top=(8, 13, 24), sea_bot=(2, 3, 7),
        hor=(120, 150, 205), hor_a=.22, line_a=.25,
        tower=(14, 18, 28), rim=(205, 218, 242), rim_a=.30,
        lamp=(214, 220, 234), lamp_a=1.0, halo=6.0, flare=0.0,
        beam=WHITE, beam_a=.65, beam_sp=1.05, beam_w=1.3, path_a=0.0, fog_a=0.0,
        star_a=0.0, glint=(170, 190, 225), glint_a=.22, sea_mo=1.0, warm=0.0,
        flick=0.0, bezel=1.0, scale=1.0),
    "asking": dict(
        sky_top=(4, 4, 5), sky_hor=(16, 16, 18), sea_top=(12, 12, 13), sea_bot=(3, 3, 4),
        hor=(150, 150, 154), hor_a=.10, line_a=.16,
        tower=(12, 12, 13), rim=(150, 150, 156), rim_a=.10,
        lamp=AMBER, lamp_a=1.0, halo=8.0, flare=1.0,
        beam=AMBER, beam_a=.6, beam_sp=0.0, beam_w=1.0, path_a=1.0, fog_a=0.0,
        star_a=0.0, glint=(140, 138, 136), glint_a=.04, sea_mo=0.0, warm=1.0,
        flick=0.0, bezel=1.0, scale=1.04),
    "idle": dict(
        sky_top=(5, 6, 9), sky_hor=(19, 22, 30), sea_top=(11, 13, 18), sea_bot=(3, 3, 5),
        hor=(150, 160, 180), hor_a=.24, line_a=.42,
        tower=(13, 15, 20), rim=(160, 172, 196), rim_a=.22,
        lamp=(214, 220, 234), lamp_a=1.0, halo=6.5, flare=0.0,
        beam=WHITE, beam_a=0.0, beam_sp=0.0, beam_w=1.0, path_a=0.0, fog_a=0.0,
        star_a=0.0, glint=(150, 165, 195), glint_a=.10, sea_mo=0.0, warm=0.0,
        flick=0.0, bezel=1.0, scale=1.0),
    "done": dict(
        sky_top=(6, 7, 11), sky_hor=(16, 19, 25), sea_top=(8, 10, 13), sea_bot=(3, 4, 6),
        hor=(200, 208, 222), hor_a=.30, line_a=.45,
        tower=(17, 20, 27), rim=(215, 222, 236), rim_a=.30,
        lamp=(240, 244, 255), lamp_a=.2, halo=3.0, flare=0.0,
        beam=WHITE, beam_a=0.0, beam_sp=0.0, beam_w=1.0, path_a=0.0, fog_a=0.0,
        star_a=0.0, glint=(225, 232, 245), glint_a=.14, sea_mo=.5, warm=0.0,
        flick=0.0, bezel=1.0, scale=1.0),
    "confused": dict(
        sky_top=(6, 6, 7), sky_hor=(13, 13, 15), sea_top=(9, 9, 10), sea_bot=(4, 4, 5),
        hor=(120, 122, 126), hor_a=.08, line_a=.06,
        tower=(16, 16, 18), rim=(120, 122, 130), rim_a=.12,
        lamp=(205, 210, 222), lamp_a=.55, halo=3.5, flare=0.0,
        beam=(205, 210, 222), beam_a=.4, beam_sp=0.0, beam_w=.7, path_a=0.0, fog_a=.7,
        star_a=0.0, glint=(140, 142, 150), glint_a=.05, sea_mo=.15, warm=0.0,
        flick=1.0, bezel=1.0, scale=1.0),
    "resting": dict(
        sky_top=(3, 4, 6), sky_hor=(7, 8, 11), sea_top=(6, 7, 10), sea_bot=(2, 2, 3),
        hor=(70, 78, 96), hor_a=0.0, line_a=0.0,
        tower=(9, 10, 13), rim=(90, 98, 114), rim_a=.05,
        lamp=(228, 234, 248), lamp_a=0.0, halo=0.0, flare=0.0,
        beam=WHITE, beam_a=0.0, beam_sp=0.0, beam_w=1.0, path_a=0.0, fog_a=0.0,
        star_a=.5, glint=(110, 120, 140), glint_a=0.0, sea_mo=0.0, warm=0.0,
        flick=0.0, bezel=.55, scale=.92),
}
# A settled palette carries its state's name; the renderer caches the parts
# of the scene that do not move under that name. Mid-crossfade the name is ""
# and everything is drawn live.
for _name, _pal in PALETTES.items():
    _pal["name"] = _name

COLOUR_KEYS = ("sky_top", "sky_hor", "sea_top", "sea_bot", "hor", "tower",
               "rim", "lamp", "beam", "glint")
CROSSFADE_S = 1.2             # every state change crossfades this long (smoothstep)
NEUTRAL_S = 0.35              # into asking, colours first fade to grey for this long
CONFUSED_SETTLE_S = 2.5       # confused flickers this long, then holds a dim lamp
ARM_S = 1.0                   # asking must hold this long (3 polls) before it shows
REASK_QUIET_S = 30.0          # asking again this soon after the last one: quiet entrance
POLL_S = 0.5                  # how often the session files are read


def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def _lerp(a, b, f):
    return a + (b - a) * f


def _mix(a, b, f) -> tuple:
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)


def smoothstep(f: float) -> float:
    f = _clamp(f)
    return f * f * (3 - 2 * f)


def _grey(c) -> tuple:
    y = 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    return (y, y, y)


def blend_pal(pa: dict, pb: dict, f: float) -> dict:
    """Straight blend of two palettes (colours per channel, scalars linearly)."""
    out = {}
    for k, va in pa.items():
        vb = pb[k]
        if isinstance(va, str):
            continue
        out[k] = _mix(va, vb, f) if isinstance(va, tuple) else _lerp(va, vb, f)
    out["name"] = ""
    return out


def fade_palette(src: dict, to_state: str, secs: float) -> dict:
    """The live palette `secs` into a crossfade from palette `src` to `to_state`.

    Into asking, every colour first goes to its own grey and only then to the
    asking colour, so navy and white never pass through brown on the way to
    amber. Scalars always blend straight.
    """
    dst = PALETTES[to_state]
    if secs >= CROSSFADE_S:
        return dict(dst)
    out = blend_pal(src, dst, smoothstep(secs / CROSSFADE_S))
    if to_state == "asking":
        for k in COLOUR_KEYS:
            if secs < NEUTRAL_S:
                out[k] = _mix(src[k], _grey(src[k]), smoothstep(secs / NEUTRAL_S))
            else:
                f = smoothstep((secs - NEUTRAL_S) / (CROSSFADE_S - NEUTRAL_S))
                out[k] = _mix(_grey(src[k]), dst[k], f)
    return out


# ------------------------------------------------------------------ animation
MAX_DT = 1 / 20               # a slow frame never jumps further than this
SUBSTEP = 1 / 240             # springs are integrated in steps this small


def spring_step(x: float, v: float, target: float, k: float, zeta: float, dt: float):
    """One step of a damped spring. k = stiffness, zeta = damping ratio
    (1 = no overshoot, smaller = one or more overshoots). Returns (x, v)."""
    v += (-k * (x - target) - 2 * zeta * sqrt(k) * v) * dt
    return x + v * dt, v


def flicker_at(t: float) -> float:
    """Irregular lamp dropouts for confused (deterministic, no randomness)."""
    n = sin(t * 13.1) * sin(t * 5.7 + 1.3) + 0.6 * sin(t * 2.3 + 4)
    return 0.15 if n > 0.55 else 0.6 if n > 0.2 else 1.0


@dataclass
class Anim:
    """Everything that moves. The widget steps it; the renderer only reads it."""
    t: float = 0.0            # seconds since start (drives the confused flicker)
    phi: float = 1.2          # beam azimuth: 0 = pointing at you, pi = away
    phi_v: float = 1.05
    sc: float = 1.0           # object scale (a spring)
    sc_v: float = 0.0
    sc_target: float = 1.0
    pressed: bool = False     # mouse button down on the object
    path_p: float = 0.0       # how far the light path has unrolled, 0..1
    path_t: float = 0.0       # shimmer clock: runs only while the path shows
    sea_t: float = 0.0        # sea clock: runs at the palette's sea_mo
    fog_t: float = 0.0        # fog clock: runs at the palette's fog_a
    swell: float = 1.0        # one swell of the lamp halo after the catch
    t_ask: float = 0.0        # seconds since asking started
    t_catch: float = -1.0     # when the beam came within 0.5 rad of you
    caught: bool = False      # the catch spring has taken the beam
    target: Optional[float] = None   # the "facing you" angle the beam settles on
    rang: bool = False        # the bell has had its moment in this entrance
    quiet: bool = False       # this entrance is a quiet one (asked again soon)
    conf_t: float = 0.0       # seconds in confused
    jerk_t: float = 0.0       # time to the next beam jerk in confused
    flick_amt: float = 0.0    # 1 while confused flickers, fading to 0


def step_anim(A: Anim, state: str, pal: dict, dt: float,
              on_bell: Optional[Callable[[], None]] = None) -> None:
    """Advance the animation by dt seconds (capped, then sub-stepped)."""
    dt = min(max(0.0, dt), MAX_DT)
    n = max(1, math.ceil(dt / SUBSTEP - 1e-9))
    for _ in range(n):
        _step_once(A, state, pal, dt / n, on_bell)


def _step_once(A: Anim, state: str, pal: dict, dt: float, on_bell) -> None:
    A.t += dt
    A.sea_t += dt * pal["sea_mo"]          # stops dead in idle, asking and resting
    A.fog_t += dt * pal["fog_a"]           # runs only in confused
    if state == "asking":
        if A.target is None:               # the entrance starts
            A.t_ask, A.t_catch = 0.0, -1.0
            if A.quiet:
                # Asked again soon after the last one: no swing round, no bell.
                # The beam turns to the nearest "facing you" angle, no overshoot.
                A.target = round(A.phi / (2 * pi)) * 2 * pi
                A.caught, A.rang = True, True
            else:
                # The next facing angle at least 0.9 rad ahead, so there is
                # always a visible swing, even if the beam was almost facing you.
                A.target = math.ceil((A.phi + 0.9) / (2 * pi)) * 2 * pi
                A.caught, A.rang = False, False
        d = A.target - A.phi
        if not A.caught and d > 1.1:
            # Still far round: keep sweeping toward you, fast enough to arrive
            # within about 0.45 s. This part is not a spring.
            v_app = max(4.0, (d - 1.1) / 0.45)
            A.phi_v += (v_app - A.phi_v) * min(1.0, dt * 10)
            A.phi += A.phi_v * dt
        else:
            A.caught = True
            # omega 7.5 rad/s; zeta 0.55 gives one ~9 degree overshoot, 1 none
            A.phi, A.phi_v = spring_step(A.phi, A.phi_v, A.target, 56.25,
                                         1.0 if A.quiet else 0.55, dt)
        if A.caught and A.t_catch < 0 and abs(A.target - A.phi) < 0.5:
            A.t_catch = A.t_ask
        if not A.rang and A.phi >= A.target:
            A.rang = True                  # the moment it first faces you
            if on_bell:
                on_bell()
        if A.t_catch >= 0:
            A.path_p = min(1.0, A.path_p + dt / 0.9)
        A.t_ask += dt
        A.path_t += dt
        A.swell = (1 + 0.25 * exp(-((A.t_ask - A.t_catch - 0.5) / 0.4) ** 2)
                   if A.t_catch >= 0 else 1.0)
    else:
        A.target, A.caught, A.t_ask, A.swell, A.t_catch = None, False, 0.0, 1.0, -1.0
        A.path_p = max(0.0, A.path_p - dt * 2.5)
        if A.path_p > 0:
            A.path_t += dt
        if state == "confused" and A.conf_t < CONFUSED_SETTLE_S:
            # short, irregular jerks of a short beam (deterministic)
            A.jerk_t -= dt
            if A.jerk_t <= 0:
                A.jerk_t = 0.25 + 0.7 * (0.5 + 0.5 * sin(A.t * 7.3))
                A.phi_v = sin(A.t * 11.9) * 6
            A.phi_v *= exp(-dt * 6)
            A.phi += A.phi_v * dt
        else:
            A.phi_v += (pal["beam_sp"] - A.phi_v) * min(1.0, dt * 1.5)
            A.phi += A.phi_v * dt
    A.conf_t = A.conf_t + dt if state == "confused" else 0.0
    # the flicker is fully live for 2.5 s, then fades out over 0.6 s
    A.flick_amt = (_clamp(1 - (A.conf_t - CONFUSED_SETTLE_S) / 0.6)
                   if state == "confused" else 0.0)
    A.sc_target = PALETTES[state]["scale"] * (0.97 if A.pressed else 1.0)
    A.sc, A.sc_v = spring_step(A.sc, A.sc_v, A.sc_target, 180, 0.6, dt)


def held_anim(state: str) -> Anim:
    """A representative still frame of a state (its long-lived look), for
    screenshots and tests."""
    A = Anim()
    A.phi = {"working": 1.05, "asking": 0.0, "idle": 1.0, "done": 1.0,
             "confused": -0.9, "resting": 1.0}[state]
    A.phi_v = 0.0
    A.sc = A.sc_target = PALETTES[state]["scale"]
    A.t = A.sea_t = A.path_t = 12.3
    A.fog_t = 6.0
    if state == "asking":
        A.path_p, A.target, A.caught, A.rang = 1.0, 0.0, True, True
        A.t_ask, A.t_catch = 12.3, 0.0
    if state == "confused":
        A.conf_t, A.flick_amt = 99.0, 0.0
    return A


def lamp_and_beam(pal: dict, A: Anim) -> tuple:
    """(lamp brightness, beam alpha) after the confused flicker."""
    flick = pal["flick"] * A.flick_amt               # how much flicker is live
    lamp_on = pal["lamp_a"] * (_lerp(1, flicker_at(A.t), flick) if flick > 0 else 1.0)
    lamp_on *= 1 - 0.4 * pal["flick"] * (1 - A.flick_amt)   # confused holds dim
    beam_a = pal["beam_a"]
    if pal["flick"] > 0:
        # In confused the beam stutters while the flicker is live, then goes
        # out. Blend that in by how far the palette is into confused, so the
        # beam fades back smoothly when confused ends.
        confused_beam = A.flick_amt * _lerp(1, flicker_at(A.t + 0.05), flick)
        beam_a *= _lerp(1.0, confused_beam, pal["flick"])
    return lamp_on, beam_a


def is_settled(state: str, fade_secs: float, A: Anim) -> bool:
    """True when nothing on the lens moves except slow, steady things."""
    if fade_secs < CROSSFADE_S:
        return False
    if abs(A.sc - A.sc_target) > 1e-3 or abs(A.sc_v) > 1e-3:
        return False
    if state == "asking":
        return (A.path_p >= 1 and A.target is not None and abs(A.phi - A.target) < 1e-3
                and abs(A.phi_v) < 1e-3 and A.t_ask - A.t_catch > 2.0)
    return A.path_p <= 0


def frame_rate(state: str, fade_secs: float, A: Anim, busy: bool = False) -> int:
    """How often the lens needs redrawing right now: 60, 30 or 0 (stopped).

    `busy` = the marker row or the hover label is still moving.
    """
    if busy or not is_settled(state, fade_secs, A):
        return 60
    if state == "working":
        return 60                          # the beam sweeps
    if state in ("asking", "done"):
        return 30                          # path shimmer / slow sea shimmer
    if state == "confused":
        return 60 if A.conf_t < CONFUSED_SETTLE_S + 0.6 else 0
    return 0                               # idle and resting are still


# ------------------------------------------------------------ session markers
# With 2+ sessions open, one small capsule per session sits along the lower
# arc of the bezel. Markers keep session order left to right and never cross;
# the whole row turns like a bezel ring so the asking one lands at 6 o'clock.
# Angles here are canvas angles: radians clockwise from 3 o'clock, y down.
DOWN = pi / 2                 # 6 o'clock
FLEET_MIN = 2                 # one session needs no marker: the lens is that session
MAX_MARKERS = 5
MARK_THICK = 2.6              # capsule width (pt)
MARK_SLOT_PAD = 1.4           # the recessed slot is this much wider and longer
MARK_PITCH = math.radians(18)
MARK_HIT_HALF = math.radians(8.5)
QUIET = (170, 182, 205)
# shown state -> (colour, alpha, length in pt). Three classes readable at 1x:
# amber long = asking, white capsule = active, short dim dot = idle.
MARK_LOOK = {"asking": (AMBER, 1.0, 9.0),
             "working": (WHITE, .60, 6.5), "done": (WHITE, .60, 6.5),
             "confused": (WHITE, .60, 6.5),
             "idle": (QUIET, .35, 3.5), "resting": (QUIET, .35, 3.5)}
STATE_WORD = {"working": "working", "asking": "needs you", "idle": "idle",
              "done": "done", "confused": "error", "resting": "resting"}


def marker_sessions(fleet: list, current=()) -> list:
    """The sessions that get a marker, in session-key order: none below
    FLEET_MIN, at most MAX_MARKERS. When some must be left out, keep first
    the asking session that wins 6 o'clock, then other asking sessions, then
    sessions that already have a marker (`current` keys), so a newcomer never
    pushes an existing marker out."""
    if len(fleet) < FLEET_MIN:
        return []
    win = winning_asking(fleet)

    def rank(r):
        if r is win:
            return 0
        if r["effective_state"] == "asking":
            return 1
        return 2 if r["_key"] in current else 3
    chosen = sorted(fleet, key=lambda r: (rank(r), r["_key"]))[:MAX_MARKERS]
    return sorted(chosen, key=lambda r: r["_key"])


def winning_asking(fleet: list) -> Optional[dict]:
    """The asking session with the most recent event, if any."""
    asking = [r for r in fleet if r.get("effective_state") == "asking"]
    return max(asking, key=lambda r: float(r.get("ts", 0))) if asking else None


def marker_angle(i: int, row_c: float) -> float:
    """Canvas angle of marker i when row index row_c sits at 6 o'clock.
    i < row_c lies left of 6 o'clock (toward 9)."""
    return DOWN + (row_c - i) * MARK_PITCH


def marker_pos(ang: float, sc: float = 1.0) -> tuple:
    """Window position (pt) of a marker centre at canvas angle `ang`."""
    return CX + R_MARK * sc * cos(ang), CY + R_MARK * sc * sin(ang)


@dataclass
class Marker:
    id: str
    folder: str = ""
    state: str = "idle"           # the state the marker shows (see MarkerRow.sync)
    rec: dict = field(default_factory=dict)   # session record, for focusing
    ang: float = DOWN
    a: float = 0.0                # overall alpha: fades in and out at 1.5/s
    live: bool = True             # False once its session has gone
    col: tuple = QUIET
    col_a: float = .35
    length: float = 3.5
    ask_a: float = 0.0            # amber spill on the bezel (asking only)
    tgt_col: tuple = QUIET
    tgt_col_a: float = .35
    tgt_length: float = 3.5
    tgt_ask: float = 0.0


class MarkerRow:
    """The row of session markers and the spring that turns it."""

    def __init__(self):
        self.marks: dict = {}        # session key -> Marker
        self.order: list = []        # keys currently laid out, left to right
        self.row_c = 0.0             # the row index that sits at 6 o'clock
        self.row_v = 0.0
        self.ask_key: Optional[str] = None
        self.frozen = False          # pointer near the object: hold the layout

    def sync(self, sessions: list, lens_asking: bool, ask_key: Optional[str],
             snap: bool = False) -> None:
        """Take the latest marker sessions (see marker_sessions).

        Until the lens itself commits to asking, an asking session's marker
        keeps the look it had (a new one looks like working), so nothing on
        the object changes before the lens does.
        """
        self.ask_key = ask_key if lens_asking else None
        keys = set()
        for rec in sessions:
            key = rec["_key"]
            keys.add(key)
            st = rec.get("effective_state", "idle")
            m = self.marks.get(key)
            if st == "asking" and not lens_asking:
                st = m.state if m is not None and m.state != "asking" else "working"
            col, col_a, length = MARK_LOOK.get(st, MARK_LOOK["idle"])
            if m is None:
                m = self.marks[key] = Marker(id=key, col=col, col_a=col_a, length=length)
            m.folder = rec.get("project") or "session"
            m.state, m.rec, m.live = st, rec, True
            m.tgt_col, m.tgt_col_a, m.tgt_length = col, col_a, length
            m.tgt_ask = 1.0 if st == "asking" else 0.0
            if snap:
                m.col, m.col_a, m.length, m.ask_a, m.a = col, col_a, length, m.tgt_ask, 1.0
        for key, m in self.marks.items():
            if key not in keys:
                m.live = False
        if snap:
            self.marks = {k: m for k, m in self.marks.items() if m.live}
            self.order = sorted(self.marks)
            self.row_c, self.row_v = self.centre(), 0.0
            for i, key in enumerate(self.order):
                self.marks[key].ang = marker_angle(i, self.row_c)

    def centre(self) -> float:
        """The row index that should sit at 6 o'clock: the asking session's,
        otherwise the middle of the row."""
        if self.ask_key in self.order and self.marks[self.ask_key].state == "asking":
            return float(self.order.index(self.ask_key))
        return (len(self.order) - 1) / 2

    def step(self, dt: float) -> None:
        if not self.frozen:
            # Drop markers that have faded out, let waiting ones join.
            self.marks = {k: m for k, m in self.marks.items() if m.live or m.a > 0.01}
            self.order = sorted(self.marks)
            target = self.centre()
            t = 0.0
            while t < dt - 1e-9:                     # the row turns as one ring
                h = min(SUBSTEP, dt - t)
                self.row_c, self.row_v = spring_step(self.row_c, self.row_v, target,
                                                     60, 0.75, h)
                t += h
        else:
            self.row_v = 0.0                         # frozen under the pointer
        e = 1 - exp(-dt * 6)
        for i, key in enumerate(self.order):
            m = self.marks[key]
            m.ang = marker_angle(i, self.row_c)
            m.col = _mix(m.col, m.tgt_col, e)
            m.col_a += (m.tgt_col_a - m.col_a) * e
            m.length += (m.tgt_length - m.length) * e
            m.ask_a += (m.tgt_ask - m.ask_a) * e
            m.a = min(1.0, m.a + dt * 1.5) if m.live else max(0.0, m.a - dt * 1.5)

    def visible(self) -> list:
        return [self.marks[k] for k in self.order if self.marks[k].a > 0.01]

    def busy(self) -> bool:
        """True while anything in the row is still moving."""
        if not self.frozen and (set(self.order) != set(self.marks)
                                or abs(self.row_c - self.centre()) > 1e-3
                                or abs(self.row_v) > 1e-3):
            return True
        for key in self.order:
            m = self.marks[key]
            if (abs(m.length - m.tgt_length) > 0.01 or abs(m.col_a - m.tgt_col_a) > 0.002
                    or abs(m.ask_a - m.tgt_ask) > 0.002
                    or max(abs(c - t) for c, t in zip(m.col, m.tgt_col)) > 0.5
                    or (m.live and m.a < 1) or (not m.live and m.a > 0)):
                return True
        return False


def hit_marker(x: float, y: float, markers: list, sc: float = 1.0) -> Optional[str]:
    """The marker under window point (x, y), or None. A marker's hit area is a
    ring segment from the glass edge out to the click mask, +-8.5 degrees
    around it, so it never covers the glass and never overlaps a neighbour."""
    dx, dy = x - CX, y - CY
    r = math.hypot(dx, dy)
    if r < R_GLASS * sc or r > MASK_R:
        return None
    ang = math.atan2(dy, dx)
    for m in markers:
        if not m.live:                           # fading out: its session has gone
            continue
        d = math.atan2(sin(ang - m.ang), cos(ang - m.ang))
        if abs(d) <= MARK_HIT_HALF:
            return m.id
    return None


def press_target(x: float, y: float, markers: list, sc: float = 1.0) -> tuple:
    """What a press at window point (x, y) is aimed at: ("marker", key),
    ("lens", None) or (None, None). Markers are tested before the lens."""
    key = hit_marker(x, y, markers, sc)
    if key is not None:
        return "marker", key
    if math.hypot(x - CX, y - CY) <= R_OUT * sc:
        return "lens", None
    return None, None


def lens_click_session(fleet: list) -> Optional[dict]:
    """The session a click on the lens focuses, or None (do nothing).

    The asking session (the newest), even while the lens is still arming;
    otherwise the only session, if there is exactly one (the lens is that
    session). Otherwise nothing.
    """
    rec = winning_asking(fleet)
    if rec is not None:
        return rec
    if len(fleet) == 1:
        return fleet[0]
    return None


# ------------------------------------------------------------------- renderer
# render_scene() draws the whole object for one frame. It is a pure function
# of (painter, palette, animation, markers, hover id): no widget, no clock, so
# tools and tests can render offscreen. It draws in window points with the
# object centre at (CX, CY); give the painter a device pixel ratio (or a
# scale) for sharper output.
#
# Parts that do not change from frame to frame (bezel, sky and sea, tower,
# reflection, glass) are drawn once into images and reused. They are keyed by
# the device scale, the object scale and the settled palette's name.

def _rng(seed: int):
    """Park-Miller generator, the same one the mockup uses, so the particles
    land in the same places."""
    state = [seed]

    def nxt() -> float:
        state[0] = (state[0] * 16807) % 2147483647
        return (state[0] - 1) / 2147483646
    return nxt


def _make_particles():
    r = _rng(7)
    stars = [(r() * 1.6 - .8, -0.9 + r() * 0.7, .45 + r() * .5) for _ in range(14)]
    glints = []
    for _ in range(80):
        u, v, w, ph, f, sp = r(), r(), r(), r(), r(), r()
        glints.append((u * 2 - 1, v ** 0.8, .4 + w * .8, ph * 2 * pi, .5 + f * 1.3,
                       .01 + sp * .02))
    path = []
    for _ in range(68):
        u = (r() + r() + r()) / 1.5 - 1     # clusters on the centre line
        v, w, ph, f = r(), r(), r(), r()
        path.append((u, v ** 0.7, .55 + w * 1.1, ph * 2 * pi, .5 + f))
    return stars, glints, path


STARS, GLINTS, PATH_GLINTS = _make_particles()

BEAM_CORE = 0.8           # centre-line alpha of the beam shaft, x the beam alpha
PATH_CORE = 0.6           # centre-line alpha of the light path's soft column
LANDING_A = 0.34          # the warm pool where the path meets the rim
HALO_GROW = 4.5           # pt the lamp halo grows at full flare
FOG_MASSES = ((-.25, .45, 1.0), (.30, .38, -.7))   # (y in Rg, vertical scale, drift)
# A Gaussian profile as (distance in sigmas, relative alpha). Used across the
# beam and across the light path, so neither has a hard edge anywhere.
GAUSS = ((0, 1), (.5, .8825), (1, .6065), (1.5, .3247), (2, .1353),
         (2.5, .0439), (3, .0111), (3.5, 0))


def _col(rgb, a: float = 1.0) -> QColor:
    c = QColor(int(round(_clamp(rgb[0], 0, 255))), int(round(_clamp(rgb[1], 0, 255))),
               int(round(_clamp(rgb[2], 0, 255))))
    c.setAlphaF(_clamp(a))
    return c


def _conical(cx: float, cy: float, start: float) -> QConicalGradient:
    """A conical gradient whose offset 0 sits at canvas angle `start`
    (clockwise from 3 o'clock). Qt's own angles run counter-clockwise in
    degrees, so callers that need a direction must give symmetric stops or
    reverse them (offset o -> 1 - o)."""
    return QConicalGradient(cx, cy, -math.degrees(start))


def _gauss_conical(cx: float, cy: float, axis: float, sigma_turns: float,
                   rgb, peak: float) -> QConicalGradient:
    """A conical gradient with a Gaussian profile around canvas angle `axis`
    (the axis sits at offset 0.5; the stops are symmetric)."""
    g = _conical(cx, cy, axis - pi)
    for d, rel in GAUSS:
        a = _col(rgb, peak * rel)
        g.setColorAt(_clamp(.5 - d * sigma_turns), a)
        g.setColorAt(_clamp(.5 + d * sigma_turns), a)
    return g


def _circle(r: float, cx: float = 0.0, cy: float = 0.0) -> QPainterPath:
    path = QPainterPath()
    path.addEllipse(QPointF(cx, cy), r, r)
    return path


def _annulus(r_out: float, r_in: float) -> QPainterPath:
    path = _circle(r_out)
    path.addEllipse(QPointF(0, 0), r_in, r_in)
    path.setFillRule(Qt.OddEvenFill)
    return path


def _arc(r: float, a0: float, a1: float) -> QPainterPath:
    """An open arc of radius r from canvas angle a0 to a1 (clockwise)."""
    rect = QRectF(-r, -r, 2 * r, 2 * r)
    path = QPainterPath()
    path.arcMoveTo(rect, -math.degrees(a1))
    path.arcTo(rect, -math.degrees(a1), math.degrees(a1 - a0))
    return path


GLASS_PATH = _circle(R_GLASS)
FACE_RING = _annulus(R_FACE, R_GROOVE)


def _tower_path(flip: bool = False) -> QPainterPath:
    """Rock, tower, gallery and cap as one path, centred on x = 0.
    flip=True mirrors it in the horizon (for the reflection)."""
    R = R_GLASS
    hor = HOR * R
    y_t, y_b = TOWER_TOP * R, TOWER_BASE * R

    def f(y):
        return 2 * hor - y if flip else y
    p = QPainterPath()
    p.setFillRule(Qt.WindingFill)       # the parts overlap; fill their union
    # rock: low and irregular, a little longer to the left
    p.moveTo(-.42 * R, f(hor + .03 * R))
    p.quadTo(-.32 * R, f(hor - .02 * R), -.21 * R, f(hor - .035 * R))
    p.quadTo(-.12 * R, f(hor - .07 * R), -.02 * R, f(hor - .062 * R))
    p.quadTo(.11 * R, f(hor - .066 * R), .19 * R, f(hor - .03 * R))
    p.quadTo(.26 * R, f(hor - .005 * R), .31 * R, f(hor + .03 * R))
    p.closeSubpath()
    # tower body, tapered
    p.moveTo(-TOWER_W_BOT / 2 * R, f(y_b))
    p.lineTo(-TOWER_W_TOP / 2 * R, f(y_t))
    p.lineTo(TOWER_W_TOP / 2 * R, f(y_t))
    p.lineTo(TOWER_W_BOT / 2 * R, f(y_b))
    p.closeSubpath()
    # gallery
    p.addRect(QRectF(-.08 * R, f(y_t) - (0 if flip else .024 * R), .16 * R, .024 * R))
    # cap
    lt = LANTERN_TOP * R
    p.moveTo(-.058 * R, f(lt))
    p.quadTo(0, f(lt - .08 * R), .058 * R, f(lt))
    p.closeSubpath()
    return p


TOWER_PATH = _tower_path(False)
TOWER_REFLECTION = _tower_path(True)


# ---- the pieces, each drawn in lens coordinates (origin = lens centre, pt)
def _draw_shadow(p: QPainter) -> None:
    """The only thing ever drawn outside the bezel, and it is black."""
    g = QRadialGradient(0, 1.5, R_OUT + 5)
    g.setColorAt(0, _col((0, 0, 0), .30))
    g.setColorAt(R_OUT * .94 / (R_OUT + 5), _col((0, 0, 0), .30))
    g.setColorAt(1, _col((0, 0, 0), 0))
    p.setBrush(g)
    p.drawEllipse(QPointF(0, 1.5), R_OUT + 5, R_OUT + 5)


def _draw_bezel(p: QPainter, b: float) -> None:
    """Dark graphite bezel; b = palette brightness (resting dims it)."""
    def shade(c):
        return (c[0] * b, c[1] * b, c[2] * b)
    p.setPen(Qt.NoPen)
    p.setBrush(_col((0, 0, 0), .85))               # outer hairline holds the edge on white
    p.drawEllipse(QPointF(0, 0), R_OUT, R_OUT)
    g = QLinearGradient(0, -R_FACE, 0, R_FACE)     # anodised face, lit from above
    g.setColorAt(0, _col(shade((52, 54, 58))))
    g.setColorAt(.45, _col(shade((27, 28, 31))))
    g.setColorAt(1, _col(shade((14, 14, 16))))
    p.setBrush(g)
    p.drawEllipse(QPointF(0, 0), R_FACE, R_FACE)
    sheen = _conical(0, 0, -0.9)                   # faint brushed sheen, no ticks
    for o, a in ((0, .05), (.13, 0), (.25, .025), (.38, 0), (.5, .04), (.63, 0),
                 (.75, .02), (.88, 0), (1, .05)):
        sheen.setColorAt(1 - o, _col((255, 255, 255), a * b))   # Qt runs the other way
    p.setBrush(sheen)
    p.drawEllipse(QPointF(0, 0), R_FACE, R_FACE)
    g = QLinearGradient(0, -R_FACE, 0, R_FACE)     # catch-light on the outer edge
    g.setColorAt(0, _col((255, 255, 255), .25 * b))
    g.setColorAt(.35, _col((255, 255, 255), .06 * b))
    g.setColorAt(.8, _col((255, 255, 255), .02))
    g.setColorAt(1, _col((255, 255, 255), .10 * b))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QBrush(g), .7))
    p.drawEllipse(QPointF(0, 0), R_FACE - .35, R_FACE - .35)
    p.setPen(Qt.NoPen)                             # groove around the glass
    p.setBrush(QColor(0, 0, 0))
    p.drawEllipse(QPointF(0, 0), R_GROOVE, R_GROOVE)
    g = QLinearGradient(0, -R_GROOVE, 0, R_GROOVE)  # ...with a faint lit lower lip
    g.setColorAt(0, _col((255, 255, 255), 0))
    g.setColorAt(1, _col((255, 255, 255), .14 * b))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QBrush(g), .5))
    p.drawEllipse(QPointF(0, 0), R_GROOVE - .25, R_GROOVE - .25)
    p.setPen(Qt.NoPen)


def _draw_back(p: QPainter, pal: dict) -> None:
    """Sky, horizon glow, stars, sea and the horizon hairline."""
    R = R_GLASS
    hor = HOR * R
    g = QLinearGradient(0, -R, 0, hor)
    g.setColorAt(0, _col(pal["sky_top"]))
    g.setColorAt(1, _col(pal["sky_hor"]))
    p.fillRect(QRectF(-R, -R, 2 * R, hor + R + 1), g)
    if pal["hor_a"] > 0.002:                       # horizon glow, squashed
        p.save()
        p.translate(0, hor)
        p.scale(1, .30)
        g = QRadialGradient(0, 0, R * 1.15)
        g.setColorAt(0, _col(pal["hor"], pal["hor_a"]))
        g.setColorAt(1, _col(pal["hor"], 0))
        p.fillRect(QRectF(-R * 1.2, -R * 1.2, R * 2.4, R * 2.4), g)
        p.restore()
    if pal["star_a"] > 0.01:                       # fixed stars; they never twinkle
        for u, v, s in STARS:
            p.setBrush(_col((210, 218, 236), pal["star_a"] * (0.4 + 0.6 * s)))
            r = max(0.35, s * 0.5)
            p.drawEllipse(QPointF(u * R, v * R), r, r)
    g = QLinearGradient(0, hor, 0, R)              # sea
    g.setColorAt(0, _col(pal["sea_top"]))
    g.setColorAt(1, _col(pal["sea_bot"]))
    p.fillRect(QRectF(-R, hor, 2 * R, R - hor), g)
    if pal["line_a"] > 0.002:                      # crisp horizon hairline
        p.fillRect(QRectF(-R, hor - .25, 2 * R, .5), _col(pal["hor"], pal["line_a"]))


def _draw_glints(p: QPainter, pal: dict, A: Anim) -> None:
    """Thin dashes on the sea, spaced in perspective. They move only on the
    sea clock, so they stand still when the sea is stopped."""
    if pal["glint_a"] < 0.01:
        return
    R = R_GLASS
    hor = HOR * R
    colour = _col(pal["glint"])
    for u0, v, w, ph, f, sp in GLINTS:
        a = pal["glint_a"] * (0.5 + 0.5 * sin(A.sea_t * f + ph)) * (0.35 + 0.65 * v)
        if a < 0.01:
            continue
        y = hor + v ** 1.5 * (R - hor) + 1
        u = ((u0 + A.sea_t * sp + 1) % 2 + 2) % 2 - 1
        colour.setAlphaF(_clamp(a))
        p.setBrush(colour)
        p.drawEllipse(QPointF(u * R, y), (1.5 + v * 7) * w / 2, max(0.3, 0.2 + v * 0.35))


def _draw_reflection_strips(p: QPainter, pal: dict) -> None:
    """The mirrored rock and tower cut into unshifted strips, each at its own
    alpha (fainter with depth). Cached; the per-frame wobble shifts strips."""
    R = R_GLASS
    hor = HOR * R
    y = hor
    while y < hor + R * .5:
        p.save()
        p.setClipRect(QRectF(-R, y, 2 * R, 1.2))
        p.setBrush(_col(pal["tower"], 0.42 * (1 - (y - hor) / (R * .5))))
        p.drawPath(TOWER_REFLECTION)
        p.restore()
        y += 1.8


def _strip_offset(i: int, sea_t: float) -> float:
    return sin(i * 1.7 + sea_t * 1.1) * 0.9 * (1 + i * 0.08)


def _draw_tower(p: QPainter, pal: dict) -> None:
    """Rock and tower, shaded like a cylinder lit from the right. The rim
    light lives only in this gradient (no outline)."""
    R = R_GLASS
    g = QLinearGradient(-.1 * R, 0, .1 * R, 0)
    g.setColorAt(0, _col(_mix(pal["tower"], (0, 0, 0), .35)))
    g.setColorAt(.62, _col(pal["tower"]))
    g.setColorAt(1, _col(_mix(pal["tower"], pal["rim"], pal["rim_a"])))
    p.setBrush(g)
    p.drawPath(TOWER_PATH)


def _draw_lantern(p: QPainter, pal: dict, lamp_on: float) -> None:
    R = R_GLASS
    y_t, lt = TOWER_TOP * R, LANTERN_TOP * R
    rect = QRectF(-.045 * R, lt, .09 * R, y_t - lt)
    if lamp_on > 0.02:
        g = QLinearGradient(0, lt, 0, y_t)
        g.setColorAt(0, _col(pal["lamp"], 0.15 + 0.75 * lamp_on))
        g.setColorAt(1, _col(pal["lamp"], 0.1 + 0.5 * lamp_on))
        p.fillRect(rect, g)
    else:
        p.fillRect(rect, _col(_mix(pal["tower"], (60, 66, 80), .4)))
    mullion = _col(pal["tower"], .45)
    p.fillRect(QRectF(-.024 * R, lt, .005 * R, y_t - lt), mullion)
    p.fillRect(QRectF(.019 * R, lt, .005 * R, y_t - lt), mullion)


def _draw_fog(p: QPainter, pal: dict, A: Anim) -> None:
    """A thin grey veil plus two very wide, soft fog masses (confused)."""
    R = R_GLASS
    fa = pal["fog_a"]
    p.fillRect(QRectF(-R, -R, 2 * R, 2 * R), _col((118, 121, 128), fa * .04))
    for v, h, direction in FOG_MASSES:
        p.save()
        p.translate(sin(A.fog_t * 0.21 * direction + v * 9) * R * .18, v * R)
        p.scale(1, h)
        g = QRadialGradient(0, 0, R * 1.3)
        g.setColorAt(0, _col((140, 143, 150), fa * .10))
        g.setColorAt(1, _col((140, 143, 150), 0))
        p.fillRect(QRectF(-R * 1.4, -R * 1.4, R * 2.8, R * 2.8), g)
        p.restore()


def _draw_lamp(p: QPainter, pal: dict, A: Anim, lamp_on: float) -> None:
    """The lamp's glow: one optical gesture. The halo grows a little and gets
    hotter when the lamp faces you, with one swell after the catch."""
    if lamp_on <= 0.01:
        return
    facing = max(0.0, cos(A.phi)) ** 8 if pal["beam_a"] > 0.02 else 0.0
    F = _clamp(pal["flare"] * facing * A.swell * lamp_on, 0, 1.25)
    F1 = min(1.0, F)
    ly = LAMP_Y * R_GLASS
    gr = pal["halo"] + HALO_GROW * F
    if gr <= 0.05:
        return
    lamp = pal["lamp"]
    g = QRadialGradient(0, ly, gr)
    g.setColorAt(0, _col(_mix(lamp, (255, 255, 255), .55 + .35 * F1), lamp_on))
    g.setColorAt(.18, _col(lamp, lamp_on * (0.55 + 0.4 * F1)))
    g.setColorAt(.45, _col(lamp, lamp_on * 0.16 * (0.5 + F)))
    g.setColorAt(.72, _col(lamp, lamp_on * 0.04 * (0.5 + F)))
    g.setColorAt(1, _col(lamp, 0))
    p.setBrush(g)
    p.drawEllipse(QPointF(0, ly), gr, gr)


def _draw_glass(p: QPainter) -> None:
    """Edge darkening and one soft top highlight. Same for every state."""
    R = R_GLASS
    g = QRadialGradient(QPointF(0, 0), R * 1.02, QPointF(0, -.08 * R), R * .62)
    g.setColorAt(0, _col((0, 0, 0), 0))
    g.setColorAt(1, _col((0, 0, 0), .55))
    p.fillRect(QRectF(-R, -R, 2 * R, 2 * R), g)
    crescent = _circle(R * .965)
    crescent.addEllipse(QPointF(0, R * .10), R * .985, R * .985)
    crescent.setFillRule(Qt.OddEvenFill)
    g = QLinearGradient(0, -R, 0, -R * .2)
    g.setColorAt(0, _col((255, 255, 255), .09))
    g.setColorAt(1, _col((255, 255, 255), 0))
    p.setBrush(g)
    p.drawPath(crescent)


# ---- light: soft shafts drawn in a small offscreen layer
_layers: dict = {}


def _light_layer(p: QPainter, k: float, paint: Callable[[QPainter], None]) -> None:
    """Paint into a glass-sized image at k device px per pt, then lay it over
    p. Lets a conical (across) profile be multiplied by a length falloff with
    DestinationIn without touching the scene underneath."""
    n = math.ceil(2 * R_GLASS * k) + 2
    img = _layers.get(n)
    if img is None:
        if len(_layers) > 8:
            _layers.clear()
        img = _layers[n] = QImage(n, n, QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    q = QPainter(img)
    q.setRenderHint(QPainter.Antialiasing, True)
    q.setPen(Qt.NoPen)
    q.translate(n / 2, n / 2)
    q.scale(k, k)
    paint(q)
    q.end()
    s = n / 2 / k
    p.drawImage(QRectF(-s, -s, 2 * s, 2 * s), img)


def _draw_beam(p: QPainter, pal: dict, A: Anim, beam_a: float, k: float) -> None:
    """The beam turns in a horizontal plane seen from the side, so its drawn
    length is |sin(phi)| (foreshortening). phi = 0 points at you."""
    R = R_GLASS
    sx = sin(A.phi)
    # In fog the beam reaches less far; blend by how foggy the palette is,
    # so a crossfade into or out of confused never makes the length jump.
    reach = _lerp(2.1, 0.7, _clamp(pal["fog_a"] / PALETTES["confused"]["fog_a"]))
    L = R * reach * abs(sx) ** 0.85
    aa = beam_a * (0.75 if cos(A.phi) < 0 else 1.0)    # a little dimmer behind the tower
    if L < 1 / k or aa <= 0.002:
        return
    direction = 1.0 if sx > 0 else -1.0
    ly = LAMP_Y * R
    col = pal["beam"]
    spread = R * 0.20 * pal["beam_w"] * (0.35 + 0.65 * abs(sx))   # far-end half-height
    h0 = 0.9                                                       # half-height at the lamp
    # a soft haze the beam lights in the sky: adds area, not glare
    p.save()
    p.translate(direction * L * 0.45, ly)
    p.scale(1, 0.22)
    g = QRadialGradient(0, 0, L * 0.75)
    g.setColorAt(0, _col(col, aa * 0.12))
    g.setColorAt(1, _col(col, 0))
    p.fillRect(QRectF(-L, -L, 2 * L, 2 * L), g)
    p.restore()
    # The shaft: a Gaussian across the beam (a conical gradient whose apex
    # sits just behind the lamp, so it is h0 thick at the lamp and `spread`
    # at the far end), times a radial falloff along its length.
    half = math.atan(max(0.3, spread - h0) / L)
    apex = -direction * h0 / math.tan(half)

    def paint(q: QPainter) -> None:
        axis = 0.0 if direction > 0 else pi
        q.fillRect(QRectF(-R, -R, 2 * R, 2 * R),
                   _gauss_conical(apex, ly, axis, half / 2 / (2 * pi), col, aa * BEAM_CORE))
        q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        m = QRadialGradient(0, ly, L)
        m.setColorAt(0, _col((0, 0, 0), 1))
        m.setColorAt(.08, _col((0, 0, 0), 1))
        m.setColorAt(.55, _col((0, 0, 0), .3))
        m.setColorAt(1, _col((0, 0, 0), 0))
        q.fillRect(QRectF(-R, -R, 2 * R, 2 * R), m)
        # The cone's apex sits ~8 pt behind the lamp, so a thin sliver of it
        # pokes out of the far side of the lantern. Fade the shaft in from
        # inside the lantern (2 pt back, it is +-2.2 pt wide) to 1 pt ahead.
        start = QLinearGradient(-direction * 2.0, 0, direction * 1.0, 0)
        start.setColorAt(0, _col((0, 0, 0), 0))
        start.setColorAt(1, _col((0, 0, 0), 1))
        q.fillRect(QRectF(-R, -R, 2 * R, 2 * R), start)
    _light_layer(p, k, paint)


def _path_geometry() -> tuple:
    R = R_GLASS
    top = HOR * R + .05 * R
    half = math.atan(0.38 * R / (R - top))     # the angle of +-0.38 Rg at the rim
    return top, half


def _paint_path_column(q: QPainter, pal: dict, path_e: float) -> None:
    """The soft column of the light path: in perspective a path of light on
    water is a narrow triangle with its apex on the horizon, so it is a
    conical Gaussian around a vertical axis, times a vertical falloff that
    also carries the unroll. No edge anywhere."""
    R = R_GLASS
    top, half = _path_geometry()
    reach = top + (R - top) * path_e
    rect = QRectF(-R, top, 2 * R, R - top)
    q.fillRect(rect, _gauss_conical(0, top, DOWN, half / 2 / (2 * pi), pal["lamp"],
                                    PATH_CORE * pal["path_a"] * path_e))
    q.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    m = QLinearGradient(0, top, 0, max(reach, top + 0.01))
    m.setColorAt(0, _col((0, 0, 0), 0))
    m.setColorAt(.12, _col((0, 0, 0), 1))
    m.setColorAt(.8, _col((0, 0, 0), .6))
    m.setColorAt(1, _col((0, 0, 0), .45 * path_e ** 4))
    q.fillRect(rect, m)


def _draw_path_glints(p: QPainter, pal: dict, A: Anim, path_e: float) -> None:
    """Thin horizontal dashes, densest and brightest on the centre line. Their
    +-12 % shimmer is the only motion once asking has settled."""
    R = R_GLASS
    top, half = _path_geometry()
    path_a = pal["path_a"] * path_e
    tan_h = math.tan(half)
    colour = QColor()
    for u, v, w, ph, f in PATH_GLINTS:
        if v > path_e:
            continue
        centre = exp(-1.6 * u * u)                  # 1 on the centre line, 0.2 at the edge
        tw = 0.88 + 0.12 * sin(A.path_t * f + ph)
        a = path_a * tw * centre * (0.3 + 0.7 * v)
        if a < 0.01:
            continue
        y = top + v ** 1.25 * (R - top)
        x = u * (1.2 + (y - top) * tan_h * 1.15)
        c = _mix(pal["lamp"], (255, 240, 220), 0.55 * centre)
        colour.setRgbF(_clamp(c[0] / 255), _clamp(c[1] / 255), _clamp(c[2] / 255), _clamp(a))
        p.setBrush(colour)
        p.drawEllipse(QPointF(x, y), (1.6 + 2.4 * v) * w, 0.17 + 0.17 * v)
    # the warm pool where the path meets the rim
    p.save()
    p.translate(0, R)
    p.scale(1, 0.6)
    g = QRadialGradient(0, 0, R * 0.3)
    g.setColorAt(0, _col(AMBER, LANDING_A * path_a * pal["warm"]))
    g.setColorAt(1, _col(AMBER, 0))
    p.fillRect(QRectF(-R * .3, -R * .3, R * .6, R * .3), g)
    p.restore()


def _draw_warm_bezel(p: QPainter, warm: float) -> None:
    """Asking: the bezel face warms around 6 o'clock, under the path."""
    p.save()
    p.setClipPath(FACE_RING, Qt.IntersectClip)
    g = _conical(0, 0, DOWN - pi)               # offset 0.5 = 6 o'clock (symmetric stops)
    for o, a in ((.30, 0), (.42, .22), (.5, .5), (.58, .22), (.70, 0)):
        g.setColorAt(o, _col(AMBER, warm * a))
    p.fillRect(QRectF(-R_OUT, -R_OUT, 2 * R_OUT, 2 * R_OUT), g)
    p.restore()


def _half_arc(length: float) -> float:
    """Half-angle of a round-capped arc stroke whose total length is `length`."""
    return max(0.001, (length - MARK_THICK) / 2 / R_MARK)


def _draw_marker(p: QPainter, m: Marker, hovered: bool) -> None:
    if m.a < 0.01:
        return
    th = m.ang
    if m.ask_a > 0.01:                           # amber light spills onto the bezel
        x, y = R_MARK * cos(th), R_MARK * sin(th)
        p.save()
        p.setClipPath(FACE_RING, Qt.IntersectClip)
        g = QRadialGradient(x, y, 8)
        g.setColorAt(0, _col(AMBER, .38 * m.ask_a * m.a))
        g.setColorAt(1, _col(AMBER, 0))
        p.fillRect(QRectF(x - 9, y - 9, 18, 18), g)
        p.restore()
    p.setBrush(Qt.NoBrush)
    hs = _half_arc(m.length + MARK_SLOT_PAD)     # recessed slot
    p.setPen(QPen(_col((0, 0, 0), .85 * m.a), MARK_THICK + MARK_SLOT_PAD,
                  Qt.SolidLine, Qt.RoundCap))
    p.drawPath(_arc(R_MARK, th - hs, th + hs))
    h = _half_arc(m.length)                      # lit capsule
    p.setPen(QPen(_col(m.col, m.col_a * m.a), MARK_THICK, Qt.SolidLine, Qt.RoundCap))
    p.drawPath(_arc(R_MARK, th - h, th + h))
    if hovered:                                  # hairlines around the slot
        p.setPen(QPen(_col((255, 255, 255), .35), .5))
        off = MARK_THICK / 2 + 1.3
        p.drawPath(_arc(R_MARK + off, th - hs - .03, th + hs + .03))
        p.drawPath(_arc(R_MARK - off, th - hs - .03, th + hs + .03))
    p.setPen(Qt.NoPen)


# ---- caching
_cache: dict = {}
_NOISE: list = []


def _noise_tile() -> QImage:
    """64 x 64 px of fixed noise in 16-bit colour: 0 .. 256 per channel,
    which is 0 .. 1 level of an 8-bit channel."""
    if not _NOISE:
        img = QImage(64, 64, QImage.Format_RGBA64_Premultiplied)
        r = _rng(11)
        for y in range(64):
            for x in range(64):
                img.setPixelColor(x, y, QColor.fromRgba64(
                    int(r() * 257), int(r() * 257), int(r() * 257), 65535))
        _NOISE.append(img)
    return _NOISE[0]


def _dither(img: QImage, alpha_only: bool = False) -> QImage:
    """Turn a 16-bit layer into an 8-bit one with up to one level of fixed
    noise added first (real dithering). QPainter does not dither, and the dark
    sky, sea and glass ramps span only a few 8-bit levels, so they would band.
    The noise is baked once per palette, so still states stay pixel-identical.

    alpha_only: for a black overlay (the glass), dither its alpha instead.
    """
    q = QPainter(img)
    q.setCompositionMode(QPainter.CompositionMode_Plus)
    if alpha_only:
        # noise in the alpha only; a +half level average bias in a black
        # overlay's alpha is far below anything visible
        q.fillRect(img.rect(), QBrush(_alpha_noise_tile()))
    else:
        q.fillRect(img.rect(), QBrush(_noise_tile()))                 # + 0 .. 1 level
        q.setCompositionMode(QPainter.CompositionMode_Difference)
        q.fillRect(img.rect(), QColor.fromRgba64(128, 128, 128, 65535))  # - half a level
    q.end()
    return img.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def _alpha_noise_tile() -> QImage:
    """Like _noise_tile, but black with the noise in the alpha channel."""
    if len(_NOISE) < 2:
        _noise_tile()
        img = QImage(64, 64, QImage.Format_RGBA64_Premultiplied)
        r = _rng(13)
        for y in range(64):
            for x in range(64):
                img.setPixelColor(x, y, QColor.fromRgba64(0, 0, 0, int(r() * 257)))
        _NOISE.append(img)
    return _NOISE[1]


def _cached(key: tuple, half: float, k: float, build: Callable[[QPainter], None],
            dither: str = "") -> tuple:
    """Like _build_layer, but drawn only once per key and then reused."""
    hit = _cache.get(key)
    if hit is None:
        if len(_cache) > 48:
            _cache.clear()
        hit = _cache[key] = _build_layer(half, k, build, dither)
    return hit


def _build_layer(half: float, k: float, build: Callable[[QPainter], None],
                 dither: str = "") -> tuple:
    """(image, half-extent in pt) of a square layer centred on the lens,
    drawn at k device px per pt. The side is an even number of pixels so the
    lens centre falls on a pixel corner and a settled blit is 1:1.
    dither: "" (none), "colour" or "alpha" (see _dither)."""
    n = 2 * math.ceil(half * k)
    img = QImage(n, n, QImage.Format_RGBA64_Premultiplied if dither
                 else QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    q = QPainter(img)
    q.setRenderHint(QPainter.Antialiasing, True)
    q.setPen(Qt.NoPen)
    q.translate(n / 2, n / 2)
    q.scale(k, k)
    build(q)
    q.end()
    if dither:
        img = _dither(img, alpha_only=dither == "alpha")
    return img, n / 2 / k


def _blit(p: QPainter, hit: tuple) -> None:
    img, s = hit
    p.drawImage(QRectF(-s, -s, 2 * s, 2 * s), img)


def _device_scale(p: QPainter) -> float:
    """Device pixels per pt for whatever p currently draws on."""
    dev = p.device()
    dpr = dev.devicePixelRatioF() if dev is not None else 1.0
    t = p.worldTransform()
    return dpr * sqrt(abs(t.m11() * t.m22() - t.m12() * t.m21()))


def _cache_scale(A: Anim) -> float:
    """The object scale cached layers are drawn at. Exact once the scale
    spring has settled (so still frames are pixel-crisp), otherwise the
    nearest 0.05 (so a moving spring does not rebuild the caches)."""
    if abs(A.sc - A.sc_target) < 0.002 and abs(A.sc_v) < 0.01:
        return round(A.sc, 3)
    return round(A.sc * 20) / 20


def render_scene(p: QPainter, pal: dict, A: Anim, markers=(),
                 hover_id: Optional[str] = None) -> None:
    """Draw the lens for one frame (see the note above this section)."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.setPen(Qt.NoPen)
    k_dev = round(_device_scale(p), 3)
    p.translate(CX, CY)
    p.scale(A.sc, A.sc)
    k_now = k_dev * A.sc                       # device px per lens pt, this frame
    res = _cache_scale(A)
    k_res = k_dev * res                        # ...for the cached layers
    name = pal.get("name") or ""               # "" mid-crossfade: draw live
    lamp_on, beam_a = lamp_and_beam(pal, A)
    R = R_GLASS

    # 1-2. shadow and bezel
    b = pal["bezel"]
    if b in (1.0, 0.55):
        _blit(p, _cached(("bezel", k_dev, res, b), R_OUT + 7, k_res,
                         lambda q: (_draw_shadow(q), _draw_bezel(q, b))))
    else:                                      # resting fading in or out
        _draw_shadow(p)
        _draw_bezel(p, b)

    # ---- the glass: everything luminous is clipped in here
    p.save()
    p.setClipPath(GLASS_PATH, Qt.IntersectClip)
    # 3-5, 8. sky, horizon glow, stars, sea, hairline
    if name:
        _blit(p, _cached(("back", k_dev, res, name), R, k_res,
                         lambda q: _draw_back(q, pal), dither="colour"))
    else:                                      # mid-fade: dithered too, but every frame
        _blit(p, _build_layer(R, k_now, lambda q: _draw_back(q, pal), dither="colour"))
    # 7. the beam when it points away from you: behind the tower, in the sky
    if cos(A.phi) < 0:
        p.save()
        p.setClipRect(QRectF(-R, -R, 2 * R, R + HOR * R), Qt.IntersectClip)
        _draw_beam(p, pal, A, beam_a, k_now)
        p.restore()
    # 9. ambient glints
    _draw_glints(p, pal, A)
    # 10. reflection of rock and tower, in strips that wobble on the sea clock
    if name:
        refl, s = _cached(("refl", k_dev, res, name), R, k_res,
                          lambda q: _draw_reflection_strips(q, pal))
    else:                                      # mid-fade the colour changes each frame
        refl, s = _build_layer(R, k_now, lambda q: _draw_reflection_strips(q, pal))
    kk = refl.width() / (2 * s)                # image px per pt
    y, i = HOR * R, 0
    while y < HOR * R + R * .5:
        dx = _strip_offset(i, A.sea_t)
        p.drawImage(QRectF(-s + dx, y, 2 * s, 1.2), refl,
                    QRectF(0, (y + s) * kk, refl.width(), 1.2 * kk))
        y += 1.8
        i += 1
    # 11. asking: the path of light on the water, straight down to 6 o'clock
    path_e = 1 - (1 - A.path_p) ** 3
    if pal["path_a"] * path_e > 0.01:
        if name == "asking" and A.path_p >= 1:
            _blit(p, _cached(("column", k_dev, res), R, k_res,
                             lambda q: _paint_column_layer(q, pal, k_res)))
        else:
            _light_layer(p, k_now, lambda q: _paint_path_column(q, pal, path_e))
        _draw_path_glints(p, pal, A, path_e)
    # 12. rock and tower
    if name:
        _blit(p, _cached(("tower", k_dev, res, name), R, k_res,
                         lambda q: _draw_tower(q, pal)))
    else:
        _draw_tower(p, pal)
    # 13. lantern glass
    _draw_lantern(p, pal, lamp_on)
    # 14. fog
    if pal["fog_a"] > 0.01:
        _draw_fog(p, pal, A)
    # 15. the beam when it points toward you: in front of the tower
    if cos(A.phi) >= 0:
        _draw_beam(p, pal, A, beam_a, k_now)
    # 16. lamp glow
    _draw_lamp(p, pal, A, lamp_on)
    # 17. glass
    _blit(p, _cached(("glass", k_dev, res), R, k_res, _draw_glass, dither="alpha"))
    p.restore()

    # 18. warm bezel at 6 o'clock (asking)
    warm = pal["warm"] * path_e
    if warm > 0.01:
        _draw_warm_bezel(p, warm)
    # 19. session markers
    for m in markers:
        _draw_marker(p, m, m.id == hover_id)
    p.restore()


def _paint_column_layer(q: QPainter, pal: dict, k: float) -> None:
    """The settled path column, baked: drawn through its own light layer so
    DestinationIn only cuts the column, then kept."""
    _light_layer(q, k, lambda r: _paint_path_column(r, pal, 1.0))


def path_dirty_rect(sc: float) -> QRect:
    """Window rect (pt) that holds every path glint, for partial repaints
    while asking is settled and only the shimmer moves."""
    R = R_GLASS
    top, _ = _path_geometry()
    x0, x1 = CX - 31 * sc, CX + 31 * sc
    y0, y1 = CY + (top - 1) * sc, CY + (R + 1) * sc
    return QRect(math.floor(x0), math.floor(y0),
                 math.ceil(x1 - x0) + 1, math.ceil(y1 - y0) + 1)


# ---------------------------------------------------------------- hover label
LABEL_H = 22.0
LABEL_PAD = 10.0
LABEL_GAP = 6.0
LABEL_SLIDE = 4.0             # the label slides in by this much
LABEL_MAX_CHARS = 24


def middle_ellipsis(s: str, limit: int = LABEL_MAX_CHARS) -> str:
    if len(s) <= limit:
        return s
    keep = limit - 1
    return s[:(keep + 1) // 2] + "…" + s[len(s) - keep // 2:]


@functools.lru_cache(maxsize=1)
def _label_fonts() -> tuple:
    """(folder font, state-word font): the system UI font, 11 pt. Built once
    (it looks through every installed font family) and then reused."""
    base = QFontDatabase.systemFont(QFontDatabase.GeneralFont)
    if base.family() not in QFontDatabase.families():
        base = QFont()
        base.setFamilies([".AppleSystemUIFont", "Helvetica Neue", "Helvetica"])
    bold, plain = QFont(base), QFont(base)
    for f in (bold, plain):
        f.setPixelSize(11)                  # 11 pt: Qt's logical pixels are points
    bold.setWeight(QFont.Medium)
    plain.setWeight(QFont.Normal)
    return bold, plain


@functools.lru_cache(maxsize=1)
def _label_metrics() -> tuple:
    bold, plain = _label_fonts()
    return QFontMetricsF(bold), QFontMetricsF(plain)


def label_width(folder: str, word: str) -> float:
    bold, plain = _label_metrics()
    return (2 * LABEL_PAD + bold.horizontalAdvance(folder)
            + LABEL_GAP + plain.horizontalAdvance(word))


def render_label(p: QPainter, x0: float, y_mid: float, folder: str, word: str,
                 alpha: float = 1.0) -> None:
    """The hover label: a small black capsule with the folder name and the
    session's state word. x0 is its left edge."""
    if alpha < 0.01:
        return
    bold, plain = _label_fonts()
    w1 = _label_metrics()[0].horizontalAdvance(folder)
    width = label_width(folder, word)
    rect = QRectF(x0, y_mid - LABEL_H / 2, width, LABEL_H)
    capsule = QPainterPath()
    capsule.addRoundedRect(rect, LABEL_H / 2, LABEL_H / 2)
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    p.setOpacity(_clamp(alpha))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(12, 12, 14))
    p.drawPath(capsule)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(_col((0, 0, 0), .85), .75))           # outer dark hairline
    p.drawPath(capsule)
    p.save()
    p.setClipPath(capsule)
    p.setPen(QPen(_col((255, 255, 255), .10), 1.0))     # inner light hairline
    p.drawPath(capsule)
    p.restore()
    text_rect = QRectF(x0 + LABEL_PAD, rect.top(), width, LABEL_H)
    p.setFont(bold)
    p.setPen(_col((255, 255, 255), .90))
    p.drawText(text_rect.translated(0, .5), Qt.AlignLeft | Qt.AlignVCenter, folder)
    p.setFont(plain)
    p.setPen(_col((255, 255, 255), .45))
    p.drawText(text_rect.translated(w1 + LABEL_GAP, .5), Qt.AlignLeft | Qt.AlignVCenter, word)
    p.restore()


def label_anchor(m: Marker, sc: float) -> tuple:
    """(gap x, y) in window pt for a marker's label: y is the marker's height;
    the label's near edge sits this far left of the centre (mirror for the
    right side) so it never covers the object or a neighbouring marker."""
    my = sin(m.ang) * R_MARK * sc
    nearest = max(0.0, abs(my) - LABEL_H / 2)
    half = sqrt(max(0.0, (R_OUT * sc) ** 2 - nearest * nearest))
    return half + 8, CY + my


class HoverLabel(QWidget):
    """The label is its own small tool window, so it never sits on the lens
    and never takes a click."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.folder, self.word, self.alpha, self.x0 = "", "", 0.0, 0.0
        self.y_mid: Optional[float] = None    # None: the window's vertical middle

    def place(self, folder: str, word: str, edge_x: float, y: float, mirror: bool,
              alpha: float) -> None:
        """edge_x, y: global pt of the label's near edge and vertical middle."""
        self.folder, self.word, self.alpha, self.y_mid = folder, word, alpha, None
        width = label_width(folder, word)
        slide = (1 - alpha) * LABEL_SLIDE       # slides in from nearer the lens
        win_w, win_h = math.ceil(width + LABEL_SLIDE + 2), math.ceil(LABEL_H + 2)
        if mirror:                              # label to the right of the lens
            left = edge_x - LABEL_SLIDE - 1
            self.x0 = 1 + LABEL_SLIDE - slide
        else:
            left = edge_x - width - 1
            self.x0 = 1 + slide
        if self.size().width() != win_w or self.size().height() != win_h:
            self.setFixedSize(win_w, win_h)
        self.move(round(left), round(y - win_h / 2))
        if not self.isVisible():
            self.show()
            _float_above_all(self)
        self.update()

    def place_above(self, folder: str, word: str, cx: float, y_mid: float, slide_dir: int,
                    alpha: float, lo: float, hi: float) -> None:
        """A label centred on global x `cx` (kept between lo and hi) with its
        middle at `y_mid`; it slides LABEL_SLIDE pt into place along slide_dir
        (-1 upward, +1 downward) as it fades in."""
        self.folder, self.word, self.alpha = folder, word, alpha
        width = label_width(folder, word)
        x = max(lo, min(cx - width / 2, hi - width))
        start = y_mid - slide_dir * LABEL_SLIDE
        top = math.floor(min(start, y_mid) - LABEL_H / 2) - 1
        left = math.floor(x) - 1
        win_w, win_h = math.ceil(width + 3), math.ceil(LABEL_H + LABEL_SLIDE + 3)
        self.x0 = x - left
        self.y_mid = y_mid - slide_dir * (1 - alpha) * LABEL_SLIDE - top
        if self.size().width() != win_w or self.size().height() != win_h:
            self.setFixedSize(win_w, win_h)
        self.move(left, top)
        if not self.isVisible():
            self.show()
            _float_above_all(self)
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        y = self.height() / 2 if self.y_mid is None else self.y_mid
        render_label(p, self.x0, y, self.folder, self.word, self.alpha)
        p.end()


# --------------------------------------------------------------------- widget
log = logging.getLogger("beacon")
_pyobjc_warned = False
_float_warned = False


def _warn_no_pyobjc() -> None:
    """Say once (not every 500 ms) that the macOS float-above-all step is off."""
    global _pyobjc_warned
    if not _pyobjc_warned:
        _pyobjc_warned = True
        log.warning("Beacon: pyobjc is not installed, so it cannot float above "
                    "full-screen apps or show on every Space. "
                    "Fix: pip install -r requirements.txt")


def _warn_float_failed(e: Exception) -> None:
    """This runs every 500 ms, so say it once, then stay quiet."""
    global _float_warned
    if not _float_warned:
        _float_warned = True
        log.warning("Beacon: could not float above all windows: %s", e)


def _float_above_all(widget: QWidget) -> None:
    """macOS: float above full-screen apps, on every Space. Resolve the
    widget's own NSWindow via winId (nsapp.windows() can miss Tool windows),
    then the pair that matters: HidesOnDeactivate/CanHide = False, orderFront."""
    if sys.platform != "darwin" or QGuiApplication.platformName() != "cocoa":
        return                              # e.g. offscreen: winId is not an NSView
    try:
        import objc
        from AppKit import (
            NSApplication,
            NSWindowCollectionBehaviorCanJoinAllSpaces,
            NSWindowCollectionBehaviorFullScreenAuxiliary,
            NSWindowCollectionBehaviorIgnoresCycle,
        )
    except ImportError:
        _warn_no_pyobjc()
        return
    try:
        NSApplication.sharedApplication().setActivationPolicy_(1)
        view = objc.objc_object(c_void_p=int(widget.winId()))
        nswindow = view.window()
        if nswindow is None:
            return
        nswindow.setCollectionBehavior_(
            NSWindowCollectionBehaviorCanJoinAllSpaces
            | NSWindowCollectionBehaviorFullScreenAuxiliary
            | NSWindowCollectionBehaviorIgnoresCycle)
        nswindow.setLevel_(1000)            # NSScreenSaverWindowLevel
        nswindow.setHidesOnDeactivate_(False)
        nswindow.setCanHide_(False)
        nswindow.orderFrontRegardless()
    except Exception as e:                  # e.g. an AppKit API change
        _warn_float_failed(e)


CLICK_SLOP = 4.0              # pt of movement before a press becomes a drag
HOVER_DWELL_S = 0.2


class Lens:
    """What the lens shows and how it moves, with no window attached.

    The widget feeds it detection polls (poll) and frames (tick). Tools and
    tests drive it the same way with a made-up clock, so the asking entrance,
    the arming delay and the bell rules can be checked without a screen.
    """

    def __init__(self, state: str = "resting", fleet: list = ()):
        self.raw_fleet = list(fleet)          # sessions as detection reads them
        self.fleet = list(fleet)              # ...as the lens shows them (see _arm)
        if state == "asking":
            state = "idle"                    # asking always arms and enters
        self.shown = state                    # what the lens shows (asking only once armed)
        self.pal = dict(PALETTES[state])
        self._from_pal = self.pal
        self.fade_secs = CROSSFADE_S          # seconds into the current crossfade
        self.A = Anim()
        self.A.sc = self.A.sc_target = PALETTES[state]["scale"]
        self.row = MarkerRow()
        self.ask_since: dict = {}             # session key -> first poll that read it asking
        self.last_look: dict = {r["_key"]: r["effective_state"] for r in fleet
                                if r["effective_state"] != "asking"}
        self.acked: dict = {}                 # session key -> ts of an asking you clicked
        # questions already waiting when Beacon started: (session key, ts)
        self.waiting_at_start = {(r["_key"], r["ts"]) for r in fleet
                                 if r["effective_state"] == "asking"}
        self.last_ask_end = -1e9
        self.last_bell = -1e9
        self.play: Callable[[str], None] = lambda name: None
        self.on_state_change: Optional[Callable[[str], None]] = None
        self._sync_markers(snap=True)

    def poll(self, fleet: list, now: float, forced: Optional[str] = None) -> bool:
        """One detection poll with the live sessions. `forced` (tour, Force
        state) shows that state at once, with no arming. Returns True if
        anything visible changed."""
        self.raw_fleet = list(fleet)
        if forced is None:
            self.fleet = self._arm(self.raw_fleet, now)
            want = overall_state(self.fleet)
        else:
            self.fleet, want = list(fleet), forced
        changed = False
        if want != self.shown:
            quiet = False
            if want == "asking" and forced is None:
                # A question that was already waiting when Beacon started
                # gets a quiet entrance: no swing round and no bell.
                win = winning_asking(self.fleet)
                quiet = win is not None and (win["_key"], win["ts"]) in self.waiting_at_start
            self.commit(want, now, quiet=quiet)
            changed = True
        return self._sync_markers() or changed

    def _arm(self, fleet: list, now: float) -> list:
        """The sessions as the lens should show them.

        A session counts as asking only after it has read asking for ARM_S
        (three polls in a row), so a prompt that resolves itself or is
        answered at once changes nothing on the object, its marker included.
        Until then it keeps its previous look. Each session arms on its own,
        so a second session's brief prompt can't turn the marker row either.

        An asking you clicked (you are on your way to it) shows as working
        until its session file changes.
        """
        shown, asking_now = [], set()
        for rec in fleet:
            key, st = rec["_key"], rec["effective_state"]
            if st == "asking" and self.acked.get(key) == rec["ts"]:
                st = "working"
            if st == "asking":
                asking_now.add(key)
                since = self.ask_since.setdefault(key, now)
                if now - since < ARM_S - 0.05:          # 0.05: poll timing jitter
                    st = self.last_look.get(key, "working")
            else:
                self.last_look[key] = st
            shown.append(rec if st == rec["effective_state"] else {**rec, "effective_state": st})
        keys = {r["_key"] for r in fleet}
        self.ask_since = {k: t for k, t in self.ask_since.items() if k in asking_now}
        self.last_look = {k: st for k, st in self.last_look.items() if k in keys}
        self.acked = {r["_key"]: r["ts"] for r in fleet if self.acked.get(r["_key"]) == r["ts"]}
        return shown

    def _sync_markers(self, snap: bool = False) -> bool:
        win = winning_asking(self.fleet)
        before = [(k, m.state, m.live) for k, m in self.row.marks.items()]
        self.row.sync(marker_sessions(self.fleet, self.row.order), self.shown == "asking",
                      win["_key"] if win else None, snap=snap)
        return before != [(k, m.state, m.live) for k, m in self.row.marks.items()]

    def commit(self, state: str, now: float, quiet: bool = False) -> None:
        """Change what the lens shows: start the crossfade, and for asking
        decide between a full entrance and a quiet one."""
        if self.shown == "asking":
            self.last_ask_end = now
        if state == "asking":
            self.A.quiet = quiet or now - self.last_ask_end < REASK_QUIET_S
            if not self.A.quiet:
                self.A.sc_v += 0.9                # the object leans toward you once
        self._from_pal = self.pal                 # fade from wherever the blend is
        self.fade_secs = 0.0
        self.shown = state
        if state == "done":
            self.play("chime")
        if self.on_state_change:
            self.on_state_change(state)
        self._sync_markers()

    def tick(self, dt: float, now: float, pointer_near: bool = False) -> None:
        """Advance one frame of dt seconds; now is the wall clock (for the bell)."""
        self.fade_secs += dt
        self.pal = fade_palette(self._from_pal, self.shown, self.fade_secs)
        step_anim(self.A, self.shown, self.pal, dt, lambda: self._bell(now))
        self.row.frozen = pointer_near
        self.row.step(dt)

    def _bell(self, now: float) -> None:
        """The beam has just faced you in a full entrance: one bell, unless one
        rang in the last minute."""
        if now - self.last_bell >= BELL_GAP_S:
            self.last_bell = now
            self.play("bell")

    def frame_rate(self, busy: bool = False) -> int:
        return frame_rate(self.shown, self.fade_secs, self.A, busy or self.row.busy())

    def click_session(self, kind: Optional[str], key: Optional[str]) -> Optional[dict]:
        """The session record a click focuses, or None (do nothing).

        Clicking a session that is asking also acknowledges it: you are on
        your way, so the lens stops calling for it (see _arm). Beacon can't
        see you approve a prompt, so this is how it learns early.
        """
        rec = None
        if kind == "marker":
            m = self.row.marks.get(key)
            if m is not None and m.live:          # never a session that has gone
                rec = next((r for r in self.raw_fleet if r["_key"] == key), m.rec)
        elif kind == "lens":
            rec = lens_click_session(self.raw_fleet)
        if rec is not None and rec.get("effective_state") == "asking":
            self.acked[rec["_key"]] = rec["ts"]
        return rec


# --------------------------------------------------------------------- scenes
# A scene is one look for the same state logic. Lens (above) owns the states,
# arming, the bell and the click rules; a scene only decides how they look and
# where things are: the window's size and click mask, where it sits on the
# screen, how a frame is drawn, what a press or a hover is aimed at, where the
# hover label goes and how often to redraw. The window (Beacon, below) asks
# its scene for all of these, so a new look never touches the state logic.
#
# Every number a scene returns is in points at Size 1.0; the window applies
# the Size zoom itself. `render` takes the same inputs as render_scene, so
# tools and tests can draw any scene offscreen without a window.

class Scene:
    """The interface every scene implements. The defaults suit a scene that
    has nothing of its own to animate."""
    name = ""                 # key in SCENES and in prefs.json
    title = ""                # shown in the menu
    # Multiplies the Size menu's zoom. A scene designed much larger than the
    # lens sets it below 1, so "Small" means about the same on-screen size in
    # every scene.
    base_zoom = 1.0

    # ----- window
    def size(self) -> tuple:
        """(width, height) of the window in pt at Size 1.0."""
        raise NotImplementedError

    def mask(self, zoom: float) -> QRegion:
        """The click mask in window pixels: clicks elsewhere fall through."""
        raise NotImplementedError

    def mask_key(self) -> tuple:
        """Changes whenever mask() would; the window re-applies the mask
        only then, never once per frame."""
        return ()

    # ----- position (g is the screen's usable area, w and h the window size)
    def default_position(self, g: QRect, w: int, h: int) -> tuple:
        raise NotImplementedError

    def keep_visible(self, x: int, y: int, g: QRect, zoom: float, w: int, h: int) -> tuple:
        return max(g.left(), min(x, g.right() + 1 - w)), max(g.top(), min(y, g.bottom() + 1 - h))

    def drop(self, x: int, y: int, g: QRect, zoom: float, w: int, h: int) -> tuple:
        """Where the window settles when a drag ends (default: where it is)."""
        return x, y

    def resized(self, pos: tuple, old_zoom: float, zoom: float, old_size: tuple,
                size: tuple) -> tuple:
        """The new window position after a Size change."""
        return pos

    def restore_position(self, saved: dict, g: QRect, w: int, h: int) -> Optional[tuple]:
        """The position saved in window.json, or None for the default."""
        return None

    def position_record(self, x: int, y: int) -> dict:
        """What to merge into window.json for this position."""
        return {}

    # ----- state (called after every Lens.poll and every Lens.tick)
    def sync(self, lens: "Lens", forced: Optional[str] = None, snap: bool = False) -> bool:
        """Take the latest poll. Returns True if anything visible changed."""
        return False

    def step(self, dt: float, lens: "Lens", pointer_near: bool) -> None:
        pass

    def frame(self, lens: "Lens", busy: bool) -> tuple:
        """(frames per second: 60, 30 or 0, rect in pt to repaint or None
        for the whole window)."""
        raise NotImplementedError

    # ----- drawing
    def markers(self, lens: "Lens"):
        """What render() gets as `markers`."""
        return ()

    def render(self, p: QPainter, pal: dict, A: "Anim", markers=(),
               hover_id: Optional[str] = None) -> None:
        raise NotImplementedError

    def paint(self, p: QPainter, lens: "Lens", hover_id: Optional[str]) -> None:
        self.render(p, lens.pal, lens.A, self.markers(lens), hover_id)

    # ----- pointer (x, y in window pt at Size 1.0)
    def pointer_near(self, x: float, y: float) -> bool:
        return False

    def hover_key(self, x: float, y: float, lens: "Lens") -> Optional[str]:
        return None

    def press_target(self, x: float, y: float, lens: "Lens") -> tuple:
        """(kind, key) for Lens.click_session, decided at mouse-down."""
        return None, None

    def set_pressed(self, lens: "Lens", kind: Optional[str], key: Optional[str],
                    down: bool) -> None:
        pass

    # ----- hover label
    def label_text(self, lens: "Lens", key: str) -> Optional[tuple]:
        """(folder, state word) for a hovered key, or None for no label."""
        return None

    def place_label(self, label: "HoverLabel", key: str, lens: "Lens", origin: QPointF,
                    zoom: float, scr: Optional[QRect], alpha: float) -> None:
        raise NotImplementedError

    # ----- hosting (only scenes that put their own widgets in the window,
    # like the web scenes in scene_web.py, need these)
    def attach(self, window: "Beacon") -> None:
        """The scene has become the window's scene; the window already has
        this scene's size and position."""

    def detach(self) -> None:
        """The window is dropping this scene: remove anything attach added."""

    # True if the window must get a new native window after this scene
    # (a web scene sets NSWindow flags that cannot be undone).
    fresh_window_after = False

    def ready_to_show(self) -> bool:
        """After a scene switch, may the window fade in yet? A web scene
        waits until its page has drawn."""
        return True


class LensScene(Scene):
    """The Beacon Lens: everything above this section, unchanged."""
    name, title = "lens", "Lens"

    def size(self) -> tuple:
        return WIN, WIN

    def mask(self, zoom: float) -> QRegion:
        r = MASK_R * zoom
        return QRegion(QRect(math.floor(CX * zoom - r), math.floor(CY * zoom - r),
                             math.ceil(2 * r) + 1, math.ceil(2 * r) + 1), QRegion.Ellipse)

    def default_position(self, g: QRect, w: int, h: int) -> tuple:
        return g.x() + g.width() - 2 - w, g.y() + g.height() - 2 - h

    def keep_visible(self, x: int, y: int, g: QRect, zoom: float, w: int, h: int) -> tuple:
        m = int((CX - R_OUT) * zoom)          # the transparent margin may hang off
        x = max(g.left() - m, min(x, g.right() + 1 - w + m))
        y = max(g.top() - m, min(y, g.bottom() + 1 - h + m))
        return x, y

    def resized(self, pos: tuple, old_zoom: float, zoom: float, old_size: tuple,
                size: tuple) -> tuple:
        """Keep the object's centre where it is."""
        centre = QPointF(pos[0], pos[1]).toPoint() + QPointF(CX * old_zoom, CY * old_zoom).toPoint()
        return centre.x() - round(CX * zoom), centre.y() - round(CY * zoom)

    def restore_position(self, saved: dict, g: QRect, w: int, h: int) -> Optional[tuple]:
        try:
            x, y = int(saved["x"]), int(saved["y"])
        except (KeyError, TypeError, ValueError):
            return None
        if saved.get("v", 1) < 2:
            # saved by the old 264 x 292 globe: keep its centre in place
            x, y = x + 132 - int(CX), y + 142 - int(CY)
        return x, y

    def position_record(self, x: int, y: int) -> dict:
        return {"x": x, "y": y, "v": 2}

    def frame(self, lens: "Lens", busy: bool) -> tuple:
        fps = lens.frame_rate(busy)
        if fps == 30 and lens.shown == "asking":
            return fps, QRectF(path_dirty_rect(lens.A.sc))   # only the shimmer moves
        return fps, None

    def markers(self, lens: "Lens"):
        return lens.row.visible()

    def render(self, p: QPainter, pal: dict, A: "Anim", markers=(),
               hover_id: Optional[str] = None) -> None:
        render_scene(p, pal, A, markers, hover_id)

    def pointer_near(self, x: float, y: float) -> bool:
        return math.hypot(x - CX, y - CY) <= NEAR_R

    def hover_key(self, x: float, y: float, lens: "Lens") -> Optional[str]:
        return hit_marker(x, y, lens.row.visible(), lens.A.sc)

    def press_target(self, x: float, y: float, lens: "Lens") -> tuple:
        return press_target(x, y, lens.row.visible(), lens.A.sc)

    def set_pressed(self, lens: "Lens", kind: Optional[str], key: Optional[str],
                    down: bool) -> None:
        lens.A.pressed = down and kind is not None     # a small physical "press"

    def label_text(self, lens: "Lens", key: str) -> Optional[tuple]:
        m = lens.row.marks.get(key)
        if m is None or not m.live:
            return None
        return m.folder, STATE_WORD.get(m.state, m.state)

    def place_label(self, label: "HoverLabel", key: str, lens: "Lens", origin: QPointF,
                    zoom: float, scr: Optional[QRect], alpha: float) -> None:
        m = lens.row.marks[key]
        gap, y = label_anchor(m, lens.A.sc)   # unzoomed points
        mirror = scr is not None and origin.x() + CX * zoom < scr.center().x()   # left half
        edge_x = origin.x() + (CX + (gap if mirror else -gap)) * zoom
        label.place(m.folder, STATE_WORD.get(m.state, m.state),
                    edge_x, origin.y() + y * zoom, mirror, alpha)


# name -> (menu title, "module:Class"). Scenes other than the lens live in
# their own files next to this one and are imported when first chosen.
SCENES = {"lens": ("Lens", None),
          "doorway": ("Doorway", "scene_doorway:DoorwayScene"),
          "ferro": ("Ferro", "scene_web:FerroScene"),            # web pages in web/
          "heliostat": ("Heliostat", "scene_web:HeliostatScene")}
DEFAULT_SCENE = "lens"


def is_web_scene(name: str) -> bool:
    """True for a scene drawn by a web page (Qt WebEngine)."""
    where = SCENES.get(name, (None, None))[1]
    return bool(where) and where.startswith("scene_web:")


def prepare_web_engine(prefs: dict) -> None:
    """Call before the QApplication exists. Qt WebEngine needs shared OpenGL
    contexts, and that can only be switched on now; it costs nothing until a
    web view exists. WebEngine itself is imported here only when Beacon
    starts in a web scene, so Lens and Doorway users never load it (choosing
    a web scene later imports it then)."""
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    if is_web_scene(scene_from_prefs(prefs)):
        try:
            import scene_web
            scene_web.preload()
        except Exception:                     # noqa: BLE001 - make_scene reports and falls back
            pass


def make_scene(name: str) -> Scene:
    """A fresh scene object by name. Unknown names, and a scene whose file
    is missing or fails to import, give the lens (Beacon must always start)."""
    title, where = SCENES.get(name, SCENES[DEFAULT_SCENE])
    if where is None:
        return LensScene()
    module, cls = where.split(":")
    try:
        return getattr(__import__(module), cls)()
    except Exception as e:                    # noqa: BLE001 - any import failure
        log.warning("Beacon: scene %r failed to load (%r); using the lens", name, e)
        return LensScene()


def scene_from_prefs(prefs: dict) -> str:
    """The remembered scene, or the lens if none (or an unknown one) is saved."""
    name = prefs.get("scene", DEFAULT_SCENE)
    return name if isinstance(name, str) and name in SCENES else DEFAULT_SCENE


SCENE_FADE_OUT_S = 0.15       # switching scene: fade the window out...
SCENE_FADE_IN_S = 0.20        # ...swap, and fade the new scene in


class Beacon(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)

        self.sounds = ensure_sounds()
        self.prefs, changed = migrate_prefs(load_prefs())
        self.sound_mode = self.prefs.get("sound", DEFAULT_SOUND)
        if not isinstance(self.sound_mode, str) or self.sound_mode not in SOUND_MODES:
            self.sound_mode = DEFAULT_SOUND
        if changed:
            save_prefs(self.prefs)
        self.size_name = self.prefs.get("size", DEFAULT_SIZE)
        if not isinstance(self.size_name, str) or self.size_name not in SIZES:
            self.size_name = DEFAULT_SIZE
        self.zoom = SIZES[self.size_name][1]

        fleet = live_sessions()
        self.lens = Lens(overall_state(fleet), fleet)
        self.lens.play = self._play
        self.A = self.lens.A                      # shorthand: the animation state

        self._forced: Optional[str] = None
        self._tour = False
        self._tour_i = 0
        self._tour_next = 0.0
        self._shown_forced: Optional[str] = None  # what the last poll forced, if anything

        self.scene_name = scene_from_prefs(self.prefs)
        self.scene = make_scene(self.scene_name)
        if self.scene.name != self.scene_name:    # it failed to load: remember the lens
            self.scene_name = self.prefs["scene"] = self.scene.name
            save_prefs(self.prefs)
        self.scene.sync(self.lens, None, snap=True)
        self._mask_key = None
        self._apply_zoom()

        self._press = None           # (local pos, global pos, kind, key) at mouse-down
        self._dragging = False
        self._pointer_near = False
        self._hover_pending: Optional[str] = None
        self._hover_wait = 0.0
        self._hover_id: Optional[str] = None
        self._hover_a = 0.0
        self._hover_v = 0.0
        self.label = HoverLabel()
        self._switch_to: Optional[str] = None     # scene being faded to
        self._fade = 1.0                          # window opacity while switching

        self._restore_position()
        self.scene.attach(self)

        self._timer = QTimer(self)                # frames; stopped when nothing moves
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._last_tick = time.monotonic()
        self._poll_timer = QTimer(self)           # detection, independent of drawing
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start(int(POLL_S * 1000))
        self._level_timer = QTimer(self)
        self._level_timer.timeout.connect(lambda: _float_above_all(self))
        self._level_timer.start(500)
        _float_above_all(self)
        self._kick()

    # ----- size
    def _apply_zoom(self):
        """Size the window and its click mask for the current size and scene.
        The drawing itself is zoomed in paintEvent."""
        self.zoom = SIZES[self.size_name][1] * self.scene.base_zoom
        w, h = self.scene.size()
        self.win_w, self.win_h = round(w * self.zoom), round(h * self.zoom)
        self.setFixedSize(self.win_w, self.win_h)
        self._mask_key = None
        self._update_mask()

    def _update_mask(self):
        """Clicks outside the scene's mask fall through to whatever is
        underneath. Re-applied only when the scene says it changed."""
        key = (self.zoom, self.scene.mask_key())
        if key != self._mask_key:
            self._mask_key = key
            self.setMask(self.scene.mask(self.zoom))

    def set_size(self, name: str):
        """Change size from the menu; the scene decides what stays in place."""
        if name not in SIZES or name == self.size_name:
            return
        old_zoom, old_size = self.zoom, (self.win_w, self.win_h)
        self.size_name = name
        self._apply_zoom()
        x, y = self.scene.resized((self.x(), self.y()), old_zoom, self.zoom, old_size,
                                  (self.win_w, self.win_h))
        self.move(*self._keep_visible(x, y))
        self.prefs["size"] = name
        save_prefs(self.prefs)
        self._save_position()
        self._place_label()
        self.update()

    # ----- scene
    def set_scene(self, name: str):
        """Switch scene from the menu: a short fade out, swap, fade in. The
        Lens object is kept, so no state is lost, nothing re-arms, no bell."""
        if name not in SCENES or (name == self.scene_name and self._switch_to is None):
            return
        self._switch_to = name
        self._kick()

    def _swap_scene(self, name: str):
        """The instant part of a scene switch (the window is faded out)."""
        old = self.scene
        old.detach()
        if old.fresh_window_after:
            self._fresh_native_window()
        self.scene = make_scene(name)
        self.scene_name = name = self.scene.name  # the lens, if that scene failed to load
        self.scene.sync(self.lens, self._shown_forced, snap=True)
        self._hover_pending, self._hover_id, self._hover_a, self._hover_v = None, None, 0.0, 0.0
        self.label.hide()
        self._apply_zoom()
        self._restore_position()
        self.scene.attach(self)
        self.prefs["scene"] = name
        save_prefs(self.prefs)
        self.update()

    def _fresh_native_window(self):
        """Give this widget a new NSWindow (while it is faded out). A web
        scene sets NSWindow.ignoresMouseEvents by hand, and macOS has no way
        back to a window's starting state, in which clicks pass through its
        transparent pixels; the Lens and Doorway masks rely on that state."""
        handle = self.windowHandle()
        if handle is None:
            return
        was_visible = self.isVisible()
        handle.destroy()
        if was_visible:
            self.setWindowOpacity(0.0)
            self.show()
            _float_above_all(self)

    def _step_fade(self, dt: float) -> bool:
        """Advance a scene switch. Returns True while it is still running."""
        if self._switch_to is not None:
            self._fade = max(0.0, self._fade - dt / SCENE_FADE_OUT_S)
            if self._fade <= 0.0:
                name, self._switch_to = self._switch_to, None
                if name != self.scene_name:
                    self._swap_scene(name)
        elif self._fade < 1.0:
            if self._fade > 0.0 or self.scene.ready_to_show():   # a web page draws first
                self._fade = min(1.0, self._fade + dt / SCENE_FADE_IN_S)
        else:
            return False
        self.setWindowOpacity(smoothstep(self._fade))
        return True

    # ----- position
    def _screen_geometry(self, x: int, y: int) -> Optional[QRect]:
        scr = QGuiApplication.screenAt(QRect(x, y, self.win_w, self.win_h).center())
        return scr.availableGeometry() if scr is not None else None

    def _default_position(self, screen=None):
        scr = screen or QApplication.primaryScreen()
        if scr is None:
            return 0, 0
        return self.scene.default_position(scr.availableGeometry(), self.win_w, self.win_h)

    def _keep_visible(self, x: int, y: int) -> tuple:
        """Clamp a window position so the whole object stays on its screen."""
        g = self._screen_geometry(x, y)
        if g is None:                         # that screen is gone
            return self._default_position()
        return self.scene.keep_visible(x, y, g, self.zoom, self.win_w, self.win_h)

    def _restore_position(self):
        x, y = self._default_position()
        scr = QApplication.primaryScreen()
        try:
            d = json.loads(WINDOW_JSON.read_text())
            if isinstance(d, dict) and scr is not None:
                pos = self.scene.restore_position(d, scr.availableGeometry(),
                                                  self.win_w, self.win_h)
                if pos is not None:
                    x, y = pos
        except (OSError, ValueError):
            pass
        self.move(*self._keep_visible(x, y))

    def _save_position(self):
        """Merge this scene's position into window.json, keeping the other
        scenes' keys."""
        try:
            d = json.loads(WINDOW_JSON.read_text())
            d = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            d = {}
        d.update(self.scene.position_record(self.x(), self.y()))
        try:
            HOME.mkdir(parents=True, exist_ok=True)
            WINDOW_JSON.write_text(json.dumps(d))
        except OSError:
            pass

    # ----- modes (keys and the tray menu both go through these)
    def mode(self) -> str:
        """'live', 'tour', or the forced state's name."""
        return "tour" if self._tour else (self._forced or "live")

    def set_live(self):
        self._forced, self._tour = None, False
        self._poll()

    def set_tour(self, on: bool = True):
        self._tour, self._forced = on, None
        self._tour_i, self._tour_next = 0, 0.0
        self._poll()

    def force(self, state: str):
        self._forced, self._tour = state, False
        self._poll()

    def set_sound_mode(self, mode: str):
        self.sound_mode = mode
        self.prefs["sound"] = mode
        save_prefs(self.prefs)

    def _play(self, name: str):
        if sound_allowed(self.sound_mode, name):
            play(self.sounds, name)

    # ----- detection -> what the lens shows
    def _poll(self):
        now = time.time()
        if self._tour:                            # tour and forced show no markers
            if now >= self._tour_next:
                self._tour_i = (self._tour_i + 1) % len(STATES) if self._tour_next else 0
                self._tour_next = now + 6.0
            forced, fleet = STATES[self._tour_i], []
        elif self._forced:
            forced, fleet = self._forced, []
        else:                                     # live: the lens arms asking itself
            forced, fleet = None, live_sessions(now)
        self._shown_forced = forced
        changed = self.lens.poll(fleet, now, forced)
        if self.scene.sync(self.lens, forced) or changed:
            self._kick()

    # ----- frames
    def _kick(self):
        """Make sure frames are running (something changed)."""
        if not self._timer.isActive():
            self._last_tick = time.monotonic() - 1 / 60
            self._timer.start(16)

    def _tick(self):
        now = time.monotonic()
        dt = min(MAX_DT, max(0.0, now - self._last_tick))
        self._last_tick = now
        fading = self._step_fade(dt)
        self.lens.tick(dt, time.time(), self._pointer_near)
        self.scene.step(dt, self.lens, self._pointer_near)
        self._update_mask()
        label_busy = self._step_hover(dt)
        fps, rect = self.scene.frame(self.lens, label_busy or fading)
        if rect is not None:                      # only part of the scene moves
            z = self.zoom
            self.update(QRectF(rect.x() * z, rect.y() * z, rect.width() * z,
                               rect.height() * z).toAlignedRect())
        else:
            self.update()
        if fps == 0:
            self._timer.stop()                # still scenes cost nothing
        else:
            interval = 16 if fps == 60 else 33
            if self._timer.interval() != interval:
                self._timer.setInterval(interval)

    def _step_hover(self, dt: float) -> bool:
        """Hover label: shows after a 200 ms dwell on a marker, springs in and
        out. Returns True while it is still moving."""
        if self._hover_pending:
            self._hover_wait += dt
            if self._hover_wait > HOVER_DWELL_S and self._hover_id != self._hover_pending:
                self._hover_id, self._hover_a, self._hover_v = self._hover_pending, 0.0, 0.0
        target = 1.0 if self._hover_pending and self._hover_id == self._hover_pending else 0.0
        t = 0.0
        while t < dt - 1e-9:
            h = min(SUBSTEP, dt - t)
            self._hover_a, self._hover_v = spring_step(self._hover_a, self._hover_v,
                                                       target, 300, 0.85, h)
            t += h
        if not target and self._hover_a < 0.02:
            self._hover_id = None
        self._place_label()
        waiting = self._hover_pending is not None and self._hover_id != self._hover_pending
        return waiting or abs(self._hover_a - target) > 0.002 or abs(self._hover_v) > 0.01

    def _place_label(self):
        text = self.scene.label_text(self.lens, self._hover_id) if self._hover_id else None
        if text is None or self._hover_a < 0.01 or self._dragging or self._fade < 1.0:
            if self.label.isVisible():
                self.label.hide()
            return
        origin = self.mapToGlobal(QPointF(0, 0))
        scr = self.screen().availableGeometry() if self.screen() else None
        self.scene.place_label(self.label, self._hover_id, self.lens, origin, self.zoom,
                               scr, _clamp(self._hover_a))

    def paintEvent(self, ev):
        p = QPainter(self)
        p.scale(self.zoom, self.zoom)         # all drawing below is in unzoomed points
        hover = self._hover_id if self._hover_a > 0.01 else None
        self.scene.paint(p, self.lens, hover)
        p.end()

    # ----- pointer
    def _set_pointer(self, pos: Optional[QPointF]):
        near = pos is not None and self.scene.pointer_near(pos.x(), pos.y())
        key = self.scene.hover_key(pos.x(), pos.y(), self.lens) if pos is not None else None
        if near != self._pointer_near or key != self._hover_pending:
            self._pointer_near = near
            if key != self._hover_pending:
                self._hover_pending, self._hover_wait = key, 0.0
            self._kick()

    def mousePressEvent(self, ev):
        if ev.button() != Qt.LeftButton:
            return
        pos = ev.position() / self.zoom       # pointer in unzoomed points
        kind, key = self.scene.press_target(pos.x(), pos.y(), self.lens)
        # Keep the raw window position too: dragging moves the window by it.
        self._press = (ev.position(), ev.globalPosition(), kind, key)   # target decided now
        self._dragging = False
        if kind is not None:
            self.scene.set_pressed(self.lens, kind, key, True)
            self._kick()

    def mouseMoveEvent(self, ev):
        if self._press is None:
            self._set_pointer(ev.position() / self.zoom)
            return
        start_local, start_global = self._press[0], self._press[1]
        delta = ev.globalPosition() - start_global
        if not self._dragging and math.hypot(delta.x(), delta.y()) >= CLICK_SLOP:
            self._dragging = True
            self.scene.set_pressed(self.lens, self._press[2], self._press[3], False)
            self._kick()
        if self._dragging:
            self.move((ev.globalPosition() - start_local).toPoint())
            self._place_label()

    def mouseReleaseEvent(self, ev):
        if self._press is None or ev.button() != Qt.LeftButton:
            return
        _, _, kind, key = self._press
        self._press = None
        self.scene.set_pressed(self.lens, kind, key, False)
        self._kick()
        if self._dragging:
            self._dragging = False
            g = self._screen_geometry(self.x(), self.y())
            if g is not None:
                self.move(*self.scene.drop(self.x(), self.y(), g, self.zoom,
                                           self.win_w, self.win_h))
                self._update_mask()
            self._save_position()
            return
        rec = self.lens.click_session(kind, key)
        if rec:                                   # otherwise: nothing at all
            threading.Thread(target=focus_session, args=(rec,), daemon=True).start()
            self._poll()                          # an acknowledged asking stops now

    def leaveEvent(self, ev):
        self._set_pointer(None)

    def contextMenuEvent(self, ev):
        """Right-click (or two-finger click) on the object opens the same menu
        as the menu-bar icon."""
        menu = getattr(self, "menu", None)
        if menu is not None:
            menu.popup(ev.globalPos())

    def keyPressEvent(self, ev):
        k = ev.key()
        if k == Qt.Key_Escape:
            self.hide()
            self.label.hide()
        elif Qt.Key_1 <= k <= Qt.Key_6:
            self.force(STATES[k - Qt.Key_1])
        elif k == Qt.Key_0:
            self.set_live()
        elif k == Qt.Key_T:
            self.set_tour(not self._tour)


# ----------------------------------------------------------------------- tray
def render_tray_icon(p: QPainter, state: str) -> None:
    """The 16 pt monochrome menu-bar icon for a state, in black on clear."""
    p.setRenderHint(QPainter.Antialiasing, True)
    ink = QColor(0, 0, 0)
    ring = QPen(ink, 1.2)
    p.setBrush(Qt.NoBrush)
    if state == "asking":                     # filled disc, knocked-out centre
        p.setPen(Qt.NoPen)
        p.setBrush(ink)
        p.drawEllipse(QPointF(8, 8), 6, 6)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.drawEllipse(QPointF(8, 8), 2, 2)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        return
    if state == "resting":
        ring.setColor(QColor(0, 0, 0, 128))
    if state == "confused":
        ring.setDashPattern([2 / 1.2, 1.6 / 1.2])
    p.setPen(ring)
    p.drawEllipse(QPointF(8, 8), 5.5, 5.5)
    p.setPen(Qt.NoPen)
    p.setBrush(ink)
    if state == "idle":
        p.drawEllipse(QPointF(8, 8), 1.4, 1.4)
    elif state == "working":
        p.drawPolygon(QPolygonF([QPointF(8, 8), QPointF(12.6, 6.2), QPointF(12.6, 9.8)]))
    elif state == "done":
        tick = QPainterPath(QPointF(5.6, 8.2))
        tick.lineTo(7.3, 9.8)
        tick.lineTo(10.6, 6.4)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ink, 1.3))
        p.drawPath(tick)


def tray_icon(state: str) -> QIcon:
    pm = QPixmap(32, 32)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    render_tray_icon(p, state)
    p.end()
    icon = QIcon(pm)
    icon.setIsMask(True)                      # a template icon: follows the menu bar
    return icon


def main():
    prepare_web_engine(load_prefs())
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    w = Beacon()
    w.show()

    tray = QSystemTrayIcon(tray_icon(w.lens.shown))
    w.lens.on_state_change = lambda st: tray.setIcon(tray_icon(st))
    menu = QMenu()
    keep = []                                 # QActions must outlive main()

    def action(text, slot, parent=menu, group=None, checkable=False):
        a = QAction(text, parent)
        a.setCheckable(checkable)
        a.triggered.connect(slot)
        if group is not None:
            group.addAction(a)
        parent.addAction(a)
        keep.append(a)
        return a

    def show_hide():
        w.setVisible(not w.isVisible())
        if not w.isVisible():
            w.label.hide()

    action("Show / Hide", show_hide)
    menu.addSeparator()
    modes = QActionGroup(menu)                # Live / Tour / Force: exactly one
    mode_actions = {
        "live": action("Live (follow Claude Code)", w.set_live, group=modes, checkable=True),
        "tour": action("Tour (cycle the six states, 6 s each)", lambda: w.set_tour(True),
                       group=modes, checkable=True),
    }
    force_menu = menu.addMenu("Force state")
    for st in STATES:
        mode_actions[st] = action(st.capitalize(), lambda _=False, st=st: w.force(st),
                                  parent=force_menu, group=modes, checkable=True)

    sound_menu = menu.addMenu("Sound")
    sounds = QActionGroup(sound_menu)
    sound_actions = {m: action(label, lambda _=False, m=m: w.set_sound_mode(m),
                               parent=sound_menu, group=sounds, checkable=True)
                     for m, label in SOUND_MODES.items()}
    scene_menu = menu.addMenu("Scene")
    scenes = QActionGroup(scene_menu)
    scene_actions = {n: action(title, lambda _=False, n=n: w.set_scene(n),
                               parent=scene_menu, group=scenes, checkable=True)
                     for n, (title, _where) in SCENES.items()}
    size_menu = menu.addMenu("Size")
    sizes = QActionGroup(size_menu)
    size_actions = {n: action(label, lambda _=False, n=n: w.set_size(n),
                              parent=size_menu, group=sizes, checkable=True)
                    for n, (label, _zoom) in SIZES.items()}
    menu.addSeparator()
    action("Quit Beacon", app.quit)

    def sync_checks():                        # keys can change the mode too
        mode_actions[w.mode()].setChecked(True)
        sound_actions[w.sound_mode].setChecked(True)
        scene_actions[w._switch_to or w.scene_name].setChecked(True)
        size_actions[w.size_name].setChecked(True)
    menu.aboutToShow.connect(sync_checks)
    sync_checks()

    # The menu is opened by hand instead of with tray.setContextMenu(menu).
    # On macOS 27 Qt 6.9 crashes inside its own status-item code as soon as a
    # menu attached that way starts tracking (it asks a non-mouse event for a
    # click count). Popping the same QMenu up ourselves avoids that path.
    def show_menu(*_):
        sync_checks()
        menu.popup(QCursor.pos())
    tray.activated.connect(show_menu)
    w.menu = menu                             # right-click on the object opens it too
    tray.setToolTip("Beacon — when Claude needs you, the beacon turns to you")
    tray._refs = (menu, modes, sounds, scenes, sizes, keep)  # keep from GC
    tray.show()

    app.exec()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Claude Code hook -> the session file Beacon reads.

Claude Code runs this on each lifecycle event with the event JSON on stdin.
It writes ~/.ai-desktop-toy/sessions/<session_id>.json:

    {"state": "asking", "ts": 1727000000.0, "session": "...",
     "transcript": "/path/to/transcript.jsonl", "cwd": "/Users/me/shop",
     "term": "iTerm.app", "iterm_id": "...", "tty": "/dev/ttys003",
     "app_id": "com.googlecode.iterm2",
     "event": "PermissionRequest", "project": "shop",
     "reason": "Bash: npm run build"}

The terminal fields let a click on Beacon jump back to the right window.
"event", "project" and "reason" were added later. The folder is shared with
other tools, so fields are only ever added, never renamed or removed, and
Beacon still reads files that lack the new ones.

    event    the hook event that wrote the file. Its presence also tells
             Beacon the file comes from this hook, which deletes it on
             SessionEnd (so an open but quiet session can safely stay "idle").
    project  the folder name of cwd, e.g. "shop".
    reason   a short single line saying what Claude is waiting for, when the
             event tells us: the tool or command needing permission, or the
             first line of Claude's question. Empty otherwise.

Strictly side-effect free for Claude: stdlib only, prints nothing, always
exits 0, and never raises (a broken hook must not get in Claude's way).
Registered by `python3 hooks/install.py`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SESSIONS_DIR = Path.home() / ".ai-desktop-toy" / "sessions"
CLEANUP_AFTER_SEC = 86400.0

# Event -> state. Tuned for precision over recall: only a real permission
# prompt or a question to the user becomes "asking", and only an API error
# ending the turn becomes "confused" (a failing tool call is normal work).
EVENT_STATE = {
    "SessionStart": "idle",
    "UserPromptSubmit": "working",
    "PreToolUse": "working",
    "PostToolUse": "working",
    "PostToolUseFailure": "working",
    "PermissionRequest": "asking",
    "SubagentStart": "working",
    "SubagentStop": "working",
    "PreCompact": "working",
    "PostCompact": "working",
    "Stop": "done",
    "StopFailure": "confused",
}
QUESTION_TOOLS = {"AskUserQuestion"}          # Claude asking you something
ASKING_NOTIFICATIONS = {"permission_prompt", "elicitation_dialog",
                        "elicitation_url_dialog", "agent_needs_input"}
REASON_MAX = 80                                # characters, ellipsis included


def state_for(event: dict) -> str | None:
    """The state an event implies, or None to leave the file unchanged."""
    name = event.get("hook_event_name", "")
    if name == "PreToolUse" and event.get("tool_name") in QUESTION_TOOLS:
        return "asking"
    if name == "Notification":
        kind = event.get("notification_type") or ""
        if kind in ASKING_NOTIFICATIONS:
            return "asking"
        if not kind and "permission" in str(event.get("message", "")).lower():
            return "asking"
        return None                            # idle reminders etc.: no change
    return EVENT_STATE.get(name)


def _one_line(text, limit: int = REASON_MAX) -> str:
    """The first non-blank line of text, cut to `limit` characters."""
    line = next((ln.strip() for ln in str(text).splitlines() if ln.strip()), "")
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "\u2026"  # "\u2026"


def _first_question(tool_input: dict) -> str:
    """AskUserQuestion's input is {"questions": [{"question": ...}, ...]}."""
    questions = tool_input.get("questions")
    if isinstance(questions, list) and questions and isinstance(questions[0], dict):
        return str(questions[0].get("question") or "")
    return str(tool_input.get("question") or "")


def _describe_tool(tool: str, tool_input: dict) -> str:
    """'Bash: npm run build', 'Edit: beacon.py', or just the tool name."""
    detail = tool_input.get("command") or tool_input.get("url") or ""
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not detail and path:
        detail = os.path.basename(str(path))   # a full path is too long to read
    detail = _one_line(detail) if detail else ""
    return f"{tool}: {detail}" if tool and detail else (tool or detail)


def reason_for(event: dict) -> str:
    """A short line saying what Claude is waiting for, or "" if we can't tell.

    Only events that mean "Claude needs you" (or an error) get a reason; plain
    work events don't need one.
    """
    name = event.get("hook_event_name", "")
    tool = str(event.get("tool_name") or "")
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool in QUESTION_TOOLS and name in ("PreToolUse", "PermissionRequest"):
        return _one_line(_first_question(tool_input))
    if name == "PermissionRequest":
        return _one_line(_describe_tool(tool, tool_input))
    if name in ("Notification", "StopFailure"):
        for key in ("message", "error"):
            value = event.get(key)
            if isinstance(value, dict):        # e.g. {"error": {"message": ...}}
                value = value.get("message")
            if isinstance(value, str) and value.strip():
                return _one_line(value)
    return ""


def project_for(cwd: str) -> str:
    """The folder name of the working directory: '/Users/me/shop' -> 'shop'."""
    return os.path.basename(str(cwd).rstrip("/")) if cwd else ""


def _tty() -> str:
    """The controlling terminal of the nearest ancestor that has one."""
    pid = os.getppid()
    for _ in range(6):
        try:
            out = subprocess.run(["ps", "-o", "ppid=,tty=", "-p", str(pid)],
                                 capture_output=True, text=True, timeout=1).stdout.split()
        except (OSError, subprocess.SubprocessError):
            return ""
        if len(out) < 2:
            return ""
        ppid, tty = out[0], out[1]
        if tty not in ("?", "??", "-"):
            return tty if tty.startswith("/dev/") else f"/dev/{tty}"
        pid = int(ppid)
        if pid <= 1:
            return ""
    return ""


def terminal_info() -> dict:
    env = os.environ
    info = {"term": env.get("TERM_PROGRAM", ""),
            "app_id": env.get("__CFBundleIdentifier", "")}
    iterm = env.get("ITERM_SESSION_ID", "")    # "w0t1p0:UUID"; AppleScript wants the UUID
    if iterm:
        info["iterm_id"] = iterm.split(":", 1)[-1]
    if info["term"] == "Apple_Terminal":
        info["tty"] = _tty()
    return info


def handle(event: dict, sessions_dir: Path = SESSIONS_DIR) -> None:
    session = str(event.get("session_id") or "")
    if not session or "/" in session or session.startswith("."):
        return
    path = sessions_dir / f"{session}.json"
    if event.get("hook_event_name") == "SessionEnd":
        path.unlink(missing_ok=True)
        return
    state = state_for(event)
    if state is None:
        return
    cwd = event.get("cwd", "")
    rec = {"state": state, "ts": time.time(), "session": session,
           "transcript": event.get("transcript_path", ""),
           "cwd": cwd, **terminal_info(),
           # added fields (older readers simply ignore them)
           "event": event.get("hook_event_name", ""),
           "project": project_for(cwd),
           "reason": reason_for(event)}
    sessions_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=sessions_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
        os.replace(tmp, path)                  # atomic: Beacon never reads half a file
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    if event.get("hook_event_name") == "SessionStart":
        _sweep(sessions_dir)


def _sweep(sessions_dir: Path) -> None:
    """Drop files left by sessions that died without a SessionEnd (>1 day old)."""
    cutoff = time.time() - CLEANUP_AFTER_SEC
    for f in sessions_dir.glob("*.json"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def main() -> None:
    try:
        handle(json.loads(sys.stdin.read() or "{}"))
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()

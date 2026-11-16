#!/usr/bin/env python3
"""Claude Code hook -> the session file Beacon reads.

Claude Code runs this on each lifecycle event with the event JSON on stdin.
It writes ~/.ai-desktop-toy/sessions/<session_id>.json:

    {"state": "asking", "ts": 1727000000.0, "session": "...",
     "transcript": "/path/to/transcript.jsonl", "cwd": "/Users/me/shop",
     "term": "iTerm.app", "iterm_id": "...", "tty": "/dev/ttys003",
     "app_id": "com.googlecode.iterm2",
     "event": "PermissionRequest", "project": "shop", "pid": 4242}

The terminal fields let a click on Beacon jump back to the right window.
"event", "project" and "pid" were added later. The folder is shared with
other tools, so fields are only ever added, never renamed or removed, and
Beacon still reads files that lack the new ones.

    event    the hook event that wrote the file. Its presence also tells
             Beacon the file comes from this hook, which deletes it on
             SessionEnd (so an open but quiet session can safely stay "idle").
    project  the folder name of cwd, e.g. "shop".
    pid      the Claude Code process. If it is gone, the session is closed,
             even when SessionEnd never ran (a closed window, a crash).
             Left out if it could not be found.
    ppids    this hook's ancestor processes, nearest first ("123,45,6"). A
             click on Beacon uses it to find the right terminal: the editor
             extension shows the terminal whose shell is in this list.
    start_cwd  the folder the session was first seen in. `cwd` follows Claude
             as it changes folder; the terminal itself stays where it started.
    ask      while state is "asking": which call is waiting for you,
             {"id": its tool-use id, "tool": the tool's name, "agent": the
             subagent's id or ""}. The question stays open until THAT call is
             answered. Other tool calls, and background agents, do not end it.
    last_pre the newest tool call that started ({"id", "tool", "agent", "ts"}),
             used to tell which call a permission prompt belongs to.
    agents   ids of the subagents running now.

Nothing from the conversation (commands, questions, errors) is written. The
only things taken from a tool call are its name and its id.

Strictly side-effect free for Claude: stdlib only, prints nothing, always
exits 0, and never raises (a broken hook must not get in Claude's way).
Registered by `python3 hooks/install.py`.
"""

from __future__ import annotations

import fcntl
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
    "PermissionDenied": "working",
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


def project_for(cwd: str) -> str:
    """The folder name of the working directory: '/Users/me/shop' -> 'shop'."""
    return os.path.basename(str(cwd).rstrip("/")) if cwd else ""


SHELLS = {"sh", "bash", "zsh", "dash", "fish"}


def _parent_and_name(pid: int) -> tuple:
    """(parent pid, command name) of a process, or (0, "") if unknown."""
    try:
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=1).stdout.split(None, 1)
    except (OSError, subprocess.SubprocessError):
        return 0, ""
    if len(out) < 2:
        return 0, ""
    return int(out[0]), out[1].strip()


def claude_pid() -> int:
    """The Claude Code process that ran this hook, or 0 if not found.

    Claude Code may start a hook through a shell, so shells between this
    script and it are skipped. Usually this costs one `ps` call.
    """
    pid = os.getppid()
    for _ in range(3):
        if pid <= 1:
            return 0
        parent, name = _parent_and_name(pid)
        if not name:
            return 0
        if os.path.basename(name).lstrip("-") not in SHELLS:
            return pid
        pid = parent
    return 0


MAX_ANCESTORS = 12


def ancestors() -> list:
    """This hook's ancestor pids, nearest first: the shell that ran it (if
    any), Claude Code, the terminal's shell, the terminal app... One `ps`
    call. [] if the list can't be read."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True,
                             text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    parent = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            parent[int(parts[0])] = int(parts[1])
    chain, pid = [], os.getppid()
    while pid > 1 and len(chain) < MAX_ANCESTORS and pid not in chain:
        chain.append(pid)
        pid = parent.get(pid, 0)
    return chain


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (OSError, TypeError, ValueError):
        return isinstance(pid, int) and pid > 1      # it exists but is not ours
    return True


def process_info(prev: dict, fresh: bool) -> tuple:
    """(Claude Code pid or 0, "ppids" string). Looking these up costs a
    couple of `ps` calls, and this hook runs on every tool call, so the
    answer saved in the session file is reused for as long as that Claude
    Code process is alive. `fresh` (a new session) always looks again."""
    pid, ppids = prev.get("pid"), prev.get("ppids")
    if not fresh and isinstance(pid, int) and isinstance(ppids, str) and ppids and _alive(pid):
        return pid, ppids
    return claude_pid(), ",".join(str(p) for p in ancestors())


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


PRE_PAIR_SEC = 10.0          # a permission prompt belongs to a tool call started this recently
MAX_AGENTS = 32
RESULT_TAIL_BYTES = 262144   # how much of the end of a transcript is searched for a result
LOCK_WAIT_SEC = 1.0


def _read(path: Path) -> dict:
    """The session file as it is now, or {} (missing, half-written, not ours)."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _lock(sessions_dir: Path):
    """Take the folder's lock, or None if it can't be had within a second.

    Tools of one turn start side by side, so two copies of this hook can run
    at the same moment. Each reads the session file and then writes it;
    without a lock the later writer would undo the earlier one (a question
    overwritten by a plain tool call that started with it). Never waits long:
    a hook must not hold Claude up.
    """
    try:
        fd = os.open(sessions_dir, os.O_RDONLY)
    except OSError:
        return None
    deadline = time.time() + LOCK_WAIT_SEC
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.time() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.01)


def _unlock(fd) -> None:
    if fd is not None:
        try:
            os.close(fd)                       # closing releases the lock
        except OSError:
            pass


def transcript_has_result(path: str, tool_id: str) -> bool:
    """True if the end of the transcript holds this tool call's result.

    That is the proof that a call which was waiting for you got its answer,
    whichever answer it was. Saying no to a prompt fires no event at all, but
    it does write the call's (refused) result.
    """
    if not path or not tool_id:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - RESULT_TAIL_BYTES))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return False
    marks = ('"tool_use_id":"%s"' % tool_id, '"tool_use_id": "%s"' % tool_id)
    return any((marks[0] in line or marks[1] in line)
               and ('"type":"user"' in line or '"type": "user"' in line)
               for line in tail.splitlines())


def resolves(name: str, agent: str, tool_id: str, tool: str, ask: dict) -> bool:
    """Does this event mean the call that was waiting for you has been
    answered (or can no longer be)?

    Only the waiting call's own result ends the wait. Any other tool call
    says nothing: tools of the same turn run side by side, and background
    agents keep working while a question sits open.
    """
    ask_agent = str(ask.get("agent") or "")
    if name in ("UserPromptSubmit", "SessionStart"):
        return True                            # you typed something new
    if name in ("Stop", "StopFailure"):
        return not ask_agent                   # the main turn ended, so its question did
    if name == "SubagentStop":
        return bool(ask_agent) and agent == ask_agent
    if name in ("PostToolUse", "PostToolUseFailure", "PermissionDenied"):
        ask_id = str(ask.get("id") or "")
        if ask_id and tool_id:
            return tool_id == ask_id
        ask_tool = str(ask.get("tool") or "")
        return agent == ask_agent and (not ask_tool or tool == ask_tool)
    return False


def _new_ask(name: str, agent: str, tool_id: str, tool: str, prev_ask, last_pre, now: float):
    """(what is waiting, is it the prompt already on file?) for an event
    that means "asking"."""
    if tool_id:
        same = bool(prev_ask) and str(prev_ask.get("id") or "") == tool_id
        return {"id": tool_id, "tool": tool, "agent": agent}, same
    if prev_ask and (name == "Notification"
                     or (str(prev_ask.get("agent") or "") == agent
                         and (not tool or tool == str(prev_ask.get("tool") or "")))):
        # The same prompt announced again (its notification follows the
        # request by a few seconds): nothing new, so nothing rings twice.
        return dict(prev_ask), True
    ask = {"id": "", "tool": tool, "agent": agent}
    if last_pre and str(last_pre.get("agent") or "") == agent \
            and (not tool or tool == str(last_pre.get("tool") or "")):
        try:
            recent = now - float(last_pre.get("ts", 0)) < PRE_PAIR_SEC
        except (TypeError, ValueError):
            recent = False
        if recent:                             # the prompt is about that call
            ask["id"] = str(last_pre.get("id") or "")
            ask["tool"] = tool or str(last_pre.get("tool") or "")
    return ask, False


def handle(event: dict, sessions_dir: Path = SESSIONS_DIR) -> None:
    session = str(event.get("session_id") or "")
    if not session or "/" in session or session.startswith("."):
        return
    path = sessions_dir / f"{session}.json"
    name = str(event.get("hook_event_name") or "")
    if name == "SessionEnd":
        path.unlink(missing_ok=True)
        return
    state = state_for(event)
    if state is None:
        return
    # Looked up before the lock is taken: it can cost a few `ps` calls.
    pid, ppids = process_info(_read(path), fresh=(name == "SessionStart"))
    sessions_dir.mkdir(parents=True, exist_ok=True)
    lock = _lock(sessions_dir)
    try:
        _update(event, name, state, path, pid, ppids)
    finally:
        _unlock(lock)
    if name == "SessionStart":
        _sweep(sessions_dir)


def _update(event: dict, name: str, state: str, path: Path, pid: int, ppids: str) -> None:
    prev = _read(path)
    now = time.time()
    agent = str(event.get("agent_id") or "")           # set when a subagent fired the hook
    tool_id = str(event.get("tool_use_id") or "")
    tool = str(event.get("tool_name") or "")
    transcript = event.get("transcript_path", "")

    # Which subagents are running.
    agents = [a for a in prev["agents"] if isinstance(a, str)] \
        if isinstance(prev.get("agents"), list) else []
    if name == "SessionStart":
        agents = []
    elif name == "SubagentStart" and agent and agent not in agents:
        agents = (agents + [agent])[-MAX_AGENTS:]
    elif name == "SubagentStop" and agent in agents:
        agents.remove(agent)

    last_pre = prev.get("last_pre") if isinstance(prev.get("last_pre"), dict) else None
    prev_ask = prev.get("ask") if prev.get("state") == "asking" \
        and isinstance(prev.get("ask"), dict) else None
    ask, ts, written_by = None, now, name
    if state == "asking":
        ask, same = _new_ask(name, agent, tool_id, tool, prev_ask, last_pre, now)
        if same:
            ts, written_by = prev.get("ts", now), prev.get("event") or name
    elif prev_ask and not resolves(name, agent, tool_id, tool, prev_ask) \
            and not (not prev_ask.get("agent")
                     and transcript_has_result(transcript, str(prev_ask.get("id") or ""))):
        # Something else happened while a question is still open (another
        # tool call, a background agent). You have not answered: stay asking,
        # with the time the question was asked.
        state, ask = "asking", prev_ask
        ts, written_by = prev.get("ts", now), prev.get("event") or name
    if name == "PreToolUse" and tool_id and tool not in QUESTION_TOOLS:
        last_pre = {"id": tool_id, "tool": tool, "agent": agent, "ts": now}

    cwd = event.get("cwd", "")
    rec = {"state": state, "ts": ts, "session": str(event.get("session_id")),
           "transcript": transcript,
           "cwd": cwd, **terminal_info(),
           # added fields (older readers simply ignore them)
           "event": written_by,
           "project": project_for(cwd),
           "start_cwd": prev.get("start_cwd") if isinstance(prev.get("start_cwd"), str)
           and prev.get("start_cwd") else cwd}
    if pid:
        rec["pid"] = pid
    if ppids:
        rec["ppids"] = ppids
    if ask:
        rec["ask"] = ask
    if last_pre:
        rec["last_pre"] = last_pre
    if agents:
        rec["agents"] = agents
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
        os.replace(tmp, path)                  # atomic: Beacon never reads half a file
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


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

"""Headless tests: state detection, the lens (palettes, markers, clicks, the
asking entrance, sound), offscreen rendering, the hook and the installer.

Run:  python3 -m pytest tests/
"""
import importlib.util
import io
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import beacon as B  # noqa: E402


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "hooks" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hook = _load("beacon_hook")
installer = _load("install")


def _iso(t: float) -> str:
    """Epoch seconds -> the timestamp format Claude Code uses in transcripts."""
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def _msg(kind, age, text="hi"):
    """One transcript line: a user/assistant message `age` seconds ago."""
    return {"type": kind, "timestamp": _iso(time.time() - age),
            "message": {"role": kind, "content": [{"type": "text", "text": text}]}}


INTERRUPT = "[Request interrupted by user]"


class FakeCommands:
    """Stands in for B._commands: says which (pid, ts) prompts have an
    approved command running."""
    def __init__(self):
        self.running = set()

    def started_after(self, pid, ts):
        return (pid, ts) in self.running


def _dead_pid() -> int:
    """The pid of a process that has just exited."""
    import subprocess
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    """write(name, state, ...) creates a session file in a temporary folder.

    age            seconds since the hook wrote the file ("ts")
    transcript     list of transcript lines (dicts), or None for no transcript
    transcript_age mtime of the transcript, seconds ago (default: 0)
    extra          more fields, e.g. {"event": "PreToolUse"}
    """
    d = tmp_path / "sessions"
    d.mkdir()
    monkeypatch.setattr(B, "SESSIONS_DIR", d)
    monkeypatch.setattr(B, "_record_cache", {})
    monkeypatch.setattr(B, "_tail_cache", {})
    monkeypatch.setattr(B, "_tail_lines", {})
    monkeypatch.setattr(B, "_answered", {})
    monkeypatch.setattr(B, "_commands", FakeCommands())   # no real `ps` in tests

    def write(name, state, age=0.0, transcript=None, transcript_age=0.0, **extra):
        rec = {"state": state, "ts": time.time() - age, "session": name, **extra}
        if transcript is not None:
            tr = tmp_path / f"{name}.jsonl"
            tr.write_text("".join(json.dumps(line) + "\n" for line in transcript))
            m = time.time() - transcript_age
            os.utime(tr, (m, m))
            rec["transcript"] = str(tr)
        tmp = d / f".{name}.tmp"                 # atomic, like the real hook
        tmp.write_text(json.dumps(rec))
        os.replace(tmp, d / f"{name}.json")
    return write


# ---------------------------------------------------------------- detection
def test_no_sessions_is_resting(sessions):
    assert B.detect_state() == "resting"


def test_missing_folder_is_resting(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "SESSIONS_DIR", tmp_path / "nope")
    assert B.detect_state() == "resting"


def test_priority_asking_beats_working(sessions):
    sessions("a", "working")
    sessions("b", "asking")
    assert B.detect_state() == "asking"
    assert B.winning_asking(B.live_sessions())["_key"] == "b"


# --- resting means "no live session"; an open, quiet session is idle
def test_open_quiet_session_stays_idle_not_resting(sessions):
    sessions("a", "idle", age=20 * 60, event="SessionStart")
    assert B.detect_state() == "idle"


def test_crashed_session_goes_to_resting_after_the_stale_timeout(sessions):
    sessions("a", "idle", age=B.SESSION_STALE_SEC + 1, event="Stop")
    assert B.detect_state() == "resting"


def test_older_script_files_get_the_shorter_timeout(sessions):
    # no "event" field: written by an older script that never deletes its file
    sessions("a", "idle", age=B.LEGACY_STALE_SEC - 60)
    assert B.detect_state() == "idle"
    sessions("a", "idle", age=B.LEGACY_STALE_SEC + 1)
    assert B.detect_state() == "resting"


def test_session_start_and_end_through_the_real_hook(sessions):
    hook.handle({"session_id": "s1", "hook_event_name": "SessionStart",
                 "cwd": "/w/shop"}, B.SESSIONS_DIR)
    assert B.detect_state() == "idle"
    assert B.live_sessions()[0]["project"] == "shop"
    hook.handle({"session_id": "s1", "hook_event_name": "SessionEnd"}, B.SESSIONS_DIR)
    assert B.detect_state() == "resting"


def test_done_is_brief_then_idle_then_gone(sessions):
    sessions("a", "done", age=1, event="Stop")
    assert B.detect_state() == "done"
    sessions("a", "done", age=B.EVENT_STALE_SEC + 1, event="Stop")
    assert B.detect_state() == "idle"
    sessions("a", "done", age=B.SESSION_STALE_SEC + 1, event="Stop")
    assert B.detect_state() == "resting"


def test_confused_is_brief_then_idle(sessions):
    sessions("a", "confused", age=1, event="StopFailure")
    assert B.detect_state() == "confused"
    sessions("a", "confused", age=B.EVENT_STALE_SEC + 1, event="StopFailure")
    assert B.detect_state() == "idle"


# --- an interrupted run (Esc, so no Stop event) drops to idle promptly
def test_interrupt_after_the_event_is_idle_at_once(sessions):
    sessions("a", "working", age=10, event="PostToolUse",
             transcript=[_msg("assistant", 12), _msg("user", 3, INTERRUPT)])
    assert B.detect_state() == "idle"


def test_interrupt_during_a_tool_is_idle(sessions):
    sessions("a", "working", age=10, event="PreToolUse",
             transcript=[_msg("user", 3, "[Request interrupted by user for tool use]")])
    assert B.detect_state() == "idle"


def test_old_interrupt_before_a_new_prompt_is_ignored(sessions):
    # the hook fired for a new prompt after the interrupt was logged
    sessions("a", "working", age=1, event="UserPromptSubmit",
             transcript=[_msg("user", 30, INTERRUPT)], transcript_age=30)
    assert B.detect_state() == "working"


def test_interrupt_text_inside_a_tool_result_does_not_count(sessions):
    tool_result = {"type": "user", "timestamp": _iso(time.time() - 2),
                   "message": {"role": "user", "content": [
                       {"type": "tool_result", "content": INTERRUPT}]}}
    sessions("a", "working", age=10, event="PreToolUse", transcript=[tool_result])
    assert B.detect_state() == "working"


def test_working_goes_idle_when_everything_is_quiet(sessions):
    quiet = B.WORKING_QUIET_SEC + 5
    sessions("a", "working", age=quiet, event="PostToolUse",
             transcript=[_msg("assistant", quiet)], transcript_age=quiet)
    assert B.detect_state() == "idle"


def test_working_older_script_without_transcript_goes_idle_when_quiet(sessions):
    # older files don't say whether a tool is running, so they get the long window
    sessions("a", "working", age=B.WORKING_QUIET_SEC + 80)
    assert B.detect_state() == "working"
    sessions("a", "working", age=B.TOOL_RUNNING_SEC + 5)
    assert B.detect_state() == "idle"


def test_bookkeeping_lines_do_not_keep_a_run_working(sessions):
    quiet = B.WORKING_QUIET_SEC + 5
    sessions("a", "working", age=quiet, event="PostToolUse",
             transcript=[_msg("assistant", quiet), {"type": "mode", "mode": "normal"}],
             transcript_age=1)
    assert B.detect_state() == "idle"                 # but still live, not resting


def test_a_running_tool_keeps_working_longer(sessions):
    quiet = B.WORKING_QUIET_SEC + 60                  # e.g. a 3-minute test run
    sessions("a", "working", age=quiet, event="PreToolUse",
             transcript=[_msg("assistant", quiet)], transcript_age=quiet)
    assert B.detect_state() == "working"


def test_a_fresh_transcript_keeps_working(sessions):
    # the last hook event is old, but Claude is still writing (long thinking)
    sessions("a", "working", age=B.WORKING_QUIET_SEC + 60, event="PostToolUse",
             transcript=[_msg("assistant", 2)], transcript_age=2)
    assert B.detect_state() == "working"


# --- asking: questions and permission prompts; answered prompts clear
def test_unanswered_asking_stays_asking(sessions):
    sessions("a", "asking", age=600, event="PermissionRequest",
             transcript=[_msg("assistant", 601)], transcript_age=601)
    assert B.detect_state() == "asking"


def test_asking_auto_resolved_when_transcript_moves_on(sessions):
    # a message written 5 s AFTER the asking event -> answered / auto-resolved
    sessions("a", "asking", age=10, transcript=[_msg("user", 5)], transcript_age=5)
    assert B.detect_state() == "working"


def test_asking_answered_with_esc_is_idle(sessions):
    sessions("a", "asking", age=10, event="PermissionRequest",
             transcript=[_msg("user", 4, "[Request interrupted by user for tool use]")])
    assert B.detect_state() == "idle"


def test_bookkeeping_lines_do_not_clear_asking(sessions):
    # Claude Code also appends lines like {"type": "ai-title"} while you think;
    # they change the file's mtime but are not an answer.
    sessions("a", "asking", age=20, event="PreToolUse",
             transcript=[_msg("assistant", 21), {"type": "ai-title", "title": "x"},
                         {"type": "mode", "mode": "normal"}], transcript_age=1)
    assert B.detect_state() == "asking"


def test_old_asking_is_dropped_after_a_day(sessions):
    sessions("a", "asking", age=B.ASKING_STALE_SEC + 1)
    assert B.detect_state() == "resting"



def test_asking_from_a_closed_session_is_dropped(sessions):
    # Claude Code quit or crashed while a prompt was open (no SessionEnd)
    sessions("a", "asking", age=20 * 3600, event="PermissionRequest", pid=_dead_pid())
    sessions("b", "asking", age=5 * 3600, ppids=f"{_dead_pid()},1")   # older script
    assert B.detect_state() == "resting"


def test_asking_in_a_running_session_waits_for_you(sessions):
    sessions("a", "asking", age=5 * 3600, event="PermissionRequest", pid=os.getpid())
    assert B.detect_state() == "asking"


def test_asking_without_a_pid_gets_the_open_session_timeout(sessions):
    sessions("a", "asking", age=B.LEGACY_STALE_SEC + 1)              # older script
    assert B.detect_state() == "resting"
    sessions("a", "asking", age=B.SESSION_STALE_SEC + 1, event="PermissionRequest")
    assert B.detect_state() == "resting"


def test_a_closed_session_of_any_state_is_gone(sessions):
    sessions("a", "idle", event="SessionStart", pid=_dead_pid())
    assert B.detect_state() == "resting"


def test_claudes_own_lines_are_not_an_answer(sessions):
    # tool_use lines of the same message keep streaming in after the prompt
    sessions("a", "asking", age=10, event="PermissionRequest",
             transcript=[_msg("user", 30), _msg("assistant", 2)], transcript_age=2)
    assert B.detect_state() == "asking"


def test_a_huge_last_line_does_not_cancel_asking(sessions):
    # a 70 KB tool_use line (e.g. Write of a big file) fills the whole tail
    big = _msg("assistant", 5, "x" * 70000)
    sessions("a", "asking", age=3, event="PermissionRequest",
             transcript=[big, {"type": "mode", "mode": "normal"}], transcript_age=1)
    assert B.detect_state() == "asking"


def test_an_approved_command_ends_asking(sessions):
    pid = os.getpid()
    sessions("a", "asking", age=40, event="PermissionRequest", pid=pid)
    assert B.detect_state() == "asking"
    [rec] = B.live_sessions()
    B._commands.running.add((pid, rec["ts"]))       # you approved; the command runs
    assert B.detect_state() == "working"


def test_command_watch_reads_ps(monkeypatch):
    import subprocess
    now = time.time()
    out = ("  4242     00:03 /bin/zsh -c source /u/.claude/shell-snapshots/s.sh && eval 'npm test'\n"
           "  4242   1:02:00 /bin/zsh -c source /u/.claude/shell-snapshots/s.sh && eval 'old'\n"
           "  4242     00:03 /bin/sh -c python3 hook.py\n")
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    watch = B._CommandWatch()
    watch._refresh()                                 # what the thread does
    assert watch.started_after(4242, now - 20)       # started 3 s ago, prompt 20 s ago
    assert not watch.started_after(4242, now - 3.5)  # within a second of the prompt
    assert not watch.started_after(999, now - 20)    # another session's command
    assert B._etime_seconds("01-02:03:04") == 93784 and B._etime_seconds("05:06") == 306


def test_question_and_permission_become_asking_through_the_real_hook(sessions):
    for sid, ev in (("q", {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                           "tool_input": {"questions": [{"question": "Ship it?"}]}}),
                    ("p", {"hook_event_name": "PermissionRequest", "tool_name": "Bash",
                           "tool_input": {"command": "rm -rf build"}})):
        hook.handle({"session_id": sid, **ev}, B.SESSIONS_DIR)
    recs = {r["_key"]: r for r in B.live_sessions()}
    assert recs["q"]["effective_state"] == recs["p"]["effective_state"] == "asking"
    assert "reason" not in recs["p"]                 # no command text on disk


def test_idle_reminder_never_becomes_asking(sessions):
    hook.handle({"session_id": "a", "hook_event_name": "Stop"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "Notification",
                 "notification_type": "idle_prompt",
                 "message": "Claude is waiting for your input"}, B.SESSIONS_DIR)
    assert B.detect_state() == "done"


# --- tolerant, cheap reading of the shared folder
def test_corrupt_file_is_ignored(sessions):
    (B.SESSIONS_DIR / "bad.json").write_text("{not json")
    sessions("a", "working")
    assert B.detect_state() == "working"


@pytest.mark.parametrize("content", [
    "[1, 2]",                                        # not an object
    '{"state": "working"}',                          # no ts
    '{"state": "working", "ts": "soon"}',            # ts not a number
    '{"state": "working", "ts": NaN}',
    '{"state": "dancing", "ts": 9e99}',              # unknown state
    '{"ts": 9e99}',                                  # no state
])
def test_files_that_are_not_session_records_are_ignored(sessions, content):
    (B.SESSIONS_DIR / "odd.json").write_text(content.replace("9e99", str(time.time())))
    (B.SESSIONS_DIR / "notes.txt").write_text("{}")
    assert B.detect_state() == "resting"


def test_older_script_record_with_extra_fields_is_read(sessions):
    # shape written by the older write_state.sh: int ts, extra fields, no
    # "event" / "project" / "pid"
    rec = {"state": "working", "ts": int(time.time()), "work_started": 1,
           "session": "old", "transcript": "", "cwd": "/Users/me/shop",
           "term": "vscode", "app_id": "x", "iterm_id": "", "tty": "", "ppids": "1,2"}
    (B.SESSIONS_DIR / "old.json").write_text(json.dumps(rec))
    [r] = B.live_sessions()
    assert r["effective_state"] == "working"
    assert r["project"] == "shop"
    assert r["ppids"] == "1,2"                       # extra fields pass through


def test_unchanged_files_are_not_read_again(sessions, monkeypatch):
    sessions("a", "working")
    reads = []
    real_load = json.load
    monkeypatch.setattr(B.json, "load", lambda f: reads.append(1) or real_load(f))
    B.detect_state()
    B.detect_state()
    assert len(reads) == 1                           # second poll used the cache
    sessions("a", "done", event="Stop")              # a new write is picked up
    assert B.detect_state() == "done" and len(reads) == 2
    (B.SESSIONS_DIR / "a.json").unlink()
    assert B.detect_state() == "resting" and B._record_cache == {}


def test_transcript_tail_is_cached_by_signature(sessions):
    sessions("a", "working", event="PostToolUse", transcript=[_msg("assistant", 1)])
    B.detect_state()
    assert len(B._tail_cache) == 1


# ---------------------------------------------------------------- palettes
def test_every_state_has_a_complete_palette():
    keys = set(B.PALETTES["working"])
    assert set(B.PALETTES) == set(B.STATES)
    for st, pal in B.PALETTES.items():
        assert set(pal) == keys, st
        assert pal["name"] == st
        for k in B.COLOUR_KEYS:
            assert len(pal[k]) == 3 and all(0 <= c <= 255 for c in pal[k]), (st, k)


def test_amber_belongs_to_asking_only():
    for st, pal in B.PALETTES.items():
        has_amber = any(pal[k] == B.AMBER for k in B.COLOUR_KEYS)
        assert has_amber == (st == "asking"), st
        if st != "asking":
            assert pal["warm"] == pal["path_a"] == pal["flare"] == 0


def test_crossfade_into_asking_passes_through_grey():
    src = B.PALETTES["working"]
    mid = B.fade_palette(src, "asking", B.NEUTRAL_S)        # the neutral keyframe
    for k in B.COLOUR_KEYS:
        r, g, b = mid[k]
        assert abs(r - g) < 1e-6 and abs(g - b) < 1e-6, k
    assert B.fade_palette(src, "asking", B.CROSSFADE_S) == B.PALETTES["asking"]
    assert B.fade_palette(src, "idle", 0.6)["name"] == ""   # mid-fade is never cached


def test_a_crossfade_restarted_midway_does_not_jump():
    a = B.fade_palette(B.PALETTES["working"], "done", 0.5)
    b = B.fade_palette(a, "idle", 0.0)                      # restart from the blend
    for k in B.COLOUR_KEYS:
        assert b[k] == pytest.approx(a[k])


# ---------------------------------------------------------------- markers
def _fleet(*states):
    return [{"_key": f"s{i}", "project": f"p{i}", "effective_state": st, "ts": float(i)}
            for i, st in enumerate(states)]


def _settled_row(fleet, lens_asking=None):
    row = B.MarkerRow()
    win = B.winning_asking(fleet)
    asking = B.overall_state(fleet) == "asking" if lens_asking is None else lens_asking
    row.sync(B.marker_sessions(fleet), asking, win["_key"] if win else None)
    for _ in range(240):                                    # 4 s at 60 fps
        row.step(1 / 60)
    return row


def _theta_deg(m):
    """Marker angle from 6 o'clock in degrees; positive is toward 9 o'clock."""
    return round(math.degrees(m.ang - B.DOWN), 3)


@pytest.mark.parametrize("n,expected", [
    (1, []), (2, [9, -9]), (3, [18, 0, -18]), (4, [27, 9, -9, -27]),
    (5, [36, 18, 0, -18, -36]),
])
def test_markers_rest_centred_on_six_oclock(n, expected):
    row = _settled_row(_fleet(*["working"] * n))
    assert [_theta_deg(m) for m in row.visible()] == pytest.approx(expected, abs=0.01)


@pytest.mark.parametrize("n", [2, 3, 4, 5])
def test_asking_marker_turns_to_six_oclock(n):
    for a in range(n):
        states = ["working"] * n
        states[a] = "asking"
        row = _settled_row(_fleet(*states))
        marks = row.visible()
        assert [m.id for m in marks] == [f"s{i}" for i in range(n)]   # order kept
        assert _theta_deg(marks[a]) == pytest.approx(0, abs=0.01)
        for i, m in enumerate(marks):                       # never crosses, 18 deg apart
            assert _theta_deg(m) == pytest.approx((a - i) * 18, abs=0.01)
            assert abs(_theta_deg(m)) <= 72.01                # lower half of the bezel
        assert marks[a].col == pytest.approx(B.AMBER, abs=0.5) and marks[a].length > 8.9


def test_marker_positions_match_the_spec_table():
    assert B.marker_pos(B.DOWN) == pytest.approx((75.0, 126.4))
    assert B.marker_pos(B.DOWN + math.radians(18)) == pytest.approx((58.8, 123.8), abs=0.05)
    assert B.marker_pos(B.DOWN - math.radians(36)) == pytest.approx((105.8, 116.4), abs=0.05)


def test_asking_marker_waits_for_the_lens_to_arm():
    row = _settled_row(_fleet("working", "asking", "working"), lens_asking=False)
    m = row.marks["s1"]
    assert m.state == "working" and m.col == pytest.approx(B.WHITE, abs=0.5)
    assert _theta_deg(m) == pytest.approx(0)                # row is centred anyway (n=3)


def test_several_asking_sessions_turn_to_the_newest():
    fleet = _fleet("asking", "working", "asking", "working")
    fleet[0]["ts"] = 99.0                                   # s0 asked most recently
    row = _settled_row(fleet)
    assert _theta_deg(row.marks["s0"]) == pytest.approx(0, abs=0.01)


def test_marker_cap_keeps_every_asking_session():
    fleet = _fleet(*(["working"] * 7 + ["asking"]))
    shown = B.marker_sessions(fleet)
    assert len(shown) == B.MAX_MARKERS and "s7" in [r["_key"] for r in shown]
    assert B.marker_sessions(_fleet("asking")) == []        # one session: no markers


def test_marker_classes():
    row = _settled_row(_fleet("working", "done", "asking", "confused", "idle"))
    looks = {m.id: (m.col_a, m.length) for m in row.visible()}
    assert looks["s0"] == looks["s1"] == looks["s3"] == pytest.approx((.6, 6.5), abs=.01)
    assert looks["s2"] == pytest.approx((1.0, 9.0), abs=.01)
    assert looks["s4"] == pytest.approx((.35, 3.5), abs=.01)


def test_a_leaving_session_fades_then_the_row_recentres():
    row = _settled_row(_fleet("working", "working", "working"))
    row.sync(B.marker_sessions(_fleet("working", "working")), False, None)
    row.step(0.3)
    assert "s2" in row.order and 0 < row.marks["s2"].a < 1   # fading in place
    for _ in range(240):
        row.step(1 / 60)
    assert row.order == ["s0", "s1"]
    assert [_theta_deg(m) for m in row.visible()] == pytest.approx([9, -9], abs=0.01)


def test_the_row_freezes_under_the_pointer():
    row = _settled_row(_fleet("working", "working", "working"))
    before = [m.ang for m in row.visible()]
    row.frozen = True
    fleet = _fleet("working", "working", "asking")
    row.sync(B.marker_sessions(fleet), True, "s2")
    for _ in range(120):
        row.step(1 / 60)
    assert [m.ang for m in row.visible()] == before          # did not turn
    assert row.marks["s2"].col == pytest.approx(B.AMBER, abs=1)   # colours still ease
    row.frozen = False
    for _ in range(240):
        row.step(1 / 60)
    assert _theta_deg(row.marks["s2"]) == pytest.approx(0, abs=0.01)


# ------------------------------------------------------- hit tests, clicks
def test_hit_marker_ring_segment():
    row = _settled_row(_fleet("working", "asking", "idle"))
    marks = row.visible()
    for m in marks:
        x, y = B.marker_pos(m.ang)
        assert B.hit_marker(x, y, marks) == m.id
        x, y = B.marker_pos(m.ang + math.radians(8))           # inside +-8.5 deg
        assert B.hit_marker(x, y, marks) == m.id
    x, y = B.marker_pos(B.DOWN + math.radians(9))              # halfway between: nobody
    assert B.hit_marker(x, y, marks) is None
    assert B.hit_marker(75, 74 + 48, marks) is None            # on the glass
    assert B.hit_marker(75, 74 + 65, marks) is None            # outside the click mask
    assert B.hit_marker(75, 74 - 52.4, marks) is None          # 12 o'clock, no marker


def test_press_target_prefers_markers_then_the_lens():
    marks = _settled_row(_fleet("working", "asking")).visible()
    x, y = B.marker_pos(marks[0].ang)
    assert B.press_target(x, y, marks) == ("marker", "s0")
    assert B.press_target(75, 74, marks) == ("lens", None)
    assert B.press_target(75, 74 - 55, marks) == ("lens", None)   # bezel, no marker
    assert B.press_target(3, 3, marks) == (None, None)


def test_lens_click_model():
    one = _fleet("working")
    two = _fleet("working", "idle")
    asking = _fleet("working", "asking", "asking")
    asking[1]["ts"] = 50.0
    assert B.lens_click_session(asking)["_key"] == "s1"   # newest asking
    assert B.lens_click_session(one)["_key"] == "s0"      # the only session
    assert B.lens_click_session(two) is None              # nothing surprising
    assert B.lens_click_session([]) is None


def test_click_on_a_marker_focuses_that_session_even_when_nothing_asks():
    lens = B.Lens("working", _fleet("working", "idle", "working"))
    assert lens.click_session("marker", "s1")["_key"] == "s1"
    assert lens.click_session("lens", None) is None
    assert lens.click_session(None, None) is None


def test_label_text():
    assert B.middle_ellipsis("short") == "short"
    long = B.middle_ellipsis("a-really-long-project-folder-name")
    assert len(long) == B.LABEL_MAX_CHARS and "…" in long
    assert long.startswith("a-really-lo") and long.endswith("lder-name")
    assert B.STATE_WORD["asking"] == "needs you" and B.STATE_WORD["confused"] == "error"


# ------------------------------------------------- the asking entrance, sound
def _run(lens, secs, now, dt=1 / 60, fleet=None):
    """Advance the lens `secs` seconds, polling `fleet` every 0.5 s if given."""
    t, next_poll = 0.0, 0.0
    while t < secs - 1e-9:
        if fleet is not None and t >= next_poll - 1e-9:
            lens.poll(fleet, now + t)
            next_poll += B.POLL_S
        lens.tick(dt, now + t)
        t += dt
    return now + t


def test_asking_arms_for_a_second_then_rings_once_when_the_beam_faces_you():
    played = []
    lens = B.Lens("working", _fleet("working", "working"))
    lens.play = played.append
    fleet = _fleet("working", "asking")
    now = _run(lens, 1.0, 1000.0, fleet=fleet)   # polls at 0 and 0.5 s
    assert lens.shown == "working" and lens.row.marks["s1"].state == "working"
    now = _run(lens, 0.2, now, fleet=fleet)      # third poll at 1.0 s
    assert lens.shown == "asking"
    assert not played                                         # not yet facing you
    now = _run(lens, 3.0, now)
    assert played == ["bell"]
    assert abs(lens.A.phi - lens.A.target) < 0.01 and lens.A.path_p == 1
    assert lens.A.sc == pytest.approx(1.04, abs=0.002)
    _run(lens, 1.0, now)
    assert played == ["bell"]                                 # no repeating sound
    assert lens.frame_rate() == 30                            # settled: only the shimmer


def test_a_prompt_answered_within_a_second_plays_nothing():
    played = []
    lens = B.Lens("working", _fleet("working"))
    lens.play = played.append
    now = _run(lens, 0.6, 1000.0, fleet=_fleet("asking"))
    _run(lens, 3.0, now, fleet=_fleet("working"))
    assert lens.shown == "working" and played == []


def test_asking_again_soon_is_quiet():
    played = []
    lens = B.Lens("working", _fleet("working"))
    lens.play = played.append
    lens.commit("asking", 1000.0)
    _run(lens, 3.0, 1000.0)
    lens.commit("working", 1003.0)
    _run(lens, 2.0, 1003.0)
    lens.commit("asking", 1010.0)                    # 7 s after the last one ended
    assert lens.A.quiet and lens.A.sc_v == pytest.approx(0, abs=0.05)
    _run(lens, 3.0, 1010.0)
    assert played == ["bell"]                        # only the first entrance rang
    assert abs(lens.A.phi - lens.A.target) < 0.01


def test_no_bell_when_asking_ends_before_the_beam_faces_you():
    played = []
    lens = B.Lens("working", _fleet("working"))
    lens.play = played.append
    lens.A.phi = 0.5                                 # far round: the swing takes a while
    lens.commit("asking", 1000.0)
    _run(lens, 0.1, 1000.0)
    lens.commit("working", 1000.1)
    _run(lens, 3.0, 1000.1)
    assert played == []


def test_never_two_bells_within_a_minute():
    played = []
    lens = B.Lens("working", _fleet("working"))
    lens.play = played.append
    lens.commit("asking", 1000.0)
    _run(lens, 3.0, 1000.0)
    lens.commit("working", 1003.0)
    lens.commit("asking", 1040.0)                    # full entrance (37 s later)...
    assert not lens.A.quiet
    _run(lens, 3.0, 1040.0)
    assert played == ["bell"]                        # ...but the bell waits a minute


def test_full_entrance_springs_the_object_once():
    lens = B.Lens("working", _fleet("working"))
    lens.commit("asking", 1000.0)
    peak = 0.0
    for _ in range(60):
        lens.tick(1 / 60, 1000.0)
        peak = max(peak, lens.A.sc)
    assert 1.05 < peak < 1.065



def test_a_short_prompt_never_changes_the_marker():
    lens = B.Lens("working", _fleet("working", "working"))
    now = _run(lens, 2.0, 1000.0, fleet=_fleet("working", "working"))
    before = (lens.row.marks["s1"].tgt_length, lens.row.marks["s1"].tgt_col)
    now = _run(lens, 0.7, now, fleet=_fleet("working", "asking"))   # resolves itself
    assert (lens.row.marks["s1"].tgt_length, lens.row.marks["s1"].tgt_col) == before
    _run(lens, 1.0, now, fleet=_fleet("working", "working"))
    m = lens.row.marks["s1"]
    assert lens.shown == "working" and m.length == pytest.approx(6.5, abs=0.01)


def test_each_session_arms_on_its_own():
    """A second session's brief prompt must not turn the marker row."""
    states = ["working"] * 5
    states[1] = "asking"
    lens = B.Lens("working", _fleet(*["working"] * 5))
    now = _run(lens, 4.0, 1000.0, fleet=_fleet(*states))
    assert lens.shown == "asking" and lens.row.ask_key == "s1"
    blip = _fleet(*states)
    blip[3]["effective_state"], blip[3]["ts"] = "asking", 99.0      # newer asking
    now = _run(lens, 0.6, now, fleet=blip)
    assert lens.row.ask_key == "s1" and lens.row.marks["s3"].state == "working"
    _run(lens, 2.0, now, fleet=_fleet(*states))
    assert _theta_deg(lens.row.marks["s1"]) == pytest.approx(0, abs=0.01)


def test_a_second_asking_that_lasts_takes_six_oclock():
    states = ["working", "asking", "working", "asking"]
    first = _fleet(*states[:3] + ["working"])
    lens = B.Lens("working", first)
    now = _run(lens, 3.0, 1000.0, fleet=first)
    both = _fleet(*states)
    both[3]["ts"] = 99.0
    _run(lens, 3.0, now, fleet=both)
    assert lens.row.ask_key == "s3"


def test_a_fading_marker_cannot_be_clicked():
    lens = B.Lens("working", _fleet("working", "working", "working"))
    _run(lens, 2.0, 1000.0, fleet=_fleet("working", "working", "working"))
    _run(lens, 0.3, 1002.0, fleet=_fleet("working", "working"))     # s2 closed
    m = lens.row.marks["s2"]
    assert 0 < m.a < 1 and not m.live
    assert lens.click_session("marker", "s2") is None
    x, y = B.marker_pos(m.ang)
    assert B.hit_marker(x, y, lens.row.visible()) is None


def test_lens_click_reaches_an_asking_session_while_arming():
    lens = B.Lens("working", _fleet("working", "working"))
    _run(lens, 0.4, 1000.0, fleet=_fleet("working", "asking"))
    assert lens.shown == "working"
    assert lens.click_session("lens", None)["_key"] == "s1"


def test_clicking_an_asking_session_acknowledges_it():
    fleet = _fleet("working", "asking")
    lens = B.Lens("working", _fleet("working", "working"))
    now = _run(lens, 3.0, 1000.0, fleet=fleet)
    assert lens.shown == "asking"
    assert lens.click_session("marker", "s1")["_key"] == "s1"
    now = _run(lens, 1.0, now, fleet=fleet)          # same file: you are on your way
    assert lens.shown == "working"
    again = _fleet("working", "asking")
    again[1]["ts"] = 50.0                            # a new prompt: a new file write
    _run(lens, 3.0, now, fleet=again)
    assert lens.shown == "asking"


def test_a_question_already_waiting_at_start_is_quiet():
    played = []
    old = _fleet("asking")
    old[0]["ts"] = 500.0                             # long before Beacon started
    lens = B.Lens("asking", old)
    lens.play = played.append
    _run(lens, 4.0, 1000.0, fleet=old)
    assert lens.shown == "asking" and lens.A.quiet and played == []


def test_marker_cap_keeps_existing_markers_and_the_winner():
    fleet = _fleet(*["working"] * 5)
    shown = B.marker_sessions(fleet)
    newcomer = {"_key": "a0", "project": "new", "effective_state": "working", "ts": 9.0}
    keys = [r["_key"] for r in B.marker_sessions(fleet + [newcomer], [r["_key"] for r in shown])]
    assert keys == [r["_key"] for r in shown]        # the newcomer waits
    many = _fleet(*["asking"] * 7)
    many[6]["ts"] = 99.0
    assert "s6" in [r["_key"] for r in B.marker_sessions(many)]   # the winner is never cut


def test_leaving_confused_fades_the_beam_back_smoothly():
    lens = B.Lens("idle", [])
    lens.commit("confused", 1000.0)
    _run(lens, 4.0, 1000.0)
    for target in ("working", "asking"):
        lens2 = B.Lens("idle", [])
        lens2.commit("confused", 1000.0)
        _run(lens2, 4.0, 1000.0)
        lens2.commit(target, 1004.0)
        prev = B.lamp_and_beam(lens2.pal, lens2.A)[1]
        for _ in range(100):
            lens2.tick(1 / 60, 1004.0)
            beam = B.lamp_and_beam(lens2.pal, lens2.A)[1]
            assert abs(beam - prev) < 0.05, target
            prev = beam
        assert beam > 0.5, target


def test_idle_and_resting_stop_drawing():
    for st in ("idle", "resting"):
        lens = B.Lens(st, [])
        _run(lens, 0.2, 1000.0)
        assert lens.frame_rate() == 0
    lens = B.Lens("working", [])
    _run(lens, 2.0, 1000.0)
    assert lens.frame_rate() == 60
    lens = B.Lens("idle", [])
    lens.commit("confused", 1000.0)
    _run(lens, 1.0, 1000.0)
    assert lens.frame_rate() == 60
    _run(lens, 2.5, 1001.0)
    assert lens.frame_rate() == 0                    # the flicker has settled


def test_sound_modes_and_defaults():
    assert B.DEFAULT_SOUND == "alerts"
    assert B.sound_allowed("alerts", "bell") and not B.sound_allowed("alerts", "chime")
    assert B.sound_allowed("all", "bell") and B.sound_allowed("all", "chime")
    assert not B.sound_allowed("off", "bell")
    assert set(B.SOUND_GENS) == {"bell", "chime"}    # no ambient sounds


def test_done_chimes_only_in_all_mode():
    lens = B.Lens("working", _fleet("working"))
    played = []
    lens.play = played.append
    lens.commit("done", 1000.0)
    assert played == ["chime"]                        # the widget filters by mode


def test_old_all_sounds_pref_is_moved_to_alerts_once():
    prefs, changed = B.migrate_prefs({"sound": "all"})
    assert changed and prefs["sound"] == "alerts" and prefs["version"] == 2
    prefs["sound"] = "all"                            # chosen again afterwards: kept
    assert B.migrate_prefs(prefs) == (prefs, False)
    assert B.migrate_prefs({"sound": "off"})[0]["sound"] == "off"


def test_missing_pyobjc_is_reported_once(monkeypatch, caplog):
    monkeypatch.setattr(B, "_pyobjc_warned", False)
    with caplog.at_level("WARNING", logger="beacon"):
        B._warn_no_pyobjc()
        B._warn_no_pyobjc()
    assert len(caplog.records) == 1
    assert "pyobjc" in caplog.records[0].getMessage()


# --------------------------------------------------------------- rendering
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _render(state, k=1.0, A=None, markers=(), hover=None, bg=None):
    """Render to an ARGB32 image; returns (width, rows of (b, g, r, a) bytes)."""
    from PySide6.QtGui import QImage, QPainter, QColor
    img = QImage(round(150 * k), round(150 * k), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(k)
    img.fill(QColor(*bg) if bg else 0)
    p = QPainter(img)
    B.render_scene(p, dict(B.PALETTES[state]), A or B.held_anim(state), markers, hover)
    p.end()
    return img.width(), bytes(img.constBits())[: img.width() * img.height() * 4]


def _pixels(w, data):
    for i in range(0, len(data), 4):
        n = i // 4
        yield n % w, n // w, data[i + 2], data[i + 1], data[i], data[i + 3]


def _five_markers():
    marks = []
    for i in range(5):
        m = B.Marker(id=f"m{i}", ang=B.marker_angle(i, 2), a=1.0,
                     col=B.AMBER if i == 2 else B.WHITE, col_a=1.0,
                     length=9 if i == 2 else 6.5, ask_a=1.0 if i == 2 else 0.0)
        marks.append(m)
    return marks


@pytest.mark.parametrize("state", B.STATES)
def test_nothing_luminous_outside_the_bezel(qapp, state):
    """Decision 6: over a transparent background, every pixel outside the
    bezel is black shadow (no colour), at both the state's scale and the
    peak of the asking pop, with five markers and an asking spill."""
    k = 2.0
    for sc in (B.PALETTES[state]["scale"], 1.07):
        A = B.held_anim(state)
        A.sc = A.sc_target = sc
        w, data = _render(state, k, A, _five_markers(), "m2")
        max_alpha = 0
        for x, y, r, g, b, a in _pixels(w, data):
            dist = math.hypot(x + .5 - B.CX * k, y + .5 - B.CY * k) / k
            if dist <= B.R_OUT * sc + 0.5 or a == 0:
                continue
            assert max(r, g, b) <= 2, (state, sc, x, y, r, g, b)
            max_alpha = max(max_alpha, a)
        assert max_alpha / 255 <= 0.25


def _glass_stats(state, A=None):
    w, data = _render(state, 1.0, A, bg=(30, 30, 30))
    lum, peak, n = 0.0, 0.0, 0
    for x, y, r, g, b, a in _pixels(w, data):
        if math.hypot(x + .5 - B.CX, y + .5 - B.CY) <= 48:
            v = 0.2126 * r + 0.7152 * g + 0.0722 * b
            lum += v
            peak = max(peak, v)
            n += 1
    return lum / n, peak


def test_held_asking_is_the_brightest_state(qapp):
    stats = {st: _glass_stats(st) for st in B.STATES}
    ask_mean, ask_peak = stats.pop("asking")
    for st, (mean, peak) in stats.items():
        assert ask_mean > mean, st
    assert ask_peak > stats["working"][1]
    assert stats["resting"][0] < stats["idle"][0] * 0.6       # idle vs resting: brightness


def test_idle_and_resting_are_pixel_still(qapp):
    for st in ("idle", "resting"):
        lens = B.Lens(st, [])
        _run(lens, 0.5, 1000.0)
        first = _render(st, 1.0, lens.A)
        _run(lens, 2.0, 1000.5)
        assert _render(st, 1.0, lens.A) == first, st


def test_held_asking_only_shimmers_a_little(qapp):
    lens = B.Lens("asking", [])
    lens.commit("asking", 1000.0)
    _run(lens, 10.0, 1000.0)
    w, a = _render("asking", 1.0, B.Anim(**vars(lens.A)))
    _run(lens, 1.3, 1010.0)
    _, b = _render("asking", 1.0, lens.A)
    worst = 0
    for i in range(0, len(a), 4):
        la = 0.2126 * a[i + 2] + 0.7152 * a[i + 1] + 0.0722 * a[i]
        lb = 0.2126 * b[i + 2] + 0.7152 * b[i + 1] + 0.0722 * b[i]
        worst = max(worst, abs(la - lb))
    assert 0 < worst < 25


def test_held_asking_is_neutral_outside_the_light(qapp):
    """Amber only where the light is: no warm cast on the black glass."""
    w, data = _render("asking", 1.0, bg=(30, 30, 30))
    lamp_y = B.CY + B.LAMP_Y * B.R_GLASS * 1.04
    for x, y, r, g, b, a in _pixels(w, data):
        if math.hypot(x + .5 - B.CX, y + .5 - B.CY) > 48 * 1.04:
            continue                                         # bezel: warm by design
        if math.hypot(x + .5 - B.CX, y + .5 - lamp_y) < 15:
            continue                                         # the lamp halo
        if abs(x + .5 - B.CX) < 31 and y > B.CY + 6:
            continue                                         # the path
        assert r - b <= 6, (x, y, r, g, b)



def test_no_beam_needle_behind_the_lantern(qapp):
    """The beam starts at the lamp: no bright line pokes out of the far side
    of the lantern. Behind the lamp, its row must be no brighter than the
    rows 2 pt above and below it (the beam's soft sky haze is even there)."""
    k = 3.0
    w, data = _render("working", k, bg=(30, 30, 30))   # held working: beam points right

    def red(x, y):
        return data[(round(y * k) * w + round(x * k)) * 4 + 2]
    lamp_y = B.CY + B.LAMP_Y * B.R_GLASS
    worst = 0
    for i in range(20):
        x = B.CX - 9 + i * 0.3                           # 9 pt .. 3.3 pt behind the lamp
        around = min(red(x, lamp_y - 2), red(x, lamp_y + 2))
        for dy in (-0.5, 0, 0.5):
            worst = max(worst, red(x, lamp_y + dy) - around)
    assert worst <= 4

def _load_tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tools_import_and_the_asking_sequence_runs(qapp):
    shots = _load_tool("render_shots")
    seq = shots.asking_sequence(times=(0.5, 2.0, 4.0))
    assert [round(t, 1) for t, *_ in seq] == [0.5, 2.0, 4.0]
    assert seq[0][1]["name"] == "working"                 # still arming at +0.5 s
    assert seq[-1][1]["name"] == "asking"
    assert _load_tool("bench_render").FRAMES_PER_STATE * len(B.STATES) == 600


# --------------------------------------------------------------------- hook
@pytest.mark.parametrize("event,expected", [
    ({"hook_event_name": "UserPromptSubmit"}, "working"),
    ({"hook_event_name": "PermissionRequest", "tool_name": "Bash"}, "asking"),
    ({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"}, "asking"),
    ({"hook_event_name": "PreToolUse", "tool_name": "Bash"}, "working"),
    ({"hook_event_name": "Notification", "notification_type": "permission_prompt"}, "asking"),
    ({"hook_event_name": "Notification", "notification_type": "idle_prompt"}, None),
    ({"hook_event_name": "Notification", "message": "Claude needs your permission to use Bash"}, "asking"),
    ({"hook_event_name": "Stop"}, "done"),
    ({"hook_event_name": "StopFailure"}, "confused"),
    ({"hook_event_name": "PostToolUseFailure"}, "working"),
    ({"hook_event_name": "SomethingNew"}, None),
])
def test_hook_state_mapping(event, expected):
    assert hook.state_for(event) == expected


def test_hook_writes_and_session_end_removes(tmp_path):
    ev = {"session_id": "abc", "hook_event_name": "PermissionRequest",
          "transcript_path": "/t.jsonl", "cwd": "/w"}
    hook.handle(ev, tmp_path)
    rec = json.loads((tmp_path / "abc.json").read_text())
    assert rec["state"] == "asking" and rec["transcript"] == "/t.jsonl"
    assert list(tmp_path.glob("*.tmp")) == []
    hook.handle({"session_id": "abc", "hook_event_name": "SessionEnd"}, tmp_path)
    assert not (tmp_path / "abc.json").exists()


def test_hook_adds_event_project_and_pid_without_dropping_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "claude_pid", lambda: 4242)
    ev = {"session_id": "abc", "hook_event_name": "PermissionRequest",
          "tool_name": "Bash", "tool_input": {"command": "curl -H 'Authorization: x'"},
          "transcript_path": "/t.jsonl", "cwd": "/Users/me/shop/"}
    hook.handle(ev, tmp_path)
    raw = (tmp_path / "abc.json").read_text()
    rec = json.loads(raw)
    # every field the older format had is still there, under the same name
    for key in ("state", "ts", "session", "transcript", "cwd", "term", "app_id"):
        assert key in rec
    assert rec["event"] == "PermissionRequest"
    assert rec["project"] == "shop"
    assert rec["pid"] == 4242
    assert "curl" not in raw and "reason" not in rec      # no command text on disk


def test_hook_claude_pid_skips_shells(monkeypatch):
    tree = {100: (90, "/bin/sh"), 90: (80, "-zsh"), 80: (1, "claude")}
    monkeypatch.setattr(hook.os, "getppid", lambda: 100)
    monkeypatch.setattr(hook, "_parent_and_name", lambda pid: tree.get(pid, (0, "")))
    assert hook.claude_pid() == 80
    tree[80] = (1, "bash")                                 # only shells: unknown
    assert hook.claude_pid() == 0


def test_hook_project_for():
    assert hook.project_for("/Users/me/shop") == "shop"
    assert hook.project_for("") == ""


def test_hook_rejects_path_like_session_ids(tmp_path):
    hook.handle({"session_id": "../x", "hook_event_name": "Stop"}, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_hook_main_is_silent_and_exits_zero(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    with pytest.raises(SystemExit) as e:
        hook.main()
    assert e.value.code == 0
    assert capsys.readouterr() == ("", "")


# ---------------------------------------------------------------- installer
def test_install_is_idempotent_and_uninstall_restores(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    original = {"model": "x", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "say done"}]}]}}
    settings.write_text(json.dumps(original))
    monkeypatch.setattr(installer, "SETTINGS", settings)
    monkeypatch.setattr(sys, "argv", ["install.py"])
    installer.main()
    once = json.loads(settings.read_text())
    installer.main()
    assert json.loads(settings.read_text()) == once              # idempotent
    stop_cmds = [h["command"] for g in once["hooks"]["Stop"] for h in g["hooks"]]
    assert "say done" in stop_cmds and any("beacon_hook.py" in c for c in stop_cmds)
    assert once["hooks"]["PreToolUse"][0]["matcher"] == "*"
    monkeypatch.setattr(sys, "argv", ["install.py", "--uninstall"])
    installer.main()
    assert json.loads(settings.read_text()) == original
    assert list(tmp_path.glob("settings.json.bak-*"))


def test_install_dry_run_on_a_copy_writes_nothing(tmp_path, monkeypatch, capsys):
    copy = tmp_path / "copy.json"
    original = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}
    copy.write_text(json.dumps(original))
    # point the default somewhere that must stay untouched
    monkeypatch.setattr(installer, "SETTINGS", tmp_path / "must-not-exist.json")
    monkeypatch.setattr(sys, "argv", ["install.py", "--dry-run", "--settings", str(copy)])
    installer.main()
    out = capsys.readouterr().out
    assert "[dry run]" in out and "SessionStart" in out and "SessionEnd" in out
    assert json.loads(copy.read_text()) == original
    assert sorted(p.name for p in tmp_path.iterdir()) == ["copy.json"]   # no backup either


def test_install_registers_the_lifecycle_events():
    settings = {}
    installer.install(settings)
    for event in ("SessionStart", "SessionEnd", "PermissionRequest", "PreToolUse",
                  "Notification", "Stop", "StopFailure", "UserPromptSubmit"):
        assert any("beacon_hook.py" in h["command"]
                   for g in settings["hooks"][event] for h in g["hooks"])


def test_install_defers_to_existing_session_hooks(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "settings.json"
    other = {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "python3 ~/ai-desktop-toy/hook.py"}]}]}}
    settings.write_text(json.dumps(other))
    monkeypatch.setattr(installer, "SETTINGS", settings)
    monkeypatch.setattr(sys, "argv", ["install.py"])
    installer.main()
    assert json.loads(settings.read_text()) == other
    assert "Nothing changed" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# A question stays open until THAT call is answered (November 2026).
# Before this, any tool call wrote "working" over "asking", and any user-type
# transcript line counted as an answer, so a background agent, or another
# tool of the same turn, switched the lens off before the question was seen.
def _result(tool_id, age):
    """A transcript line holding the result of one tool call."""
    return {"type": "user", "timestamp": _iso(time.time() - age),
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}}


def _file(name="a"):
    return json.loads((B.SESSIONS_DIR / f"{name}.json").read_text())


QUESTION = {"session_id": "a", "hook_event_name": "PreToolUse",
            "tool_name": "AskUserQuestion", "tool_use_id": "toolu_Q"}


def test_question_survives_other_tool_calls_and_background_agents(sessions):
    hook.handle(QUESTION, B.SESSIONS_DIR)
    first = _file()
    assert first["state"] == "asking" and first["ask"] == {
        "id": "toolu_Q", "tool": "AskUserQuestion", "agent": ""}
    for ev in ({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                "tool_use_id": "toolu_X", "agent_id": "agent-1"},
               {"hook_event_name": "PostToolUse", "tool_name": "Bash",
                "tool_use_id": "toolu_X", "agent_id": "agent-1"},
               {"hook_event_name": "SubagentStart", "agent_id": "agent-2"},
               {"hook_event_name": "SubagentStop", "agent_id": "agent-2"},
               {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_use_id": "toolu_Y"},
               {"hook_event_name": "PostToolUse", "tool_name": "Read", "tool_use_id": "toolu_Y"},
               {"hook_event_name": "PostToolUseFailure", "tool_name": "Read", "tool_use_id": "toolu_Z"}):
        hook.handle({"session_id": "a", **ev}, B.SESSIONS_DIR)
        rec = _file()
        assert rec["state"] == "asking", ev
        assert rec["ts"] == first["ts"] and rec["event"] == "PreToolUse"   # nothing re-arms or rings
        assert rec["ask"]["id"] == "toolu_Q"
    assert B.detect_state() == "asking"
    hook.handle({"session_id": "a", "hook_event_name": "PostToolUse",
                 "tool_name": "AskUserQuestion", "tool_use_id": "toolu_Q"}, B.SESSIONS_DIR)
    rec = _file()
    assert rec["state"] == "working" and "ask" not in rec


@pytest.mark.parametrize("event, ends", [
    ({"hook_event_name": "UserPromptSubmit"}, True),
    ({"hook_event_name": "Stop"}, True),
    ({"hook_event_name": "StopFailure"}, True),
    ({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion"}, True),    # no id: same tool
    ({"hook_event_name": "PostToolUse", "tool_name": "Bash"}, False),
    ({"hook_event_name": "SubagentStop", "agent_id": "agent-1"}, False),
    ({"hook_event_name": "PreCompact"}, False),
])
def test_what_ends_the_main_sessions_question(sessions, event, ends):
    hook.handle(QUESTION, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", **event}, B.SESSIONS_DIR)
    assert (_file()["state"] != "asking") is ends


def test_a_subagents_prompt_outlives_the_main_turn_and_ends_with_the_subagent(sessions):
    hook.handle({"session_id": "a", "hook_event_name": "SubagentStart", "agent_id": "agent-1"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_use_id": "toolu_B", "agent_id": "agent-1"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                 "agent_id": "agent-1"}, B.SESSIONS_DIR)
    rec = _file()
    assert rec["state"] == "asking"
    assert rec["ask"] == {"id": "toolu_B", "tool": "Bash", "agent": "agent-1"}   # id from its PreToolUse
    hook.handle({"session_id": "a", "hook_event_name": "Stop"}, B.SESSIONS_DIR)          # the main turn ends
    assert _file()["state"] == "asking"
    hook.handle({"session_id": "a", "hook_event_name": "SubagentStop", "agent_id": "agent-1"}, B.SESSIONS_DIR)
    assert _file()["state"] == "working"


def test_the_same_prompt_announced_twice_keeps_its_first_time(sessions):
    hook.handle({"session_id": "a", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_use_id": "toolu_B"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "PermissionRequest", "tool_name": "Bash"}, B.SESSIONS_DIR)
    first = _file()
    time.sleep(0.01)
    hook.handle({"session_id": "a", "hook_event_name": "Notification",
                 "notification_type": "permission_prompt"}, B.SESSIONS_DIR)
    again = _file()
    assert again["ts"] == first["ts"] and again["event"] == "PermissionRequest"
    assert again["ask"] == {"id": "toolu_B", "tool": "Bash", "agent": ""}


def test_only_the_waiting_calls_own_result_answers_it(sessions):
    ask = {"id": "toolu_Q", "tool": "AskUserQuestion", "agent": ""}
    noise = [_msg("assistant", 40), _result("toolu_OTHER", 2), _msg("user", 1, "a notice")]
    sessions("a", "asking", age=30, transcript=noise, event="PreToolUse", ask=ask)
    assert B.detect_state() == "asking"                  # other lines are not an answer
    sessions("a", "asking", age=30, transcript=noise + [_result("toolu_Q", 0.5)],
             event="PreToolUse", ask=ask)
    assert B.detect_state() == "working"                 # its own result is


def test_esc_still_ends_a_question_that_names_its_call(sessions):
    ask = {"id": "toolu_Q", "tool": "AskUserQuestion", "agent": ""}
    sessions("a", "asking", age=30, transcript=[_msg("assistant", 40), _msg("user", 1, INTERRUPT)],
             event="PreToolUse", ask=ask)
    assert B.detect_state() == "idle"


def test_a_file_that_does_not_name_the_call_keeps_the_old_rule(sessions):
    sessions("a", "asking", age=30, transcript=[_msg("assistant", 40), _result("toolu_ANY", 1)],
             event="PermissionRequest")
    assert B.detect_state() == "working"


@pytest.mark.parametrize("extra, expected", [
    ({}, "working"),                                                    # older file: old reading
    ({"ask": {"id": "", "tool": "Bash", "agent": ""}}, "working"),      # a Bash prompt, nothing else running
    ({"ask": {"id": "", "tool": "Bash", "agent": ""}, "agents": ["agent-1"]}, "asking"),
    ({"ask": {"id": "t", "tool": "AskUserQuestion", "agent": ""}}, "asking"),
    ({"ask": {"id": "t", "tool": "Edit", "agent": ""}}, "asking"),
])
def test_a_new_command_reads_as_approval_only_for_a_bash_prompt_with_no_agents(sessions, extra, expected):
    sessions("a", "asking", age=5, event="PermissionRequest", pid=os.getpid(), **extra)
    B._commands.running.add((os.getpid(), _file()["ts"]))
    assert B.detect_state() == expected


def test_hook_records_the_terminal_chain_and_the_starting_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "claude_pid", lambda: os.getpid())
    monkeypatch.setattr(hook, "ancestors", lambda: [111, os.getpid(), 333])
    hook.handle({"session_id": "s", "hook_event_name": "SessionStart", "cwd": "/Users/me"}, tmp_path)
    rec = json.loads((tmp_path / "s.json").read_text())
    assert rec["ppids"] == f"111,{os.getpid()},333" and rec["start_cwd"] == "/Users/me"

    def boom():
        raise AssertionError("looked the processes up again")
    monkeypatch.setattr(hook, "claude_pid", boom)       # a live pid on file is reused
    monkeypatch.setattr(hook, "ancestors", boom)
    hook.handle({"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_use_id": "t1", "cwd": "/Users/me/shop"}, tmp_path)
    rec = json.loads((tmp_path / "s.json").read_text())
    assert rec["cwd"] == "/Users/me/shop" and rec["project"] == "shop"
    assert rec["start_cwd"] == "/Users/me"              # the terminal has not moved
    assert rec["ppids"] == f"111,{os.getpid()},333" and rec["pid"] == os.getpid()


def test_focus_request_carries_the_chain_and_the_starting_folder(tmp_path, monkeypatch):
    sent = {}
    monkeypatch.setattr(B, "_write_focus_request", lambda data: sent.update(data) or True)
    monkeypatch.setattr(B, "_spawn", lambda args: None)
    B.focus_session({"term": "vscode", "app_id": "com.microsoft.VSCode", "session": "s",
                     "cwd": "/Users/me/shop", "start_cwd": "/Users/me", "ppids": "111,222"})
    assert sent["ppids"] == "111,222" and sent["cwd"] == "/Users/me"


def test_an_answer_seen_once_stays_an_answer_after_it_scrolls_out_of_the_tail(sessions):
    ask = {"id": "toolu_Q", "tool": "AskUserQuestion", "agent": ""}
    sessions("a", "asking", age=30, transcript=[_result("toolu_Q", 2), _msg("assistant", 1)],
             event="PreToolUse", ask=ask)
    assert B.detect_state() == "working"
    # the hook file still says asking (no event fired), and the result is gone from the tail
    sessions("a", "asking", age=30, transcript=[_msg("assistant", 1)], event="PreToolUse", ask=ask)
    assert B.detect_state() == "working"
    # a NEW question in the same session is not answered by the old one
    sessions("a", "asking", age=0, transcript=[_msg("assistant", 1)], event="PreToolUse",
             ask={"id": "toolu_Q2", "tool": "AskUserQuestion", "agent": ""})
    assert B.detect_state() == "asking"


def test_saying_no_to_a_prompt_ends_it_at_the_next_event(sessions, tmp_path):
    """Refusing a prompt fires no event; the refused call's result in the
    transcript is what tells the hook the question is over."""
    tr = tmp_path / "t.jsonl"
    tr.write_text(json.dumps(_msg("assistant", 5)) + "\n")
    base = {"session_id": "a", "transcript_path": str(tr)}
    hook.handle({**base, "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "toolu_B"}, B.SESSIONS_DIR)
    hook.handle({**base, "hook_event_name": "PermissionRequest", "tool_name": "Bash"}, B.SESSIONS_DIR)
    hook.handle({**base, "hook_event_name": "PreToolUse", "tool_name": "Read", "tool_use_id": "toolu_R"}, B.SESSIONS_DIR)
    assert _file()["state"] == "asking"                      # nothing answered yet
    with open(tr, "a") as f:
        f.write(json.dumps(_result("toolu_B", 0)) + "\n")    # you said no
    hook.handle({**base, "hook_event_name": "PreToolUse", "tool_name": "Read", "tool_use_id": "toolu_R2"}, B.SESSIONS_DIR)
    rec = _file()
    assert rec["state"] == "working" and "ask" not in rec


def test_a_prompts_notification_never_moves_it_to_another_call(sessions):
    hook.handle({"session_id": "a", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_use_id": "toolu_B"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "PermissionRequest", "tool_name": "Bash"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_use_id": "toolu_OTHER", "agent_id": "agent-1"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "Notification",
                 "notification_type": "permission_prompt"}, B.SESSIONS_DIR)
    assert _file()["ask"] == {"id": "toolu_B", "tool": "Bash", "agent": ""}
    hook.handle({"session_id": "a", "hook_event_name": "PostToolUse", "tool_name": "Bash",
                 "tool_use_id": "toolu_OTHER", "agent_id": "agent-1"}, B.SESSIONS_DIR)
    assert _file()["state"] == "asking"
    hook.handle({"session_id": "a", "hook_event_name": "PostToolUse", "tool_name": "Bash",
                 "tool_use_id": "toolu_B"}, B.SESSIONS_DIR)
    assert _file()["state"] == "working"


def test_a_prompt_is_not_paired_with_a_different_tools_call(sessions):
    hook.handle({"session_id": "a", "hook_event_name": "PreToolUse", "tool_name": "Read",
                 "tool_use_id": "toolu_R"}, B.SESSIONS_DIR)
    hook.handle({"session_id": "a", "hook_event_name": "PermissionRequest", "tool_name": "Bash"}, B.SESSIONS_DIR)
    assert _file()["ask"] == {"id": "", "tool": "Bash", "agent": ""}
    hook.handle({"session_id": "a", "hook_event_name": "PostToolUse", "tool_name": "Read",
                 "tool_use_id": "toolu_R"}, B.SESSIONS_DIR)
    assert _file()["state"] == "asking"
    hook.handle({"session_id": "a", "hook_event_name": "PostToolUse", "tool_name": "Bash"}, B.SESSIONS_DIR)
    assert _file()["state"] == "working"


def test_events_arriving_at_the_same_moment_do_not_undo_a_question(tmp_path):
    """Real processes, started together: a question and the plain tool calls
    of the same turn. Whatever order they land in, the question stays."""
    import subprocess, sys as _sys
    script = str(Path(hook.__file__))
    runner = ("import sys, json, pathlib, importlib.util as u;"
              "s = u.spec_from_file_location('h', sys.argv[1]); h = u.module_from_spec(s);"
              "s.loader.exec_module(h); h.process_info = lambda prev, fresh: (0, '');"
              "h.handle(json.loads(sys.argv[3]), pathlib.Path(sys.argv[2]))")
    for round_no in range(6):
        d = tmp_path / f"r{round_no}"
        d.mkdir()
        events = [{"session_id": "a", "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                   "tool_use_id": "toolu_Q"}]
        events += [{"session_id": "a", "hook_event_name": "PreToolUse", "tool_name": "Read",
                    "tool_use_id": f"toolu_{i}"} for i in range(5)]
        procs = [subprocess.Popen([_sys.executable, "-c", runner, script, str(d), json.dumps(ev)])
                 for ev in events]
        assert all(p.wait(timeout=20) == 0 for p in procs)
        rec = json.loads((d / "a.json").read_text())
        assert rec["state"] == "asking" and rec["ask"]["id"] == "toolu_Q", round_no

"""Headless tests: state detection, fleet layout, sounds, the hook, the installer.

Run:  python3 -m pytest tests/
"""
import importlib.util
import io
import json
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
    assert B.winning_session()["_key"] == "b"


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
    sessions("a", "working", age=B.WORKING_QUIET_SEC + 5)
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


def test_question_and_permission_become_asking_through_the_real_hook(sessions):
    for sid, ev in (("q", {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                           "tool_input": {"questions": [{"question": "Ship it?"}]}}),
                    ("p", {"hook_event_name": "PermissionRequest", "tool_name": "Bash",
                           "tool_input": {"command": "rm -rf build"}})):
        hook.handle({"session_id": sid, **ev}, B.SESSIONS_DIR)
    recs = {r["_key"]: r for r in B.live_sessions()}
    assert recs["q"]["effective_state"] == recs["p"]["effective_state"] == "asking"
    assert recs["q"]["reason"] == "Ship it?"
    assert recs["p"]["reason"] == "Bash: rm -rf build"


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
    # "event" / "project" / "reason"
    rec = {"state": "working", "ts": int(time.time()), "work_started": 1,
           "session": "old", "transcript": "", "cwd": "/Users/me/shop",
           "term": "vscode", "app_id": "x", "iterm_id": "", "tty": "", "ppids": "1,2"}
    (B.SESSIONS_DIR / "old.json").write_text(json.dumps(rec))
    [r] = B.live_sessions()
    assert r["effective_state"] == "working"
    assert r["project"] == "shop" and r["reason"] == ""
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


# -------------------------------------------------------------------- fleet
def _recs(*states):
    return [{"_key": f"s{i}", "effective_state": st} for i, st in enumerate(states)]


def test_single_session_has_no_fleet():
    assert B.fleet_targets(_recs("working")) == {}


def test_asking_boat_sails_to_the_front_row():
    t = B.fleet_targets(_recs("working", "asking", "idle"))
    assert len(t) == 3
    assert t["s1"][1] == B._FRONT_Y and t["s1"][2] > t["s0"][2]   # nearer + bigger
    assert t["s0"][1] == t["s2"][1] == B._BACK_Y


def test_fleet_cap_never_drops_an_asking_session():
    recs = _recs(*(["working"] * 7 + ["asking"]))
    t = B.fleet_targets(recs)
    assert len(t) == B.MAX_BOATS and "s7" in t


def test_boats_stay_inside_the_dome():
    t = B.fleet_targets(_recs(*(["working"] * 2 + ["asking"] * 3)))
    for x, y, s, _ in t.values():
        for dx in (-10 * s, 10 * s):                    # hull ends
            assert (x + dx - B.GCX) ** 2 + (y - B.GCY) ** 2 < B.GR ** 2


def test_step_fleet_fades_in_and_out():
    boats = {}
    tg = B.fleet_targets(_recs("working", "asking"))
    for _ in range(60):
        B.step_fleet(boats, tg, 1 / 30)
    assert set(boats) == {"s0", "s1"} and all(b["a"] == 1.0 for b in boats.values())
    for _ in range(60):
        B.step_fleet(boats, {}, 1 / 30)
    assert boats == {}


def test_sound_modes():
    assert B.sound_allowed("all", "working")
    assert B.sound_allowed("alerts", "asking") and not B.sound_allowed("alerts", "working")
    assert not B.sound_allowed("off", "asking")


def test_missing_pyobjc_is_reported_once(monkeypatch, caplog):
    monkeypatch.setattr(B, "_pyobjc_warned", False)
    with caplog.at_level("WARNING", logger="beacon"):
        B._warn_no_pyobjc()
        B._warn_no_pyobjc()
    assert len(caplog.records) == 1
    assert "pyobjc" in caplog.records[0].getMessage()


def test_render_with_fleet_offscreen():
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    boats = {}
    for _ in range(90):
        B.step_fleet(boats, B.fleet_targets(_recs("working", "asking")), 1 / 30)
    img = QImage(B.W, B.H, QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    B.render_scene(p, "asking", 3.0, B.Anim(), B.PALETTES["asking"], "", boats)
    p.end()
    b = boats["s1"]
    assert img.pixelColor(int(b["x"]) + 4, int(b["y"] - 6 * b["s"])).alpha() == 255
    assert img.pixelColor(2, 2).alpha() == 0          # nothing drawn outside the object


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


def test_hook_adds_event_project_and_reason_without_dropping_fields(tmp_path):
    ev = {"session_id": "abc", "hook_event_name": "PermissionRequest",
          "tool_name": "Bash", "tool_input": {"command": "npm run build\necho hi"},
          "transcript_path": "/t.jsonl", "cwd": "/Users/me/shop/"}
    hook.handle(ev, tmp_path)
    rec = json.loads((tmp_path / "abc.json").read_text())
    # every field the older format had is still there, under the same name
    for key in ("state", "ts", "session", "transcript", "cwd", "term", "app_id"):
        assert key in rec
    assert rec["event"] == "PermissionRequest"
    assert rec["project"] == "shop"
    assert rec["reason"] == "Bash: npm run build"


@pytest.mark.parametrize("event,expected", [
    ({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
      "tool_input": {"questions": [{"question": "Which colour?\nPick one.",
                                    "header": "Colour", "options": []}]}},
     "Which colour?"),
    ({"hook_event_name": "PermissionRequest", "tool_name": "Edit",
      "tool_input": {"file_path": "/a/very/long/path/beacon.py"}}, "Edit: beacon.py"),
    ({"hook_event_name": "PermissionRequest", "tool_name": "WebFetch",
      "tool_input": {"url": "https://example.com"}}, "WebFetch: https://example.com"),
    ({"hook_event_name": "PermissionRequest", "tool_name": "mcp__x__y",
      "tool_input": {}}, "mcp__x__y"),
    ({"hook_event_name": "Notification", "notification_type": "permission_prompt",
      "message": "Claude needs your permission to use Bash"},
     "Claude needs your permission to use Bash"),
    ({"hook_event_name": "StopFailure", "error": {"message": "rate limited"}}, "rate limited"),
    ({"hook_event_name": "PreToolUse", "tool_name": "Bash",
      "tool_input": {"command": "ls"}}, ""),            # plain work: no reason
    ({"hook_event_name": "PermissionRequest", "tool_input": "not a dict"}, ""),
])
def test_hook_reason(event, expected):
    assert hook.reason_for(event) == expected


def test_hook_reason_is_one_short_line():
    ev = {"hook_event_name": "PermissionRequest", "tool_name": "Bash",
          "tool_input": {"command": "x" * 300}}
    reason = hook.reason_for(ev)
    assert len(reason) == hook.REASON_MAX and reason.endswith("…")
    assert "\n" not in reason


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

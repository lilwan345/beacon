"""Web scenes (scene_web.py): everything except the web view itself.

No test here creates a QWebEngineView: the page, its loading and WebGL are
checked by tools/web_harness.py on a real screen. These tests cover what the
host decides on its own: the fleet it sends, the calls remembered until the
page is ready, the mouse-through decisions, geometry, and the fallbacks.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import beacon as B  # noqa: E402
import scene_web as SW  # noqa: E402
from PySide6.QtCore import QRect, QRectF, QPointF  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def no_engine_check(monkeypatch):
    """Build web scenes without importing Qt WebEngine."""
    monkeypatch.setattr(SW, "web_engine_problem", lambda: None)


def rec(key, state, ts=100.0, project=None):
    return {"_key": key, "effective_state": state, "ts": ts, "project": project or f"p-{key}"}


def poll(lens, fleet, now):
    lens.poll(fleet, now)
    return now


# ------------------------------------------------------------------- fleet
def test_no_session_is_resting(qapp):
    lens = B.Lens("resting", [])
    assert SW.fleet_payload(lens, None, {}) == []


def test_one_session_is_the_fleet(qapp):
    lens = B.Lens("working", [rec("a", "working")])
    assert SW.fleet_payload(lens, None, {}) == [
        {"key": "a", "state": "working", "folder": "p-a"}]


def test_many_sessions_follow_the_lens_markers(qapp):
    """Same sessions, order and cap as the markers: key order, at most five,
    and an asking session is never the one left out."""
    fleet = [rec(k, "idle") for k in "gfedcba"] + [rec("z", "asking", ts=200)]
    lens = B.Lens("idle", fleet)
    for t in (0.0, 0.5, 1.0, 1.5):                      # past the arming delay
        lens.poll(fleet, 1000 + t)
    got = SW.fleet_payload(lens, None, {})
    keys = [e["key"] for e in got]
    assert keys == sorted(m.id for m in lens.row.marks.values() if m.live)
    assert len(keys) == B.MAX_MARKERS and "z" in keys
    assert next(e for e in got if e["key"] == "z")["state"] == "asking"


def test_asking_shows_only_once_the_lens_commits(qapp):
    """While a session arms, it keeps its last look; then it asks."""
    looks = {}
    fleet = [rec("a", "working")]
    lens = B.Lens("working", fleet)
    assert SW.fleet_payload(lens, None, looks)[0]["state"] == "working"
    asking = [rec("a", "asking", ts=150)]
    lens.poll(asking, 1000.0)
    assert lens.shown != "asking"
    assert SW.fleet_payload(lens, None, looks)[0]["state"] == "working"
    for t in (0.5, 1.0, 1.5):
        lens.poll(asking, 1000 + t)
    assert lens.shown == "asking"
    assert SW.fleet_payload(lens, None, looks)[0]["state"] == "asking"


def test_a_question_waiting_at_start_shows_at_once(qapp):
    """The lens enters it quietly; the page shows it in its first setFleet,
    which snaps to the settled look instead of playing the rise."""
    fleet = [rec("a", "asking", ts=150), rec("b", "idle")]
    lens = B.Lens("asking", fleet)
    assert lens.shown != "asking"                        # the lens still arms
    states = {e["key"]: e["state"] for e in SW.fleet_payload(lens, None, {})}
    assert states == {"a": "asking", "b": "idle"}
    lens.acked["a"] = 150                                # clicked: on your way to it
    assert {e["key"]: e["state"] for e in SW.fleet_payload(lens, None, {})}["a"] != "asking"
    lens.acked.clear()
    lens.poll([rec("a", "asking", ts=300), rec("b", "idle")], 1000.0)   # a new question
    assert {e["key"]: e["state"] for e in SW.fleet_payload(lens, None, {})}["a"] != "asking"


def test_two_sessions_arming_keep_their_marker_look(qapp):
    fleet = [rec("a", "idle"), rec("b", "done")]
    lens = B.Lens("idle", fleet)
    lens.poll([rec("a", "idle"), rec("b", "asking", ts=150)], 1000.0)
    states = {e["key"]: e["state"] for e in SW.fleet_payload(lens, None, {})}
    assert states["b"] != "asking"


def test_forced_states(qapp):
    lens = B.Lens("resting", [])
    assert SW.fleet_payload(lens, "asking", {}) == [
        {"key": SW.FORCED, "state": "asking", "folder": ""}]
    assert SW.fleet_payload(lens, "resting", {}) == []


def test_looks_forget_gone_sessions(qapp):
    looks = {}
    lens = B.Lens("idle", [rec("a", "idle")])
    SW.fleet_payload(lens, None, looks)
    lens.poll([], 1000.0)
    SW.fleet_payload(lens, None, looks)
    assert looks == {}


# -------------------------------------------------------------- page link
def test_calls_wait_for_the_page_and_only_the_latest_is_sent():
    sent = []
    link = SW.PageLink(sent.append)
    link.set_paused(False)
    assert link.set_fleet([{"key": "a", "state": "idle", "folder": "x"}])
    link.set_aim(0.1, -0.9)
    assert link.set_fleet([{"key": "a", "state": "working", "folder": "x"}])
    link.set_aim(0.2, -0.8)
    assert sent == []                                  # not ready: nothing yet
    link.mark_ready()
    assert sent == ["window.beacon.setAim(0.2, -0.8)",
                    'window.beacon.setFleet([{"key": "a", "state": "working", "folder": "x"}])',
                    "window.beacon.setPaused(false)"]


def test_unchanged_values_are_not_sent_again():
    sent = []
    link = SW.PageLink(sent.append)
    link.mark_ready()
    fleet = [{"key": "a", "state": "idle", "folder": "x"}]
    assert link.set_fleet(fleet) is True
    assert link.set_fleet([dict(e) for e in fleet]) is False
    link.set_aim(0.5, 0.5)
    link.set_aim(0.501, 0.499)                         # rounds to the same
    link.set_paused(True)
    link.set_paused(True)
    assert len(sent) == 3
    assert link.set_fleet([]) is True                  # resting is a change too
    assert sent[-1] == "window.beacon.setFleet([])"


def test_a_reloaded_page_gets_everything_again():
    sent = []
    link = SW.PageLink(sent.append)
    link.mark_ready()
    link.set_fleet([])
    link.ready, link._sent = False, {}
    link.mark_ready()
    assert sent == ["window.beacon.setFleet([])", "window.beacon.setFleet([])"]


def test_folder_names_are_sent_as_json():
    sent = []
    link = SW.PageLink(sent.append)
    link.mark_ready()
    link.set_fleet([{"key": "a", "state": "idle", "folder": 'it\'s "x"</script>'}])
    payload = sent[0][len("window.beacon.setFleet("):-1]
    assert json.loads(payload)[0]["folder"] == 'it\'s "x"</script>'


# ------------------------------------------------------------------ mouse
INFO = {"state": "working", "fps": 30, "size": {"w": 630, "h": 630},
        "object": {"x": 105, "y": 450, "w": 420, "h": 120},
        "hits": [{"key": "a", "x": 105, "y": 450, "w": 210, "h": 120},
                 {"key": "b", "x": 315, "y": 450, "w": 210, "h": 120}]}


def test_info_is_read_at_the_current_zoom():
    gate = SW.MouseGate((0, 0, 1, 1))
    assert gate.update(INFO, 630.0)                    # Size 1.5: 630 CSS px wide
    assert gate.object == (70.0, 300.0, 280.0, 80.0)
    assert gate.hits == [("a", (70.0, 300.0, 140.0, 80.0)), ("b", (210.0, 300.0, 140.0, 80.0))]


def test_mouse_through_decisions():
    gate = SW.MouseGate((0, 0, 1, 1))
    gate.update(INFO, 630.0)
    assert gate.wants(200, 340)                        # on the object
    assert gate.wants(70 - SW.HIT_PAD + 0.5, 340)      # just inside the pad
    assert not gate.wants(70 - SW.HIT_PAD - 1, 340)    # just outside
    assert not gate.wants(210, 100)                    # the empty top of the window
    assert not gate.wants(10, 10)
    assert gate.key_at(100, 340) == "a" and gate.key_at(300, 340) == "b"
    assert gate.key_at(210, 100) is None


def test_the_smallest_hit_rect_wins_where_rects_overlap():
    """Heliostat: the asking slice's box holds a slim slice's box."""
    gate = SW.MouseGate((0, 0, 1, 1))
    gate.update({"object": {"x": 40, "y": 40, "w": 340, "h": 340},
                 "hits": [{"key": "ask", "x": 40, "y": 40, "w": 340, "h": 340},
                          {"key": "slim", "x": 250, "y": 250, "w": 100, "h": 100}]}, 420.0)
    assert gate.key_at(300, 300) == "slim"
    assert gate.key_at(100, 100) == "ask"


def test_a_hit_outside_the_object_still_takes_the_mouse():
    """Heliostat's slices or a rising column may reach past `object`."""
    gate = SW.MouseGate((0, 0, 1, 1))
    gate.update({"object": {"x": 100, "y": 100, "w": 50, "h": 50},
                 "hits": [{"key": "a", "x": 300, "y": 300, "w": 20, "h": 20}]}, 420.0)
    assert gate.wants(310, 310)


@pytest.mark.parametrize("bad", [None, [], {}, {"object": None},
                                 {"object": {"x": 1, "y": 2, "w": "wide", "h": 3}},
                                 {"object": {"x": 1, "y": 2, "w": -5, "h": 3}}])
def test_bad_info_is_ignored(bad):
    gate = SW.MouseGate((1, 2, 3, 4))
    assert not gate.update(bad, 420.0)
    assert gate.object == (1, 2, 3, 4) and not gate.known


def test_bad_hits_are_skipped():
    gate = SW.MouseGate((0, 0, 1, 1))
    gate.update({"object": {"x": 0, "y": 0, "w": 10, "h": 10},
                 "hits": [{"x": 0, "y": 0, "w": 5, "h": 5}, "junk",
                          {"key": "a", "x": 0, "y": 0, "w": 5, "h": 5}]}, 420.0)
    assert [k for k, _ in gate.hits] == ["a"]


def test_aim_points_at_the_screen_centre():
    screen = QRectF(0, 0, 1000, 800)
    dx, dy = SW.aim_vector(QRectF(800, 600, 200, 200), screen)
    assert dx < 0 and dy < 0 and abs(dx * dx + dy * dy - 1) < 1e-9
    assert SW.aim_vector(QRectF(400, 300, 200, 200), screen) == (-0.7071, -0.7071)


# -------------------------------------------------------------- the scene
def scene_with(cls, fleet_entries, info=None, vw=420.0):
    s = cls()
    s.link.mark_ready = lambda: None
    s.link.set_fleet(fleet_entries)
    if info is not None:
        s.gate.update(info, vw)
    return s


def test_clicks_follow_the_app_rules(qapp, no_engine_check):
    two = [{"key": "a", "state": "idle", "folder": "one"},
           {"key": "b", "state": "asking", "folder": "two"}]
    s = scene_with(SW.StubScene, two, INFO, 630.0)
    lens = B.Lens("resting", [])
    assert s.press_target(100, 340, lens) == ("marker", "a")
    assert s.press_target(300, 340, lens) == ("marker", "b")
    assert s.press_target(10, 10, lens) == (None, None)        # empty: nothing
    one = scene_with(SW.StubScene, two[:1], INFO, 630.0)
    assert one.press_target(100, 340, lens) == ("lens", None)  # the only session


def test_a_click_reaches_the_lens_session(qapp, no_engine_check):
    fleet = [rec("a", "idle"), rec("b", "asking", ts=150)]
    lens = B.Lens("idle", fleet)
    for t in (0.0, 0.5, 1.0, 1.5):
        lens.poll(fleet, 1000 + t)
    s = SW.StubScene()
    s.sync(lens)
    s.gate.update(INFO, 630.0)
    kind, key = s.press_target(300, 340, lens)
    assert lens.click_session(kind, key)["_key"] == "b"


def test_forced_sessions_take_no_click_and_show_no_label(qapp, no_engine_check):
    s = scene_with(SW.StubScene, [{"key": SW.FORCED, "state": "asking", "folder": ""}],
                   {"object": {"x": 0, "y": 0, "w": 420, "h": 420},
                    "hits": [{"key": SW.FORCED, "x": 0, "y": 0, "w": 420, "h": 420}]})
    lens = B.Lens("resting", [])
    assert s.press_target(200, 200, lens) == (None, None)
    assert s.hover_key(200, 200, lens) is None


def test_hover_label_text(qapp, no_engine_check):
    s = scene_with(SW.StubScene, [{"key": "a", "state": "asking", "folder": "proj"},
                                  {"key": "b", "state": "confused", "folder": "x"}], INFO, 630.0)
    lens = B.Lens("resting", [])
    assert s.hover_key(100, 340, lens) == "a"
    assert s.label_text(lens, "a") == ("proj", "needs you")
    assert s.label_text(lens, "b") == ("x", "error")
    assert s.label_text(lens, "gone") is None


def test_hover_label_sits_above_the_session(qapp, no_engine_check):
    s = scene_with(SW.StubScene, [{"key": "a", "state": "idle", "folder": "proj"},
                                  {"key": "b", "state": "idle", "folder": "x"}], INFO, 630.0)
    label = B.HoverLabel()
    try:
        s.place_label(label, "a", B.Lens("resting", []), QPointF(1000, 500), 1.5,
                      QRect(0, 0, 3000, 2000), 1.0)
        cx = 1000 + (70 + 70) * 1.5                    # the middle of a's hit rect
        assert abs(label.x() + label.width() / 2 - cx) < 3
        assert label.y() + label.height() <= 500 + 300 * 1.5
    finally:
        label.close()


def test_the_window_is_only_redrawn_by_the_page(qapp, no_engine_check):
    s = SW.FerroScene()
    lens = B.Lens("idle", [rec("a", "idle")])
    lens.fade_secs = B.CROSSFADE_S
    fps, rect = s.frame(lens, busy=False)
    assert fps == 0 and rect is not None and rect.isEmpty()
    assert s.frame(lens, busy=True)[0] == 60
    lens.commit("asking", 1000.0)                      # the bell needs the lens to tick
    assert s.frame(lens, busy=False)[0] == 30
    assert s.mask(1.5).isEmpty()                       # no mask: nothing is clipped


# ---------------------------------------------------------------- geometry
G = QRect(0, 25, 1728, 1092)                           # a usable area (menu bar on top)


def test_ferro_sits_on_the_bottom_edge(qapp, no_engine_check):
    s = SW.FerroScene()
    s.gate.object = (70.0, 290.0, 280.0, 75.0)
    for zoom in (1.0, 1.5, 2.0):
        w = h = round(420 * zoom)
        x, y = s.default_position(G, w, h)
        assert abs(x + (70 + 140) * zoom - (G.x() + G.width() / 2)) <= 1
        assert y + h == G.bottom() + 1        # the window's bottom edge, so the spill shows
        assert s.keep_visible(x, y, G, zoom, w, h) == (x, y)


def test_heliostat_sits_in_the_corner(qapp, no_engine_check):
    s = SW.HeliostatScene()
    s.gate.object = (40.0, 40.0, 340.0, 340.0)
    x, y = s.default_position(G, 420, 420)
    assert x + 380 == G.right() + 1 - s.margin
    assert y + 380 == G.bottom() + 1 - s.margin


def test_keep_visible_keeps_the_object_on_screen(qapp, no_engine_check):
    s = SW.HeliostatScene()
    s.gate.object = (40.0, 40.0, 340.0, 340.0)
    x, y = s.keep_visible(-1000, 5000, G, 1.0, 420, 420)
    assert x + 40 == G.left() and y + 380 == G.bottom() + 1


def test_ferro_drop_snaps_to_the_bottom(qapp, no_engine_check):
    s = SW.FerroScene()
    s.gate.object = (70.0, 290.0, 280.0, 75.0)
    near = G.bottom() + 1 - 420 - 15
    assert s.drop(300, near, G, 1.0, 420, 420)[1] == G.bottom() + 1 - 420
    assert s.drop(300, near + 30, G, 1.0, 420, 420)[1] == G.bottom() + 1 - 420   # never below it
    far = G.bottom() + 1 - 420 - 200
    assert s.drop(300, far, G, 1.0, 420, 420)[1] == far
    h = SW.HeliostatScene()
    h.gate.object = (40.0, 40.0, 340.0, 340.0)
    assert h.drop(300, 400, G, 1.0, 420, 420) == (300, 400)


def test_resize_keeps_the_anchor_in_place(qapp, no_engine_check):
    s = SW.FerroScene()
    s.gate.object = (70.0, 290.0, 280.0, 75.0)          # anchor: (210, 420), the window's bottom
    x, y = s.resized((500, 600), 1.0, 2.0, (420, 420), (840, 840))
    assert (x + 210 * 2, y + 420 * 2) == (500 + 210, 600 + 420)
    h = SW.HeliostatScene()
    h.gate.object = (40.0, 40.0, 340.0, 340.0)          # anchor: (380, 380)
    x, y = h.resized((500, 600), 1.5, 1.0, (630, 630), (420, 420))
    assert (x + 380, y + 380) == (500 + 570, 600 + 570)


def test_position_round_trip_keeps_other_scenes(qapp, no_engine_check):
    s = SW.FerroScene()
    rec_ = s.position_record(12, 34)
    assert rec_ == {"ferro": {"x": 12, "y": 34}}
    saved = {"x": 1, "y": 2, "v": 2, "doorway": {"edge": "left", "x": 0, "y": 9}, **rec_}
    assert s.restore_position(saved, G, 420, 420) == (12, 34)
    assert SW.HeliostatScene().restore_position(saved, G, 420, 420) is None
    assert s.restore_position({"ferro": {"x": "a"}}, G, 420, 420) is None
    assert s.restore_position({"ferro": [1, 2]}, G, 420, 420) is None


# --------------------------------------------------------------- fallbacks
def test_no_web_engine_falls_back_to_the_lens(qapp, monkeypatch, caplog):
    monkeypatch.setattr(SW, "web_engine_problem", lambda: "Qt WebEngine is not available (test)")
    with caplog.at_level("WARNING", logger="beacon"):
        assert isinstance(B.make_scene("ferro"), B.LensScene)
        assert isinstance(B.make_scene("heliostat"), B.LensScene)
    assert len([r for r in caplog.records if "ferro" in r.getMessage()]) == 1


def test_a_missing_page_falls_back_to_the_lens(qapp, monkeypatch, tmp_path, no_engine_check):
    monkeypatch.setattr(SW, "WEB_DIR", tmp_path)
    assert isinstance(B.make_scene("ferro"), B.LensScene)


def test_a_failing_page_sends_the_window_back_to_the_lens(qapp, no_engine_check, caplog):
    class FakeWindow:
        asked = []

        def set_scene(self, name):
            self.asked.append(name)
    s = SW.FerroScene()
    s.window = FakeWindow()
    with caplog.at_level("WARNING", logger="beacon"):
        s._fail("WebGL2 is not available")
        s._fail("the page did not load")              # said once, done once
    qapp.processEvents()
    assert FakeWindow.asked == ["lens"]
    lines = [r.getMessage() for r in caplog.records if "Ferro" in r.getMessage()]
    assert lines == ["Beacon: the Ferro scene failed (WebGL2 is not available); using the lens"]


def test_web_engine_problem_reports_an_import_failure(monkeypatch):
    import builtins
    real = builtins.__import__

    def fake(name, *a, **kw):
        if name.startswith("PySide6.QtWebEngine"):
            raise ImportError("no module")
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", fake)
    assert "not available" in SW.web_engine_problem()


# ---------------------------------------------------------------- the menu
def test_scenes_prefs_and_menu_know_the_web_scenes():
    assert B.SCENES["ferro"] == ("Ferro", "scene_web:FerroScene")
    assert B.SCENES["heliostat"] == ("Heliostat", "scene_web:HeliostatScene")
    assert "stub" not in B.SCENES                      # the stand-in is for tests only
    for name in ("ferro", "heliostat"):
        assert B.scene_from_prefs({"scene": name}) == name
        assert B.is_web_scene(name)
        prefs, _ = B.migrate_prefs({"scene": name, "sound": "all"})
        assert prefs["scene"] == name
    assert not B.is_web_scene("lens") and not B.is_web_scene("doorway")
    assert not B.is_web_scene("nonsense")


def test_the_stub_page_is_there():
    page = (ROOT / "web" / "_stub" / "index.html").read_text()
    for part in ("window.beacon", "ready:", "setFleet", "setAim", "setPaused", "info",
                 "embed", "overflow: hidden", "premultipliedAlpha: true"):
        assert part in page, part
    assert "http://" not in page and "https://" not in page


# ------------------------------------------------------------------ widget
def test_window_switches_into_and_out_of_a_web_scene(qapp, tmp_path, monkeypatch,
                                                     no_engine_check):
    """A web scene in the real window, with a plain widget standing in for
    the web view: size, prefs, window.json, and the view gone after."""
    from PySide6.QtWidgets import QWidget
    monkeypatch.setattr(B, "HOME", tmp_path)
    monkeypatch.setattr(B, "PREFS_JSON", tmp_path / "prefs.json")
    monkeypatch.setattr(B, "WINDOW_JSON", tmp_path / "window.json")
    monkeypatch.setattr(B, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(B, "ensure_sounds", lambda: {})
    made = []

    def fake_view(self):
        self.view = QWidget(self.window)
        made.append(self.view)
    monkeypatch.setattr(SW.WebScene, "_make_view", fake_view)
    w = B.Beacon()
    try:
        w.set_scene("ferro")
        for _ in range(40):
            w._step_fade(1 / 60)
        assert w.scene_name == "ferro" and isinstance(w.scene, SW.FerroScene)
        # web scenes draw at half their 420 pt design size on Size 1 (base_zoom)
        assert (w.width(), w.height()) == (210, 210) and len(made) == 1
        assert json.loads((tmp_path / "prefs.json").read_text())["scene"] == "ferro"
        w.set_size("medium")
        assert (w.width(), w.height()) == (315, 315)   # Size 1.5 x base_zoom 0.5
        w.force("asking")
        assert w.scene.link.fleet == [{"key": SW.FORCED, "state": "asking", "folder": ""}]
        w.set_live()
        w._save_position()
        assert "ferro" in json.loads((tmp_path / "window.json").read_text())
        w.hide()
        assert w.scene.link.paused is True             # hidden: the page stops
        w.show()
        assert w.scene.link.paused is False
        web = w.scene
        w._swap_scene("lens")
        assert web.window is None and web.view is None # the page is dropped
        assert (w.width(), w.height()) == (225, 225)   # the lens at Size 1.5
        saved = json.loads((tmp_path / "window.json").read_text())
        w._save_position()
        assert "ferro" in json.loads((tmp_path / "window.json").read_text())
        assert saved["ferro"] == json.loads((tmp_path / "window.json").read_text())["ferro"]
    finally:
        w.close()
        w.label.close()
    w2 = B.Beacon()                                    # a new window starts where it was left
    try:
        assert w2.scene_name == "lens"
        w2._swap_scene("heliostat")
        assert isinstance(w2.scene, SW.HeliostatScene) and w2.width() == 315
    finally:
        w2._swap_scene("lens")
        w2.close()
        w2.label.close()


def test_hover_in_the_window_shows_the_session_label(qapp, tmp_path, monkeypatch,
                                                     no_engine_check):
    """The move the scene hands the window when it starts taking the mouse
    reaches Beacon's own hover code, and the label names that session."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QWidget
    monkeypatch.setattr(B, "HOME", tmp_path)
    monkeypatch.setattr(B, "PREFS_JSON", tmp_path / "prefs.json")
    monkeypatch.setattr(B, "WINDOW_JSON", tmp_path / "window.json")
    monkeypatch.setattr(B, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(B, "ensure_sounds", lambda: {})
    monkeypatch.setattr(B, "live_sessions",
                        lambda now=None: [rec("a", "idle", project="alpha"),
                                          rec("b", "working", project="beta")])
    monkeypatch.setattr(SW.WebScene, "_make_view",
                        lambda self: setattr(self, "view", QWidget(self.window)))
    (tmp_path / "prefs.json").write_text(json.dumps({"scene": "ferro", "version": 2}))
    w = B.Beacon()
    try:
        w.show()
        assert isinstance(w.scene, SW.FerroScene)
        assert [e["key"] for e in w.scene.link.fleet] == ["a", "b"]
        w.scene.gate.update(INFO, 420.0 * 1.5)        # rects for Size 1.5, read at zoom 1
        local = QPointF(300 * w.zoom, 340 * w.zoom)    # over session b
        QApplication.sendEvent(w, QMouseEvent(QEvent.MouseMove, local, w.mapToGlobal(local),
                                              Qt.NoButton, Qt.NoButton, Qt.NoModifier))
        assert w._hover_pending == "b"
        for _ in range(30):
            w._step_hover(1 / 60)
        assert w.label.isVisible() and (w.label.folder, w.label.word) == ("beta", "working")
        QApplication.sendEvent(w, QEvent(QEvent.Leave))   # what the scene sends on release
        assert w._hover_pending is None
    finally:
        w._swap_scene("lens")
        w.close()
        w.label.close()


def test_a_leave_while_on_the_object_keeps_the_hover(qapp, tmp_path, monkeypatch,
                                                     no_engine_check):
    """macOS sends a Leave a moment after the window starts taking the mouse,
    with the pointer still on the object. Beacon must not see it (it would
    clear the hover label and no move would bring it back). Once the pointer
    is really off the object, a Leave goes through."""
    from PySide6.QtCore import QEvent, QPoint, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QWidget
    monkeypatch.setattr(B, "HOME", tmp_path)
    monkeypatch.setattr(B, "PREFS_JSON", tmp_path / "prefs.json")
    monkeypatch.setattr(B, "WINDOW_JSON", tmp_path / "window.json")
    monkeypatch.setattr(B, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(B, "ensure_sounds", lambda: {})
    monkeypatch.setattr(B, "live_sessions",
                        lambda now=None: [rec("a", "idle", project="alpha"),
                                          rec("b", "working", project="beta")])
    monkeypatch.setattr(SW.WebScene, "_make_view",
                        lambda self: setattr(self, "view", QWidget(self.window)))
    (tmp_path / "prefs.json").write_text(json.dumps({"scene": "ferro", "version": 2}))
    w = B.Beacon()
    try:
        w.show()
        w.scene.gate.update(INFO, 420.0 * 1.5)
        local = QPointF(300 * w.zoom, 340 * w.zoom)    # over session b
        pointer = w.mapToGlobal(local).toPoint()
        monkeypatch.setattr(SW.QCursor, "pos", staticmethod(lambda: QPoint(pointer)))
        w.scene._capturing = True
        QApplication.sendEvent(w, QMouseEvent(QEvent.MouseMove, local, w.mapToGlobal(local),
                                              Qt.NoButton, Qt.NoButton, Qt.NoModifier))
        assert w._hover_pending == "b"
        QApplication.sendEvent(w, QEvent(QEvent.Leave))   # the spurious one
        assert w._hover_pending == "b"
        away = w.mapToGlobal(QPointF(5, 5)).toPoint()   # an empty corner
        monkeypatch.setattr(SW.QCursor, "pos", staticmethod(lambda: QPoint(away)))
        QApplication.sendEvent(w, QEvent(QEvent.Leave))
        assert w._hover_pending is None
    finally:
        w._swap_scene("lens")
        w.close()
        w.label.close()


# ------------------------------------------------- the native window (macOS)
class FakeNSWindow:
    """Stands in for the NSWindow offscreen (where _nswindow gives None) and
    records the calls that matter."""
    def __init__(self):
        self.calls = []
        self.shadow = True

    def setIgnoresMouseEvents_(self, flag):
        self.calls.append(("ignore", bool(flag)))

    def hasShadow(self):
        return self.shadow

    def setHasShadow_(self, flag):
        self.shadow = bool(flag)
        self.calls.append(("shadow", bool(flag)))

    def level(self):
        return 1000

    def setLevel_(self, level):
        pass


def tmp_home(monkeypatch, tmp_path, scene=None):
    """Beacon reads and writes only inside tmp_path, with a plain widget as
    the web view and two sessions."""
    from PySide6.QtWidgets import QWidget
    monkeypatch.setattr(B, "HOME", tmp_path)
    monkeypatch.setattr(B, "PREFS_JSON", tmp_path / "prefs.json")
    monkeypatch.setattr(B, "WINDOW_JSON", tmp_path / "window.json")
    monkeypatch.setattr(B, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(B, "ensure_sounds", lambda: {})
    monkeypatch.setattr(B, "live_sessions",
                        lambda now=None: [rec("a", "idle", project="alpha"),
                                          rec("b", "working", project="beta")])
    monkeypatch.setattr(SW.WebScene, "_make_view",
                        lambda self: setattr(self, "view", QWidget(self.window)))
    if scene:
        (tmp_path / "prefs.json").write_text(json.dumps({"scene": scene, "version": 2}))


def test_the_window_takes_the_mouse_only_over_the_object(qapp, tmp_path, monkeypatch,
                                                         no_engine_check):
    """attach makes the window click-through; the pointer check flips the
    flag on over the object and off away from it, never while a button is
    held; detach never sets the flag back to NO and gives the shadow back."""
    from PySide6.QtCore import QPoint
    tmp_home(monkeypatch, tmp_path, "ferro")
    ns = FakeNSWindow()
    monkeypatch.setattr(SW, "_nswindow", lambda widget: ns)
    held = [False]
    monkeypatch.setattr(SW, "_buttons_down", lambda: held[0])
    w = B.Beacon()
    try:
        w.show()
        assert ("ignore", True) in ns.calls and ns.shadow is False
        w.scene.gate.update(INFO, 420.0 * 1.5)
        on = w.mapToGlobal(QPointF(300 * w.zoom, 340 * w.zoom)).toPoint()
        off = w.mapToGlobal(QPointF(5, 5)).toPoint()
        pointer = [off]
        monkeypatch.setattr(SW.QCursor, "pos", staticmethod(lambda: QPoint(pointer[0])))
        ns.calls.clear()
        w.scene._check_pointer()
        assert ns.calls == []                          # already click-through
        pointer[0] = on
        w.scene._check_pointer()
        assert ns.calls == [("ignore", False)]         # over the object: take the mouse
        held[0], pointer[0] = True, off                # dragging off the object...
        w.scene._check_pointer()
        assert ns.calls == [("ignore", False)]         # ...never flips mid-press
        held[0] = False
        w.scene._check_pointer()
        assert ns.calls[-1] == ("ignore", True)
        ns.calls.clear()
        w._swap_scene("lens")
        assert ("ignore", False) not in ns.calls       # never an explicit NO
        assert ns.shadow is True
    finally:
        w.close()
        w.label.close()


def test_leaving_a_web_scene_drops_the_view_and_renews_the_window(qapp, tmp_path,
                                                                 monkeypatch, no_engine_check):
    import shiboken6
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    tmp_home(monkeypatch, tmp_path, "heliostat")
    renewed = []
    real = B.Beacon._fresh_native_window
    monkeypatch.setattr(B.Beacon, "_fresh_native_window",
                        lambda self: (renewed.append(self.scene_name), real(self)))
    w = B.Beacon()
    try:
        w.show()
        web, view = w.scene, w.scene.view
        w._swap_scene("lens")
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not shiboken6.isValid(view)             # the view is really gone
        assert web._watch is None and web.window is None
        assert renewed == ["heliostat"]                # a new native window after a web scene
        assert w.isVisible() and w.windowHandle() is not None
        heard = []
        web._window_event = heard.append
        QApplication.sendEvent(w, QEvent(QEvent.Hide))  # the old scene hears nothing more
        QApplication.sendEvent(w, QEvent(QEvent.Show))
        assert heard == []
        w._swap_scene("doorway")
        assert renewed == ["heliostat"]                # not after the lens
    finally:
        w.close()
        w.label.close()


def test_a_switch_fades_in_only_once_the_page_has_drawn(qapp, tmp_path, monkeypatch,
                                                        no_engine_check):
    tmp_home(monkeypatch, tmp_path)

    class FakePage:
        def runJavaScript(self, *a):
            pass
    w = B.Beacon()
    try:
        w.show()
        w.set_scene("ferro")
        for _ in range(20):                            # fade out and swap
            w._step_fade(1 / 60)
            if isinstance(w.scene, SW.FerroScene):
                break
        w.scene.page = FakePage()                      # a page that is still loading
        for _ in range(30):
            assert w._step_fade(1 / 60)                # still running...
        assert w._fade == 0.0                          # ...but held at nothing
        w.scene._drawn = True                          # the page drew its first fleet
        for _ in range(30):
            w._step_fade(1 / 60)
        assert w._fade == 1.0
        w.scene._drawn = False                         # a page that never draws...
        w.scene._attached_at -= SW.SHOW_WAIT_MAX_MS / 1000 + 0.1
        assert w.scene.ready_to_show()                 # ...is shown anyway after a while
        w.scene.page = None
    finally:
        w._swap_scene("lens")
        w.close()
        w.label.close()


def test_a_lost_webgl_context_falls_back_after_a_grace_period(qapp, monkeypatch,
                                                              no_engine_check):
    class FakeWindow:
        asked = []

        def set_scene(self, name):
            self.asked.append(name)
    s = SW.FerroScene()
    s.window = FakeWindow()
    clock = [100.0]
    monkeypatch.setattr(SW.time, "monotonic", lambda: clock[0])
    s._watch_lost(True)
    clock[0] += 1.0
    s._watch_lost(True)
    s._watch_lost(False)                               # it came back: start over
    s._watch_lost(True)
    clock[0] += SW.LOST_GRACE_MS / 1000 - 0.5
    s._watch_lost(True)
    qapp.processEvents()
    assert FakeWindow.asked == [] and not s._failed
    clock[0] += 1.0
    s._watch_lost(True)
    qapp.processEvents()
    assert FakeWindow.asked == ["lens"]


def test_pages_rebuild_after_a_lost_context():
    for key in ("ferro", "heliostat"):
        page = (ROOT / "web" / key / "index.html").read_text()
        assert "webglcontextrestored" in page and "lost" in page, key


def test_only_files_inside_web_may_load():
    from PySide6.QtCore import QUrl
    ok = SW.request_allowed
    assert ok(QUrl.fromLocalFile(str(SW.WEB_DIR / "ferro" / "index.html")))
    assert ok(QUrl("data:image/png;base64,AAAA")) and ok(QUrl("blob:file:///abc"))
    assert not ok(QUrl("https://example.com/x.js")) and not ok(QUrl("http://127.0.0.1/"))
    assert not ok(QUrl.fromLocalFile(str(ROOT / "beacon.py")))
    assert not ok(QUrl.fromLocalFile(str(SW.WEB_DIR / ".." / "beacon.py")))
    assert not ok(QUrl.fromLocalFile(str(SW.WEB_DIR) + "_other/index.html"))
    assert not ok(QUrl.fromLocalFile("/etc/hosts"))


def test_heliostat_guess_is_where_the_page_draws_the_disc():
    """The window is placed from the guess before the page answers; a wrong
    guess makes the disc hop when the first info() arrives."""
    assert SW.HeliostatScene.guess == (62.5, 54.4, 326.0, 333.9)


def test_harness_script_parsing():
    import importlib.util
    spec = importlib.util.spec_from_file_location("web_harness", ROOT / "tools" / "web_harness.py")
    wh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wh)
    steps = wh.parse_script("0:idle,working 3:asking 7:")
    assert steps == [(0.0, ["idle", "working"]), (3.0, ["asking"]), (7.0, [])]
    assert wh.fleet_at(steps, 1.0) == ["idle", "working"]
    assert wh.fleet_at(steps, 8.0) == []

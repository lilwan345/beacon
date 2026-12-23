"""Scenes: the lens stays pixel-identical, and the scene machinery works."""

import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import beacon as B  # noqa: E402
import lens_cases  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


# The hashes were recorded on macOS, the platform Beacon runs on. Qt rounds a
# few pixels differently elsewhere, so an exact comparison only means something here.
golden_mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="pixel hashes recorded on macOS")


def _check_golden(render):
    want = json.loads(lens_cases.GOLDEN.read_text())
    got = dict(lens_cases.cases(render))
    assert set(got) == set(want)
    assert [k for k in got if got[k] != want[k]] == []


@golden_mac_only
def test_lens_render_scene_is_pixel_identical(qapp):
    """render_scene draws exactly what it drew before scenes existed."""
    _check_golden(B.render_scene)


@golden_mac_only
def test_lens_scene_is_pixel_identical(qapp):
    """...and so does the Lens scene, the path the window paints through."""
    _check_golden(B.LensScene().render)


# ------------------------------------------------------------------ doorway
import scene_doorway as D  # noqa: E402


def _render_row(row, k=1.0, bg=None, hover=None, mirrored=False, zoom=1.0):
    """Render the doorway window; returns (width, height, raw BGRA bytes)."""
    from PySide6.QtGui import QImage, QPainter, QColor
    w, h = round(D.WIN_W * zoom * k), round(D.SH * zoom * k)
    img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(k)
    img.fill(QColor(*bg) if bg else 0)
    p = QPainter(img)
    p.scale(zoom, zoom)
    D.render_doorway(p, row, hover, mirrored)
    p.end()
    return w, h, bytes(img.constBits())[: w * h * 4]


def _px(w, data):
    for i in range(0, len(data), 4):
        n = i // 4
        yield n % w, n // w, data[i + 2], data[i + 1], data[i], data[i + 3]


def _lum(r, g, b):
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _slab_stats(row, k=1.0):
    """(mean, blurred peak) of the slab over the terminal colour. The blur is
    a 9 x 9 box at 1x, standing in for the corner of the eye."""
    w, h, data = _render_row(row, k, bg=(30, 30, 30))
    x0 = math.ceil((D.WIN_W - row.sw) * k)
    lum = [[0.0] * w for _ in range(h)]
    for x, y, r, g, b, a in _px(w, data):
        lum[y][x] = _lum(r, g, b)
    vals = [lum[y][x] for y in range(h) for x in range(x0, w)]
    rad = 4
    peak = 0.0
    for y in range(rad, h - rad, 2):
        for x in range(max(x0, rad), w - rad, 2):
            s = sum(lum[yy][xx] for yy in range(y - rad, y + rad + 1)
                    for xx in range(x - rad, x + rad + 1))
            peak = max(peak, s / (2 * rad + 1) ** 2)
    return sum(vals) / len(vals), peak


@pytest.mark.parametrize("n", [1, 3, 5])
def test_doorway_draws_all_six_states(qapp, n):
    renders = {}
    for st in B.STATES:
        row = D.held_row(st, n)
        want = 1 if st == "resting" else n
        assert len([d for d in row.doors if d.live]) == want, st
        _, _, data = _render_row(row)
        assert any(data[i + 3] for i in range(0, len(data), 4)), st
        renders[st] = data
    assert len(set(renders.values())) == 6                 # every state looks different


@pytest.mark.parametrize("n", [1, 3, 5])
def test_held_asking_is_the_brightest_door_state(qapp, n):
    """SPEC §19.1: held asking has the highest mean and blurred peak, by 60
    levels of blurred peak at least; resting has the lowest mean."""
    stats = {st: _slab_stats(D.held_row(st, n)) for st in B.STATES}
    ask_mean, ask_peak = stats.pop("asking")
    for st, (mean, peak) in stats.items():
        assert ask_mean > mean, st
        assert ask_peak - peak >= 60, (st, ask_peak, peak)
    if n == 1:
        assert min(stats, key=lambda s: stats[s][0]) == "resting"
        assert stats["working"][1] > stats["idle"][1] + 20      # working vs idle: brightness
        assert stats["idle"][0] > stats["resting"][0] * 1.4     # idle vs resting: the wall


def test_idle_resting_and_confused_are_pixel_still(qapp):
    """SPEC §19.2: 0 changed pixels between frames 2 s apart."""
    for st, n in (("idle", 1), ("idle", 3), ("resting", 1), ("confused", 1), ("done", 1)):
        s = D.held_sim(st, n, sim=8.0 if st != "done" else 3.5, quiet_others=True)
        first = _render_row(s.row)
        s.run(2.0)
        assert _render_row(s.row) == first, (st, n)


def _worst_change(a, b):
    return max(abs(_lum(a[i + 2], a[i + 1], a[i]) - _lum(b[i + 2], b[i + 1], b[i]))
               for i in range(0, len(a), 4))


@pytest.mark.parametrize("n", [1, 3, 5])
def test_held_asking_only_the_motes_move(qapp, n):
    """SPEC §19.2: held asking frames 1.3 s apart differ by under 6 levels at
    1x and under 12 at 2x, at every hold time of a sweep (the worst one is
    asserted, not one lucky sample), and something does move (the motes)."""
    import copy
    worst = {1.0: 0.0, 2.0: 0.0}
    s = D.held_sim("asking", n, sim=4.0, quiet_others=True)
    t = 4.0
    for hold in (4.0, 10.0, 22.0, 45.0, 90.0):
        s.run(hold - t)
        t = hold
        later = copy.deepcopy(s)
        later.run(1.3)
        for k in worst:
            change = _worst_change(_render_row(s.row, k)[2], _render_row(later.row, k)[2])
            worst[k] = max(worst[k], change)
    assert 0 < worst[1.0] < 6, worst
    assert 0 < worst[2.0] < 12, worst


def test_held_working_shadows_drift(qapp):
    """A held working door keeps moving (the shadows), on the cached window
    path too: frames 0.5 s apart differ inside dirty_rect and nowhere else."""
    import copy
    s = D.held_sim("working", 1, sim=8.0)
    rect = D.dirty_rect(s.row, s.lens)
    assert rect is not None
    changed_inside = changed_outside = 0
    a = _render_row(copy.deepcopy(s.row))
    for _ in range(6):
        s.run(0.5)
        b = _render_row(s.row)
        w = a[0]
        for i in range(0, len(a[2]), 4):
            if a[2][i:i + 4] != b[2][i:i + 4]:
                x, y = (i // 4) % w + 0.5, (i // 4) // w + 0.5
                if rect.contains(x, y):
                    changed_inside += 1
                else:
                    changed_outside += 1
        a = b
    assert changed_inside > 0 and changed_outside == 0


@pytest.mark.parametrize("mirrored", [False, True])
def test_nothing_is_drawn_outside_the_slab(qapp, mirrored):
    """SPEC §16: over a transparent background, 0 painted pixels outside the
    slab rect, for every state with one and five sessions, and mid-entrance
    at the leaf's overshoot."""
    k = 4.0
    rows = [D.held_row(st, n) for st in B.STATES for n in (1, 5)]
    s = D.Sim(D.demo_fleet("working", 1))
    s.run(1.5)
    s.set(D.demo_fleet("asking", 1))
    s.run(1.6)                                             # around the overshoot
    rows.append(s.row)
    for row in rows:
        w, h, data = _render_row(row, k, mirrored=mirrored)
        edge = (D.WIN_W - row.sw) * k
        for x, y, r, g, b, a in _px(w, data):
            outside = (x + 1 > w - edge) if mirrored else (x < math.floor(edge))
            if outside:
                assert a == 0, (row.sw, x, y, a)


def _amber_px(data, w):
    return sum(1 for x, y, r, g, b, a in _px(w, data) if a and r - b > 30)


def test_no_accent_colour_outside_asking(qapp):
    """Amber appears only while a door is asking: no warm pixel in any other
    state, at 1 to 5 sessions, hovered or not, and none once an asking has
    ended."""
    for n in range(1, 6):
        for st in ("working", "idle", "done", "confused", "resting"):
            row = D.held_row(st, n)
            for hover in (None, "c"):
                w, h, data = _render_row(row, 2.0, hover=hover)
                assert _amber_px(data, w) == 0, (st, n, hover)
    s = D.held_sim("asking", 3)
    s.set(D.demo_fleet("idle", 3))
    s.run(3.0)                                             # warm has faded out through grey
    w, h, data = _render_row(s.row, 2.0)
    assert _amber_px(data, w) == 0
    w, h, data = _render_row(D.held_row("asking", 1), 2.0)
    assert _amber_px(data, w) > 100                        # ...and asking does use it


def test_held_asking_is_not_brown(qapp):
    """SPEC §19.4: the brown test (R - B > 30, luminance < 80) on held
    asking, over the terminal, finds 8 px at most."""
    w, h, data = _render_row(D.held_row("asking", 1), 1.0, bg=(30, 30, 30))
    brown = sum(1 for x, y, r, g, b, a in _px(w, data) if r - b > 30 and _lum(r, g, b) < 80)
    assert brown <= 8


CENTRES = {1: [132], 2: [100, 134], 3: [73, 104, 135], 4: [48.5, 77.5, 106.5, 135.5],
           5: [24, 52, 80, 108, 136]}
COLUMNS = {1: [(104, 160)], 2: [(74, 117), (117, 160)], 3: [(48, 88.5), (88.5, 119.5), (119.5, 160)],
           4: [(24, 63), (63, 92), (92, 121), (121, 160)],
           5: [(0, 38), (38, 66), (66, 94), (94, 122), (122, 160)]}
HINGES = {1: [1], 2: [-1, 1], 3: [-1, 1, 1], 4: [-1, -1, 1, 1], 5: [-1, -1, 1, 1, 1]}


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5])
def test_door_placement_matches_the_spec(qapp, n):
    row = D.held_row("idle", n)
    doors = row.live_doors()
    assert row.sw == D.slab_w(n)
    assert [d.x for d in doors] == pytest.approx(CENTRES[n])
    assert [d.hinge for d in doors] == HINGES[n]
    cols = [(lo, hi) for _, lo, hi in D.columns(row)]
    assert len(cols) == len(COLUMNS[n])
    for got, want in zip(cols, COLUMNS[n]):
        assert got == pytest.approx(want)
    assert all(hi - lo >= 28 for lo, hi in cols)


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5])
def test_door_hit_testing(qapp, n):
    scene = D.DoorwayScene()
    scene.row = D.held_row("idle", n)
    lens = B.Lens("idle", D.demo_fleet("idle", n))
    keys = [d.id for d in scene.row.live_doors()]
    for edge in ("right", "left"):
        scene.edge = edge
        for key, (lo, hi) in zip(keys, COLUMNS[n]):
            for x in (lo + 0.5, (lo + hi) / 2, hi - 0.5):
                wx = x if edge == "right" else D.WIN_W - x
                for y in (1, 50, 103):
                    assert scene.hover_key(wx, y, lens) == key
                    kind, k = scene.press_target(wx, y, lens)
                    assert (kind, k) == (("lens", None) if n == 1 else ("marker", key))
        outside = D.WIN_W - scene.row.sw - 1
        wx = outside if edge == "right" else D.WIN_W - outside
        assert scene.hover_key(wx, 50, lens) is None
        assert scene.press_target(wx, 50, lens) == (None, None)
        assert scene.hover_key(D.WIN_W / 2, -1, lens) is None


def test_clicks_reach_lens_sessions(qapp):
    """A door click goes through Lens.click_session: the only session for one
    door, that door's session for several, and asking is acknowledged."""
    s = D.held_sim("asking", 3)
    scene = D.DoorwayScene()
    scene.row = s.row
    lens = s.lens
    x = s.row.door("c").x
    kind, key = scene.press_target(x, 50, lens)
    rec = lens.click_session(kind, key)
    assert rec["_key"] == "c" and lens.acked.get("c") == rec["ts"]
    one = D.held_sim("working", 1)
    scene.row = one.row
    kind, key = scene.press_target(one.row.door("c").x, 50, one.lens)
    assert one.lens.click_session(kind, key)["_key"] == "c"


def test_resting_and_forced_doors_take_no_click(qapp):
    scene = D.DoorwayScene()
    scene.row = D.held_row("resting", 1)
    lens = B.Lens("resting", [])
    assert [d.rest for d in scene.row.doors] == [True]
    assert scene.press_target(132, 50, lens) == (None, None)
    assert scene.hover_key(132, 50, lens) is None
    s = D.Sim(D.demo_fleet("idle", 3))
    s.set([], forced="done")
    s.run(2.0)
    assert [(d.id, d.state) for d in s.row.doors] == [(D.FORCED, "done")]
    scene.row = s.row
    assert scene.press_target(132, 50, s.lens) == (None, None)


@pytest.mark.parametrize("st", B.STATES)
def test_forced_states_show_one_door(qapp, st):
    """Tour and Force state: one door in the forced state; the live doors leave."""
    s = D.Sim(D.demo_fleet("working", 3))
    s.run(1.0)
    s.set([], forced=st)
    s.run(3.0)
    assert [(d.id, d.state) for d in s.row.doors] == [(D.FORCED, st)]
    if st == "asking":
        assert s.row.door(D.FORCED).theta == pytest.approx(70, abs=0.6)


def test_resting_keeps_one_door_and_the_first_session_takes_it(qapp):
    s = D.Sim(D.demo_fleet("idle", 3))
    s.run(1.0)
    s.set([])
    s.run(3.0)
    assert len(s.row.doors) == 1 and s.row.doors[0].rest
    assert s.row.wl == D.WALL_REST and s.row.sw == D.slab_w(1)
    s.set(D.demo_fleet("working", 1))
    s.run(0.6)
    assert [(d.id, d.rest, d.rise) for d in s.row.doors] == [("c", False, 1.0)]


def test_layout_freezes_under_the_pointer(qapp):
    s = D.Sim(D.demo_fleet("idle", 3))
    s.run(1.0)
    s.row.frozen = True                                    # Sim passes row.frozen on
    s.set(D.demo_fleet("idle", 1))
    s.run(2.0)
    assert s.row.sw == D.slab_w(3)                          # held while the pointer is near
    s.row.frozen = False
    s.run(2.5)
    assert s.row.sw == D.slab_w(1) and len(s.row.doors) == 1


# --------------------------------------------------- the asking entrance (§19.5)
def _entrance(phi=1.2, quiet_reask=False):
    s = D.Sim(D.demo_fleet("working", 1), phi=phi)
    s.run(1.5)
    log = []
    s.set(D.demo_fleet("asking", 1))

    def each(sim):
        log.append((sim.now, sim.row.door("c").theta, len(sim.bells)))
    s.run(4.0, each=each)
    return s, log


@pytest.mark.parametrize("phi", [0.0, 1.2, 2.5, 4.0, 5.5])
def test_no_door_opens_while_arming_and_70_degrees_lands_on_the_bell(qapp, phi):
    s, log = _entrance(phi)
    t0 = log[0][0] - 1 / 60
    arming = [th for t, th, _ in log if t - t0 < 0.99]
    assert max(arming) == 0.0
    ring = next(i for i, (_, _, bells) in enumerate(log) if bells)
    first70 = next(i for i, (_, th, _) in enumerate(log) if th >= 70 - 1e-6)
    assert ring == first70
    assert len(s.bells) == 1
    assert 77 < max(th for _, th, _ in log) < 81                # the one overshoot
    assert log[-1][1] == pytest.approx(70, abs=0.05)
    s.run(2.0)
    assert s.row.door("c").theta == 70.0                         # settled exactly (cacheable)


def test_quiet_reask_never_rings_or_overshoots(qapp):
    s, log = _entrance()
    s.set(D.demo_fleet("idle", 1))
    s.run(3.0)
    s.set(D.demo_fleet("asking", 1))
    peak = [0.0]
    s.run(4.0, each=lambda sim: peak.__setitem__(0, max(peak[0], sim.row.door("c").theta)))
    assert len(s.bells) == 1                                    # only the first entrance
    assert 69 < peak[0] <= 70.5


def test_a_second_asking_door_never_rings(qapp):
    fleet = D.demo_fleet("asking", 3)
    s = D.Sim(D.demo_fleet("working", 3))
    s.run(1.5)
    s.set(fleet)
    s.run(4.0)
    assert len(s.bells) == 1
    second = [dict(r) for r in fleet]
    second[0]["effective_state"], second[0]["ts"] = "asking", 9.0  # "b" asks too
    s.set(second)
    s.run(3.0)
    assert len(s.bells) == 1
    assert s.row.door("b").theta == pytest.approx(70, abs=0.1)
    assert s.row.door("c").theta == pytest.approx(70, abs=0.1)


def test_doorway_frame_rates(qapp):
    scene = D.DoorwayScene()
    for st, n, fps in (("idle", 1, 0), ("resting", 1, 0), ("working", 1, 30), ("asking", 1, 30)):
        s = D.held_sim(st, n, sim=8.0)
        scene.row = s.row
        got, rect = scene.frame(s.lens, False)
        assert got == fps, st
        if fps == 30:
            assert rect is not None and rect.width() < D.WIN_W
    assert scene.frame(s.lens, True)[0] == 60


@pytest.mark.parametrize("zoom", [1.0, 1.5, 2.0])
def test_doorway_draws_at_every_size(qapp, zoom):
    """The Size zoom scales the drawing: a zoomed render equals the 1x render
    at that many device pixels."""
    row = D.held_row("asking", 3)
    assert _render_row(row, 1.0, zoom=zoom) == _render_row(row, zoom)
    scene = D.DoorwayScene()
    scene.row = row
    r = scene.mask(zoom).boundingRect()
    assert (r.width(), r.height()) == (math.ceil(row.sw * zoom), round(D.SH * zoom))


def test_doorway_positions_dock_to_an_edge(qapp):
    from PySide6.QtCore import QRect
    scene = D.DoorwayScene()
    g = QRect(0, 25, 1512, 957)
    w, h = 160, 104
    assert scene.default_position(g, w, h) == (1512 - 160, 25 + 957 - 86 - 104)
    assert scene.drop(300, 400, g, 1, w, h) == (0, 400) and scene.edge == "left"
    assert scene.mask_rect().x() == 0
    assert scene.position_record(0, 400) == {"doorway": {"edge": "left", "x": 0, "y": 400}}
    assert scene.drop(1300, 2000, g, 1, w, h) == (1352, 25 + 957 - 104)
    fresh = D.DoorwayScene()
    assert fresh.restore_position({"x": 5, "y": 6, "v": 2, "doorway": {"edge": "left", "y": 300}},
                                  g, w, h) == (0, 300)
    assert fresh.mirrored
    off_screen = {"doorway": {"edge": "right", "x": -99999, "y": 300}}   # that screen is gone
    assert fresh.restore_position(off_screen, g, w, h) == (1352, 300)
    assert fresh.resized((1352, 500), 1.0, 2.0, (160, 104), (320, 208)) == (1352, 396)


def test_doors_follow_the_lens_markers_with_many_sessions(qapp):
    """With six or more sessions the doors are exactly the lens's markers,
    also right after a scene switch, so every door click finds its session."""
    fleet = [{"_key": k, "project": k, "effective_state": "idle", "ts": float(i)}
             for i, k in enumerate("abcdefg")]
    s = D.Sim(fleet[:2])
    s.run(1.0)
    s.set(fleet)
    s.run(3.0)
    lens = s.lens
    marks = sorted(k for k, m in lens.row.marks.items() if m.live)
    fresh = D.DoorwayScene()                               # a scene switch: a new DoorRow
    fresh.sync(lens, None, snap=True)
    for row in (s.row, fresh.row):
        doors = [d.id for d in row.live_doors()]
        assert sorted(doors) == marks and len(doors) == 5
        scene = D.DoorwayScene()
        scene.row = row
        for d in row.live_doors():
            kind, key = scene.press_target(d.x, 50, lens)
            rec = lens.click_session(kind, key)
            assert rec is not None and rec["_key"] == d.id


def test_slab_width_never_overshoots_the_window(qapp):
    seen = []
    s = D.Sim(D.demo_fleet("idle", 4))
    s.run(1.0)
    s.set(D.demo_fleet("idle", 5))
    s.run(2.0, each=lambda sim: seen.append(sim.row.sw))
    assert max(seen) <= D.WIN_W and seen[-1] == D.WIN_W
    scene = D.DoorwayScene()
    scene.row = s.row
    assert scene.mask_rect().x() >= 0


def test_layer_cache_stays_small(qapp):
    """One layer per door and one for the wall, at most CACHE_MAX in all,
    however many states pass."""
    import random
    rnd = random.Random(3)
    for _ in range(40):
        row = D.held_row(rnd.choice(B.STATES), rnd.randint(1, 5), sim=3.0)
        _render_row(row, rnd.choice((1.0, 2.0)), hover=rnd.choice((None, "c")))
        assert len(D._cache) <= D.CACHE_MAX


@pytest.mark.parametrize("st", ["idle", "done", "asking", "confused"])
def test_cached_mirrored_doors_match_live_drawing(qapp, st, monkeypatch):
    """Docked left, a cached (settled) door looks like the same door drawn
    live, so nothing steps when a door settles."""
    row = D.held_row(st, 3, sim=6.0)
    for k in (1.0, 2.0):
        cached = _render_row(row, k, mirrored=True)[2]
        with monkeypatch.context() as m:
            m.setattr(D, "_on_grid", lambda p, k: False)
            live = _render_row(row, k, mirrored=True)[2]
        assert max(abs(x - y) for x, y in zip(cached, live)) <= 2, (st, k)


def test_a_broken_scene_falls_back_to_the_lens(qapp, monkeypatch):
    monkeypatch.setitem(B.SCENES, "broken", ("Broken", "no_such_scene_module:Nope"))
    assert isinstance(B.make_scene("broken"), B.LensScene)
    for bad in (["doorway"], {}, None, 3):
        assert B.scene_from_prefs({"scene": bad}) == "lens"


# ------------------------------------------------------------------- widget
def test_scene_choice_persists(qapp, tmp_path, monkeypatch):
    """The Scene menu switches live (a short fade) and prefs.json remembers
    it; a new window starts in the remembered scene. Size works in both."""
    monkeypatch.setattr(B, "HOME", tmp_path)
    monkeypatch.setattr(B, "PREFS_JSON", tmp_path / "prefs.json")
    monkeypatch.setattr(B, "WINDOW_JSON", tmp_path / "window.json")
    monkeypatch.setattr(B, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(B, "ensure_sounds", lambda: {})
    assert B.scene_from_prefs({}) == "lens"
    assert B.scene_from_prefs({"scene": "nonsense"}) == "lens"
    w = B.Beacon()
    try:
        assert w.scene_name == "lens" and (w.width(), w.height()) == (150, 150)
        w.set_scene("doorway")
        for _ in range(40):                                # fade out, swap, fade in
            w._step_fade(1 / 60)
        assert w.scene_name == "doorway" and w._fade == 1.0
        assert (w.width(), w.height()) == (160, 104)
        assert json.loads((tmp_path / "prefs.json").read_text())["scene"] == "doorway"
        w.set_size("large")
        assert (w.width(), w.height()) == (320, 208)
        w.force("asking")
        assert [d.id for d in w.scene.row.doors] == [D.FORCED]
        w.set_live()
        w._save_position()
        saved = json.loads((tmp_path / "window.json").read_text())
        assert "doorway" in saved
    finally:
        w.close()
        w.label.close()
    w2 = B.Beacon()
    try:
        assert w2.scene_name == "doorway" and (w2.width(), w2.height()) == (320, 208)
        w2._swap_scene("lens")
        assert (w2.width(), w2.height()) == (300, 300)
        w2._save_position()
        saved = json.loads((tmp_path / "window.json").read_text())
        assert {"x", "y", "v", "doorway"} <= set(saved)          # both scenes' keys kept
    finally:
        w2.close()
        w2.label.close()


def test_doorway_tools_run(qapp):
    """The doorway shots tool imports and its asking sequence rings once."""
    import importlib.util
    sys.path.insert(0, str(ROOT / "tools"))
    spec = importlib.util.spec_from_file_location("render_doorway_shots",
                                                  ROOT / "tools" / "render_doorway_shots.py")
    rd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rd)
    frames, bell = rd.sequence(times=(0.5, 2.0, 4.0))
    assert [round(t, 1) for t, *_ in frames] == [0.5, 2.0, 4.0]
    assert frames[0][1] == 0.0 and frames[-1][1] == 70.0
    assert 1.0 < bell < 2.5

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


def _check_golden(render):
    want = json.loads(lens_cases.GOLDEN.read_text())
    got = dict(lens_cases.cases(render))
    assert set(got) == set(want)
    assert [k for k in got if got[k] != want[k]] == []


def test_lens_render_scene_is_pixel_identical(qapp):
    """render_scene draws exactly what it drew before scenes existed."""
    _check_golden(B.render_scene)


def test_lens_scene_is_pixel_identical(qapp):
    """...and so does the Lens scene, the path the window paints through."""
    _check_golden(B.LensScene().render)

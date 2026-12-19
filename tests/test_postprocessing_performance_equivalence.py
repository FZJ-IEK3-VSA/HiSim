"""Equivalence and guard tests for the Sankey figure performance helpers.

Covers ``TextMeasure.right_edge_pt`` / ``TextMeasure.line_width_pt`` against ``Path.get_extents().x1`` (including
fallback paths for cubic/STOP/codeless encodings) and ``GridSearch.astar`` path optimality, heading bend costs,
bounds validation, and termination guards.
"""

from __future__ import annotations

from typing import List, Tuple

import numpy as np
import pytest
from matplotlib.font_manager import FontProperties
from matplotlib.path import Path
from matplotlib.textpath import TextPath

from hisim.postprocessing.energy_balance.figure.connectors import GridSearch, Router
from hisim.postprocessing.energy_balance.figure.labels import TextMeasure
from hisim.postprocessing.energy_balance.figure.parameters import LayoutConstants

pytestmark = pytest.mark.base


def test_right_edge_pt_and_line_width_pt_match_path_extents() -> None:
    """The fast right edge matches ``Path.get_extents().x1`` across representative DejaVu labels and line_width_pt."""
    measure = TextMeasure(LayoutConstants())
    samples = ("PV", "14,644 kWh", "SPF 3.87 · ambient 81 %", "heat to the rooms 1 kWh/(m²·a)", "m²·a †")
    for bold in (False, True):
        prop = FontProperties(family=TextMeasure.FONT_FAMILY, weight="bold" if bold else "normal")
        for size in (9.0, 11.0):
            for text in samples:
                path = TextPath((0, 0), text, size=size, prop=prop)
                expected = float(path.get_extents().x1)
                assert TextMeasure.right_edge_pt(path) == pytest.approx(expected, rel=0.0, abs=1e-12)
                assert measure.line_width_pt(text, size, bold) == pytest.approx(expected, rel=0.0, abs=1e-12)
    assert measure.line_width_pt("   ", 10.0, False) == 0.0


def test_right_edge_pt_falls_back_cleanly_for_non_quadratic_paths() -> None:
    """Paths with cubic segments, STOP codes, or no codes fall back to ``Path.get_extents().x1``."""
    cubic = Path(
        [(0.0, 0.0), (5.0, 2.0), (5.0, -2.0), (1.0, 0.0)],
        [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4],
    )
    assert TextMeasure.right_edge_pt(cubic) == pytest.approx(float(cubic.get_extents().x1), rel=0.0, abs=1e-12)

    with_stop = Path(
        [(0.0, 0.0), (2.0, 0.0), (99.0, 0.0)],
        [Path.MOVETO, Path.LINETO, Path.STOP],
    )
    assert TextMeasure.right_edge_pt(with_stop) == pytest.approx(float(with_stop.get_extents().x1), rel=0.0, abs=1e-12)

    codeless = Path([(0.0, 0.0), (3.5, 1.0), (2.0, 2.0)])
    assert TextMeasure.right_edge_pt(codeless) == pytest.approx(float(codeless.get_extents().x1), rel=0.0, abs=1e-12)

    separated_curve3 = Path(
        [(0.0, 0.0), (4.0, 1.0), (2.0, 0.0), (3.0, 1.0)],
        [Path.MOVETO, Path.CURVE3, Path.LINETO, Path.CURVE3],
    )
    assert TextMeasure.right_edge_pt(separated_curve3) == pytest.approx(
        float(separated_curve3.get_extents().x1), rel=0.0, abs=1e-12
    )


@pytest.mark.parametrize(
    "headings, expected",
    [
        ((0, 0), [(1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (5, 2), (5, 3), (5, 4), (5, 5), (5, 5)]),
        ((1, 1), [(1, 1), (1, 2), (1, 3), (1, 4), (2, 4), (3, 4), (4, 4), (5, 4), (5, 5)]),
        ((0, 2), [(1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (5, 2), (5, 3), (5, 4), (5, 5), (5, 5)]),
    ],
    ids=["east-to-east", "north-to-north", "east-to-west-reversal"],
)
def test_astar_keeps_optimal_path_and_heading_bends(
    headings: Tuple[int, int], expected: List[Tuple[int, int]]
) -> None:
    """The flattened heading-aware search preserves paths, tie-breaking, and goal-heading bend transitions."""
    blocked = np.zeros((7, 7), dtype=bool)
    blocked[2:5, 3] = True
    assert GridSearch.astar(blocked, (1, 1), (5, 5), headings, 3.0) == expected


def test_astar_guards_bounds_headings_unreachable_and_expansion_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """``GridSearch.astar`` rejects invalid headings, returns None out-of-bounds or blocked, and caps expansions."""
    blocked = np.zeros((5, 5), dtype=bool)
    assert GridSearch.astar(blocked, (-1, 0), (4, 4), (0, 0), 2.0) is None
    assert GridSearch.astar(blocked, (0, 0), (5, 4), (0, 0), 2.0) is None
    with pytest.raises(ValueError, match="compass indices"):
        GridSearch.astar(blocked, (0, 0), (4, 4), (0, 4), 2.0)

    walled = np.zeros((5, 5), dtype=bool)
    walled[:, 2] = True
    assert GridSearch.astar(walled, (0, 0), (4, 4), (0, 0), 2.0) is None

    monkeypatch.setattr(Router, "MAX_EXPANSIONS", 3)
    assert GridSearch.astar(blocked, (0, 0), (4, 4), (0, 0), 2.0) is None
    assert GridSearch.astar(blocked, (2, 2), (2, 2), (0, 0), 2.0) == [(2, 2)]
    assert GridSearch.astar(blocked, (2, 2), (2, 2), (0, 1), 2.0) == [(2, 2), (2, 2)]

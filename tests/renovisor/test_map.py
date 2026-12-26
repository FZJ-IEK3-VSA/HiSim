"""Unit tests for the RenoVisor translation-map formatting helpers.

The tests that render and check the full translation map against the session's probe run live in
``tests/renovisor/test_renovisor_probes.py`` (via ``probe_map_and_verify_cases.py``) so Pants
builds the session-scoped ``probe_build`` fixture once instead of once per test module.
"""

import pytest

from hisim.renovisor.map import TranslationMap


class TestTranslationMapBounds:
    """Formatting of inclusive schema bounds shown in the translation map."""

    @pytest.mark.base
    @pytest.mark.parametrize(
        "entry, shown",
        [
            ({"minimum": 1, "maximum": 12}, "1 &ndash; 12"),
            ({"minimum": 0}, "&ge; 0"),
            ({"maximum": 10}, "&le; 10"),
            ({}, ""),
        ],
    )
    def test_a_range_open_at_one_end_is_shown_as_such(self, entry: dict, shown: str) -> None:
        """A field publishes only the schema's inclusive bounds, so either end can be missing."""
        assert TranslationMap._bounds(entry) == shown  # pylint: disable=protected-access

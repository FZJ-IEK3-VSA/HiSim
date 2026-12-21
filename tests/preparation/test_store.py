"""Tests for the store of prepared series (hisim/preparation/store.py)."""

import pytest

from hisim.preparation.step import PreparedKind, PreparedResult
from hisim.preparation.store import PreparedSeriesStore, SeriesNotPreparedError

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@pytest.mark.base
def test_a_configuration_reads_its_results_in_the_order_of_its_requests_and_shares_equal_ones() -> None:
    """Catches the results of a configuration reordered, or a shared result filed twice."""
    store = PreparedSeriesStore()
    store.file("a", 1, "request a")
    store.file("b", 2, "request b")
    store.assign("First", PreparedKind.LPG_HOUSEHOLD_RESULT, ("b", "a"))
    store.assign("Second", PreparedKind.LPG_HOUSEHOLD_RESULT, ("a",))
    assert store.results_for("First", PreparedKind.LPG_HOUSEHOLD_RESULT) == (2, 1)
    assert store.prepared_results_for("First", PreparedKind.LPG_HOUSEHOLD_RESULT) == (PreparedResult("b", 2), PreparedResult("a", 1))
    assert store.result_for("Second", PreparedKind.LPG_HOUSEHOLD_RESULT) == 1
    assert store.holds("a") and not store.holds("c")
    assert store.is_prepared("First", PreparedKind.LPG_HOUSEHOLD_RESULT) and not store.is_prepared("First", PreparedKind.HOUSEHOLD_RUN_SERIES)


@pytest.mark.base
def test_a_missing_result_names_the_component_and_the_kind() -> None:
    """Catches a lookup that falls back to computing, or an error that does not say who lacks what."""
    with pytest.raises(SeriesNotPreparedError, match="Occupancy has no prepared LPG_HOUSEHOLD_RESULT"):
        PreparedSeriesStore().result_for("Occupancy", PreparedKind.LPG_HOUSEHOLD_RESULT)


@pytest.mark.base
def test_assign_refuses_an_unfiled_key_and_result_for_refuses_several_results() -> None:
    """Catches a configuration pointed at a result that does not exist, or one result of several handed out as the only one."""
    store = PreparedSeriesStore()
    with pytest.raises(KeyError, match="hold no result"):
        store.assign("Occupancy", PreparedKind.LPG_HOUSEHOLD_RESULT, ("missing",))
    store.file("a", 1, "request a")
    store.file("b", 2, "request b")
    store.assign("Occupancy", PreparedKind.LPG_HOUSEHOLD_RESULT, ("a", "b"))
    with pytest.raises(ValueError, match="2 prepared LPG_HOUSEHOLD_RESULT results, not one"):
        store.result_for("Occupancy", PreparedKind.LPG_HOUSEHOLD_RESULT)


@pytest.mark.base
def test_the_store_keeps_the_request_each_result_answers() -> None:
    """Catches the manifest losing which request a filed result answers, or a request handed out for an unfiled key."""
    store = PreparedSeriesStore()
    store.file("a", 1, "request a")
    assert store.request_of("a") == "request a"
    with pytest.raises(KeyError):
        store.request_of("b")

"""Rust checks a run's results as Python's ``judge_the_results`` does: every column finite, a row for every step, every
component's and link's energy balance closed, every meter publishing what its ports moved; and it refuses a run whose
results break a rule as Python refuses it (bead 4fhq.37.10).

``hisim_rust_engine.results_check_of_record(record_text, parameters_text, path_roots_json, cache_directories,
inputs_directory, columns)`` plans and runs a realized record as ``all_kpis_of_record`` does and judges the run's results
with the rules after the run; given ``columns`` (a results table as one column-major float64 block, the columns in the
outputs' order, any number of rows), it judges that table instead of the run's own. It must answer ``{"report",
"port_energies", "failure"}``: the energy balance as ``balance_report.json`` holds it and the port energies the cost
engine reads, or, for results the rules refuse, both null and the refusal as ``"<class>: <message>"``
(:mod:`tests.rust_references.results_check`). Each is compared as :func:`tests.rust_twins.test_all_kpis.assert_same_all_kpis`
compares: everything but the numbers exactly, every number within the golden tolerance.

The run is the heat-pump household at 900 s with the goldens' options: its week with the results unchanged and with
each perturbation of :func:`tests.rust_references.results_check.perturbations` (a NaN, a port scaled, a port linked
to another component scaled, a meter's import scaled, a row missing), and its full year unchanged. An unchanged case
judges Rust's own run; a perturbed one judges Python's table with the perturbation applied, so a refusal that names the
worst of several equal steps names the same one. The module is skipped when the engine lacks the function, unless
``HISIM_RESULTS_CHECK_REQUIRED`` is set.
"""

import functools
import importlib
import json
import os
from typing import Any, Dict, List, Tuple

import pytest

from tests.rust_references import results_check
from tests.rust_references.realized_record import path_roots
from tests.rust_twins.test_all_kpis import assert_same_all_kpis
from tests.test_rust_pure_run import RUN_SETUP, parameters_of, realized_side

pytestmark = pytest.mark.system_setups

ENGINE_MODULE = "hisim_rust_engine"
REQUIRED_VARIABLE = "HISIM_RESULTS_CHECK_REQUIRED"
#: The perturbations by their label, in the order :func:`results_check.perturbations` chooses them.
PERTURBATIONS = ("unchanged", "a NaN", "a port scaled", "a linked port scaled", "a meter's import scaled", "a row missing")
CASES: List[Tuple[str, str]] = [("one_week", label) for label in PERTURBATIONS] + [("full_year", "unchanged")]


def rust_check() -> Any:
    """The engine's function; the case is skipped when it does not exist, unless required."""
    try:
        function = getattr(importlib.import_module(ENGINE_MODULE), "results_check_of_record", None)
    except ImportError:
        function = None
    if function is None:
        if os.environ.get(REQUIRED_VARIABLE):
            pytest.fail(f"{ENGINE_MODULE}.results_check_of_record does not exist")
        pytest.skip(f"{ENGINE_MODULE}.results_check_of_record does not exist")
    return function


@functools.lru_cache(maxsize=None)
def python_run(window: str) -> results_check.CapturedRun:
    """The household's Python run of the window, as the rules after the run judged it."""
    return results_check.capture(RUN_SETUP, parameters_of(window))


def as_text(value: Any) -> str:
    """A JSON value as the text the comparison reads, one item per line."""
    return json.dumps(value, indent=1)


@pytest.mark.parametrize("window,label", CASES)
def test_rust_judges_the_household_s_results_as_python_does(window: str, label: str) -> None:
    """The balance report and the port energies, or the refusal, equal Python's for the same results."""
    function = rust_check()
    run = python_run(window)
    perturbation = dict(results_check.perturbations(run))[label]
    expected = results_check.judged(run, perturbation)
    columns = None if perturbation["kind"] == "none" else results_check.table_bytes(results_check.perturbed(run, perturbation))
    record_text, parameters_text, cache_directories, inputs_directory = realized_side(RUN_SETUP, window)
    got: Dict[str, Any] = json.loads(function(record_text, parameters_text, json.dumps(path_roots()), cache_directories, inputs_directory, columns))
    place = f"{RUN_SETUP} ({window}, {label})"
    if expected["failure"] is None:
        assert got["failure"] is None, f"{place}: Rust refused results Python accepts: {got['failure']}"
        assert_same_all_kpis(as_text(got["report"]), as_text(expected["report"]), f"{place}, the balance report")
        assert_same_all_kpis(as_text(got["port_energies"]), as_text(expected["port_energies"]), f"{place}, the port energies")
    else:
        assert got["failure"] is not None, f"{place}: Rust accepted results Python refuses: {expected['failure']}"
        assert got["report"] is None and got["port_energies"] is None, f"{place}: a refusal answers no report"
        assert_same_all_kpis(got["failure"], expected["failure"], f"{place}, the refusal")

"""Unit tests for PR vs nightly tiering of assembly monotone sweeps."""

from collections import Counter

from tests.assemblies.helpers import Mocks
from tests.assemblies.library_contracts import REAL_LIBRARY, ContractLibrary


def test_each_monotone_declaration_runs_exactly_once_in_pr_tier() -> None:
    """Catches corner-sample monotone sweeps leaking back into the PR ``assemblies`` tier, and a declaration no PR checks.

    Each ``(assembly, parameter, kpi)`` monotone declaration must put exactly one test in ``assemblies`` (PR tier) and
    place all remaining corner and hypercube sweeps in ``nightly``. The test of the PR tier sweeps from the first
    deterministic base, and from the others only while none has tested the declaration.
    """
    for library_dir in (Mocks.LIBRARY, REAL_LIBRARY):
        library = ContractLibrary(library_dir, size=1, seed=1)
        pr_counts: Counter = Counter()
        declared = set()
        nightly_count = 0
        for param in library.sweeps:
            sweep = param.values[0]
            mark_names = {mark.name for mark in param.marks}
            assert len(mark_names & {"assemblies", "nightly"}) == 1
            key = (sweep.assembly, sweep.declaration.parameter, sweep.declaration.kpi)
            declared.add(key)
            if "assemblies" in mark_names:
                pr_counts[key] += 1
            else:
                nightly_count += 1
        assert declared, f"expected at least one monotone declaration in {library_dir}"
        assert declared == set(pr_counts), f"monotone declarations without a PR sweep: {declared - set(pr_counts)}"
        assert all(count == 1 for count in pr_counts.values()), f"duplicate PR monotone sweeps: {pr_counts}"
        assert nightly_count > 0, f"expected corner/hypercube monotone sweeps in nightly tier for {library_dir}"

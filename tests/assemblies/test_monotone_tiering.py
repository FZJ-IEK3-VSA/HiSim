"""Unit tests for PR vs nightly tiering of assembly monotone sweeps."""

from collections import Counter

from tests.assemblies.helpers import Mocks
from tests.assemblies.test_library_contracts import ContractLibrary, REAL_LIBRARY


def test_each_monotone_declaration_runs_at_most_once_in_pr_tier() -> None:
    """Catches corner-sample monotone sweeps leaking back into the PR ``assemblies`` tier.

    Each ``(assembly, parameter, kpi)`` monotone declaration must put at most one applicable
    deterministic sweep in ``assemblies`` (PR tier) and place all remaining corner and hypercube
    sweeps in ``nightly``.
    """
    for library_dir in (Mocks.LIBRARY, REAL_LIBRARY):
        library = ContractLibrary(library_dir, size=1, seed=1)
        pr_counts: Counter = Counter()
        nightly_count = 0
        for param in library.sweeps:
            sweep = param.values[0]
            mark_names = {mark.name for mark in param.marks}
            assert len(mark_names & {"assemblies", "nightly"}) == 1
            if "assemblies" in mark_names:
                key = (sweep.assembly, sweep.declaration.parameter, sweep.declaration.kpi)
                pr_counts[key] += 1
            else:
                nightly_count += 1
        assert pr_counts, f"expected at least one PR monotone sweep in {library_dir}"
        assert all(count == 1 for count in pr_counts.values()), f"duplicate PR monotone sweeps: {pr_counts}"
        assert nightly_count > 0, f"expected corner/hypercube monotone sweeps in nightly tier for {library_dir}"

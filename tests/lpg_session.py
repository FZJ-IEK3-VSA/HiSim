"""Where a test session gets its LoadProfileGenerator households, and what it may not do (owner decision D21).

The rules of ``roadmap/preparation_phase_spec.md`` §4.7, "Tests":

- Every run of the session that names no source gets its households from the backend's pylpg service. A household in the
  inputs cache is read from there, whoever computed it, so most tests ask nobody.
- One test computes one household on this machine, the one marked ``local_lpg``. In any other test a local computation is
  refused with :class:`LocalComputationRefusedError`, so it cannot happen unnoticed.
- Without a key, a test whose household is not cached is skipped, and the reason says how to get it. In CI, where the key
  is a repository secret, ``--lpg-key-required`` turns that into a failure; only a pull request from a fork or from
  Dependabot, which GitHub gives no secrets, runs without the option.
- ``--lpg-counts-out DIR`` writes one line per household that was computed for a test, with the test's name. The job
  ``lpg-profile-cap`` adds them up (``scripts/ci_lpg_profile_cap.py``).

``tests/conftest.py`` registers :class:`LpgSession`. A child process of a test does not see it: it computes locally if its
household is not cached, and the cap job finds that in the child's own count.
"""

import json
import os
import urllib.parse
from pathlib import Path
from typing import Any, ClassVar, Generator, List, Optional, Sequence

import pytest

from hisim.loadtypes import LpgSourceKind
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.service import LpgServiceClient, PylpgServiceSource, ServiceJob
from hisim.lpg.sources import LocalPylpgSource
from hisim.simulationparameters import SimulationParameters


class LocalComputationRefusedError(RuntimeError):
    """A test that is not the local smoke test wanted to compute a household on this machine."""


class LpgSession:
    """The pytest hooks of the rules above, for one test process."""

    #: The name ``tests/conftest.py`` registers the plugin under.
    PLUGIN_NAME: ClassVar[str] = "hisim_lpg_session"
    #: The marker of the one test that computes a household locally.
    LOCAL_MARKER: ClassVar[str] = "local_lpg"
    #: What a run outside a test session does: the default :class:`SimulationParameters` ships with.
    SHIPPED_DEFAULT_SOURCE: ClassVar[LpgSourceKind] = SimulationParameters.DEFAULT_LPG_SOURCE

    def __init__(self, config: pytest.Config) -> None:
        """Read the options; :meth:`install` puts the rules in force.

        Args:
            config: the session's configuration.
        """
        self.key_required: bool = config.getoption("--lpg-key-required")
        counts_out: Optional[str] = config.getoption("--lpg-counts-out")
        self.counts_out: Optional[Path] = Path(counts_out).resolve() if counts_out else None
        self.current_test: Optional[pytest.Item] = None
        self.deselected: List[pytest.Item] = []
        #: The lines of the running test, written when it ends: during a calculation HiSim's write guard refuses the file.
        self.uncounted: List[str] = []

    @staticmethod
    def add_options(parser: pytest.Parser) -> None:
        """Declare the two options."""
        group = parser.getgroup("lpg", "LoadProfileGenerator households (roadmap/preparation_phase_spec.md §4.7)")
        group.addoption(
            "--lpg-key-required",
            action="store_true",
            help=f"fail, instead of skipping, a test that needs the pylpg service while {LpgServiceClient.KEY_ENVIRONMENT_VARIABLE} is unset",
        )
        group.addoption(
            "--lpg-counts-out", metavar="DIR", default=None, help="write the households computed for this session's tests to DIR, one JSON line each"
        )

    def install(self, patcher: pytest.MonkeyPatch) -> None:
        """Put the rules in force for as long as the patcher is not undone.

        A test that replaces the same functions by a stand-in does so on top of these, and is not affected.

        Args:
            patcher: undone by the caller at the end of the session.
        """
        patcher.setattr(SimulationParameters, "DEFAULT_LPG_SOURCE", LpgSourceKind.PYLPG_SERVICE)
        compute_locally = LocalPylpgSource.result_folder_of
        submit = PylpgServiceSource.submitted
        read_key = LpgServiceClient.key

        def result_folder_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> str:
            """Compute a household locally in the smoke test, and refuse it anywhere else."""
            if self.current_test is None or self.current_test.get_closest_marker(self.LOCAL_MARKER) is None:
                raise LocalComputationRefusedError(
                    f"{self.test_name()} would compute {calcspec.household.name} (seed {calcspec.random_seed}) with the local "
                    f"LoadProfileGenerator, which only the test marked {self.LOCAL_MARKER} may (D21). Leave lpg_source out of the "
                    "test's parameters, so that the household comes from the inputs cache or the pylpg service."
                )
            folder = compute_locally(source, calculation_index, calcspec, cache_directory)
            self.count(calcspec, LocalPylpgSource.NAME)
            return folder

        def submitted(source: PylpgServiceSource, version: str, calcspec: LpgCalcSpec, end: float) -> ServiceJob:
            """Submit a household, and count it if the real service has to compute it; a stand-in's do not count."""
            job = submit(source, version, calcspec, end)
            if calcspec in source.newly_computed and source.client.host == self.service_host():
                self.count(calcspec, PylpgServiceSource.NAME)
            return job

        def key(client: LpgServiceClient) -> str:
            """Return the key; without one, skip the test that needs the real service, unless a key is required."""
            if client.host == self.service_host() and not self.key_required and not os.environ.get(client.KEY_ENVIRONMENT_VARIABLE):
                pytest.skip(
                    f"needs a LoadProfileGenerator household that is not in the inputs cache, and {client.KEY_ENVIRONMENT_VARIABLE} is not set. "
                    "Set it, or compute the household once with 'hisim energy-system run' (system_docs/testing.md)."
                )
            return read_key(client)

        patcher.setattr(LocalPylpgSource, "result_folder_of", result_folder_of)
        patcher.setattr(PylpgServiceSource, "submitted", submitted)
        patcher.setattr(LpgServiceClient, "key", key)

    @staticmethod
    def service_host() -> str:
        """Return the host of the real service."""
        return urllib.parse.urlsplit(SimulationParameters.DEFAULT_LPG_SERVICE_ADDRESS).netloc

    def test_name(self) -> str:
        """Return the node id of the running test."""
        return self.current_test.nodeid if self.current_test is not None else "code outside a test"

    def count(self, calcspec: LpgCalcSpec, source: str) -> None:
        """Note that a household was computed for the running test; :meth:`write_counts` writes the line.

        Args:
            calcspec: the household.
            source: the source's name.
        """
        self.uncounted.append(json.dumps({"calcspec": json.loads(calcspec.canonical_json()), "source": source, "test": self.test_name()}))

    def write_counts(self) -> None:
        """Append the noted lines to ``<DIR>/<process id>.jsonl``, if the session has the option, and forget them."""
        if self.counts_out is not None and self.uncounted:
            self.counts_out.mkdir(parents=True, exist_ok=True)
            with open(self.counts_out / f"{os.getpid()}.jsonl", "a", encoding="utf-8") as file:
                file.write("".join(f"{line}\n" for line in self.uncounted))
        self.uncounted.clear()

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, Any, None]:
        """Remember the running test, whose fixtures of every scope run inside this hook, and write its counts at its end."""
        self.current_test = item
        yield
        self.current_test = None
        self.write_counts()

    def pytest_deselected(self, items: Sequence[pytest.Item]) -> None:
        """Remember the tests a run dropped, so that :meth:`pytest_collection_finish` sees all."""
        self.deselected.extend(items)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        """Refuse a second test that may compute a household locally.

        Raises:
            pytest.UsageError: naming the tests, if more than one carries the marker.
        """
        self.check_one_local_test([*session.items, *self.deselected])

    @classmethod
    def check_one_local_test(cls, tests: Sequence[Any]) -> None:
        """Refuse a collection with more than one test that carries :attr:`LOCAL_MARKER`.

        Raises:
            pytest.UsageError: naming the tests.
        """
        local = [test.nodeid for test in tests if test.get_closest_marker(cls.LOCAL_MARKER) is not None]
        if len(local) > 1:
            raise pytest.UsageError(
                f"{len(local)} tests carry the marker {cls.LOCAL_MARKER}, but exactly one test computes a household locally (D21, "
                f"roadmap/preparation_phase_spec.md); the others take theirs from the pylpg service: {', '.join(local)}"
            )

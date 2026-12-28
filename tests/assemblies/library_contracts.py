"""Shared machinery for the assembly library test contracts (``assemblies_spec.md`` §9.4, D24).

Each assembly of the mock and real libraries has its own ``test_library_contract_<family>_<name>.py``
module so test runners that parallelize per file (such as Pants and pytest-xdist) can spread the
contract suite across workers without serializing the whole library into one file.
``test_library_contracts.py`` handles ``--assembly-library DIR`` custom libraries and acts as a
catch-all for any assembly not yet given a dedicated contract module.
"""

from __future__ import annotations

import functools
import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import pytest

from hisim.energy_system.assemblies.model import BoundsDeclaration, ExpectDeclaration, MonotoneDeclaration
from hisim.energy_system.assemblies.parameters import select
from hisim.energy_system.assemblies.resolver import AssemblyResolver, ResolvedAssembly
from hisim.energy_system.rules.assemblies import LibraryChecker
from tests.assemblies import checks
from tests.assemblies.helpers import Mocks
from tests.assemblies.isolation import IsolationRun, run_isolation
from tests.assemblies.partners import TestPartnerRegistry
from tests.assemblies.samples import ParameterSpace, Sample, deterministic_samples, hypercube_samples, sweeps

#: The real library of the repository, whose test contracts run beside the mock library's.
REAL_LIBRARY = Path(__file__).resolve().parents[2] / "energy_systems" / "assemblies"

#: Filename prefix of the per-assembly contract modules under ``tests/assemblies/``.
CONTRACT_MODULE_PREFIX = "test_library_contract_"


@dataclass(frozen=True)
class Case:
    """One sample of one assembly of one library, and its place in the order the run cache needs."""

    library: str
    assembly: str
    sample: Sample
    members: Tuple[str, ...]
    order: int

    @property
    def label(self) -> str:
        """How a failure names the sample: ``pv/array sample s003``."""
        return f"{self.assembly} sample {self.sample.sample_id}"

    def param(self, *values: Any, name: str = "") -> Any:
        """The case as a pytest parameter, marked by its tier and grouped by its sample under xdist."""
        tier = pytest.mark.nightly if self.sample.nightly else pytest.mark.assemblies
        group = pytest.mark.xdist_group(f"{self.assembly}:{self.sample.sample_id}")
        identifier = f"{self.assembly}:{self.sample.sample_id}" + (f":{name}" if name else "")
        return pytest.param(self, *values, id=identifier, marks=[tier, group])


@dataclass(frozen=True)
class Sweep:
    """One monotone declaration swept from one base sample.

    ``other_bases`` belongs to the one sweep of a declaration that runs in the PR tier: the other deterministic samples
    the declaration applies to. The test sweeps from them until one of them tests the declaration, and fails when none
    does (:func:`~tests.assemblies.checks.evaluate_declaration`). It is ``None`` for a sweep of the nightly tier, which
    may be flat or refused.
    """

    library: str
    assembly: str
    declaration: MonotoneDeclaration
    base: Sample
    other_bases: Optional[Tuple[Sample, ...]] = None


@functools.cache
def library_context(directory: str) -> Tuple[AssemblyResolver, TestPartnerRegistry]:
    """The resolver and test-partner registry for one library directory, loaded once per worker."""
    resolver = AssemblyResolver([Path(directory)])
    registry = TestPartnerRegistry.from_directories(resolver.directories)
    return resolver, registry


class ContractLibrary:
    """The assemblies of one library (or a subset) with their samples and sweeps."""

    def __init__(
        self,
        directory: Path,
        size: int,
        seed: int,
        first_order: int = 0,
        assembly_paths: Optional[Sequence[str]] = None,
    ) -> None:
        """Resolves the selected assemblies of the library and draws the samples of those its library check accepts.

        Args:
            directory: The library directory.
            size: The Latin hypercube samples per constraint branch.
            seed: The hypercube's seed.
            first_order: The order of the library's first case, behind the cases of the libraries before it.
            assembly_paths: Optional subset of assembly paths to load; defaults to every assembly in the library.
        """
        self.directory = str(directory)
        self.resolver, self.registry = library_context(self.directory)
        self.paths = sorted(assembly_paths) if assembly_paths is not None else sorted(self.resolver.available())
        self.cases: List[Case] = []
        self.sweeps: List[Any] = []
        for path in self.paths:
            assembly = self.assembly(path)
            if LibraryChecker(assembly).check():
                continue  # test_library_check names every problem; nothing else of it can run
            space = ParameterSpace(assembly.model)
            deterministic = deterministic_samples(space)
            hypercube = hypercube_samples(space, size, seed, known=deterministic)
            members: Dict[str, Tuple[str, ...]] = {}
            for sample in deterministic + hypercube:
                selection = select(assembly.model, assembly.label, sample.values, f"sample {sample.sample_id}")
                members[sample.sample_id] = tuple(selection.members)
                self.cases.append(
                    Case(self.directory, path, sample, members[sample.sample_id], first_order + len(self.cases))
                )
            for index, declaration in enumerate(assembly.model.tests.monotone if assembly.model.tests else ()):
                # Only the first applicable deterministic sweep of each monotone declaration runs in the PR tier
                # (testing the declaration once), followed by the next ones only while none has tested it, as a flat
                # sweep of a rising KPI; all remaining corner-sample and hypercube sweeps run in the nightly tier.
                bases = [
                    base
                    for base in deterministic + hypercube
                    if declaration.member in (None,) + members[base.sample_id]
                ]
                swept_bases = [base for base, _ in sweeps(space, bases, declaration)]
                pr_bases = tuple(
                    base
                    for base in swept_bases
                    if not base.nightly and declaration.unmet_condition(base.values, space.declarations) is None
                )
                pr_base = pr_bases[0] if pr_bases else None
                for base in swept_bases:
                    is_pr_sweep = base is pr_base
                    self.sweeps.append(
                        pytest.param(
                            Sweep(self.directory, path, declaration, base, pr_bases[1:] if is_pr_sweep else None),
                            id=f"{path}:{base.sample_id}:monotone[{index}]",
                            marks=[
                                pytest.mark.assemblies if is_pr_sweep else pytest.mark.nightly,
                                pytest.mark.xdist_group(f"{path}:{base.sample_id}:monotone{index}"),
                            ],
                        )
                    )

    def assembly(self, path: str) -> ResolvedAssembly:
        """One resolved assembly."""
        return self.resolver.resolve(path, "the assembly test contracts")

    def declarations(self, kind: str) -> List[Any]:
        """Every ``bounds`` entry (on every sample) or ``expect`` entry (at the defaults) whose member is present."""
        params = []
        for case in self.cases:
            tests = self.assembly(case.assembly).model.tests
            if tests is None or (kind == "expect" and case.sample.origins[0] != "defaults"):
                continue
            for index, declaration in enumerate(getattr(tests, kind)):
                output = getattr(declaration, "output", None)
                member = output.split(".", 1)[0] if output else declaration.member
                if member is None or member in case.members:
                    params.append(case.param(declaration, name=f"{kind}[{index}]"))
        return params


@functools.cache
def cached_contract_library(
    directory: str,
    assembly_paths: Optional[Tuple[str, ...]],
    size: int,
    seed: int,
) -> ContractLibrary:
    """One library (or single-assembly slice), built once per worker for ``(directory, assembly_paths, size, seed)``."""
    return ContractLibrary(Path(directory), size, seed, assembly_paths=assembly_paths)


def resolve_assembly(directory: str, assembly_path: str) -> ResolvedAssembly:
    """Resolves one assembly from the cached resolver of *directory*."""
    resolver, _ = library_context(directory)
    return resolver.resolve(assembly_path, "the assembly test contracts")


def generate_contract_tests(metafunc: pytest.Metafunc, libraries: Sequence[ContractLibrary]) -> None:
    """Parametrizes every contract test over the assemblies, samples, declarations or sweeps in *libraries*."""
    if "assembly_path" in metafunc.fixturenames:
        metafunc.parametrize(
            "library, assembly_path",
            [
                pytest.param(
                    library.directory,
                    path,
                    id=path,
                    marks=[pytest.mark.assemblies, pytest.mark.xdist_group(f"{path}:library_check")],
                )
                for library in libraries
                for path in library.paths
            ],
        )
    elif "sweep" in metafunc.fixturenames:
        metafunc.parametrize("sweep", [sweep for library in libraries for sweep in library.sweeps])
    elif "declaration" in metafunc.fixturenames:
        kind = metafunc.function.__name__.removeprefix("test_")
        metafunc.parametrize(
            "case, declaration", [item for library in libraries for item in library.declarations(kind)]
        )
    elif "case" in metafunc.fixturenames:
        cases = [case for library in libraries for case in library.cases]
        if metafunc.function.__name__ == "test_room_heated":
            # Only the defaults size the members for the house; a sample at the bottom of a power range does not.
            cases = [case for case in cases if case.sample.origins[0] == "defaults"]
        metafunc.parametrize("case", [case.param() for case in cases])


def make_generate_tests(library_dir: Path, assembly_path: str) -> Callable[[pytest.Metafunc], None]:
    """Builds a module-level ``pytest_generate_tests`` hook for a single-assembly contract test file."""

    def _pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
        if metafunc.config.getoption("--assembly-library"):
            generate_contract_tests(metafunc, ())
            return
        library = cached_contract_library(
            str(library_dir),
            (assembly_path,),
            metafunc.config.getoption("--samples"),
            metafunc.config.getoption("--seed"),
        )
        generate_contract_tests(metafunc, (library,))

    return _pytest_generate_tests


def discover_dedicated_contract_modules() -> List[Tuple[Path, Path, str]]:
    """Returns ``(file_path, library_dir, assembly_path)`` for every per-assembly contract module."""
    directory = Path(__file__).resolve().parent
    discovered: List[Tuple[Path, Path, str]] = []
    for file_path in sorted(directory.glob(f"{CONTRACT_MODULE_PREFIX}*.py")):
        module = importlib.import_module(f"tests.assemblies.{file_path.stem}")
        discovered.append((file_path, Path(module.ASSEMBLY_LIBRARY), str(module.ASSEMBLY_PATH)))
    return discovered


def default_libraries() -> Tuple[Path, Path]:
    """The default libraries whose assemblies are covered by per-assembly modules and the catch-all."""
    return (Mocks.LIBRARY, REAL_LIBRARY)


class RunCache:
    """The isolation run of one sample at a time: made when a test first asks for it, released at the next."""

    def __init__(self, factory: pytest.TempPathFactory) -> None:
        """Starts empty."""
        self.factory = factory
        self.case: Optional[Case] = None
        self.run: Optional[IsolationRun] = None

    def get(self, case: Case) -> IsolationRun:
        """The run of one sample; skips the calling test when a member refused the sample at construction."""
        if self.run is None or self.case != case:
            self.release()
            self.case = case
            resolver, registry = library_context(case.library)
            self.run = run_isolation(
                resolver.resolve(case.assembly, "the assembly test contracts"),
                case.sample.values,
                registry,
                resolver,
                self.factory.mktemp(case.label.replace("/", "_").replace(" ", "_")) / "run",
                case.label,
            )
        if self.run.refusal is not None:
            pytest.skip(str(checks.refused(self.run)))
        return self.run

    def release(self) -> None:
        """Drops the current run's frame, outputs and components."""
        if self.run is not None:
            self.run.release()
        self.run = None


@pytest.fixture(scope="module", name="runs")
def fixture_runs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunCache]:
    """The run cache of the module; the last run is released at its end."""
    cache = RunCache(tmp_path_factory)
    yield cache
    cache.release()


def test_library_check(library: str, assembly_path: str) -> None:
    """The library check accepts the assembly: descriptions, defaults, ranges, units, names, the test contract."""
    problems = LibraryChecker(resolve_assembly(library, assembly_path)).check()
    assert not problems, f"{assembly_path} library check: " + " | ".join(problems)


def test_run(case: Case, runs: RunCache) -> None:
    """The isolation run raises nothing (an open energy balance is the next test's finding)."""
    checks.check_run(runs.get(case))


def test_energy_balance(case: Case, runs: RunCache) -> None:
    """The energy balance of the isolation run closes."""
    checks.check_energy_balance(runs.get(case))


def test_finite(case: Case, runs: RunCache) -> None:
    """Every numeric result column is finite at every step."""
    checks.check_finite(runs.get(case))


def test_member_contract(case: Case, runs: RunCache) -> None:
    """Every energy or temperature output is bounded in its unit, and every named KPI is reported."""
    tests = resolve_assembly(case.library, case.assembly).model.tests
    assert tests is not None
    checks.check_member_contract(runs.get(case), tests)


def test_heat_delivered(case: Case, runs: RunCache) -> None:
    """No heat input a component of the system serves is left unconnected: the heat the system makes arrives."""
    checks.check_heat_delivered(runs.get(case))


def test_room_heated(case: Case, runs: RunCache) -> None:
    """At the defaults, a heated building's room air averages within 1 K of its set heating temperature."""
    checks.check_room_heated(runs.get(case))


def test_bounds(case: Case, declaration: BoundsDeclaration, runs: RunCache) -> None:
    """One ``bounds`` entry holds on the sample."""
    checks.check_bounds(runs.get(case), declaration)


def test_expect(case: Case, declaration: ExpectDeclaration, runs: RunCache) -> None:
    """One ``expect`` entry holds at the defaults."""
    checks.check_expect(runs.get(case), declaration)


def test_monotone(sweep: Sweep, tmp_path: Path) -> None:
    """One ``monotone`` entry holds over the sweep of its parameter from one base sample, refused points dropped.

    The PR tier also fails an entry no base tests: an ``increasing`` or ``decreasing`` KPI has to move from one of them,
    and a ``constant`` one has to be measured.
    """
    resolver, registry = library_context(sweep.library)
    assembly = resolver.resolve(sweep.assembly, "the assembly test contracts")

    def run_point(index: int, values: Mapping[str, Any], label: str) -> IsolationRun:
        """The isolation run of one sweep point, in its own directory, which the run's release deletes."""
        return run_isolation(assembly, values, registry, resolver, tmp_path / f"point{index}", label)

    space = ParameterSpace(assembly.model)
    try:
        if sweep.other_bases is None:
            checks.evaluate_monotone(run_point, space, sweep.base, sweep.declaration)
        else:
            checks.evaluate_declaration(run_point, space, (sweep.base, *sweep.other_bases), sweep.declaration)
    except (checks.SampleRefused, checks.MonotoneNotApplicable) as reason:
        pytest.skip(str(reason))

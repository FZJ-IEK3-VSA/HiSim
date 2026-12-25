"""The completeness test of the cost provenance spec, step 3, on the reference setups that simulate first (§4.5).

The German and the Irish economic example (`system_setups/economic_example/`) and the RenoVisor mockup's baseline and
package, each over one day, the two RenoVisor jobs then priced as a staged plan. Every evaluation the runs make, the
scenario cube's included, is watched by `DatabaseReadTracker`: (a) every entry cites a record, (b) every record is
rated or states its origin, (c) every cost database value read has its record. The in-memory reference setups are
`tests/economics/test_ledger_completeness.py`.
"""

import copy
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Iterator, List

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.economics.__main__ import main as economics_main
from hisim.economics.bridge import EconomicContext
from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged_document import StagedDocument
from hisim.energy_system.executor import simulate_energy_system
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.run import Calculation, ExitCode
from hisim.renovisor.simulation import Period
from hisim.simulationparameters import SimulationParameters

from tests.economics.ledger_completeness import DatabaseReadTracker, LedgerCompleteness

pytestmark = pytest.mark.system_setups

REPOSITORY = Path(__file__).resolve().parents[1]
SETUPS = REPOSITORY / "system_setups"
ENERGY_SYSTEMS = REPOSITORY / "energy_systems"


def _example(name: str) -> ModuleType:
    """Import one economic example script as a module, without running its `main`."""
    spec = importlib.util.spec_from_file_location(name, SETUPS / "economic_example" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _problems(tracker: DatabaseReadTracker) -> List[str]:
    """Checks (a) and (b) on every result the tracker saw, then check (c)'s problems."""
    assert tracker.results, "no evaluation ran"
    problems: List[str] = []
    for index, (label, result) in enumerate(tracker.results):
        problems += LedgerCompleteness.problems_of_result(f"{label}[{index}]", result)
    return problems + tracker.problems


def _one_day(
    energy_system_file: str,
    parameters: EconomicParameters,
    context: EconomicContext,
    result_directory: Path,
) -> None:
    """Run one composed energy system over one day with the lifecycle cost computation (the scenario cube when the context has one).

    The German example also attaches a tariff provider to the wired setup; its price signal reaches no component and
    the bill is priced from the same contract without it, so the run here goes without.
    """
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15)
    params.result_directory = str(result_directory)
    params.post_processing_options.append(PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS)
    params.set_economic_parameters(parameters)
    params.set_economic_context(context)
    source = ENERGY_SYSTEMS / energy_system_file
    with CalculationScope.open(label=str(source), run_directory=str(result_directory)):
        simulate_energy_system(source, params)


@pytest.fixture(name="tracker")
def fixture_tracker() -> Iterator[DatabaseReadTracker]:
    """A read tracker installed for the test."""
    with DatabaseReadTracker().installed() as tracker:
        yield tracker


def test_the_german_example(tracker, tmp_path):
    """The heat pump and envelope retrofit under the BEG catalogue, every perspective and the scenario cube."""
    example = _example("economic_example_heatpump")
    parameters = EconomicParameters(country="DE", price_basis_year=example.PRICE_BASIS_YEAR, subsidy_catalog_path=example.SubsidyCatalog.DEFAULT_PATH)
    _one_day(
        "household_heatpump_building_sizer.composed.energy_system.yaml",
        parameters,
        example.build_economic_context(),
        tmp_path / "german",
    )
    assert _problems(tracker) == []


def test_the_irish_example(tracker, tmp_path):
    """The gas reference and the heat pump variant, under the Irish data."""
    example = _example("economic_example_ireland_gas_to_heatpump")
    _one_day(
        "household_gas_building_sizer.composed.energy_system.yaml",
        example.irish_parameters(),
        example.reference_context(),
        tmp_path / "ireland_gas",
    )
    _one_day(
        "household_heatpump_building_sizer.composed.energy_system.yaml",
        example.irish_parameters(),
        example.variant_context(),
        tmp_path / "ireland_heatpump",
    )
    assert _problems(tracker) == []


def test_the_renovisor_mockup_and_its_staged_plan(tracker, tmp_path):
    """The mockup's baseline and its package over one January day, then the two jobs as a plan."""
    jobs = []
    for name, with_measures in (("baseline", False), ("package", True)):
        document = copy.deepcopy(ContractFiles.request_mockup())
        if not with_measures:
            document["package"]["measures"] = []
        request_path = tmp_path / f"{name}.json"
        request_path.write_text(json.dumps(document), encoding="utf-8")
        calculation = Calculation(
            request_path=request_path, output_directory=tmp_path / name, period=Period.ONE_DAY_15MIN, base_files_directory=REPOSITORY / "energy_systems"
        )
        assert calculation.run() == ExitCode.FINISHED
        jobs.append(tmp_path / name)
    parameters = tmp_path / "economics.json"
    parameters.write_text(json.dumps({"horizon_years": 20, "interest_rate": 0.03, "perspective_id": "brownfield_net", "subsidy_mode": "full"}), encoding="utf-8")
    stages = ["--stage", f"{jobs[0]}:0:baseline", "--stage", f"{jobs[1]}:0:package"]
    assert economics_main(["staged", *stages, "--parameters", str(parameters), "--out", str(tmp_path / StagedDocument.FILE_NAME)]) == 0
    assert _problems(tracker) == []

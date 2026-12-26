"""Test for system setup dynamic component."""

import datetime
from pathlib import Path
import shutil
from typing import Iterator

import pandas as pd
import pytest

from hisim.calculation_scope import CalculationScope
from hisim import utils
from hisim.components.advanced_battery_bslib import Battery
from hisim.components.advanced_fuel_cell import CHP
from hisim.components.controller_l1_chp import CHPController
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.lpg_household import LpgHousehold
from hisim.energy_system.executor import simulate_energy_system
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.result_path_provider import ResultPathProviderSingleton
from hisim.simulationparameters import SimulationParameters

from tests.functions_for_testing import SetupTestParameters
from tests.testing_utils import TestingUtils


REPO_ROOT: Path = Path(__file__).resolve().parent.parent
DYNAMIC_COMPONENTS_SETUP_PATH: Path = REPO_ROOT / "energy_systems" / "dynamic_components.energy_system.yaml"
#: The runtime names the setup gives its two CHPs, which are also how they are written into the
#: "Component" column of both cost tables.
CHP_COMPONENT_NAMES: tuple[str, ...] = ("CHP1", "CHP2")


@pytest.fixture(name="isolated_result_directory")
def fixture_isolated_result_directory() -> Iterator[str]:
    """Provide a clean, deterministic, test-scoped result directory and tear it down afterwards.

    ``TestingUtils.get_result_directory`` configures the global
    :class:`ResultPathProviderSingleton` into ``RunMode.TEST`` and returns a path under
    ``<repo>/results/test/<test_name>`` (which is gitignored). The directory is removed before the
    test, so stale artefacts from a previous run cannot mask a regression, and again afterwards --
    also on failure -- so artefacts do not accumulate. The singleton is reset on both sides so the
    TEST-mode configuration cannot leak into sibling tests.

    Yields:
        str: the result directory the run writes into.
    """
    directory = TestingUtils.get_result_directory()
    # The simulator consumes the explicit ``result_directory`` set on the SimulationParameters
    # directly, so the (TEST-mode) provider is not consulted during the run. Reset it so the
    # global state does not leak while the test body runs.
    ResultPathProviderSingleton.reset()
    if Path(directory).is_dir():
        shutil.rmtree(directory)
    try:
        yield directory
    finally:
        ResultPathProviderSingleton.reset()
        if Path(directory).is_dir():
            shutil.rmtree(directory)


def _result_column(table: pd.DataFrame, component_name: str, field_name: str) -> pd.Series:
    """Return the one result column of ``component_name`` with the given output field name."""
    prefix = f"{component_name} - {field_name} ["
    matching = [column for column in table.columns if str(column).startswith(prefix)]
    assert len(matching) == 1, (
        f"Expected exactly one result column for {component_name}.{field_name}, found {matching}"
    )
    return table[matching[0]]


def _energy_in_kilowatt_hour(power_series: pd.Series, seconds_per_timestep: int) -> float:
    """Integrate a power series in W over the run into energy in kWh."""
    return float(power_series.sum()) * seconds_per_timestep / 3_600_000.0


def _cost_row(table: pd.DataFrame, component_name: str, table_name: str) -> pd.Series:
    """Return the one row of a cost table that belongs to ``component_name``.

    The cost tables carry the component's runtime name -- and nothing else -- in their leading
    "Component" column, so the row is matched on equality rather than on a substring: the two CHPs
    are named CHP1 and CHP2, and a substring match on "CHP" would accept either of them for the
    other. The separator and total rows the writer appends carry no component name and simply do
    not match.

    Args:
        table: the parsed cost table.
        component_name: the runtime component name whose row is wanted.
        table_name: the file the table was read from, for the failure message.

    Returns:
        pd.Series: the single matching row, indexed by the table's column headers.
    """
    matching = table[table["Component"].astype(str).str.strip() == component_name]
    assert len(matching) == 1, (
        f"Expected exactly one {component_name} row in {table_name}, found {len(matching)}"
    )
    return matching.iloc[0]


@pytest.mark.extendedbase
@utils.measure_execution_time
def test_dynamic_components_system_setup(isolated_result_directory: str) -> None:
    """Test dynamic components system setup for a single day, costs and KPIs included.

    Runs the dynamic-components setup for one day and verifies that the simulation runs to
    completion and writes its outputs.

    The parameters come from :class:`tests.functions_for_testing.SetupTestParameters`, which
    switches on COMPUTE_OPEX, COMPUTE_CAPEX and the two KPI options. That matters here
    specifically: those three run *before* the KPIs in post-processing, and until the CHP had a
    cost model a stock all-options run of this setup died in COMPUTE_OPEX before any KPI was
    computed. The cost tables asserted below are what catches that regression -- the log and the
    flag alone would not, because they are written even by a run whose cost stage was never asked
    to answer.

    Args:
        isolated_result_directory: the test-scoped result directory from the fixture.
    """
    sim_params = SetupTestParameters.one_day_with_kpis(year=2021, seconds_per_timestep=60)
    # Route results into the isolated, test-scoped directory provided by the fixture so that
    # stale artefacts from a previous run cannot mask a regression and so the test cleans up
    # after itself.
    sim_params.result_directory = isolated_result_directory

    with CalculationScope.open(
        label=str(DYNAMIC_COMPONENTS_SETUP_PATH),
        run_directory=isolated_result_directory,
    ):
        simulate_energy_system(DYNAMIC_COMPONENTS_SETUP_PATH, sim_params)

    # `finished.flag` is written at the very end of a successful simulation run (see
    # Simulator.run_all_timesteps), so it is a reliable signal that the setup ran to completion.
    results_dir = Path(sim_params.result_directory)
    assert results_dir.is_dir(), f"Result directory was not created: {results_dir}"
    assert (results_dir / "finished.flag").is_file(), (
        f"finished.flag missing in results directory: {results_dir}"
    )
    assert (results_dir / "hisim_simulation.log").is_file(), (
        f"hisim_simulation.log missing in results directory: {results_dir}"
    )
    # The cost stages write one table each (semicolon-separated, one header row, the component
    # name in the leading "Component" column), and only if they were reached and answered. Both
    # CHPs have to appear by name and with an investment above zero: a component whose cost model
    # went missing again would either raise or drop out of the table, and one that answered zero
    # would understate the system total while still looking like an answer.
    operational_costs = pd.read_csv(results_dir / "operational_costs_co2_footprint.csv", sep=";")
    investment_costs = pd.read_csv(results_dir / "investment_cost_co2_footprint.csv", sep=";")
    for component in CHP_COMPONENT_NAMES:
        capex_row = _cost_row(investment_costs, component, "investment_cost_co2_footprint.csv")
        assert capex_row["Investment [EUR]"] > 0.0, (
            f"{component} reports no investment in investment_cost_co2_footprint.csv"
        )
        assert capex_row["Device CO2-footprint [kg]"] > 0.0, (
            f"{component} reports no device CO2 in investment_cost_co2_footprint.csv"
        )
        # The operating cost is asserted as a row that exists and is not negative rather than as a
        # positive number: whether these two CHPs are dispatched at all on the simulated day is the
        # energy management's decision, and a day on which they stayed off is a legitimate zero.
        opex_row = _cost_row(operational_costs, component, "operational_costs_co2_footprint.csv")
        assert opex_row["Costs of energy consumption [EUR]"] >= 0.0, (
            f"{component} reports a negative energy cost in operational_costs_co2_footprint.csv"
        )
        assert opex_row["Maintenance costs for simulated period [EUR]"] > 0.0, (
            f"{component} reports no maintenance cost in operational_costs_co2_footprint.csv"
        )
    # WRITE_KPIS_TO_JSON is on, so the KPI stage after the cost stages ran too.
    assert (results_dir / "all_kpis.json").is_file(), (
        f"all_kpis.json missing in results directory: {results_dir}"
    )


@pytest.mark.system_setups
@utils.measure_execution_time
def test_dynamic_components_january_week_dispatches_both_chps(isolated_result_directory: str) -> None:
    """Catches the manager missing the occupancy's draw, leaving both CHPs at zero.

    In the second January week the manager's total consumption covers the occupancy's draw, it
    sends a positive target through each CHP's controller, and both CHPs produce electricity.
    """
    start = datetime.datetime(2021, 1, 10)
    sim_params = SimulationParameters(
        start_date=start,
        end_date=start + datetime.timedelta(days=7),
        seconds_per_timestep=900,
    )
    sim_params.post_processing_options.extend(
        [
            PostProcessingOptions.EXPORT_TO_CSV,
            PostProcessingOptions.EXPORT_RESULTS_IN_ONE_FILE,
        ]
    )
    sim_params.result_directory = isolated_result_directory

    with CalculationScope.open(
        label=str(DYNAMIC_COMPONENTS_SETUP_PATH),
        run_directory=isolated_result_directory,
    ):
        simulate_energy_system(DYNAMIC_COMPONENTS_SETUP_PATH, sim_params)

    results_dir = Path(sim_params.result_directory)
    assert (results_dir / "finished.flag").is_file(), f"finished.flag missing in {results_dir}"
    all_results_csv = results_dir / "all_results.csv"
    assert all_results_csv.is_file(), f"all_results.csv was not written to {results_dir}"
    results = pd.read_csv(all_results_csv, index_col=0)
    seconds_per_timestep = sim_params.seconds_per_timestep

    occupancy_in_watt = _result_column(results, "Household", LpgHousehold.ElectricalPowerConsumption)
    battery_1_in_watt = _result_column(results, "Battery1", Battery.AcBatteryPowerUsed)
    battery_2_in_watt = _result_column(results, "Battery2", Battery.AcBatteryPowerUsed)
    total_consumption_in_watt = _result_column(
        results,
        "L2EMSElectricityController",
        L2GenericEnergyManagementSystem.TotalElectricityConsumption,
    )
    expected_total_consumption_in_watt = occupancy_in_watt + battery_1_in_watt + battery_2_in_watt
    assert total_consumption_in_watt.sub(expected_total_consumption_in_watt).abs().max() == pytest.approx(
        0.0, abs=1e-6
    ), "the manager's total consumption must be the occupancy and batteries, without the CHPs' generation"

    for chp_name, controller_name in (("CHP1", "CHPController1"), ("CHP2", "CHPController2")):
        target_in_watt = _result_column(
            results, controller_name, CHPController.ElectricityTargetInWatt
        )
        produced_in_watt = _result_column(results, chp_name, CHP.ElectricityOutput)
        assert target_in_watt.max() > 0.0, f"{controller_name} never received a positive target"
        assert _energy_in_kilowatt_hour(produced_in_watt, seconds_per_timestep) > 0.0, (
            f"{chp_name} produced no electricity"
        )

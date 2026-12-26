"""Test for the household_gas_solar_thermal energy system.

This module contains a single integration test that loads the setup, runs it for one day with the
KPI and cost post-processing switched on, and checks that its electricity balance adds up.
"""

import json
from pathlib import Path

import pytest

from hisim import utils
from hisim.calculation_scope import CalculationScope
from hisim.energy_system.executor import simulate_energy_system
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters

ENERGY_SYSTEM_YAML: Path = (
    Path(__file__).resolve().parents[1] / "energy_systems" / "household_gas_solar_thermal.energy_system.yaml"
)


class ElectricityBalance:
    """What the meter must report, and the one figure that cannot exist.

    The household has an occupancy and no electrical generation -- the solar collector is thermal --
    so everything it consumes comes from the grid, nothing goes back, and its self-sufficiency is
    zero. The self-consumption rate is the share of its own production that it uses, and with no
    production that is undefined rather than zero.

    ``RELATIVE_DEMAND_CEILING`` is the assertion that matters. This setup fed the occupancy into the
    electricity meter by hand *and* registered the meter with ``connect_automatically``, which
    applies the meter's own default connection for the same source; the simulator does not
    de-duplicate, so one source was summed into one meter twice and the grid import came out at
    roughly double the total consumption. The KPI layer noticed only because a demand above 100 %
    is impossible, and refused to continue. Pinning the ceiling keeps that shape of wiring mistake
    detectable here rather than as an opaque post-processing failure.
    """

    RELATIVE_DEMAND_CEILING = 100.0
    GRID_BALANCE_TOLERANCE_IN_KILOWATT_HOUR = 1e-9
    REQUIRED = (
        "Total electricity consumption",
        "Total energy from grid",
        "Relative electricity demand from grid",
        "Self-sufficiency rate according to solar htw berlin",
    )
    NOT_COMPUTABLE = ("Self-consumption rate according to solar htw berlin",)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_gas_solar_thermal(tmp_path: Path) -> None:
    """Run the setup for one day and check the electricity balance is possible.

    There was no test for this setup at all, and it had been failing in post-processing for long
    enough to be parked as an unexplained KPI-layer bug. It is not one: the wiring counted the
    occupancy twice, and the KPI layer was the only thing that noticed.
    """
    sim_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    sim_params.result_directory = str(tmp_path / "results")
    sim_params.post_processing_options = [
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.WRITE_KPIS_TO_JSON,
        PostProcessingOptions.COMPUTE_CAPEX,
        PostProcessingOptions.COMPUTE_OPEX,
    ]
    with CalculationScope.open(label=str(ENERGY_SYSTEM_YAML), run_directory=sim_params.result_directory):
        built = simulate_energy_system(ENERGY_SYSTEM_YAML, sim_params)

    result_directory = built.simulator.get_simulation_parameters().result_directory
    result_path = Path(result_directory)
    assert (result_path / "finished.flag").is_file(), f"the run did not finish: {result_directory}"
    kpi_path = result_path / "all_kpis.json"
    assert kpi_path.is_file(), f"all_kpis.json not found in {result_directory}"

    # Every KPI is looked up by its name alone, across building objects and tags; the finder fails
    # by name when the KPI is missing or more than one entry carries it.
    finder = KpiFinder(json.loads(kpi_path.read_text(encoding="utf-8")))

    for name in ElectricityBalance.REQUIRED:
        assert finder.value(name=name) is not None, f"KPI '{name}' has no value"

    for name in ElectricityBalance.NOT_COMPUTABLE:
        assert finder.value(name=name) is None, (
            f"KPI '{name}' carries a value, but this household generates no electricity, so the "
            "share of its own production that it consumes is undefined."
        )

    relative_demand = finder.value(name="Relative electricity demand from grid")
    assert relative_demand <= ElectricityBalance.RELATIVE_DEMAND_CEILING, (
        f"the grid supplied {relative_demand} % of a consumption it cannot exceed -- a source is "
        "very likely fed into the electricity meter twice, by hand and by default connection both."
    )

    assert finder.value(name="Total energy from grid") <= finder.value(
        name="Total electricity consumption"
    ) + ElectricityBalance.GRID_BALANCE_TOLERANCE_IN_KILOWATT_HOUR, (
        "grid import exceeds total consumption, which is the same double-counting seen from the "
        "other side."
    )

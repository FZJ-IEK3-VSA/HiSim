"""The manager's own grid balance and the meter's independent sum agree in every step of every battery twin.

Bead hisim-component-physics-4g9.38. The manager sums the physics ports it observes for its decisions; the meter sums
the devices' declared electricity ports for the bill. Nothing reads the meter, and the meter never takes the manager's
``TotalElectricityToOrFromGrid`` as its truth. The two are independent sums of the same flows, so they agree to the
simulator's convergence tolerance (1e-4 W) in every step. A step beyond that is a finding, not something to paper
over with a fudge factor.
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Tuple

import numpy as np
import pytest

from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder

pytestmark = pytest.mark.extendedbase


class Agreement:
    """The twins the agreement is checked on, the tolerance and the result columns it compares."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The flat recorded twins with an energy manager and a grid meter. The car twin is left out because it needs the
    #: local LoadProfileGenerator; measured for the review of PR 1372, it agrees to 3.5e-5 W at most. Grouped and
    #: composed files build the same systems as their flat twin.
    TWINS: ClassVar[Tuple[str, ...]] = (
        "household_district_heating_building_sizer",
        "household_electric_heating_building_sizer",
        "household_gas_building_sizer",
        "household_gas_solar_thermal_building_sizer",
        "household_heatpump_building_sizer",
        "household_heatpump_solar_thermal_building_sizer",
        "household_hydrogen_boiler_building_sizer",
        "household_oil_building_sizer",
        "household_pellets_building_sizer",
        "household_wood_chips_building_sizer",
    )

    #: The simulator's convergence threshold, in W: two independent sums of the same converged ports may differ by the
    #: last bits of float arithmetic, but not by a value a controller would have acted on.
    TOLERANCE_IN_WATT: ClassVar[float] = 1e-4

    #: The manager's own grid balance, in W; positive for export.
    MANAGER_BALANCE: ClassVar[str] = "TotalElectricityToOrFromGrid"

    #: The meter's export and import, in W.
    METER_EXPORT: ClassVar[str] = "ElectricityToGridInWatt"
    METER_IMPORT: ClassVar[str] = "ElectricityFromGridInWatt"


def column(frame: Any, component: str, field_name: str) -> np.ndarray:
    """Return the one result column of an output, by component and field name, as W per step."""
    prefix = f"{component} - {field_name} ["
    matches = [name for name in frame.columns if name.startswith(prefix)]
    assert len(matches) == 1, f"expected one result column for {component}.{field_name}, found {matches}"
    return np.asarray(frame[matches[0]].to_numpy(dtype=float), dtype=float)


def run_one_winter_day(twin_text: str, tmp_path: Path) -> Any:
    """Run an energy system over the 96 steps of 10 January 2021, offline, and return the built system."""
    twin = tmp_path / "household.energy_system.yaml"
    twin.write_text(twin_text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    parameters = tmp_path / "period.simulation.yaml"
    parameters.write_text(
        "start_date: '2021-01-10T00:00:00'\n"
        "end_date: '2021-01-11T00:00:00'\n"
        "seconds_per_timestep: 900\n"
        "country: DE\n"
        "logging_level: 3\n"
        "post_processing_options: [COMPUTE_KPIS, WRITE_KPIS_TO_JSON]\n",
        encoding="utf-8",
    )
    return run_energy_system(twin, parameters, result_directory=str(tmp_path / "results"))


@pytest.mark.parametrize("setup", Agreement.TWINS)
def test_the_manager_balance_and_the_meter_sum_agree_per_step(setup: str, tmp_path: Path) -> None:
    """Catches a meter billing the manager's number, or a device port one of the two sums misses.

    The run is one winter day at 900 s from the recorded twin, offline. ``manager - (export - import)`` is checked in
    every step; a difference beyond the convergence tolerance names the twin and the largest step.
    """
    twin_text = (Agreement.ROOT / "energy_systems" / f"{setup}.composed.energy_system.yaml").read_text(encoding="utf-8")
    built = run_one_winter_day(twin_text, tmp_path)
    frame = built.simulator.results_data_frame

    manager = column(frame, "control-EMS", Agreement.MANAGER_BALANCE)
    meter = column(frame, "grid-ElectricityMeter", Agreement.METER_EXPORT) - column(frame, "grid-ElectricityMeter", Agreement.METER_IMPORT)
    difference = manager - meter

    assert len(manager) == len(meter) == 96
    assert np.max(np.abs(difference)) <= Agreement.TOLERANCE_IN_WATT, (
        f"{setup}: the manager's balance and the meter's sum differ by up to {np.max(np.abs(difference))} W "
        f"in step {int(np.argmax(np.abs(difference)))}"
    )


@pytest.mark.parametrize("with_battery", [True, False])
def test_the_grid_electricity_of_the_loads_adds_up_to_the_meters_import(with_battery: bool, tmp_path: Path) -> None:
    """Catches the battery's discharge, or its standby draw, missing from or left in the loads' grid electricity.

    Both sides are KPIs of the same run. Each of the 96 steps may be off by the convergence tolerance, together
    2.4e-6 kWh.
    """
    twin_text = (Agreement.ROOT / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml").read_text(encoding="utf-8")
    battery_import = "  battery:\n    order: 15\n    assembly: storage/battery\n    instances: {battery: {}}\n"
    assert battery_import in twin_text

    run_one_winter_day(twin_text if with_battery else twin_text.replace(battery_import, ""), tmp_path)

    finder = KpiFinder(json.loads((tmp_path / "results" / "all_kpis.json").read_text(encoding="utf-8")))
    shares_in_kilowatt_hour = {
        address.name: entry["value"]
        for address, entry in finder.entries(tag=KpiTagEnumClass.ENERGY_MANAGEMENT_SYSTEM)
        if address.name.endswith("from grid")
    }
    ((_, meter_import),) = finder.entries(name="Total energy from grid")
    assert ("Battery electricity from grid" in shares_in_kilowatt_hour) == with_battery
    assert meter_import["value"] > 1.0
    assert sum(shares_in_kilowatt_hour.values()) == pytest.approx(
        meter_import["value"], abs=24.0 * Agreement.TOLERANCE_IN_WATT / 1000.0
    ), shares_in_kilowatt_hour

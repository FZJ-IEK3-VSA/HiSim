"""Tests of the one self-sufficiency rate of electricity that a run reports.

A battery's losses are part of the electricity consumption, so what covers them has to be part of the self-sufficiency
too: it is ``100 * (1 - grid_import / total_consumption)``. The runs here are synthetic records of a few hours.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import pytest

from hisim.component import ComponentOutput
from hisim.config import ComponentID, DisplayConfig
from hisim.contracts.kpi_names import ElectricityRateKpiNames
from hisim.contracts.kpi_structure import KpiEntry, KpiSource, KpiTagEnumClass
from hisim.contracts.run_record import ComponentOutputRecord, ComponentRunRecord, PostProcessingInput, RunParameters
from hisim.loadtypes import ComponentType, InandOutputType, LoadTypes, Units
from hisim.postprocessing.kpi_computation.compute_kpis import KpiGenerator
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


def _output(component_id: ComponentID, field_name: str, unit: Units, flags: List[Any]) -> ComponentOutputRecord:
    """Return the record of one electricity output of the synthetic run."""
    return ComponentOutput(component_id.key, field_name, LoadTypes.ELECTRICITY, unit, component_id=component_id, postprocessing_flag=flags).to_record()


def _run_kpi_generator(
    pv_power_in_watt: List[float],
    load_power_in_watt: List[float],
    battery_power_in_watt: List[float],
    battery_stored_increase_in_watt_hour: List[float],
    grid_import_and_export_in_kwh: Optional[Tuple[float, float]],
    building: str = "BUI1",
) -> Dict[str, Dict[str, Any]]:
    """Return the KPIs of a synthetic run in hourly steps, by name.

    Args:
        pv_power_in_watt: What the PV system produces in each step, in W.
        load_power_in_watt: What the household consumes in each step, in W.
        battery_power_in_watt: What the battery takes in each step, negative when it discharges, in W.
        battery_stored_increase_in_watt_hour: By how much the battery's stored energy rises in each step, in Wh.
        grid_import_and_export_in_kwh: The meter's two totals in kWh, or ``None`` for a run without a meter.
        building: The building object all components belong to; ``"District"`` adds the KPIs of a district.
    """
    sim_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    pv_id, household_id, battery_id = (ComponentID(name=name, building=building) for name in ("PVSystem", "Household", "Battery"))
    outputs = (
        _output(pv_id, "ElectricityOutput", Units.WATT, [InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.PV]),
        _output(household_id, "ElectricalPower", Units.WATT, [InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED]),
        _output(battery_id, "AcBatteryPowerUsed", Units.WATT, [InandOutputType.CHARGE_DISCHARGE, ComponentType.BATTERY]),
        _output(battery_id, "StoredEnergyIncrease", Units.WATT_HOUR, [InandOutputType.STORED_ENERGY_INCREASE, ComponentType.BATTERY]),
    )
    results = pd.DataFrame(
        {
            0: pv_power_in_watt,
            1: load_power_in_watt,
            2: battery_power_in_watt,
            3: battery_stored_increase_in_watt_hour,
        }
    )

    components: List[ComponentRunRecord] = []
    if grid_import_and_export_in_kwh is not None:
        grid_import_in_kwh, grid_export_in_kwh = grid_import_and_export_in_kwh
        meter_id = ComponentID(name="ElectricityMeter", building=building)
        meter_source = KpiSource.for_component(meter_id, DisplayConfig())
        meter_kpis = (
            KpiEntry(
                name="Total energy from grid",
                unit="kWh",
                value=grid_import_in_kwh,
                tag=KpiTagEnumClass.ELECTRICITY_METER,
                description="ElectricityMeter",
                source=meter_source,
            ),
            KpiEntry(
                name="Total energy to grid",
                unit="kWh",
                value=grid_export_in_kwh,
                tag=KpiTagEnumClass.ELECTRICITY_METER,
                description="ElectricityMeter",
                source=meter_source,
            ),
        )
        components.append(
            ComponentRunRecord(
                component_name=meter_id.key,
                component_id=meter_id,
                class_name="ElectricityMeter",
                class_path="hisim.components.electricity_meter.ElectricityMeter",
                kpi_entries=meter_kpis,
                kpi_source=meter_source,
            )
        )

    run_record = PostProcessingInput(
        results=results,
        outputs=outputs,
        components=tuple(components),
        run_parameters=RunParameters.from_simulation_parameters(sim_params),
        mode=1,
        setup_function="synthetic_self_sufficiency_test",
        module_filename="test_self_sufficiency_kpis",
        execution_time_in_s=0.0,
        results_monthly=None,
        results_hourly=None,
        results_cumulative=None,
        results_daily=None,
    )
    ppdt = PostProcessingDataTransfer(
        results=results,
        all_outputs=[],
        simulation_parameters=sim_params,
        wrapped_components=[],
        mode=1,
        setup_function="synthetic_self_sufficiency_test",
        module_filename="test_self_sufficiency_kpis",
        execution_time_in_s=0.0,
        results_monthly=None,
        results_hourly=None,
        results_cumulative=None,
        results_daily=None,
        run_record=run_record,
    )
    generator = KpiGenerator(post_processing_data_transfer=ppdt, building_objects_in_district_list=[building])
    collected: Dict[str, Dict[str, Any]] = generator.kpi_collection_dict_unsorted[building]
    return collected


def test_a_run_without_a_battery_reports_its_rates_once() -> None:
    """Catches wrong rates of a house with and without production, and the retired second self-sufficiency coming back."""
    with_production = _run_kpi_generator(
        pv_power_in_watt=[5000.0, 0.0],
        load_power_in_watt=[2000.0, 2000.0],
        battery_power_in_watt=[0.0, 0.0],
        battery_stored_increase_in_watt_hour=[0.0, 0.0],
        grid_import_and_export_in_kwh=(2.0, 3.0),
    )
    without_production = _run_kpi_generator(
        pv_power_in_watt=[0.0, 0.0],
        load_power_in_watt=[2000.0, 2000.0],
        battery_power_in_watt=[0.0, 0.0],
        battery_stored_increase_in_watt_hour=[0.0, 0.0],
        grid_import_and_export_in_kwh=(4.0, 0.0),
    )

    for collected, self_sufficiency_in_percent, self_consumption_in_kwh, self_consumption_in_percent, injection_in_kwh in (
        (with_production, 50.0, 2.0, 40.0, 3.0),
        (without_production, 0.0, 0.0, 0.0, 0.0),
    ):
        assert "Self-sufficiency rate of electricity" not in collected
        assert collected[ElectricityRateKpiNames.SELF_SUFFICIENCY_RATE]["value"] == pytest.approx(self_sufficiency_in_percent, abs=1e-12)
        assert collected["Self-consumption of electricity"]["value"] == pytest.approx(self_consumption_in_kwh, abs=1e-12)
        assert collected[ElectricityRateKpiNames.SELF_CONSUMPTION_RATE]["value"] == pytest.approx(self_consumption_in_percent, abs=1e-12)
        assert collected["Grid injection of electricity"]["value"] == pytest.approx(injection_in_kwh, abs=1e-12)


def test_the_battery_losses_do_not_lower_the_self_sufficiency() -> None:
    """Catches battery losses counted in the consumption but not in what covers it.

    Step 1: the PV system produces 10 kW, all into the battery, which stores 9 kWh and loses 1 kWh.
    Step 2: the battery covers the load of 9 kW. Nothing is bought, so the self-sufficiency is 100 %, not 9 / 10.
    """
    collected = _run_kpi_generator(
        pv_power_in_watt=[10000.0, 0.0],
        load_power_in_watt=[0.0, 9000.0],
        battery_power_in_watt=[10000.0, -9000.0],
        battery_stored_increase_in_watt_hour=[9000.0, -9000.0],
        grid_import_and_export_in_kwh=(0.0, 0.0),
    )
    assert collected["Battery losses"]["value"] == pytest.approx(1.0, abs=1e-12)
    assert collected["Total electricity consumption"]["value"] == pytest.approx(10.0, abs=1e-12)
    assert collected[ElectricityRateKpiNames.SELF_SUFFICIENCY_RATE]["value"] == pytest.approx(100.0, abs=1e-12)
    assert collected[ElectricityRateKpiNames.SELF_CONSUMPTION_RATE]["value"] == pytest.approx(90.0, abs=1e-12)
    assert collected["Self-consumption rate according to solar htw berlin"]["value"] == pytest.approx(100.0, abs=1e-12)


@pytest.mark.parametrize(
    ("building", "rate_name"),
    [
        ("BUI1", ElectricityRateKpiNames.SELF_SUFFICIENCY_RATE),
        ("District", "Overall self-sufficiency according to solar htw berlin in district"),
    ],
)
def test_a_building_and_a_district_report_the_same_self_sufficiency(building: str, rate_name: str) -> None:
    """Catches a district rate that leaves out the battery losses, 40 % here, beside or in place of the right 50 %.

    Step 1: 5 kWh of PV go into the battery, which stores 4 kWh and loses 1 kWh. Step 2: the battery's 4 kWh and
    5 kWh from the grid cover the load of 9 kWh. Of 10 kWh consumed, losses included, 5 kWh are bought.
    """
    collected = _run_kpi_generator(
        pv_power_in_watt=[5000.0, 0.0],
        load_power_in_watt=[0.0, 9000.0],
        battery_power_in_watt=[5000.0, -4000.0],
        battery_stored_increase_in_watt_hour=[4000.0, -4000.0],
        grid_import_and_export_in_kwh=(5.0, 0.0),
        building=building,
    )
    assert collected["Total electricity consumption"]["value"] == pytest.approx(10.0, abs=1e-12)
    assert collected[rate_name]["value"] == pytest.approx(50.0, abs=1e-12)
    assert collected["Total energy self-suffiency rate"]["value"] == pytest.approx(50.0, abs=1e-12)
    rates_in_percent = [entry["value"] for name, entry in collected.items() if "self-suff" in name.lower()]
    assert rates_in_percent == pytest.approx([50.0] * len(rates_in_percent), abs=1e-12)


def test_the_self_sufficiency_has_no_value_without_an_electricity_meter() -> None:
    """Catches a run whose grid import is unknown reporting a number."""
    collected = _run_kpi_generator(
        pv_power_in_watt=[5000.0, 0.0],
        load_power_in_watt=[2000.0, 2000.0],
        battery_power_in_watt=[0.0, 0.0],
        battery_stored_increase_in_watt_hour=[0.0, 0.0],
        grid_import_and_export_in_kwh=None,
    )
    assert collected[ElectricityRateKpiNames.SELF_SUFFICIENCY_RATE]["value"] is None
    assert collected["Total energy self-suffiency rate"]["value"] is None

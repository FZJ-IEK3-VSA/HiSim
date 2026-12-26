"""Tests pinning the single electricity self-sufficiency KPI (hisim-self-sufficiency-kpis-d627).

Owner decision Q2 (Option B, 2026-12-26) retired ``Self-sufficiency rate of electricity`` — whose
numerator omitted battery losses while its denominator included them, creating up to a 14-point gap —
and retained only ``Self-sufficiency rate according to solar htw berlin``
(``100 * (1 - grid_import / total_consumption)``).
"""

from __future__ import annotations

from typing import List, Optional, Tuple

import pandas as pd
import pytest

from hisim.config import ComponentID, DisplayConfig
from hisim.contracts.kpi_structure import KpiEntry, KpiSource, KpiTagEnumClass
from hisim.contracts.run_record import ComponentOutputRecord, ComponentRunRecord, PostProcessingInput, RunParameters
from hisim.loadtypes import ComponentType, InandOutputType, LoadTypes, OutputAggregation, Units
from hisim.postprocessing.kpi_computation.compute_kpis import KpiGenerator
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base

RETIRED_KPI_NAME = "Self-sufficiency rate of electricity"
HTW_SELF_SUFFICIENCY_KPI_NAME = "Self-sufficiency rate according to solar htw berlin"


def _make_output(
    component_name: str,
    field_name: str,
    unit: Units,
    postprocessing_flag: Tuple[object, ...],
    global_index: int,
) -> ComponentOutputRecord:
    """Build a frozen component output record for a synthetic KPI run."""
    return ComponentOutputRecord(
        component_name=component_name,
        field_name=field_name,
        full_name=f"{component_name} # {field_name}",
        display_name=field_name,
        load_type=LoadTypes.ELECTRICITY,
        unit=unit,
        component_id=ComponentID(name=component_name),
        aggregation=OutputAggregation.MEAN,
        postprocessing_flag=postprocessing_flag,
        global_index=global_index,
    )


def _run_kpi_generator(
    pv_power_in_watt: List[float],
    load_power_in_watt: List[float],
    battery_power_in_watt: List[float],
    battery_stored_increase_in_watt_hour: List[float],
    grid_import_in_kwh: Optional[float],
    grid_export_in_kwh: Optional[float],
    seconds_per_timestep: int = 3600,
) -> KpiGenerator:
    """Run ``KpiGenerator`` on a synthetic PV + load + battery + optional meter run record."""
    sim_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    outputs = (
        _make_output("PVSystem", "ElectricityOutput", Units.WATT, (InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.PV), 0),
        _make_output("Household", "ElectricalPower", Units.WATT, (InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED,), 1),
        _make_output("Battery", "AcBatteryPowerUsed", Units.WATT, (InandOutputType.CHARGE_DISCHARGE, ComponentType.BATTERY), 2),
        _make_output("Battery", "StoredEnergyIncrease", Units.WATT_HOUR, (InandOutputType.STORED_ENERGY_INCREASE, ComponentType.BATTERY), 3),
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
    if grid_import_in_kwh is not None and grid_export_in_kwh is not None:
        meter_id = ComponentID(name="ElectricityMeter")
        meter_source = KpiSource.for_component(meter_id, DisplayConfig())
        meter_kpis = (
            KpiEntry(
                name="Total energy from grid",
                unit="kWh",
                value=grid_import_in_kwh,
                tag=KpiTagEnumClass.ELECTRICITY_METER,
                description="ElectricityMeter",
                source=meter_source,
                name_of_source_component="ElectricityMeter",
            ),
            KpiEntry(
                name="Total energy to grid",
                unit="kWh",
                value=grid_export_in_kwh,
                tag=KpiTagEnumClass.ELECTRICITY_METER,
                description="ElectricityMeter",
                source=meter_source,
                name_of_source_component="ElectricityMeter",
            ),
        )
        components.append(
            ComponentRunRecord(
                component_name="ElectricityMeter",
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
    return KpiGenerator(post_processing_data_transfer=ppdt, building_objects_in_district_list=["BUI1"])


def test_retired_self_sufficiency_kpi_is_not_emitted_with_or_without_production() -> None:
    """Catches ``Self-sufficiency rate of electricity`` reappearing when production is positive or zero."""
    with_production = _run_kpi_generator(
        pv_power_in_watt=[5000.0, 0.0],
        load_power_in_watt=[2000.0, 2000.0],
        battery_power_in_watt=[0.0, 0.0],
        battery_stored_increase_in_watt_hour=[0.0, 0.0],
        grid_import_in_kwh=2.0,
        grid_export_in_kwh=3.0,
    )
    without_production = _run_kpi_generator(
        pv_power_in_watt=[0.0, 0.0],
        load_power_in_watt=[2000.0, 2000.0],
        battery_power_in_watt=[0.0, 0.0],
        battery_stored_increase_in_watt_hour=[0.0, 0.0],
        grid_import_in_kwh=4.0,
        grid_export_in_kwh=0.0,
    )

    for generator in (with_production, without_production):
        collected = generator.kpi_collection_dict_unsorted["BUI1"]
        assert RETIRED_KPI_NAME not in collected
        assert HTW_SELF_SUFFICIENCY_KPI_NAME in collected
        assert "Self-consumption of electricity" in collected
        assert "Self-consumption rate of electricity" in collected
        assert "Grid injection of electricity" in collected


def test_htw_self_sufficiency_has_matching_numerator_and_denominator_with_battery_losses() -> None:
    """Catches battery-loss numerator/denominator mismatch in self-sufficiency.

    Step 1: PV produces 10 kW, load is 0 kW, battery charges 10 kW while stored energy rises 9 kWh (1 kWh lost).
    Step 2: PV produces 0 kW, load is 9 kW, battery discharges 9 kW (stored energy drops 9 kWh).
    Grid import is 0 kWh and total consumption (including 1 kWh battery loss) is 10 kWh, so HTW Berlin
    self-sufficiency is ``100 * (1 - 0 / 10) = 100 %`` (the retired KPI reported ``9 / 10 = 90 %``).
    """
    full_autarky = _run_kpi_generator(
        pv_power_in_watt=[10000.0, 0.0],
        load_power_in_watt=[0.0, 9000.0],
        battery_power_in_watt=[10000.0, -9000.0],
        battery_stored_increase_in_watt_hour=[9000.0, -9000.0],
        grid_import_in_kwh=0.0,
        grid_export_in_kwh=0.0,
    )
    collected_full = full_autarky.kpi_collection_dict_unsorted["BUI1"]
    assert RETIRED_KPI_NAME not in collected_full
    assert collected_full["Battery losses"]["value"] == pytest.approx(1.0, abs=1e-12)
    assert collected_full["Total electricity consumption"]["value"] == pytest.approx(10.0, abs=1e-12)
    assert collected_full[HTW_SELF_SUFFICIENCY_KPI_NAME]["value"] == pytest.approx(100.0, abs=1e-12)
    assert collected_full["Self-consumption rate of electricity"]["value"] == pytest.approx(90.0, abs=1e-12)
    assert collected_full["Self-consumption rate according to solar htw berlin"]["value"] == pytest.approx(100.0, abs=1e-12)

    # Partial grid import with battery losses: 5 kWh PV -> battery (4 kWh stored, 1 kWh loss);
    # step 2 load = 9 kWh covered by 4 kWh battery discharge + 5 kWh grid import.
    # Total consumption = 9 + 1 = 10 kWh; HTW self-sufficiency = 100 * (1 - 5 / 10) = 50 % (retired was 40 %).
    partial_autarky = _run_kpi_generator(
        pv_power_in_watt=[5000.0, 0.0],
        load_power_in_watt=[0.0, 9000.0],
        battery_power_in_watt=[5000.0, -4000.0],
        battery_stored_increase_in_watt_hour=[4000.0, -4000.0],
        grid_import_in_kwh=5.0,
        grid_export_in_kwh=0.0,
    )
    collected_partial = partial_autarky.kpi_collection_dict_unsorted["BUI1"]
    total_consumption_in_kwh = collected_partial["Total electricity consumption"]["value"]
    expected_htw_in_percent = 100.0 * (1.0 - 5.0 / total_consumption_in_kwh)
    assert RETIRED_KPI_NAME not in collected_partial
    assert total_consumption_in_kwh == pytest.approx(10.0, abs=1e-12)
    assert collected_partial[HTW_SELF_SUFFICIENCY_KPI_NAME]["value"] == pytest.approx(expected_htw_in_percent, abs=1e-12)
    assert collected_partial[HTW_SELF_SUFFICIENCY_KPI_NAME]["value"] == pytest.approx(50.0, abs=1e-12)
    assert collected_partial["Total energy self-suffiency rate"]["value"] == pytest.approx(50.0, abs=1e-12)


def test_htw_self_sufficiency_is_none_without_electricity_meter() -> None:
    """Catches missing electricity meter fabricating a numeric self-sufficiency rate."""
    meterless = _run_kpi_generator(
        pv_power_in_watt=[5000.0, 0.0],
        load_power_in_watt=[2000.0, 2000.0],
        battery_power_in_watt=[0.0, 0.0],
        battery_stored_increase_in_watt_hour=[0.0, 0.0],
        grid_import_in_kwh=None,
        grid_export_in_kwh=None,
    )
    collected = meterless.kpi_collection_dict_unsorted["BUI1"]
    assert RETIRED_KPI_NAME not in collected
    assert collected[HTW_SELF_SUFFICIENCY_KPI_NAME]["value"] is None
    assert collected["Total energy self-suffiency rate"]["value"] is None

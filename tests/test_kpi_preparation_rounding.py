"""Tests for unrounded electricity KPIs and negative production accounting."""

from typing import Optional

import pandas as pd
import pytest

from hisim.component import ComponentOutput
from hisim.config import ComponentID
from hisim.loadtypes import ComponentType, InandOutputType, LoadTypes, Units
from hisim.postprocessing.kpi_computation.kpi_preparation import KpiPreparation
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters
from tests.test_kpi_preparation import _bare_preparation


class TestElectricityKpisKeepTheirUnroundedEnergy:
    """The general electricity KPIs keep the computed energy unrounded; only the report rounds for display."""

    @pytest.mark.base
    def test_the_electricity_totals_are_stored_unrounded(self) -> None:
        """Catches rounding the general electricity KPIs to 0.1 kWh, which made grid import exceed consumption.

        One hour at 60 s steps of 10,824 W is 10.824 kWh. Rounded to 0.1 kWh it stored 10.8 kWh while the
        electricity meter reported the unrounded 10.824 kWh from the grid.
        """
        building = "District"
        preparation = _bare_preparation(building)
        preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        frame = pd.DataFrame(
            {
                "total_consumption": [10824.0],
                "building_consumption": [5432.0],
                "total_production": [10824.0],
                "building_production": [2468.0],
                "pv_production": [1234.0],
                "windturbine_production": [432.1],
                "battery_charge": [0.0],
                "battery_discharge": [0.0],
                "battery_stored_energy_increase_in_watt_hour": [0.0],
            }
        )

        returned = preparation.compute_electricity_consumption_and_production_and_battery_kpis(
            result_dataframe=frame, building_objects_in_district=building, kpi_tag=KpiTagEnumClass.GENERAL
        )

        assert returned == pytest.approx((10.824, 10.824, 1.234, 0.4321, 2.468), rel=1e-12)
        collected = preparation.kpi_collection_dict_unsorted[building]
        assert collected["Total electricity consumption"]["value"] == pytest.approx(10.824, rel=1e-12)
        assert collected["Total building electricity consumption"]["value"] == pytest.approx(5.432, rel=1e-12)
        assert collected["Total electricity production"]["value"] == pytest.approx(10.824, rel=1e-12)
        assert collected["PV production"]["value"] == pytest.approx(1.234, rel=1e-12)
        assert collected["Windturbine production"]["value"] == pytest.approx(0.4321, rel=1e-12)
        assert collected["Building production"]["value"] == pytest.approx(2.468, rel=1e-12)

    @pytest.mark.base
    def test_the_relative_grid_demand_divides_the_unrounded_energies(self) -> None:
        """Catches rounding both sides to 0.1 kWh before dividing, which reported 99.07 % for 10.7 of 10.824 kWh.

        It also catches a tiny floating-point excess of a meter reading equal to the consumption being refused, and
        keeps a real excess above 100 % refused.
        """
        preparation = _bare_preparation("BUI1")

        relative = preparation.compute_relative_electricity_demand(
            total_electricity_consumption_in_kilowatt_hour=10.824,
            electricity_from_grid_in_kilowatt_hour=10.7,
            building_objects_in_district="BUI1",
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        assert relative == pytest.approx(10.7 / 10.824 * 100, rel=1e-12)

        equal = preparation.compute_relative_electricity_demand(
            total_electricity_consumption_in_kilowatt_hour=10.824,
            electricity_from_grid_in_kilowatt_hour=10.824 * (1 + 1e-15),
            building_objects_in_district="BUI1",
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        assert equal == 100.0

        with pytest.raises(ValueError, match="should not be over 100 %"):
            preparation.compute_relative_electricity_demand(
                total_electricity_consumption_in_kilowatt_hour=10.824,
                electricity_from_grid_in_kilowatt_hour=10.83,
                building_objects_in_district="BUI1",
                kpi_tag=KpiTagEnumClass.GENERAL,
            )

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("part_in_kwh", "consumption_in_kwh", "expected_in_percent"),
        [
            (10.7, 10.824, 98.8544),
            (0.0, 10.824, 0.0),
            (10.824 * (1 + 5e-10), 10.824, 100.0),
            (0.0, 0.0, None),
            (1e-12, 0.0, None),
        ],
    )
    def test_a_share_of_the_consumption_is_at_most_100_percent(
        self, part_in_kwh: float, consumption_in_kwh: float, expected_in_percent: Optional[float]
    ) -> None:
        """Catches a share over 100 % from the last digits of two sums, and a division by a consumption of 0 kWh."""
        share = KpiPreparation.share_of_consumption_in_percent(part_in_kwh, consumption_in_kwh, name="share")
        assert share == (None if expected_in_percent is None else pytest.approx(expected_in_percent, abs=1e-4))
        assert share is None or share <= 100.0

    @pytest.mark.base
    @pytest.mark.parametrize(("part_in_kwh", "consumption_in_kwh"), [(10.83, 10.824), (0.03, 0.0), (1e6 + 0.01, 1e6)])
    def test_a_part_beyond_the_consumption_is_refused(self, part_in_kwh: float, consumption_in_kwh: float) -> None:
        """Catches a run that buys 0.03 kWh and counts no consumer ending in a ZeroDivisionError without a reason."""
        with pytest.raises(ValueError, match="share should not be over 100 %.*A consumer is missing"):
            KpiPreparation.share_of_consumption_in_percent(part_in_kwh, consumption_in_kwh, name="share")

    @pytest.mark.base
    def test_electricity_bought_without_a_consumer_is_refused_by_name(self) -> None:
        """Catches the relative grid demand dividing by a consumption of 0 kWh."""
        with pytest.raises(ValueError, match="relative electricity demand from the grid should not be over 100 %"):
            _bare_preparation("BUI1").compute_relative_electricity_demand(
                total_electricity_consumption_in_kilowatt_hour=0.0,
                electricity_from_grid_in_kilowatt_hour=0.03,
                building_objects_in_district="BUI1",
                kpi_tag=KpiTagEnumClass.GENERAL,
            )

    @pytest.mark.base
    def test_a_grid_import_beyond_the_consumption_is_refused(self) -> None:
        """Catches the bound hiding a grid import that exceeds the consumption by even 0.01 kWh."""
        preparation = _bare_preparation("BUI1")

        with pytest.raises(ValueError, match="should not be over 100 %"):
            preparation.compute_relative_electricity_demand(
                total_electricity_consumption_in_kilowatt_hour=9.99,
                electricity_from_grid_in_kilowatt_hour=10.0,
                building_objects_in_district="BUI1",
                kpi_tag=KpiTagEnumClass.GENERAL,
            )

    @pytest.mark.base
    def test_a_grid_import_within_float_noise_of_consumption_gives_zero_htw_self_sufficiency(self) -> None:
        """Catches a grid-only run failing on a few ULPs of summation noise above 100 % relative demand."""
        preparation = _bare_preparation("BUI1")

        relative = preparation.compute_relative_electricity_demand(
            total_electricity_consumption_in_kilowatt_hour=10.0 * (1 - 1e-15),
            electricity_from_grid_in_kilowatt_hour=10.0,
            building_objects_in_district="BUI1",
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        preparation.compute_self_sufficiency_according_to_solar_htw_berlin(
            relative_electricity_demand_in_percent=relative,
            building_objects_in_district="BUI1",
            kpi_tag=KpiTagEnumClass.GENERAL,
        )

        assert relative == 100.0
        assert preparation.kpi_collection_dict_unsorted["BUI1"][
            "Self-sufficiency rate according to solar htw berlin"
        ]["value"] == 0.0

    @pytest.mark.base
    def test_a_sub_tenth_kwh_balance_is_not_treated_as_zero(self) -> None:
        """Catches rounding the relative-demand operands to 0.1 kWh and losing a small run's balance."""
        preparation = _bare_preparation("BUI1")

        relative = preparation.compute_relative_electricity_demand(
            total_electricity_consumption_in_kilowatt_hour=0.04,
            electricity_from_grid_in_kilowatt_hour=0.03,
            building_objects_in_district="BUI1",
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        assert relative == pytest.approx(75.0)

        empty = preparation.compute_relative_electricity_demand(
            total_electricity_consumption_in_kilowatt_hour=0.0,
            electricity_from_grid_in_kilowatt_hour=0.0,
            building_objects_in_district="BUI1",
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        assert empty is None


class TestANegativeProductionIsConsumption:
    """A producer's negative output, such as a PV inverter's draw at night, counts as consumption in the KPIs."""

    @pytest.mark.base
    def test_the_night_draw_of_a_pv_system_counts_as_consumption_and_not_as_injection(self) -> None:
        """Catches the KPI filter clipping a producer's negative output away, which the meter nets and the KPIs dropped.

        Two steps of one hour: a PV system producing 10,000 W and then drawing 100 W at night, a wind turbine drawing
        50 W at night, a household of 2,000 W, and a battery discharging 2,150 W at night (stored energy drops
        2,150 Wh, zero loss). The meter sees 8.0 kWh export in step 1 and 0 kWh at night because the battery covers
        the household and both producer draws. The real KPI methods must book 4.15 kWh total consumption (vs 4.0 if
        producer draws were clipped) and 8.0 kWh grid injection (vs 8.15 if clipped).
        """
        pv = ComponentOutput(
            object_name="PVSystem",
            field_name="ElectricityOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.PV],
            component_id=ComponentID(name="PVSystem"),
        )
        wind = ComponentOutput(
            object_name="WindTurbine",
            field_name="ElectricityOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.WINDTURBINE],
            component_id=ComponentID(name="WindTurbine"),
        )
        household = ComponentOutput(
            object_name="Household",
            field_name="ElectricalPowerConsumption",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            component_id=ComponentID(name="Household"),
        )
        battery_power = ComponentOutput(
            object_name="Battery",
            field_name="AcBatteryPowerUsed",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.CHARGE_DISCHARGE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        battery_stored = ComponentOutput(
            object_name="Battery",
            field_name="StoredEnergyIncrease",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            postprocessing_flag=[InandOutputType.STORED_ENERGY_INCREASE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        building = pv.building_label
        preparation = _bare_preparation(building)
        preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        frame = pd.DataFrame(
            {
                0: [10000.0, -100.0],
                1: [0.0, -50.0],
                2: [2000.0, 2000.0],
                3: [0.0, -2150.0],
                4: [0.0, -2150.0],
            }
        )

        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=[pv, wind, household, battery_power, battery_stored],
            results=frame,
            building_objects_in_district=building,
        )

        assert list(filtered["total_production"]) == [10000.0, 0.0]
        assert list(filtered["pv_production"]) == [10000.0, 0.0]
        assert list(filtered["total_consumption"]) == [2000.0, 2150.0]
        assert list(filtered["battery_discharge"]) == [0.0, 2150.0]

        (
            total_consumption_kwh,
            _building_consumption_kwh,
            total_production_kwh,
            _battery_charge_kwh,
            _battery_discharge_kwh,
        ) = preparation.compute_electricity_consumption_and_production_and_battery_kpis(
            result_dataframe=filtered,
            building_objects_in_district=building,
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        preparation.compute_self_consumption_and_injection(
            result_dataframe=filtered,
            electricity_production_in_kilowatt_hour=total_production_kwh,
            building_objects_in_district=building,
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        relative_demand = preparation.compute_relative_electricity_demand(
            total_electricity_consumption_in_kilowatt_hour=total_consumption_kwh,
            electricity_from_grid_in_kilowatt_hour=0.0,
            building_objects_in_district=building,
            kpi_tag=KpiTagEnumClass.GENERAL,
        )
        preparation.compute_self_sufficiency_according_to_solar_htw_berlin(
            relative_electricity_demand_in_percent=relative_demand,
            building_objects_in_district=building,
            kpi_tag=KpiTagEnumClass.GENERAL,
        )

        collected = preparation.kpi_collection_dict_unsorted[building]
        assert collected["Total electricity consumption"]["value"] == pytest.approx(4.15, abs=1e-9)
        assert collected["Grid injection of electricity"]["value"] == pytest.approx(8.0, abs=1e-9)
        assert collected["Self-consumption of electricity"]["value"] == pytest.approx(4.15, abs=1e-9)
        assert collected["Self-sufficiency rate according to solar htw berlin"]["value"] == pytest.approx(100.0, abs=1e-9)
        assert "Self-sufficiency rate of electricity" not in collected

    @pytest.mark.base
    def test_negative_building_production_also_counts_in_building_consumption(self) -> None:
        """Catches district-level building_consumption dropping negative BUILDINGS production while total_consumption adds it."""
        building_surplus = ComponentOutput(
            object_name="DistrictMeter",
            field_name="SurplusUnusedFromBuildingEMSOutput",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_PRODUCTION, ComponentType.BUILDINGS],
            component_id=ComponentID(name="DistrictMeter"),
        )
        building_load = ComponentOutput(
            object_name="DistrictMeter",
            field_name="BuildingLoad",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED, ComponentType.BUILDINGS],
            component_id=ComponentID(name="DistrictMeter"),
        )
        building = building_surplus.building_label
        preparation = _bare_preparation(building)
        preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        frame = pd.DataFrame({0: [500.0, -25.0], 1: [100.0, 100.0]})

        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=[building_surplus, building_load],
            results=frame,
            building_objects_in_district=building,
        )

        assert list(filtered["building_production"]) == [500.0, 0.0]
        assert list(filtered["building_consumption"]) == [100.0, 125.0]

    @pytest.mark.base
    def test_unpaired_battery_standby_is_refused_and_battery_charge_never_goes_negative(self) -> None:
        """Catches STANDBY_CONSUMPTION without CHARGE_DISCHARGE, or standby exceeding positive charging power."""
        standby_only = ComponentOutput(
            object_name="OrphanBattery",
            field_name="StandbyPowerInWatt",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.STANDBY_CONSUMPTION, ComponentType.BATTERY],
            component_id=ComponentID(name="OrphanBattery"),
        )
        building = standby_only.building_label
        preparation = _bare_preparation(building)
        preparation.simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        with pytest.raises(ValueError, match="OrphanBattery"):
            preparation.filter_results_according_to_postprocessing_flags(
                all_outputs=[standby_only],
                results=pd.DataFrame({0: [16.0]}),
                building_objects_in_district=building,
            )

        charge = ComponentOutput(
            object_name="Battery",
            field_name="AcBatteryPowerUsed",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.CHARGE_DISCHARGE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        stored = ComponentOutput(
            object_name="Battery",
            field_name="StoredEnergyIncrease",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            postprocessing_flag=[InandOutputType.STORED_ENERGY_INCREASE, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        standby = ComponentOutput(
            object_name="Battery",
            field_name="StandbyPowerInWatt",
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.STANDBY_CONSUMPTION, ComponentType.BATTERY],
            component_id=ComponentID(name="Battery"),
        )
        filtered = preparation.filter_results_according_to_postprocessing_flags(
            all_outputs=[charge, stored, standby],
            results=pd.DataFrame({0: [10.0], 1: [0.0], 2: [16.0]}),
            building_objects_in_district=building,
        )
        assert list(filtered["battery_charge"]) == [0.0]

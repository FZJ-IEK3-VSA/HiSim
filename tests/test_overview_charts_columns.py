"""Unit tests for how the overview charts find and convert the result columns."""

from __future__ import annotations

from typing import Dict, List

import numpy as np
import pandas as pd
import pytest

from hisim import loadtypes as lt, log
from hisim.contracts.run_record import ComponentOutputRecord
from hisim.postprocessing.overview_charts import columns

pytestmark = pytest.mark.base


def _frame(values: Dict[str, float]) -> pd.DataFrame:
    """Return two hourly rows that hold the given value in each column."""
    return pd.DataFrame(values, index=pd.date_range("2021-01-01", periods=2, freq="60min"))


def _first(series: pd.Series | None) -> float | None:
    """Return the first value of a series, or None without one."""
    return None if series is None else float(series.iloc[0])


def test_the_header_of_a_result_column_is_taken_apart() -> None:
    """The header the simulator writes gives its four parts back; a header of another form is a field name alone."""
    header = ComponentOutputRecord.column_header("roof-PV", "ElectricityOutput", lt.LoadTypes.ELECTRICITY, lt.Units.WATT)
    assert columns.parse_column_name(header) == columns.ParsedColumn(header, "roof-PV", "ElectricityOutput", "Electricity", "W")
    assert columns.parse_column_name("no header") == columns.ParsedColumn("no header", "", "no header", "", "")


def test_units_are_converted_by_the_header_and_others_refused() -> None:
    """Powers and energies are converted; any other unit, or none, is an error and not a power in W."""
    one = pd.Series([3000.0])
    assert _first(columns.convert_power_to_kw(one, "a - b [Electricity - W]")) == pytest.approx(3.0)
    assert _first(columns.convert_power_to_kw(one, "a - b [Electricity - kW]")) == pytest.approx(3000.0)
    for unit, expected in (("Wh", 3.0), ("kWh", 3000.0), ("kJ", 3000.0 / 3600.0), ("W", 0.75), ("kW", 750.0)):
        assert _first(columns.convert_energy_to_kwh(one, f"a - b [Electricity - {unit}]", 0.25)) == pytest.approx(expected)
    with pytest.raises(ValueError, match="its unit is"):
        columns.convert_power_to_kw(one, "a - b [Electricity - J]")
    for header in ("a - b [Any - %]", "b"):
        with pytest.raises(ValueError, match="its unit is"):
            columns.convert_power_to_kw(one, header)
        with pytest.raises(ValueError, match="its unit is"):
            columns.convert_energy_to_kwh(one, header, 0.25)


def test_a_cell_that_is_no_number_is_an_error() -> None:
    """A text in a result column raises instead of becoming a gap."""
    with pytest.raises(ValueError):
        columns.numeric_series(pd.Series(["1.0", "n/a"]))


def test_a_value_that_is_not_finite_is_refused_by_name() -> None:
    """A gap and an infinite value are errors that name their series; a series the run does not have is none."""
    whole = pd.Series([1.0, 2.0])
    columns.refuse_not_finite({"load": whole, "household": None})
    with pytest.raises(ValueError, match="not finite in export, import."):
        columns.refuse_not_finite({"load": whole, "export": pd.Series([1.0, np.nan]), "import": pd.Series([np.inf, 1.0])})


def test_pv_arrays_are_summed_and_nothing_else_is_taken_for_pv() -> None:
    """Two arrays in W and kW add up; the simple heat pump also has an ElectricityOutput, which is what it consumes."""
    frame = _frame({"east-PVSystem - ElectricityOutput [Electricity - W]": 500.0, "west-PVSystem - ElectricityOutput [Electricity - kW]": 2.0})
    assert _first(columns.get_pv_output_in_kw(frame)) == pytest.approx(2.5)
    night = _frame({"PVSouth - ElectricityOutput [Electricity - W]": -10.0, "PVWest - ElectricityOutput [Electricity - kW]": 0.5})
    assert list(columns.powers_in_watt(night, list(night.columns)).iloc[0]) == [-10.0, 500.0]
    assert _first(columns.get_pv_output_in_kw(night)) == pytest.approx(0.5)
    assert columns.get_pv_output_in_kw(_frame({"HeatPump - ElectricityOutput [Electricity - W]": 500.0})) is None


def test_household_electricity_is_not_the_air_conditioners() -> None:
    """Without a household there is no household electricity, whatever else consumes some."""
    frame = _frame({"AirConditioner - ElectricalPowerConsumption [Electricity - W]": 900.0})
    assert columns.get_household_elec_in_kw(frame) is None
    frame["Household - ElectricalPowerConsumption [Electricity - W]"] = 400.0
    assert _first(columns.get_household_elec_in_kw(frame)) == pytest.approx(0.4)


def test_state_of_charge_is_the_house_batterys_in_percent(monkeypatch: pytest.MonkeyPatch) -> None:
    """The component that is charged is the battery, whatever its name; a share becomes percent; a second battery is named in the log."""
    warnings: List[str] = []
    monkeypatch.setattr(log, "warning", warnings.append)
    others = {"CarBattery - StateOfCharge [Any - -]": 0.9, "PTXController - StateOfCharge [Any - -]": 0.8}
    assert columns.get_battery_soc_in_percent(_frame(others)) is None

    def soc_in_percent(name: str, unit: str) -> float | None:
        battery = {f"{name} - StateOfCharge [Any - {unit}]": 0.5, f"{name} - ChargingPower [Electricity - W]": 100.0}
        return _first(columns.get_battery_soc_in_percent(_frame({**others, **battery})))

    assert [soc_in_percent(name, "-") for name in ("Battery", "DeviceStorage")] == pytest.approx([50.0, 50.0])
    assert soc_in_percent("Battery", "%") == pytest.approx(0.5)
    with pytest.raises(ValueError, match="its unit is 'kWh'"):
        soc_in_percent("Battery", "kWh")
    assert not warnings
    frame = _frame({"Battery1 - StateOfCharge [Any - -]": 0.1, "Battery2 - StateOfCharge [Any - -]": 0.2})
    frame[["Battery1 - ChargingPower [Electricity - W]", "Battery2 - ChargingPower [Electricity - W]"]] = 100.0
    two = columns.get_battery_soc_in_percent(frame)
    assert two is not None and two.name == "Battery1 - StateOfCharge [Any - -]"
    assert len(warnings) == 1 and "Battery2" in warnings[0]


def test_the_energy_managers_raise_is_the_larger_of_the_two_storages() -> None:
    """8 K for one storage and 3 K for the other are 8 K; a night setback of the room is not a raise of a storage."""
    frame = _frame(
        {
            "EMS - SpaceHeatingWaterStorageTemperatureModifier [Temperature - °C]": 8.0,
            "EMS - DomesticHotWaterStorageTemperatureModifier [Temperature - °C]": 3.0,
        }
    )
    assert _first(columns.get_ems_temp_shift_in_kelvin(frame)) == pytest.approx(8.0)
    assert columns.get_ems_temp_shift_in_kelvin(_frame({"NightSetback - BuildingTemperatureModifierInKelvin [Temperature - K]": -2.0})) is None


def test_the_emitter_inlet_is_the_water_behind_the_mixing_valve() -> None:
    """The effective supply is taken and never the water in front of the valve, and only a column in °C."""
    frame = _frame(
        {
            "hds-HeatDistribution - WaterTemperatureInlet [Temperature - °C]": 50.0,
            "hds-HeatDistribution - EffectiveSupplyTemperatureInCelsius [Temperature - °C]": 40.0,
        }
    )
    assert _first(columns.get_emitter_inlet_temp_in_celsius(frame)) == pytest.approx(40.0)
    assert columns.get_emitter_inlet_temp_in_celsius(frame.iloc[:, :1]) is None
    assert columns.get_indoor_air_temp_in_celsius(_frame({"Building - TemperatureIndoorAir [Temperature - K]": 294.0})) is None


def test_the_emitters_flow_is_found_whatever_the_component_is_called() -> None:
    """The output's name is unique to the heat distribution system; a column in another unit is not taken."""
    assert _first(columns.get_emitter_mass_flow_in_kg_per_second(_frame({"Loop - WaterMassFlowHDS [WarmWater - kg/s]": 0.2}))) == pytest.approx(0.2)
    assert columns.get_emitter_mass_flow_in_kg_per_second(_frame({"Loop - WaterMassFlowHDS [WarmWater - L]": 0.2})) is None


def test_the_flow_and_the_return_of_a_named_system_are_its_own() -> None:
    """With two systems the first is taken unless one is named, whatever its name looks like."""
    frame = _frame(
        {
            "hds - WaterMassFlowHDS [WarmWater - kg/s]": 0.2,
            "Loop - WaterMassFlowHDS [WarmWater - kg/s]": 0.3,
            "hds - WaterTemperatureOutput [Temperature - °C]": 28.0,
            "Loop - WaterTemperatureOutput [Temperature - °C]": 31.0,
        }
    )
    assert _first(columns.get_emitter_mass_flow_in_kg_per_second(frame, component_names=("Loop",))) == pytest.approx(0.3)
    assert _first(columns.get_emitter_return_temp_in_celsius(frame, component_names=("Loop",))) == pytest.approx(31.0)
    assert _first(columns.get_emitter_return_temp_in_celsius(frame)) == pytest.approx(28.0)


def test_the_buffer_is_not_the_hot_water_tank() -> None:
    """A ``SimpleHotWaterStorage`` stores heating water, so its temperature is not the tank's."""
    frame = _frame({"SimpleHotWaterStorage - WaterTemperatureAtEndOfStepInCelsius [Temperature - °C]": 35.0})
    assert columns.get_dhw_tank_temp_in_celsius(frame) is None
    frame["DHWStorage - WaterTemperatureAtEndOfStepInCelsius [Temperature - °C]"] = 55.0
    assert _first(columns.get_dhw_tank_temp_in_celsius(frame)) == pytest.approx(55.0)


def test_grid_power_comes_from_the_energy_where_no_power_is_published() -> None:
    """500 Wh in a quarter of an hour are 2 kW; the net is export minus import."""
    frame = _frame({"Meter - ElectricityToGrid [Electricity - Wh]": 500.0, "Meter - ElectricityFromGrid [Electricity - Wh]": 100.0})
    assert _first(columns.get_grid_export_in_kw(frame, 0.25)) == pytest.approx(2.0)
    assert _first(columns.get_signed_net_grid_in_kw(frame, 0.25)) == pytest.approx(1.6)
    frame["Meter - ElectricityToGridInWatt [Electricity - W]"] = 3000.0
    assert _first(columns.get_grid_export_in_kw(frame, 0.25)) == pytest.approx(3.0)


@pytest.mark.parametrize(
    "space_heating, hot_water",
    [
        ("GasBoiler - ThermalOutputPowerSh [Heating - W]", "GasBoiler - ThermalOutputPowerDhw [Heating - W]"),
        ("DistrictHeating - ThermalOutputShPower [Heating - W]", "DistrictHeating - ThermalOutputDhwPower [Heating - W]"),
        ("CHP - ThermalPowerOutputBuilding [Heating - W]", "CHP - ThermalPowerOutputDHW [Heating - W]"),
    ],
)
def test_every_heat_generator_gives_its_space_heating_and_hot_water(space_heating: str, hot_water: str) -> None:
    """Boilers, district heating and CHP units name their two outputs differently; all count into the total."""
    generator = columns.get_thermal_generator_series(_frame({space_heating: 5000.0, hot_water: 2000.0}))
    assert generator is not None and generator.label == "Heat Generator"
    assert _first(generator.thermal_sh_in_kw) == pytest.approx(5.0)
    assert _first(generator.thermal_dhw_in_kw) == pytest.approx(2.0)
    assert _first(generator.thermal_total_in_kw) == pytest.approx(7.0)


def test_heat_that_is_not_divided_counts_into_the_total_alone() -> None:
    """A fuel cell's 1 kW beside a boiler's 5 kW of space heating are 6 kW in total and still 5 kW of space heating."""
    generator = columns.get_thermal_generator_series(
        _frame({"GasBoiler - ThermalOutputPowerSh [Heating - W]": 5000.0, "FuelCell - ThermalOutputPower [Heating - W]": 1000.0})
    )
    assert generator is not None and generator.thermal_dhw_in_kw is None
    assert (_first(generator.thermal_sh_in_kw), _first(generator.thermal_total_in_kw)) == pytest.approx((5.0, 6.0))
    assert _first(generator.undivided_in_kw) == pytest.approx(1.0)
    alone = columns.get_thermal_generator_series(_frame({"FuelCell - ThermalOutputPower [Heating - W]": 1000.0}))
    assert alone is not None and _first(alone.undivided_in_kw) == pytest.approx(1.0)


def test_the_simple_heat_pump_is_a_heat_pump_that_may_cool() -> None:
    """Its heating and the electricity for it are taken; a step in which it cools has neither."""
    frame = _frame({"HeatPump - Heating [Heating - W]": 4000.0, "HeatPump - ElectricityOutput [Electricity - W]": 1000.0})
    frame.iloc[1] = [0.0, 700.0]
    simple = columns.get_thermal_generator_series(frame)
    assert simple is not None and simple.label == "Heat Pump"
    for heat in (simple.thermal_sh_in_kw, simple.thermal_total_in_kw):
        assert heat is not None and heat.tolist() == [4.0, 0.0]
    assert simple.elec_total_in_kw is not None and simple.elec_total_in_kw.tolist() == [1.0, 0.0]
    assert columns.get_thermal_generator_series(_frame({"AirConditioner - Heating [Heating - W]": 4000.0})) is None


def test_the_heat_pumps_series_are_found() -> None:
    """The heat pump's outputs are taken; its electricity is the total it publishes and the sum of its two parts without one."""
    frame = _frame(
        {
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": 6000.0,
            "heating-HeatPump - ElectricalInputPowerSH [Electricity - W]": 1500.0,
            "heating-HeatPump - ElectricalInputPowerDHW [Electricity - W]": 500.0,
        }
    )
    generator = columns.get_thermal_generator_series(frame)
    assert generator is not None and generator.label == "Heat Pump"
    assert _first(generator.thermal_total_in_kw) == pytest.approx(6.0)
    assert _first(generator.elec_total_in_kw) == pytest.approx(2.0)
    frame["heating-HeatPump - ElectricalInputPowerTotalHeatpump [Electricity - W]"] = 2100.0
    with_total = columns.get_thermal_generator_series(frame)
    assert with_total is not None and _first(with_total.elec_total_in_kw) == pytest.approx(2.1)
    assert columns.get_thermal_generator_series(_frame({"Building - ThermalPowerDelivered [Heating - W]": 4000.0})) is None


def test_the_backup_rod_is_divided_like_the_heat() -> None:
    """2 kW of the rod go to the uses like 6 and 2 kW of heat; heat taken out of the rooms' circuit counts as none."""
    for_rooms, for_hot_water = columns.divide_rod_electricity(np.array([2.0, 1.0, 1.0]), np.array([6.0, -3.0, 0.0]), np.array([2.0, 4.0, 0.0]))
    np.testing.assert_allclose(for_rooms, [1.5, 0.0, 0.0])
    np.testing.assert_allclose(for_hot_water, [0.5, 1.0, 0.0])


def test_the_set_temperature_of_the_comfort_kpis_follows_a_setback_but_no_raise() -> None:
    """Configured 20 °C are 16 °C in a setback and 20 °C in a raise; a missing value stays missing."""
    of_step = "Building - SetHeatingTemperatureOfStepInCelsius [Temperature - °C]"
    configured = "RoomThermostat - SetHeatingTemperatureInCelsius [Temperature - °C]"
    results = pd.DataFrame({of_step: [20.0, 16.0, 22.0, np.nan], configured: 20.0})
    set_temp = columns.get_heating_set_temp_of_comfort_kpis_in_celsius(results)
    assert set_temp is not None
    np.testing.assert_array_equal(set_temp, [20.0, 16.0, 20.0, np.nan])
    assert columns.get_heating_set_temp_of_comfort_kpis_in_celsius(results[[]]) is None

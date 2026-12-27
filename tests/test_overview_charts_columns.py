"""Unit tests for how the overview charts find and convert the result columns."""

from __future__ import annotations

from typing import Dict, List

import numpy as np
import pandas as pd
import pytest

from hisim import log
from hisim.postprocessing.overview_charts import columns

pytestmark = pytest.mark.base


def _frame(values: Dict[str, float]) -> pd.DataFrame:
    """Return two hourly rows that hold the given value in each column."""
    return pd.DataFrame(values, index=pd.date_range("2021-01-01", periods=2, freq="60min"))


def _first(series: pd.Series | None) -> float | None:
    """Return the first value of a series, or None without one."""
    return None if series is None else float(series.iloc[0])


def test_units_are_converted_by_the_header_and_others_refused() -> None:
    """W, kW, Wh and kWh are converted; any other unit, or none, is an error and not a power in W."""
    one = pd.Series([3000.0])
    assert _first(columns.convert_power_to_kw(one, "a - b [Electricity - W]")) == pytest.approx(3.0)
    assert _first(columns.convert_power_to_kw(one, "a - b [Electricity - kW]")) == pytest.approx(3000.0)
    for unit, expected in (("Wh", 3.0), ("kWh", 3000.0), ("W", 0.75), ("kW", 750.0)):
        assert _first(columns.convert_energy_to_kwh(one, f"a - b [Electricity - {unit}]", 0.25)) == pytest.approx(expected)
    for header in ("a - b [Electricity - J]", "a - b [Any - %]", "b"):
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
    assert columns.get_pv_output_in_kw(_frame({"HeatPump - ElectricityOutput [Electricity - W]": 500.0})) is None


def test_household_electricity_is_not_the_air_conditioners() -> None:
    """Without a household there is no household electricity, whatever else consumes some."""
    frame = _frame({"AirConditioner - ElectricalPowerConsumption [Electricity - W]": 900.0})
    assert columns.get_household_elec_in_kw(frame) is None
    frame["Household - ElectricalPowerConsumption [Electricity - W]"] = 400.0
    assert _first(columns.get_household_elec_in_kw(frame)) == pytest.approx(0.4)


def test_state_of_charge_is_the_house_batterys_in_percent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A share becomes percent, even one that never exceeds 1 %; cars and controllers are not the battery; a second one is named in the log."""
    warnings: List[str] = []
    monkeypatch.setattr(log, "warning", warnings.append)
    others = {"CarBattery - StateOfCharge [Any - -]": 0.9, "PTXController - StateOfCharge [Any - -]": 0.8}
    assert columns.get_battery_soc_in_percent(_frame(others)) is None
    assert _first(columns.get_battery_soc_in_percent(_frame({**others, "home-Battery - StateOfCharge [Any - -]": 0.5}))) == pytest.approx(50.0)
    assert _first(columns.get_battery_soc_in_percent(_frame({"home-Battery - StateOfCharge [Any - %]": 0.5}))) == pytest.approx(0.5)
    assert not warnings
    two = columns.get_battery_soc_in_percent(_frame({"Battery1 - StateOfCharge [Any - -]": 0.1, "Battery2 - StateOfCharge [Any - -]": 0.2}))
    assert two is not None and two.name == "Battery1 - StateOfCharge [Any - -]"
    assert len(warnings) == 1 and "Battery2" in warnings[0]


def test_the_energy_managers_raise_is_the_larger_of_the_two_storages() -> None:
    """8 K for one storage and none for the other are 8 K; a night setback of the room is not a raise of a storage."""
    frame = _frame(
        {
            "EMS - SpaceHeatingWaterStorageTemperatureModifier [Temperature - °C]": 8.0,
            "EMS - DomesticHotWaterStorageTemperatureModifier [Temperature - °C]": 0.0,
        }
    )
    assert _first(columns.get_ems_temp_shift_in_kelvin(frame)) == pytest.approx(8.0)
    assert columns.get_ems_temp_shift_in_kelvin(_frame({"NightSetback - BuildingTemperatureModifierInKelvin [Temperature - K]": -2.0})) is None


def test_the_emitter_inlet_is_the_water_behind_the_mixing_valve() -> None:
    """The effective supply is taken, the water in front of the valve only without it, and only a column in °C."""
    frame = _frame(
        {
            "hds-HeatDistribution - WaterTemperatureInlet [Temperature - °C]": 50.0,
            "hds-HeatDistribution - EffectiveSupplyTemperatureInCelsius [Temperature - °C]": 40.0,
        }
    )
    assert _first(columns.get_emitter_inlet_temp_in_celsius(frame)) == pytest.approx(40.0)
    assert _first(columns.get_emitter_inlet_temp_in_celsius(frame.iloc[:, :1])) == pytest.approx(50.0)
    assert columns.get_indoor_air_temp_in_celsius(_frame({"Building - TemperatureIndoorAir [Temperature - K]": 294.0})) is None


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


def test_the_heat_pumps_series_are_found() -> None:
    """The heat pump's outputs are taken, its electricity is summed where no total is published, and it is named as one."""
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
    simple = columns.get_thermal_generator_series(_frame({"HeatPump - ThermalPowerDelivered [Heating - W]": 4000.0}))
    assert simple is not None and _first(simple.thermal_sh_in_kw) == pytest.approx(4.0)
    assert columns.get_thermal_generator_series(_frame({"Building - ThermalPowerDelivered [Heating - W]": 4000.0})) is None


def test_the_backup_rod_is_divided_like_the_heat() -> None:
    """2 kW of the rod go to the uses like 6 and 2 kW of heat; heat taken out of the rooms' circuit counts as none."""
    for_rooms, for_hot_water = columns.divide_rod_electricity(np.array([2.0, 1.0, 1.0]), np.array([6.0, -3.0, 0.0]), np.array([2.0, 4.0, 0.0]))
    np.testing.assert_allclose(for_rooms, [1.5, 0.0, 0.0])
    np.testing.assert_allclose(for_hot_water, [0.5, 1.0, 0.0])

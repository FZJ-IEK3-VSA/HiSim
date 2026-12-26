"""The air conditioner unit: its rating points, its Carnot law through them, its heat and its electricity."""

import dataclasses
import math
from typing import Any, Dict, List

import pytest

from hisim import loadtypes as lt
from hisim import log
from hisim import utils
from hisim.components.air_conditioner import AirConditioner, AirConditionerConfig, AirConditionerRatingPoint
from hisim.config import ComponentID
from hisim.economics.adapter import FactsExtractors
from tests.test_energy_ports_hydrogen_and_chp import OneStep


class Units:
    """The units these tests compute with."""

    @staticmethod
    def with_points(**fields: Any) -> AirConditionerConfig:
        """Return a 2 kW unit with an EER of 3.75 at 35 °C and a minimum share of 0.65, with the given fields replaced."""
        return AirConditionerConfig(
            **{
                "component_id": ComponentID(name="AirConditioner"),
                "cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, 3.75)],
                "minimum_power_share": 0.65,
                **fields,
            }
        )

    @staticmethod
    def step(config: AirConditionerConfig, **inputs: float) -> Dict[str, float]:
        """Return the outputs of one 900 s step at the given inputs; the unit runs the whole step unless told otherwise."""
        return OneStep(AirConditioner(OneStep.parameters(), config)).run({AirConditioner.RequestedPartLoadRatio: 1.0, **inputs})


@pytest.mark.base
@pytest.mark.parametrize("entry", utils.load_smart_appliance(AirConditionerConfig.CATALOGUE_NAME), ids=lambda entry: entry["Manufacturer"])
def test_every_catalogue_unit_is_reproduced_at_its_rating_points(entry: Dict[str, Any]) -> None:
    """At each stated outdoor temperature the simulated unit has the stated capacity and efficiency, cooling and heating.

    Catches a quality grade computed at another indoor temperature than the law uses, and points of the two directions mixed up.
    """
    config = AirConditionerConfig.for_device("AirConditioner", entry["Manufacturer"], entry["Model"])
    for direction, signal, indoor, efficiency_name in (("cooling", -1.0, 27.0, "EER W/W"), ("heating", 1.0, 20.0, "COP W/W")):
        for outdoor, capacity, efficiency in zip(
            entry[f"Outdoor temperature range - {direction}"], entry[f"{direction.capitalize()} capacity W"], entry[efficiency_name]
        ):
            values = Units.step(config, TemperatureOutside=outdoor, TemperatureIndoorAir=indoor, ModulatingPowerSignal=signal)
            assert values[AirConditioner.ThermalPowerDelivered] == pytest.approx(signal * capacity)
            assert values[AirConditioner.Efficiency] == pytest.approx(efficiency)
            assert values[AirConditioner.ElectricalPowerConsumption] == pytest.approx(capacity / efficiency)


@pytest.mark.base
@pytest.mark.parametrize(
    ("outdoor_temperature_in_celsius", "expected"), [(15.0, 4200.0), (23.0, 4200.0), (29.0, 3850.0), (35.0, 3500.0), (40.0, 3500.0)]
)
def test_a_value_is_interpolated_between_its_points_and_constant_beyond(outdoor_temperature_in_celsius: float, expected: float) -> None:
    """Catches a line extended beyond the points, which would let the capacity vanish or grow without evidence."""
    assert AirConditioner.value_at_temperature(
        outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
        point_temperatures_in_celsius=[23.0, 35.0],
        point_values=[4200.0, 3500.0],
    ) == pytest.approx(expected)


@pytest.mark.base
def test_the_efficiency_follows_the_carnot_law_away_from_the_rating_point() -> None:
    """A unit rated 3.75 at 35 °C reaches 3.75 * 30/25 at 30 °C, and in a 24 °C room 3.75 * (285.15/288.15) * 30/33."""
    config = Units.with_points()
    cooler_outside = Units.step(config, TemperatureOutside=30.0, TemperatureIndoorAir=27.0, ModulatingPowerSignal=-1.0)
    cooler_inside = Units.step(config, TemperatureOutside=35.0, TemperatureIndoorAir=24.0, ModulatingPowerSignal=-1.0)
    assert cooler_outside[AirConditioner.Efficiency] == pytest.approx(3.75 * 30.0 / 25.0)
    assert cooler_inside[AirConditioner.Efficiency] == pytest.approx(3.75 * 285.15 / 288.15 * 30.0 / 33.0)


@pytest.mark.base
@pytest.mark.parametrize("signal", [-0.65, 0.65])
@pytest.mark.parametrize("ratio", [0.4, 1.0])
def test_heat_and_electricity_follow_the_power_share_and_the_part_of_the_step(signal: float, ratio: float) -> None:
    """The heat is the capacity times share and ratio, and the efficiency stays that of full power."""
    config = AirConditionerConfig.for_device("AirConditioner", "Daikin", "FTXZ35N/RXZ35N")
    conditions = {"TemperatureOutside": 10.0, "TemperatureIndoorAir": 24.0}
    full = Units.step(config, ModulatingPowerSignal=signal / abs(signal), **conditions)
    part = Units.step(config, ModulatingPowerSignal=signal, RequestedPartLoadRatio=ratio, **conditions)
    for name in (AirConditioner.ThermalPowerDelivered, AirConditioner.ElectricalPowerConsumption):
        assert part[name] == pytest.approx(full[name] * 0.65 * ratio)
    assert part[AirConditioner.Efficiency] == full[AirConditioner.Efficiency]
    assert part[AirConditioner.ActualPartLoadRatio] == ratio


@pytest.mark.base
def test_the_unit_calculates_in_a_forced_pass_like_in_any_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """The unit is physics: a forced pass that repeated the last heat beside a new signal would book wrong electricity.

    The forced pass follows a free one at another signal and must give what a fresh unit gives in a free pass.
    """
    unit = AirConditioner(OneStep.parameters(), Units.with_points())
    step = OneStep(unit)
    conditions = {"TemperatureOutside": 30.0, "TemperatureIndoorAir": 24.0, "RequestedPartLoadRatio": 1.0}
    before = step.run({**conditions, "ModulatingPowerSignal": -0.8})
    simulate = unit.i_simulate
    monkeypatch.setattr(unit, "i_simulate", lambda timestep, stsv, _force: simulate(timestep, stsv, True))
    forced = step.run({**conditions, "ModulatingPowerSignal": -0.65})
    assert forced == Units.step(Units.with_points(), **conditions, ModulatingPowerSignal=-0.65) != before


@pytest.mark.base
def test_a_unit_without_heating_points_cannot_heat() -> None:
    """Asked to heat at full power it moves no heat and draws no electricity, and it publishes 0 W as its greatest heating power."""
    values = Units.step(Units.with_points(minimum_power_share=0.4), TemperatureOutside=5.0, TemperatureIndoorAir=18.0, ModulatingPowerSignal=1.0)
    assert values[AirConditioner.ThermalPowerDelivered] == values[AirConditioner.ElectricalPowerConsumption] == 0.0
    assert values[AirConditioner.GreatestHeatingPowerInWatt] == 0.0
    assert values[AirConditioner.GreatestCoolingPowerInWatt] == 2000.0
    assert values[AirConditioner.MinimumPowerShare] == 0.4
    assert values[AirConditioner.ActualPartLoadRatio] == values[AirConditioner.Efficiency] == 0.0


@pytest.mark.base
@pytest.mark.parametrize(
    ("nominal_cooling_power_in_watt", "expected"),
    [(1500.0, 0.65), (2000.0, 0.65), (2250.0, 0.65), (3400.0, 1300.0 / 3500.0), (5000.0, 0.34), (12000.0, 2300.0 / 7100.0)],
)
def test_a_unit_without_a_stated_minimum_takes_that_of_the_nearest_size(nominal_cooling_power_in_watt: float, expected: float) -> None:
    """Between two sizes equally near the smaller counts, and beyond the table its ends."""
    assert AirConditionerConfig.minimum_power_share_of_size(nominal_cooling_power_in_watt) == pytest.approx(expected)


@pytest.mark.base
@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"cooling_points": []}, "at least one cooling point"),
        ({"minimum_power_share": 0.0}, "minimum power share"),
        ({"minimum_power_share": 1.1}, "minimum power share"),
        ({"minimum_power_share": float("nan")}, "minimum power share"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, 3.0), AirConditionerRatingPoint(30.0, 2100.0, 3.5)]}, "rising order"),
        ({"heating_points": [AirConditionerRatingPoint(float("nan"), 2000.0, 3.0)]}, "finite outdoor temperatures"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 0.0, 3.0)]}, "finite and positive"),
        ({"heating_points": [AirConditionerRatingPoint(7.0, 2000.0, -3.0)]}, "finite and positive"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, 12.0)]}, "loss-free Carnot cycle"),
        ({"evaporator_approach_in_kelvin": -1.0}, "evaporator approach"),
    ],
)
def test_a_configuration_without_a_meaning_is_refused(fields: Dict[str, Any], message: str) -> None:
    """Each wrong field raises when the configuration is built, with a message that names it."""
    with pytest.raises(ValueError, match=message):
        Units.with_points(**fields)


@pytest.mark.base
def test_an_unknown_catalogue_unit_is_refused_with_the_known_ones() -> None:
    """A misspelt model fails at build time and the message lists what the catalogue holds."""
    with pytest.raises(ValueError, match="FTXZ35N/RXZ35N"):
        AirConditionerConfig.for_device("AirConditioner", "Daikin", "FTXZ99")


@pytest.mark.base
def test_a_scale_factor_multiplies_every_capacity_and_nothing_else() -> None:
    """Half a unit has half of every capacity, cooling and heating, the efficiencies of the whole one and its minimum share."""
    whole, half = (AirConditionerConfig.for_device("AirConditioner", "Daikin", "FTXZ35N/RXZ35N", scale_factor=factor) for factor in (1.0, 0.5))
    for whole_points, half_points in ((whole.cooling_points, half.cooling_points), (whole.heating_points, half.heating_points)):
        assert len(whole_points) == 3
        assert half_points == [dataclasses.replace(point, capacity_in_watt=0.5 * point.capacity_in_watt) for point in whole_points]
    assert half.minimum_power_share == whole.minimum_power_share


@pytest.mark.base
def test_the_minimum_share_of_a_catalogue_unit_belongs_to_its_size() -> None:
    """Without a point at 35 °C the size is the 2900 W stated at 40 °C, so the share is that of 2.5 kW, not of the 3340 W between the points."""
    row = utils.load_smart_appliance(AirConditionerConfig.CATALOGUE_NAME)[0]
    points = {"Outdoor temperature range - cooling": [23, 30, 40], "Cooling capacity W": [4200, 3780, 2900], "EER W/W": [5.4, 4.4, 3.2]}
    config = AirConditionerConfig.of_catalogue_entry("AirConditioner", {**row, **points}, scale_factor=1.0)
    assert (config.nominal_cooling_power_in_watt, config.minimum_power_share) == (2900.0, 1300.0 / 2500.0)


@pytest.mark.base
@pytest.mark.parametrize("short_list", ["EER W/W", "COP W/W", "Heating capacity W"])
def test_a_catalogue_row_with_a_missing_value_is_refused(short_list: str) -> None:
    """A row whose lists are not equally long raises; without the check the unit would lose its last rating point unnoticed."""
    row = utils.load_smart_appliance(AirConditionerConfig.CATALOGUE_NAME)[0]
    with pytest.raises(ValueError, match="shorter|longer"):
        AirConditionerConfig.of_catalogue_entry("AirConditioner", {**row, short_list: row[short_list][:-1]}, scale_factor=1.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("kind", "asset_class"),
    [
        (lt.AirConditionerType.SPLIT, lt.ComponentType.AIR_CONDITIONER_SPLIT),
        (lt.AirConditionerType.MULTI_SPLIT, lt.ComponentType.AIR_CONDITIONER_MULTI_SPLIT),
        (lt.AirConditionerType.VRF, lt.ComponentType.AIR_CONDITIONER_VRF),
    ],
)
def test_the_lifecycle_costs_are_those_of_the_kind_and_the_size(kind: lt.AirConditionerType, asset_class: lt.ComponentType) -> None:
    """The kind names the asset class and the point nearest 35 °C the size; at the same distance the warmer point counts."""
    points = [AirConditionerRatingPoint(30.0, 8000.0, 4.0), AirConditionerRatingPoint(40.0, 7000.0, 3.0)]
    facts = FactsExtractors.BY_CLASS_NAME["AirConditioner"](Units.with_points(cooling_points=points, air_conditioner_type=kind))
    assert facts is not None and (facts.asset_class, facts.size, facts.size_unit) == (asset_class, 7.0, lt.Units.KILOWATT)


@pytest.mark.base
def test_the_minimum_lift_is_reported_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cooling with 10 °C outdoors, a lift of 8 K, logs one warning over two steps; at 30 °C outdoors none."""
    messages: List[str] = []
    monkeypatch.setattr(log, "warning", messages.append)
    step = OneStep(AirConditioner(OneStep.parameters(), Units.with_points()))
    running = {"TemperatureIndoorAir": 24.0, "ModulatingPowerSignal": -1.0, "RequestedPartLoadRatio": 1.0}
    step.run({"TemperatureOutside": 30.0, **running})
    assert not messages
    step.run({"TemperatureOutside": 10.0, **running})
    step.run({"TemperatureOutside": 10.0, **running})
    assert len(messages) == 1 and "8.00 K" in messages[0]


@pytest.mark.base
def test_a_temperature_that_is_not_a_number_reaches_the_results_without_a_warning_about_the_lift(monkeypatch: pytest.MonkeyPatch) -> None:
    """The electricity is NaN, which the check of the results names; a warning that the minimum lift took effect would be wrong."""
    messages: List[str] = []
    monkeypatch.setattr(log, "warning", messages.append)
    values = Units.step(Units.with_points(), TemperatureOutside=math.nan, TemperatureIndoorAir=24.0, ModulatingPowerSignal=-1.0)
    assert math.isnan(values[AirConditioner.ElectricalPowerConsumption])
    assert not messages

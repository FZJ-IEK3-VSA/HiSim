"""The air conditioner unit: its rating points, its Carnot law through them, its heat and its electricity."""

import dataclasses
import math
from typing import Any, Dict, List, NamedTuple, Tuple

import pandas as pd
import pytest

from hisim import loadtypes as lt, log, utils
from hisim.components.air_conditioner import AirConditioner, AirConditionerConfig, AirConditionerController, AirConditionerControllerConfig
from hisim.components.air_conditioner_rating import AirConditionerRatingPoint, RatingCurve
from hisim.config import AUTO, ComponentID, ConfigSizingError, SizingContext, concrete, law
from hisim.economics.adapter import FactsExtractors
from tests.test_energy_ports_hydrogen_and_chp import OneStep


class Units:
    """The units these tests compute with."""

    @staticmethod
    def with_points(**fields: Any) -> AirConditionerConfig:
        """Return a 2 kW unit with an EER of 3.75 at 35 °C at every power and a minimum share of 0.65, with the given fields replaced."""
        return AirConditionerConfig(
            **{
                "component_id": ComponentID(name="AirConditioner"),
                "cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, 3.75)],
                "minimum_cooling_power_share": 0.65,
                "minimum_heating_power_share": 0.65,
                "cooling_efficiency_ratio_at_minimum_power": 1.0,
                "heating_efficiency_ratio_at_minimum_power": 1.0,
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
    config = AirConditionerConfig.for_device("AirConditioner", entry["Manufacturer"], entry["Model"]).resolve(SizingContext())
    for direction, signal, indoor, efficiency_name in (("cooling", -1.0, 27.0, "EER W/W"), ("heating", 1.0, 20.0, "COP W/W")):
        for outdoor, capacity, efficiency in zip(
            entry[f"Outdoor temperature range - {direction}"], entry[f"{direction.capitalize()} capacity W"], entry[efficiency_name], strict=True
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
    assert RatingCurve.value_at(outdoor_temperature_in_celsius, [23.0, 35.0], [4200.0, 3500.0]) == pytest.approx(expected)


@pytest.mark.base
def test_a_curve_reads_the_capacity_and_the_quality_grade_of_its_points() -> None:
    """Halfway between two points both lie halfway, and a direction without points has a capacity of 0 W."""
    points = [AirConditionerRatingPoint(23.0, 4200.0, 5.0), AirConditionerRatingPoint(35.0, 3500.0, 4.0)]
    curve = RatingCurve.through(points, [0.4, 0.5], minimum_power_share=0.5, efficiency_ratio_at_minimum_power=1.4)
    assert [curve.quality_grade_at(outdoor, 1.0) for outdoor in (15.0, 29.0, 40.0)] == pytest.approx([0.4, 0.45, 0.5])
    assert [curve.capacity_in_watt_at(outdoor) for outdoor in (15.0, 29.0, 40.0)] == pytest.approx([4200.0, 3850.0, 3500.0])
    without_points = RatingCurve.through([], [], minimum_power_share=0.5, efficiency_ratio_at_minimum_power=1.4)
    assert without_points.capacity_in_watt_at(20.0) == 0.0


@pytest.mark.base
@pytest.mark.parametrize(("power_share", "expected"), [(1.0, 1.0), (0.75, 1.2), (0.5, 1.4), (0.2, 1.4)])
def test_the_efficiency_rises_in_a_straight_line_to_the_minimum_power(power_share: float, expected: float) -> None:
    """A minimum share of 0.5 with a ratio of 1.4. Below it the unit runs at the minimum for a part of the time, so nothing changes."""
    assert RatingCurve.part_load_factor(power_share, 0.5, 1.4) == pytest.approx(expected)
    assert RatingCurve.part_load_factor(power_share, 1.0, 1.4) == 1.0  # a unit that cannot modulate


@pytest.mark.base
def test_a_point_measured_at_part_load_holds_at_its_own_power() -> None:
    """A grade of 0.6 at half power is 0.6 there and 0.6 / 1.4 at full power; a grade never passes that of a loss-free cycle.

    Catches the efficiency of a data sheet at part load being used at full power.
    """
    curve = RatingCurve.through([AirConditionerRatingPoint(25.0, 2500.0, 8.0, 0.5)], [0.6], minimum_power_share=0.5, efficiency_ratio_at_minimum_power=1.4)
    assert [curve.quality_grade_at(25.0, share) for share in (0.5, 1.0)] == pytest.approx([0.6, 0.6 / 1.4])
    steep = RatingCurve.through([AirConditionerRatingPoint(25.0, 2500.0, 8.0)], [0.6], minimum_power_share=0.5, efficiency_ratio_at_minimum_power=1.9)
    assert steep.quality_grade_at(25.0, 0.5) == 1.0


@pytest.mark.base
@pytest.mark.parametrize("direction, other", [("cooling", "heating"), ("heating", "cooling")])
def test_a_direction_that_runs_only_at_full_power_has_no_point_at_part_load(direction: str, other: str) -> None:
    """Its efficiency at part load says nothing about full power. The same point is taken when only the other direction runs at full power.

    Catches a point checked against the smallest share of the other direction.
    """
    points = {f"{name}_points": [AirConditionerRatingPoint(25.0, 2500.0, 4.0, 0.44 if name == direction else 1.0)] for name in (direction, other)}
    accepted = Units.with_points(**points, **{f"minimum_{direction}_power_share": 0.44, f"minimum_{other}_power_share": 1.0})
    assert getattr(accepted, f"{direction}_points")[0].power_share == 0.44
    with pytest.raises(ValueError, match=f"runs only at full power has no {direction} point"):
        Units.with_points(**points, **{f"minimum_{direction}_power_share": 1.0, f"minimum_{other}_power_share": 0.44})


@pytest.mark.base
@pytest.mark.parametrize("signal", [-0.64, 0.64, -0.01])
def test_a_unit_refuses_less_than_its_smallest_power(signal: float) -> None:
    """Catches a controller that asks a compressor for a power it cannot hold, which would deliver heat no real unit delivers."""
    config = Units.with_points(heating_points=[AirConditionerRatingPoint(7.0, 2500.0, 4.0)])
    with pytest.raises(ValueError, match="ModulatingPowerSignal: the unit runs at 0.65"):
        Units.step(config, TemperatureOutside=20.0, TemperatureIndoorAir=24.0, ModulatingPowerSignal=signal)


class Usual(NamedTuple):
    """What is usual for a size, calculated by hand from the medians of the data sheets."""

    size_in_watt: float
    cooling_share: float
    cooling_efficiency: float
    cooling_ratio: float
    heating_power_in_watt: float
    heating_share: float
    heating_efficiency: float
    heating_ratio: float


@pytest.mark.base
@pytest.mark.parametrize("can_heat", [True, False])
@pytest.mark.parametrize(
    "usual",
    [
        Usual(2000.0, 0.360, 4.099, 1.059, 2560.0, 0.281, 4.424, 1.111),  # smaller than the data sheets: as 2.5 kW
        Usual(3500.0, 0.261, 3.694, 1.187, 4000.5, 0.232, 4.069, 1.111),
        Usual(4250.0, 0.2555, 3.633, 1.2435, 4936.375, 0.216, 3.9075, 1.188),  # halfway between 3.5 and 5 kW
        Usual(12000.0, 0.229, 3.303, 1.400, 13644.0, 0.187, 3.532, 1.411),  # larger: as 7.1 kW
    ],
    ids=lambda usual: f"{usual.size_in_watt:g} W",
)
def test_a_generic_unit_has_the_usual_values_of_its_size(usual: Usual, can_heat: bool) -> None:
    """At 35 °C while cooling and at 7 °C while heating, at full and at the smallest power.

    Catches a table used for the other direction, the ratio of the efficiencies applied at full power and a size rounded to a size class.
    """
    config = AirConditionerConfig.for_generic_split("AirConditioner", usual.size_in_watt, can_heat).resolve(SizingContext())
    full, smallest = (
        Units.step(config, TemperatureOutside=35.0, TemperatureIndoorAir=27.0, ModulatingPowerSignal=-share)
        for share in (1.0, concrete(config.minimum_cooling_power_share))
    )
    assert full[AirConditioner.MinimumCoolingPowerShare] == pytest.approx(usual.cooling_share)
    assert full[AirConditioner.HeatDrawnForCoolingInWatt] == pytest.approx(usual.size_in_watt)
    assert full[AirConditioner.Efficiency] == pytest.approx(usual.cooling_efficiency)
    assert smallest[AirConditioner.HeatDrawnForCoolingInWatt] == pytest.approx(usual.size_in_watt * usual.cooling_share)
    assert smallest[AirConditioner.Efficiency] == pytest.approx(usual.cooling_efficiency * usual.cooling_ratio)

    assert [len(concrete(config.cooling_points)), len(concrete(config.heating_points))] == [1, int(can_heat)]
    assert full[AirConditioner.MinimumHeatingPowerShare] == pytest.approx(usual.heating_share if can_heat else 0.0)
    if can_heat:
        full, smallest = (
            Units.step(config, TemperatureOutside=7.0, TemperatureIndoorAir=20.0, ModulatingPowerSignal=share)
            for share in (1.0, concrete(config.minimum_heating_power_share))
        )
        assert full[AirConditioner.HeatDeliveredInWatt] == pytest.approx(usual.heating_power_in_watt)
        assert full[AirConditioner.Efficiency] == pytest.approx(usual.heating_efficiency)
        assert smallest[AirConditioner.HeatDeliveredInWatt] == pytest.approx(usual.heating_power_in_watt * usual.heating_share)
        assert smallest[AirConditioner.Efficiency] == pytest.approx(usual.heating_efficiency * usual.heating_ratio)


@pytest.mark.base
@pytest.mark.parametrize(
    ("manufacturer", "model_name", "expected"),
    [
        ("Daikin", "FTXZ35N/RXZ35N", (0.261, 0.232, 1.187, 1.111)),
        ("Samsung", "AC120HBHFKH/SA - AC120HCAFKH/SA", (0.229, 0.187, 1.400, 1.411)),
        ("Mitsubishi", "SRK71ZR-W / SRC71ZR-W", (2300.0 / 7100.0, 2000.0 / 8000.0, 1.400, 1.411)),  # states its smallest powers
    ],
)
def test_a_catalogue_unit_has_its_own_part_load_or_else_the_usual_one(manufacturer: str, model_name: str, expected: Tuple[float, ...]) -> None:
    """The smallest shares and the ratios of the efficiencies. Catches a product that gets the medians although its data sheet states its own values."""
    config = AirConditionerConfig.for_device("AirConditioner", manufacturer, model_name)
    names = [
        "minimum_cooling_power_share", "minimum_heating_power_share",
        "cooling_efficiency_ratio_at_minimum_power", "heating_efficiency_ratio_at_minimum_power",
    ]
    assert [getattr(config, name) is AUTO for name in names] == [manufacturer != "Mitsubishi"] * 2 + [True] * 2
    resolved = config.resolve(SizingContext())
    assert tuple(getattr(resolved, name) for name in names) == pytest.approx(expected)


@pytest.mark.base
@pytest.mark.parametrize("value, expected", [(0.3, True), (AUTO, False), (None, False), (AirConditionerConfig.MINIMUM_COOLING_POWER_SHARE_LAW, False)])
def test_a_law_and_auto_are_no_numbers_yet(value: Any, expected: bool) -> None:
    """Catches a check of a value that the sizing has not given yet."""
    assert AirConditionerConfig.is_a_number(value) is expected


@pytest.mark.base
def test_a_field_takes_another_law_whose_result_is_checked() -> None:
    """A smallest share or rating-point list given by a law of its own is taken when the unit is sized, and refused there when impossible."""
    unit = Units.with_points(minimum_cooling_power_share=law(lambda _ctx: 0.3, reads=(), description="as the maker says"))
    assert unit.resolve(SizingContext()).minimum_cooling_power_share == 0.3
    impossible = Units.with_points(minimum_cooling_power_share=law(lambda _ctx: 1.3, reads=(), description="as nobody says"))
    with pytest.raises(ConfigSizingError, match="minimum cooling power share"):
        impossible.resolve(SizingContext())

    custom_cooling = [AirConditionerRatingPoint(35.0, 4000.0, 3.6)]
    custom_heating = [AirConditionerRatingPoint(7.0, 4500.0, 4.0)]
    cooling_law = law(lambda _ctx: custom_cooling, reads=(), description="stated cooling points")
    heating_law = law(lambda _ctx: custom_heating, reads=(), description="stated heating points")
    with_laws = Units.with_points(cooling_points=cooling_law, heating_points=heating_law).resolve(SizingContext())
    assert with_laws.cooling_points == custom_cooling and with_laws.heating_points == custom_heating
    auto_and_law = Units.with_points(cooling_points=AUTO, heating_points=heating_law).resolve(
        SizingContext(heating_load_in_watt=5000.0, heating_reference_temperature_in_celsius=-7.0)
    )
    assert auto_and_law.heating_points == custom_heating
    empty_cooling_law = Units.with_points(cooling_points=law(lambda _ctx: [], reads=(), description="empty"))
    with pytest.raises(ConfigSizingError, match="at least one cooling point"):
        empty_cooling_law.resolve(SizingContext())


@pytest.mark.base
def test_cooling_points_is_required_at_construction() -> None:
    """Omitting cooling_points fails at the signature instead of forming an illegal AUTO/empty pair."""
    with pytest.raises(TypeError, match="cooling_points"):
        AirConditionerConfig(component_id=ComponentID(name="AirConditioner"))  # type: ignore[call-arg]


@pytest.mark.base
def test_the_default_is_the_generic_unit_of_3500_watt() -> None:
    """It cools and heats."""
    assert AirConditionerConfig.preset_generic_split("AirConditioner") == AirConditionerConfig.for_generic_split("AirConditioner", 3500.0, can_heat=True)


@pytest.mark.base
@pytest.mark.parametrize("heating_load_in_watt", [1500.0, 3800.0, 7727.0, 15000.0])
def test_a_unit_that_heats_a_house_alone_delivers_the_heating_load_on_the_coldest_day(heating_load_in_watt: float) -> None:
    """The simulated unit gives the heating load at the design outdoor temperature, and everything else is usual for its size.

    Catches a unit whose cooling power is the heating load, and one that takes the efficiencies of another size.
    """
    preset = AirConditionerConfig.preset_generic_split_for_the_heating_load("AirConditioner")
    config = preset.resolve(SizingContext(heating_load_in_watt=heating_load_in_watt, heating_reference_temperature_in_celsius=-7.0))
    values = Units.step(config, TemperatureOutside=-7.0, TemperatureIndoorAir=20.0, ModulatingPowerSignal=1.0)
    assert values[AirConditioner.HeatDeliveredInWatt] == pytest.approx(heating_load_in_watt)
    assert config.nominal_cooling_power_in_watt < heating_load_in_watt
    same_size = AirConditionerConfig.for_generic_split("AirConditioner", config.nominal_cooling_power_in_watt, can_heat=True)
    assert config == same_size.resolve(SizingContext())
    # Independent hand-derived check for the 7727 W Aachen design load: between the 5.0 kW (1.180) and 7.1 kW (1.137)
    # data-sheet medians, nominal cooling C solves C * (1.180 - 0.043 * (C - 5000) / 2100) = 7727 -> C = 6753.854 W.
    if heating_load_in_watt == 7727.0:
        assert config.nominal_cooling_power_in_watt == pytest.approx(6753.854, rel=1e-4)


@pytest.mark.base
@pytest.mark.parametrize(
    ("missing_fact", "context"),
    [
        ("heating_load_in_watt", SizingContext(heating_reference_temperature_in_celsius=-7.0)),
        ("heating_reference_temperature_in_celsius", SizingContext(heating_load_in_watt=7727.0)),
    ],
)
def test_sizing_without_a_required_fact_names_the_missing_fact(missing_fact: str, context: SizingContext) -> None:
    """Omitting either fact from SizingContext raises ConfigSizingError naming that fact rather than a bare TypeError."""
    preset = AirConditionerConfig.preset_generic_split_for_the_heating_load("AirConditioner")
    with pytest.raises(ConfigSizingError, match=missing_fact):
        preset.resolve(context)


@pytest.mark.base
@pytest.mark.parametrize(
    ("design_outdoor_temperature_in_celsius", "expected_capacities_in_watt"),
    [
        (-7.0, [6000.0, 10000.0]),
        # Midpoint between -7 °C (60 % of 7 °C capacity) and 7 °C (100 %) is 0 °C (80 %): 6000 / 0.8 = 7500 W at 7 °C, 4500 W at -7 °C.
        (0.0, [4500.0, 7500.0]),
    ],
)
def test_a_unit_with_less_heat_in_frost_is_larger(
    monkeypatch: pytest.MonkeyPatch,
    design_outdoor_temperature_in_celsius: float,
    expected_capacities_in_watt: List[float],
) -> None:
    """With 60 % of its power at -7 °C the unit is sized by the capacity at the given design outdoor temperature, not at 7 °C.

    Catches a law that reads the data sheet's 7 °C or hardcodes one design temperature instead of following the curve.
    """
    generic = AirConditionerConfig.for_generic_split

    def weaker_in_frost(name: str, nominal_cooling_power_in_watt: float, can_heat: bool) -> AirConditionerConfig:
        """Return the generic unit with a second heating point."""
        config = generic(name, nominal_cooling_power_in_watt, can_heat)
        (point,) = config.heating_points
        frost = dataclasses.replace(point, outdoor_temperature_in_celsius=-7.0, capacity_in_watt=0.6 * point.capacity_in_watt, efficiency=2.0)
        return dataclasses.replace(config, heating_points=[frost, point])

    monkeypatch.setattr(AirConditionerConfig, "for_generic_split", weaker_in_frost)
    unit = AirConditionerConfig.generic_split_for_heating_load(
        heating_load_in_watt=6000.0, design_outdoor_temperature_in_celsius=design_outdoor_temperature_in_celsius
    )
    assert [point.capacity_in_watt for point in concrete(unit.heating_points)] == pytest.approx(expected_capacities_in_watt)


@pytest.mark.base
@pytest.mark.parametrize("heating_load_in_watt", [0.0, -1.0, float("nan"), float("inf"), True, "6000", 10**400])
def test_a_house_without_a_heating_load_gets_no_unit(heating_load_in_watt: Any) -> None:
    """The size of a unit for an invalid heating load has no meaning, so it is refused by name."""
    with pytest.raises(ValueError, match="finite heating load above 0 W"):
        AirConditionerConfig.generic_split_for_heating_load(heating_load_in_watt=heating_load_in_watt, design_outdoor_temperature_in_celsius=-7.0)


@pytest.mark.base
@pytest.mark.parametrize(
    "design_outdoor_temperature_in_celsius", [float("nan"), float("inf"), float("-inf"), 20.0, 35.0, -273.15, True, "-7", 10**400]
)
def test_an_invalid_design_outdoor_temperature_is_refused(design_outdoor_temperature_in_celsius: Any) -> None:
    """A non-finite, non-numeric, or physically impossible design outdoor temperature is refused by name."""
    with pytest.raises(ValueError, match="design outdoor temperature"):
        AirConditionerConfig.generic_split_for_heating_load(
            heating_load_in_watt=6000.0, design_outdoor_temperature_in_celsius=design_outdoor_temperature_in_celsius
        )


@pytest.mark.base
def test_the_heating_of_a_stated_size_can_be_left_open() -> None:
    """A unit that states only its cooling heats as is usual for its size, and needs nothing of the house for it.

    Independent check from TypicalSplitUnits at 5000 W: heating/cooling ratio 1.180 -> 5900 W, COP 3.746 at 7 °C.
    """
    cooling_only_stated = AirConditionerConfig(
        component_id=ComponentID(name="AirConditioner"),
        cooling_points=[AirConditionerRatingPoint(35.0, 5000.0, 3.572)],
        heating_points=AUTO,
    )
    resolved = cooling_only_stated.resolve(SizingContext())
    assert resolved.heating_points == [AirConditionerRatingPoint(7.0, 5900.0, 3.746)]


@pytest.mark.base
def test_the_efficiency_follows_the_carnot_law_away_from_the_rating_point() -> None:
    """A unit rated 3.75 at 35 °C reaches 3.75 * 30/25 at 30 °C, and in a 24 °C room 3.75 * (285.15/288.15) * 30/33."""
    config = Units.with_points()
    cooler_outside = Units.step(config, TemperatureOutside=30.0, TemperatureIndoorAir=27.0, ModulatingPowerSignal=-1.0)
    cooler_inside = Units.step(config, TemperatureOutside=35.0, TemperatureIndoorAir=24.0, ModulatingPowerSignal=-1.0)
    assert cooler_outside[AirConditioner.Efficiency] == pytest.approx(3.75 * 30.0 / 25.0)
    assert cooler_inside[AirConditioner.Efficiency] == pytest.approx(3.75 * 285.15 / 288.15 * 30.0 / 33.0)


@pytest.mark.base
@pytest.mark.parametrize(
    "cooling_points",
    [
        [AirConditionerRatingPoint(35.0, 5000.0, 3.27)],
        # the size is the capacity nearest 35 °C, not the greatest one
        [AirConditionerRatingPoint(25.0, 7100.0, 5.0), AirConditionerRatingPoint(35.0, 5000.0, 3.27)],
    ],
)
def test_what_a_unit_does_not_state_is_usual_for_its_size(cooling_points: List[AirConditionerRatingPoint]) -> None:
    """Catches a 5 kW unit that keeps the part load of the preset's 3.5 kW unit. A stated value stays."""
    config = dataclasses.replace(AirConditionerConfig.preset_generic_split("AirConditioner"), cooling_points=cooling_points)
    assert config.minimum_cooling_power_share is AUTO  # the configuration says that the unit states none
    resolved = config.resolve(SizingContext())
    assert (
        resolved.minimum_cooling_power_share,
        resolved.minimum_heating_power_share,
        resolved.cooling_efficiency_ratio_at_minimum_power,
        resolved.heating_efficiency_ratio_at_minimum_power,
    ) == pytest.approx((0.250, 0.200, 1.300, 1.265))
    stated = dataclasses.replace(config, minimum_cooling_power_share=0.5).resolve(SizingContext())
    assert (stated.minimum_cooling_power_share, stated.minimum_heating_power_share) == (0.5, 0.2)


@pytest.mark.base
@pytest.mark.parametrize(
    "approaches",
    [
        {"evaporator_approach_in_kelvin": 8.0, "condenser_approach_in_kelvin": 14.0},
        {"evaporator_approach_in_kelvin": 0.5, "condenser_approach_in_kelvin": 0.5},  # a lift of 9 K, below the minimum
    ],
)
def test_other_heat_exchangers_do_not_move_the_rated_efficiency(approaches: Dict[str, float]) -> None:
    """Catches a quality grade computed with other approaches or without the minimum lift the law then uses."""
    config = Units.with_points(cooling_points=[AirConditionerRatingPoint(35.0, 2000.0, 5.2)], **approaches)
    values = Units.step(config, TemperatureOutside=35.0, TemperatureIndoorAir=27.0, ModulatingPowerSignal=-1.0)
    assert values[AirConditioner.Efficiency] == pytest.approx(5.2, rel=1e-12)


@pytest.mark.base
@pytest.mark.parametrize(("outdoor_temperature_in_celsius", "lift_in_kelvin"), [(20.0, 18.0), (10.0, 10.0), (-10.0, 10.0)])
def test_the_unit_cools_at_full_power_when_it_is_cooler_outdoors(outdoor_temperature_in_celsius: float, lift_in_kelvin: float) -> None:
    """In a 24 °C room with cooler air outside it cools with 2000 W, and its efficiency grows no further below a lift of 10 K."""
    values = Units.step(
        Units.with_points(), TemperatureOutside=outdoor_temperature_in_celsius, TemperatureIndoorAir=24.0, ModulatingPowerSignal=-1.0
    )
    expected_efficiency = 3.75 * 30.0 / 288.15 * 285.15 / lift_in_kelvin
    assert values[AirConditioner.ThermalPowerDelivered] == pytest.approx(-2000.0)
    assert values[AirConditioner.Efficiency] == pytest.approx(expected_efficiency)
    assert values[AirConditioner.ElectricalPowerConsumption] == pytest.approx(2000.0 / expected_efficiency)


@pytest.mark.base
def test_the_energies_of_a_step_are_its_powers_times_its_length() -> None:
    """2000 W over a quarter of an hour are 500 Wh. Catches a wrong step length or a wrong number of seconds per hour."""
    values = Units.step(Units.with_points(), TemperatureOutside=35.0, TemperatureIndoorAir=27.0, ModulatingPowerSignal=-1.0)
    assert values[AirConditioner.ThermalEnergyDelivered] == pytest.approx(-500.0)
    assert values[AirConditioner.ElectricalEnergyConsumption] == pytest.approx(500.0 / 3.75)


@pytest.mark.base
@pytest.mark.parametrize("signal", [-1.5, 1.01, float("nan")])
def test_more_than_full_power_is_refused(signal: float) -> None:
    """Catches a unit that cools with 3000 W because its controller asks for one and a half times its 2000 W."""
    with pytest.raises(ValueError, match="ModulatingPowerSignal"):
        Units.step(Units.with_points(), TemperatureOutside=35.0, TemperatureIndoorAir=27.0, ModulatingPowerSignal=signal)


@pytest.mark.base
@pytest.mark.parametrize("signal", [-0.65, 0.65])
@pytest.mark.parametrize("ratio", [0.4, 1.0])
def test_heat_and_electricity_follow_the_power_share_and_the_part_of_the_step(signal: float, ratio: float) -> None:
    """The heat is the capacity times share and ratio; the part of the step does not change the efficiency, the share does.

    At 0.65 of its power a unit with a minimum share of 0.3 and a ratio of 1.4 is 1.2 times as efficient as at full power.
    """
    config = dataclasses.replace(
        AirConditionerConfig.for_device("AirConditioner", "Daikin", "FTXZ35N/RXZ35N"),
        minimum_cooling_power_share=0.3,
        minimum_heating_power_share=0.3,
        cooling_efficiency_ratio_at_minimum_power=1.4,
        heating_efficiency_ratio_at_minimum_power=1.4,
    )
    conditions = {"TemperatureOutside": 10.0, "TemperatureIndoorAir": 24.0}
    full = Units.step(config, ModulatingPowerSignal=signal / abs(signal), **conditions)
    part = Units.step(config, ModulatingPowerSignal=signal, RequestedPartLoadRatio=ratio, **conditions)
    assert part[AirConditioner.ThermalPowerDelivered] == pytest.approx(full[AirConditioner.ThermalPowerDelivered] * 0.65 * ratio)
    assert part[AirConditioner.ElectricalPowerConsumption] == pytest.approx(full[AirConditioner.ElectricalPowerConsumption] * 0.65 * ratio / 1.2)
    assert part[AirConditioner.Efficiency] == pytest.approx(1.2 * full[AirConditioner.Efficiency])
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
    """It publishes 0 as its smallest heating share, declares no heating tag or space-heating port, and every other output is 0 at rest."""
    unit = AirConditioner(OneStep.parameters(), Units.with_points(minimum_cooling_power_share=0.4))
    assert unit.heat_delivered_channel.postprocessing_flag is None
    assert unit.heat_delivered_channel.energy_port is None
    values = OneStep(unit).run(
        {AirConditioner.RequestedPartLoadRatio: 1.0, "TemperatureOutside": 30.0, "TemperatureIndoorAir": 20.0, "ModulatingPowerSignal": 0.0}
    )
    assert {name: value for name, value in values.items() if value != 0.0} == {AirConditioner.MinimumCoolingPowerShare: 0.4}


@pytest.mark.base
@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"cooling_points": []}, "at least one cooling point"),
        *(
            ({f"minimum_{direction}_power_share": share}, f"minimum {direction} power share")
            for direction in ("cooling", "heating") for share in (0.0, 1.1, float("nan"))
        ),
        *(
            ({f"{direction}_efficiency_ratio_at_minimum_power": ratio}, f"{direction} efficiency ratio")
            for direction in ("cooling", "heating") for ratio in (0.0, float("inf"), float("nan"))
        ),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, 3.0, 1.1)]}, "power share of a cooling point"),
        ({"heating_points": [AirConditionerRatingPoint(7.0, 2000.0, 3.0, 0.0)]}, "power share of a heating point"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, 3.0), AirConditionerRatingPoint(30.0, 2100.0, 3.5)]}, "rising order"),
        ({"heating_points": [AirConditionerRatingPoint(float("nan"), 2000.0, 3.0)]}, "finite outdoor temperatures"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 0.0, 3.0)]}, "finite and positive"),
        ({"heating_points": [AirConditionerRatingPoint(7.0, 2000.0, -3.0)]}, "finite and positive"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, 12.0)]}, "loss-free Carnot cycle"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, float("nan"), 3.0)]}, "finite and positive"),
        ({"cooling_points": [AirConditionerRatingPoint(35.0, 2000.0, float("inf"))]}, "finite and positive"),
        ({"cooling_points": AUTO}, "only when it heats the house"),
        ({"cooling_points": AUTO, "heating_points": [AirConditionerRatingPoint(7.0, 2000.0, 3.0)]}, "only when it heats the house"),
        ({"evaporator_approach_in_kelvin": -1.0}, "evaporator approach"),
        ({"condenser_approach_in_kelvin": float("nan")}, "condenser approach"),
        ({"minimal_refrigerant_lift_in_kelvin": 0.0}, "minimum refrigerant lift"),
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
@pytest.mark.parametrize("short_list", ["EER W/W", "COP W/W", "Heating capacity W"])
def test_a_catalogue_row_with_a_missing_value_is_refused(short_list: str) -> None:
    """A row whose lists are not equally long raises; without the check the unit would lose its last rating point unnoticed."""
    row = utils.load_smart_appliance(AirConditionerConfig.CATALOGUE_NAME)[0]
    with pytest.raises(ValueError, match="shorter|longer"):
        AirConditionerConfig.of_catalogue_entry("AirConditioner", {**row, short_list: row[short_list][:-1]})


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
    """Cooling with 10 °C outdoors, a lift of 8 K, logs one warning across multiple convergence passes and steps; at 30 °C and at rest none."""
    messages: List[str] = []
    monkeypatch.setattr(log, "warning", messages.append)
    unit = AirConditioner(OneStep.parameters(), Units.with_points())
    step = OneStep(unit)
    running = {"TemperatureIndoorAir": 24.0, "ModulatingPowerSignal": -1.0, "RequestedPartLoadRatio": 1.0}
    unit.i_save_state()
    unit.i_restore_state()
    step.run({"TemperatureOutside": 30.0, **running})
    unit.i_save_state()
    unit.i_restore_state()
    step.run({"TemperatureOutside": -10.0, **running, "ModulatingPowerSignal": 0.0})
    assert not messages
    # Multi-pass timestep following the simulator protocol (save once, restore before every pass).
    unit.i_save_state()
    for _pass in range(3):
        unit.i_restore_state()
        step.run({"TemperatureOutside": 10.0, **running})
    unit.i_save_state()
    unit.i_restore_state()
    step.run({"TemperatureOutside": 10.0, **running})
    assert len(messages) == 1 and "8.00 K" in messages[0]


class Ledger:
    """The older cost calculation and the KPIs of a unit that cooled and heated for two steps."""

    @staticmethod
    def results(unit: AirConditioner, **energies_in_watt_hour: List[float]) -> pd.DataFrame:
        """Return a results table with a column per output of the unit: the given energies, in Wh, and 0 elsewhere."""
        return pd.DataFrame({index: energies_in_watt_hour.get(output.field_name, [0.0, 0.0]) for index, output in enumerate(unit.outputs)})


@pytest.mark.base
def test_the_kpis_keep_heating_and_cooling_apart() -> None:
    """A step that cools with 2000 Wh and one that heats with 1000 Wh are reported as -2 and 1 kWh, not as their sum."""
    unit = AirConditioner(OneStep.parameters(), Units.with_points())
    results = Ledger.results(unit, ElectricalEnergyConsumption=[500.0, 500.0], ThermalEnergyDelivered=[-2000.0, 1000.0])
    kpis = {entry.name: (entry.value, entry.unit) for entry in unit.get_component_kpi_entries(unit.outputs, results)}
    assert kpis == {
        "Electrical energy consumption": (1.0, "kWh"),
        "Thermal energy delivered - cooling": (-2.0, "kWh"),
        "Thermal energy delivered - heating": (1.0, "kWh"),
    }


@pytest.mark.base
def test_the_controller_reports_nothing() -> None:
    """Catches the unit's electricity counted a second time at its controller."""
    controller = AirConditionerController(OneStep.parameters(), AirConditionerControllerConfig.preset_standard("Controller"))
    assert not controller.get_component_kpi_entries([], pd.DataFrame())


@pytest.mark.base
def test_a_unit_without_heating_points_moves_no_heat_when_asked_to_heat() -> None:
    """Asked to heat at full power it moves no heat and draws no electricity."""
    values = Units.step(Units.with_points(), TemperatureOutside=5.0, TemperatureIndoorAir=18.0, ModulatingPowerSignal=1.0)
    assert values[AirConditioner.ThermalPowerDelivered] == values[AirConditioner.ElectricalPowerConsumption] == 0.0


@pytest.mark.base
def test_a_temperature_that_is_not_a_number_reaches_the_results_without_a_warning_about_the_lift(monkeypatch: pytest.MonkeyPatch) -> None:
    """The electricity is NaN, which the check of the results names; a warning that the minimum lift took effect would be wrong."""
    messages: List[str] = []
    monkeypatch.setattr(log, "warning", messages.append)
    values = Units.step(Units.with_points(), TemperatureOutside=math.nan, TemperatureIndoorAir=24.0, ModulatingPowerSignal=-1.0)
    assert math.isnan(values[AirConditioner.ElectricalPowerConsumption])
    assert not messages

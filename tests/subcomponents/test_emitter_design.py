"""The emitter's design point: its table, its checks, its log-mean excess and the heat of one emitter in another room."""

import math

import pytest

from hisim import loadtypes as lt
from hisim.loadtypes import HeatDistributionSystemType
from hisim.subcomponents.emitters import EmitterDesign

pytestmark = pytest.mark.base


class TestEmitterDesign:
    """The design point's log-mean excess over a room, and the conversion of an emitter's heat from one room to another."""

    @staticmethod
    @pytest.mark.parametrize(
        ("emitter", "design_supply_class", "expected_supply_in_celsius", "expected_return_in_celsius", "expected_exponent"),
        [
            (HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.CONVENTIONAL, 70.0, 55.0, 1.3),
            (HeatDistributionSystemType.RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE, 55.0, 45.0, 1.3),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.CONVENTIONAL, 55.0, 45.0, 1.2),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, lt.DesignSupplyClass.LOW_TEMPERATURE, 45.0, 35.0, 1.2),
            (HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.CONVENTIONAL, 35.0, 28.0, 1.1),
            (HeatDistributionSystemType.FLOORHEATING, lt.DesignSupplyClass.LOW_TEMPERATURE, 35.0, 28.0, 1.1),
        ],
    )
    def test_the_design_point_follows_the_table_of_the_emitter_type_and_the_design_supply_class(
        emitter: HeatDistributionSystemType,
        design_supply_class: lt.DesignSupplyClass,
        expected_supply_in_celsius: float,
        expected_return_in_celsius: float,
        expected_exponent: float,
    ) -> None:
        """Catches a cell of the table that drifted, or an exponent that follows the generator."""
        assert EmitterDesign.for_type_and_class(
            heat_distribution_system_type=emitter, design_supply_class=design_supply_class
        ) == EmitterDesign(
            maximal_supply_temperature_in_celsius=expected_supply_in_celsius,
            maximal_return_temperature_in_celsius=expected_return_in_celsius,
            exponent=expected_exponent,
        )

    @staticmethod
    @pytest.mark.parametrize("emitter", list(HeatDistributionSystemType))
    def test_a_design_point_at_stated_temperatures_keeps_the_exponent_of_its_type(emitter: HeatDistributionSystemType) -> None:
        """Catches a design point built from two temperatures that loses the type's exponent or swaps the temperatures."""
        design = EmitterDesign.at(
            heat_distribution_system_type=emitter,
            maximal_supply_temperature_in_celsius=52.5,
            maximal_return_temperature_in_celsius=41.0,
        )
        assert design.maximal_supply_temperature_in_celsius == 52.5
        assert design.maximal_return_temperature_in_celsius == 41.0
        assert (
            design.exponent
            == EmitterDesign.for_type_and_class(
                heat_distribution_system_type=emitter, design_supply_class=lt.DesignSupplyClass.CONVENTIONAL
            ).exponent
        )

    @staticmethod
    @pytest.mark.parametrize(
        ("emitter", "room_temperature_in_celsius", "expected_in_kelvin"),
        [
            (HeatDistributionSystemType.RADIATOR, 20.0, 15.0 / math.log(50.0 / 35.0)),
            (HeatDistributionSystemType.RADIATOR, 22.0, 15.0 / math.log(48.0 / 33.0)),
            (HeatDistributionSystemType.FLOORHEATING, 20.0, 7.0 / math.log(15.0 / 8.0)),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, 24.0, 10.0 / math.log(31.0 / 21.0)),
        ],
    )
    def test_the_log_mean_excess_is_that_of_the_design_supply_and_return_over_the_room(
        emitter: HeatDistributionSystemType, room_temperature_in_celsius: float, expected_in_kelvin: float
    ) -> None:
        """Catches a log-mean excess taken over 20 °C whatever the room, or with supply and return swapped."""
        design = EmitterDesign.for_type_and_class(
            heat_distribution_system_type=emitter, design_supply_class=lt.DesignSupplyClass.CONVENTIONAL
        )
        assert design.log_mean_excess_in_kelvin(room_temperature_in_celsius=room_temperature_in_celsius) == pytest.approx(
            expected_in_kelvin, rel=1e-15
        )

    @staticmethod
    @pytest.mark.parametrize("room_temperature_in_celsius", [28.0, 30.0, 40.0, math.nan])
    def test_a_room_not_below_the_design_return_is_refused(room_temperature_in_celsius: float) -> None:
        """Catches an undefined log-mean excess, such as floor heating returning at 28 °C into a 28 °C room."""
        with pytest.raises(ValueError, match="design return"):
            EmitterDesign.for_type_and_class(
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
                design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
            ).log_mean_excess_in_kelvin(room_temperature_in_celsius=room_temperature_in_celsius)

    @staticmethod
    def test_the_conversion_follows_the_log_mean_excess_to_the_exponent() -> None:
        """Catches a conversion without the exponent, inverted, or in the wrong direction: floor heating 7,000 W at 20 °C."""
        floor_heating = EmitterDesign.for_type_and_class(
            heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            design_supply_class=lt.DesignSupplyClass.CONVENTIONAL,
        )
        ratio = floor_heating.log_mean_excess_in_kelvin(room_temperature_in_celsius=22.0) / floor_heating.log_mean_excess_in_kelvin(
            room_temperature_in_celsius=20.0
        )
        in_the_warmer_room_in_watt = floor_heating.rating_for_room_in_watt(
            rating_in_watt=7000.0, rated_room_temperature_in_celsius=20.0, room_temperature_in_celsius=22.0
        )
        assert in_the_warmer_room_in_watt == pytest.approx(7000.0 * ratio**1.1, rel=1e-15)
        assert in_the_warmer_room_in_watt == pytest.approx(5574.4, abs=0.05)
        assert floor_heating.rating_for_room_in_watt(
            rating_in_watt=7000.0, rated_room_temperature_in_celsius=22.0, room_temperature_in_celsius=20.0
        ) == pytest.approx(8790.1, abs=0.05)
        assert floor_heating.rating_for_room_in_watt(
            rating_in_watt=in_the_warmer_room_in_watt, rated_room_temperature_in_celsius=22.0, room_temperature_in_celsius=20.0
        ) == pytest.approx(7000.0, rel=1e-14)

    @staticmethod
    @pytest.mark.parametrize("emitter", list(HeatDistributionSystemType))
    def test_between_equal_rooms_the_heat_is_bit_identical(emitter: HeatDistributionSystemType) -> None:
        """Catches a conversion that moves the heat at 20 °C by a rounding, which would move every twin and golden."""
        for rating_in_watt in (6633.000000000001, 8558.825, 16270.0):
            assert (
                EmitterDesign.for_type_and_class(
                    heat_distribution_system_type=emitter, design_supply_class=lt.DesignSupplyClass.CONVENTIONAL
                ).rating_for_room_in_watt(
                    rating_in_watt=rating_in_watt,
                    rated_room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
                    room_temperature_in_celsius=EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS,
                )
                == rating_in_watt
            )

    @staticmethod
    @pytest.mark.parametrize(
        ("supply_in_celsius", "return_in_celsius"),
        [
            (math.nan, 28.0),
            (35.0, math.nan),
            (math.inf, 28.0),
            (35.0, 35.0),
            (28.0, 35.0),
            (35.0, 20.0),
            (35.0, 19.0),
            (-300.0, -310.0),
        ],
    )
    def test_a_design_point_without_a_rating_is_refused_when_it_is_built(supply_in_celsius: float, return_in_celsius: float) -> None:
        """Catches a design point that is built but has no heat in the 20 °C room its rating is stated for."""
        with pytest.raises(ValueError, match="design return must lie above its rating's room of 20.0 °C and below its design supply"):
            EmitterDesign(
                maximal_supply_temperature_in_celsius=supply_in_celsius,
                maximal_return_temperature_in_celsius=return_in_celsius,
                exponent=1.1,
            )

    @staticmethod
    @pytest.mark.parametrize("exponent", [0.0, -1.1, math.nan, math.inf])
    def test_an_exponent_that_is_no_emitter_s_is_refused(exponent: float) -> None:
        """Catches an exponent at which the heat would not rise with the water's temperature, or would be undefined."""
        with pytest.raises(ValueError, match="exponent must be finite and above 0"):
            EmitterDesign(
                maximal_supply_temperature_in_celsius=35.0, maximal_return_temperature_in_celsius=28.0, exponent=exponent
            )

    @staticmethod
    def test_a_return_just_above_the_rated_room_still_has_a_rating() -> None:
        """Catches a check stricter than the log-mean excess, or one that lets a point through which that refuses."""
        design = EmitterDesign(
            maximal_supply_temperature_in_celsius=35.0, maximal_return_temperature_in_celsius=20.001, exponent=1.1
        )
        room_in_celsius = EmitterDesign.DESIGN_ROOM_TEMPERATURE_IN_CELSIUS
        assert design.log_mean_excess_in_kelvin(room_temperature_in_celsius=room_in_celsius) > 0.0

"""The Carnot law the air conditioner follows: its domain, its lift and the two efficiencies."""

from typing import Any, Callable, ClassVar, Dict

import pytest

from hisim.components.air_conditioner.refrigerant_cycle import RefrigerantCycle


@pytest.mark.base
@pytest.mark.parametrize(
    ("invalid_argument", "named_in_message"),
    [
        ({"eta_carnot": 0.0}, "eta_carnot"),
        ({"eta_carnot": 1.1}, "eta_carnot"),
        ({"eta_carnot": float("nan")}, "eta_carnot"),
        ({"eta_carnot": float("inf")}, "eta_carnot"),
        ({"evaporator_approach_in_kelvin": -1.0}, "evaporator approach"),
        ({"evaporator_approach_in_kelvin": float("nan")}, "evaporator approach"),
        ({"evaporator_approach_in_kelvin": float("inf")}, "evaporator approach"),
        ({"condenser_approach_in_kelvin": -1.0}, "condenser approach"),
        ({"condenser_approach_in_kelvin": float("nan")}, "condenser approach"),
        ({"condenser_approach_in_kelvin": float("inf")}, "condenser approach"),
        ({"minimal_refrigerant_lift_in_kelvin": 0.0}, "minimum refrigerant lift"),
        ({"minimal_refrigerant_lift_in_kelvin": float("nan")}, "minimum refrigerant lift"),
        ({"minimal_refrigerant_lift_in_kelvin": float("inf")}, "minimum refrigerant lift"),
    ],
)
def test_check_parameters_refuses_values_outside_the_domain(
    invalid_argument: dict[str, float], named_in_message: str
) -> None:
    """The one domain check of the cooling law refuses NaN, infinity and out-of-range values and names the parameter."""
    arguments: dict[str, float] = {
        "eta_carnot": 0.39,
        "evaporator_approach_in_kelvin": 12.0,
        "condenser_approach_in_kelvin": 10.0,
        "minimal_refrigerant_lift_in_kelvin": 10.0,
    }
    arguments.update(invalid_argument)

    with pytest.raises(ValueError, match=named_in_message):
        RefrigerantCycle.check_parameters(**arguments)


@pytest.mark.base
def test_check_parameters_accepts_the_domain_bounds() -> None:
    """eta_carnot of exactly 1 and approaches of exactly 0 K are inside the domain and pass without an exception."""
    RefrigerantCycle.check_parameters(
        eta_carnot=1.0,
        evaporator_approach_in_kelvin=0.0,
        condenser_approach_in_kelvin=0.0,
        minimal_refrigerant_lift_in_kelvin=0.01,
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("outdoor_air_temperature_in_celsius", "indoor_air_temperature_in_celsius", "expected_lift_in_kelvin"),
    [
        (35.0, 27.0, 30.0),  # the rating point: 35 + 10 - (27 - 12)
        (2.0, 24.0, 0.0),  # outdoor air 22 K below the indoor air: the approaches alone give no lift
        (-10.0, 24.0, -12.0),  # further down the unclamped lift is negative
    ],
)
def test_the_lift_is_the_condenser_minus_the_evaporator_temperature(
    outdoor_air_temperature_in_celsius: float, indoor_air_temperature_in_celsius: float, expected_lift_in_kelvin: float
) -> None:
    """The unclamped lift is the outdoor air plus 10 K minus the indoor air minus 12 K, and may be zero or negative."""
    lift_in_kelvin = RefrigerantCycle.refrigerant_lift_in_kelvin(
        cooled_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
        heated_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
        evaporator_approach_in_kelvin=12.0,
        condenser_approach_in_kelvin=10.0,
    )

    assert lift_in_kelvin == pytest.approx(expected_lift_in_kelvin, abs=1e-12)


class OneCycle:
    """A cycle with approaches of 12 K and 10 K, a grade of 0.5 and a minimum lift of 10 K."""

    PARAMETERS: ClassVar[Dict[str, float]] = {
        "evaporator_approach_in_kelvin": 12.0,
        "condenser_approach_in_kelvin": 10.0,
        "eta_carnot": 0.5,
        "minimal_refrigerant_lift_in_kelvin": 10.0,
    }


@pytest.mark.base
@pytest.mark.parametrize(
    ("indoor_air_temperature_in_celsius", "outdoor_air_temperature_in_celsius", "expected"),
    [
        (27.0, 35.0, 0.5 * 288.15 / 30.0),  # evaporator at 15 °C, condenser at 45 °C
        (27.0, 10.0, 0.5 * 288.15 / 10.0),  # a lift of 5 K is held at 10 K
    ],
)
def test_the_cooling_efficiency_divides_the_evaporator_temperature_by_the_lift(
    indoor_air_temperature_in_celsius: float, outdoor_air_temperature_in_celsius: float, expected: float
) -> None:
    """Catches the condenser temperature in the numerator, and a clamp that does not hold."""
    assert RefrigerantCycle.energy_efficiency_ratio(
        indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
        outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
        **OneCycle.PARAMETERS,
    ) == pytest.approx(expected, rel=1e-12)


@pytest.mark.base
@pytest.mark.parametrize(
    ("indoor_air_temperature_in_celsius", "outdoor_air_temperature_in_celsius", "expected"),
    [
        (20.0, 7.0, 0.5 * 303.15 / 35.0),  # condenser at 30 °C, evaporator at -5 °C
        (20.0, 35.0, 0.5 * 303.15 / 10.0),  # a lift of 7 K is held at 10 K
    ],
)
def test_the_heating_efficiency_divides_the_condenser_temperature_by_the_lift(
    indoor_air_temperature_in_celsius: float, outdoor_air_temperature_in_celsius: float, expected: float
) -> None:
    """Catches coils that stay where they are for cooling, and an evaporator temperature in the numerator."""
    assert RefrigerantCycle.coefficient_of_performance(
        indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
        outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
        **OneCycle.PARAMETERS,
    ) == pytest.approx(expected, rel=1e-12)


@pytest.mark.base
@pytest.mark.parametrize("law", [RefrigerantCycle.energy_efficiency_ratio, RefrigerantCycle.coefficient_of_performance])
@pytest.mark.parametrize("wrong", [{"eta_carnot": 1.2}, {"indoor_air_temperature_in_celsius": -300.0}])
def test_both_efficiencies_refuse_a_value_outside_their_domain(law: Callable[..., float], wrong: Dict[str, float]) -> None:
    """A grade above 1 and a coil below absolute zero raise."""
    arguments: Dict[str, Any] = {
        "indoor_air_temperature_in_celsius": 20.0, "outdoor_air_temperature_in_celsius": 7.0, **OneCycle.PARAMETERS, **wrong,
    }
    with pytest.raises(ValueError):
        law(**arguments)

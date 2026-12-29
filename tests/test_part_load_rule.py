"""The part-load rule: the memoryless law an L1 controller sets its device's part-load ratio by.

:meth:`hisim.part_load.PartLoadRule.next_part_load_ratio` is a pure function of the ratio the device ran with and the
store's start temperature and its end temperatures with and without the device. These tests check it case by case from its table, then iterate it as the simulator
does (each pass reads only the actual ratio and the store's end temperatures of the pass before) against synthetic stores
with one and with two heating devices, and against a real hot-water tank with a tap draw.
"""

import math
from typing import Callable, List, Sequence, Tuple

import pytest

from hisim.part_load import PartLoadRule
from tests.part_load_rigs import TankRig


class RuleIteration:
    """Plain iterations of the rule against synthetic stores, as the simulator's passes run it."""

    #: The target the tests aim at, in °C.
    TARGET_IN_CELSIUS: float = 60.0

    #: The middle of the target band, in °C.
    AIM_IN_CELSIUS: float = TARGET_IN_CELSIUS + PartLoadRule.TARGET_BAND_IN_KELVIN / 2.0

    @staticmethod
    def next_ratio(
        actual_ratio: float, *, start_in_celsius: float, end_in_celsius: float, end_without_device_in_celsius: float, target_in_celsius: float
    ) -> float:
        """Return the rule's next ratio for one device, with keyword arguments spelled as the rule's."""
        return PartLoadRule.next_part_load_ratio(
            actual_ratio=actual_ratio,
            start_temperature_in_celsius=start_in_celsius,
            end_temperature_in_celsius=end_in_celsius,
            end_temperature_without_circuit_in_celsius=end_without_device_in_celsius,
            target_temperature_in_celsius=target_in_celsius,
        )

    @classmethod
    def iterate(
        cls,
        store: Callable[[Sequence[float]], float],
        *,
        start_in_celsius: float,
        targets_in_celsius: Sequence[float],
        passes: int,
    ) -> List[Tuple[float, ...]]:
        """Return the ratios every device runs in each pass, the devices starting from 0 as after a switch-on.

        In each pass every controller applies the rule to the ratio its device ran in the pass before, the store's end
        temperature for those ratios and the one with its own device at 0; the devices then run the new ratios. Nothing
        else carries over.

        Args:
            store: The store's end temperature for the ratios of all devices, in °C.
            start_in_celsius: The store's start temperature, in °C.
            targets_in_celsius: The target of each device's controller, in °C.
            passes: How many passes to run.

        Returns:
            The ratios of every pass, one tuple per pass.
        """
        ratios: Tuple[float, ...] = tuple(0.0 for _ in targets_in_celsius)
        history: List[Tuple[float, ...]] = []
        for _ in range(passes):
            ratios = tuple(
                cls.next_ratio(
                    ratio,
                    start_in_celsius=start_in_celsius,
                    end_in_celsius=store(ratios),
                    end_without_device_in_celsius=store([*ratios[:device], 0.0, *ratios[device + 1 :]]),
                    target_in_celsius=target,
                )
                for device, (ratio, target) in enumerate(zip(ratios, targets_in_celsius, strict=True))
            )
            history.append(ratios)
        return history

    @staticmethod
    def concave_store(ratios: Sequence[float]) -> float:
        """Return the end temperature of a store from 58.4 °C that a draw would take to 57.6 °C, heated by one device.

        The rise flattens with the ratio, as a device holding its lift brings less heat to a warmer store; the whole
        step ends at 63.5 °C.
        """
        return 57.6 + 5.9 * -math.expm1(-1.5 * ratios[0]) / -math.expm1(-1.5)


@pytest.mark.base
@pytest.mark.parametrize(
    "case, actual_ratio, start_in_celsius, end_without_device_in_celsius, end_in_celsius, expected",
    [
        ("the store starts at the target", 0.5, 60.0, 58.0, 59.0, 0.0),
        ("the store starts above the target", 1.0, 61.0, 57.0, 59.0, 0.0),
        ("another device alone ends the store at the target", 0.5, 55.0, 60.0, 62.0, 0.0),
        ("another device alone ends the store above the target", 0.5, 55.0, 60.5, 62.0, 0.0),
        ("another device alone ends the store in the band, and so do both", 0.5, 55.0, 60.01, 60.03, 0.0),
        ("the store ends at the lower edge of the band", 0.4, 55.0, 54.0, 60.0, 0.4),
        ("the store ends at the upper edge of the band", 0.4, 55.0, 54.0, 60.05, 0.4),
        ("the device brings nothing", 0.4, 58.0, 57.0, 57.0, 1.0),
        ("the device cools the store", 0.4, 58.0, 57.0, 56.5, 1.0),
        # the end temperatures of a pass in which the device still ran, or the line would keep the ratio at 0
        ("the device ran nothing and the store ends below the target", 0.0, 55.0, 55.5, 56.0, 1.0),
        ("the whole step overshoots", 1.0, 58.4, 57.6, 63.5, (60.025 - 57.6) / (63.5 - 57.6)),
        ("a part step falls short", 0.5, 50.0, 49.0, 59.9, 0.5 * 11.025 / 10.9),
        ("a part step ends below the start under a draw", 0.1, 59.9, 57.0, 58.0, 0.1 * 3.025 / 1.0),
        ("the line asks for more than the whole step", 1.0, 58.0, 57.0, 59.0, 1.0),
        ("the store ends just above the band", 0.5, 50.0, 49.0, 60.0501, 0.5 * 11.025 / 11.0501),
    ],
)
def test_every_case_of_the_rules_table_gives_its_ratio(
    case: str,
    actual_ratio: float,
    start_in_celsius: float,
    end_without_device_in_celsius: float,
    end_in_celsius: float,
    expected: float,
) -> None:
    """Each row of the rule's table, at its edges: a wrong order of the cases or a wrong edge fails one row."""
    ratio = RuleIteration.next_ratio(
        actual_ratio,
        start_in_celsius=start_in_celsius,
        end_in_celsius=end_in_celsius,
        end_without_device_in_celsius=end_without_device_in_celsius,
        target_in_celsius=60.0,
    )
    assert ratio == pytest.approx(expected, rel=1e-12, abs=0.0), case


@pytest.mark.base
@pytest.mark.parametrize("actual_ratio", [-0.1, 1.5])
def test_a_ratio_outside_zero_to_one_is_refused(actual_ratio: float) -> None:
    """An actual ratio outside [0, 1] is a device or wiring error that would give a finite wrong ratio; it is refused."""
    with pytest.raises(ValueError, match="part-load rule"):
        RuleIteration.next_ratio(
            actual_ratio, start_in_celsius=50.0, end_in_celsius=60.0, end_without_device_in_celsius=50.0, target_in_celsius=60.0
        )


@pytest.mark.base
@pytest.mark.parametrize("actual_ratio", [0.1, 0.37, 1.0])
def test_the_aim_is_the_fixed_point_whatever_the_store_does_without_the_device(actual_ratio: float) -> None:
    """A store that ends at the aim keeps the actual ratio, whatever its start and its end without the device."""
    for start_in_celsius, end_without_device_in_celsius in ((40.0, 38.0), (55.0, 58.0), (59.9, 45.0)):
        ratio = RuleIteration.next_ratio(
            actual_ratio,
            start_in_celsius=start_in_celsius,
            end_in_celsius=RuleIteration.AIM_IN_CELSIUS,
            end_without_device_in_celsius=end_without_device_in_celsius,
            target_in_celsius=RuleIteration.TARGET_IN_CELSIUS,
        )
        assert ratio == actual_ratio


@pytest.mark.base
@pytest.mark.parametrize("draw_in_kelvin", [0.0, 3.0, 6.0])
def test_a_store_that_rises_in_proportion_to_the_ratio_lands_in_one_trial(draw_in_kelvin: float) -> None:
    """The line through the end without the device is exact, with a draw too: the second trial lands the store at the aim."""

    def linear_store(ratios: Sequence[float]) -> float:
        """Return the end temperature of a store from 55 °C that a draw cools and the whole step heats by 12 K."""
        return 55.0 - draw_in_kelvin + 12.0 * ratios[0]

    history = RuleIteration.iterate(
        linear_store, start_in_celsius=55.0, targets_in_celsius=[RuleIteration.TARGET_IN_CELSIUS], passes=4
    )
    assert history[0] == (1.0,)
    assert history[1][0] == pytest.approx((5.025 + draw_in_kelvin) / 12.0, rel=1e-12)
    assert history[2] == history[1] == history[3]


@pytest.mark.base
def test_a_concave_store_with_a_draw_ends_in_the_band_and_stays() -> None:
    """A store that a draw cools and whose rise flattens is reached in a few trials and then kept, pass after pass."""
    history = RuleIteration.iterate(
        RuleIteration.concave_store, start_in_celsius=58.4, targets_in_celsius=[RuleIteration.TARGET_IN_CELSIUS], passes=12
    )
    final_ratio = history[-1][0]
    end_in_celsius = RuleIteration.concave_store(history[-1])
    assert 60.0 <= end_in_celsius <= 60.0 + PartLoadRule.TARGET_BAND_IN_KELVIN
    settled_from = next(number for number, ratios in enumerate(history) if ratios[0] == final_ratio)
    assert settled_from <= 6
    assert all(ratios[0] == final_ratio for ratios in history[settled_from:])


@pytest.mark.base
@pytest.mark.parametrize(
    "case, collector_rise_in_kelvin, expected_ratios",
    [
        ("the collector does not reach the boiler's aim", 1.0, (1.0, (60.025 - 59.0) / 14.0)),
        ("the collector passes the boiler's aim and not its own", 8.0, (1.0, 0.0)),
        ("the collector reaches its own aim inside the step", 30.0, ((80.025 - 58.0) / 30.0, 0.0)),
    ],
)
def test_a_collector_and_a_boiler_with_their_own_targets_settle(
    case: str, collector_rise_in_kelvin: float, expected_ratios: Tuple[float, float]
) -> None:
    """A collector that aims at 80 °C and a boiler that aims at 60 °C settle: the boiler gives only what the sun leaves.

    The boiler sees what the tank would end at with the collector alone, so it stops at once when that is enough, and
    fills up to its own aim when it is not.
    """

    def shared_store(ratios: Sequence[float]) -> float:
        """Return the end temperature of a store from 58 °C that a collector heats and a boiler heats by 14 K."""
        return 58.0 + collector_rise_in_kelvin * ratios[0] + 14.0 * ratios[1]

    history = RuleIteration.iterate(shared_store, start_in_celsius=58.0, targets_in_celsius=[80.0, 60.0], passes=8)
    assert history[-1] == pytest.approx(expected_ratios, rel=1e-12), case
    assert history[-1] == history[-2] == history[-3]


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
@pytest.mark.parametrize("start_in_celsius", [57.0, 59.9])
def test_a_tank_with_a_tap_draw_ends_in_the_band_and_the_draw_raises_the_ratio(
    seconds_per_timestep: int, start_in_celsius: float
) -> None:
    """A real tank with a draw ends the iterated step in the band, at a higher ratio than without the draw.

    From 59.9 °C the 30 l draw takes far more than the 0.1 K the step still needs. A rule that takes the start
    temperature as the tank's end without the heater then alternates between the whole step and a small ratio; with
    the end temperature the tank publishes it settles.
    """

    def ruled(draw_in_liter_per_step: float) -> Tuple[List[float], float]:
        """Return the ratios and end temperature of a tank with a 70 °C heater and the given draw."""
        return TankRig.ruled_step(
            seconds_per_timestep=seconds_per_timestep,
            start_temperature_in_celsius=start_in_celsius,
            target_temperature_in_celsius=60.0,
            draw_in_liter_per_step=draw_in_liter_per_step,
            full_load_mass_flow_in_kg_per_second=0.2 * 900.0 / seconds_per_timestep,
            supply_temperature_in_celsius=70.0,
            passes=12,
        )

    with_draw_ratios, with_draw_end_in_celsius = ruled(30.0)
    without_draw_ratios, without_draw_end_in_celsius = ruled(0.0)
    for end_in_celsius in (with_draw_end_in_celsius, without_draw_end_in_celsius):
        assert 60.0 <= end_in_celsius <= 60.0 + PartLoadRule.TARGET_BAND_IN_KELVIN
    assert 0.0 < without_draw_ratios[-1] < with_draw_ratios[-1] < 1.0
    assert with_draw_ratios[-2] == with_draw_ratios[-1]

"""Convergence of the gas building-sizer twin in long steps, where the heating circuit can empty its buffer in one step.

Above 600 s the space-heating buffer is a start-of-step store, and the distribution circuit's controller limits the
fraction of the step the circuit runs so that the buffer does not fall below the room temperature, its floor. These
tests cover

* the ratio the circuit runs when its room valve moves while the buffer is held at that floor
  (:meth:`hisim.part_load.PartLoadCommand.requested_ratio_for_draw`): the rule alone, the rule iterated with a buffer,
  and the heat distribution system that applies it;
* the number of steps the simulator has to force in ``household_gas_building_sizer`` at 3600 s over the year and at 900 s
  over a winter fortnight, with a closing energy balance.
"""

from pathlib import Path
from typing import Any, ClassVar, Dict, List

import pytest

from hisim.component import SingleTimeStepValues
from hisim.components.heat_distribution_system import HeatDistribution, PositionHotWaterStorageInSystemSetup
from hisim.part_load import PartLoadCommand, StartOfStepPartLoadRule
from tests.test_heat_distribution_pump import HdsRig
from tests.test_heat_distribution_standing_convection import run_twin_over_window


class CircuitAtTheFloor:
    """The part-load command of a heat distribution system on fake inputs, and the buffer it draws from."""

    #: The relative tolerance of hand arithmetic: the rounding of a few products of 64-bit floats.
    ROUNDING: ClassVar[float] = 1e-12

    #: The buffer's end temperature without the circuit and its floor, in °C, and its fall per watt drawn, in K/W.
    END_WITHOUT_CIRCUIT_IN_CELSIUS: ClassVar[float] = 22.0
    FLOOR_IN_CELSIUS: ClassVar[float] = 20.0
    FALL_IN_KELVIN_PER_WATT: ClassVar[float] = 0.001

    def __init__(self) -> None:
        """Build the heat distribution system behind a buffer."""
        rig = HdsRig(PositionHotWaterStorageInSystemSetup.PARALLEL)
        self.command: PartLoadCommand = rig.hds.part_load_command
        self.stsv: SingleTimeStepValues = rig.stsv
        self.request: Any = rig.fakes[HeatDistribution.RequestedPartLoadRatio]

    def ratio(self, requested_ratio: float, previous_actual_ratio: float = 0.8, **changes: Any) -> float:
        """Return the ratio run after a pass of 3200 W at 0.8 of the step, with a valve now open for 5000 W."""
        self.stsv.set_output_value(self.request, requested_ratio)
        self.stsv.set_output_value(self.command.actual_ratio_channel, previous_actual_ratio)
        values: Dict[str, Any] = {
            "whole_step_power_in_watt": 5000.0,
            "previous_power_in_watt": 3200.0,
            "inlet_temperature_in_celsius": 35.0,
            "previous_inlet_temperature_in_celsius": 35.0,
            "force_convergence": False,
        }
        return self.command.requested_ratio_for_draw(self.stsv, **{**values, **changes})

    def buffer_end_temperatures_in_celsius(self, whole_step_powers_in_watt: List[float]) -> List[float]:
        """Return the buffer's end temperature after each pass, the valve giving one whole-step power per pass."""
        ratio, power, end_temperatures = 1.0, 0.0, [self.END_WITHOUT_CIRCUIT_IN_CELSIUS]
        for whole_step_power in whole_step_powers_in_watt:
            request = StartOfStepPartLoadRule.lowering_ratio(
                actual_ratio=ratio,
                end_temperature_in_celsius=end_temperatures[-1],
                end_temperature_without_circuit_in_celsius=self.END_WITHOUT_CIRCUIT_IN_CELSIUS,
                floor_temperature_in_celsius=self.FLOOR_IN_CELSIUS,
            )
            ratio = self.ratio(request, ratio, whole_step_power_in_watt=whole_step_power, previous_power_in_watt=power)
            power = ratio * whole_step_power
            end_temperatures.append(self.END_WITHOUT_CIRCUIT_IN_CELSIUS - power * self.FALL_IN_KELVIN_PER_WATT)
        return end_temperatures[1:]


@pytest.mark.base
@pytest.mark.parametrize(
    ("whole_step_power_in_watt", "expected_ratio"),
    [(5000.0, 0.6), (4000.0, 0.75), (2000.0, 1.0)],
    ids=["valve opened", "valve unchanged", "valve closed below the allowed power"],
)
def test_a_moved_valve_draws_the_power_the_controller_allows(whole_step_power_in_watt: float, expected_ratio: float) -> None:
    """Catches a circuit that draws more or less than the 3000 W (0.75 of the previous 4000 W) when its valve moves."""
    ratio = CircuitAtTheFloor().ratio(0.75, whole_step_power_in_watt=whole_step_power_in_watt)
    assert ratio == pytest.approx(expected_ratio, rel=CircuitAtTheFloor.ROUNDING)


@pytest.mark.base
@pytest.mark.parametrize(
    ("requested_ratio", "changes"),
    [
        (0.0, {}),
        (1.0, {}),
        (0.75, {"force_convergence": True}),
        (0.75, {"inlet_temperature_in_celsius": 35.0 + 2 * SingleTimeStepValues.CONVERGENCE_THRESHOLD}),
        (0.75, {"whole_step_power_in_watt": 0.0}),
        (0.75, {"whole_step_power_in_watt": -5000.0}),
        (0.75, {"previous_power_in_watt": 0.0}),
        (0.75, {"previous_actual_ratio": 0.0}),
    ],
)
def test_the_requested_ratio_holds_where_it_says_no_power(requested_ratio: float, changes: Dict[str, Any]) -> None:
    """Catches a division by zero after a shut valve, and a ratio taken from another supply or against a forced pass."""
    assert CircuitAtTheFloor().ratio(requested_ratio, **changes) == requested_ratio


@pytest.mark.base
def test_an_inlet_that_counts_as_converged_counts_as_unchanged() -> None:
    """Catches a tolerance tighter than the simulator's, which would switch the rule on and off within a settled step."""
    inlet_in_celsius = 35.0 + SingleTimeStepValues.CONVERGENCE_THRESHOLD / 2
    ratio = CircuitAtTheFloor().ratio(0.75, inlet_temperature_in_celsius=inlet_in_celsius)
    assert ratio == pytest.approx(0.6, rel=CircuitAtTheFloor.ROUNDING)


@pytest.mark.base
def test_a_ratio_out_of_range_and_a_power_that_is_no_number_are_refused() -> None:
    """Catches a wrong request, or a NaN power, that would run on as a whole step."""
    circuit = CircuitAtTheFloor()
    with pytest.raises(ValueError, match="a fraction from 0 to 1, not 1.2"):
        circuit.ratio(1.2)
    for name in ("whole_step_power_in_watt", "previous_power_in_watt"):
        ratio = circuit.ratio(0.75, **{name: float("nan")})
        with pytest.raises(ValueError, match="a fraction from 0 to 1, not nan"):
            circuit.command.publish_actual_ratio(circuit.stsv, ratio)


@pytest.mark.base
def test_the_buffer_stays_at_its_floor_while_the_valve_moves() -> None:
    """Catches a circuit that takes the buffer below its floor in every pass in which its valve opens.

    The buffer may give 2000 W. The first pass knows nothing of it and ends 2 K too low; from then on the valve may move
    without a further miss. After the pass in which the whole step fits (1500 W) the request is 1, which does not say
    how much more the buffer could give, so the next opening overshoots once and the pass after it is right.
    """
    ends = CircuitAtTheFloor().buffer_end_temperatures_in_celsius([4000.0, 5000.0, 3000.0, 1500.0, 3000.0, 3000.0])
    assert ends == pytest.approx([18.0, 20.0, 20.0, 20.5, 19.0, 20.0], rel=CircuitAtTheFloor.ROUNDING)


@pytest.mark.base
def test_the_heat_distribution_system_keeps_the_allowed_heat_when_its_valve_opens() -> None:
    """Catches the circuit reading its outputs of the previous pass after it has set them, and a stop after a shut valve."""
    rig = HdsRig(PositionHotWaterStorageInSystemSetup.PARALLEL)
    supply_and_room: Dict[str, float] = {"supply_in_celsius": 35.0, "room_in_celsius": 20.0}
    half_open = rig.step(valve_state=1, valve_opening=0.5, **supply_and_room).outputs
    opened = rig.step(valve_state=1, valve_opening=1.0, part_load_ratio=0.5, **supply_and_room).outputs
    heat, ratio = HeatDistribution.ThermalPowerDelivered, HeatDistribution.ActualPartLoadRatio
    assert 0.0 < opened[ratio] < 0.5
    assert opened[heat] == pytest.approx(0.5 * half_open[heat], rel=CircuitAtTheFloor.ROUNDING)
    assert rig.step(valve_state=0, **supply_and_room).outputs[ratio] == 0.0
    assert rig.step(valve_state=1, part_load_ratio=0.4, **supply_and_room).outputs[ratio] == 0.4


@pytest.mark.extendedbase
@pytest.mark.parametrize(
    ("seconds_per_timestep", "end_date", "most_forced_steps"),
    [(3600, "2022-01-01T00:00:00", 47), (900, "2021-01-15T00:00:00", 5)],
    ids=["3600 s, the year", "900 s, a fortnight"],
)
def test_the_gas_twin_settles_in_long_steps(tmp_path: Path, seconds_per_timestep: int, end_date: str, most_forced_steps: int) -> None:
    """Catches a circuit, valve or boiler that no longer settles with the others in a step, or a step that loses energy.

    At 3600 s 28 of the 8760 steps are forced, and 221 if the circuit runs the requested ratio when its valve has moved;
    47 were forced before the circuits ran fractions of a step. At 900 s the ratio changes nothing in this fortnight, none
    of whose 1344 steps is forced: there the test covers the valve and the boiler, with room for a few steps.
    """
    system = "energy_systems/household_gas_building_sizer.composed.energy_system.yaml"
    result = run_twin_over_window(tmp_path, system, seconds_per_timestep, "2021-01-01T00:00:00", end_date)
    assert result["verdict"] == "closes"
    assert result["failing_steps"] == 0
    assert result["loop_faults"] == 0
    assert result["forced_steps"] <= most_forced_steps

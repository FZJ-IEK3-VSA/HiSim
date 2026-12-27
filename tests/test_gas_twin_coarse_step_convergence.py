"""Convergence of the gas building-sizer twin in long steps, where the heating circuit can empty its buffer in one step.

Above 600 s the space-heating buffer is a start-of-step store, and the distribution circuit's controller limits the
fraction of the step the circuit runs so that the buffer does not fall below the room temperature, its floor. These
tests cover

* the ratio the circuit runs when its room valve moves while the buffer is held at that floor
  (:meth:`hisim.part_load.PartLoadCommand.draw_budget_in_watt`): the rule alone, the rule iterated with a buffer, and
  the heat distribution system that applies it;
* the number of steps the simulator has to force in ``household_gas_building_sizer`` at 3600 s over the year and at 900 s
  over a winter fortnight, with a closing energy balance.
"""

from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional

import pytest

from hisim.component import SingleTimeStepValues
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.hydronics import Water
from hisim.part_load import PartLoadCommand, StartOfStepPartLoadRule
from tests.test_heat_distribution_pump import HdsRig
from tests.test_heat_distribution_standing_convection import run_twin_over_window


class CircuitAtTheFloor:
    """The part-load command and the pipe water of a heat distribution system on fake inputs, and the buffer it draws from.

    The pipe water starts at the emitters' return temperature, so a circuit draws the emitters' heat and nothing else.
    """

    #: The relative tolerance of hand arithmetic: the rounding of a few products of 64-bit floats.
    ROUNDING: ClassVar[float] = 1e-12

    #: The supply temperature, in °C.
    SUPPLY_IN_CELSIUS: ClassVar[float] = 35.0

    #: The buffer's end temperature without the circuit and its floor, in °C, and its fall per watt drawn, in K/W.
    END_WITHOUT_CIRCUIT_IN_CELSIUS: ClassVar[float] = 22.0
    FLOOR_IN_CELSIUS: ClassVar[float] = 20.0
    FALL_IN_KELVIN_PER_WATT: ClassVar[float] = 0.001

    def __init__(self) -> None:
        """Build the heat distribution system behind a buffer."""
        rig = HdsRig()
        self.hds: HeatDistribution = rig.hds
        self.command: PartLoadCommand = rig.hds.part_load_command
        self.stsv: SingleTimeStepValues = rig.stsv
        self.request: Any = rig.fakes[HeatDistribution.RequestedPartLoadRatio]

    def budget_in_watt(self, requested_ratio: float, previous_actual_ratio: float = 0.8, **changes: Any) -> Optional[float]:
        """Return the draw allowed after a pass that drew 3200 W with a ratio of 0.8."""
        self.stsv.set_output_value(self.request, requested_ratio)
        self.stsv.set_output_value(self.command.actual_ratio_channel, previous_actual_ratio)
        values: Dict[str, Any] = {
            "previous_draw_in_watt": 3200.0,
            "inlet_temperature_in_celsius": self.SUPPLY_IN_CELSIUS,
            "previous_inlet_temperature_in_celsius": self.SUPPLY_IN_CELSIUS,
            "force_convergence": False,
        }
        return self.command.draw_budget_in_watt(self.stsv, **{**values, **changes})

    def ratio(self, requested_ratio: float, whole_step_power_in_watt: float, previous_actual_ratio: float = 0.8, **changes: Any) -> float:
        """Return the ratio run with a valve that is now open for a whole-step power."""
        budget = self.budget_in_watt(requested_ratio, previous_actual_ratio, **changes)
        if budget is None:
            return requested_ratio
        flow = HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
        return self.hds.pipe_water_node.running_fraction_for_draw(
            draw_w=budget,
            requested_fraction=requested_ratio,
            t0_c=self.SUPPLY_IN_CELSIUS - whole_step_power_in_watt / (flow * Water.SPECIFIC_HEAT_J_PER_KG_K),
            t_in_c=self.SUPPLY_IN_CELSIUS,
            mass_flow_kg_per_s=flow,
            heat_delivered_w=whole_step_power_in_watt,
            dt_s=self.hds.my_simulation_parameters.seconds_per_timestep,
        )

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
            ratio = self.ratio(request, whole_step_power, ratio, previous_draw_in_watt=power)
            power = ratio * whole_step_power
            end_temperatures.append(self.END_WITHOUT_CIRCUIT_IN_CELSIUS - power * self.FALL_IN_KELVIN_PER_WATT)
        return end_temperatures[1:]


@pytest.mark.base
@pytest.mark.parametrize(
    ("whole_step_power_in_watt", "expected_ratio"),
    [(5000.0, 0.6), (4000.0, 0.75), (2000.0, 1.0)],
    ids=["valve opened", "valve unchanged", "valve closed below the allowed power"],
)
def test_a_moved_valve_draws_the_heat_the_controller_allows(whole_step_power_in_watt: float, expected_ratio: float) -> None:
    """Catches a circuit that draws more or less than the 3000 W (0.75 of the previous 4000 W) when its valve moves."""
    ratio = CircuitAtTheFloor().ratio(0.75, whole_step_power_in_watt)
    assert ratio == pytest.approx(expected_ratio, rel=CircuitAtTheFloor.ROUNDING)


@pytest.mark.base
@pytest.mark.parametrize(
    ("requested_ratio", "changes"),
    [
        (0.0, {}),
        (1.0, {}),
        (0.75, {"force_convergence": True}),
        (0.75, {"inlet_temperature_in_celsius": 35.0 + 2 * SingleTimeStepValues.CONVERGENCE_THRESHOLD}),
        (0.75, {"previous_draw_in_watt": 0.0}),
        (0.75, {"previous_draw_in_watt": -3200.0}),
        (0.75, {"previous_actual_ratio": 0.0}),
    ],
)
def test_no_draw_is_allowed_where_the_requested_ratio_holds(requested_ratio: float, changes: Dict[str, Any]) -> None:
    """Catches a division by zero after a shut valve, and a ratio taken from another supply or against a forced pass."""
    assert CircuitAtTheFloor().budget_in_watt(requested_ratio, **changes) is None


@pytest.mark.base
def test_an_inlet_that_counts_as_converged_counts_as_unchanged() -> None:
    """Catches a tolerance tighter than the simulator's, which would switch the rule on and off within a settled step."""
    inlet_in_celsius = 35.0 + SingleTimeStepValues.CONVERGENCE_THRESHOLD / 2
    ratio = CircuitAtTheFloor().ratio(0.75, 5000.0, inlet_temperature_in_celsius=inlet_in_celsius)
    assert ratio == pytest.approx(0.6, rel=CircuitAtTheFloor.ROUNDING)


@pytest.mark.base
def test_a_ratio_out_of_range_and_a_draw_that_is_no_number_are_refused() -> None:
    """Catches a wrong request, or a NaN draw, that would run on as a ratio of 0 or 1."""
    circuit = CircuitAtTheFloor()
    with pytest.raises(ValueError, match="a fraction from 0 to 1, not 1.2"):
        circuit.budget_in_watt(1.2)
    ratio = circuit.ratio(0.75, 5000.0, previous_draw_in_watt=float("nan"))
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
def test_the_heat_distribution_system_keeps_the_allowed_draw_when_its_valve_opens() -> None:
    """Catches the circuit reading its outputs of the previous pass after it has set them, and a stop after a shut valve."""
    rig = HdsRig()
    supply_and_room: Dict[str, float] = {"supply_in_celsius": 35.0, "room_in_celsius": 20.0}
    half_open = rig.step(valve_state=1, valve_opening=0.5, **supply_and_room).outputs
    opened = rig.step(valve_state=1, valve_opening=1.0, part_load_ratio=0.5, **supply_and_room).outputs
    ratio = HeatDistribution.ActualPartLoadRatio
    assert 0.0 < opened[ratio] < 0.5
    half_open_draw, opened_draw = (
        outputs[HeatDistribution.WaterMassFlowHDS]
        * (outputs[HeatDistribution.WaterTemperatureInlet] - outputs[HeatDistribution.WaterTemperatureOutput])
        for outputs in (half_open, opened)
    )
    assert opened_draw == pytest.approx(0.5 * half_open_draw, rel=1e-9)
    assert rig.step(valve_state=0, **supply_and_room).outputs[ratio] == 0.0
    assert rig.step(valve_state=1, part_load_ratio=0.4, **supply_and_room).outputs[ratio] == 0.4


@pytest.mark.extendedbase
@pytest.mark.parametrize(
    ("seconds_per_timestep", "end_date", "most_forced_steps"),
    [(3600, "2022-01-01T00:00:00", 70), (900, "2021-01-15T00:00:00", 5)],
    ids=["3600 s, the year", "900 s, a fortnight"],
)
def test_the_gas_twin_settles_in_long_steps(tmp_path: Path, seconds_per_timestep: int, end_date: str, most_forced_steps: int) -> None:
    """Catches a circuit, valve or boiler that no longer settles with the others in a step, or a step that loses energy.

    At 3600 s 58 of the 8760 steps are forced: the temperature of the pipe water lets the room depend on the valve on a
    buffer at its floor, and without the pipe water 28 are forced. At 900 s the ratio changes nothing in this fortnight, none
    of whose 1344 steps is forced: there the test covers the valve and the boiler, with room for a few steps.
    """
    system = "energy_systems/household_gas_building_sizer.composed.energy_system.yaml"
    result = run_twin_over_window(tmp_path, system, seconds_per_timestep, "2021-01-01T00:00:00", end_date)
    assert result["verdict"] == "closes"
    assert result["failing_steps"] == 0
    assert result["loop_faults"] == 0
    assert result["forced_steps"] <= most_forced_steps

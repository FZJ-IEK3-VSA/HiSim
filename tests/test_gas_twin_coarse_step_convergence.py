"""Convergence of the gas building-sizer twin in long steps, where the heating circuit can empty its buffer in one step.

Above 600 s the space-heating buffer is a start-of-step store, and the distribution circuit's controller limits the
fraction of the step the circuit runs so that the buffer does not fall below the room temperature, its floor. These
tests cover

* the allowed draw and the running fraction the circuit uses when its draw changes, mostly because its room valve moves,
  while the buffer is held at that floor (:meth:`hisim.part_load.PartLoadCommand.draw_budget_in_watt` and
  :meth:`hisim.components.pipe_water_node.PipeWaterNode.running_fraction_for_draw`): the rule alone, the rule iterated
  with a buffer, and the heat distribution system that applies it;
* the number of steps the simulator has to force in ``household_gas_building_sizer`` at 3600 s over the year and at 900 s
  over a winter fortnight, with a closing energy balance and the same heat at both step lengths.
"""

from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional

import pytest

from hisim.component import ComponentOutput, SingleTimeStepValues
from hisim.components.heat_distribution_system import HeatDistribution, HeatDistributionController, HeatDistributionControllerConfig
from hisim.components.heat_distribution_system.heat_distribution_system import EmitterLawDidNotConvergeError
from hisim.config import SizingContext
from hisim.hydronics import Water
from hisim.loadtypes import DesignSupplyClass
from hisim.part_load import PartLoadCommand, StartOfStepPartLoadRule
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig
from tests.test_heat_distribution_pump import HdsRig
from tests.test_heat_distribution_standing_convection import run_twin_over_window


class CircuitAtTheFloor:
    """The part-load command and the pipe water of a heat distribution system on fake inputs, and the buffer it draws from.

    :meth:`ratio` defaults the pipe water's start temperature to the emitters' return so linear hand arithmetic holds,
    and also accepts an explicit ``pipe_start_in_celsius`` to exercise nonzero pipe-water storage. :meth:`run_pass` runs
    the heat distribution system starting from its default 21 °C pipe water, so it stores heat in the pipes as well.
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
        self.rig: HdsRig = HdsRig()
        self.hds: HeatDistribution = self.rig.hds
        self.command: PartLoadCommand = self.hds.part_load_command
        self.stsv: SingleTimeStepValues = self.rig.stsv
        self.request: ComponentOutput = self.rig.fakes[HeatDistribution.RequestedPartLoadRatio]

    def budget_in_watt(
        self,
        requested_ratio: float,
        *,
        previous_draw_in_watt: float = 3200.0,
        previous_actual_ratio: float = 0.8,
        inlet_temperature_in_celsius: float = SUPPLY_IN_CELSIUS,
        force_convergence: bool = False,
    ) -> Optional[float]:
        """Return the draw allowed after a pass that drew 3200 W in 0.8 of the step from 35 °C."""
        return self.command.draw_budget_in_watt(
            requested_ratio=requested_ratio,
            previous_draw_in_watt=previous_draw_in_watt,
            previous_actual_ratio=previous_actual_ratio,
            inlet_temperature_in_celsius=inlet_temperature_in_celsius,
            previous_inlet_temperature_in_celsius=self.SUPPLY_IN_CELSIUS,
            force_convergence=force_convergence,
        )

    def ratio(
        self,
        requested_ratio: float,
        *,
        whole_step_power_in_watt: float = 5000.0,
        pipe_start_in_celsius: Optional[float] = None,
        **changes: Any,
    ) -> float:
        """Return the ratio run after that pass with a valve now open for 5000 W in a whole step."""
        budget = self.budget_in_watt(requested_ratio, **changes)
        if budget is None:
            return requested_ratio
        flow = HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
        t0_c = (
            self.SUPPLY_IN_CELSIUS - whole_step_power_in_watt / (flow * Water.SPECIFIC_HEAT_J_PER_KG_K)
            if pipe_start_in_celsius is None
            else pipe_start_in_celsius
        )
        return self.hds.pipe_water_node.running_fraction_for_draw(
            draw_w=budget,
            requested_fraction=requested_ratio,
            t0_c=t0_c,
            t_in_c=self.SUPPLY_IN_CELSIUS,
            mass_flow_kg_per_s=flow,
            heat_delivered_w=whole_step_power_in_watt,
            dt_s=self.hds.my_simulation_parameters.seconds_per_timestep,
        )

    def run_pass(
        self, *, valve_opening: float = 1.0, requested_ratio: float = 1.0, supply_in_celsius: float = 35.0, force_convergence: bool = False
    ) -> Dict[str, float]:
        """Run the next pass of the same step, a valve opening of 0 being shut; return the circuit's outputs by name."""
        self.rig.hds.i_restore_state()
        values = {
            HeatDistribution.State: float(valve_opening > 0.0),
            HeatDistribution.ValveOpening: valve_opening,
            HeatDistribution.WaterTemperatureInput: supply_in_celsius,
            HeatDistribution.ResidenceTemperatureIndoorAir: 20.0,
            HeatDistribution.RequestedPartLoadRatio: requested_ratio,
        }
        return AllInputsRig.step(self.rig.hds, self.stsv, self.rig.fakes, values, force_convergence=force_convergence)

    @staticmethod
    def heat_drawn_from_the_buffer_in_watt(outputs: Dict[str, float]) -> float:
        """Return what the buffer books for the circuit, from the flow and the two temperatures the circuit publishes."""
        fall_in_kelvin = outputs[HeatDistribution.WaterTemperatureInlet] - outputs[HeatDistribution.WaterTemperatureOutput]
        return outputs[HeatDistribution.WaterMassFlowHDS] * Water.SPECIFIC_HEAT_J_PER_KG_K * fall_in_kelvin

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
            ratio = self.ratio(
                request, whole_step_power_in_watt=whole_step_power, previous_draw_in_watt=power, previous_actual_ratio=ratio
            )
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
        (0.75, {"inlet_temperature_in_celsius": 35.0 - 2 * SingleTimeStepValues.CONVERGENCE_THRESHOLD}),
        (0.75, {"previous_draw_in_watt": 0.0}),
        (0.75, {"previous_draw_in_watt": -3200.0}),
        (0.75, {"previous_actual_ratio": 0.0}),
    ],
)
def test_no_draw_is_allowed_where_the_requested_ratio_holds(requested_ratio: float, changes: Dict[str, Any]) -> None:
    """Catches a division by zero after a shut valve, and a ratio taken from another supply or against a forced pass."""
    assert CircuitAtTheFloor().budget_in_watt(requested_ratio, **changes) is None


@pytest.mark.base
@pytest.mark.parametrize(
    ("pipe_start_in_celsius", "relation"),
    [(20.0, "below"), (32.0, "above")],
    ids=["cold pipe water", "warm pipe water"],
)
def test_a_moved_valve_with_pipe_water_storage_solves_the_nonlinear_draw(pipe_start_in_celsius: float, relation: str) -> None:
    """Catches a solver that ignores pipe-water warming or cooling when meeting the 3000 W budget."""
    circuit = CircuitAtTheFloor()
    ratio = circuit.ratio(0.75, whole_step_power_in_watt=5000.0, pipe_start_in_celsius=pipe_start_in_celsius)
    linear_ratio = 3000.0 / 5000.0
    assert (ratio < linear_ratio) if relation == "below" else (ratio > linear_ratio)
    dt_s = circuit.hds.my_simulation_parameters.seconds_per_timestep
    step = circuit.hds.pipe_water_node.advance_part_of_a_step(
        running_fraction=ratio,
        t0_c=pipe_start_in_celsius,
        t_in_c=CircuitAtTheFloor.SUPPLY_IN_CELSIUS,
        mass_flow_kg_per_s=HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
        heat_delivered_w=5000.0,
        room_temperature_c=20.0,
        dt_s=dt_s,
    )
    assert step.heat_in_j / dt_s == pytest.approx(3000.0, rel=1e-9)


@pytest.mark.base
def test_a_circuit_that_would_draw_nothing_runs_the_whole_step() -> None:
    """Catches a division by zero where the whole heating step takes no heat from the buffer at all."""
    assert CircuitAtTheFloor().ratio(0.75, whole_step_power_in_watt=0.0) == 1.0


@pytest.mark.base
def test_a_cooling_pass_after_a_heating_pass_keeps_its_requested_ratio() -> None:
    """Catches a cooling pass applying the previous heating pass's draw budget and overriding its requested ratio to 1."""
    rig = HdsRig(cooling_enabled=True)
    heating_values = {
        HeatDistribution.State: 1.0,
        HeatDistribution.ValveOpening: 1.0,
        HeatDistribution.WaterTemperatureInput: 22.0,
        HeatDistribution.ResidenceTemperatureIndoorAir: 20.0,
        HeatDistribution.RequestedPartLoadRatio: 0.8,
    }
    rig.hds.i_restore_state()
    heated = AllInputsRig.step(rig.hds, rig.stsv, rig.fakes, heating_values)
    assert heated[HeatDistribution.ActualPartLoadRatio] == pytest.approx(0.8)
    cooling_values = {
        HeatDistribution.State: -1.0,
        HeatDistribution.ValveOpening: 1.0,
        HeatDistribution.WaterTemperatureInput: 22.0,
        HeatDistribution.ResidenceTemperatureIndoorAir: 24.0,
        HeatDistribution.RequestedPartLoadRatio: 0.4,
    }
    rig.hds.i_restore_state()
    cooled = AllInputsRig.step(rig.hds, rig.stsv, rig.fakes, cooling_values)
    assert cooled[HeatDistribution.ActualPartLoadRatio] == pytest.approx(0.4)
    assert cooled[HeatDistribution.ThermalPowerDelivered] < 0.0

    # Cooling pass whose emitter exchange is zero (supply >= room, returning -0.0) must also keep its requested ratio.
    rig.hds.i_restore_state()
    AllInputsRig.step(rig.hds, rig.stsv, rig.fakes, heating_values)
    zero_exchange_cooling = {
        **cooling_values,
        HeatDistribution.WaterTemperatureInput: 22.0,
        HeatDistribution.ResidenceTemperatureIndoorAir: 20.0,
    }
    rig.hds.i_restore_state()
    cooled_zero = AllInputsRig.step(rig.hds, rig.stsv, rig.fakes, zero_exchange_cooling)
    assert cooled_zero[HeatDistribution.ActualPartLoadRatio] == pytest.approx(0.4)


@pytest.mark.base
def test_heat_distribution_controller_holds_ratio_in_forced_passes_with_warm_pipe_water() -> None:
    """Catches a forced pass recomputing RequestedPartLoadRatio from live buffer temperatures and oscillating."""
    config = HeatDistributionControllerConfig.preset_building_derived("HeatDistributionController").resolve(
        SizingContext(
            heating_load_in_watt=HdsRig.EMITTER_DESIGN_LOAD_IN_WATT,
            set_heating_temperature_in_celsius=20.0,
            generator_design_supply_class=DesignSupplyClass.LOW_TEMPERATURE,
        )
    )
    controller = HeatDistributionController(
        config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 3600)
    )
    stsv, fakes = AllInputsRig.build(controller)
    # Mark the buffer end-temperature input as connected so StartOfStepPartLoadControl.runs_fractions() is True.
    controller.part_load.end_temperature_channel.source_output = fakes[controller.part_load.end_temperature_channel.field_name]
    controller.i_restore_state()
    base = {
        HeatDistributionController.HeatingSeason: 1.0,
        HeatDistributionController.TemperatureIndoorAir: 19.5,
        HeatDistributionController.TemperatureIndoorAirAtStartOfStepInCelsius: 20.0,
        HeatDistributionController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        HeatDistributionController.EffectiveSetCoolingTemperatureInCelsius: 24.0,
        controller.part_load.end_temperature_channel.field_name: 19.0,
        controller.part_load.end_temperature_without_circuit_channel.field_name: 22.0,
        controller.part_load.actual_ratio_channel.field_name: 0.81,
    }
    free_out = AllInputsRig.step(controller, stsv, fakes, base, timestep=1, force_convergence=False)
    assert free_out[HeatDistributionController.State] == 1
    # In forced passes, varying buffer end temperature must not recompute or alternate RequestedPartLoadRatio.
    forced_above = AllInputsRig.step(
        controller,
        stsv,
        fakes,
        {**base, controller.part_load.end_temperature_channel.field_name: 20.5},
        timestep=1,
        force_convergence=True,
    )
    forced_below = AllInputsRig.step(
        controller,
        stsv,
        fakes,
        {**base, controller.part_load.end_temperature_channel.field_name: 18.5},
        timestep=1,
        force_convergence=True,
    )
    assert forced_above[HeatDistributionController.RequestedPartLoadRatio] == pytest.approx(0.81)
    assert forced_below[HeatDistributionController.RequestedPartLoadRatio] == pytest.approx(0.81)
    assert forced_above[HeatDistributionController.ValveOpening] == free_out[HeatDistributionController.ValveOpening]
    assert forced_below[HeatDistributionController.ValveOpening] == free_out[HeatDistributionController.ValveOpening]


@pytest.mark.base
def test_an_inlet_that_counts_as_converged_counts_as_unchanged() -> None:
    """Catches a tolerance tighter than the simulator's, which would switch the rule on and off within a settled step."""
    inlet_in_celsius = 35.0 + SingleTimeStepValues.CONVERGENCE_THRESHOLD / 2
    ratio = CircuitAtTheFloor().ratio(0.75, inlet_temperature_in_celsius=inlet_in_celsius)
    assert ratio == pytest.approx(0.6, rel=CircuitAtTheFloor.ROUNDING)


@pytest.mark.base
def test_a_ratio_out_of_range_and_a_draw_that_is_no_number_are_refused() -> None:
    """Catches a wrong request, invalid previous ratio, or non-finite draw/inlet that would run on silently."""
    circuit = CircuitAtTheFloor()
    with pytest.raises(ValueError, match="a fraction from 0 to 1, not 1.2"):
        circuit.budget_in_watt(1.2)
    for bad_prev_ratio in (-0.1, 1.5, float("nan")):
        with pytest.raises(ValueError, match="a fraction from 0 to 1"):
            circuit.budget_in_watt(0.75, previous_actual_ratio=bad_prev_ratio)
    for bad_draw in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="previous_draw_in_watt must be finite"):
            circuit.budget_in_watt(0.75, previous_draw_in_watt=bad_draw)
    for bad_inlet in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="inlet temperatures must be finite"):
            circuit.budget_in_watt(0.75, inlet_temperature_in_celsius=bad_inlet)
    with pytest.raises(ValueError, match="heat_delivered_w must be finite and >= 0 W"):
        circuit.ratio(0.75, whole_step_power_in_watt=float("nan"))


@pytest.mark.base
def test_the_buffer_is_back_at_its_floor_one_pass_after_a_whole_step() -> None:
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
    circuit = CircuitAtTheFloor()
    half_open = circuit.run_pass(valve_opening=0.5)
    opened = circuit.run_pass(requested_ratio=0.5)
    ratio = HeatDistribution.ActualPartLoadRatio
    assert 0.0 < opened[ratio] < 0.5
    half_open_draw_in_watt, opened_draw_in_watt = (circuit.heat_drawn_from_the_buffer_in_watt(outputs) for outputs in (half_open, opened))
    assert opened_draw_in_watt == pytest.approx(0.5 * half_open_draw_in_watt, rel=1e-9)
    settled = circuit.run_pass(requested_ratio=opened[ratio])
    assert settled[ratio] == pytest.approx(opened[ratio], rel=CircuitAtTheFloor.ROUNDING)
    assert circuit.run_pass(valve_opening=0.0)[ratio] == 0.0
    assert circuit.run_pass(requested_ratio=0.4)[ratio] == 0.4


@pytest.mark.base
@pytest.mark.parametrize("force_convergence", [False, True], ids=["free pass", "forced pass"])
def test_the_circuit_delivers_or_stores_what_it_draws_and_a_forced_pass_runs_the_requested_ratio(force_convergence: bool) -> None:
    """Catches a forced pass that still changes the controller's ratio, and heat that gets lost between buffer, pipe water and building."""
    circuit = CircuitAtTheFloor()
    circuit.run_pass(valve_opening=0.5)
    opened = circuit.run_pass(requested_ratio=0.5, force_convergence=force_convergence)
    assert (opened[HeatDistribution.ActualPartLoadRatio] == 0.5) is force_convergence
    drawn_in_watt = circuit.heat_drawn_from_the_buffer_in_watt(opened)
    stored_in_watt = opened[HeatDistribution.ThermalEnergyIncreaseInPipeWater] * 3600.0 / circuit.hds.my_simulation_parameters.seconds_per_timestep
    assert stored_in_watt != 0.0
    assert drawn_in_watt == pytest.approx(opened[HeatDistribution.ThermalPowerDelivered] + stored_in_watt, rel=1e-9)


@pytest.mark.base
def test_a_supply_temperature_that_is_no_number_stops_the_run() -> None:
    """Catches a NaN supply that passes for an unchanged one and runs on as a part of a step."""
    circuit = CircuitAtTheFloor()
    circuit.run_pass()
    with pytest.raises(EmitterLawDidNotConvergeError, match="an excess of nan K"):
        circuit.run_pass(requested_ratio=0.5, supply_in_celsius=float("nan"))


class GasTwin:  # pylint: disable=too-few-public-methods
    """The gas building-sizer twin with the predefined occupancy, run from 1 January 2021."""

    FILE: ClassVar[str] = "energy_systems/household_gas_building_sizer.composed.energy_system.yaml"

    @classmethod
    def run(cls, tmp_path: Path, seconds_per_timestep: int, end_date: str) -> Dict[str, Any]:
        """Return the metrics of the run, whose energy balance has to close with every component declared."""
        result = run_twin_over_window(tmp_path, cls.FILE, seconds_per_timestep, "2021-01-01T00:00:00", end_date)
        assert result["verdict"] == "closes"
        assert result["failing_steps"] == 0
        assert result["loop_faults"] == 0
        assert not result["undeclared"]
        return result


@pytest.mark.extendedbase
@pytest.mark.parametrize(
    ("seconds_per_timestep", "end_date", "most_forced_steps"),
    [(3600, "2022-01-01T00:00:00", 47), (900, "2021-01-15T00:00:00", 0)],
    ids=["3600 s, the year", "900 s, a fortnight"],
)
def test_the_gas_twin_settles_in_long_steps(tmp_path: Path, seconds_per_timestep: int, end_date: str, most_forced_steps: int) -> None:
    """Catches a circuit, valve or boiler that no longer settles with the others in a step, or a step that loses energy.

    At 3600 s 28 of the 8760 steps are forced, and 219 if the circuit runs the requested ratio when its valve has moved;
    47 were forced before the circuits ran fractions of a step. At 900 s the ratio changes nothing in this fortnight, none
    of whose 1344 steps is forced: there the test covers the valve and the boiler.
    """
    assert GasTwin.run(tmp_path, seconds_per_timestep, end_date)["forced_steps"] <= most_forced_steps


@pytest.mark.extendedbase
def test_a_january_fortnight_gets_the_same_heat_at_3600_s_as_at_900_s(tmp_path: Path) -> None:
    """Catches a ratio that settles and closes its balance but gives the building another heat.

    The building gets 963.2 kWh at 3600 s and 982.6 kWh at 900 s, 2.0 % less; hourly steps lose that much with the requested
    ratio too. No step of the fortnight is forced at 3600 s; with the requested ratio 21 are.
    """
    hourly, quarter_hourly = (GasTwin.run(tmp_path, seconds, "2021-01-15T00:00:00") for seconds in (3600, 900))
    assert hourly["forced_steps"] == 0
    assert hourly["delivered_kwh"] == pytest.approx(quarter_hourly["delivered_kwh"], rel=0.025)

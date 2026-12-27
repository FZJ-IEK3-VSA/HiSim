"""Part load of the boiler's hot-water charge: the controller commands the ratio, the boiler runs it.

* ``GenericBoilerController`` publishes the part-load ratio and its target: 0 while the charge does not run, exactly 1
  at and below the threshold, and above it the ratio :class:`hisim.part_load.PartLoadRule` gives for the ratio the
  boiler ran and the tank's end temperatures with and without the boiler. It keeps no part-load memory, and under ``force_convergence``
  it publishes the ratio the boiler ran.
* ``GenericBoiler`` books the commanded fraction of its full-load charge: the averaged flow at the full-load supply,
  the heat that flow carries and the fraction of the fuel, and reports the ratio it ran. Space heating ignores the
  ratio.
"""

from typing import Dict

import pytest

from hisim import hydronics
from hisim.components import generic_boiler
from hisim.config import SizingContext
from hisim.loadtypes import HeatingMode
from tests.part_load_rigs import BoilerControllerRig, BoilerRig, Parameters, Rig


class ControllerPass:
    """One pass of the boiler controller on its rig."""

    #: A step well after the controller's minimum resting time from the simulation start.
    TIMESTEP: int = 1000

    @classmethod
    def run(cls, controller: generic_boiler.GenericBoilerController, stsv: object, force_convergence: bool = False) -> Dict:
        """Simulate one pass and return the controller's mode, ratio and target."""
        controller.i_simulate(cls.TIMESTEP, stsv, force_convergence)  # type: ignore[arg-type]  # the rig's step values
        return {
            "mode": Rig.output(stsv, controller.operating_mode_channel),
            "requested_ratio": Rig.output(stsv, controller.dhw_part_load.requested_ratio_channel),
            "target_c": Rig.output(stsv, controller.dhw_part_load.target_channel),
        }


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep, extra", [(60, {}), (600, {}), (900, {"part_load_above_seconds": 900})])
def test_at_and_below_the_threshold_a_running_charge_gets_exactly_one(seconds_per_timestep: int, extra: Dict) -> None:
    """A charge that runs gets the ratio 1.0 in every pass, however hot the tank ends; 60 s results rest on that."""
    controller, stsv, fakes = BoilerControllerRig.build(seconds_per_timestep, **extra)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=75.0)
    controller.i_save_state()
    for _ in range(6):
        controller.i_restore_state()
        published = ControllerPass.run(controller, stsv)
        assert published["mode"] == HeatingMode.DOMESTIC_HOT_WATER.value
        assert published["requested_ratio"] == 1.0


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_a_charge_that_does_not_run_gets_zero_and_the_target_is_the_warm_water_aim(seconds_per_timestep: int) -> None:
    """With the tank above its switch-on point the ratio is 0; the target published is the 60 °C warm-water aim."""
    controller, stsv, fakes = BoilerControllerRig.build(seconds_per_timestep)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=58.0, tank_end_c=57.0)
    published = ControllerPass.run(controller, stsv)
    assert published["mode"] != HeatingMode.DOMESTIC_HOT_WATER.value
    assert published["requested_ratio"] == 0.0
    assert published["target_c"] == controller.warm_water_temperature_aim_in_celsius == 60.0


@pytest.mark.base
def test_above_the_threshold_the_controller_applies_the_rule_to_the_actual_ratio_and_the_tank() -> None:
    """At 900 s the ratio is the rule's: the line from the tank's end without the boiler to its end at the ratio it ran."""
    controller, stsv, fakes = BoilerControllerRig.build(900)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=64.0, actual_ratio=0.8)
    expected = 0.8 * (60.025 - 45.0) / (64.0 - 45.0)  # the aim is the middle of the 0.05 K band above 60 °C
    assert ControllerPass.run(controller, stsv)["requested_ratio"] == pytest.approx(expected, rel=1e-12)


@pytest.mark.base
def test_above_the_threshold_a_draw_in_the_same_step_raises_the_ratio() -> None:
    """The ratio counts from the 38 °C a draw would leave the tank at without the boiler, not from its 45 °C start."""
    controller, stsv, fakes = BoilerControllerRig.build(900)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=64.0, actual_ratio=0.8, tank_end_without_boiler_c=38.0)
    expected = 0.8 * (60.025 - 38.0) / (64.0 - 38.0)
    assert ControllerPass.run(controller, stsv)["requested_ratio"] == pytest.approx(expected, rel=1e-12)


@pytest.mark.base
@pytest.mark.parametrize("prepares_hot_water", [True, False])
def test_a_controller_with_a_tank_must_be_wired_to_all_three_values_the_rule_reads(prepares_hot_water: bool) -> None:
    """An input left unwired would read 0 and give a wrong ratio without a message, so the build must refuse it."""
    config = generic_boiler.GenericBoilerControllerConfig.preset_modulating("BoilerController").resolve(
        SizingContext(maximal_thermal_power_in_watt=20000, minimal_thermal_power_in_watt=2000)
    )
    config.with_domestic_hot_water_preparation = prepares_hot_water
    part_load = generic_boiler.GenericBoilerController(
        my_simulation_parameters=Parameters.one_day(900), config=config
    ).dhw_part_load
    for channel in (part_load.end_temperature_channel, part_load.end_temperature_without_circuit_channel, part_load.actual_ratio_channel):
        assert channel.is_mandatory is prepares_hot_water


@pytest.mark.base
def test_the_controller_keeps_no_part_load_memory_between_passes_or_steps() -> None:
    """The same inputs give the same ratio in every pass and after every save and restore.

    A controller that kept part-load memory, a search or a pass count, would answer the same inputs differently in a
    later pass or a later step.
    """
    controller, stsv, fakes = BoilerControllerRig.build(900)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=64.0, actual_ratio=1.0)
    controller.i_save_state()
    first = ControllerPass.run(controller, stsv)["requested_ratio"]
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=50.0, actual_ratio=0.3)
    for _ in range(3):
        controller.i_restore_state()
        ControllerPass.run(controller, stsv)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=64.0, actual_ratio=1.0)
    controller.i_restore_state()
    assert ControllerPass.run(controller, stsv)["requested_ratio"] == first
    controller.i_save_state()
    controller.i_restore_state()
    assert ControllerPass.run(controller, stsv)["requested_ratio"] == first


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep, held_ratio", [(900, 0.42), (60, 1.0)])
def test_under_force_convergence_the_controller_publishes_the_actual_ratio(seconds_per_timestep: int, held_ratio: float) -> None:
    """A forced pass publishes the ratio the boiler ran, whatever the tank reads, so the charge stops changing.

    At and below the threshold the ratio keeps its last unforced value, exactly 1 for a running charge, as without
    part load.
    """
    controller, stsv, fakes = BoilerControllerRig.build(seconds_per_timestep)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=64.0, actual_ratio=1.0)
    controller.i_save_state()
    ControllerPass.run(controller, stsv)
    BoilerControllerRig.set_inputs(stsv, fakes, tank_start_c=45.0, tank_end_c=50.0, actual_ratio=0.42)
    for _ in range(3):
        controller.i_restore_state()
        assert ControllerPass.run(controller, stsv, force_convergence=True)["requested_ratio"] == held_ratio


@pytest.mark.base
def test_the_boiler_books_the_commanded_fraction_of_its_heat_and_burns_at_the_part_load_efficiency() -> None:
    """At a ratio below 1 flow and heat scale and the supply stays; the fuel is the heat over the part-load efficiency.

    At full signal the ratio 0.6 runs the burner at 12 kW on the condensing gas curve, where the 55 °C return gives
    0.877 + (0.978 - 0.877 - 0.0030 * 30) * 0.4 / 0.7 + 0.0030 * 5 = 0.898285714, not the full-load 0.892 or the
    30 % floor's 0.903. The booked heat is still 0.6 of the whole step's, so the fuel is that heat over 0.898285714
    rather than 0.6 of the full-load fuel (hisim-ef6u).
    """
    full = BoilerRig.charge(900, requested_ratio=1.0)
    part = BoilerRig.charge(900, requested_ratio=0.6)
    assert part["supply_c"] == full["supply_c"] == 70.0
    assert part["flow_kg_per_s"] == pytest.approx(0.6 * full["flow_kg_per_s"], rel=1e-12)
    assert part["heat_w"] == hydronics.circuit_power_w(
        mass_flow_kg_per_s=part["flow_kg_per_s"], t_supply_c=70.0, t_return_c=55.0
    )
    assert part["heat_w"] == pytest.approx(0.6 * full["heat_w"], rel=1e-12)
    expected_efficiency = 0.877 + 0.011 * 0.4 / 0.7 + 0.015
    assert part["fuel_w"] == pytest.approx(part["heat_w"] / expected_efficiency, rel=1e-12)
    assert part["fuel_wh"] == pytest.approx(part["fuel_w"] * 900.0 / 3600.0, rel=1e-12)
    assert (part["actual_ratio"], full["actual_ratio"]) == (0.6, 1.0)


@pytest.mark.base
def test_a_hot_water_charge_at_ratio_zero_books_nothing_and_reports_zero() -> None:
    """In hot-water mode a commanded ratio of 0 gives no flow, no heat and no fuel, and the boiler reports ratio 0.

    This is the step the controller's minimum running time holds in hot-water mode while the tank already starts at
    the aim: the rule commands 0, and the burner must not fire. The circuit then supplies its 55 °C return, as an
    idle circuit does, not the 70 °C of a full-load charge (hisim-hydronics-fxix.23).
    """
    idle = BoilerRig.charge(900, requested_ratio=0.0)
    assert (idle["flow_kg_per_s"], idle["heat_w"], idle["fuel_w"], idle["fuel_wh"]) == (0.0, 0.0, 0.0, 0.0)
    assert idle["supply_c"] == 55.0
    assert idle["actual_ratio"] == 0.0


@pytest.mark.base
def test_space_heating_ignores_the_hot_water_ratio() -> None:
    """A space-heating step books the same at a hot-water ratio of 0 and of 1, and reports a hot-water ratio of 0.

    A boiler that scaled its space-heating charge by the hot-water ratio would idle the buffer whenever the tank needs
    no hot water; one that reported the hot-water ratio in a space-heating or off step would feed the controller's
    rule a ratio its hot-water charge never ran.
    """
    assert BoilerRig.charge(900, requested_ratio=0.0, mode=HeatingMode.SPACE_HEATING) == BoilerRig.charge(
        900, requested_ratio=1.0, mode=HeatingMode.SPACE_HEATING
    )
    assert BoilerRig.charge(900, requested_ratio=1.0, mode=HeatingMode.SPACE_HEATING)["actual_ratio"] == 0.0
    assert BoilerRig.charge(900, requested_ratio=1.0, mode=HeatingMode.OFF)["actual_ratio"] == 0.0


@pytest.mark.base
@pytest.mark.parametrize("requested_ratio", [-0.1, 1.5])
def test_a_requested_ratio_outside_zero_to_one_is_refused(requested_ratio: float) -> None:
    """A controller that sent a requested ratio outside [0, 1] fails the boiler's step instead of scaling by it."""
    with pytest.raises(ValueError, match="a part-load ratio is a fraction from 0 to 1"):
        BoilerRig.charge(900, requested_ratio=requested_ratio)


@pytest.mark.base
def test_the_threshold_parameters_reach_the_controller() -> None:
    """A controller built for a 900 s run with the threshold at 900 s does not run part load."""
    controller, _, _ = BoilerControllerRig.build(900, part_load_above_seconds=900)
    assert not controller.dhw_part_load.runs_part_load
    assert Parameters.one_day(900).runs_part_load()

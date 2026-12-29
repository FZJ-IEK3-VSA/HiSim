"""Part-load modulation, run-time budgeting, and modulating-preset turndown tests for GenericBoiler."""

from typing import Callable

import pytest

from hisim import loadtypes as lt
from hisim.components import generic_boiler
from hisim.components.generic_boiler import GenericBoilerController, GenericBoilerControllerConfig
from hisim.components.generic_boiler.burner import BurnerModulation, CombustionEfficiencyCurve
from hisim.config import DisplayConfig, SizingContext
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from tests.test_generic_boiler import BoilerStep, BurnerSequence, DistributionFlowCase


@pytest.mark.base
@pytest.mark.parametrize(
    "preset",
    [
        generic_boiler.GenericBoilerConfig.preset_condensing_gas,
        generic_boiler.GenericBoilerConfig.preset_oil,
        generic_boiler.GenericBoilerConfig.preset_hydrogen,
    ],
)
def test_modulating_boiler_presets_default_to_twenty_percent_turndown(
    preset: Callable[[str], generic_boiler.GenericBoilerConfig],
) -> None:
    """Modulating gas, oil, and hydrogen presets default to 20 % turndown (5:1 modulation ratio).

    With a non-zero minimal power floor, small DHW top-ups cycle (tau < 1) and leave the remaining
    step budget for space heating rather than stretching across 100 % of the step.
    """
    ctx = SizingContext(heating_load_in_watt=8_000.0, number_of_apartments=1)
    resolved = preset("Boiler").resolve(ctx)
    assert resolved.maximal_thermal_power_in_watt == pytest.approx(8_800.0)
    assert resolved.minimal_thermal_power_in_watt == pytest.approx(0.2 * 8_800.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("preset_name", "expected_is_modulating"),
    [("preset_modulating", 1.0), ("preset_on_off", 0.0)],
)
def test_the_controller_publishes_whether_it_modulates_and_the_boiler_reads_it_by_default(
    preset_name: str, expected_is_modulating: float
) -> None:
    """The boiler's efficiency law needs the controller's modulation capability, not a guess from the control signal.

    The controller publishes 1 for the modulating preset and 0 for the on/off preset; the boiler's default connections
    wire that output to its IsModulating input, so an on/off pellet or wood-chip burner keeps its full-power efficiency.
    """
    from hisim import component as cp  # pylint: disable=import-outside-toplevel  # keeps the test module light
    from tests import functions_for_testing as fft  # pylint: disable=import-outside-toplevel  # as above

    config = getattr(GenericBoilerControllerConfig, preset_name)("BoilerController").resolve(
        SizingContext(maximal_thermal_power_in_watt=20000, minimal_thermal_power_in_watt=2000)
    )
    controller = GenericBoilerController(SimulationParameters.one_day_only(2021, 60), config, DisplayConfig())
    fft.add_global_index_of_components([controller])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([controller]))
    controller.publish(stsv=stsv, state=controller.initial_state())
    assert stsv.values[controller.is_modulating_channel.global_index] == expected_is_modulating

    boiler, _, _ = BoilerStep.build()
    connections = boiler.get_default_connections_from_controller_generic_boiler()
    assert any(
        connection.target_input_name == generic_boiler.GenericBoiler.IsModulating
        and connection.source_output_name == GenericBoilerController.IsModulating
        for connection in connections
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("control_signal", "requested_ratio", "expected_efficiency"),
    [
        # Full signal, ratio 0.6: 12 kW part-load power, above the 30 % clamp. On the 35 °C return the curve gives
        # 0.877 + (0.978 - 0.877 - 0.0030 * 30) * 0.4 / 0.7 + 0.0030 * 25 = 0.958285714, not the 0.963 floor value.
        (1.0, 0.6, 0.877 + 0.011 * 0.4 / 0.7 + 0.075),
        # Half signal, ratio 0.5: 10 kW commanded, 5 kW part-load power, which the curve keeps at its 30 % value,
        # 0.877 + 0.011 + 0.0030 * 25 = 0.963, while the commanded power's efficiency is 0.877 + 0.011 * 0.5 / 0.7
        # + 0.075 = 0.959857143.
        (0.5, 0.5, 0.877 + 0.011 + 0.075),
    ],
)
def test_a_space_heating_charge_keeps_its_flow_heat_and_supply_and_burns_at_the_part_load_efficiency(
    control_signal: float, requested_ratio: float, expected_efficiency: float
) -> None:
    """A space-heating charge (hisim-ef6u) burns at the efficiency of the power it runs, including above 30 % load.

    A 2-20 kW condensing gas boiler on a 10 K lift and a 35 °C return publishes the ratio's share of the whole step's
    flow and heat at the same supply, and reports the ratio for space heating and 0 for hot water. The fuel is that
    heat over the part-load power's efficiency, not the efficiency at full power or the 30 % floor.
    """
    full_boiler, full = BoilerStep.run(
        control_signal=control_signal,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=10.0,
        space_heating_return=35.0,
    )
    boiler, part = BoilerStep.run(
        control_signal=control_signal,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=10.0,
        space_heating_return=35.0,
        requested_space_heating_ratio=requested_ratio,
    )
    assert part(boiler.water_output_temperature_sh_channel) == full(full_boiler.water_output_temperature_sh_channel)
    for name in (
        "water_output_mass_flow_sh_channel",
        "thermal_output_power_sh_channel",
    ):
        assert part(getattr(boiler, name)) == pytest.approx(
            requested_ratio * full(getattr(full_boiler, name)), rel=1e-12
        ), name
    heat_in_watt = part(boiler.thermal_output_power_sh_channel)
    assert part(boiler.total_fuel_input_power_channel) == pytest.approx(
        heat_in_watt / expected_efficiency, rel=1e-12
    )
    assert part(boiler.space_heating_part_load_command.actual_ratio_channel) == requested_ratio
    assert part(boiler.dhw_part_load_command.actual_ratio_channel) == 0.0


@pytest.mark.base
def test_a_burner_cycles_at_its_minimal_power_when_the_part_load_ratio_lies_below_it() -> None:
    """A part-load ratio below the burner's minimal power runs ``p = max(r, p_min)``: the minimal power.

    A 2-20 kW burner commanded 20 kW at ratios 0.25, 0.05 and 0 burns at 5 kW, 2 kW and 0 W. At 0.05 the efficiency
    is the curve's at 2 kW, which the curve keeps at its 30 % value; the step's heat is still the ratio's share and
    its fuel the heat over that efficiency, 952 W / 0.963.
    """
    burner = BurnerModulation(
        minimal_power_in_watt=2000.0,
        maximal_power_in_watt=20000.0,
        efficiency_curve=CombustionEfficiencyCurve(
            efficiency_at_full_load=0.877, efficiency_at_part_load=0.978, condensing_gain_per_kelvin=0.0030
        ),
    )
    assert burner.part_load_power_in_watt(commanded_power_in_watt=20000.0, part_load_ratio=0.25) == 5000.0
    assert burner.part_load_power_in_watt(commanded_power_in_watt=20000.0, part_load_ratio=0.05) == 2000.0
    assert burner.part_load_power_in_watt(commanded_power_in_watt=20000.0, part_load_ratio=0.0) == 0.0

    full_boiler, full = BoilerStep.run(
        control_signal=1.0, operating_mode=HeatingMode.SPACE_HEATING.value, lift=10.0, space_heating_return=35.0
    )
    boiler, part = BoilerStep.run(
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=10.0,
        space_heating_return=35.0,
        requested_space_heating_ratio=0.05,
    )
    heat_in_watt = part(boiler.thermal_output_power_sh_channel)
    assert heat_in_watt == pytest.approx(0.05 * full(full_boiler.thermal_output_power_sh_channel), rel=1e-12)
    expected_efficiency = 0.877 + 0.011 + 0.0030 * (60.0 - 35.0)
    assert part(boiler.total_fuel_input_power_channel) == pytest.approx(
        heat_in_watt / expected_efficiency, rel=1e-12
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("preset", "expected_efficiency"),
    [
        # Pellets: 0.878 at full load on the GCV, booked on the NCV, so 0.878 * (18.89 / 17.52) on the booking basis.
        (generic_boiler.GenericBoilerConfig.preset_pellets, 0.878 * (18.89 / 17.52)),
        # Wood chips: 0.939 at full load, already on the NCV the boiler books on.
        (generic_boiler.GenericBoilerConfig.preset_wood_chips, 0.939),
    ],
)
def test_an_on_off_solid_fuel_burner_at_part_load_burns_at_its_full_power_efficiency(
    preset: Callable[[str], generic_boiler.GenericBoilerConfig], expected_efficiency: float
) -> None:
    """An on/off pellet or wood-chip burner cycles at full power, so its part-load ratio does not lower efficiency.

    At a ratio of 0.25 the burner runs 25 % of the step at its commanded 12 kW and burns 3000 W of fuel for
    3000 W * eta_full of heat. The pellet and wood-chip curves rise with load (eta_30 < eta_100), so applying the
    modulating part-load law would lower efficiency and raise fuel in the wrong direction (hisim-ef6u).
    """
    boiler, fuel_power_in_watt, space_heating_heat_in_watt, _ = BurnerSequence.fuel_burnt_per_step(
        preset,
        900,
        [BurnerSequence.ASK_TO_BURN],
        requested_space_heating_ratios=[0.25],
        is_modulating=False,
    )
    assert boiler.config.energy_carrier in (lt.LoadTypes.PELLETS, lt.LoadTypes.WOOD_CHIPS)
    assert fuel_power_in_watt[0] == pytest.approx(0.25 * BurnerSequence.MAXIMAL_POWER_IN_WATT, rel=1e-12)
    assert space_heating_heat_in_watt[0] == pytest.approx(
        0.25 * BurnerSequence.MAXIMAL_POWER_IN_WATT * expected_efficiency, rel=1e-12
    )


@pytest.mark.base
def test_a_boiler_without_is_modulating_wired_is_refused_instead_of_guessing_the_law() -> None:
    """An unconnected IsModulating input must fail loudly, not default an on/off burner onto the modulating law."""
    boiler, stsv, fakes = BoilerStep.build()
    values = {
        "signal": 1.0,
        "mode": HeatingMode.SPACE_HEATING.value,
        "lift_k": 10.0,
        "sh_ret": 35.0,
        "set_c": BoilerStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
        "requested_sh_ratio": 0.25,
    }
    for name, fake in zip(BoilerStep.INPUT_ORDER, fakes, strict=True):
        stsv.set_output_value(fake, values.get(name, 0.0))
    boiler.is_modulating_channel.source_output = None
    with pytest.raises(ValueError, match="IsModulating"):
        boiler.i_simulate(0, stsv, False)


@pytest.mark.base
@pytest.mark.parametrize(
    "preset",
    [generic_boiler.GenericBoilerConfig.preset_pellets, generic_boiler.GenericBoilerConfig.preset_wood_chips],
)
def test_a_solid_fuel_boiler_paired_with_a_modulating_controller_is_refused(
    preset: Callable[[str], generic_boiler.GenericBoilerConfig],
) -> None:
    """A pellet or wood-chip burner is on/off; a modulating controller paired with it must be refused, not applied."""
    with pytest.raises(ValueError, match="on/off burner"):
        BurnerSequence.fuel_burnt_per_step(
            preset,
            900,
            [BurnerSequence.ASK_TO_BURN],
            requested_space_heating_ratios=[0.5],
            is_modulating=True,
        )


@pytest.mark.base
@pytest.mark.parametrize(
    ("preset", "is_modulating"),
    [
        (generic_boiler.GenericBoilerConfig.preset_condensing_gas, True),
        (generic_boiler.GenericBoilerConfig.preset_oil, True),
        (generic_boiler.GenericBoilerConfig.preset_hydrogen, True),
        (generic_boiler.GenericBoilerConfig.preset_pellets, False),
        (generic_boiler.GenericBoilerConfig.preset_wood_chips, False),
    ],
)
def test_every_boiler_preset_burns_the_same_fuel_at_60_900_and_3600_s_within_1_percent(
    preset: Callable[[str], generic_boiler.GenericBoilerConfig], is_modulating: bool
) -> None:
    """The part-load efficiency law keeps every preset's fuel at 60, 900 and 3600 s within the 1 % step-length rule.

    A modulating preset runs 60 s at signal 0.5 and whole steps at the matching ratio at 900 and 3600 s; an on/off
    preset runs half its 60 s steps at full power and the coarse steps at ratio 0.5. The 60 s run stays on the
    full-step efficiency (no part-load movement), and both coarse step lengths agree with it within 1 %.
    """
    heating_mode = float(HeatingMode.SPACE_HEATING.value)
    full_command = (1.0, heating_mode, 5.0)
    if is_modulating:
        boiler_60, fuel_60, _, _ = BurnerSequence.fuel_burnt_per_step(
            preset,
            60,
            [(0.5, heating_mode, 5.0)] * 120,
            is_modulating=True,
        )
        _, _, full_heat, _ = BurnerSequence.fuel_burnt_per_step(
            preset, 3600, [full_command], is_modulating=True
        )
        commanded_power = boiler_60.burner.commanded_power_in_watt(control_signal=0.5)
        assert all(power == pytest.approx(commanded_power, rel=1e-12) for power in fuel_60)
        ratio = (
            fuel_60[0]
            * boiler_60.burner.efficiency_at(burner_power_in_watt=commanded_power, return_temperature_in_celsius=35.0)
            / full_heat[0]
        )
        reference_fuel = fuel_60[0]
    else:
        commands_60 = [BurnerSequence.ASK_TO_BURN] * 60 + [BurnerSequence.ASK_TO_STOP] * 60
        _, fuel_60, _, _ = BurnerSequence.fuel_burnt_per_step(
            preset, 60, commands_60, is_modulating=False
        )
        ratio = 0.5
        reference_fuel = sum(fuel_60) / len(fuel_60)
        assert reference_fuel == pytest.approx(0.5 * BurnerSequence.MAXIMAL_POWER_IN_WATT, rel=1e-12)
    for seconds_per_timestep in (900, 3600):
        steps = 7200 // seconds_per_timestep
        _, fuel_power, _, _ = BurnerSequence.fuel_burnt_per_step(
            preset,
            seconds_per_timestep,
            [full_command] * steps,
            requested_space_heating_ratios=[ratio] * steps,
            is_modulating=is_modulating,
        )
        mean_fuel = sum(fuel_power) / len(fuel_power)
        assert mean_fuel == pytest.approx(reference_fuel, rel=0.01), (
            preset.__name__,
            seconds_per_timestep,
            mean_fuel,
            reference_fuel,
        )


@pytest.mark.base
def test_the_rest_of_a_hot_water_step_charges_the_buffer_and_both_fuels_add_up() -> None:
    """An on/off hot-water charge at 0.6 and a space-heating remainder at 0.4 fire in one step; their fuels add up.

    On/off: the hot-water charge runs 0.6 of the step at its commanded power and the space-heating remainder the
    other 0.4; the boiler's fuel power is the sum of both, and it reports both ratios.
    """
    _, hot_water_alone = BoilerStep.run(
        control_signal=1.0,
        operating_mode=HeatingMode.DOMESTIC_HOT_WATER.value,
        lift=20.0,
        hot_water_return=45.0,
        requested_hot_water_ratio=0.6,
        requested_space_heating_ratio=0.0,
        is_modulating=0.0,
    )
    _, space_heating_alone = BoilerStep.run(
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=10.0,
        space_heating_return=35.0,
        requested_space_heating_ratio=0.4,
        is_modulating=0.0,
    )
    boiler, both = BoilerStep.run(
        control_signal=1.0,
        operating_mode=HeatingMode.DOMESTIC_HOT_WATER.value,
        lift=20.0,
        hot_water_return=45.0,
        space_heating_return=35.0,
        requested_hot_water_ratio=0.6,
        requested_space_heating_ratio=0.4,
        remainder_signal=1.0,
        remainder_lift=10.0,
        is_modulating=0.0,
    )
    assert both(boiler.thermal_output_power_dhw_channel) == pytest.approx(
        hot_water_alone(boiler.thermal_output_power_dhw_channel)
    )
    assert both(boiler.thermal_output_power_sh_channel) == pytest.approx(
        space_heating_alone(boiler.thermal_output_power_sh_channel)
    )
    assert both(boiler.total_fuel_input_power_channel) == pytest.approx(
        hot_water_alone(boiler.total_fuel_input_power_channel)
        + space_heating_alone(boiler.total_fuel_input_power_channel)
    )
    assert both(boiler.dhw_part_load_command.actual_ratio_channel) == 0.6
    assert both(boiler.space_heating_part_load_command.actual_ratio_channel) == 0.4


@pytest.mark.base
def test_a_modulating_hot_water_charge_at_full_signal_leaves_no_time_for_a_remainder() -> None:
    """A modulating hot-water charge at ratio 0.6 and full signal runs the whole step at 12 kW, leaving no remainder.

    Its implied run time is 0.6 * 20 / 12 = 1 step, so a space-heating remainder requested in the same step cannot
    also run: the boiler publishes no space-heating firing and neither firing runs longer than the step (hisim-ef6u).
    """
    boiler, both = BoilerStep.run(
        control_signal=1.0,
        operating_mode=HeatingMode.DOMESTIC_HOT_WATER.value,
        lift=20.0,
        hot_water_return=45.0,
        space_heating_return=35.0,
        requested_hot_water_ratio=0.6,
        requested_space_heating_ratio=0.4,
        remainder_signal=1.0,
        remainder_lift=10.0,
        is_modulating=1.0,
    )
    assert both(boiler.thermal_output_power_dhw_channel) > 0.0
    assert both(boiler.thermal_output_power_sh_channel) == 0.0
    assert both(boiler.space_heating_part_load_command.actual_ratio_channel) == 0.0


@pytest.mark.base
def test_a_cycling_modulating_hot_water_charge_runs_the_remainder_in_the_time_it_leaves() -> None:
    """A modulating hot-water charge below its minimal power cycles for half the step; the remainder takes the rest.

    At full signal the 2-20 kW burner has commanded power 20 kW. A hot-water ratio of 0.05 runs at its 2 kW minimum
    for 0.05 * 20 / 2 = 0.5 of the step, leaving 0.5 for a space-heating remainder of 0.5. The remainder runs at
    0.5 * 20 / 0.5 = 20 kW for the remaining 0.5, so the two implied run times add to exactly 1 (hisim-ef6u).
    """
    boiler, both = BoilerStep.run(
        control_signal=1.0,
        operating_mode=HeatingMode.DOMESTIC_HOT_WATER.value,
        lift=20.0,
        hot_water_return=45.0,
        space_heating_return=35.0,
        requested_hot_water_ratio=0.05,
        requested_space_heating_ratio=0.5,
        remainder_signal=1.0,
        remainder_lift=10.0,
        is_modulating=1.0,
    )
    hot_water_power = both(boiler.thermal_output_power_dhw_channel)
    space_heating_power = both(boiler.thermal_output_power_sh_channel)
    assert hot_water_power > 0.0 and space_heating_power > 0.0
    # The remainder at 20 kW for half the step has the efficiency of 20 kW and half the full-step fuel.
    full_boiler, full = BoilerStep.run(
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=10.0,
        space_heating_return=35.0,
        requested_space_heating_ratio=1.0,
        is_modulating=1.0,
    )
    assert space_heating_power == pytest.approx(0.5 * full(full_boiler.thermal_output_power_sh_channel), rel=1e-12)
    total_fuel = both(boiler.total_fuel_input_power_channel)
    assert total_fuel == pytest.approx(
        hot_water_power / (0.877 + 0.011 + 0.0030 * 15.0) + space_heating_power / (0.877 + 0.0030 * 25.0),
        rel=1e-12,
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("is_modulating", "requested_ratio"),
    [
        (1.0, 0.6),
        (0.0, 0.25),
    ],
)
def test_a_boiler_on_the_distribution_flow_at_part_load_burns_the_ratio_of_its_whole_step_fuel(
    is_modulating: float, requested_ratio: float
) -> None:
    """Catches a part-load ratio that lowers the power the burner fires at instead of the time it fires.

    On a 70 °C return the 80 °C supply limit holds the whole-step heat at 0.27 * 4180 * 10 = 11286 W. An on/off burner
    gives it cycling at 20 kW and an efficiency of 0.877, a modulating one at 12786.2 W and 0.882668. During the
    requested ratio of the step the burner fires as it would over the whole step, so the efficiency stays.
    """
    full_boiler, full = BoilerStep.run(
        space_heating_flow_in_kg_per_second=DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND,
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=5.0,
        space_heating_return=70.0,
        is_modulating=is_modulating,
    )
    boiler, part = BoilerStep.run(
        space_heating_flow_in_kg_per_second=DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND,
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=5.0,
        space_heating_return=70.0,
        requested_space_heating_ratio=requested_ratio,
        is_modulating=is_modulating,
    )
    assert part(boiler.water_output_temperature_sh_channel) == pytest.approx(
        70.0 + requested_ratio * (80.0 - 70.0), rel=1e-12
    )
    heat_in_watt = part(boiler.thermal_output_power_sh_channel)
    assert heat_in_watt == pytest.approx(
        requested_ratio * full(full_boiler.thermal_output_power_sh_channel), rel=1e-12
    )
    whole_step_efficiency = 0.882668 if is_modulating else 0.877
    assert part(boiler.total_fuel_input_power_channel) == pytest.approx(heat_in_watt / whole_step_efficiency, rel=1e-6)

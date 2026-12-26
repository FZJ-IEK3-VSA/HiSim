"""The heat pump's hot-water L1 controller transitions, charge-end margin, and explicit-state pass isolation.

Split out from ``tests/test_heat_pump_flow_booking.py`` to keep both test modules focused and within the file-size cap.
"""

from typing import ClassVar, Dict, Tuple

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.more_advanced_heat_pump.controller_dhw import (
    HeatPumpDhwState,
    MoreAdvancedHeatPumpHPLibControllerDHW,
    MoreAdvancedHeatPumpHPLibControllerDHWConfig,
)
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


class DhwControllerTable:
    """The transitions of the heat pump's hot-water controller with the default 40/60 °C band, a namespace.

    Each row is (state before, tank start temperature in °C, energy manager's raise in K, state after). The rows
    cover every transition of :meth:`MoreAdvancedHeatPumpHPLibControllerDHW.next_state` with the default charge end of
    2 K and the boundary values of each condition: the switch-on below 40 °C, the switch-off 2 K below 60 °C plus the
    raise, and the surplus switch-on below 58 °C while a raise is active. The heat pump reaches the 75 °C maximal
    hot-water supply, so its limit never stops a raised charge here.
    """

    #: The highest supply the heat pump reports for a raise, in °C: the default maximal hot-water supply.
    MAXIMAL_OUTLET_IN_CELSIUS = 75.0
    OFF = HeatPumpDhwState.OFF
    ON = HeatPumpDhwState.ON
    ROWS: ClassVar = [
        (OFF, 39.99, 0.0, ON),  # cold tank: on
        (OFF, 40.0, 0.0, OFF),  # at the minimum: no switch-on (strict)
        (OFF, 50.0, 0.0, OFF),  # inside the band: keeps off
        (ON, 50.0, 0.0, ON),  # inside the band: keeps on
        (ON, 57.99, 0.0, ON),  # just below the switch-off point
        (ON, 58.0, 0.0, OFF),  # at the switch-off point: off
        (OFF, 57.99, 10.0, ON),  # surplus switch-on just below 58 °C
        (OFF, 58.0, 10.0, OFF),  # surplus switch-on stops at 58 °C: keeps off in the raised band
        (ON, 65.0, 10.0, ON),  # charging in the raised band [58, 68)
        (ON, 67.99, 10.0, ON),  # just below the raised switch-off point
        (ON, 68.0, 10.0, OFF),  # at the raised switch-off point: off
        (ON, 61.0, 0.0, OFF),  # the raise came and went: off without it
    ]


@pytest.mark.base
@pytest.mark.parametrize(("state", "storage_temperature_in_celsius", "raise_in_kelvin", "expected"), DhwControllerTable.ROWS)
def test_the_hot_water_controller_takes_every_transition_of_its_table(
    state: HeatPumpDhwState, storage_temperature_in_celsius: float, raise_in_kelvin: float, expected: HeatPumpDhwState
) -> None:
    """A transition off its edge would start or end charges at the wrong tank temperature.

    The surplus switch-on stopping at 58 °C rather than 60 °C is the row that keeps a raise that comes and goes
    within a step from toggling the charge.
    """
    assert (
        MoreAdvancedHeatPumpHPLibControllerDHW.next_state(
            state=state,
            storage_temperature_in_celsius=storage_temperature_in_celsius,
            raise_in_kelvin=raise_in_kelvin,
            minimum_temperature_in_celsius=40.0,
            maximum_temperature_in_celsius=60.0,
            charge_end_below_target_in_kelvin=MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard(
                "HeatPumpControllerDHW"
            ).charge_end_below_target_in_kelvin,
            maximal_outlet_temperature_in_celsius=DhwControllerTable.MAXIMAL_OUTLET_IN_CELSIUS,
        )
        == expected
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("state", "storage_temperature_in_celsius", "raise_in_kelvin", "expected"),
    [
        (HeatPumpDhwState.ON, 57.0, 0.0, HeatPumpDhwState.OFF),  # switch-off 3 K below 60 °C, not 2 K
        (HeatPumpDhwState.OFF, 57.5, 10.0, HeatPumpDhwState.OFF),  # surplus switch-on stops 3 K below 60 °C
    ],
)
def test_the_hot_water_controller_ends_a_charge_at_its_configured_distance_below_the_target(
    state: HeatPumpDhwState, storage_temperature_in_celsius: float, raise_in_kelvin: float, expected: HeatPumpDhwState
) -> None:
    """With a 3 K charge end, the switch-off and the surplus switch-on both sit at 57 °C, not the default's 58 °C.

    The table above runs the default 2 K only, so a 2 K written into
    :meth:`MoreAdvancedHeatPumpHPLibControllerDHW.next_state` in place of its argument would pass it; each row here
    sits between 57 and 58 °C, where the two disagree.
    """
    assert (
        MoreAdvancedHeatPumpHPLibControllerDHW.next_state(
            state=state,
            storage_temperature_in_celsius=storage_temperature_in_celsius,
            raise_in_kelvin=raise_in_kelvin,
            minimum_temperature_in_celsius=40.0,
            maximum_temperature_in_celsius=60.0,
            charge_end_below_target_in_kelvin=3.0,
            maximal_outlet_temperature_in_celsius=DhwControllerTable.MAXIMAL_OUTLET_IN_CELSIUS,
        )
        == expected
    )


@pytest.mark.base
def test_the_hot_water_charge_ends_two_kelvin_below_its_target_by_default() -> None:
    """A charge that runs on to within 0.5 K of its capped supply empties the space-heating buffer.

    The heat pump's hot-water supply is capped at the target, so the tank's last kelvins come at a power falling
    towards zero (3.0, 1.5 and 0.9 kW in the last steps at 900 s) while space heating waits. The owner decided on
    2026-10-21 (hisim-room-air-dhw-dip-a5by) that the charge ends 2 K below the target, as a configuration field.
    """
    config = MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard("HeatPumpControllerDHW")
    assert config.charge_end_below_target_in_kelvin == 2.0


@pytest.mark.base
@pytest.mark.parametrize("charge_end_below_target_in_kelvin", [0.0, -1.0, 20.0, 25.0, float("nan"), float("inf")])
def test_a_charge_end_outside_the_band_is_refused(charge_end_below_target_in_kelvin: float) -> None:
    """A charge end of 0 K never ends a charge against the capped supply, one at or beyond the band ends it at once."""
    with pytest.raises(ValueError, match="charge_end_below_target_in_kelvin"):
        MoreAdvancedHeatPumpHPLibControllerDHWConfig(
            component_id=ComponentID(name="HeatPumpControllerDHW"),
            charge_end_below_target_in_kelvin=charge_end_below_target_in_kelvin,
        )


def dhw_controller_with_fake_inputs() -> Tuple[MoreAdvancedHeatPumpHPLibControllerDHW, cp.SingleTimeStepValues, Dict[str, cp.ComponentOutput]]:
    """Return a default hot-water controller whose inputs read fake outputs, the step values and the fakes by name."""
    controller = MoreAdvancedHeatPumpHPLibControllerDHW(
        my_simulation_parameters=SimulationParameters.one_day_only(2021, 60),
        config=MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard("HeatPumpControllerDHW"),
    )
    fakes: Dict[str, cp.ComponentOutput] = {}
    for component_input in controller.inputs:
        fake = cp.ComponentOutput(
            "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
        )
        component_input.source_output = fake
        fakes[component_input.field_name] = fake
    fft.add_global_index_of_components([*fakes.values(), controller])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes.values(), controller]))
    return controller, stsv, fakes


@pytest.mark.base
@pytest.mark.parametrize(
    ("start_temperature_in_celsius", "raise_in_kelvin", "expected_state", "expected_set_temperature_in_celsius"),
    [
        (57.9, 0.0, HeatPumpDhwState.ON, 60.0),
        (58.0, 0.0, HeatPumpDhwState.OFF, 60.0),
        (67.9, 10.0, HeatPumpDhwState.ON, 70.0),
        (68.0, 10.0, HeatPumpDhwState.OFF, 70.0),
    ],
)
def test_the_hot_water_charge_ends_two_kelvin_below_the_set_temperature(
    start_temperature_in_celsius: float,
    raise_in_kelvin: float,
    expected_state: HeatPumpDhwState,
    expected_set_temperature_in_celsius: float,
) -> None:
    """A charge that ended only above the set temperature would never end, since the supply is capped at it.

    The controller publishes the set temperature it decides on, ``t_max`` plus the raise, and the state as the
    heat pump's hot-water signal.
    """
    controller, stsv, fakes = dhw_controller_with_fake_inputs()
    stsv.set_output_value(
        fakes[MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage], start_temperature_in_celsius
    )
    stsv.set_output_value(fakes[MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier], raise_in_kelvin)
    stsv.set_output_value(
        fakes[MoreAdvancedHeatPumpHPLibControllerDHW.MaximalOutletTemperatureForDHWInCelsius],
        DhwControllerTable.MAXIMAL_OUTLET_IN_CELSIUS,
    )
    controller.state_at_step_start = controller.state_at_step_start._replace(charge=HeatPumpDhwState.ON)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    assert controller.state_of_last_free_pass.charge == expected_state
    assert stsv.values[controller.state_dhw_channel.global_index] == expected_state.value
    assert (
        stsv.values[controller.supply_temperature_set_for_dhw_in_celsius_channel.global_index]
        == expected_set_temperature_in_celsius
    )


@pytest.mark.base
def test_a_charge_one_pass_asks_for_does_not_last_into_the_next_pass_of_the_step() -> None:
    """Catches a pass that decides from the pass before it instead of from the start of the step (4g9.24).

    The first pass of a run reads the tank's zeroed output, 0 °C, and asks for a charge; the next pass reads the
    tank's 50 °C, inside the 40/60 °C band, and must keep the state the step started from, off. Before, the controller
    decided from the pass before, so the charge latched for the step and, with the pass memory, for the day.
    """
    controller, stsv, fakes = dhw_controller_with_fake_inputs()
    storage_fake = fakes[MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage]
    stsv.set_output_value(storage_fake, 0.0)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    assert stsv.values[controller.state_dhw_channel.global_index] == HeatPumpDhwState.ON.value
    stsv.set_output_value(storage_fake, 50.0)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    assert controller.state_of_last_free_pass.charge == HeatPumpDhwState.OFF
    assert stsv.values[controller.state_dhw_channel.global_index] == HeatPumpDhwState.OFF.value


@pytest.mark.base
def test_a_raise_that_comes_and_goes_within_a_step_decides_each_pass_from_the_start_of_the_step() -> None:
    """Catches a surplus charge that one raised pass latches for the rest of the step (4g9.24).

    A tank at 50 °C, inside the band and off at the start of the step: a pass with the energy manager's 10 K raise asks
    for a charge, a later pass without the raise keeps the start of the step's off. A forced pass then holds the last
    unforced pass, which is what the step commits.
    """
    controller, stsv, fakes = dhw_controller_with_fake_inputs()
    stsv.set_output_value(fakes[MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage], 50.0)
    raise_fake = fakes[MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier]
    charges = []
    for raise_in_kelvin in (10.0, 0.0):
        stsv.set_output_value(raise_fake, raise_in_kelvin)
        controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
        charges.append(controller.state_of_last_free_pass.charge)
    assert charges == [HeatPumpDhwState.ON, HeatPumpDhwState.OFF]
    stsv.set_output_value(raise_fake, 10.0)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=True)
    assert stsv.values[controller.state_dhw_channel.global_index] == HeatPumpDhwState.OFF.value
    controller.i_save_state()
    assert controller.state_at_step_start.charge == HeatPumpDhwState.OFF

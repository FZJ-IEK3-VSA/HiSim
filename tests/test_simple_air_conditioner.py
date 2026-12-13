"""Tests for the simple air conditioner component and its hysteresis controller."""

import pandas as pd
import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim import log
from hisim.components.simple_air_conditioner import (
    RefrigerantCycle,
    SimpleAirConditioner,
    SimpleAirConditionerConfig,
    SimpleAirConditionerController,
    SimpleAirConditionerControllerConfig,
    SimpleAirConditionerControllerState,
)
from hisim.postprocessing.kpi_computation.kpi_structure import KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters
from hisim.config import ComponentID


def _make_simulation_parameters() -> SimulationParameters:
    """Return a one-day SimulationParameters for unit tests.

    Uses 2021 so that cost-related methods (which call
    EmissionFactorsAndCostsForFuelsConfig.get_values_for_year) work if
    ever invoked from a test that uses this helper.
    """
    return SimulationParameters.one_day_only(2021, 60)


# ==============================================================================
# Controller unit tests
# ==============================================================================


def _wire_controller_inputs(controller: SimpleAirConditionerController, t_indoor_c: float) -> cp.SingleTimeStepValues:
    """Wire a fake indoor-temperature output into the controller and return a stsv.

    Creates a five-slot ``SingleTimeStepValues``, wires a fake
    ``ComponentOutput`` for the indoor air temperature to the controller's
    input channel, assigns the modulating-signal output index to slot 0 and the four room-set-point outputs to the
    remaining slots, populates ``stsv.values[0]`` with ``t_indoor_c``, and returns the ``stsv``.
    """
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(5)

    t_indoor_output = cp.ComponentOutput(
        "FakeBuilding",
        "TemperatureIndoorAir",
        lt.LoadTypes.TEMPERATURE,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeBuilding"),
    )
    t_indoor_output.global_index = 0
    controller.indoor_air_temperature_channel.source_output = t_indoor_output
    controller.operation_modulating_signal_channel.global_index = 0
    outputs = controller.room_set_point_outputs
    outputs.set_heating_temperature_channel.global_index = 1
    outputs.set_cooling_temperature_channel.global_index = 2
    outputs.effective_set_heating_temperature_channel.global_index = 3
    outputs.effective_set_cooling_temperature_channel.global_index = 4
    stsv.values[0] = t_indoor_c

    return stsv


@pytest.mark.base
def test_controller_turns_on_when_temperature_above_upper_deadband() -> None:
    """Inside temp above setpoint + deadband (24.5 °C) commands cooling (-1.0)."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    stsv = _wire_controller_inputs(controller, t_indoor_c=25.0)  # above 24.5

    controller.i_restore_state()
    controller.i_simulate(0, stsv, False)

    assert stsv.values[0] == pytest.approx(-1.0)


@pytest.mark.base
def test_controller_turns_off_when_temperature_below_lower_deadband() -> None:
    """Inside temp below setpoint - deadband (23.5 °C) commands off (0.0)."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    stsv = _wire_controller_inputs(controller, t_indoor_c=23.0)  # below 23.5

    controller.i_restore_state()
    controller.i_simulate(0, stsv, False)

    assert stsv.values[0] == pytest.approx(0.0)


@pytest.mark.base
def test_controller_hysteresis_stays_on_within_deadband() -> None:
    """When previously cooling, a temp within the deadband keeps cooling on."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    # Set the controller to cooling state
    controller.state = SimpleAirConditionerControllerState(1)
    controller.i_save_state()

    stsv = _wire_controller_inputs(controller, t_indoor_c=24.0)  # within [23.5, 24.5]

    controller.i_restore_state()
    controller.i_simulate(0, stsv, False)

    assert stsv.values[0] == pytest.approx(-1.0)


@pytest.mark.base
def test_controller_hysteresis_stays_off_within_deadband() -> None:
    """When previously off, a temp within the deadband keeps cooling off."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    # Default state is 0 (off)

    stsv = _wire_controller_inputs(controller, t_indoor_c=24.0)  # within [23.5, 24.5]

    controller.i_restore_state()
    controller.i_simulate(0, stsv, False)

    assert stsv.values[0] == pytest.approx(0.0)


@pytest.mark.base
def test_controller_first_timestep_default_state_is_off() -> None:
    """The controller initialises in the off state (state == 0)."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    assert controller.state.state == 0
    assert controller.previous_state.state == 0


@pytest.mark.base
def test_controller_setpoint_default_value() -> None:
    """The default controller config has a 24 °C setpoint and 0.5 K deadband."""
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    assert config.setpoint_temperature_c == 24.0
    assert config.deadband_k == 0.5


@pytest.mark.base
def test_controller_save_and_restore_state() -> None:
    """i_save_state / i_restore_state correctly round-trip the controller state."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    controller.state.state = 1
    controller.i_save_state()
    controller.state.state = 0
    controller.i_restore_state()
    assert controller.state.state == 1


# ==============================================================================
# Component unit tests
# ==============================================================================


def _make_component() -> SimpleAirConditioner:
    """Create a SimpleAirConditioner component and return it."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    return SimpleAirConditioner(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )


def _assign_output_indices(component: SimpleAirConditioner, first_output_index: int) -> dict[str, int]:
    """Give every output of the air conditioner its own stsv slot and return the slot of each name."""
    channels: list[tuple[str, cp.ComponentOutput]] = [
        ("thermal_power", component.thermal_power_generation_channel),
        ("heat_drawn", component.heat_drawn_for_cooling_channel),
        ("heat_to_ambient", component.heat_to_ambient_channel),
        ("thermal_energy", component.thermal_energy_generation_channel),
        ("electric_power", component.electrical_power_consumption_channel),
        ("electric_energy", component.electrical_energy_consumption_channel),
        ("cop", component.cop_channel),
        ("running_state", component.running_state_channel),
    ]
    index_map: dict[str, int] = {}
    for offset, (name, channel) in enumerate(channels):
        channel.global_index = first_output_index + offset
        index_map[name] = channel.global_index
    assert len(channels) == len(component.outputs), "every component output needs its own stsv slot"
    return index_map


def _expected_energy_efficiency_ratio(
    config: SimpleAirConditionerConfig,
    *,
    indoor_air_temperature_in_celsius: float,
    outdoor_air_temperature_in_celsius: float,
) -> float:
    """Return the EER of the documented Carnot law, computed independently of the component's static method."""
    evaporator_temperature_in_kelvin = (
        indoor_air_temperature_in_celsius - config.evaporator_approach_in_kelvin + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
    )
    condenser_temperature_in_kelvin = (
        outdoor_air_temperature_in_celsius + config.condenser_approach_in_kelvin + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
    )
    lift_in_kelvin = max(
        condenser_temperature_in_kelvin - evaporator_temperature_in_kelvin, config.minimal_refrigerant_lift_in_kelvin
    )
    return config.eta_carnot * evaporator_temperature_in_kelvin / lift_in_kelvin


def _wire_component_inputs(
    component: SimpleAirConditioner, t_out_c: float, t_in_c: float, modulation: float
) -> tuple[cp.SingleTimeStepValues, dict[str, int]]:
    """Wire fake temperature and modulation outputs into the component and return the stsv and its output slots."""
    number_of_values = 3 + len(component.outputs)
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_values)

    t_out_output = cp.ComponentOutput(
        "FakeWeather",
        component.TemperatureOutside,
        lt.LoadTypes.TEMPERATURE,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeWeather"),
    )
    t_in_output = cp.ComponentOutput(
        "FakeBuilding",
        component.TemperatureIndoorAir,
        lt.LoadTypes.TEMPERATURE,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeBuilding"),
    )
    modulation_output = cp.ComponentOutput(
        "FakeController",
        component.ModulatingPowerSignal,
        lt.LoadTypes.ANY,
        lt.Units.PERCENT,
        component_id=ComponentID("FakeController"),
    )

    # 0 = outdoor air, 1 = indoor air, 2 = modulation, 3.. = component outputs.
    t_out_output.global_index = 0
    t_in_output.global_index = 1
    modulation_output.global_index = 2

    component.t_out_channel.source_output = t_out_output
    component.t_indoor_channel.source_output = t_in_output
    component.modulating_power_signal_channel.source_output = modulation_output
    index_map = _assign_output_indices(component, first_output_index=3)

    stsv.values[0] = t_out_c
    stsv.values[1] = t_in_c
    stsv.values[2] = modulation
    return stsv, index_map


def _wire_controller_and_component(
    controller: SimpleAirConditionerController,
    component: SimpleAirConditioner,
    *,
    outdoor_air_temperature_in_celsius: float,
    indoor_air_temperature_in_celsius: float,
) -> tuple[cp.SingleTimeStepValues, dict[str, int]]:
    """Wire a controller and a component to fake air temperatures and return the stsv and its component output slots."""
    number_of_values = 3 + len(component.outputs)
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_values)

    t_out_output = cp.ComponentOutput(
        "FakeWeather",
        component.TemperatureOutside,
        lt.LoadTypes.TEMPERATURE,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeWeather"),
    )
    t_in_output = cp.ComponentOutput(
        "FakeBuilding",
        component.TemperatureIndoorAir,
        lt.LoadTypes.TEMPERATURE,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeBuilding"),
    )

    # 0 = controller signal, 1 = outdoor air, 2 = indoor air, 3.. = component outputs.
    controller.operation_modulating_signal_channel.global_index = 0
    t_out_output.global_index = 1
    t_in_output.global_index = 2
    controller.indoor_air_temperature_channel.source_output = t_in_output
    component.t_out_channel.source_output = t_out_output
    component.t_indoor_channel.source_output = t_in_output
    component.modulating_power_signal_channel.source_output = controller.operation_modulating_signal_channel
    index_map = _assign_output_indices(component, first_output_index=3)

    stsv.values[1] = outdoor_air_temperature_in_celsius
    stsv.values[2] = indoor_air_temperature_in_celsius
    return stsv, index_map


@pytest.mark.base
def test_component_cop_calculation() -> None:
    """The published EER is eta_carnot times the Carnot EER between the two refrigerant temperatures."""
    component = _make_component()
    # t_in=24 °C, t_out=35 °C, modulation=-1.0
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    expected_energy_efficiency_ratio = _expected_energy_efficiency_ratio(
        component.config, indoor_air_temperature_in_celsius=24.0, outdoor_air_temperature_in_celsius=35.0
    )
    assert stsv.values[idx["cop"]] == pytest.approx(expected_energy_efficiency_ratio, rel=1e-12)


@pytest.mark.base
def test_component_electrical_power() -> None:
    """Electrical power is the nominal cooling power divided by the Carnot EER."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    expected_energy_efficiency_ratio = _expected_energy_efficiency_ratio(
        component.config, indoor_air_temperature_in_celsius=24.0, outdoor_air_temperature_in_celsius=35.0
    )
    assert stsv.values[idx["electric_power"]] == pytest.approx(2000.0 / expected_energy_efficiency_ratio, rel=1e-12)


@pytest.mark.base
def test_component_thermal_power_is_negative() -> None:
    """Thermal power is negative (cooling removes heat from the space)."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    assert stsv.values[idx["thermal_power"]] < 0
    assert stsv.values[idx["thermal_power"]] == pytest.approx(-2000.0, rel=1e-6, abs=1e-3)


@pytest.mark.base
def test_component_running_state_when_cooling() -> None:
    """Running state is 1 when actively cooling."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    assert stsv.values[idx["running_state"]] == 1


@pytest.mark.base
def test_component_state_off_all_outputs_zero() -> None:
    """When modulation is 0.0 (off), every power, energy and heat output is exactly 0.0 and the EER is 0.0."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=0.0)

    component.i_simulate(0, stsv, False)

    assert stsv.values[idx["thermal_power"]] == 0.0
    assert stsv.values[idx["thermal_energy"]] == 0.0
    assert stsv.values[idx["electric_power"]] == 0.0
    assert stsv.values[idx["electric_energy"]] == 0.0
    assert stsv.values[idx["heat_drawn"]] == 0.0
    assert stsv.values[idx["heat_to_ambient"]] == 0.0
    assert stsv.values[idx["cop"]] == 0.0
    assert stsv.values[idx["running_state"]] == 0


@pytest.mark.base
def test_component_cools_when_outdoor_air_is_cooler_than_indoor_air() -> None:
    """Cooling at 20 °C outdoors and 24 °C indoors works; the old delta-T guard would have stopped it."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=20.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    expected_energy_efficiency_ratio = _expected_energy_efficiency_ratio(
        component.config, indoor_air_temperature_in_celsius=24.0, outdoor_air_temperature_in_celsius=20.0
    )
    assert stsv.values[idx["thermal_power"]] == pytest.approx(-2000.0)
    assert stsv.values[idx["cop"]] == pytest.approx(expected_energy_efficiency_ratio, rel=1e-12)
    assert stsv.values[idx["electric_power"]] == pytest.approx(2000.0 / expected_energy_efficiency_ratio, rel=1e-12)
    assert stsv.values[idx["running_state"]] == 1


@pytest.mark.base
def test_component_cools_at_the_clamped_lift_when_outdoor_air_is_much_cooler() -> None:
    """At -10 °C outdoors the lift is clamped at 10 K and the EER reaches its upper bound."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=-10.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    evaporator_temperature_in_kelvin = 24.0 - 12.0 + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
    bound = component.config.eta_carnot * evaporator_temperature_in_kelvin / component.config.minimal_refrigerant_lift_in_kelvin
    assert stsv.values[idx["cop"]] == pytest.approx(bound, rel=1e-12)
    assert stsv.values[idx["thermal_power"]] == pytest.approx(-2000.0)
    assert stsv.values[idx["electric_power"]] > 0.0
    assert stsv.values[idx["running_state"]] == 1


@pytest.mark.base
def test_component_energy_accumulation() -> None:
    """Thermal energy in Wh is thermal power in W times the step length divided by 3600 s per hour.

    The 60 s step at -2000 W is -2000 * 60 / 3600 = -33.333 Wh; the literal 3600 keeps a wrong conversion factor in
    the component from passing.
    """
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    seconds_per_timestep = component.my_simulation_parameters.seconds_per_timestep
    component.i_simulate(0, stsv, False)

    assert seconds_per_timestep == 60
    assert stsv.values[idx["thermal_energy"]] == pytest.approx(-2000.0 * 60.0 / 3600.0, rel=1e-12)
    assert stsv.values[idx["thermal_energy"]] == pytest.approx(-33.333333, rel=1e-6)


@pytest.mark.base
def test_component_reproducibility() -> None:
    """Two identical i_simulate calls produce identical outputs."""
    component = _make_component()
    stsv1, idx1 = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)
    stsv2, idx2 = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv1, False)
    component.i_simulate(0, stsv2, False)

    for key, value in idx1.items():
        assert stsv1.values[value] == stsv2.values[idx2[key]]


@pytest.mark.base
def test_component_force_convergence_returns_immediately() -> None:
    """When force_convergence is True, the component returns without changing outputs."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, True)

    # All outputs should remain at 0.0 (initialised by SingleTimeStepValues)
    for value in idx.values():
        assert stsv.values[value] == 0.0


@pytest.mark.base
def test_component_partial_modulation() -> None:
    """Modulation of -0.5 delivers half the nominal cooling power."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-0.5)

    component.i_simulate(0, stsv, False)

    assert stsv.values[idx["thermal_power"]] == pytest.approx(-1000.0, rel=1e-6, abs=1e-3)
    assert stsv.values[idx["running_state"]] == 1


@pytest.mark.base
def test_component_default_config_values() -> None:
    """The default config is the sourced 2 kW split unit, calibrated to an EER of 3.75 at 35/27 °C."""
    config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    assert config.nominal_cooling_power_w == 2000.0
    assert config.eta_carnot == pytest.approx(3.75 * 30.0 / 288.15, rel=1e-12)
    assert config.evaporator_approach_in_kelvin == 12.0
    assert config.condenser_approach_in_kelvin == 10.0
    assert config.minimal_refrigerant_lift_in_kelvin == 10.0
    assert not hasattr(config, "temperature_epsilon_k")


@pytest.mark.base
def test_component_rating_point_matches_the_daikin_datasheet_eer() -> None:
    """At EN 14511 35 °C outdoors / 27 °C indoors, full modulation gives the rated EER of 3.75 within 1 %.

    Source: Daikin Europe, "FTXP-N + RXP-N Product flyer" ECPEN23-046 (01/2023), FTXP20N + RXP20N: 2.00 kW
    nominal cooling capacity, 0.530 kW nominal cooling power input, nominal EER 3.75,
    https://www.daikin.eu/content/dam/document-library/catalogues/ac/split/FTXP-N,%20RXP-N_Product%20flyer_ECPEN23-046_English.pdf
    (read 2026-12-10). Catches an eta calibration or an approach that no longer reproduces the datasheet.
    """
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=27.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    assert stsv.values[idx["cop"]] == pytest.approx(3.75, rel=0.01)
    assert stsv.values[idx["electric_power"]] == pytest.approx(2000.0 / 3.75, rel=0.01)
    assert stsv.values[idx["running_state"]] == 1


@pytest.mark.base
def test_component_eer_falls_as_outdoor_temperature_rises() -> None:
    """The EER decreases strictly from 20 to 45 °C outdoors at 27 °C indoors."""
    config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    outdoor_temperatures_in_celsius = [20.0, 25.0, 30.0, 35.0, 40.0, 45.0]
    energy_efficiency_ratios = [
        SimpleAirConditioner.energy_efficiency_ratio(
            indoor_air_temperature_in_celsius=27.0,
            outdoor_air_temperature_in_celsius=outdoor_temperature_in_celsius,
            evaporator_approach_in_kelvin=config.evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=config.condenser_approach_in_kelvin,
            eta_carnot=config.eta_carnot,
            minimal_refrigerant_lift_in_kelvin=config.minimal_refrigerant_lift_in_kelvin,
        )
        for outdoor_temperature_in_celsius in outdoor_temperatures_in_celsius
    ]

    assert all(previous > following for previous, following in zip(energy_efficiency_ratios, energy_efficiency_ratios[1:]))


@pytest.mark.base
def test_component_eer_never_exceeds_the_minimal_lift_bound() -> None:
    """The EER at any outdoor temperature is at most eta_carnot times the evaporator temperature over the 10 K lift."""
    config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    evaporator_temperature_in_kelvin = (
        27.0 - config.evaporator_approach_in_kelvin + RefrigerantCycle.ZERO_CELSIUS_IN_KELVIN
    )
    bound = config.eta_carnot * evaporator_temperature_in_kelvin / config.minimal_refrigerant_lift_in_kelvin
    energy_efficiency_ratios = [
        SimpleAirConditioner.energy_efficiency_ratio(
            indoor_air_temperature_in_celsius=27.0,
            outdoor_air_temperature_in_celsius=outdoor_temperature_in_celsius,
            evaporator_approach_in_kelvin=config.evaporator_approach_in_kelvin,
            condenser_approach_in_kelvin=config.condenser_approach_in_kelvin,
            eta_carnot=config.eta_carnot,
            minimal_refrigerant_lift_in_kelvin=config.minimal_refrigerant_lift_in_kelvin,
        )
        for outdoor_temperature_in_celsius in (-20.0, -10.0, 0.0, 10.0, 20.0, 35.0, 45.0)
    ]

    assert all(energy_efficiency_ratio <= bound + 1e-12 for energy_efficiency_ratio in energy_efficiency_ratios)
    assert energy_efficiency_ratios[0] == pytest.approx(bound, rel=1e-12)


@pytest.mark.base
def test_component_energy_balance_per_step() -> None:
    """In one step the heat rejected to ambient is the heat drawn from the building plus the electricity."""
    component = _make_component()
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)

    component.i_simulate(0, stsv, False)

    assert stsv.values[idx["heat_drawn"]] == pytest.approx(-stsv.values[idx["thermal_power"]])
    assert stsv.values[idx["heat_to_ambient"]] == pytest.approx(
        stsv.values[idx["heat_drawn"]] + stsv.values[idx["electric_power"]], rel=1e-12
    )
    assert stsv.values[idx["electric_energy"]] == pytest.approx(
        stsv.values[idx["electric_power"]] * component.my_simulation_parameters.seconds_per_timestep / 3600.0
    )


@pytest.mark.base
@pytest.mark.parametrize(
    "invalid_argument",
    [
        {"eta_carnot": 0.0},
        {"eta_carnot": 1.1},
        {"evaporator_approach_in_kelvin": -1.0},
        {"condenser_approach_in_kelvin": -1.0},
        {"minimal_refrigerant_lift_in_kelvin": 0.0},
        {"indoor_air_temperature_in_celsius": -300.0},
        {"eta_carnot": float("nan")},
        {"evaporator_approach_in_kelvin": float("nan")},
        {"condenser_approach_in_kelvin": float("inf")},
        {"minimal_refrigerant_lift_in_kelvin": float("nan")},
        {"minimal_refrigerant_lift_in_kelvin": float("inf")},
    ],
)
def test_component_eer_refuses_invalid_parameters(invalid_argument: dict[str, float]) -> None:
    """The pure cooling law refuses a parameter that would make its EER undefined or negative."""
    arguments: dict[str, float] = {
        "indoor_air_temperature_in_celsius": 27.0,
        "outdoor_air_temperature_in_celsius": 35.0,
        "evaporator_approach_in_kelvin": 12.0,
        "condenser_approach_in_kelvin": 10.0,
        "eta_carnot": 0.39,
        "minimal_refrigerant_lift_in_kelvin": 10.0,
    }
    arguments.update(invalid_argument)

    with pytest.raises(ValueError):
        SimpleAirConditioner.energy_efficiency_ratio(**arguments)


@pytest.mark.base
@pytest.mark.parametrize(
    "invalid_field",
    [
        {"nominal_cooling_power_w": 0.0},
        {"eta_carnot": 0.0},
        {"evaporator_approach_in_kelvin": -1.0},
        {"condenser_approach_in_kelvin": -1.0},
        {"minimal_refrigerant_lift_in_kelvin": 0.0},
        {"nominal_cooling_power_w": float("nan")},
        {"nominal_cooling_power_w": float("inf")},
        {"eta_carnot": float("nan")},
        {"evaporator_approach_in_kelvin": float("nan")},
        {"evaporator_approach_in_kelvin": float("inf")},
        {"condenser_approach_in_kelvin": float("nan")},
        {"condenser_approach_in_kelvin": float("inf")},
        {"minimal_refrigerant_lift_in_kelvin": float("nan")},
        {"minimal_refrigerant_lift_in_kelvin": float("inf")},
    ],
)
def test_component_config_refuses_invalid_fields(invalid_field: dict[str, float]) -> None:
    """The config refuses a field that would make its cooling power or its EER undefined, NaN and infinity included."""
    with pytest.raises(ValueError):
        SimpleAirConditionerConfig(component_id=ComponentID(name="SimpleAirConditioner"), **invalid_field)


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
def test_refrigerant_cycle_check_parameters_refuses_values_outside_the_domain(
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
def test_refrigerant_cycle_check_parameters_accepts_the_domain_bounds() -> None:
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
def test_component_refrigerant_lift_is_the_condenser_minus_the_evaporator_temperature(
    outdoor_air_temperature_in_celsius: float, indoor_air_temperature_in_celsius: float, expected_lift_in_kelvin: float
) -> None:
    """The unclamped lift is the outdoor air plus 10 K minus the indoor air minus 12 K, and may be zero or negative."""
    lift_in_kelvin = SimpleAirConditioner.refrigerant_lift_in_kelvin(
        indoor_air_temperature_in_celsius=indoor_air_temperature_in_celsius,
        outdoor_air_temperature_in_celsius=outdoor_air_temperature_in_celsius,
        evaporator_approach_in_kelvin=12.0,
        condenser_approach_in_kelvin=10.0,
    )

    assert lift_in_kelvin == pytest.approx(expected_lift_in_kelvin, abs=1e-12)


@pytest.fixture(name="recorded_warnings")
def fixture_recorded_warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every ``log.warning`` message instead of writing it to the log."""
    messages: list[str] = []

    def record(message: str, logging_message_path: str | None = None) -> None:
        """Keep one warning message; the log path is not needed here."""
        del logging_message_path
        messages.append(message)

    monkeypatch.setattr(log, "warning", record)
    return messages


@pytest.mark.base
def test_component_warns_once_when_the_minimal_lift_takes_effect(recorded_warnings: list[str]) -> None:
    """Cooling below the 10 K minimum lift logs one warning per run, however many steps the clamp holds.

    At 10 °C outdoors and 24 °C indoors the unclamped lift is 8 K. Three cooling steps there and one at -10 °C give
    exactly one warning, which names the two air temperatures and the minimum lift (modelling guide §4).
    """
    component = _make_component()
    for timestep, outdoor_air_temperature_in_celsius in enumerate((10.0, 10.0, 10.0, -10.0)):
        stsv, _ = _wire_component_inputs(component, t_out_c=outdoor_air_temperature_in_celsius, t_in_c=24.0, modulation=-1.0)
        component.i_simulate(timestep, stsv, False)

    assert len(recorded_warnings) == 1
    assert "10.0 °C outdoors" in recorded_warnings[0]
    assert "24.0 °C indoors" in recorded_warnings[0]
    assert "8.00 K" in recorded_warnings[0]
    assert "minimum of 10.0 K" in recorded_warnings[0]
    assert component.minimal_refrigerant_lift_warning_logged


@pytest.mark.base
def test_component_does_not_warn_above_the_minimal_lift_or_when_off(recorded_warnings: list[str]) -> None:
    """Cooling at a lift above 10 K, and a clamped step in which the unit is off, log no warning.

    At 35 °C outdoors and 24 °C indoors the lift is 33 K; at -10 °C outdoors with the signal at 0 the unit does not
    cool, so the clamp does not take effect.
    """
    component = _make_component()
    cooling_stsv, _ = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.0)
    component.i_simulate(0, cooling_stsv, False)
    idle_stsv, _ = _wire_component_inputs(component, t_out_c=-10.0, t_in_c=24.0, modulation=0.0)
    component.i_simulate(1, idle_stsv, False)

    assert not recorded_warnings
    assert not component.minimal_refrigerant_lift_warning_logged


# ==============================================================================
# Integration test: controller + component end-to-end
# ==============================================================================


@pytest.mark.base
def test_integration_controller_and_component_end_to_end() -> None:
    """End-to-end: controller reads indoor temp, commands modulation, component outputs powers.

    Scenario: indoor temp 26 °C (above 24.5 deadband), outdoor 35 °C.
    The controller should command -1.0, and the component should deliver
    negative thermal power (cooling) with a positive EER and positive electrical consumption.
    """
    my_simulation_parameters = _make_simulation_parameters()

    controller_config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=controller_config,
    )

    ac_config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    ac = SimpleAirConditioner(
        my_simulation_parameters=my_simulation_parameters,
        config=ac_config,
    )

    stsv, idx = _wire_controller_and_component(
        controller, ac, outdoor_air_temperature_in_celsius=35.0, indoor_air_temperature_in_celsius=26.0
    )

    controller.i_restore_state()
    controller.i_simulate(0, stsv, False)
    assert stsv.values[0] == pytest.approx(-1.0)

    ac.i_simulate(0, stsv, False)

    expected_energy_efficiency_ratio = _expected_energy_efficiency_ratio(
        ac.config, indoor_air_temperature_in_celsius=26.0, outdoor_air_temperature_in_celsius=35.0
    )
    assert stsv.values[idx["cop"]] == pytest.approx(expected_energy_efficiency_ratio, rel=1e-12)
    assert stsv.values[idx["thermal_power"]] == pytest.approx(-2000.0, rel=1e-6, abs=1e-3)
    assert stsv.values[idx["electric_power"]] == pytest.approx(2000.0 / expected_energy_efficiency_ratio, rel=1e-12)
    assert stsv.values[idx["running_state"]] == 1
    assert stsv.values[idx["thermal_power"]] < 0
    assert stsv.values[idx["electric_power"]] > 0


@pytest.mark.base
def test_integration_controller_off_and_component_idle() -> None:
    """End-to-end: indoor temp 22 °C (below 23.5) commands off; component outputs zero."""
    my_simulation_parameters = _make_simulation_parameters()

    controller_config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=controller_config,
    )

    ac_config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    ac = SimpleAirConditioner(
        my_simulation_parameters=my_simulation_parameters,
        config=ac_config,
    )

    stsv, idx = _wire_controller_and_component(
        controller, ac, outdoor_air_temperature_in_celsius=30.0, indoor_air_temperature_in_celsius=22.0
    )

    controller.i_restore_state()
    controller.i_simulate(0, stsv, False)
    assert stsv.values[0] == pytest.approx(0.0)

    ac.i_simulate(0, stsv, False)

    assert all(stsv.values[index] == 0.0 for index in idx.values())


# ==============================================================================
# Cost and KPI tests
# ==============================================================================


def _make_cost_component() -> SimpleAirConditioner:
    """Create a SimpleAirConditioner for cost/KPI tests (year 2021 has cost factors)."""
    my_simulation_parameters = SimulationParameters.one_day_only(2021, 60)
    config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    return SimpleAirConditioner(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )


def _build_postprocessing_results(component, electric_energy_wh, thermal_energy_wh):
    """Build all_outputs and a matching postprocessing_results DataFrame.

    Args:
        component: A SimpleAirConditioner instance.
        electric_energy_wh: List of Wh values for ElectricalEnergyConsumption.
        thermal_energy_wh: List of Wh values for ThermalEnergyDelivered (negative = cooling).

    Returns:
        (all_outputs, postprocessing_results) tuple.
    """
    all_outputs = list(component.outputs)
    n_timesteps = len(electric_energy_wh)
    data = {}
    for index, output in enumerate(all_outputs):
        if output.field_name == component.ElectricalEnergyConsumption:
            data[index] = electric_energy_wh
        elif output.field_name == component.ThermalEnergyDelivered:
            data[index] = thermal_energy_wh
        else:
            data[index] = [0.0] * n_timesteps
    return all_outputs, pd.DataFrame(data)


@pytest.mark.base
def test_get_cost_capex_returns_expected_values() -> None:
    """CAPEX returns the hardcoded investment cost, CO2 footprint, and lifetime."""
    my_simulation_parameters = SimulationParameters.one_day_only(2021, 60)
    config = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    capex = SimpleAirConditioner.get_cost_capex(config, my_simulation_parameters)

    assert capex.capex_investment_cost_in_euro == 1500.0
    assert capex.device_co2_footprint_in_kg == 100.0
    assert capex.lifetime_in_years == 15
    assert capex.kpi_tag == KpiTagEnumClass.AIR_CONDITIONER
    # Per-period values scale by duration ratio (1 day / 365 days)
    seconds_per_year = 365 * 24 * 60 * 60
    duration_ratio = my_simulation_parameters.duration.total_seconds() / seconds_per_year
    assert capex.capex_investment_cost_for_simulated_period_in_euro == pytest.approx((1500.0 / 15) * duration_ratio)
    assert capex.device_co2_footprint_for_simulated_period_in_kg == pytest.approx((100.0 / 15) * duration_ratio)


@pytest.mark.base
def test_get_cost_opex_computes_electricity_consumption() -> None:
    """OPEX computes electricity cost and CO2 from the ElectricalEnergyConsumption output."""
    component = _make_cost_component()
    # 500 Wh per timestep for 2 timesteps = 1000 Wh = 1.0 kWh
    electric_energy_wh = [500.0, 500.0]
    # -2000 Wh per timestep (cooling) for 2 timesteps
    thermal_energy_wh = [-2000.0, -2000.0]
    all_outputs, postprocessing_results = _build_postprocessing_results(
        component, electric_energy_wh, thermal_energy_wh
    )

    opex = component.get_cost_opex(all_outputs=all_outputs, postprocessing_results=postprocessing_results)

    # Electricity consumption: round(sum(500 + 500) * 1e-3, 1) = 1.0 kWh
    assert opex.total_consumption_in_kwh == pytest.approx(1.0)
    assert opex.loadtype == lt.LoadTypes.ELECTRICITY
    assert opex.kpi_tag == KpiTagEnumClass.AIR_CONDITIONER
    # Electricity cost = 1.0 kWh * 0.3005 EUR/kWh (DE 2021)
    assert opex.opex_energy_cost_in_euro == pytest.approx(1.0 * 0.3005)
    # CO2 = 1.0 kWh * 0.41 kg/kWh (DE 2021)
    assert opex.co2_footprint_in_kg == pytest.approx(1.0 * 0.41)


@pytest.mark.base
def test_get_cost_opex_zero_consumption_when_no_energy() -> None:
    """OPEX returns zero consumption when all energy values are zero."""
    component = _make_cost_component()
    all_outputs, postprocessing_results = _build_postprocessing_results(
        component, electric_energy_wh=[0.0, 0.0], thermal_energy_wh=[0.0, 0.0]
    )

    opex = component.get_cost_opex(all_outputs=all_outputs, postprocessing_results=postprocessing_results)

    assert opex.total_consumption_in_kwh == pytest.approx(0.0)
    assert opex.opex_energy_cost_in_euro == pytest.approx(0.0)


@pytest.mark.base
def test_get_component_kpi_entries() -> None:
    """KPI entries include electricity consumption, cooling energy, CAPEX, and OPEX."""
    component = _make_cost_component()
    electric_energy_wh = [500.0, 500.0]
    thermal_energy_wh = [-2000.0, -2000.0]
    all_outputs, postprocessing_results = _build_postprocessing_results(
        component, electric_energy_wh, thermal_energy_wh
    )

    kpi_entries = component.get_component_kpi_entries(
        all_outputs=all_outputs, postprocessing_results=postprocessing_results
    )

    kpi_by_name = {entry.name: entry for entry in kpi_entries}

    # Electricity consumption KPI = 1.0 kWh
    assert "Electrical energy consumption" in kpi_by_name
    assert kpi_by_name["Electrical energy consumption"].value == pytest.approx(1.0)
    assert kpi_by_name["Electrical energy consumption"].unit == "kWh"

    # Thermal cooling energy KPI = round(sum(-2000, -2000) * 1e-3, 1) = -4.0 kWh
    assert "Thermal energy delivered - cooling" in kpi_by_name
    assert kpi_by_name["Thermal energy delivered - cooling"].value == pytest.approx(-4.0)

    # CAPEX investment cost KPI = 1500.0 EUR
    assert "CAPEX - Investment cost" in kpi_by_name
    assert kpi_by_name["CAPEX - Investment cost"].value == 1500.0

    # OPEX electricity costs KPI = 1.0 * 0.3005 = 0.3005 EUR
    assert "OPEX - Electricity costs" in kpi_by_name
    assert kpi_by_name["OPEX - Electricity costs"].value == pytest.approx(1.0 * 0.3005)


@pytest.mark.base
def test_get_component_kpi_entries_cooling_sums_only_negative() -> None:
    """Cooling energy KPI sums only negative (cooling) thermal energy values."""
    component = _make_cost_component()
    # Mix of negative (cooling) and positive (should be ignored) thermal energy
    electric_energy_wh = [500.0, 500.0]
    thermal_energy_wh = [-2000.0, 1000.0]  # only -2000 counts
    all_outputs, postprocessing_results = _build_postprocessing_results(
        component, electric_energy_wh, thermal_energy_wh
    )

    kpi_entries = component.get_component_kpi_entries(
        all_outputs=all_outputs, postprocessing_results=postprocessing_results
    )

    kpi_by_name = {entry.name: entry for entry in kpi_entries}
    # Only the -2000 Wh value is summed: round(-2000 * 1e-3, 1) = -2.0 kWh
    assert kpi_by_name["Thermal energy delivered - cooling"].value == pytest.approx(-2.0)


@pytest.mark.base
def test_controller_get_cost_capex_returns_default() -> None:
    """Controller CAPEX returns the default (zero-cost) dataclass."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    capex = SimpleAirConditionerController.get_cost_capex(config, my_simulation_parameters)

    assert capex.capex_investment_cost_in_euro == 0
    assert capex.device_co2_footprint_in_kg == 0


@pytest.mark.base
def test_controller_get_cost_opex_returns_default() -> None:
    """Controller OPEX returns the default (zero-cost) dataclass."""
    controller = SimpleAirConditionerController(
        my_simulation_parameters=_make_simulation_parameters(),
        config=SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController"),
    )
    opex = controller.get_cost_opex(all_outputs=[], postprocessing_results=None)
    assert opex.total_consumption_in_kwh == pytest.approx(0.0)


@pytest.mark.base
def test_controller_get_component_kpi_entries_returns_empty() -> None:
    """Controller KPI entries list is empty (no direct KPIs)."""
    controller = SimpleAirConditionerController(
        my_simulation_parameters=_make_simulation_parameters(),
        config=SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController"),
    )
    kpi_entries = controller.get_component_kpi_entries(all_outputs=[], postprocessing_results=None)
    assert not kpi_entries


# ==============================================================================
# Modulation clamping test
# ==============================================================================


@pytest.mark.base
def test_component_clamps_modulation_above_one() -> None:
    """A modulation signal below -1.0 is clamped to full capacity (not 150%)."""
    component = _make_component()
    # modulation = -1.5 should be clamped to -1.0 (full capacity)
    stsv, idx = _wire_component_inputs(component, t_out_c=35.0, t_in_c=24.0, modulation=-1.5)

    component.i_simulate(0, stsv, False)

    # Thermal power should be -2000.0 (nominal), not -3000.0
    assert stsv.values[idx["thermal_power"]] == pytest.approx(-2000.0, rel=1e-6, abs=1e-3)
    assert stsv.values[idx["running_state"]] == 1

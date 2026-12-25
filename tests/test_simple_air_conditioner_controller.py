"""Unit tests for the simple air conditioner's hysteresis controller."""

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.simple_air_conditioner import (
    SimpleAirConditionerController,
    SimpleAirConditionerControllerConfig,
    SimpleAirConditionerControllerState,
)
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters


def _make_simulation_parameters() -> SimulationParameters:
    """Return a one-day SimulationParameters for unit tests."""
    return SimulationParameters.one_day_only(2021, 60)


# ==============================================================================
# Controller unit tests
# ==============================================================================


def _wire_controller_inputs(controller: SimpleAirConditionerController, t_indoor_c: float) -> cp.SingleTimeStepValues:
    """Wire a fake indoor-temperature output into the controller and return a stsv.

    Creates a one-slot ``SingleTimeStepValues``, wires a fake
    ``ComponentOutput`` for the indoor air temperature to the controller's
    input channel, assigns the modulating-signal output index, populates
    ``stsv.values[0]`` with ``t_indoor_c``, and returns the ``stsv``.
    """
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(1)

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
    stsv.values[0] = t_indoor_c

    return stsv


def _run_controller_timestep(
    controller: SimpleAirConditionerController,
    timestep: int,
    t_indoor_c: float,
    force_convergence: bool = False,
) -> float:
    """Run one controller timestep the way the simulator does and return its modulating signal.

    Saves the committed state before the step, restores it for the pass, and returns the
    signal written for the given indoor air temperature.
    """
    controller.i_save_state()
    stsv = _wire_controller_inputs(controller, t_indoor_c=t_indoor_c)
    controller.i_restore_state()
    controller.i_simulate(timestep, stsv, force_convergence)
    return stsv.values[0]


@pytest.mark.base
def test_controller_turns_on_when_temperature_above_upper_deadband() -> None:
    """Inside temp above setpoint + deadband (24.5 °C) sampled at the previous step commands cooling (-1.0)."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    assert _run_controller_timestep(controller, 0, 25.0) == pytest.approx(0.0)
    assert _run_controller_timestep(controller, 1, 25.0) == pytest.approx(-1.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("committed_state", "temperature_in_celsius", "expected_signal"),
    [(0, 21.1, -1.0), (0, 20.9, 0.0), (1, 18.9, 0.0), (1, 19.1, -1.0)],
)
def test_controller_switches_at_the_configured_setpoint_and_deadband(
    committed_state: int, temperature_in_celsius: float, expected_signal: float
) -> None:
    """Catches thresholds that ignore the configuration: a 20 °C setpoint with 1 K switches on above 21 and off below 19 °C."""
    config = SimpleAirConditionerControllerConfig(
        component_id=ComponentID(name="SimpleAirConditionerController"), setpoint_temperature_c=20.0, deadband_k=1.0
    )
    controller = SimpleAirConditionerController(my_simulation_parameters=_make_simulation_parameters(), config=config)
    controller.state = SimpleAirConditionerControllerState(committed_state, temperature_in_celsius)

    assert _run_controller_timestep(controller, 1, temperature_in_celsius) == pytest.approx(expected_signal)


@pytest.mark.base
def test_controller_turns_off_when_temperature_below_lower_deadband() -> None:
    """Inside temp below setpoint - deadband (23.5 °C) sampled at the previous step commands off (0.0)."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    assert _run_controller_timestep(controller, 0, 26.0) == pytest.approx(0.0)
    assert _run_controller_timestep(controller, 1, 23.0) == pytest.approx(-1.0)
    assert _run_controller_timestep(controller, 2, 23.0) == pytest.approx(0.0)


@pytest.mark.base
def test_controller_hysteresis_stays_on_within_deadband() -> None:
    """When previously cooling, a temp within the deadband keeps cooling on."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    # Set the committed state to cooling at a temperature inside the deadband.
    controller.state = SimpleAirConditionerControllerState(1, 24.0)

    assert _run_controller_timestep(controller, 1, 24.0) == pytest.approx(-1.0)


@pytest.mark.base
def test_controller_hysteresis_stays_off_within_deadband() -> None:
    """When previously off, a temp within the deadband keeps cooling off."""
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    controller.state = SimpleAirConditionerControllerState(0, 24.0)

    assert _run_controller_timestep(controller, 1, 24.0) == pytest.approx(0.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("committed_state", "temperature_in_celsius", "expected_signal"),
    [
        (0, 24.2, 0.0),
        (1, 23.8, -1.0),
        (0, 24.5, 0.0),
        (1, 24.5, -1.0),
        (0, 23.5, 0.0),
        (1, 23.5, -1.0),
    ],
)
def test_controller_hysteresis_holds_inside_deadband_and_at_exact_thresholds(
    committed_state: int,
    temperature_in_celsius: float,
    expected_signal: float,
) -> None:
    """Temperatures inside the band or on a threshold preserve the committed state.

    A zero deadband would flip both inside-band cases wrong, and an inclusive
    threshold comparison would flip the opposite-state boundary cases.
    """
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    controller.state = SimpleAirConditionerControllerState(committed_state, temperature_in_celsius)

    assert _run_controller_timestep(controller, 1, temperature_in_celsius) == pytest.approx(expected_signal)


@pytest.mark.base
def test_controller_forced_convergence_pass_writes_signal_and_commits_sample() -> None:
    """A forced-convergence pass must emit its signal and store its sample for the next step.

    An early return on force_convergence would leave the output unwritten and lose
    the 22 °C sample, so step 2 would still decide on the committed 25 °C and cool.
    """
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    controller.state = SimpleAirConditionerControllerState(0, 25.0)

    controller.i_save_state()
    stsv = _wire_controller_inputs(controller, t_indoor_c=22.0)
    controller.i_restore_state()
    controller.i_simulate(1, stsv, force_convergence=True)

    assert stsv.values[0] == pytest.approx(-1.0)
    assert _run_controller_timestep(controller, 2, 25.0) == pytest.approx(0.0)


@pytest.mark.base
def test_controller_every_pass_of_a_step_sends_the_same_signal_and_decides_on_the_last_step_sample() -> None:
    """No pass memory: a step's signal depends on the committed previous step, not on earlier passes.

    Step 0 samples 25 °C while staying off, so step 1 cools. In step 1 the passes read
    temperatures on both sides of the hysteresis band and all send -1.0, decided on the
    25 °C step 0 committed. Step 2 then decides on the last pass's 22 °C, so cooling stops.
    """
    my_simulation_parameters = _make_simulation_parameters()
    config = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    controller = SimpleAirConditionerController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    assert _run_controller_timestep(controller, 0, 25.0) == pytest.approx(0.0)

    controller.i_save_state()
    signals = []
    for t_indoor_c in (30.0, 22.0, 26.0, 22.0):
        stsv = _wire_controller_inputs(controller, t_indoor_c=t_indoor_c)
        controller.i_restore_state()
        controller.i_simulate(1, stsv, False)
        signals.append(stsv.values[0])

    assert signals == pytest.approx([-1.0] * len(signals))
    assert _run_controller_timestep(controller, 2, 25.0) == pytest.approx(0.0)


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
@pytest.mark.parametrize(
    "invalid_field",
    [
        {"deadband_k": -0.5},
        {"deadband_k": 0.0},
        {"deadband_k": float("nan")},
        {"deadband_k": float("inf")},
        {"deadband_k": float("-inf")},
        {"setpoint_temperature_c": float("nan")},
        {"setpoint_temperature_c": float("inf")},
        {"setpoint_temperature_c": float("-inf")},
    ],
)
def test_controller_config_refuses_invalid_fields(invalid_field: dict[str, float]) -> None:
    """The controller config refuses a non-finite setpoint and a non-positive or non-finite dead band."""
    with pytest.raises(ValueError):
        SimpleAirConditionerControllerConfig(
            component_id=ComponentID(name="SimpleAirConditionerController"), **invalid_field
        )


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

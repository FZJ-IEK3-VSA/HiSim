"""Test for generic heat pump."""

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.components import generic_heat_pump
from hisim.energy_system.executor import build_energy_system
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from hisim.config import ComponentID
from scripts.golden_kpis import golden_leaves


@pytest.mark.base
def test_generic_heat_pump() -> None:
    """Test GenericHeatPump and GenericHeatPumpController with fake temperature inputs.

    Verifies that:
    - The controller sends a heating signal when mean house temperature (10°C) is below
      the heating setpoint (18°C).
    - The heat pump delivers the expected thermal power (7420 W) corresponding to
      the configured model (Viessmann Vitocal 300-A).
    """

    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)
    # Heat Pump
    manufacturer = "Viessmann Werke GmbH & Co KG"
    heat_pump_name = "Vitocal 300-A AWO-AC 301.B07"
    minimum_idle_time = 30
    minimum_operation_time = 15
    heat_pump_power = 7420.0

    # Heat Pump Controller
    temperature_air_heating_in_celsius = 18.0
    temperature_air_cooling_in_celsius = 28.0
    offset_in_celsius = 1
    hp_mode = 1

    number_of_outputs = 8
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    # ===================================================================================================================
    # Set Heat Pump
    my_heat_pump = generic_heat_pump.GenericHeatPump(
        config=generic_heat_pump.GenericHeatPumpConfig(
            manufacturer=manufacturer,
            component_id=ComponentID(name="GenericHeatPump"),
            heat_pump_name=heat_pump_name,
            min_operation_time_in_seconds=minimum_idle_time,
            min_idle_time_in_seconds=minimum_operation_time,
        ),
        my_simulation_parameters=my_simulation_parameters,
    )

    # Set Heat Pump Controller
    my_heat_pump_controller = generic_heat_pump.GenericHeatPumpController(
        config=generic_heat_pump.GenericHeatPumpControllerConfig(
            component_id=ComponentID(name="GenericHeatPumpController"),
            temperature_air_heating_in_celsius=temperature_air_heating_in_celsius,
            temperature_air_cooling_in_celsius=temperature_air_cooling_in_celsius,
            offset_in_celsius=offset_in_celsius,
            mode=hp_mode,
        ),
        my_simulation_parameters=my_simulation_parameters,
    )

    t_air_outdoor_output = cp.ComponentOutput(
        "FakeTemperatureOutside",
        "TemperatureAir",
        lt.LoadTypes.TEMPERATURE,
        lt.Units.WATT,
        component_id=ComponentID("FakeTemperatureOutside"),
    )

    t_m_output = cp.ComponentOutput(
        "FakeHouse",
        "TemperatureMean",
        lt.LoadTypes.TEMPERATURE,
        lt.Units.WATT,
        component_id=ComponentID("FakeHouse"),
    )

    my_heat_pump_controller.temperature_mean_channel.source_output = t_m_output
    my_heat_pump.temperature_outside_channel.source_output = t_air_outdoor_output
    my_heat_pump.state_channel.source_output = my_heat_pump_controller.state_channel

    # Link inputs and outputs
    t_m_output.global_index = 0
    stsv.values[0] = 10

    my_heat_pump_controller.state_channel.global_index = 1

    my_heat_pump.thermal_power_delivered_channel.global_index = 2
    my_heat_pump.heating_channel.global_index = 3
    my_heat_pump.cooling_channel.global_index = 4
    my_heat_pump.electricity_output_channel.global_index = 5
    my_heat_pump.number_of_cycles_channel.global_index = 6
    t_air_outdoor_output.global_index = 7
    # Step 0 only samples the temperature; the controller stays off until the next step decides on it.
    my_heat_pump_controller.i_save_state()
    my_heat_pump_controller.i_simulate(0, stsv, False)
    assert 0 == stsv.values[1]

    # Step 1 decides on the sample committed at the end of step 0 and sends the heating signal.
    my_heat_pump_controller.i_save_state()
    my_heat_pump_controller.i_simulate(1, stsv, False)
    # Check if there is a signal to heat up the house
    assert 1 == stsv.values[1]

    my_heat_pump.i_restore_state()
    my_heat_pump.i_simulate(1, stsv, False)
    # Check if the delivered heat is indeed that corresponded to the heat pump model
    assert heat_pump_power == stsv.values[2]


@pytest.mark.base
def test_scale_power_values_raises_runtime_error_when_called_twice() -> None:
    """Calling scale_power_values twice with a non-unit factor raises RuntimeError.

    The conversion guard rejects double-application of a dimensionless power
    scale factor because the power attributes in W would be scaled twice. A
    RuntimeError (not a bare Exception) signals the runtime-state violation.
    """
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)

    my_heat_pump = generic_heat_pump.GenericHeatPump(
        config=generic_heat_pump.GenericHeatPumpConfig(
            manufacturer="Viessmann Werke GmbH & Co KG",
            component_id=ComponentID(name="GenericHeatPump"),
            heat_pump_name="Vitocal 300-A AWO-AC 301.B07",
            min_operation_time_in_seconds=30,
            min_idle_time_in_seconds=15,
        ),
        my_simulation_parameters=my_simulation_parameters,
    )

    # First application with a non-unit factor converts and marks the pump.
    my_heat_pump.scale_power_values(2.0)
    assert my_heat_pump.has_been_converted is True

    # Second application must raise RuntimeError (the reachable guard from #966).
    with pytest.raises(RuntimeError, match="already been converted"):
        my_heat_pump.scale_power_values(2.0)


def _given_wired_controller(
    mode: int,
    temperature_air_heating_in_celsius: float = 18.0,
    temperature_air_cooling_in_celsius: float = 28.0,
    offset_in_celsius: float = 1.0,
) -> tuple[generic_heat_pump.GenericHeatPumpController, cp.SingleTimeStepValues]:
    """Build a controller whose temperature, electricity and state slots are 0, 1 and 2."""
    simulation_parameters = SimulationParameters.one_day_only(2017, 60)
    controller = generic_heat_pump.GenericHeatPumpController(
        config=generic_heat_pump.GenericHeatPumpControllerConfig(
            component_id=ComponentID(name="GenericHeatPumpController"),
            temperature_air_heating_in_celsius=temperature_air_heating_in_celsius,
            temperature_air_cooling_in_celsius=temperature_air_cooling_in_celsius,
            offset_in_celsius=offset_in_celsius,
            mode=mode,
        ),
        my_simulation_parameters=simulation_parameters,
    )
    temperature_mean_output = cp.ComponentOutput(
        "FakeHouse",
        "TemperatureMean",
        lt.LoadTypes.TEMPERATURE,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeHouse"),
    )
    electricity_output = cp.ComponentOutput(
        "FakeMeter",
        "ElectricityAvailable",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID("FakeMeter"),
    )
    temperature_mean_output.global_index = 0
    electricity_output.global_index = 1
    controller.temperature_mean_channel.source_output = temperature_mean_output
    controller.electricity_input_channel.source_output = electricity_output
    controller.state_channel.global_index = 2
    return controller, cp.SingleTimeStepValues(3)


def _run_pass(
    controller: generic_heat_pump.GenericHeatPumpController,
    stsv: cp.SingleTimeStepValues,
    temperature_mean_in_celsius: float,
    electricity_input_in_watt: float,
    force_convergence: bool = False,
) -> float:
    """Run one pass as the simulator does: restore the committed state, then simulate."""
    stsv.values[0] = temperature_mean_in_celsius
    stsv.values[1] = electricity_input_in_watt
    controller.i_restore_state()
    controller.i_simulate(0, stsv, force_convergence)
    return stsv.values[2]


@pytest.mark.base
def test_every_pass_of_a_step_sends_the_same_signal_and_the_next_step_decides_on_the_last_pass_sample() -> None:
    """A pass's signal depends on the committed state, not on the inputs earlier passes of the step read.

    Step 0 samples 10 °C and stays off. Step 1 decides heating on that committed sample; its
    passes read 10, 30 and 5 °C and include a forced pass, all still sending heating. The last
    pass samples 25 °C, so step 2 turns off on that committed sample rather than on an earlier one.
    """
    controller, stsv = _given_wired_controller(mode=1)
    controller.i_save_state()
    sampled_step = _run_pass(controller, stsv, 10.0, 0.0)

    controller.i_save_state()
    signals = [
        _run_pass(controller, stsv, 10.0, 0.0),
        _run_pass(controller, stsv, 30.0, 0.0),
        _run_pass(controller, stsv, 5.0, 0.0),
        _run_pass(controller, stsv, 25.0, 0.0, force_convergence=True),
    ]
    controller.i_save_state()
    next_step_signal = _run_pass(controller, stsv, 5.0, 0.0)

    assert sampled_step == 0.0
    assert signals == [1.0, 1.0, 1.0, 1.0]
    assert next_step_signal == 0.0


@pytest.mark.base
def test_smart_mode_uses_the_electricity_balance_sampled_at_the_end_of_the_previous_step() -> None:
    """Smart mode widens the heating band on the electricity balance committed with the previous sample.

    Step 0 samples 18 °C with a negative balance (-100 W, which currently widens the band). Step 1
    starts heating because 18 °C is below the widened 18.5 °C switch-on point; its passes read
    other balances and all send heating. Its last pass samples 20 °C with a positive balance
    (+100 W). Step 2, whose pass reads -100 W again, turns off because 20 °C is above the
    un-widened 19 °C switch-off point of the committed balance, not the widening of its own pass.
    """
    controller, stsv = _given_wired_controller(mode=2)
    controller.i_save_state()
    sampled_step = _run_pass(controller, stsv, 18.0, -100.0)

    controller.i_save_state()
    signals = [
        _run_pass(controller, stsv, 18.0, 100.0),
        _run_pass(controller, stsv, 5.0, 100.0),
        _run_pass(controller, stsv, 20.0, 100.0),
    ]
    controller.i_save_state()
    next_step_signal = _run_pass(controller, stsv, 20.0, -100.0)

    assert sampled_step == 0.0
    assert signals == [1.0, 1.0, 1.0]
    assert next_step_signal == 0.0


@pytest.mark.base
def test_heating_only_conditions_never_command_cooling() -> None:
    """Mode 1 heats and switches off, but a hot sample stays off instead of starting cooling."""
    controller, stsv = _given_wired_controller(mode=1)
    mode = generic_heat_pump.GenericHeatPumpControllerMode

    assert controller.conditions(mode.OFF, 30.0) == mode.OFF
    assert controller.conditions(mode.COOLING, 30.0) == mode.OFF
    assert controller.conditions(mode.OFF, 17.0) == mode.HEATING
    assert controller.conditions(mode.HEATING, 20.0) == mode.OFF

    controller.previous_state = generic_heat_pump.GenericHeatPumpControllerState(
        mode=mode.OFF,
        temperature_mean_in_celsius=30.0,
        electricity_input_in_watt=0.0,
    )
    assert _run_pass(controller, stsv, 30.0, 0.0) == 0.0
    controller.previous_state = generic_heat_pump.GenericHeatPumpControllerState(
        mode=mode.COOLING,
        temperature_mean_in_celsius=30.0,
        electricity_input_in_watt=0.0,
    )
    assert _run_pass(controller, stsv, 30.0, 0.0) == 0.0


@pytest.mark.base
def test_smart_conditions_cools_above_the_cooling_setpoint_and_stops_below_the_hysteresis_band() -> None:
    """Mode 2 enters cooling from off on a hot sample and leaves cooling at the lower cooling threshold."""
    controller, _ = _given_wired_controller(mode=2)
    mode = generic_heat_pump.GenericHeatPumpControllerMode

    assert controller.smart_conditions(mode.OFF, 30.0, 0.0) == mode.COOLING
    assert controller.smart_conditions(mode.COOLING, 28.0, 0.0) == mode.COOLING
    assert controller.smart_conditions(mode.COOLING, 26.0, 0.0) == mode.OFF
    assert controller.smart_conditions(mode.OFF, 18.0, 0.0) == mode.OFF
    assert controller.smart_conditions(mode.OFF, 17.0, 0.0) == mode.HEATING


@pytest.mark.base
def test_committed_cooling_state_emits_minus_one() -> None:
    """A committed COOLING state maps to the heat pump's cooling signal -1."""
    controller, stsv = _given_wired_controller(mode=2)
    controller.previous_state = generic_heat_pump.GenericHeatPumpControllerState(
        mode=generic_heat_pump.GenericHeatPumpControllerMode.COOLING,
        temperature_mean_in_celsius=28.0,
        electricity_input_in_watt=0.0,
    )
    assert _run_pass(controller, stsv, 28.0, 0.0) == -1.0


@pytest.mark.base
@pytest.mark.parametrize("invalid_mode", [0, 3, -1, "2", None, True, 1.5])
def test_config_refuses_an_invalid_control_mode(invalid_mode: Any) -> None:
    """A mode other than 1 or 2 is refused at configuration, not silently mapped to a permanent off."""
    with pytest.raises(ValueError, match="mode must be 1 .* or 2"):
        generic_heat_pump.GenericHeatPumpControllerConfig(
            component_id=ComponentID(name="GenericHeatPumpController"),
            mode=invalid_mode,
        )


@pytest.mark.base
@pytest.mark.parametrize("invalid_mode", [0, 3, "2", None, True, 1.5])
def test_build_and_decide_refuse_an_invalid_control_mode(invalid_mode: Any) -> None:
    """Direct build and decide calls refuse a mode other than 1 or 2 instead of treating it as off."""
    controller, _ = _given_wired_controller(mode=1)
    with pytest.raises(ValueError, match="mode must be 1 .* or 2"):
        controller.build(
            temperature_air_heating_in_celsius=18.0,
            temperature_air_cooling_in_celsius=28.0,
            offset_in_celsius=1.0,
            mode=invalid_mode,
        )

    controller, _ = _given_wired_controller(mode=1)
    controller.mode = invalid_mode
    with pytest.raises(ValueError, match="mode must be 1 .* or 2"):
        controller.decide(
            generic_heat_pump.GenericHeatPumpControllerState(
                temperature_mean_in_celsius=10.0,
                electricity_input_in_watt=0.0,
            )
        )


@pytest.mark.base
def test_an_unknown_controller_state_mode_raises_instead_of_switching_off() -> None:
    """The mode-to-signal mapping has an explicit OFF branch and refuses any other value."""
    controller, stsv = _given_wired_controller(mode=1)
    controller.previous_state = generic_heat_pump.GenericHeatPumpControllerState(
        mode="unknown",  # type: ignore[arg-type]
        temperature_mean_in_celsius=10.0,
        electricity_input_in_watt=0.0,
    )
    with pytest.raises(ValueError, match="unknown heat pump controller mode"):
        _run_pass(controller, stsv, 10.0, 0.0)


def _cold_started_timestep_loop(simulator: Any) -> Callable[[], Tuple[Sequence[Sequence[float]], List[int]]]:
    """Return a loop that runs every step from an all-zero start vector, as before the simulator warm start."""
    timesteps = simulator.get_simulation_parameters().timesteps

    def run_cold_timestep_loop() -> Tuple[Sequence[Sequence[float]], List[int]]:
        all_result_lines: List[Sequence[float]] = []
        pass_counts: List[int] = []
        cold_start_values = cp.SingleTimeStepValues(len(simulator.all_outputs))
        for step in range(timesteps):
            resulting_stsv, iteration_tries, _ = simulator.process_one_timestep(step, cold_start_values)
            pass_counts.append(iteration_tries)
            all_result_lines.append(resulting_stsv.values)
        return all_result_lines, pass_counts

    return run_cold_timestep_loop


def _week_kpis(
    setup_stem: str,
    warm_start: bool,
    result_directory: Path,
    seconds_per_timestep: int = 60,
) -> Dict[str, Any]:
    """Run one January week of an energy system from a warm or all-zero step start; return its KPI leaves."""
    parameters = SimulationParameters.one_week_only(year=2021, seconds_per_timestep=seconds_per_timestep)
    parameters.result_directory = str(result_directory)
    parameters.post_processing_options.extend(
        [PostProcessingOptions.COMPUTE_KPIS, PostProcessingOptions.WRITE_KPIS_TO_JSON]
    )
    setup_path = Path(__file__).resolve().parents[1] / "energy_systems" / f"{setup_stem}.energy_system.yaml"
    with CalculationScope.open(label=str(setup_path), run_directory=str(result_directory)):
        simulator = build_energy_system(setup_path, parameters).simulator
        if not warm_start:
            simulator.run_timestep_loop = _cold_started_timestep_loop(simulator)  # type: ignore[method-assign]
        simulator.run_all_timesteps()
    kpi_path = result_directory / "all_kpis.json"
    assert kpi_path.is_file(), kpi_path
    return golden_leaves(json.loads(kpi_path.read_text(encoding="utf-8")))


@pytest.mark.system_setups
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_cold_started_and_warm_started_weeks_of_both_generic_heat_pump_setups_agree(
    tmp_path: Path, seconds_per_timestep: int
) -> None:
    """A January week of basic_household and default_connections agrees from a cold and a warm start.

    Catches a GenericHeatPumpController decision that still depends on the step's iteration start
    vector or pass history at both the 60 s and coarse 900 s steps, where forced convergence and
    part-load rules act: every numeric KPI must agree within the simulator's convergence
    threshold, and non-numeric KPIs exactly.
    """
    for setup_stem in ("basic_household", "default_connections"):
        case_directory = tmp_path / f"{setup_stem}-{seconds_per_timestep}"
        cold = _week_kpis(
            setup_stem,
            warm_start=False,
            result_directory=case_directory / "cold",
            seconds_per_timestep=seconds_per_timestep,
        )
        warm = _week_kpis(
            setup_stem,
            warm_start=True,
            result_directory=case_directory / "warm",
            seconds_per_timestep=seconds_per_timestep,
        )
        assert cold.keys() == warm.keys(), setup_stem
        for key, cold_leaf in cold.items():
            warm_leaf = warm[key]
            cold_value = cold_leaf["value"]
            warm_value = warm_leaf["value"]
            if isinstance(cold_value, bool) or not isinstance(cold_value, (int, float)):
                assert warm_value == cold_value, (setup_stem, key, cold_value, warm_value)
            else:
                assert warm_value == pytest.approx(
                    cold_value, rel=0.0, abs=cp.SingleTimeStepValues.CONVERGENCE_THRESHOLD
                ), (setup_stem, key, cold_value, warm_value)

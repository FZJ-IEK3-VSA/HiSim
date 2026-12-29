"""The solar pump controller as a state machine: every transition, the full-storage stop, forced passes and iteration safety.

The thresholds stand here as numbers, not as the controller's constants, so a changed constant fails a test.
"""

import itertools
import random
from typing import Any, ClassVar, Dict, List, Tuple

import pytest

from hisim.components.solar_thermal_system import SolarPumpState, SolarThermalSystem, SolarThermalSystemController
from tests.part_load_rigs import AllInputsRig, CollectorRig, SolarControllerRig

pytestmark = pytest.mark.base


class SolarPumpTransitions:
    """The transitions of the solar pump's controller, with both sides of every threshold."""

    #: Each row: the state the last step ended in, the storage's start-of-step temperature in °C at both sensors, how
    #: far the collector's sensor is above it in K, the state of this step, and what the row checks.
    TABLE: ClassVar[List[Tuple[SolarPumpState, float, float, SolarPumpState, str]]] = [
        (SolarPumpState.IDLE, 50.0, 7.0, SolarPumpState.IDLE, "a standing pump stays off at exactly 7 K"),
        (SolarPumpState.IDLE, 50.0, 7.01, SolarPumpState.RUNNING, "a standing pump starts just above 7 K"),
        (SolarPumpState.IDLE, 50.0, 5.0, SolarPumpState.IDLE, "a standing pump stays off between 3 K and 7 K"),
        (SolarPumpState.IDLE, 50.0, -10.0, SolarPumpState.IDLE, "a standing pump stays off under a cold collector"),
        (SolarPumpState.IDLE, 60.5, 20.0, SolarPumpState.RUNNING, "a storage above the backups' 60 °C aim is not full"),
        (SolarPumpState.IDLE, 78.5, 20.0, SolarPumpState.RUNNING, "a released stop stays released between 77 °C and 80 °C"),
        (SolarPumpState.IDLE, 80.0, 20.0, SolarPumpState.RUNNING, "the stop does not set at exactly 80 °C"),
        (SolarPumpState.IDLE, 80.01, 20.0, SolarPumpState.HELD_BY_FULL_STORAGE, "the stop sets just above 80 °C"),
        (SolarPumpState.IDLE, 80.01, 0.0, SolarPumpState.HELD_BY_FULL_STORAGE, "the stop sets under a cold collector too"),
        (SolarPumpState.RUNNING, 50.0, 3.0, SolarPumpState.IDLE, "a running pump stops at exactly 3 K"),
        (SolarPumpState.RUNNING, 50.0, 3.01, SolarPumpState.RUNNING, "a running pump keeps running just above 3 K"),
        (SolarPumpState.RUNNING, 80.0, 5.0, SolarPumpState.RUNNING, "a running pump fills the storage to 80 °C"),
        (SolarPumpState.RUNNING, 80.01, 20.0, SolarPumpState.HELD_BY_FULL_STORAGE, "the stop stops a running pump"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, 81.0, 20.0, SolarPumpState.HELD_BY_FULL_STORAGE, "the stop holds above 80 °C"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, 77.01, 20.0, SolarPumpState.HELD_BY_FULL_STORAGE, "the stop holds just above 77 °C"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, 77.0, 7.0, SolarPumpState.IDLE, "at 77 °C the stop releases a pump that stood"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, 77.0, 7.01, SolarPumpState.RUNNING, "a released pump starts just above 7 K"),
    ]


@pytest.mark.parametrize(
    ("previous_state", "storage_c", "collector_above_storage_in_kelvin", "expected_state"),
    [row[:4] for row in SolarPumpTransitions.TABLE],
    ids=[row[4] for row in SolarPumpTransitions.TABLE],
)
def test_the_pump_starts_above_seven_kelvin_stops_at_three_and_stands_from_eighty_to_seventy_seven_degrees(
    previous_state: SolarPumpState,
    storage_c: float,
    collector_above_storage_in_kelvin: float,
    expected_state: SolarPumpState,
) -> None:
    """Every transition, with both sides of each threshold.

    Without the first band the pump would switch every step, and without the second one a full storage would switch it
    every second step. A pump that ignored the stop would heat a full storage further.
    """
    next_state = SolarThermalSystemController.next_state(
        previous_state=previous_state,
        collector_sensor_temperature_in_celsius=storage_c + collector_above_storage_in_kelvin,
        storage_temperature_at_start_in_celsius=storage_c,
        upper_storage_temperature_at_start_in_celsius=storage_c,
    )
    assert next_state is expected_state


def test_the_transition_table_has_a_row_from_every_state_to_every_state() -> None:
    """A step can lead from each of the three states to each of them; a pair without a row would be untested."""
    assert {(row[0], row[3]) for row in SolarPumpTransitions.TABLE} == set(itertools.product(SolarPumpState, repeat=2))


@pytest.mark.parametrize(
    ("upper_storage_c", "expected_state"), [(81.0, SolarPumpState.HELD_BY_FULL_STORAGE), (75.0, SolarPumpState.RUNNING)]
)
def test_the_full_storage_stop_reads_the_upper_sensor_and_the_difference_the_lower_one(
    upper_storage_c: float, expected_state: SolarPumpState
) -> None:
    """Over a bottom at 30 °C a collector at 60 °C starts the pump under a top at 75 °C, and a top at 81 °C stops it.

    A controller that read the two sensors the other way round would run into the hot top and stand under the cooler one.
    """
    controller, stsv, fakes = SolarControllerRig.build(900)
    values = SolarControllerRig.values(start_c=30.0, collector_above_storage_in_kelvin=30.0)
    values[controller.UpperStorageTemperatureAtStartOfStepInCelsius] = upper_storage_c
    AllInputsRig.step(controller, stsv, fakes, values)
    assert controller.state is expected_state


def test_every_step_of_a_random_run_saves_the_state_whose_outputs_it_published() -> None:
    """Over 2000 random steps, about a third of them forced, the saved state and the published outputs say the same.

    A step that saved a stopped pump and published a running one would choose the wrong thresholds in the next step.
    The seed is fixed, so a failure repeats. The storage stays near its maximum and the collector near the two
    differences, where the decisions change.
    """
    rng = random.Random(20261226)
    controller, stsv, fakes = SolarControllerRig.build(900)
    committed_states = []
    for timestep in range(2000):
        controller.i_save_state()
        previous_state = controller.previous_state
        start_c = rng.uniform(74.0, 83.0)
        outputs: Dict[str, float] = {}
        for force_convergence in (False, rng.random() < 0.3):
            values = SolarControllerRig.values(
                start_c=start_c,
                end_c=start_c + rng.uniform(-1.0, 6.0),
                actual_ratio=rng.choice((0.0, 0.4, 1.0)),
                collector_above_storage_in_kelvin=rng.uniform(-2.0, 12.0),
            )
            controller.i_restore_state()
            outputs = AllInputsRig.step(
                controller, stsv, fakes, values, timestep=timestep, force_convergence=force_convergence
            )
        signal = outputs[controller.ControlSignalToSolarThermalSystem]
        ratio = outputs[controller.RequestedPartLoadRatio]
        assert (controller.state is SolarPumpState.RUNNING) == (signal == 1 and ratio > 0.0)
        stop_above_c = 77.0 if previous_state is SolarPumpState.HELD_BY_FULL_STORAGE else 80.0
        assert (controller.state is SolarPumpState.HELD_BY_FULL_STORAGE) == (start_c > stop_above_c)
        if controller.state is SolarPumpState.HELD_BY_FULL_STORAGE:
            assert signal == 0
        committed_states.append(controller.state)
    assert set(committed_states) == set(SolarPumpState)


@pytest.mark.parametrize("starting_state", list(SolarPumpState))
def test_the_passes_before_a_pass_change_nothing_from_any_saved_state(starting_state: SolarPumpState) -> None:
    """After passes with other inputs, one of them forced, a pass gives what it gives as the first pass of the step."""
    starts = {
        SolarPumpState.IDLE: SolarControllerRig.values(start_c=50.0, collector_above_storage_in_kelvin=0.0),
        SolarPumpState.RUNNING: SolarControllerRig.values(start_c=50.0, collector_above_storage_in_kelvin=10.0),
        SolarPumpState.HELD_BY_FULL_STORAGE: SolarControllerRig.values(start_c=81.0, collector_above_storage_in_kelvin=10.0),
    }
    other_passes = [
        (SolarControllerRig.values(start_c=82.0, collector_above_storage_in_kelvin=15.0), False),
        (SolarControllerRig.values(start_c=40.0, collector_above_storage_in_kelvin=15.0), False),
        (SolarControllerRig.values(start_c=40.0, collector_above_storage_in_kelvin=-5.0), False),
        (SolarControllerRig.values(start_c=40.0, collector_above_storage_in_kelvin=-5.0, actual_ratio=0.6), True),
    ]
    # inside both bands, where the saved state decides: 78.5 °C in the storage, 5 K of difference
    final_values = SolarControllerRig.values(start_c=78.5, collector_above_storage_in_kelvin=5.0)

    def final_outputs(passes: List[Tuple[Dict[str, float], bool]]) -> Dict[str, float]:
        """Return the outputs of the final pass, simulated after ``passes`` in a step that starts in ``starting_state``."""
        controller, stsv, fakes = SolarControllerRig.build(900)
        AllInputsRig.step(controller, stsv, fakes, starts[starting_state], timestep=100)
        controller.i_save_state()
        for values, force_convergence in passes:
            controller.i_restore_state()
            assert controller.state is starting_state
            AllInputsRig.step(controller, stsv, fakes, values, timestep=101, force_convergence=force_convergence)
        controller.i_restore_state()
        outputs = AllInputsRig.step(controller, stsv, fakes, final_values, timestep=101)
        assert controller.state is starting_state
        return outputs

    assert final_outputs(other_passes) == final_outputs([])


def test_a_forced_pass_keeps_the_pump_off_a_full_storage_even_if_the_collector_reports_a_run() -> None:
    """A forced pass over a full storage publishes a standing pump and saves the stop, whatever ratio it reads.

    A controller that published the reported ratio would heat the full storage and save a stop it did not publish. The
    pump stood in that step, so after the stop releases it starts above 7 K, not above 3 K.
    """
    controller, stsv, fakes = SolarControllerRig.build(900)

    def signal_and_ratio(force_convergence: bool = False, **values: float) -> Tuple[float, float]:
        """Return the pump signal and the requested ratio of one pass from the saved state."""
        controller.i_restore_state()
        outputs = AllInputsRig.step(
            controller, stsv, fakes, SolarControllerRig.values(**values), timestep=100, force_convergence=force_convergence
        )
        return outputs[controller.ControlSignalToSolarThermalSystem], outputs[controller.RequestedPartLoadRatio]

    assert signal_and_ratio(force_convergence=True, start_c=81.0, actual_ratio=0.5) == (0.0, 0.0)
    controller.i_save_state()
    assert controller.previous_state is SolarPumpState.HELD_BY_FULL_STORAGE
    assert signal_and_ratio(start_c=78.5) == (0.0, 0.0)  # not yet 3 K below the maximum
    assert signal_and_ratio(start_c=76.0, collector_above_storage_in_kelvin=5.0) == (0.0, 0.0)
    assert signal_and_ratio(start_c=76.0, collector_above_storage_in_kelvin=8.0) == (1.0, 1.0)


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize(
    ("storage_c", "expected_state"), [(45.0, SolarPumpState.RUNNING), (81.0, SolarPumpState.HELD_BY_FULL_STORAGE)]
)
def test_controller_and_collector_agree_at_the_end_of_a_forced_step(
    storage_c: float, expected_state: SolarPumpState, seconds_per_timestep: int
) -> None:
    """The collector's own ratio, fed back pass by pass, matches the saved state after 12 free passes and a forced one.

    The step starts with a sunny collector whose pump ran through the step before. Over a storage at 45 °C it keeps
    running; over one at 81 °C it stands, and the forced pass must not bring the reported run of the last step back.
    """
    controller, controller_stsv, controller_fakes = SolarControllerRig.build(seconds_per_timestep)
    collector = CollectorRig.build(seconds_per_timestep, initial_collector_temperature_in_celsius=storage_c + 20.0)
    collector_stsv, collector_fakes = AllInputsRig.build(collector)
    controller.previous_state = SolarPumpState.RUNNING
    commands: Dict[str, float] = {}
    answer: Dict[str, Any] = {SolarThermalSystem.ActualPartLoadRatio: 1.0}
    for number_of_pass in range(1, 14):
        controller.i_restore_state()
        commands = AllInputsRig.step(
            controller,
            controller_stsv,
            controller_fakes,
            SolarControllerRig.values(start_c=storage_c, actual_ratio=answer[SolarThermalSystem.ActualPartLoadRatio]),
            force_convergence=number_of_pass == 13,
        )
        collector.i_restore_state()
        inputs = CollectorRig.sunny_inputs(
            control_signal=commands[controller.ControlSignalToSolarThermalSystem],
            requested_ratio=commands[controller.RequestedPartLoadRatio],
            inlet_at_start_of_step_c=storage_c,
        )
        inputs[SolarThermalSystem.TemperatureCollectorInletDegC] = storage_c
        answer = AllInputsRig.step(collector, collector_stsv, collector_fakes, inputs)
    expected = 1.0 if expected_state is SolarPumpState.RUNNING else 0.0
    assert controller.state is expected_state
    assert commands[controller.ControlSignalToSolarThermalSystem] == expected
    assert answer[SolarThermalSystem.ActualPartLoadRatio] == expected

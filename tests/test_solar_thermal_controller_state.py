"""State-machine unit tests for ``SolarThermalSystemController`` and ``SolarPumpState``.

Verifies the 3-state ``SolarPumpState`` Enum, every transition and boundary of ``SolarThermalSystemController.next_state``,
transition-table coverage, seeded random-sweep invariants (``hypothesis`` is not a declared test dependency, so properties
are checked over deterministic random sweeps), and save/restore iteration safety across all three states including
``force_convergence``.
"""

import random
from typing import ClassVar, Set, Tuple

import pytest

from hisim.components.solar_thermal_system import SolarPumpState, SolarThermalSystemController
from tests.part_load_rigs import AllInputsRig, SolarControllerRig

pytestmark = pytest.mark.base


class StateMachineSpec:
    """Declared transition table and thresholds of ``SolarThermalSystemController.next_state``."""

    #: The switch-on temperature difference, in K.
    ON_DIFF_K: ClassVar[float] = SolarThermalSystemController.SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN

    #: The switch-off temperature difference, in K.
    OFF_DIFF_K: ClassVar[float] = SolarThermalSystemController.SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN

    #: The maximum storage temperature above which the full-storage stop sets, in °C.
    MAX_STORAGE_C: ClassVar[float] = SolarThermalSystemController.MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS

    #: The storage temperature at and below which a held full-storage stop releases, in °C.
    RESTART_STORAGE_C: ClassVar[float] = (
        MAX_STORAGE_C - SolarThermalSystemController.FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN
    )

    #: Tiny offset used to probe strict inequalities just past each hysteresis boundary.
    EPSILON: ClassVar[float] = 1e-6

    #: All 9 physically reachable ``(from_state, to_state)`` edges of the 3-state machine.
    DECLARED_EDGES: ClassVar[Set[Tuple[SolarPumpState, SolarPumpState]]] = {
        (previous, following) for previous in SolarPumpState for following in SolarPumpState
    }

    #: Rows: (previous_state, storage_c, diff_k, force_convergence, actual_ratio, expected_state, description).
    TRANSITIONS: ClassVar = [
        # From IDLE (unforced)
        (SolarPumpState.IDLE, 50.0, ON_DIFF_K, False, 0.0, SolarPumpState.IDLE, "idle stays idle at switch-on edge"),
        (SolarPumpState.IDLE, 50.0, ON_DIFF_K + EPSILON, False, 0.0, SolarPumpState.RUNNING, "idle starts above switch-on edge"),
        (SolarPumpState.IDLE, MAX_STORAGE_C, ON_DIFF_K + 1.0, False, 0.0, SolarPumpState.RUNNING, "idle starts at max storage temp"),
        (SolarPumpState.IDLE, MAX_STORAGE_C + EPSILON, ON_DIFF_K + 10.0, False, 0.0, SolarPumpState.HELD_BY_FULL_STORAGE, "idle enters stop above max temp"),
        (SolarPumpState.IDLE, MAX_STORAGE_C + EPSILON, 0.0, False, 0.0, SolarPumpState.HELD_BY_FULL_STORAGE, "idle enters stop above max temp when cold"),
        # From RUNNING (unforced)
        (SolarPumpState.RUNNING, 50.0, OFF_DIFF_K + EPSILON, False, 0.0, SolarPumpState.RUNNING, "running stays on above switch-off edge"),
        (SolarPumpState.RUNNING, 50.0, OFF_DIFF_K, False, 0.0, SolarPumpState.IDLE, "running stops at switch-off edge"),
        (SolarPumpState.RUNNING, MAX_STORAGE_C, OFF_DIFF_K + 1.0, False, 0.0, SolarPumpState.RUNNING, "running stays on at max storage temp"),
        (SolarPumpState.RUNNING, MAX_STORAGE_C + EPSILON, 20.0, False, 0.0, SolarPumpState.HELD_BY_FULL_STORAGE, "running enters stop above max temp"),
        # From HELD_BY_FULL_STORAGE (unforced)
        (SolarPumpState.HELD_BY_FULL_STORAGE, RESTART_STORAGE_C + EPSILON, 20.0, False, 0.0, SolarPumpState.HELD_BY_FULL_STORAGE, "held stays held above restart temp"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, RESTART_STORAGE_C, ON_DIFF_K, False, 0.0, SolarPumpState.IDLE, "held releases to idle at restart temp and on-edge"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, RESTART_STORAGE_C, ON_DIFF_K + EPSILON, False, 0.0, SolarPumpState.RUNNING, "held releases to running at restart temp"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, 50.0, 5.0, False, 0.0, SolarPumpState.IDLE, "held releases to idle in band (7 K threshold)"),
        # Forced convergence: below/at stop threshold follows actual_part_load_ratio
        (SolarPumpState.IDLE, 50.0, 0.0, True, 0.4, SolarPumpState.RUNNING, "forced idle with positive ratio becomes running"),
        (SolarPumpState.IDLE, 50.0, 20.0, True, 0.0, SolarPumpState.IDLE, "forced idle with zero ratio stays idle"),
        (SolarPumpState.RUNNING, 50.0, 20.0, True, 0.0, SolarPumpState.IDLE, "forced running with zero ratio becomes idle"),
        (SolarPumpState.RUNNING, 50.0, 0.0, True, 1.0, SolarPumpState.RUNNING, "forced running with positive ratio stays running"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, RESTART_STORAGE_C, 0.0, True, 0.5, SolarPumpState.RUNNING, "forced held at restart temp with ratio > 0 runs"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, RESTART_STORAGE_C, 20.0, True, 0.0, SolarPumpState.IDLE, "forced held at restart temp with ratio 0 idles"),
        # Forced convergence: full-storage stop takes precedence over actual_part_load_ratio > 0
        (SolarPumpState.IDLE, MAX_STORAGE_C + EPSILON, 20.0, True, 0.5, SolarPumpState.HELD_BY_FULL_STORAGE, "forced idle above max temp enters stop"),
        (SolarPumpState.RUNNING, MAX_STORAGE_C + EPSILON, 20.0, True, 0.8, SolarPumpState.HELD_BY_FULL_STORAGE, "forced running above max temp enters stop"),
        (SolarPumpState.HELD_BY_FULL_STORAGE, RESTART_STORAGE_C + EPSILON, 20.0, True, 0.5, SolarPumpState.HELD_BY_FULL_STORAGE, "forced held above restart stays held"),
    ]


def test_solar_pump_state_has_only_the_three_valid_states() -> None:
    """Catches reintroduction of an impossible fourth state or extra enum member."""
    assert set(SolarPumpState) == {
        SolarPumpState.IDLE,
        SolarPumpState.RUNNING,
        SolarPumpState.HELD_BY_FULL_STORAGE,
    }


@pytest.mark.parametrize(
    ("previous_state", "storage_c", "diff_k", "force_convergence", "actual_ratio", "expected_state"),
    [row[:6] for row in StateMachineSpec.TRANSITIONS],
    ids=[row[6] for row in StateMachineSpec.TRANSITIONS],
)
def test_next_state_matches_every_declared_transition_and_boundary(
    previous_state: SolarPumpState,
    storage_c: float,
    diff_k: float,
    force_convergence: bool,
    actual_ratio: float,
    expected_state: SolarPumpState,
) -> None:
    """Catches any wrong hysteresis boundary, missing state branch, or forced-convergence precedence bug."""
    result = SolarThermalSystemController.next_state(
        previous_state=previous_state,
        collector_sensor_temperature_in_celsius=storage_c + diff_k,
        storage_temperature_at_start_in_celsius=storage_c,
        upper_storage_temperature_at_start_in_celsius=storage_c,
        force_convergence=force_convergence,
        actual_part_load_ratio=actual_ratio,
    )
    assert result is expected_state


def test_transition_table_covers_every_declared_edge_and_takes_no_undeclared_edge() -> None:
    """Catches a dead state transition or an undeclared edge taken by the state machine."""
    taken: Set[Tuple[SolarPumpState, SolarPumpState]] = set()
    for previous_state, storage_c, diff_k, force_convergence, actual_ratio, expected_state, _ in StateMachineSpec.TRANSITIONS:
        result = SolarThermalSystemController.next_state(
            previous_state=previous_state,
            collector_sensor_temperature_in_celsius=storage_c + diff_k,
            storage_temperature_at_start_in_celsius=storage_c,
            upper_storage_temperature_at_start_in_celsius=storage_c,
            force_convergence=force_convergence,
            actual_part_load_ratio=actual_ratio,
        )
        assert result is expected_state
        taken.add((previous_state, result))
    assert taken == StateMachineSpec.DECLARED_EDGES


def test_seeded_random_sweep_preserves_state_machine_invariants_and_unforced_equivalence() -> None:
    """Catches invariant violations across random multi-step trajectories of sensors and forced passes.

    Checks over 3000 deterministic pseudo-random steps:
    * output is always a valid ``SolarPumpState``;
    * storage strictly above 80 °C always yields ``HELD_BY_FULL_STORAGE`` (even when forced with ratio > 0);
    * ``HELD_BY_FULL_STORAGE`` stays held while storage is strictly above 77 °C;
    * unforced transitions match the legacy two-boolean hysteresis semantics identically.
    """
    rng = random.Random(20261226)
    state = SolarPumpState.IDLE
    states = tuple(SolarPumpState)
    for _ in range(3000):
        # Mix random temperatures with boundary values so exact edges are stressed too.
        storage_c = rng.choice(
            [
                rng.uniform(10.0, 95.0),
                StateMachineSpec.RESTART_STORAGE_C,
                StateMachineSpec.MAX_STORAGE_C,
                rng.uniform(76.5, 80.5),
            ]
        )
        diff_k = rng.choice(
            [
                rng.uniform(-20.0, 40.0),
                StateMachineSpec.OFF_DIFF_K,
                StateMachineSpec.ON_DIFF_K,
                rng.uniform(2.5, 7.5),
            ]
        )
        collector_c = storage_c + diff_k
        force_convergence = rng.random() < 0.2
        actual_ratio = rng.choice([0.0, rng.uniform(0.01, 1.0), 1.0]) if force_convergence else 0.0

        nxt = SolarThermalSystemController.next_state(
            previous_state=state,
            collector_sensor_temperature_in_celsius=collector_c,
            storage_temperature_at_start_in_celsius=storage_c,
            upper_storage_temperature_at_start_in_celsius=storage_c,
            force_convergence=force_convergence,
            actual_part_load_ratio=actual_ratio,
        )
        assert nxt in states

        # Invariant 1: storage above maximum always latches full-storage stop.
        if storage_c > StateMachineSpec.MAX_STORAGE_C:
            assert nxt is SolarPumpState.HELD_BY_FULL_STORAGE

        # Invariant 2: held full-storage stop never releases above restart temperature.
        if state is SolarPumpState.HELD_BY_FULL_STORAGE and storage_c > StateMachineSpec.RESTART_STORAGE_C:
            assert nxt is SolarPumpState.HELD_BY_FULL_STORAGE

        # Invariant 3: exact equivalence with legacy 2-boolean logic on unforced passes.
        if not force_convergence:
            old_stop_held = state is SolarPumpState.HELD_BY_FULL_STORAGE
            old_pump_ran = state is SolarPumpState.RUNNING
            expected_stop = (storage_c > StateMachineSpec.MAX_STORAGE_C) or (
                old_stop_held and storage_c > StateMachineSpec.RESTART_STORAGE_C
            )
            if expected_stop:
                assert nxt is SolarPumpState.HELD_BY_FULL_STORAGE
            else:
                threshold = StateMachineSpec.OFF_DIFF_K if old_pump_ran else StateMachineSpec.ON_DIFF_K
                expected_run = (collector_c - storage_c) > threshold
                assert nxt is (SolarPumpState.RUNNING if expected_run else SolarPumpState.IDLE)
        elif nxt is not SolarPumpState.HELD_BY_FULL_STORAGE:
            assert nxt is (SolarPumpState.RUNNING if actual_ratio > 0.0 else SolarPumpState.IDLE)

        state = nxt


@pytest.mark.parametrize("starting_state", list(SolarPumpState))
def test_save_restore_preserves_every_state_across_interfering_passes(starting_state: SolarPumpState) -> None:
    """Catches pass-to-pass state leakage or broken save/restore for any of the three saved states."""
    fresh, fresh_stsv, fresh_fakes = SolarControllerRig.build(900)
    iterated, iterated_stsv, iterated_fakes = SolarControllerRig.build(900)

    def move_to_state(controller: SolarThermalSystemController, stsv: object, fakes: dict) -> None:
        controller.i_save_state()
        if starting_state is SolarPumpState.RUNNING:
            values = SolarControllerRig.values(start_c=50.0, collector_above_storage_in_kelvin=10.0)
        elif starting_state is SolarPumpState.HELD_BY_FULL_STORAGE:
            values = SolarControllerRig.values(start_c=81.0, collector_above_storage_in_kelvin=10.0)
        else:
            values = SolarControllerRig.values(start_c=50.0, collector_above_storage_in_kelvin=0.0)
        controller.i_restore_state()
        AllInputsRig.step(controller, stsv, fakes, values, timestep=100)
        controller.i_save_state()
        assert controller.previous_state is starting_state
        assert controller.state is starting_state

    move_to_state(fresh, fresh_stsv, fresh_fakes)
    move_to_state(iterated, iterated_stsv, iterated_fakes)

    # Interfere with multiple passes hitting all states and forced convergence.
    interfering = [
        (SolarControllerRig.values(start_c=82.0, collector_above_storage_in_kelvin=15.0), False),
        (SolarControllerRig.values(start_c=40.0, collector_above_storage_in_kelvin=15.0), False),
        (SolarControllerRig.values(start_c=40.0, collector_above_storage_in_kelvin=-5.0), False),
        (SolarControllerRig.values(start_c=82.0, collector_above_storage_in_kelvin=15.0, actual_ratio=0.6), True),
    ]
    for values, forced in interfering:
        iterated.i_restore_state()
        AllInputsRig.step(iterated, iterated_stsv, iterated_fakes, values, timestep=101, force_convergence=forced)

    # Final probe sits inside both hysteresis bands (78.5 °C storage, 5 K collector delta).
    probe = SolarControllerRig.values(start_c=78.5, collector_above_storage_in_kelvin=5.0)
    fresh.i_restore_state()
    expected_outputs = AllInputsRig.step(fresh, fresh_stsv, fresh_fakes, probe, timestep=101)
    iterated.i_restore_state()
    actual_outputs = AllInputsRig.step(iterated, iterated_stsv, iterated_fakes, probe, timestep=101)

    assert actual_outputs == expected_outputs
    assert iterated.state is fresh.state
    assert iterated.previous_state is starting_state


def test_forced_pass_with_full_storage_and_positive_actual_ratio_holds_outputs_and_saves_full_storage_stop() -> None:
    """Catches the impossible (pump_runs=True, full_storage_stop_holds=True) state under force_convergence.

    On a forced pass whose storage is above 80 °C while the collector still reports a positive actual ratio, the
    controller must keep publishing the held ratio so convergence stops moving, while saving ``HELD_BY_FULL_STORAGE``
    so the next step still enforces the 3 K restart band.
    """
    controller, stsv, fakes = SolarControllerRig.build(900)
    controller.i_save_state()

    forced_full = SolarControllerRig.values(start_c=81.0, actual_ratio=0.5, collector_above_storage_in_kelvin=15.0)
    controller.i_restore_state()
    forced_outputs = AllInputsRig.step(controller, stsv, fakes, forced_full, timestep=100, force_convergence=True)
    assert forced_outputs[controller.ControlSignalToSolarThermalSystem] == 1
    assert forced_outputs[controller.RequestedPartLoadRatio] == 0.5

    controller.i_save_state()
    assert controller.previous_state is SolarPumpState.HELD_BY_FULL_STORAGE

    # Next step cools to 78.5 °C (inside the 3 K restart band): stop must still hold.
    next_step_values = SolarControllerRig.values(start_c=78.5, collector_above_storage_in_kelvin=15.0)
    controller.i_restore_state()
    next_outputs = AllInputsRig.step(controller, stsv, fakes, next_step_values, timestep=101)
    assert next_outputs[controller.ControlSignalToSolarThermalSystem] == 0
    assert next_outputs[controller.RequestedPartLoadRatio] == 0.0
    assert controller.state is SolarPumpState.HELD_BY_FULL_STORAGE


def test_the_full_storage_stop_reads_the_upper_sensor_and_the_difference_the_lower_one() -> None:
    """A hot top stops the pump over a cold bottom; a hot collector starts it over the same bottom while the top is cooler."""

    def pump_after_idle(upper_storage_temperature_at_start_in_celsius: float) -> SolarPumpState:
        return SolarThermalSystemController.next_state(
            previous_state=SolarPumpState.IDLE,
            collector_sensor_temperature_in_celsius=60.0,
            storage_temperature_at_start_in_celsius=30.0,
            upper_storage_temperature_at_start_in_celsius=upper_storage_temperature_at_start_in_celsius,
        )

    assert pump_after_idle(81.0) is SolarPumpState.HELD_BY_FULL_STORAGE
    assert pump_after_idle(75.0) is SolarPumpState.RUNNING

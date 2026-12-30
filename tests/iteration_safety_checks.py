"""State-snapshot comparison, iteration-safety checks and forced-pass checks.

Provides the reusable property-checking algorithms driven by ``tests/test_component_iteration_safety.py``:

* :class:`StateSnapshot`: deeply snapshots and compares all mutable instance attributes (NaN == NaN), excluding
  wiring channels, configurations, simulation parameters and shared prepared series.
* :class:`IterationSafetyChecks`: verifies ``save; dirty passes...; restore; simulate(X); save`` against a fresh
  ``save; simulate(X); save``, repeated unforced and forced pass repeatability, and forced-pass behaviour with
  same inputs ``X`` and different inputs ``Y``.
"""

from __future__ import annotations

import copy
import dataclasses
import enum
import math
import random
import types
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

from hisim import component as cp
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.config import ConfigBase
from hisim.explicit_state_controller import ExplicitStateController
from hisim.preparation.store import PreparedSeriesStore
from hisim.simulationparameters import SimulationParameters
from tests.iteration_safety_rig import InputSampler, IsolatedComponent


class StateSnapshot:
    """Deeply snapshots and compares a component's mutable instance attributes, excluding wiring and config."""

    #: Instance attribute types that describe static wiring, configuration or shared prepared series, not state.
    NON_STATE_TYPES: ClassVar[Tuple[type, ...]] = (
        cp.ComponentInput,
        cp.ComponentOutput,
        ConfigBase,
        SimulationParameters,
        PreparedSeriesStore,
    )
    #: Top-level framework attribute names that never carry simulation state, plus monotonic log-once guards that affect no output.
    IGNORED_ATTRIBUTES: ClassVar[frozenset[str]] = frozenset(
        {
            "component_name",
            "my_display_config",
            "default_connections",
            "log_connections",
            "enable_logging",
            "inputs",
            "outputs",
            "minimal_refrigerant_lift_warning_logged",
        }
    )
    #: Attributes of nested objects that are written before every use, so what a pass leaves in them has no effect: the
    #: normalized power of bslib's battery model.
    SCRATCH_ATTRIBUTES: ClassVar[frozenset[str]] = frozenset({"p_bs_norm"})

    @classmethod
    def capture(cls, component: cp.Component) -> Dict[str, Any]:
        """Return a deep snapshot of all mutable state attributes on ``component``.

        Args:
            component: The component instance to snapshot.

        Returns:
            Mapping from attribute name to an isolated deep copy of its current value.
        """
        attributes = vars(component)
        shared: Dict[int, Any] = {
            id(value): value
            for value in [*component.inputs, *component.outputs, *attributes.values()]
            if isinstance(value, cls.NON_STATE_TYPES)
        }
        snapshot: Dict[str, Any] = {}
        for name, value in attributes.items():
            if name in cls.IGNORED_ATTRIBUTES or isinstance(value, cls.NON_STATE_TYPES):
                continue
            if isinstance(value, list) and value and all(isinstance(item, cls.NON_STATE_TYPES) for item in value):
                continue
            snapshot[name] = cls._clone(value, shared)
        return snapshot

    @classmethod
    def _clone(cls, value: Any, shared: Dict[int, Any]) -> Any:
        """Clone ``value`` recursively, converting read-only mapping proxies that ``copy.deepcopy`` rejects."""
        if id(value) in shared or isinstance(value, cls.NON_STATE_TYPES):
            result: Any = value
        elif isinstance(value, (dict, types.MappingProxyType)):
            result = {key: cls._clone(item, shared) for key, item in value.items()}
        elif isinstance(value, list):
            result = [cls._clone(item, shared) for item in value]
        elif isinstance(value, tuple):
            cloned_items = tuple(cls._clone(item, shared) for item in value)
            result = type(value)(*cloned_items) if hasattr(value, "_fields") else cloned_items
        else:
            try:
                result = copy.deepcopy(value, dict(shared))
            except TypeError:
                result = (
                    {key: cls._clone(item, shared) for key, item in vars(value).items()}
                    if hasattr(value, "__dict__")
                    else value
                )
        return result

    @classmethod
    def _equal_scalars(cls, first: Any, second: Any) -> Optional[bool]:
        """Return equality for scalars, types, channels, arrays, DataFrames and Enums, or ``None`` for containers."""
        outcome: Optional[bool] = None
        if first is second:
            outcome = True
        elif isinstance(first, type) and isinstance(second, type):
            outcome = (first.__module__, first.__qualname__) == (second.__module__, second.__qualname__)
        elif type(first) is not type(second):
            if isinstance(first, (int, float, np.number)) and isinstance(second, (int, float, np.number)):
                left, right = float(first), float(second)
                outcome = (math.isnan(left) and math.isnan(right)) or left == right
            else:
                outcome = False
        elif isinstance(first, (cp.ComponentInput, cp.ComponentOutput)):
            outcome = (first.component_name, first.field_name) == (second.component_name, second.field_name)
        elif isinstance(first, (ConfigBase, SimulationParameters, PreparedSeriesStore)):
            outcome = True
        elif isinstance(first, float):
            outcome = (math.isnan(first) and math.isnan(second)) or first == second
        elif isinstance(first, np.ndarray):
            outcome = (
                bool(np.array_equal(first, second, equal_nan=True))
                if first.dtype.kind in ("f", "c")
                else bool(np.array_equal(first, second))
            )
        elif isinstance(first, (pd.DataFrame, pd.Series, pd.Index)):
            outcome = bool(first.equals(second))
        elif isinstance(first, (enum.Enum, set)):
            outcome = bool(first == second)
        return outcome

    @classmethod
    def equal(cls, first: Any, second: Any, seen: Optional[Set[Tuple[int, int]]] = None) -> bool:
        """Return whether ``first`` and ``second`` have equal values recursively, treating NaN as equal to NaN.

        Args:
            first: Value from one execution path.
            second: Value from the reference execution path.
            seen: Cycle-guard set of visited ``(id(first), id(second))`` pairs.

        Returns:
            True when the two values match structurally and numerically.
        """
        scalar_outcome = cls._equal_scalars(first, second)
        if scalar_outcome is not None:
            result = scalar_outcome
        elif isinstance(first, dict):
            result = first.keys() == second.keys() and all(cls.equal(first[k], second[k], seen) for k in first)
        elif isinstance(first, (list, tuple)):
            result = len(first) == len(second) and all(
                cls.equal(left, right, seen) for left, right in zip(first, second, strict=True)
            )
        elif dataclasses.is_dataclass(first):
            result = all(
                cls.equal(getattr(first, field.name), getattr(second, field.name), seen)
                for field in dataclasses.fields(first)
            )
        elif hasattr(first, "__dict__"):
            active_seen = set() if seen is None else seen
            pair = (id(first), id(second))
            if pair in active_seen:
                result = True
            else:
                active_seen.add(pair)
                first_attributes, second_attributes = (
                    {name: value for name, value in vars(item).items() if name not in cls.SCRATCH_ATTRIBUTES} for item in (first, second)
                )
                result = cls.equal(first_attributes, second_attributes, active_seen)
        else:
            result = bool(first == second)
        return result

    @classmethod
    def diffs(cls, actual: Mapping[str, Any], expected: Mapping[str, Any]) -> List[str]:
        """Return human-readable mismatch descriptions for every differing key between two mappings."""
        mismatches: List[str] = []
        for key in sorted(actual.keys() | expected.keys()):
            if not cls.equal(actual.get(key), expected.get(key)):
                mismatches.append(f"{key}: {actual.get(key)!r} != {expected.get(key)!r}"[:160])
        return mismatches


class IterationSafetyChecks:
    """Runs the iteration-safety and forced-pass protocols on any factory of fresh :class:`IsolatedComponent`s."""

    #: Number of dirty passes executed before ``i_restore_state`` in each iteration-safety check.
    DIRTY_PASSES: ClassVar[int] = 3
    #: L2 EMS outputs that intentionally hold the last unforced raise decision under ``force_convergence=True``.
    EMS_HELD_OUTPUT_NAMES: ClassVar[frozenset[str]] = frozenset(
        {
            L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin,
            L2GenericEnergyManagementSystem.DomesticHotWaterStorageTemperatureModifier,
            L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier,
            L2GenericEnergyManagementSystem.HeatPumpElectricalPowerTargetInWatt,
            L2GenericEnergyManagementSystem.SurplusControlIsOff,
        }
    )
    #: Stateless pass-through controllers whose docstrings explicitly state they follow current-pass inputs even
    #: when ``force_convergence=True`` because they hold no discrete state or hysteresis edge.
    PASS_THROUGH_CONTROLLERS: ClassVar[frozenset[str]] = frozenset(
        {
            "BatteryController",
            "CHPController",
            "L1Controller",
            "RoomThermostat",
        }
    )
    #: Start of the names of the outputs that an :class:`ExplicitStateController` may move in a forced pass: above the
    #: part-load threshold they follow the inputs of the forced pass (``publish_forced``). All others hold.
    FORCED_RATIO_PREFIX: ClassVar[str] = "RequestedPartLoadRatio"

    @classmethod
    def check_iteration_safety(
        cls,
        make_instance: Callable[[], IsolatedComponent],
        *,
        test_timesteps: Sequence[int],
        seed: int,
    ) -> List[str]:
        """Verify restore, simulator-order iteration, repeated-pass and forced-repeat properties across ``test_timesteps``.

        Args:
            make_instance: Factory returning a fresh, prepared :class:`IsolatedComponent`.
            test_timesteps: Timesteps at which the properties are checked (in ascending order).
            seed: Deterministic RNG seed for input sampling.

        Returns:
            List of failure descriptions; empty when every property holds.
        """
        rng = random.Random(seed)
        dirty_a, ref_a = make_instance(), make_instance()
        sim_a, ref_b = make_instance(), make_instance()
        failures: List[str] = []

        for timestep in test_timesteps:
            noises = [InputSampler.sample_vector(dirty_a.component, dirty_a.groups, rng) for _ in range(cls.DIRTY_PASSES)]
            vec_x = InputSampler.sample_vector(dirty_a.component, dirty_a.groups, rng)

            # 1. save; sim(N1); sim(N2); sim(N3); restore; sim(X); save  vs  save; sim(X); save
            dirty_a.component.i_save_state()
            for noise in noises:
                dirty_a.simulate(noise, timestep, force_convergence=False)
            dirty_a.component.i_restore_state()
            out_dirty = dirty_a.simulate(vec_x, timestep, force_convergence=False)
            dirty_a.component.i_save_state()

            ref_a.component.i_save_state()
            out_ref_a = ref_a.simulate(vec_x, timestep, force_convergence=False)
            ref_a.component.i_save_state()

            out_diff = StateSnapshot.diffs(out_dirty, out_ref_a)
            state_diff = StateSnapshot.diffs(
                StateSnapshot.capture(dirty_a.component), StateSnapshot.capture(ref_a.component)
            )
            if out_diff:
                failures.append(f"t={timestep} dirty-restore outputs differ (seed={seed}): {out_diff[:3]}")
            if state_diff:
                failures.append(f"t={timestep} dirty-restore saved state differs (seed={seed}): {state_diff[:3]}")

            # 2. Simulator pass order (restore before each pass) + repeated pass
            sim_a.component.i_save_state()
            for noise in noises:
                sim_a.component.i_restore_state()
                sim_a.simulate(noise, timestep, force_convergence=False)
            sim_a.component.i_restore_state()
            out_sim_1 = sim_a.simulate(vec_x, timestep, force_convergence=False)
            sim_a.component.i_restore_state()
            out_sim_2 = sim_a.simulate(vec_x, timestep, force_convergence=False)
            sim_a.component.i_save_state()

            ref_b.component.i_save_state()
            ref_b.component.i_restore_state()
            out_ref_b = ref_b.simulate(vec_x, timestep, force_convergence=False)
            ref_b.component.i_save_state()

            sim_out_diff = StateSnapshot.diffs(out_sim_1, out_ref_b)
            sim_state_diff = StateSnapshot.diffs(
                StateSnapshot.capture(sim_a.component), StateSnapshot.capture(ref_b.component)
            )
            repeat_diff = StateSnapshot.diffs(out_sim_1, out_sim_2)
            if sim_out_diff:
                failures.append(f"t={timestep} sim-order outputs differ (seed={seed}): {sim_out_diff[:3]}")
            if sim_state_diff:
                failures.append(f"t={timestep} sim-order saved state differs (seed={seed}): {sim_state_diff[:3]}")
            if repeat_diff:
                failures.append(f"t={timestep} repeated pass outputs differ (seed={seed}): {repeat_diff[:3]}")

            if failures:
                return failures

        # 3. Forced pass repeatability on fresh instances after warmup
        forced_a, forced_b = make_instance(), make_instance()
        for warm_t in range(min(3, test_timesteps[-1] + 1)):
            warm_vec = InputSampler.sample_vector(forced_a.component, forced_a.groups, rng)
            for instance in (forced_a, forced_b):
                instance.component.i_save_state()
                instance.component.i_restore_state()
                instance.simulate(warm_vec, warm_t, force_convergence=False)
        check_t = test_timesteps[-1]
        vec_f = InputSampler.sample_vector(forced_a.component, forced_a.groups, rng)
        for instance in (forced_a, forced_b):
            instance.component.i_save_state()
            instance.component.i_restore_state()
            instance.simulate(vec_f, check_t, force_convergence=False)
            instance.component.i_restore_state()
        out_f1 = forced_a.simulate(vec_f, check_t, force_convergence=True)
        forced_a.component.i_restore_state()
        out_f2 = forced_a.simulate(vec_f, check_t, force_convergence=True)
        out_fb = forced_b.simulate(vec_f, check_t, force_convergence=True)
        if StateSnapshot.diffs(out_f1, out_f2):
            failures.append(
                f"t={check_t} consecutive forced passes differ (seed={seed}): {StateSnapshot.diffs(out_f1, out_f2)[:3]}"
            )
        if StateSnapshot.diffs(out_f1, out_fb):
            failures.append(
                f"t={check_t} forced pass not reproducible across runs (seed={seed}): {StateSnapshot.diffs(out_f1, out_fb)[:3]}"
            )
        return failures

    @classmethod
    def check_forced_pass(
        cls,
        make_instance: Callable[[], IsolatedComponent],
        *,
        warmup_steps: int = 3,
        trials: int = 3,
        seed: int,
    ) -> List[str]:
        """Verify forced-pass semantics with same inputs ``X`` and with different inputs ``Y`` over ``trials`` steps.

        Args:
            make_instance: Factory returning a fresh, prepared :class:`IsolatedComponent`.
            warmup_steps: Number of warmup steps before the first forced-pass trial.
            trials: Number of consecutive forced-pass checks so both on/off and heating/cooling branches are hit.
            seed: Deterministic RNG seed for input sampling.

        Returns:
            List of failure descriptions; empty when the forced-pass contract holds.
        """
        rng = random.Random(seed)
        same_a, same_ref = make_instance(), make_instance()
        component_class = type(same_a.component)
        kind = cp.ComponentKinds.of(component_class)
        is_controller = kind in (cp.L1ControllerComponent, cp.L2ControllerComponent)
        is_pass_through = component_class.__name__ in cls.PASS_THROUGH_CONTROLLERS
        is_explicit_controller = isinstance(same_a.component, ExplicitStateController)
        has_inputs = bool(same_a.groups)

        # Input-less data sources have vec_x == vec_y == []; one trial on two clones verifies forced(X) == unforced(X).
        effective_trials = trials if has_inputs else 1
        diff_a, diff_ref_x, diff_ref_y = (
            (make_instance(), make_instance(), make_instance()) if has_inputs else (same_a, same_ref, same_ref)
        )
        initial_instances = (same_a, same_ref, diff_a, diff_ref_x, diff_ref_y) if has_inputs else (same_a, same_ref)

        for warm_t in range(warmup_steps):
            warm_vec = InputSampler.sample_vector(same_a.component, same_a.groups, rng)
            for instance in initial_instances:
                instance.component.i_save_state()
                instance.component.i_restore_state()
                instance.simulate(warm_vec, warm_t, force_convergence=False)

        failures: List[str] = []
        for trial in range(effective_trials):
            timestep = warmup_steps + trial
            vec_x = InputSampler.sample_vector(same_a.component, same_a.groups, rng)
            vec_y = InputSampler.sample_vector(same_a.component, same_a.groups, rng)

            failures.extend(
                cls._check_forced_same_inputs(
                    same_a, same_ref, vec_x, timestep=timestep, seed=seed, is_explicit_controller=is_explicit_controller
                )
            )
            if not has_inputs:
                return failures

            failures.extend(
                cls._check_forced_different_inputs(
                    diff_a,
                    diff_ref_x,
                    diff_ref_y,
                    vec_x,
                    vec_y,
                    timestep=timestep,
                    seed=seed,
                    is_controller=is_controller,
                    is_pass_through=is_pass_through,
                    is_explicit_controller=is_explicit_controller,
                )
            )
            if failures:
                return failures
            if trial + 1 < effective_trials:
                diff_a, diff_ref_x, diff_ref_y = make_instance(), make_instance(), make_instance()
                for resync_t in range(warmup_steps + trial + 1):
                    sync_vec = InputSampler.sample_vector(diff_a.component, diff_a.groups, rng)
                    for instance in (diff_a, diff_ref_x, diff_ref_y):
                        instance.component.i_save_state()
                        instance.component.i_restore_state()
                        instance.simulate(sync_vec, resync_t, force_convergence=False)
        return failures

    @classmethod
    def _check_forced_same_inputs(
        cls,
        forced_inst: IsolatedComponent,
        ref_inst: IsolatedComponent,
        vec_x: Sequence[float],
        *,
        timestep: int,
        seed: int,
        is_explicit_controller: bool,
    ) -> List[str]:
        """Compare ``save; sim(X); restore; sim(X, forced); save`` against ``save; sim(X); save``."""
        forced_inst.component.i_save_state()
        forced_inst.component.i_restore_state()
        forced_inst.simulate(vec_x, timestep, force_convergence=False)
        forced_inst.component.i_restore_state()
        out_forced_x = forced_inst.simulate(vec_x, timestep, force_convergence=True)
        forced_inst.component.i_save_state()

        ref_inst.component.i_save_state()
        ref_inst.component.i_restore_state()
        out_unforced_x = ref_inst.simulate(vec_x, timestep, force_convergence=False)
        ref_inst.component.i_save_state()

        expected_same_x = (
            cls._expected_forced_outputs(ref_inst, vec_x, out_unforced_x) if is_explicit_controller else out_unforced_x
        )
        failures: List[str] = []
        same_out_diff = StateSnapshot.diffs(out_forced_x, expected_same_x)
        same_state_diff = StateSnapshot.diffs(
            StateSnapshot.capture(forced_inst.component), StateSnapshot.capture(ref_inst.component)
        )
        if same_out_diff:
            failures.append(f"t={timestep} forced(X) outputs differ (seed={seed}): {same_out_diff[:3]}")
        if same_state_diff:
            failures.append(f"t={timestep} forced(X) saved state differs (seed={seed}): {same_state_diff[:3]}")
        return failures

    @classmethod
    def _check_forced_different_inputs(
        cls,
        forced_inst: IsolatedComponent,
        ref_x: IsolatedComponent,
        ref_y: IsolatedComponent,
        vec_x: Sequence[float],
        vec_y: Sequence[float],
        *,
        timestep: int,
        seed: int,
        is_controller: bool,
        is_pass_through: bool,
        is_explicit_controller: bool,
    ) -> List[str]:
        """Compare ``save; sim(X); restore; sim(Y, forced); save`` against the kind's expected outputs and state."""
        forced_inst.component.i_save_state()
        forced_inst.component.i_restore_state()
        forced_inst.simulate(vec_x, timestep, force_convergence=False)
        forced_inst.component.i_restore_state()
        out_forced_y = forced_inst.simulate(vec_y, timestep, force_convergence=True)
        forced_inst.component.i_save_state()

        ref_x.component.i_save_state()
        ref_x.component.i_restore_state()
        out_ref_x = ref_x.simulate(vec_x, timestep, force_convergence=False)
        ref_x.component.i_save_state()

        ref_y.component.i_save_state()
        ref_y.component.i_restore_state()
        out_ref_y = ref_y.simulate(vec_y, timestep, force_convergence=False)
        ref_y.component.i_save_state()

        if isinstance(forced_inst.component, L2GenericEnergyManagementSystem):
            expected_y = {
                name: (out_ref_x[name] if name in cls.EMS_HELD_OUTPUT_NAMES else out_ref_y[name])
                for name in out_ref_x
            }
            expected_state = StateSnapshot.capture(ref_x.component)
        elif is_controller and is_pass_through:
            expected_y = out_ref_y
            expected_state = StateSnapshot.capture(ref_y.component)
        elif is_controller:
            expected_y = cls._expected_forced_outputs(ref_x, vec_y, out_ref_x) if is_explicit_controller else out_ref_x
            expected_state = StateSnapshot.capture(ref_x.component)
        else:
            expected_y = out_ref_y
            expected_state = StateSnapshot.capture(ref_y.component)

        failures: List[str] = []
        diff_out = StateSnapshot.diffs(out_forced_y, expected_y)
        diff_state = StateSnapshot.diffs(StateSnapshot.capture(forced_inst.component), expected_state)
        if diff_out:
            failures.append(f"t={timestep} forced(Y) outputs differ (seed={seed}): {diff_out[:3]}")
        if diff_state:
            failures.append(f"t={timestep} forced(Y) saved state differs (seed={seed}): {diff_state[:3]}")
        return failures

    @classmethod
    def _expected_forced_outputs(
        cls, reference: IsolatedComponent, forced_inputs: Sequence[float], held_outputs: Mapping[str, float]
    ) -> Dict[str, float]:
        """Return the held outputs, with the requested part-load ratios as ``publish_forced`` writes them.

        Only the ratios (:attr:`FORCED_RATIO_PREFIX`) are taken from the controller's own code. If all outputs were, a
        controller that publishes a wrong command in a forced pass would be compared with itself.

        Args:
            reference: The instance whose last unforced pass decided the held outputs.
            forced_inputs: The inputs of the forced pass.
            held_outputs: The outputs of that unforced pass.

        Returns:
            The expected outputs of the forced pass by field name.
        """
        controller = reference.component
        assert isinstance(controller, ExplicitStateController)
        stsv_copy = reference.stsv.clone()
        for (_, fake), value in zip(reference.groups, forced_inputs, strict=True):
            stsv_copy.set_output_value(fake, value)
        for output in controller.outputs:
            stsv_copy.values[output.global_index] = math.nan
        controller.publish_forced(stsv=stsv_copy, state=controller.state_of_last_free_pass)
        return {
            output.field_name: (
                float(stsv_copy.values[output.global_index])
                if output.field_name.startswith(cls.FORCED_RATIO_PREFIX)
                else held_outputs[output.field_name]
            )
            for output in controller.outputs
        }

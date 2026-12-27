"""Generic iteration-safety and forced-pass checks for every component class of the recorded twins.

Every component class reachable from ``energy_systems/*.energy_system.yaml`` is constructed with its real
sized configuration at 60 s and at 900 s (below and above the part-load threshold) and checked in isolation:

* **Iteration safety**: ``save; dirty passes...; restore; simulate(X); save`` matches a fresh ``save; simulate(X); save``
  in every output value (NaN == NaN) and in every mutable instance attribute, both without and with intermediate
  restores, and repeated unforced and forced passes repeat identically.
* **Forced-pass contract**: a forced pass after an unforced pass with inputs ``X`` reproduces ``X``'s outputs and
  saved state; with other inputs ``Y``, stateful controllers hold ``X``'s decision and saved state while physics,
  meters, data sources and stateless pass-through controllers calculate ``Y``.

Failing classes sit on strict ``xfail`` lists keyed to P2 beads under ``hisim-component-physics-4g9`` so the lists
may only shrink. Unit tests at the end verify the rig itself on broken and clean test doubles and on both rules
of the expected-failure ratchet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, List, Mapping, NamedTuple

import pytest
from dataclasses_json import dataclass_json

from hisim import component as cp, loadtypes as lt
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.iteration_safety_checks import ExpectedFailureRatchet, IterationSafetyChecks
from tests.iteration_safety_rig import IsolatedComponent, TwinComponentCatalog, TwinComponentSpec, TwinRigFactory

pytestmark = pytest.mark.base

#: Step lengths exercised for every component class: 60 s reference and 900 s coarse step (above part-load threshold).
STEP_LENGTHS_IN_SECONDS = (60, 900)

#: Classes that currently fail the core iteration-safety check (class name -> P2 bug bead under 4g9). May only shrink.
#: PiThermostatValve controllers (AirConditionerController, ElectricHeatingController, HeatDistributionController) share
#: the documented intra-step secant search via ExplicitStateController.state_of_last_free_pass (4g9.144 / 4g9.146).
EXPECTED_ITERATION_FAILURES: Mapping[str, str] = {
    "AirConditionerController": "hisim-component-physics-4g9.144",
    "ElectricHeatingController": "hisim-component-physics-4g9.146",
    "GenericHeatPumpController": "hisim-component-physics-4g9.145",
    "HeatDistributionController": "hisim-component-physics-4g9.146",
    "StratifiedDHWStorage": "hisim-component-physics-4g9.147",
}

#: Classes that currently fail the forced-pass check (class name -> P2 bug bead under 4g9). May only shrink.
EXPECTED_FORCED_PASS_FAILURES: Mapping[str, str] = {
    "SolarThermalSystemController": "hisim-component-physics-4g9.148",
}

#: Classes that cannot be driven alone in this rig, each with its reason. Currently empty: all 45 twin classes run.
EXEMPT_CLASSES: Mapping[str, str] = {}

DISCOVERED_SPECS = TwinComponentCatalog.discover()
DRIVEN_SPECS = tuple(spec for spec in DISCOVERED_SPECS if spec.component_class.__name__ not in EXEMPT_CLASSES)


def _seed_for(class_name: str, seconds_per_timestep: int) -> int:
    """Return a deterministic RNG seed derived from the component class name and step length."""
    return 2026 + seconds_per_timestep + sum((index + 1) * ord(char) for index, char in enumerate(class_name))


def _test_timesteps_for(seconds_per_timestep: int) -> List[int]:
    """Return six representative night, morning, car-driving (10:00) and midday (12:00) timesteps at ``seconds_per_timestep``."""
    return [
        0,
        1,
        2,
        3,
        (10 * 3600) // seconds_per_timestep,
        (12 * 3600) // seconds_per_timestep,
    ]


def _iteration_params() -> List[Any]:
    """Build pytest parameters for the iteration-safety sweep, applying strict xfail to known failing classes."""
    params = []
    for seconds in STEP_LENGTHS_IN_SECONDS:
        for spec in DRIVEN_SPECS:
            name = spec.component_class.__name__
            marks = []
            if name in EXPECTED_ITERATION_FAILURES:
                bead = EXPECTED_ITERATION_FAILURES[name]
                marks.append(pytest.mark.xfail(strict=True, reason=f"Tracked in {bead}; remove once fixed."))
            params.append(pytest.param(spec, seconds, id=f"{name}-{seconds}s", marks=marks))
    return params


def _forced_pass_params() -> List[Any]:
    """Build pytest parameters for the forced-pass sweep, applying strict xfail to known failing classes."""
    params = []
    for seconds in STEP_LENGTHS_IN_SECONDS:
        for spec in DRIVEN_SPECS:
            name = spec.component_class.__name__
            marks = []
            if name in EXPECTED_FORCED_PASS_FAILURES:
                bead = EXPECTED_FORCED_PASS_FAILURES[name]
                marks.append(pytest.mark.xfail(strict=True, reason=f"Tracked in {bead}; remove once fixed."))
            params.append(pytest.param(spec, seconds, id=f"{name}-{seconds}s", marks=marks))
    return params


@pytest.fixture(name="rig_factory", scope="module")
def fixture_rig_factory(tmp_path_factory: pytest.TempPathFactory) -> TwinRigFactory:
    """Module-scoped cache of configured recorded twins so each covering twin is sized once per step length."""
    return TwinRigFactory(tmp_path_factory.mktemp("iteration_safety"))


def test_discovery_covers_recorded_twins_and_lists_have_no_stale_entries() -> None:
    """Catches an empty discovery or stale class names in the expected-failure or exemption mappings."""
    discovered_names = {spec.component_class.__name__ for spec in DISCOVERED_SPECS}
    assert len(discovered_names) >= 40, f"Expected all recorded twin classes, found only {len(discovered_names)}"
    for label, mapping in (
        ("EXPECTED_ITERATION_FAILURES", EXPECTED_ITERATION_FAILURES),
        ("EXPECTED_FORCED_PASS_FAILURES", EXPECTED_FORCED_PASS_FAILURES),
        ("EXEMPT_CLASSES", EXEMPT_CLASSES),
    ):
        stale = sorted(set(mapping) - discovered_names)
        assert not stale, f"{label} contains unknown or removed classes: {stale}"
        for class_name, value in mapping.items():
            assert value.strip(), f"{label}[{class_name!r}] must name a bead id or reason"


@pytest.mark.parametrize(("spec", "seconds_per_timestep"), _iteration_params())
def test_component_is_iteration_safe(
    rig_factory: TwinRigFactory, spec: TwinComponentSpec, seconds_per_timestep: int
) -> None:
    """Catches any component whose i_restore_state leaks pass state or whose repeated/forced passes do not repeat."""
    class_name = spec.component_class.__name__
    failures = IterationSafetyChecks.check_iteration_safety(
        lambda: rig_factory.make_isolated(spec, seconds_per_timestep),
        test_timesteps=_test_timesteps_for(seconds_per_timestep),
        seed=_seed_for(class_name, seconds_per_timestep),
    )
    assert not failures, f"{class_name} ({seconds_per_timestep}s) failed iteration safety:\n" + "\n".join(failures)


@pytest.mark.parametrize(("spec", "seconds_per_timestep"), _forced_pass_params())
def test_forced_pass_holds_controller_decision_and_steps_physics(
    rig_factory: TwinRigFactory, spec: TwinComponentSpec, seconds_per_timestep: int
) -> None:
    """Catches a controller that re-decides on force_convergence or a physics device that drops state when forced."""
    class_name = spec.component_class.__name__
    failures = IterationSafetyChecks.check_forced_pass(
        lambda: rig_factory.make_isolated(spec, seconds_per_timestep),
        warmup_steps=3,
        seed=_seed_for(class_name, seconds_per_timestep) + 1000,
    )
    assert not failures, f"{class_name} ({seconds_per_timestep}s) failed forced-pass contract:\n" + "\n".join(failures)


# ---------------------------------------------------------------------------
# Tests of the test: broken and clean test doubles + expected-failure ratchet
# ---------------------------------------------------------------------------


@dataclass_json
@dataclass
class _ProbeConfig(ConfigBase):
    """Minimal configuration for the iteration-safety test doubles."""

    MAIN_CLASS = "tests.test_component_iteration_safety._CleanCounterPhysics"

    component_id: ComponentID


class _BaseProbePhysics(cp.PhysicsComponent):
    """Shared wiring scaffold for one-input, one-output physics test doubles."""

    MODELS_NO_DEVICE: ClassVar[bool] = True
    InputSignal: ClassVar[str] = "InputSignal"
    OutputValue: ClassVar[str] = "OutputValue"

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _ProbeConfig) -> None:
        """Declare one power input and one power output."""
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.in_channel = self.add_input(self.component_name, self.InputSignal, lt.LoadTypes.ELECTRICITY, lt.Units.WATT, True)
        self.out_channel = self.add_output(
            self.component_name, self.OutputValue, lt.LoadTypes.ELECTRICITY, lt.Units.WATT, output_description="Probe output."
        )
        self.saved_total: float = 0.0
        self.current_total: float = 0.0

    def i_prepare_simulation(self) -> None:
        """Prepare nothing."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Check nothing."""

    def write_to_report(self) -> List[str]:
        """Return no report lines."""
        return []


class _CleanCounterPhysics(_BaseProbePhysics):
    """Test double that restores state cleanly and computes on forced passes as on unforced passes."""

    def i_save_state(self) -> None:
        """Commit the current total as the start-of-step total."""
        self.saved_total = self.current_total

    def i_restore_state(self) -> None:
        """Restore the start-of-step total before each pass."""
        self.current_total = self.saved_total

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Add this pass's input to the restored start-of-step total."""
        del timestep, force_convergence
        self.current_total = self.saved_total + stsv.get_input_value(self.in_channel)
        stsv.set_output_value(self.out_channel, self.current_total)


class _MutatingCounterPhysics(_CleanCounterPhysics):
    """Broken test double that advances an un-restored pass counter inside ``i_simulate``."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _ProbeConfig) -> None:
        """Initialize an un-restored counter alongside the saved total."""
        super().__init__(my_simulation_parameters, config)
        self.leaked_pass_counter: int = 0

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Increment the un-restored counter on every pass and mix it into the output."""
        self.leaked_pass_counter += 1
        super().i_simulate(timestep, stsv, force_convergence)
        stsv.set_output_value(self.out_channel, self.current_total + float(self.leaked_pass_counter))


class _CorruptingSavedStatePhysics(_CleanCounterPhysics):
    """Broken test double that mutates its saved state inside ``i_simulate``."""

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Overwrite ``saved_total`` during ``i_simulate`` so ``i_restore_state`` cannot roll back."""
        del timestep, force_convergence
        self.saved_total += stsv.get_input_value(self.in_channel)
        self.current_total = self.saved_total
        stsv.set_output_value(self.out_channel, self.current_total)


class _EarlyReturnForcedPhysics(_CleanCounterPhysics):
    """Broken physics test double that returns early on ``force_convergence=True``, losing the step's state."""

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Skip calculation on forced passes, leaving ``current_total`` at the restored start-of-step value."""
        if force_convergence:
            return
        super().i_simulate(timestep, stsv, force_convergence)


class _ProbeControllerState(NamedTuple):
    """Immutable state of the clean explicit-state controller test double."""

    command: float


class _CleanExplicitController(ExplicitStateController[_ProbeControllerState], cp.L1ControllerComponent):
    """Clean controller test double using :class:`ExplicitStateController`."""

    MODELS_NO_DEVICE: ClassVar[bool] = True
    Sensor: ClassVar[str] = "Sensor"
    Command: ClassVar[str] = "Command"

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _ProbeConfig) -> None:
        """Declare one temperature input and one binary command output."""
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.sensor_channel = self.add_input(self.component_name, self.Sensor, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True)
        self.command_channel = self.add_output(
            self.component_name, self.Command, lt.LoadTypes.ANY, lt.Units.BINARY, output_description="Command."
        )

    def initial_state(self) -> _ProbeControllerState:
        """Start switched off."""
        return _ProbeControllerState(command=0.0)

    def decide(self, *, timestep: int, stsv: cp.SingleTimeStepValues, state: _ProbeControllerState) -> _ProbeControllerState:
        """Switch on below 45 degC, off above 50 degC, else hold previous command."""
        del timestep
        temperature = stsv.get_input_value(self.sensor_channel)
        if temperature < 45.0:
            return _ProbeControllerState(command=1.0)
        if temperature > 50.0:
            return _ProbeControllerState(command=0.0)
        return state

    def publish(self, *, stsv: cp.SingleTimeStepValues, state: _ProbeControllerState) -> None:
        """Publish the decided command."""
        stsv.set_output_value(self.command_channel, state.command)

    def i_prepare_simulation(self) -> None:
        """Prepare nothing."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Check nothing."""

    def write_to_report(self) -> List[str]:
        """Return no report lines."""
        return []


class _RedecidingForcedController(cp.L1ControllerComponent):
    """Broken stateful controller test double that re-decides on ``force_convergence=True`` instead of holding ``X``."""

    MODELS_NO_DEVICE: ClassVar[bool] = True
    Sensor: ClassVar[str] = "Sensor"
    Command: ClassVar[str] = "Command"

    def __init__(self, my_simulation_parameters: SimulationParameters, config: _ProbeConfig) -> None:
        """Declare one temperature input and one command output."""
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.sensor_channel = self.add_input(self.component_name, self.Sensor, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, True)
        self.command_channel = self.add_output(
            self.component_name, self.Command, lt.LoadTypes.ANY, lt.Units.BINARY, output_description="Command."
        )
        self.state: float = 0.0
        self.previous_state: float = 0.0

    def i_save_state(self) -> None:
        """Save current state."""
        self.previous_state = self.state

    def i_restore_state(self) -> None:
        """Restore saved state."""
        self.state = self.previous_state

    def i_prepare_simulation(self) -> None:
        """Prepare nothing."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Check nothing."""

    def write_to_report(self) -> List[str]:
        """Return no report lines."""
        return []

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Ignore ``force_convergence`` and compute a fresh output directly from the current pass's sensor."""
        del timestep, force_convergence
        self.state = stsv.get_input_value(self.sensor_channel)
        stsv.set_output_value(self.command_channel, self.state)


def _wire_probe(component: cp.Component) -> IsolatedComponent:
    """Attach a dummy source output to every input of a test-double component and return it isolated."""
    for channel in component.inputs:
        channel.source_output = cp.ComponentOutput(
            "FakeSource",
            channel.field_name,
            channel.loadtype,
            channel.unit,
            component_id=ComponentID(name="FakeSource"),
        )
    fft.add_global_index_of_components([component])
    return IsolatedComponent(component)


def _make_probe_factory(probe_class: type) -> Any:
    """Return a zero-arg factory constructing fresh isolated instances of ``probe_class``."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    config = _ProbeConfig(component_id=ComponentID(name="Probe"))
    return lambda: _wire_probe(probe_class(parameters, config))


def test_clean_test_doubles_pass_iteration_safety_and_forced_pass_checks() -> None:
    """Catches false positives in the rig: clean physics and controller test doubles must pass every check."""
    for probe_class in (_CleanCounterPhysics, _CleanExplicitController):
        factory = _make_probe_factory(probe_class)
        assert not IterationSafetyChecks.check_iteration_safety(factory, test_timesteps=[0, 3], seed=7)
        assert not IterationSafetyChecks.check_forced_pass(factory, warmup_steps=2, seed=11)


def test_broken_test_doubles_fail_iteration_safety_check() -> None:
    """Catches a rig that misses state advanced or saved inside i_simulate instead of i_save_state."""
    for broken_class in (_MutatingCounterPhysics, _CorruptingSavedStatePhysics):
        failures = IterationSafetyChecks.check_iteration_safety(
            _make_probe_factory(broken_class), test_timesteps=[0, 3], seed=7
        )
        assert failures, f"{broken_class.__name__} mutated state in i_simulate and must fail"


def test_broken_forced_pass_test_doubles_fail_forced_pass_check() -> None:
    """Catches a rig that misses a physics early-return or a controller re-deciding during force_convergence."""
    for broken_class in (_EarlyReturnForcedPhysics, _RedecidingForcedController):
        failures = IterationSafetyChecks.check_forced_pass(
            _make_probe_factory(broken_class), warmup_steps=2, seed=11
        )
        assert failures, f"{broken_class.__name__} broke the forced-pass contract and must fail"


def test_expected_failure_ratchet_enforces_both_directions() -> None:
    """Catches a ratchet that tolerates a newly failing class or keeps a fixed class on the allowlist."""
    allowlist = {"KnownBuggy": "hisim-component-physics-4g9.999"}

    ExpectedFailureRatchet.verify("KnownBuggy", ["t=0 output mismatch"], allowlist)
    ExpectedFailureRatchet.verify("CleanComponent", [], allowlist)

    with pytest.raises(AssertionError, match="remove it from the list"):
        ExpectedFailureRatchet.verify("KnownBuggy", [], allowlist)

    with pytest.raises(AssertionError, match="failed iteration safety"):
        ExpectedFailureRatchet.verify("NewRegression", ["t=3 state mismatch"], allowlist)

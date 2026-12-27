"""Unit, state-machine, regression, and iteration-safety tests for ``FuelCellController``.

Covers:
* Resolution-independent ``PowerNotProvided`` energy accounting via both pure ``evaluate_demand``
  and the full ``i_simulate`` path.
* Complete 8-state ``FuelCellMachineState`` transition table, exact timer boundaries, edge-coverage
  check, ``command_for_state`` output mapping, and fail-fast input/config validation.
* Exact regression tests for the live transition bugs (missing ``elif``, ``'StartingfromOFF'`` typo,
  bypass from ``SWITCHING_OFF`` / ``SWITCHING_STANDBY`` straight to ``ON``, and stale start-up timers).
* Deterministic 5,000-step random-sweep invariant verification.
* Save/restore iteration safety across every one of the 8 states, active countdown timers, and
  ``force_convergence``.
"""

from __future__ import annotations

import random
from typing import ClassVar, NamedTuple, Set, Tuple, Type, Union

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components import controller_l1_fuel_cell as fc
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base

StateKind = Union[fc.FuelCellPhase, Type[fc.StartingFromOff], Type[fc.StartingFromStandby]]


def _state_kind(state: fc.FuelCellMachineState) -> StateKind:
    """Return the discrete kind of a machine state, collapsing timed variants to their class."""
    if isinstance(state, fc.FuelCellPhase):
        return state
    return type(state)


class _ControllerSetup(NamedTuple):
    """A wired-up fuel cell controller plus its stsv buffer."""

    controller: fc.FuelCellController
    stsv: cp.SingleTimeStepValues
    demand: cp.ComponentOutput


class _StepOutputs(NamedTuple):
    """Published outputs read from ``stsv`` after one controller step."""

    mode: float
    power_target_in_kilowatt: float
    off_count: float
    standby_count: float
    power_not_provided_in_kwh: float


def build_controller(
    seconds_per_timestep: int = 3600,
    config: fc.FuelCellControllerConfig | None = None,
) -> _ControllerSetup:
    """Build and wire a ``FuelCellController`` with a fake demand input.

    Constructs a controller from ``config`` (or ``preset_pem``: min 10 kW, max 110 kW,
    standby 10 kW) for the requested timestep resolution, connects a fake
    ``ComponentOutput`` source to its ``DemandProfile`` input channel,
    allocates a ``SingleTimeStepValues`` buffer, and assigns global indices.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)
    if config is None:
        config = fc.FuelCellControllerConfig.preset_pem("DefaultFuelCellController")
    controller = fc.FuelCellController(my_simulation_parameters=my_simulation_parameters, config=config)

    demand = cp.ComponentOutput(
        "FakeDemand", "Demand", lt.LoadTypes.ELECTRICITY, lt.Units.KILOWATT, component_id=ComponentID("FakeDemand")
    )
    controller.demand_profile.source_output = demand

    components = [demand, controller]
    number_of_outputs = fft.get_number_of_outputs(components)
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)
    fft.add_global_index_of_components(components)

    return _ControllerSetup(controller=controller, stsv=stsv, demand=demand)


def _step_controller(
    setup: _ControllerSetup,
    demand_in_kilowatt: float,
    timestep: int,
    *,
    force_convergence: bool = False,
) -> _StepOutputs:
    """Commit the previous step, restore, run one pass, and return published outputs."""
    setup.controller.i_save_state()
    setup.controller.i_restore_state()
    setup.stsv.values[setup.demand.global_index] = demand_in_kilowatt
    setup.controller.i_simulate(timestep, setup.stsv, force_convergence)
    return _read_outputs(setup)


def _read_outputs(setup: _ControllerSetup) -> _StepOutputs:
    """Read all published controller outputs from ``stsv``."""
    return _StepOutputs(
        mode=setup.stsv.values[setup.controller.current_mode_fuel_cell.global_index],
        power_target_in_kilowatt=setup.stsv.values[setup.controller.power_target.global_index],
        off_count=setup.stsv.values[setup.controller.total_off_count.global_index],
        standby_count=setup.stsv.values[setup.controller.standby.global_index],
        power_not_provided_in_kwh=setup.stsv.values[setup.controller.power_not_provided.global_index],
    )


def _config_with_standby_band(
    *,
    cold_start_time_in_seconds: float = 1800.0,
    warm_start_time_in_seconds: float = 600.0,
) -> fc.FuelCellControllerConfig:
    """Return a controller config with a [10 kW, 20 kW) standby band and distinct cold/warm times."""
    return fc.FuelCellControllerConfig(
        component_id=ComponentID(name="FuelCellController"),
        nom_output=100.0,
        min_output=20.0,
        max_output=110.0,
        standby_load=10.0,
        warm_start_time=warm_start_time_in_seconds,
        cold_start_time=cold_start_time_in_seconds,
    )


class StateMachineSpec:
    """Declared transition table and edges of ``FuelCellController.next_state``."""

    #: Timestep used in table rows, in s.
    DT_S: ClassVar[float] = 60.0
    #: Cold-start duration to min output used in table rows, in s.
    COLD_S: ClassVar[float] = 180.0
    #: Warm-start duration to min output used in table rows, in s.
    WARM_S: ClassVar[float] = 120.0
    #: Small offset to probe strict vs non-strict timer boundaries, in s.
    EPS_S: ClassVar[float] = 1e-6

    #: All 23 physically valid ``(from_kind, to_kind)`` edges of the 8-state machine.
    DECLARED_EDGES: ClassVar[Set[Tuple[StateKind, StateKind]]] = {
        (fc.FuelCellPhase.OFF, fc.FuelCellPhase.OFF),
        (fc.FuelCellPhase.OFF, fc.StartingFromOff),
        (fc.FuelCellPhase.SWITCHING_OFF, fc.FuelCellPhase.OFF),
        (fc.FuelCellPhase.SWITCHING_OFF, fc.StartingFromOff),
        (fc.StartingFromOff, fc.FuelCellPhase.OFF),
        (fc.StartingFromOff, fc.StartingFromOff),
        (fc.StartingFromOff, fc.FuelCellPhase.STARTING_TO_MIN),
        (fc.FuelCellPhase.STANDBY, fc.FuelCellPhase.OFF),
        (fc.FuelCellPhase.STANDBY, fc.FuelCellPhase.STANDBY),
        (fc.FuelCellPhase.STANDBY, fc.StartingFromStandby),
        (fc.FuelCellPhase.SWITCHING_STANDBY, fc.FuelCellPhase.OFF),
        (fc.FuelCellPhase.SWITCHING_STANDBY, fc.FuelCellPhase.STANDBY),
        (fc.FuelCellPhase.SWITCHING_STANDBY, fc.StartingFromStandby),
        (fc.StartingFromStandby, fc.FuelCellPhase.OFF),
        (fc.StartingFromStandby, fc.FuelCellPhase.STANDBY),
        (fc.StartingFromStandby, fc.StartingFromStandby),
        (fc.StartingFromStandby, fc.FuelCellPhase.STARTING_TO_MIN),
        (fc.FuelCellPhase.STARTING_TO_MIN, fc.FuelCellPhase.OFF),
        (fc.FuelCellPhase.STARTING_TO_MIN, fc.FuelCellPhase.STANDBY),
        (fc.FuelCellPhase.STARTING_TO_MIN, fc.FuelCellPhase.ON),
        (fc.FuelCellPhase.ON, fc.FuelCellPhase.SWITCHING_OFF),
        (fc.FuelCellPhase.ON, fc.FuelCellPhase.SWITCHING_STANDBY),
        (fc.FuelCellPhase.ON, fc.FuelCellPhase.ON),
    }

    #: Rows: (previous_state, target_mode, expected_transition, description).
    TRANSITIONS: ClassVar[Tuple[Tuple[fc.FuelCellMachineState, fc.FuelCellTargetMode, fc.FuelCellTransition, str], ...]] = (
        # OFF
        (fc.FuelCellPhase.OFF, fc.FuelCellTargetMode.OFF, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "off stays off on off"),
        (fc.FuelCellPhase.OFF, fc.FuelCellTargetMode.STANDBY, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "off stays off on standby"),
        (fc.FuelCellPhase.OFF, fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.StartingFromOff(COLD_S)), "off starts cold on on"),
        # SWITCHING_OFF
        (fc.FuelCellPhase.SWITCHING_OFF, fc.FuelCellTargetMode.OFF, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "switching_off finishes to off on off"),
        (fc.FuelCellPhase.SWITCHING_OFF, fc.FuelCellTargetMode.STANDBY, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "switching_off finishes to off on standby"),
        (fc.FuelCellPhase.SWITCHING_OFF, fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.StartingFromOff(COLD_S)), "switching_off starts cold on on"),
        # StartingFromOff
        (fc.StartingFromOff(120.0), fc.FuelCellTargetMode.OFF, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "starting_from_off aborts to off on off"),
        (fc.StartingFromOff(120.0), fc.FuelCellTargetMode.STANDBY, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "starting_from_off aborts to off on standby"),
        (fc.StartingFromOff(DT_S + EPS_S), fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.StartingFromOff(EPS_S)), "starting_from_off decrements just above dt"),
        (fc.StartingFromOff(DT_S), fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.FuelCellPhase.STARTING_TO_MIN), "starting_from_off completes at exact dt"),
        (fc.StartingFromOff(DT_S - EPS_S), fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.FuelCellPhase.STARTING_TO_MIN), "starting_from_off completes below dt"),
        (fc.StartingFromOff(0.0), fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.FuelCellPhase.STARTING_TO_MIN), "starting_from_off completes at zero remaining"),
        # STANDBY
        (fc.FuelCellPhase.STANDBY, fc.FuelCellTargetMode.OFF, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "standby switches off on off"),
        (fc.FuelCellPhase.STANDBY, fc.FuelCellTargetMode.STANDBY, fc.FuelCellTransition(fc.FuelCellPhase.STANDBY), "standby stays standby on standby"),
        (fc.FuelCellPhase.STANDBY, fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.StartingFromStandby(WARM_S)), "standby starts warm on on"),
        # SWITCHING_STANDBY
        (fc.FuelCellPhase.SWITCHING_STANDBY, fc.FuelCellTargetMode.OFF, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "switching_standby switches off on off"),
        (fc.FuelCellPhase.SWITCHING_STANDBY, fc.FuelCellTargetMode.STANDBY, fc.FuelCellTransition(fc.FuelCellPhase.STANDBY), "switching_standby finishes to standby"),
        (fc.FuelCellPhase.SWITCHING_STANDBY, fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.StartingFromStandby(WARM_S)), "switching_standby starts warm on on"),
        # StartingFromStandby
        (fc.StartingFromStandby(90.0), fc.FuelCellTargetMode.OFF, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "starting_from_standby aborts to off on off"),
        (fc.StartingFromStandby(90.0), fc.FuelCellTargetMode.STANDBY, fc.FuelCellTransition(fc.FuelCellPhase.STANDBY), "starting_from_standby aborts to standby"),
        (
            fc.StartingFromStandby(DT_S + EPS_S),
            fc.FuelCellTargetMode.ON,
            fc.FuelCellTransition(fc.StartingFromStandby(EPS_S)),
            "starting_from_standby decrements just above dt",
        ),
        (fc.StartingFromStandby(DT_S), fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.FuelCellPhase.STARTING_TO_MIN), "starting_from_standby completes at exact dt"),
        (
            fc.StartingFromStandby(DT_S - EPS_S),
            fc.FuelCellTargetMode.ON,
            fc.FuelCellTransition(fc.FuelCellPhase.STARTING_TO_MIN),
            "starting_from_standby completes below dt",
        ),
        (
            fc.StartingFromStandby(0.0),
            fc.FuelCellTargetMode.ON,
            fc.FuelCellTransition(fc.FuelCellPhase.STARTING_TO_MIN),
            "starting_from_standby completes at zero remaining",
        ),
        # STARTING_TO_MIN
        (fc.FuelCellPhase.STARTING_TO_MIN, fc.FuelCellTargetMode.OFF, fc.FuelCellTransition(fc.FuelCellPhase.OFF), "starting_to_min aborts to off"),
        (fc.FuelCellPhase.STARTING_TO_MIN, fc.FuelCellTargetMode.STANDBY, fc.FuelCellTransition(fc.FuelCellPhase.STANDBY), "starting_to_min aborts to standby"),
        (fc.FuelCellPhase.STARTING_TO_MIN, fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.FuelCellPhase.ON), "starting_to_min reaches on"),
        # ON
        (
            fc.FuelCellPhase.ON,
            fc.FuelCellTargetMode.OFF,
            fc.FuelCellTransition(fc.FuelCellPhase.SWITCHING_OFF, off_count_increment=1),
            "on switches off and counts cycle",
        ),
        (
            fc.FuelCellPhase.ON,
            fc.FuelCellTargetMode.STANDBY,
            fc.FuelCellTransition(fc.FuelCellPhase.SWITCHING_STANDBY, standby_count_increment=1),
            "on switches standby and counts cycle",
        ),
        (fc.FuelCellPhase.ON, fc.FuelCellTargetMode.ON, fc.FuelCellTransition(fc.FuelCellPhase.ON), "on stays on"),
    )


# ---------------------------------------------------------------------------
# Demand classification & PowerNotProvided energy accounting
# ---------------------------------------------------------------------------


def test_power_not_provided_output_unit_is_kwh() -> None:
    """Catches a regression where ``PowerNotProvided`` reverts from energy (kWh) to power (kW)."""
    setup = build_controller()
    assert setup.controller.power_not_provided.unit == lt.Units.KWH


def test_evaluate_demand_scales_energy_deficit_independently_of_timestep() -> None:
    """Catches timestep-dependent energy accumulation in ``evaluate_demand``.

    A constant 10 kW deficit sustained for one hour must integrate to 10 kWh
    regardless of whether the simulation uses one 3600 s step or sixty 60 s steps.
    """
    hour_eval = fc.FuelCellController.evaluate_demand(
        demand_in_kilowatt=120.0,
        min_output_in_kilowatt=10.0,
        max_output_in_kilowatt=110.0,
        standby_load_in_kilowatt=10.0,
        seconds_per_timestep=3600.0,
    )
    assert hour_eval.target_mode is fc.FuelCellTargetMode.ON
    assert hour_eval.target_power_in_kilowatt == pytest.approx(110.0, abs=1e-12)
    assert hour_eval.energy_not_provided_in_kwh == pytest.approx(10.0, rel=1e-12)

    total_from_minutes = sum(
        fc.FuelCellController.evaluate_demand(
            demand_in_kilowatt=120.0,
            min_output_in_kilowatt=10.0,
            max_output_in_kilowatt=110.0,
            standby_load_in_kilowatt=10.0,
            seconds_per_timestep=60.0,
        ).energy_not_provided_in_kwh
        for _ in range(60)
    )
    assert total_from_minutes == pytest.approx(10.0, rel=1e-12)


@pytest.mark.parametrize(
    ("demand_kw", "expected_mode", "expected_target_kw", "expected_deficit_kwh"),
    [
        (0.0, fc.FuelCellTargetMode.OFF, 0.0, 0.0),
        (5.0, fc.FuelCellTargetMode.OFF, 0.0, 2.5),
        (9.999, fc.FuelCellTargetMode.OFF, 0.0, 4.9995),
        (10.0, fc.FuelCellTargetMode.STANDBY, 10.0, 0.0),
        (15.0, fc.FuelCellTargetMode.STANDBY, 10.0, 2.5),
        (20.0, fc.FuelCellTargetMode.ON, 20.0, 0.0),
        (50.0, fc.FuelCellTargetMode.ON, 50.0, 0.0),
        (110.0, fc.FuelCellTargetMode.ON, 110.0, 0.0),
        (120.0, fc.FuelCellTargetMode.ON, 110.0, 5.0),
    ],
)
def test_evaluate_demand_classifies_all_bands_and_exact_edges(
    demand_kw: float,
    expected_mode: fc.FuelCellTargetMode,
    expected_target_kw: float,
    expected_deficit_kwh: float,
) -> None:
    """Catches wrong band inequalities or deficit formulas at any operating-band edge."""
    # 1800 s = 0.5 h; band is standby=10 kW, min=20 kW, max=110 kW.
    result = fc.FuelCellController.evaluate_demand(
        demand_in_kilowatt=demand_kw,
        min_output_in_kilowatt=20.0,
        max_output_in_kilowatt=110.0,
        standby_load_in_kilowatt=10.0,
        seconds_per_timestep=1800.0,
    )
    assert result.target_mode is expected_mode
    assert result.target_power_in_kilowatt == pytest.approx(expected_target_kw, abs=1e-12)
    assert result.energy_not_provided_in_kwh == pytest.approx(expected_deficit_kwh, abs=1e-12)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"seconds_per_timestep": 0.0}, "seconds_per_timestep"),
        ({"seconds_per_timestep": -60.0}, "seconds_per_timestep"),
        ({"demand_in_kilowatt": -1.0}, "demand_in_kilowatt"),
        ({"standby_load_in_kilowatt": -1.0}, "standby_load_in_kilowatt"),
        ({"min_output_in_kilowatt": 5.0, "standby_load_in_kilowatt": 10.0}, "min_output_in_kilowatt"),
        ({"max_output_in_kilowatt": 15.0, "min_output_in_kilowatt": 20.0}, "max_output_in_kilowatt"),
    ],
)
def test_evaluate_demand_rejects_invalid_inputs(kwargs: dict[str, float], match: str) -> None:
    """Catches silent fallback on non-positive timestep, negative demand, or unordered band thresholds."""
    base = {
        "demand_in_kilowatt": 50.0,
        "min_output_in_kilowatt": 20.0,
        "max_output_in_kilowatt": 110.0,
        "standby_load_in_kilowatt": 10.0,
        "seconds_per_timestep": 60.0,
    }
    base.update(kwargs)
    with pytest.raises(ValueError, match=match):
        fc.FuelCellController.evaluate_demand(**base)


def test_power_not_provided_via_i_simulate() -> None:
    """Catches broken wiring between ``evaluate_demand`` and the ``PowerNotProvided`` output channel."""
    setup = build_controller(seconds_per_timestep=3600)
    setup.stsv.values[setup.demand.global_index] = 120.0
    setup.controller.i_simulate(0, setup.stsv, False)
    result = setup.stsv.values[setup.controller.power_not_provided.global_index]
    assert result == pytest.approx(10.0, rel=1e-12)


def test_power_not_provided_via_i_simulate_resolution_independent() -> None:
    """Catches resolution-dependent drift in the accumulated ``PowerNotProvided`` output over 60 steps."""
    setup = build_controller(seconds_per_timestep=60)
    for step in range(60):
        result = _step_controller(setup, 120.0, timestep=step).power_not_provided_in_kwh
    assert result == pytest.approx(10.0, rel=1e-12)


def test_power_not_provided_via_i_simulate_negative_demand() -> None:
    """Catches loss of ``abs()`` wrapping on signed demand inputs in ``i_simulate``."""
    setup = build_controller(seconds_per_timestep=3600)
    setup.stsv.values[setup.demand.global_index] = -120.0
    setup.controller.i_simulate(0, setup.stsv, False)
    result = setup.stsv.values[setup.controller.power_not_provided.global_index]
    assert result == pytest.approx(10.0, rel=1e-12)


# ---------------------------------------------------------------------------
# Config boundary validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"nom_output": 0.0}, "nom_output"),
        ({"nom_output": -10.0}, "nom_output"),
        ({"standby_load": -1.0}, "standby_load"),
        ({"min_output": 5.0, "standby_load": 10.0}, "min_output"),
        ({"max_output": 5.0, "min_output": 10.0}, "max_output"),
        ({"warm_start_time": -1.0}, "warm_start_time"),
        ({"cold_start_time": -1.0}, "cold_start_time"),
    ],
)
def test_config_rejects_invalid_band_or_negative_times(kwargs: dict[str, float], match: str) -> None:
    """Catches invalid controller configs that could divide by zero or create inverted bands."""
    with pytest.raises(ValueError, match=match):
        fc.FuelCellControllerConfig(component_id=ComponentID(name="BadConfig"), **kwargs)


# ---------------------------------------------------------------------------
# Explicit state machine: transition table, edge coverage, command mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("previous_state", "target_mode", "expected_transition"),
    [row[:3] for row in StateMachineSpec.TRANSITIONS],
    ids=[row[3] for row in StateMachineSpec.TRANSITIONS],
)
def test_next_state_matches_every_declared_transition_and_boundary(
    previous_state: fc.FuelCellMachineState,
    target_mode: fc.FuelCellTargetMode,
    expected_transition: fc.FuelCellTransition,
) -> None:
    """Catches any wrong state transition, timer boundary error, or miscounted cycle."""
    result = fc.FuelCellController.next_state(
        previous_state=previous_state,
        target_mode=target_mode,
        seconds_per_timestep=StateMachineSpec.DT_S,
        cold_start_time_to_min_in_seconds=StateMachineSpec.COLD_S,
        warm_start_time_to_min_in_seconds=StateMachineSpec.WARM_S,
    )
    assert result.off_count_increment == expected_transition.off_count_increment
    assert result.standby_count_increment == expected_transition.standby_count_increment
    assert type(result.machine_state) is type(expected_transition.machine_state)
    if isinstance(result.machine_state, (fc.StartingFromOff, fc.StartingFromStandby)) and isinstance(
        expected_transition.machine_state, (fc.StartingFromOff, fc.StartingFromStandby)
    ):
        assert result.machine_state.remaining_start_time_in_seconds == pytest.approx(
            expected_transition.machine_state.remaining_start_time_in_seconds, abs=1e-12
        )
    else:
        assert result.machine_state == expected_transition.machine_state


def test_transition_table_covers_every_declared_edge_and_takes_no_undeclared_edge() -> None:
    """Catches a dead declared transition or an undeclared edge taken by ``next_state``."""
    taken: Set[Tuple[StateKind, StateKind]] = set()
    for previous_state, target_mode, expected_transition, _ in StateMachineSpec.TRANSITIONS:
        result = fc.FuelCellController.next_state(
            previous_state=previous_state,
            target_mode=target_mode,
            seconds_per_timestep=StateMachineSpec.DT_S,
            cold_start_time_to_min_in_seconds=StateMachineSpec.COLD_S,
            warm_start_time_to_min_in_seconds=StateMachineSpec.WARM_S,
        )
        assert _state_kind(result.machine_state) == _state_kind(expected_transition.machine_state)
        taken.add((_state_kind(previous_state), _state_kind(result.machine_state)))
    assert len(StateMachineSpec.DECLARED_EDGES) == 23
    assert taken == StateMachineSpec.DECLARED_EDGES


@pytest.mark.parametrize(
    ("previous_state", "dt_s", "cold_s", "warm_s", "match"),
    [
        (fc.FuelCellPhase.OFF, 0.0, 180.0, 60.0, "seconds_per_timestep"),
        (fc.FuelCellPhase.OFF, -60.0, 180.0, 60.0, "seconds_per_timestep"),
        (fc.FuelCellPhase.OFF, 60.0, -1.0, 60.0, "cold_start_time_to_min_in_seconds"),
        (fc.FuelCellPhase.OFF, 60.0, 180.0, -1.0, "warm_start_time_to_min_in_seconds"),
        (fc.StartingFromOff(-1.0), 60.0, 180.0, 60.0, "remaining_start_time_in_seconds"),
        (fc.StartingFromStandby(-1.0), 60.0, 180.0, 60.0, "remaining_start_time_in_seconds"),
    ],
)
def test_next_state_rejects_invalid_timing_arguments(
    previous_state: fc.FuelCellMachineState,
    dt_s: float,
    cold_s: float,
    warm_s: float,
    match: str,
) -> None:
    """Catches silent acceptance of non-positive timestep or negative start-up durations."""
    with pytest.raises(ValueError, match=match):
        fc.FuelCellController.next_state(
            previous_state=previous_state,
            target_mode=fc.FuelCellTargetMode.ON,
            seconds_per_timestep=dt_s,
            cold_start_time_to_min_in_seconds=cold_s,
            warm_start_time_to_min_in_seconds=warm_s,
        )


@pytest.mark.parametrize(
    ("machine_state", "expected_power_kw", "expected_mode"),
    [
        (fc.FuelCellPhase.OFF, 0.0, fc.FuelCellController.MODE_OFF),
        (fc.FuelCellPhase.SWITCHING_OFF, 0.0, fc.FuelCellController.MODE_OFF),
        (fc.StartingFromOff(120.0), 0.0, fc.FuelCellController.MODE_OFF),
        (fc.FuelCellPhase.STANDBY, 10.0, fc.FuelCellController.MODE_STANDBY),
        (fc.FuelCellPhase.SWITCHING_STANDBY, 10.0, fc.FuelCellController.MODE_STANDBY),
        (fc.StartingFromStandby(60.0), 10.0, fc.FuelCellController.MODE_STANDBY),
        (fc.FuelCellPhase.STARTING_TO_MIN, 20.0, fc.FuelCellController.MODE_ON),
        (fc.FuelCellPhase.ON, 75.0, fc.FuelCellController.MODE_ON),
    ],
)
def test_command_for_state_maps_every_machine_state(
    machine_state: fc.FuelCellMachineState,
    expected_power_kw: float,
    expected_mode: int,
) -> None:
    """Catches wrong power target or discrete mode signal for any of the 8 machine states."""
    command = fc.FuelCellController.command_for_state(
        machine_state=machine_state,
        target_power_in_kilowatt=75.0,
        min_output_in_kilowatt=20.0,
        standby_load_in_kilowatt=10.0,
    )
    assert command.power_target_in_kilowatt == pytest.approx(expected_power_kw, abs=1e-12)
    assert command.mode_signal == expected_mode


# ---------------------------------------------------------------------------
# Live transition bug regression tests (all fail on unfixed code)
# ---------------------------------------------------------------------------


def test_regression_standby_request_from_off_stays_off() -> None:
    """Catches the missing ``elif`` bug where requesting STANDBY from OFF overwrote OFF to STANDBY."""
    setup = build_controller(seconds_per_timestep=60, config=_config_with_standby_band())
    outputs = _step_controller(setup, 15.0, timestep=0)
    assert outputs.mode == -1.0
    assert outputs.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert outputs.off_count == 0.0
    assert outputs.standby_count == 0.0


def test_regression_standby_request_during_cold_start_aborts_to_off_without_bypassing_cold_start() -> None:
    """Catches the ``'StartingfromOFF'`` typo and missing ``elif`` bug that let a cold start jump to STANDBY."""
    # cold_start_time_to_min = 1800 * (20 / 100) = 360 s (6 steps at 60 s).
    # warm_start_time_to_min = 70 * (20 / 100) = 14 s (1 step at 60 s).
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=1800.0, warm_start_time_in_seconds=70.0),
    )
    # Step 0: demand 50 kW -> enters StartingFromOff(360 s).
    step0 = _step_controller(setup, 50.0, timestep=0)
    assert step0.mode == -1.0
    assert step0.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)

    # Step 1: demand 15 kW (STANDBY band) -> must abort back to OFF, never jump to STANDBY.
    step1 = _step_controller(setup, 15.0, timestep=1)
    assert step1.mode == -1.0
    assert step1.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)

    # Steps 2..3: demand 50 kW again -> must restart a full 360 s cold start, NOT a 14 s warm start.
    step2 = _step_controller(setup, 50.0, timestep=2)
    step3 = _step_controller(setup, 50.0, timestep=3)
    assert step2.mode == -1.0
    assert step2.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step3.mode == -1.0
    assert step3.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)


def test_regression_on_request_during_switching_off_requires_cold_start() -> None:
    """Catches the catch-all ``else`` bypass where requesting ON in Switching OFF jumped straight to ON."""
    # cold_start_time_to_min = 600 * (20 / 100) = 120 s (2 steps of StartingFromOff at 60 s).
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=600.0),
    )
    # Drive OFF -> StartingFromOff(120) -> StartingFromOff(60) -> StartingToMin -> ON.
    for step in range(4):
        outputs = _step_controller(setup, 50.0, timestep=step)
    assert outputs.mode == 1.0
    assert outputs.power_target_in_kilowatt == pytest.approx(50.0, abs=1e-12)

    # Step 4: demand 0 kW -> ON -> SwitchingOff (off_count = 1).
    step4 = _step_controller(setup, 0.0, timestep=4)
    assert step4.mode == -1.0
    assert step4.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step4.off_count == 1.0

    # Step 5: demand 50 kW while in SwitchingOff -> must enter StartingFromOff(120 s), NOT jump to ON.
    step5 = _step_controller(setup, 50.0, timestep=5)
    assert step5.mode == -1.0
    assert step5.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)


def test_regression_on_request_during_switching_standby_requires_warm_start() -> None:
    """Catches the catch-all ``else`` bypass where requesting ON in Switching STANDBY jumped straight to ON."""
    # cold_start_time_to_min = 120 s; warm_start_time_to_min = 120 s.
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=600.0),
    )
    for step in range(4):
        outputs = _step_controller(setup, 50.0, timestep=step)
    assert outputs.mode == 1.0
    assert outputs.power_target_in_kilowatt == pytest.approx(50.0, abs=1e-12)

    # Step 4: demand 15 kW (STANDBY band) -> ON -> SwitchingStandby (standby_count = 1).
    step4 = _step_controller(setup, 15.0, timestep=4)
    assert step4.mode == 0.0
    assert step4.power_target_in_kilowatt == pytest.approx(10.0, abs=1e-12)
    assert step4.standby_count == 1.0

    # Step 5: demand 50 kW while in SwitchingStandby -> must enter StartingFromStandby(120 s), NOT jump to ON.
    step5 = _step_controller(setup, 50.0, timestep=5)
    assert step5.mode == 0.0
    assert step5.power_target_in_kilowatt == pytest.approx(10.0, abs=1e-12)


def test_regression_switching_off_with_standby_request_stays_off() -> None:
    """Catches a shutting-down cell jumping from Switching OFF directly to STANDBY without starting up."""
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=600.0),
    )
    for step in range(4):
        _step_controller(setup, 50.0, timestep=step)

    step4 = _step_controller(setup, 0.0, timestep=4)
    assert step4.mode == -1.0
    assert step4.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step4.off_count == 1.0

    step5 = _step_controller(setup, 15.0, timestep=5)
    assert step5.mode == -1.0
    assert step5.power_target_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step5.standby_count == 0.0


def test_aborted_start_discards_timer_structurally_and_restarts_full_duration() -> None:
    """Catches a stale start-up timer surviving an abort to OFF or STANDBY."""
    # cold_start_time_to_min = 900 * (20 / 100) = 180 s (3 steps of StartingFromOff at 60 s).
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=900.0, warm_start_time_in_seconds=600.0),
    )

    def current_machine_state() -> fc.FuelCellMachineState:
        return setup.controller.state_of_last_free_pass.machine_state

    _step_controller(setup, 50.0, timestep=0)  # StartingFromOff(180)
    _step_controller(setup, 50.0, timestep=1)  # StartingFromOff(120)
    assert current_machine_state() == fc.StartingFromOff(120.0)

    # Abort to OFF: resulting state is timerless FuelCellPhase.OFF.
    _step_controller(setup, 0.0, timestep=2)
    aborted_state = current_machine_state()
    assert aborted_state is fc.FuelCellPhase.OFF
    assert not hasattr(aborted_state, "remaining_start_time_in_seconds")

    # Restarting cold start must begin fresh at 180 s, not resume from 120 s.
    _step_controller(setup, 50.0, timestep=3)
    assert current_machine_state() == fc.StartingFromOff(180.0)
    _step_controller(setup, 50.0, timestep=4)
    assert current_machine_state() == fc.StartingFromOff(120.0)
    _step_controller(setup, 50.0, timestep=5)
    assert current_machine_state() == fc.StartingFromOff(60.0)
    step6 = _step_controller(setup, 50.0, timestep=6)
    assert current_machine_state() is fc.FuelCellPhase.STARTING_TO_MIN
    assert step6.mode == 1.0
    assert step6.power_target_in_kilowatt == pytest.approx(20.0, abs=1e-12)


def test_write_to_report_names_the_controller() -> None:
    """Catches a broken report summary for ``FuelCellController``."""
    setup = build_controller()
    assert setup.controller.write_to_report() == [f"Controller: {setup.controller.component_name}"]


# ---------------------------------------------------------------------------
# End-to-end lifecycle trajectory & seeded random-sweep invariants
# ---------------------------------------------------------------------------


def test_full_cold_start_standby_warm_start_shutdown_trajectory() -> None:
    """Catches any integration break across a full cold start, standby cycle, warm start, and shutdown."""
    # cold_start_time_to_min = 600 * 0.2 = 120 s (2 steps); warm_start_time_to_min = 300 * 0.2 = 60 s (1 step).
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=300.0),
    )
    expected_sequence: list[tuple[float, fc.FuelCellMachineState, float, float, float, float]] = [
        # (demand_kw, expected_machine_state, mode, power_target_kw, off_count, standby_count)
        (60.0, fc.StartingFromOff(120.0), -1.0, 0.0, 0.0, 0.0),
        (60.0, fc.StartingFromOff(60.0), -1.0, 0.0, 0.0, 0.0),
        (60.0, fc.FuelCellPhase.STARTING_TO_MIN, 1.0, 20.0, 0.0, 0.0),
        (60.0, fc.FuelCellPhase.ON, 1.0, 60.0, 0.0, 0.0),
        (15.0, fc.FuelCellPhase.SWITCHING_STANDBY, 0.0, 10.0, 0.0, 1.0),
        (15.0, fc.FuelCellPhase.STANDBY, 0.0, 10.0, 0.0, 1.0),
        (80.0, fc.StartingFromStandby(60.0), 0.0, 10.0, 0.0, 1.0),
        (80.0, fc.FuelCellPhase.STARTING_TO_MIN, 1.0, 20.0, 0.0, 1.0),
        (80.0, fc.FuelCellPhase.ON, 1.0, 80.0, 0.0, 1.0),
        (0.0, fc.FuelCellPhase.SWITCHING_OFF, -1.0, 0.0, 1.0, 1.0),
        (0.0, fc.FuelCellPhase.OFF, -1.0, 0.0, 1.0, 1.0),
    ]
    for step, (demand_kw, exp_state, exp_mode, exp_power, exp_off, exp_standby) in enumerate(expected_sequence):
        out = _step_controller(setup, demand_kw, timestep=step)
        assert setup.controller.state_of_last_free_pass.machine_state == exp_state
        assert out.mode == exp_mode
        assert out.power_target_in_kilowatt == pytest.approx(exp_power, abs=1e-12)
        assert out.off_count == exp_off
        assert out.standby_count == exp_standby


def test_seeded_random_sweep_preserves_state_machine_invariants() -> None:
    """Catches invariant violations across 5,000 deterministic pseudo-random demand and timestep steps."""
    rng = random.Random(20261226)
    state: fc.FuelCellMachineState = fc.FuelCellPhase.OFF
    min_kw = 20.0
    max_kw = 110.0
    standby_kw = 10.0

    for _ in range(5000):
        dt_s = rng.choice([15.0, 60.0, 300.0, 900.0])
        cold_s = rng.choice([0.0, 60.0, 180.0, 360.0])
        warm_s = rng.choice([0.0, 14.0, 60.0, 120.0])
        demand_kw = rng.choice([0.0, 5.0, standby_kw, 15.0, min_kw, 65.0, max_kw, 135.0, rng.uniform(0.0, 150.0)])

        ev = fc.FuelCellController.evaluate_demand(
            demand_in_kilowatt=demand_kw,
            min_output_in_kilowatt=min_kw,
            max_output_in_kilowatt=max_kw,
            standby_load_in_kilowatt=standby_kw,
            seconds_per_timestep=dt_s,
        )
        tr = fc.FuelCellController.next_state(
            previous_state=state,
            target_mode=ev.target_mode,
            seconds_per_timestep=dt_s,
            cold_start_time_to_min_in_seconds=cold_s,
            warm_start_time_to_min_in_seconds=warm_s,
        )
        nxt = tr.machine_state

        # Invariant 1: every edge taken is declared in the transition table.
        assert (_state_kind(state), _state_kind(nxt)) in StateMachineSpec.DECLARED_EDGES

        # Invariant 2: only start-up variants carry a timer, and it is always non-negative.
        if isinstance(nxt, (fc.StartingFromOff, fc.StartingFromStandby)):
            assert nxt.remaining_start_time_in_seconds >= 0.0
        else:
            assert isinstance(nxt, fc.FuelCellPhase)

        # Invariant 3: off-side states never jump to STANDBY on OFF or STANDBY requests.
        if state in (fc.FuelCellPhase.OFF, fc.FuelCellPhase.SWITCHING_OFF) or isinstance(state, fc.StartingFromOff):
            if ev.target_mode in (fc.FuelCellTargetMode.OFF, fc.FuelCellTargetMode.STANDBY):
                assert nxt is fc.FuelCellPhase.OFF

        # Invariant 4: OFF and SWITCHING_OFF never bypass cold start on ON.
        if state in (fc.FuelCellPhase.OFF, fc.FuelCellPhase.SWITCHING_OFF) and ev.target_mode is fc.FuelCellTargetMode.ON:
            assert nxt == fc.StartingFromOff(cold_s)

        # Invariant 5: STANDBY and SWITCHING_STANDBY never bypass warm start on ON.
        if (
            state in (fc.FuelCellPhase.STANDBY, fc.FuelCellPhase.SWITCHING_STANDBY)
            and ev.target_mode is fc.FuelCellTargetMode.ON
        ):
            assert nxt == fc.StartingFromStandby(warm_s)

        # Invariant 6: cycle counters increment exclusively on leaving ON, never both at once.
        assert tr.off_count_increment == (
            1 if state is fc.FuelCellPhase.ON and ev.target_mode is fc.FuelCellTargetMode.OFF else 0
        )
        assert tr.standby_count_increment == (
            1 if state is fc.FuelCellPhase.ON and ev.target_mode is fc.FuelCellTargetMode.STANDBY else 0
        )
        assert not (tr.off_count_increment and tr.standby_count_increment)

        # Invariant 7: published command is consistent with the resulting state.
        cmd = fc.FuelCellController.command_for_state(
            machine_state=nxt,
            target_power_in_kilowatt=ev.target_power_in_kilowatt,
            min_output_in_kilowatt=min_kw,
            standby_load_in_kilowatt=standby_kw,
        )
        if nxt in (fc.FuelCellPhase.OFF, fc.FuelCellPhase.SWITCHING_OFF) or isinstance(nxt, fc.StartingFromOff):
            assert cmd.mode_signal == fc.FuelCellController.MODE_OFF
            assert cmd.power_target_in_kilowatt == 0.0
        elif nxt in (fc.FuelCellPhase.STANDBY, fc.FuelCellPhase.SWITCHING_STANDBY) or isinstance(
            nxt, fc.StartingFromStandby
        ):
            assert cmd.mode_signal == fc.FuelCellController.MODE_STANDBY
            assert cmd.power_target_in_kilowatt == standby_kw
        elif nxt is fc.FuelCellPhase.STARTING_TO_MIN:
            assert cmd.mode_signal == fc.FuelCellController.MODE_ON
            assert cmd.power_target_in_kilowatt == min_kw
        else:
            assert nxt is fc.FuelCellPhase.ON
            assert cmd.mode_signal == fc.FuelCellController.MODE_ON
            assert min_kw <= cmd.power_target_in_kilowatt <= max_kw

        state = nxt


# ---------------------------------------------------------------------------
# Save / restore iteration safety across all 8 states & timers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "saved_machine_state",
    [
        fc.FuelCellPhase.OFF,
        fc.FuelCellPhase.SWITCHING_OFF,
        fc.StartingFromOff(120.0),
        fc.FuelCellPhase.STANDBY,
        fc.FuelCellPhase.SWITCHING_STANDBY,
        fc.StartingFromStandby(90.0),
        fc.FuelCellPhase.STARTING_TO_MIN,
        fc.FuelCellPhase.ON,
    ],
    ids=[
        "OFF",
        "SWITCHING_OFF",
        "StartingFromOff(120s)",
        "STANDBY",
        "SWITCHING_STANDBY",
        "StartingFromStandby(90s)",
        "STARTING_TO_MIN",
        "ON",
    ],
)
def test_save_restore_iteration_safety_across_all_states_and_timers(
    saved_machine_state: fc.FuelCellMachineState,
) -> None:
    """Catches pass-to-pass state, timer, or counter leakage across convergence iterations.

    Saves a non-trivial state (including non-zero counters and unserved energy), runs multiple
    interfering passes with varied demands and ``force_convergence=True``, restores, and checks
    that a final probe produces the exact same outputs and state as a fresh save plus one probe.
    """
    config = _config_with_standby_band(cold_start_time_in_seconds=900.0, warm_start_time_in_seconds=600.0)
    fresh = build_controller(seconds_per_timestep=60, config=config)
    iterated = build_controller(seconds_per_timestep=60, config=config)

    baseline = fc.FuelCellControllerState(
        machine_state=saved_machine_state,
        command=fc.FuelCellCommand(power_target_in_kilowatt=37.0, mode_signal=1),
        off_count=3,
        standby_count=2,
        energy_not_provided_in_kwh=4.25,
    )
    fresh.controller.state_of_last_free_pass = baseline
    fresh.controller.i_save_state()
    iterated.controller.state_of_last_free_pass = baseline
    iterated.controller.i_save_state()

    interfering_passes: list[tuple[float, bool]] = [
        (0.0, False),
        (15.0, False),
        (50.0, False),
        (140.0, False),
        (140.0, True),
        (0.0, True),
    ]
    for demand_kw, forced in interfering_passes:
        iterated.controller.i_restore_state()
        iterated.stsv.values[iterated.demand.global_index] = demand_kw
        iterated.controller.i_simulate(10, iterated.stsv, forced)

    # Probe with ON-band demand above max_output so both transition and energy deficit are exercised.
    probe_demand_kw = 125.0
    fresh.controller.i_restore_state()
    fresh.stsv.values[fresh.demand.global_index] = probe_demand_kw
    fresh.controller.i_simulate(10, fresh.stsv, False)
    expected_outputs = _read_outputs(fresh)

    iterated.controller.i_restore_state()
    iterated.stsv.values[iterated.demand.global_index] = probe_demand_kw
    iterated.controller.i_simulate(10, iterated.stsv, False)
    actual_outputs = _read_outputs(iterated)

    assert actual_outputs == expected_outputs
    assert iterated.controller.state_of_last_free_pass == fresh.controller.state_of_last_free_pass
    assert iterated.controller.state_at_step_start == baseline

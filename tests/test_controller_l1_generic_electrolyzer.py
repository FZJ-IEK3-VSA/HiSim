"""Unit, state-machine, regression, and iteration-safety tests for ``ElectrolyzerController``.

Covers:
* Offered-load band classification and curtailment accounting via both pure ``evaluate_load``
  and the full ``i_simulate`` path (including W-to-kW conversion).
* Config boundary validation (preserving ``standby_load=None`` passthrough for manufacturer-table
  rows while refusing ``None`` when constructing ``ElectrolyzerController``).
* Complete 8-state ``ElectrolyzerMachineState`` transition table, exact timer boundaries,
  23-edge coverage check, ``command_for_state`` output mapping, and fail-fast timing validation.
* Exact regression tests for the live transition bugs (missing ``elif`` + spurious ``off_count``,
  bypass from ``SWITCHING_OFF`` / ``SWITCHING_STANDBY`` straight to ``ON``, ``SWITCHING_OFF``
  jumping to ``STANDBY``, and stale start-up timers).
* Deterministic 5,000-step random-sweep invariant verification.
* Save/restore iteration safety across every one of the 8 states, active countdown timers, and
  ``force_convergence``.
"""

from __future__ import annotations

import random
from typing import ClassVar, NamedTuple, Set, Tuple, Type, Union

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components import controller_l1_electrolyzer_h2 as elc
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base

StateKind = Union[elc.ElectrolyzerPhase, Type[elc.StartingFromOff], Type[elc.StartingFromStandby]]


def _state_kind(state: elc.ElectrolyzerMachineState) -> StateKind:
    """Return the discrete kind of a machine state, collapsing timed variants to their class."""
    if isinstance(state, elc.ElectrolyzerPhase):
        return state
    return type(state)


class _ControllerSetup(NamedTuple):
    """A wired-up electrolyzer controller plus its stsv buffer."""

    controller: elc.ElectrolyzerController
    stsv: cp.SingleTimeStepValues
    offered_load_in_watt: cp.ComponentOutput


class _StepOutputs(NamedTuple):
    """Published outputs read from ``stsv`` after one controller step."""

    mode: float
    distributed_load_in_kilowatt: float
    off_count: float
    standby_count: float
    curtailed_energy_in_kilowatt_hour: float


def build_controller(
    seconds_per_timestep: int = 60,
    config: elc.ElectrolyzerControllerConfig | None = None,
) -> _ControllerSetup:
    """Build and wire an ``ElectrolyzerController`` with a fake offered-load input in W.

    Constructs a controller from ``config`` (or ``preset_standard``: nom 100 kW, min 10 kW,
    max 110 kW, standby 5 kW) for the requested timestep resolution, connects a fake
    ``ComponentOutput`` source in W to its ``ProvidedLoadInWatt`` input channel, allocates a
    ``SingleTimeStepValues`` buffer, and assigns global indices.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)
    if config is None:
        config = elc.ElectrolyzerControllerConfig.preset_standard("TestElectrolyzerController")
    controller = elc.ElectrolyzerController(my_simulation_parameters=my_simulation_parameters, config=config)

    offered_load = cp.ComponentOutput(
        "FakeProvidedLoad",
        elc.ElectrolyzerController.ProvidedLoadInWatt,
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID("FakeProvidedLoad"),
    )
    controller.load_input.source_output = offered_load

    components = [offered_load, controller]
    number_of_outputs = fft.get_number_of_outputs(components)
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)
    fft.add_global_index_of_components(components)

    return _ControllerSetup(controller=controller, stsv=stsv, offered_load_in_watt=offered_load)


def _step_controller(
    setup: _ControllerSetup,
    offered_load_in_kilowatt: float,
    timestep: int,
    *,
    force_convergence: bool = False,
) -> _StepOutputs:
    """Commit the previous step, restore, run one pass with ``offered_load_in_kilowatt`` (converted to W), and return outputs."""
    setup.controller.i_save_state()
    setup.controller.i_restore_state()
    setup.stsv.values[setup.offered_load_in_watt.global_index] = (
        offered_load_in_kilowatt * elc.ElectrolyzerController.WATTS_PER_KILOWATT
    )
    setup.controller.i_simulate(timestep, setup.stsv, force_convergence)
    return _read_outputs(setup)


def _read_outputs(setup: _ControllerSetup) -> _StepOutputs:
    """Read all published controller outputs from ``stsv``."""
    return _StepOutputs(
        mode=setup.stsv.values[setup.controller.current_mode_electrolyzer.global_index],
        distributed_load_in_kilowatt=setup.stsv.values[setup.controller.distributed_load.global_index],
        off_count=setup.stsv.values[setup.controller.total_off_count.global_index],
        standby_count=setup.stsv.values[setup.controller.standby_count_total.global_index],
        curtailed_energy_in_kilowatt_hour=setup.stsv.values[setup.controller.curtailed_load.global_index],
    )


def _config_with_standby_band(
    *,
    cold_start_time_in_seconds: float = 1800.0,
    warm_start_time_in_seconds: float = 600.0,
) -> elc.ElectrolyzerControllerConfig:
    """Return a controller config with a [10 kW, 20 kW) standby band, 100 kW nominal, and distinct cold/warm times."""
    return elc.ElectrolyzerControllerConfig(
        component_id=ComponentID(name="ElectrolyzerController"),
        nom_load=100.0,
        min_load=20.0,
        max_load=110.0,
        standby_load=10.0,
        warm_start_time=warm_start_time_in_seconds,
        cold_start_time=cold_start_time_in_seconds,
    )


class StateMachineSpec:
    """Declared transition table and edges of ``ElectrolyzerController.next_state``."""

    #: Timestep used in table rows, in s.
    DT_S: ClassVar[float] = 60.0
    #: Cold-start duration to min load used in table rows, in s.
    COLD_S: ClassVar[float] = 180.0
    #: Warm-start duration to min load used in table rows, in s.
    WARM_S: ClassVar[float] = 120.0
    #: Small offset to probe strict vs non-strict timer boundaries, in s.
    EPS_S: ClassVar[float] = 1e-6

    #: All 23 physically valid ``(from_kind, to_kind)`` edges of the 8-state machine.
    DECLARED_EDGES: ClassVar[Set[Tuple[StateKind, StateKind]]] = {
        (elc.ElectrolyzerPhase.OFF, elc.ElectrolyzerPhase.OFF),
        (elc.ElectrolyzerPhase.OFF, elc.StartingFromOff),
        (elc.ElectrolyzerPhase.SWITCHING_OFF, elc.ElectrolyzerPhase.OFF),
        (elc.ElectrolyzerPhase.SWITCHING_OFF, elc.StartingFromOff),
        (elc.StartingFromOff, elc.ElectrolyzerPhase.OFF),
        (elc.StartingFromOff, elc.StartingFromOff),
        (elc.StartingFromOff, elc.ElectrolyzerPhase.STARTING_TO_MIN),
        (elc.ElectrolyzerPhase.STANDBY, elc.ElectrolyzerPhase.OFF),
        (elc.ElectrolyzerPhase.STANDBY, elc.ElectrolyzerPhase.STANDBY),
        (elc.ElectrolyzerPhase.STANDBY, elc.StartingFromStandby),
        (elc.ElectrolyzerPhase.SWITCHING_STANDBY, elc.ElectrolyzerPhase.OFF),
        (elc.ElectrolyzerPhase.SWITCHING_STANDBY, elc.ElectrolyzerPhase.STANDBY),
        (elc.ElectrolyzerPhase.SWITCHING_STANDBY, elc.StartingFromStandby),
        (elc.StartingFromStandby, elc.ElectrolyzerPhase.OFF),
        (elc.StartingFromStandby, elc.ElectrolyzerPhase.STANDBY),
        (elc.StartingFromStandby, elc.StartingFromStandby),
        (elc.StartingFromStandby, elc.ElectrolyzerPhase.STARTING_TO_MIN),
        (elc.ElectrolyzerPhase.STARTING_TO_MIN, elc.ElectrolyzerPhase.OFF),
        (elc.ElectrolyzerPhase.STARTING_TO_MIN, elc.ElectrolyzerPhase.STANDBY),
        (elc.ElectrolyzerPhase.STARTING_TO_MIN, elc.ElectrolyzerPhase.ON),
        (elc.ElectrolyzerPhase.ON, elc.ElectrolyzerPhase.SWITCHING_OFF),
        (elc.ElectrolyzerPhase.ON, elc.ElectrolyzerPhase.SWITCHING_STANDBY),
        (elc.ElectrolyzerPhase.ON, elc.ElectrolyzerPhase.ON),
    }

    #: Rows: (previous_state, target_mode, expected_transition, description).
    TRANSITIONS: ClassVar[
        Tuple[Tuple[elc.ElectrolyzerMachineState, elc.ElectrolyzerTargetMode, elc.ElectrolyzerTransition, str], ...]
    ] = (
        # OFF
        (elc.ElectrolyzerPhase.OFF, elc.ElectrolyzerTargetMode.OFF, elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF), "off stays off on off"),
        (elc.ElectrolyzerPhase.OFF, elc.ElectrolyzerTargetMode.STANDBY, elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF), "off stays off on standby"),
        (elc.ElectrolyzerPhase.OFF, elc.ElectrolyzerTargetMode.ON, elc.ElectrolyzerTransition(elc.StartingFromOff(COLD_S)), "off starts cold on on"),
        # SWITCHING_OFF
        (
            elc.ElectrolyzerPhase.SWITCHING_OFF,
            elc.ElectrolyzerTargetMode.OFF,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF),
            "switching_off finishes to off on off",
        ),
        (
            elc.ElectrolyzerPhase.SWITCHING_OFF,
            elc.ElectrolyzerTargetMode.STANDBY,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF),
            "switching_off finishes to off on standby",
        ),
        (
            elc.ElectrolyzerPhase.SWITCHING_OFF,
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.StartingFromOff(COLD_S)),
            "switching_off starts cold on on",
        ),
        # StartingFromOff
        (elc.StartingFromOff(120.0), elc.ElectrolyzerTargetMode.OFF, elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF), "starting_from_off aborts to off on off"),
        (
            elc.StartingFromOff(120.0),
            elc.ElectrolyzerTargetMode.STANDBY,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF),
            "starting_from_off aborts to off on standby",
        ),
        (
            elc.StartingFromOff(DT_S + EPS_S),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.StartingFromOff(EPS_S)),
            "starting_from_off decrements just above dt",
        ),
        (
            elc.StartingFromOff(DT_S),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STARTING_TO_MIN),
            "starting_from_off completes at exact dt",
        ),
        (
            elc.StartingFromOff(DT_S - EPS_S),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STARTING_TO_MIN),
            "starting_from_off completes below dt",
        ),
        (
            elc.StartingFromOff(0.0),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STARTING_TO_MIN),
            "starting_from_off completes at zero remaining",
        ),
        # STANDBY
        (elc.ElectrolyzerPhase.STANDBY, elc.ElectrolyzerTargetMode.OFF, elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF), "standby switches off on off"),
        (
            elc.ElectrolyzerPhase.STANDBY,
            elc.ElectrolyzerTargetMode.STANDBY,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STANDBY),
            "standby stays standby on standby",
        ),
        (
            elc.ElectrolyzerPhase.STANDBY,
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.StartingFromStandby(WARM_S)),
            "standby starts warm on on",
        ),
        # SWITCHING_STANDBY
        (
            elc.ElectrolyzerPhase.SWITCHING_STANDBY,
            elc.ElectrolyzerTargetMode.OFF,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF),
            "switching_standby switches off on off",
        ),
        (
            elc.ElectrolyzerPhase.SWITCHING_STANDBY,
            elc.ElectrolyzerTargetMode.STANDBY,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STANDBY),
            "switching_standby finishes to standby",
        ),
        (
            elc.ElectrolyzerPhase.SWITCHING_STANDBY,
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.StartingFromStandby(WARM_S)),
            "switching_standby starts warm on on",
        ),
        # StartingFromStandby
        (
            elc.StartingFromStandby(90.0),
            elc.ElectrolyzerTargetMode.OFF,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF),
            "starting_from_standby aborts to off on off",
        ),
        (
            elc.StartingFromStandby(90.0),
            elc.ElectrolyzerTargetMode.STANDBY,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STANDBY),
            "starting_from_standby aborts to standby",
        ),
        (
            elc.StartingFromStandby(DT_S + EPS_S),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.StartingFromStandby(EPS_S)),
            "starting_from_standby decrements just above dt",
        ),
        (
            elc.StartingFromStandby(DT_S),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STARTING_TO_MIN),
            "starting_from_standby completes at exact dt",
        ),
        (
            elc.StartingFromStandby(DT_S - EPS_S),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STARTING_TO_MIN),
            "starting_from_standby completes below dt",
        ),
        (
            elc.StartingFromStandby(0.0),
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STARTING_TO_MIN),
            "starting_from_standby completes at zero remaining",
        ),
        # STARTING_TO_MIN
        (
            elc.ElectrolyzerPhase.STARTING_TO_MIN,
            elc.ElectrolyzerTargetMode.OFF,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.OFF),
            "starting_to_min aborts to off",
        ),
        (
            elc.ElectrolyzerPhase.STARTING_TO_MIN,
            elc.ElectrolyzerTargetMode.STANDBY,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.STANDBY),
            "starting_to_min aborts to standby",
        ),
        (
            elc.ElectrolyzerPhase.STARTING_TO_MIN,
            elc.ElectrolyzerTargetMode.ON,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.ON),
            "starting_to_min reaches on",
        ),
        # ON
        (
            elc.ElectrolyzerPhase.ON,
            elc.ElectrolyzerTargetMode.OFF,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.SWITCHING_OFF, off_count_increment=1),
            "on switches off and counts cycle",
        ),
        (
            elc.ElectrolyzerPhase.ON,
            elc.ElectrolyzerTargetMode.STANDBY,
            elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.SWITCHING_STANDBY, standby_count_increment=1),
            "on switches standby and counts cycle",
        ),
        (elc.ElectrolyzerPhase.ON, elc.ElectrolyzerTargetMode.ON, elc.ElectrolyzerTransition(elc.ElectrolyzerPhase.ON), "on stays on"),
    )


# ---------------------------------------------------------------------------
# Offered-load classification & curtailment accounting
# ---------------------------------------------------------------------------


def test_electrolyzer_controller_curtails_offered_load_above_maximum() -> None:
    """Catches broken W-to-kW conversion or curtailment calculation in ``i_simulate``."""
    config = elc.ElectrolyzerControllerConfig(
        component_id=ComponentID(name="TestController"),
        nom_load=800.0,
        min_load=300.0,
        max_load=1000.0,
        warm_start_time=70.0,
        cold_start_time=1800.0,
        standby_load=5.0,
    )
    setup = build_controller(seconds_per_timestep=60, config=config)
    # 1,700 kW offered in W against 1,000 kW max_load -> 700 kW curtailed for 60 s, starting cold from OFF.
    outputs = _step_controller(setup, 1700.0, timestep=1)
    assert outputs.curtailed_energy_in_kilowatt_hour == pytest.approx(700.0 / 60.0, rel=1e-9)
    assert outputs.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert outputs.mode == elc.ElectrolyzerController.MODE_OFF


@pytest.mark.parametrize(
    ("offered_kw", "expected_mode", "expected_target_kw", "expected_curtailed_kw"),
    [
        (0.0, elc.ElectrolyzerTargetMode.OFF, 0.0, 0.0),
        (5.0, elc.ElectrolyzerTargetMode.OFF, 0.0, 5.0),
        (9.999, elc.ElectrolyzerTargetMode.OFF, 0.0, 9.999),
        (10.0, elc.ElectrolyzerTargetMode.STANDBY, 10.0, 0.0),
        (15.0, elc.ElectrolyzerTargetMode.STANDBY, 10.0, 5.0),
        (20.0, elc.ElectrolyzerTargetMode.ON, 20.0, 0.0),
        (50.0, elc.ElectrolyzerTargetMode.ON, 50.0, 0.0),
        (110.0, elc.ElectrolyzerTargetMode.ON, 110.0, 0.0),
        (125.0, elc.ElectrolyzerTargetMode.ON, 110.0, 15.0),
    ],
)
def test_evaluate_load_classifies_all_bands_and_exact_edges(
    offered_kw: float,
    expected_mode: elc.ElectrolyzerTargetMode,
    expected_target_kw: float,
    expected_curtailed_kw: float,
) -> None:
    """Catches wrong band inequalities or curtailment formulas at any operating-band edge."""
    result = elc.ElectrolyzerController.evaluate_load(
        offered_load_in_kilowatt=offered_kw,
        min_load_in_kilowatt=20.0,
        max_load_in_kilowatt=110.0,
        standby_load_in_kilowatt=10.0,
    )
    assert result.target_mode is expected_mode
    assert result.target_load_in_kilowatt == pytest.approx(expected_target_kw, abs=1e-12)
    assert result.curtailed_load_in_kilowatt == pytest.approx(expected_curtailed_kw, abs=1e-12)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"offered_load_in_kilowatt": -1.0}, "offered_load_in_kilowatt"),
        ({"standby_load_in_kilowatt": -1.0}, "standby_load_in_kilowatt"),
        ({"min_load_in_kilowatt": 5.0, "standby_load_in_kilowatt": 10.0}, "min_load_in_kilowatt"),
        ({"max_load_in_kilowatt": 15.0, "min_load_in_kilowatt": 20.0}, "max_load_in_kilowatt"),
    ],
)
def test_evaluate_load_rejects_invalid_inputs(kwargs: dict[str, float], match: str) -> None:
    """Catches silent fallback on negative offered load or unordered load-band thresholds."""
    base = {
        "offered_load_in_kilowatt": 50.0,
        "min_load_in_kilowatt": 20.0,
        "max_load_in_kilowatt": 110.0,
        "standby_load_in_kilowatt": 10.0,
    }
    base.update(kwargs)
    with pytest.raises(ValueError, match=match):
        elc.ElectrolyzerController.evaluate_load(**base)


# ---------------------------------------------------------------------------
# Config boundary validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"nom_load": 0.0}, "nom_load"),
        ({"nom_load": -10.0}, "nom_load"),
        ({"min_load": -1.0}, "min_load"),
        ({"standby_load": -1.0}, "standby_load"),
        ({"min_load": 5.0, "standby_load": 10.0}, "min_load"),
        ({"max_load": 5.0, "min_load": 10.0}, "max_load"),
        ({"warm_start_time": -1.0}, "warm_start_time"),
        ({"cold_start_time": -1.0}, "cold_start_time"),
    ],
)
def test_config_rejects_invalid_band_or_negative_times(kwargs: dict[str, float], match: str) -> None:
    """Catches invalid controller configs that could divide by zero or create inverted load bands."""
    with pytest.raises(ValueError, match=match):
        elc.ElectrolyzerControllerConfig(component_id=ComponentID(name="BadConfig"), **kwargs)


def test_controller_init_rejects_none_standby_load() -> None:
    """Catches missing fail-fast check when simulating a manufacturer-table config with ``standby_load=None``."""
    config = elc.ElectrolyzerControllerConfig(
        component_id=ComponentID(name="NullStandbyController"),
        nom_load=100.0,
        min_load=10.0,
        max_load=110.0,
        standby_load=None,  # type: ignore[arg-type]  # intentionally mirrors JSON null rows from manufacturer table
    )
    sim_params = SimulationParameters.one_day_only(2021, 60)
    with pytest.raises(ValueError, match="standby_load"):
        elc.ElectrolyzerController(my_simulation_parameters=sim_params, config=config)


# ---------------------------------------------------------------------------
# Explicit state machine: transition table, edge coverage, command mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("previous_state", "target_mode", "expected_transition"),
    [row[:3] for row in StateMachineSpec.TRANSITIONS],
    ids=[row[3] for row in StateMachineSpec.TRANSITIONS],
)
def test_next_state_matches_every_declared_transition_and_boundary(
    previous_state: elc.ElectrolyzerMachineState,
    target_mode: elc.ElectrolyzerTargetMode,
    expected_transition: elc.ElectrolyzerTransition,
) -> None:
    """Catches any wrong state transition, timer boundary error, or miscounted cycle."""
    result = elc.ElectrolyzerController.next_state(
        previous_state=previous_state,
        target_mode=target_mode,
        seconds_per_timestep=StateMachineSpec.DT_S,
        cold_start_time_to_min_in_seconds=StateMachineSpec.COLD_S,
        warm_start_time_to_min_in_seconds=StateMachineSpec.WARM_S,
    )
    assert result.off_count_increment == expected_transition.off_count_increment
    assert result.standby_count_increment == expected_transition.standby_count_increment
    assert type(result.machine_state) is type(expected_transition.machine_state)
    if isinstance(result.machine_state, (elc.StartingFromOff, elc.StartingFromStandby)) and isinstance(
        expected_transition.machine_state, (elc.StartingFromOff, elc.StartingFromStandby)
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
        result = elc.ElectrolyzerController.next_state(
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
        (elc.ElectrolyzerPhase.OFF, 0.0, 180.0, 60.0, "seconds_per_timestep"),
        (elc.ElectrolyzerPhase.OFF, -60.0, 180.0, 60.0, "seconds_per_timestep"),
        (elc.ElectrolyzerPhase.OFF, 60.0, -1.0, 60.0, "cold_start_time_to_min_in_seconds"),
        (elc.ElectrolyzerPhase.OFF, 60.0, 180.0, -1.0, "warm_start_time_to_min_in_seconds"),
        (elc.StartingFromOff(-1.0), 60.0, 180.0, 60.0, "remaining_start_time_in_seconds"),
        (elc.StartingFromStandby(-1.0), 60.0, 180.0, 60.0, "remaining_start_time_in_seconds"),
    ],
)
def test_next_state_rejects_invalid_timing_arguments(
    previous_state: elc.ElectrolyzerMachineState,
    dt_s: float,
    cold_s: float,
    warm_s: float,
    match: str,
) -> None:
    """Catches silent acceptance of non-positive timestep or negative start-up durations."""
    with pytest.raises(ValueError, match=match):
        elc.ElectrolyzerController.next_state(
            previous_state=previous_state,
            target_mode=elc.ElectrolyzerTargetMode.ON,
            seconds_per_timestep=dt_s,
            cold_start_time_to_min_in_seconds=cold_s,
            warm_start_time_to_min_in_seconds=warm_s,
        )


@pytest.mark.parametrize(
    ("machine_state", "expected_load_kw", "expected_mode"),
    [
        (elc.ElectrolyzerPhase.OFF, 0.0, elc.ElectrolyzerController.MODE_OFF),
        (elc.ElectrolyzerPhase.SWITCHING_OFF, 0.0, elc.ElectrolyzerController.MODE_OFF),
        (elc.StartingFromOff(120.0), 0.0, elc.ElectrolyzerController.MODE_OFF),
        (elc.ElectrolyzerPhase.STANDBY, 5.0, elc.ElectrolyzerController.MODE_STANDBY),
        (elc.ElectrolyzerPhase.SWITCHING_STANDBY, 5.0, elc.ElectrolyzerController.MODE_STANDBY),
        (elc.StartingFromStandby(60.0), 5.0, elc.ElectrolyzerController.MODE_STANDBY),
        (elc.ElectrolyzerPhase.STARTING_TO_MIN, 20.0, elc.ElectrolyzerController.MODE_ON),
        (elc.ElectrolyzerPhase.ON, 75.0, elc.ElectrolyzerController.MODE_ON),
    ],
)
def test_command_for_state_maps_every_machine_state(
    machine_state: elc.ElectrolyzerMachineState,
    expected_load_kw: float,
    expected_mode: int,
) -> None:
    """Catches wrong distributed load or discrete mode signal for any of the 8 machine states."""
    command = elc.ElectrolyzerController.command_for_state(
        machine_state=machine_state,
        target_load_in_kilowatt=75.0,
        min_load_in_kilowatt=20.0,
        standby_power_in_kilowatt=5.0,
    )
    assert command.distributed_load_in_kilowatt == pytest.approx(expected_load_kw, abs=1e-12)
    assert command.mode_signal == expected_mode


# ---------------------------------------------------------------------------
# Live transition bug regression tests (all fail on unfixed code)
# ---------------------------------------------------------------------------


def test_regression_standby_request_from_off_stays_off_without_incrementing_off_count() -> None:
    """Catches the missing ``elif`` bug where requesting STANDBY from OFF incremented ``off_count`` and overwrote OFF to STANDBY."""
    setup = build_controller(seconds_per_timestep=60, config=_config_with_standby_band())
    outputs = _step_controller(setup, 15.0, timestep=0)
    assert outputs.mode == -1.0
    assert outputs.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert outputs.off_count == 0.0
    assert outputs.standby_count == 0.0


def test_regression_standby_request_during_cold_start_aborts_to_off_without_bypassing_cold_start() -> None:
    """Catches the missing ``elif`` bug that turned an aborted cold start on STANDBY into STANDBY with a spurious ``off_count``."""
    # cold_start_time_to_min = 1800 * (20 / 100) = 360 s (6 steps at 60 s).
    # warm_start_time_to_min = 70 * (20 / 100) = 14 s (1 step at 60 s).
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=1800.0, warm_start_time_in_seconds=70.0),
    )
    # Step 0: offered load 50 kW -> enters StartingFromOff(360 s).
    step0 = _step_controller(setup, 50.0, timestep=0)
    assert step0.mode == -1.0
    assert step0.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)

    # Step 1: offered load 15 kW (STANDBY band) -> must abort back to OFF, never jump to STANDBY or increment off_count.
    step1 = _step_controller(setup, 15.0, timestep=1)
    assert step1.mode == -1.0
    assert step1.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step1.off_count == 0.0

    # Steps 2..3: offered load 50 kW again -> must restart a full 360 s cold start, NOT a 14 s warm start.
    step2 = _step_controller(setup, 50.0, timestep=2)
    step3 = _step_controller(setup, 50.0, timestep=3)
    assert step2.mode == -1.0
    assert step2.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step3.mode == -1.0
    assert step3.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)


def test_regression_on_request_during_switching_off_requires_cold_start() -> None:
    """Catches the catch-all ``else`` bypass where requesting ON in SwitchingOFF jumped straight to ON."""
    # cold_start_time_to_min = 600 * (20 / 100) = 120 s (2 steps of StartingFromOff at 60 s).
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=600.0),
    )
    # Drive OFF -> StartingFromOff(120) -> StartingFromOff(60) -> StartingToMin -> ON.
    for step in range(4):
        outputs = _step_controller(setup, 50.0, timestep=step)
    assert outputs.mode == 1.0
    assert outputs.distributed_load_in_kilowatt == pytest.approx(50.0, abs=1e-12)

    # Step 4: offered load 0 kW -> ON -> SwitchingOff (off_count = 1).
    step4 = _step_controller(setup, 0.0, timestep=4)
    assert step4.mode == -1.0
    assert step4.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step4.off_count == 1.0

    # Step 5: offered load 50 kW while in SwitchingOff -> must enter StartingFromOff(120 s), NOT jump to ON.
    step5 = _step_controller(setup, 50.0, timestep=5)
    assert step5.mode == -1.0
    assert step5.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)


def test_regression_on_request_during_switching_standby_requires_warm_start() -> None:
    """Catches the catch-all ``else`` bypass where requesting ON in SwitchingSTANDBY jumped straight to ON."""
    # cold_start_time_to_min = 120 s; warm_start_time_to_min = 120 s; standby power = 5 % * 100 kW = 5 kW.
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=600.0),
    )
    for step in range(4):
        outputs = _step_controller(setup, 50.0, timestep=step)
    assert outputs.mode == 1.0
    assert outputs.distributed_load_in_kilowatt == pytest.approx(50.0, abs=1e-12)

    # Step 4: offered load 15 kW (STANDBY band) -> ON -> SwitchingStandby (standby_count = 1).
    step4 = _step_controller(setup, 15.0, timestep=4)
    assert step4.mode == 0.0
    assert step4.distributed_load_in_kilowatt == pytest.approx(5.0, abs=1e-12)
    assert step4.standby_count == 1.0

    # Step 5: offered load 50 kW while in SwitchingStandby -> must enter StartingFromStandby(120 s), NOT jump to ON.
    step5 = _step_controller(setup, 50.0, timestep=5)
    assert step5.mode == 0.0
    assert step5.distributed_load_in_kilowatt == pytest.approx(5.0, abs=1e-12)


def test_regression_switching_off_with_standby_request_stays_off() -> None:
    """Catches a shutting-down electrolyzer jumping from SwitchingOFF directly to STANDBY without starting up."""
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=600.0),
    )
    for step in range(4):
        _step_controller(setup, 50.0, timestep=step)

    step4 = _step_controller(setup, 0.0, timestep=4)
    assert step4.mode == -1.0
    assert step4.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step4.off_count == 1.0

    step5 = _step_controller(setup, 15.0, timestep=5)
    assert step5.mode == -1.0
    assert step5.distributed_load_in_kilowatt == pytest.approx(0.0, abs=1e-12)
    assert step5.standby_count == 0.0


def test_aborted_start_discards_timer_structurally_and_restarts_full_duration() -> None:
    """Catches a stale start-up timer surviving an abort to OFF or STANDBY."""
    # cold_start_time_to_min = 900 * (20 / 100) = 180 s (3 steps of StartingFromOff at 60 s).
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=900.0, warm_start_time_in_seconds=600.0),
    )

    def current_machine_state() -> elc.ElectrolyzerMachineState:
        return setup.controller.state_of_last_free_pass.machine_state

    _step_controller(setup, 50.0, timestep=0)  # StartingFromOff(180)
    _step_controller(setup, 50.0, timestep=1)  # StartingFromOff(120)
    assert current_machine_state() == elc.StartingFromOff(120.0)

    # Abort to OFF: resulting state is timerless ElectrolyzerPhase.OFF.
    _step_controller(setup, 0.0, timestep=2)
    aborted_state = current_machine_state()
    assert aborted_state is elc.ElectrolyzerPhase.OFF
    assert not hasattr(aborted_state, "remaining_start_time_in_seconds")

    # Restarting cold start must begin fresh at 180 s, not resume from 120 s.
    _step_controller(setup, 50.0, timestep=3)
    assert current_machine_state() == elc.StartingFromOff(180.0)
    _step_controller(setup, 50.0, timestep=4)
    assert current_machine_state() == elc.StartingFromOff(120.0)
    _step_controller(setup, 50.0, timestep=5)
    assert current_machine_state() == elc.StartingFromOff(60.0)
    step6 = _step_controller(setup, 50.0, timestep=6)
    assert current_machine_state() is elc.ElectrolyzerPhase.STARTING_TO_MIN
    assert step6.mode == 1.0
    assert step6.distributed_load_in_kilowatt == pytest.approx(20.0, abs=1e-12)


@pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
def test_the_curtailed_energy_does_not_depend_on_the_step_length(seconds_per_timestep: int) -> None:
    """Catches a sum of powers over the steps: an hour at 40 kW above the maximum load curtails 40 kWh at every step length."""
    setup = build_controller(seconds_per_timestep=seconds_per_timestep, config=_config_with_standby_band())
    for timestep in range(3600 // seconds_per_timestep):
        outputs = _step_controller(setup, 150.0, timestep=timestep)

    assert outputs.curtailed_energy_in_kilowatt_hour == pytest.approx(40.0, rel=1e-9)
    assert setup.controller.curtailed_load.unit == lt.Units.KWH


def test_write_to_report_includes_state_counters() -> None:
    """Catches a broken report summary or stale counter lookup in ``write_to_report``."""
    setup = build_controller(seconds_per_timestep=3600, config=_config_with_standby_band())
    _step_controller(setup, 150.0, timestep=0)
    report = "\n".join(setup.controller.write_to_report())
    assert f"Component Name{setup.controller.component_name}" in report
    assert "Total curtailed load: 40.0 [kWh]" in report
    assert "Number of times the system was switched off: 0 [#]" in report
    assert "Number of times the system was switched to standby mode: 0 [#]" in report


# ---------------------------------------------------------------------------
# End-to-end lifecycle trajectory & seeded random-sweep invariants
# ---------------------------------------------------------------------------


def test_full_cold_start_standby_warm_start_shutdown_trajectory() -> None:
    """Catches any integration break across a full cold start, standby cycle, warm start, and shutdown."""
    # cold_start_time_to_min = 600 * 0.2 = 120 s (2 steps); warm_start_time_to_min = 300 * 0.2 = 60 s (1 step).
    # Standby distributed load = 0.05 * 100 kW = 5.0 kW.
    setup = build_controller(
        seconds_per_timestep=60,
        config=_config_with_standby_band(cold_start_time_in_seconds=600.0, warm_start_time_in_seconds=300.0),
    )
    expected_sequence: list[tuple[float, elc.ElectrolyzerMachineState, float, float, float, float]] = [
        # (offered_kw, expected_machine_state, mode, distributed_load_kw, off_count, standby_count)
        (60.0, elc.StartingFromOff(120.0), -1.0, 0.0, 0.0, 0.0),
        (60.0, elc.StartingFromOff(60.0), -1.0, 0.0, 0.0, 0.0),
        (60.0, elc.ElectrolyzerPhase.STARTING_TO_MIN, 1.0, 20.0, 0.0, 0.0),
        (60.0, elc.ElectrolyzerPhase.ON, 1.0, 60.0, 0.0, 0.0),
        (15.0, elc.ElectrolyzerPhase.SWITCHING_STANDBY, 0.0, 5.0, 0.0, 1.0),
        (15.0, elc.ElectrolyzerPhase.STANDBY, 0.0, 5.0, 0.0, 1.0),
        (80.0, elc.StartingFromStandby(60.0), 0.0, 5.0, 0.0, 1.0),
        (80.0, elc.ElectrolyzerPhase.STARTING_TO_MIN, 1.0, 20.0, 0.0, 1.0),
        (80.0, elc.ElectrolyzerPhase.ON, 1.0, 80.0, 0.0, 1.0),
        (0.0, elc.ElectrolyzerPhase.SWITCHING_OFF, -1.0, 0.0, 1.0, 1.0),
        (0.0, elc.ElectrolyzerPhase.OFF, -1.0, 0.0, 1.0, 1.0),
    ]
    for step, (offered_kw, exp_state, exp_mode, exp_load, exp_off, exp_standby) in enumerate(expected_sequence):
        out = _step_controller(setup, offered_kw, timestep=step)
        assert setup.controller.state_of_last_free_pass.machine_state == exp_state
        assert out.mode == exp_mode
        assert out.distributed_load_in_kilowatt == pytest.approx(exp_load, abs=1e-12)
        assert out.off_count == exp_off
        assert out.standby_count == exp_standby


def test_seeded_random_sweep_preserves_state_machine_invariants() -> None:
    """Catches invariant violations across 5,000 deterministic pseudo-random offered-load and timestep steps."""
    rng = random.Random(20261227)
    state: elc.ElectrolyzerMachineState = elc.ElectrolyzerPhase.OFF
    min_kw = 20.0
    max_kw = 110.0
    standby_threshold_kw = 10.0
    standby_power_kw = 5.0

    for _ in range(5000):
        dt_s = rng.choice([15.0, 60.0, 300.0, 900.0])
        cold_s = rng.choice([0.0, 60.0, 180.0, 360.0])
        warm_s = rng.choice([0.0, 14.0, 60.0, 120.0])
        offered_kw = rng.choice(
            [0.0, 5.0, standby_threshold_kw, 15.0, min_kw, 65.0, max_kw, 135.0, rng.uniform(0.0, 150.0)]
        )

        ev = elc.ElectrolyzerController.evaluate_load(
            offered_load_in_kilowatt=offered_kw,
            min_load_in_kilowatt=min_kw,
            max_load_in_kilowatt=max_kw,
            standby_load_in_kilowatt=standby_threshold_kw,
        )
        tr = elc.ElectrolyzerController.next_state(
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
        if isinstance(nxt, (elc.StartingFromOff, elc.StartingFromStandby)):
            assert nxt.remaining_start_time_in_seconds >= 0.0
        else:
            assert isinstance(nxt, elc.ElectrolyzerPhase)

        # Invariant 3: off-side states never jump to STANDBY on OFF or STANDBY requests.
        if state in (elc.ElectrolyzerPhase.OFF, elc.ElectrolyzerPhase.SWITCHING_OFF) or isinstance(
            state, elc.StartingFromOff
        ):
            if ev.target_mode in (elc.ElectrolyzerTargetMode.OFF, elc.ElectrolyzerTargetMode.STANDBY):
                assert nxt is elc.ElectrolyzerPhase.OFF

        # Invariant 4: OFF and SWITCHING_OFF never bypass cold start on ON.
        if (
            state in (elc.ElectrolyzerPhase.OFF, elc.ElectrolyzerPhase.SWITCHING_OFF)
            and ev.target_mode is elc.ElectrolyzerTargetMode.ON
        ):
            assert nxt == elc.StartingFromOff(cold_s)

        # Invariant 5: STANDBY and SWITCHING_STANDBY never bypass warm start on ON.
        if (
            state in (elc.ElectrolyzerPhase.STANDBY, elc.ElectrolyzerPhase.SWITCHING_STANDBY)
            and ev.target_mode is elc.ElectrolyzerTargetMode.ON
        ):
            assert nxt == elc.StartingFromStandby(warm_s)

        # Invariant 6: cycle counters increment exclusively on leaving ON, never both at once.
        assert tr.off_count_increment == (
            1 if state is elc.ElectrolyzerPhase.ON and ev.target_mode is elc.ElectrolyzerTargetMode.OFF else 0
        )
        assert tr.standby_count_increment == (
            1 if state is elc.ElectrolyzerPhase.ON and ev.target_mode is elc.ElectrolyzerTargetMode.STANDBY else 0
        )
        assert not (tr.off_count_increment and tr.standby_count_increment)

        # Invariant 7: published command is consistent with the resulting state.
        cmd = elc.ElectrolyzerController.command_for_state(
            machine_state=nxt,
            target_load_in_kilowatt=ev.target_load_in_kilowatt,
            min_load_in_kilowatt=min_kw,
            standby_power_in_kilowatt=standby_power_kw,
        )
        if nxt in (elc.ElectrolyzerPhase.OFF, elc.ElectrolyzerPhase.SWITCHING_OFF) or isinstance(
            nxt, elc.StartingFromOff
        ):
            assert cmd.mode_signal == elc.ElectrolyzerController.MODE_OFF
            assert cmd.distributed_load_in_kilowatt == 0.0
        elif nxt in (elc.ElectrolyzerPhase.STANDBY, elc.ElectrolyzerPhase.SWITCHING_STANDBY) or isinstance(
            nxt, elc.StartingFromStandby
        ):
            assert cmd.mode_signal == elc.ElectrolyzerController.MODE_STANDBY
            assert cmd.distributed_load_in_kilowatt == standby_power_kw
        elif nxt is elc.ElectrolyzerPhase.STARTING_TO_MIN:
            assert cmd.mode_signal == elc.ElectrolyzerController.MODE_ON
            assert cmd.distributed_load_in_kilowatt == min_kw
        else:
            assert nxt is elc.ElectrolyzerPhase.ON
            assert cmd.mode_signal == elc.ElectrolyzerController.MODE_ON
            assert min_kw <= cmd.distributed_load_in_kilowatt <= max_kw

        state = nxt


# ---------------------------------------------------------------------------
# Save / restore iteration safety across all 8 states & timers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "saved_machine_state",
    [
        elc.ElectrolyzerPhase.OFF,
        elc.ElectrolyzerPhase.SWITCHING_OFF,
        elc.StartingFromOff(120.0),
        elc.ElectrolyzerPhase.STANDBY,
        elc.ElectrolyzerPhase.SWITCHING_STANDBY,
        elc.StartingFromStandby(90.0),
        elc.ElectrolyzerPhase.STARTING_TO_MIN,
        elc.ElectrolyzerPhase.ON,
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
    saved_machine_state: elc.ElectrolyzerMachineState,
) -> None:
    """Catches pass-to-pass state, timer, or counter leakage across convergence iterations.

    Saves a non-trivial state (including non-zero counters and curtailed load), runs multiple
    interfering passes with varied offered loads and ``force_convergence=True``, restores, and
    checks that a final probe produces the exact same outputs and state as a fresh save plus one probe.
    """
    config = _config_with_standby_band(cold_start_time_in_seconds=900.0, warm_start_time_in_seconds=600.0)
    fresh = build_controller(seconds_per_timestep=60, config=config)
    iterated = build_controller(seconds_per_timestep=60, config=config)

    baseline = elc.ElectrolyzerControllerState(
        machine_state=saved_machine_state,
        off_count=3,
        standby_count=2,
        curtailed_energy_in_kilowatt_hour=42.5,
        target_load_in_kilowatt=37.0,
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
    for offered_kw, forced in interfering_passes:
        iterated.controller.i_restore_state()
        iterated.stsv.values[iterated.offered_load_in_watt.global_index] = (
            offered_kw * elc.ElectrolyzerController.WATTS_PER_KILOWATT
        )
        iterated.controller.i_simulate(10, iterated.stsv, forced)

    # Probe with ON-band load above max_load so both transition and curtailment are exercised.
    probe_offered_kw = 125.0
    fresh.controller.i_restore_state()
    fresh.stsv.values[fresh.offered_load_in_watt.global_index] = (
        probe_offered_kw * elc.ElectrolyzerController.WATTS_PER_KILOWATT
    )
    fresh.controller.i_simulate(10, fresh.stsv, False)
    expected_outputs = _read_outputs(fresh)

    iterated.controller.i_restore_state()
    iterated.stsv.values[iterated.offered_load_in_watt.global_index] = (
        probe_offered_kw * elc.ElectrolyzerController.WATTS_PER_KILOWATT
    )
    iterated.controller.i_simulate(10, iterated.stsv, False)
    actual_outputs = _read_outputs(iterated)

    assert actual_outputs == expected_outputs
    assert iterated.controller.state_of_last_free_pass == fresh.controller.state_of_last_free_pass
    assert iterated.controller.state_at_step_start == baseline

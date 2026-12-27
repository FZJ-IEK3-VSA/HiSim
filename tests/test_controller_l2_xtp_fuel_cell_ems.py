"""Unit, config, state-machine, and iteration-safety tests for ``XTPController``.

Covers:
* Finite demand processing, display-config default isolation, config band validation, and
  legacy ``XtpOperationMode`` wire values.
* Pure ``classify_demand``, 4-state ``XtpMachineState`` transition table across both
  ``XtpOperationMode`` laws, exact 7200 s timer boundaries, 17-edge coverage check, and
  ``command_for_state`` output mapping.
* End-to-end ``i_simulate`` trajectories (including W-to-kW / kW-to-W conversions and signed
  demand inputs), deterministic 5,000-step random-sweep invariants, and save/restore iteration
  safety across all states.
"""

from __future__ import annotations

import json
import random
from typing import Any, ClassVar, NamedTuple, Set, Tuple, Type, Union

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components import controller_l2_xtp_fuel_cell_ems as xtp
from hisim.components.controller_l2_xtp_fuel_cell_ems import (
    XTPController,
    XTPControllerConfig,
    XtpOperationMode,
)
from hisim.config import ComponentID, DisplayConfig
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base

XtpStateKind = Union[xtp.XtpOperatingPhase, Type[xtp.XtpTimedStandby]]


def _state_kind(state: xtp.XtpMachineState) -> XtpStateKind:
    """Return the discrete kind of an XtP machine state, collapsing timed standby to its class."""
    if isinstance(state, xtp.XtpOperatingPhase):
        return state
    return type(state)


class _StepOutputs(NamedTuple):
    """Published outputs read from ``stsv`` after one XtP controller step."""

    demand_to_system_in_kilowatt: float
    power_from_battery_in_watt: float


def _build_controller(
    operation_mode: XtpOperationMode = XtpOperationMode.STANDBY_LOAD,
    *,
    seconds_per_timestep: int = 60,
) -> XTPController:
    """Build an XTPController backed by a one-day simulation.

    Args:
        operation_mode: Operating mode forwarded to ``XTPControllerConfig``
            (e.g. ``XtpOperationMode.STANDBY_LOAD``).
        seconds_per_timestep: Simulation timestep duration, in s.

    Returns:
        A configured ``XTPController`` instance built from ``preset_standard`` -- nominal
        output 10 kW, min output 2 kW, max output 10 kW, standby load 1 kW -- with the
        requested mode assigned on top of the preset's own ``STANDBY_LOAD``.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)
    config = XTPControllerConfig.preset_standard("L2XTPController")
    config.operation_mode = operation_mode
    return XTPController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )


def _wire_demand(
    controller: XTPController,
) -> tuple[cp.SingleTimeStepValues, cp.ComponentOutput]:
    """Wire a fake demand source in W to ``controller`` and return ``(stsv, load_input)``."""
    load_input = cp.ComponentOutput(
        "FakeDemandLoad",
        "DemandLoad",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID("FakeDemandLoad"),
    )
    number_of_outputs = fft.get_number_of_outputs([controller, load_input])
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)
    controller.demand_input.source_output = load_input
    fft.add_global_index_of_components([controller, load_input])
    return stsv, load_input


def _set_demand(
    controller: XTPController,
    raw_value: float,
) -> cp.SingleTimeStepValues:
    """Build a SingleTimeStepValues wired to a fake demand source set to raw_value."""
    stsv, load_input = _wire_demand(controller)
    stsv.values[load_input.global_index] = raw_value
    return stsv


def _read_outputs(controller: XTPController, stsv: cp.SingleTimeStepValues) -> _StepOutputs:
    """Read both published outputs of ``XTPController`` from ``stsv``."""
    return _StepOutputs(
        demand_to_system_in_kilowatt=stsv.values[controller.demand_to_system.global_index],
        power_from_battery_in_watt=stsv.values[controller.load_from_battery.global_index],
    )


def _step_controller(
    controller: XTPController,
    stsv: cp.SingleTimeStepValues,
    demand_source: cp.ComponentOutput,
    raw_demand_in_watt: float,
    timestep: int,
    *,
    force_convergence: bool = False,
) -> _StepOutputs:
    """Commit the previous step, restore, run one pass, and return published outputs."""
    controller.i_save_state()
    controller.i_restore_state()
    stsv.values[demand_source.global_index] = raw_demand_in_watt
    controller.i_simulate(timestep=timestep, stsv=stsv, force_convergence=force_convergence)
    return _read_outputs(controller, stsv)


class XtpStateMachineSpec:
    """Declared transition table and edges of ``XTPController.next_state``."""

    #: Timestep used in table rows, in s.
    DT_S: ClassVar[float] = 900.0
    #: Maximum timed-standby hold duration used in table rows, in s.
    MAX_STANDBY_S: ClassVar[float] = 7200.0
    #: Small offset to probe strict vs non-strict standby timeout boundaries, in s.
    EPS_S: ClassVar[float] = 1e-6

    _SBY: ClassVar[XtpOperationMode] = XtpOperationMode.STANDBY_LOAD
    _SAO: ClassVar[XtpOperationMode] = XtpOperationMode.STANDBY_AND_OFF_LOAD
    _RUN: ClassVar[xtp.XtpOperatingPhase] = xtp.XtpOperatingPhase.RUNNING
    _STB: ClassVar[xtp.XtpOperatingPhase] = xtp.XtpOperatingPhase.STANDBY
    _OFF: ClassVar[xtp.XtpOperatingPhase] = xtp.XtpOperatingPhase.OFF
    _TIMED: ClassVar[Type[xtp.XtpTimedStandby]] = xtp.XtpTimedStandby
    _HI: ClassVar[xtp.XtpDemandRegime] = xtp.XtpDemandRegime.AT_OR_ABOVE_STANDBY
    _LO: ClassVar[xtp.XtpDemandRegime] = xtp.XtpDemandRegime.BELOW_STANDBY

    #: All 17 valid ``(mode, from_kind, to_kind)`` edges for positive ``max_standby_time_in_seconds``.
    DECLARED_EDGES: ClassVar[Set[Tuple[XtpOperationMode, XtpStateKind, XtpStateKind]]] = {
        # STANDBY_LOAD (8 edges)
        (_SBY, _RUN, _RUN),
        (_SBY, _RUN, _STB),
        (_SBY, _STB, _RUN),
        (_SBY, _STB, _STB),
        (_SBY, _TIMED, _RUN),
        (_SBY, _TIMED, _STB),
        (_SBY, _OFF, _RUN),
        (_SBY, _OFF, _STB),
        # STANDBY_AND_OFF_LOAD (9 edges)
        (_SAO, _RUN, _RUN),
        (_SAO, _RUN, _TIMED),
        (_SAO, _STB, _RUN),
        (_SAO, _STB, _TIMED),
        (_SAO, _TIMED, _RUN),
        (_SAO, _TIMED, _TIMED),
        (_SAO, _TIMED, _OFF),
        (_SAO, _OFF, _RUN),
        (_SAO, _OFF, _OFF),
    }

    #: Rows: (operation_mode, previous_state, demand_regime, expected_state, description).
    TRANSITIONS: ClassVar[
        Tuple[Tuple[XtpOperationMode, xtp.XtpMachineState, xtp.XtpDemandRegime, xtp.XtpMachineState, str], ...]
    ] = (
        # STANDBY_LOAD
        (_SBY, _RUN, _HI, _RUN, "standby_load running stays running"),
        (_SBY, _RUN, _LO, _STB, "standby_load running enters standby"),
        (_SBY, _STB, _HI, _RUN, "standby_load standby enters running"),
        (_SBY, _STB, _LO, _STB, "standby_load standby stays standby"),
        (_SBY, _TIMED(1800.0), _HI, _RUN, "standby_load timed enters running"),
        (_SBY, _TIMED(1800.0), _LO, _STB, "standby_load timed enters timerless standby"),
        (_SBY, _OFF, _HI, _RUN, "standby_load off enters running"),
        (_SBY, _OFF, _LO, _STB, "standby_load off enters standby"),
        # STANDBY_AND_OFF_LOAD: RUNNING
        (_SAO, _RUN, _HI, _RUN, "sao running stays running"),
        (_SAO, _RUN, _LO, _TIMED(DT_S), "sao running starts timed standby"),
        # STANDBY_AND_OFF_LOAD: STANDBY
        (_SAO, _STB, _HI, _RUN, "sao standby enters running"),
        (_SAO, _STB, _LO, _TIMED(DT_S), "sao standby starts timed standby"),
        # STANDBY_AND_OFF_LOAD: XtpTimedStandby
        (_SAO, _TIMED(3600.0), _HI, _RUN, "sao timed resets to running"),
        (_SAO, _TIMED(0.0), _LO, _TIMED(DT_S), "sao timed advances from zero"),
        (_SAO, _TIMED(MAX_STANDBY_S - EPS_S), _LO, _TIMED(MAX_STANDBY_S - EPS_S + DT_S), "sao timed advances just below limit"),
        (_SAO, _TIMED(MAX_STANDBY_S), _LO, _OFF, "sao timed switches off at exact limit"),
        (_SAO, _TIMED(MAX_STANDBY_S + EPS_S), _LO, _OFF, "sao timed switches off above limit"),
        # STANDBY_AND_OFF_LOAD: OFF
        (_SAO, _OFF, _HI, _RUN, "sao off wakes to running"),
        (_SAO, _OFF, _LO, _OFF, "sao off stays off"),
    )


# ---------------------------------------------------------------------------
# Basic regression, display config, and config wire-format tests
# ---------------------------------------------------------------------------


def test_finite_demand_is_processed() -> None:
    """A finite demand input flows through normally (regression guard)."""
    controller = _build_controller()
    stsv = _set_demand(controller, 5000.0)  # 5 kW after /1000

    controller.i_restore_state()
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)

    # 5000 W == 5 kW, within [min_output=2, max_output=10] => demand_to_system = demand_load
    assert stsv.values[controller.demand_to_system.global_index] == pytest.approx(5.0)
    assert stsv.values[controller.load_from_battery.global_index] == pytest.approx(0.0)


def test_default_display_config_is_independent_per_instance() -> None:
    """Catches shared mutable default ``DisplayConfig()`` across ``XTPController`` instances."""
    first = _build_controller()
    second = _build_controller()

    assert first.my_display_config is not second.my_display_config
    assert isinstance(first.my_display_config, DisplayConfig)
    first.my_display_config.pretty_name = "first"
    assert second.my_display_config.pretty_name is None


def test_explicit_display_config_is_respected() -> None:
    """Catches an explicitly passed ``DisplayConfig`` being replaced by a default."""
    sim_params = SimulationParameters.one_day_only(2021, 60)
    config = XTPControllerConfig.preset_standard("L2XTPController")
    explicit = DisplayConfig(pretty_name="custom")

    controller = XTPController(
        my_simulation_parameters=sim_params,
        config=config,
        my_display_config=explicit,
    )
    assert controller.my_display_config is explicit


def test_operation_mode_round_trips_as_the_legacy_string() -> None:
    """The enum-typed operation mode keeps the pre-enum wire value.

    ``operation_mode`` used to be a free-text ``str``, and configs already on disk
    spell the mode as ``"StandbyLoad"`` or ``"StandbyandOffLoad"``. Those literal
    strings are written out here rather than read back off the enum, so the test pins
    the wire contract instead of pinning the enum against itself: both must still
    decode, and the enum must offer exactly them and nothing else.
    """
    config = _build_controller().config
    legacy_wire_values = ("StandbyLoad", "StandbyandOffLoad")

    assert json.loads(config.to_json())["operation_mode"] == "StandbyLoad"

    for wire_value in legacy_wire_values:
        payload = json.loads(config.to_json())
        payload["operation_mode"] = wire_value
        reloaded = XTPControllerConfig.from_dict(payload)
        assert reloaded.operation_mode.value == wire_value

    assert {mode.value for mode in XtpOperationMode} == set(legacy_wire_values)


def test_a_mode_that_names_nothing_is_refused_where_it_is_written() -> None:
    """A misspelt mode is refused by the config, not carried into the control law.

    The mode arrives from a JSON or YAML file, where the type checker cannot see it,
    which is why the misspelling below is typed ``Any``. Before the enum such a value
    never raised: it fell through the ``if``/``elif`` chain into a catch-all that
    quietly passed the demand through, so the controller ran a law nobody had asked for.
    """
    misspelt_mode: Any = "StandbyLoadd"

    with pytest.raises(ValueError) as raised:
        XTPControllerConfig(
            component_id=ComponentID(name="L2XtPController"),
            nom_output=10.0,
            min_output=2.0,
            max_output=12.0,
            standby_load=1.0,
            operation_mode=misspelt_mode,
        )

    message = str(raised.value)
    assert "StandbyLoadd" in message
    assert all(mode.value in message for mode in XtpOperationMode)


def test_the_report_names_the_operation_mode_by_its_value() -> None:
    """The report line carries the mode as written, not as ``XtpOperationMode.STANDBY_LOAD``."""
    controller = _build_controller()
    assert "Operation mode: StandbyLoad" in controller.config.get_string_dict()
    assert controller.write_to_report() == controller.config.get_string_dict()


@pytest.mark.parametrize(
    ("nom_output", "min_output", "max_output", "standby_load", "match"),
    [
        (0.0, 2.0, 10.0, 1.0, "nom_output"),
        (-1.0, 2.0, 10.0, 1.0, "nom_output"),
        (10.0, 2.0, 10.0, -0.5, "standby_load"),
        (10.0, 0.5, 10.0, 1.0, "min_output"),
        (10.0, 2.0, 1.5, 1.0, "max_output"),
    ],
)
def test_config_rejects_invalid_output_band(
    nom_output: float,
    min_output: float,
    max_output: float,
    standby_load: float,
    match: str,
) -> None:
    """Catches invalid XtP output bands that would create inverted thresholds or non-positive nominal output."""
    with pytest.raises(ValueError, match=match):
        XTPControllerConfig(
            component_id=ComponentID(name="BadXtpConfig"),
            nom_output=nom_output,
            min_output=min_output,
            max_output=max_output,
            standby_load=standby_load,
        )


def test_legacy_implicit_state_attributes_are_removed() -> None:
    """Catches reintroduction of dead stringly-typed state, unused flags, or manual ``*_previous`` mirrors."""
    controller = _build_controller()
    for removed in (
        "system_state",
        "system_state_previous",
        "threshold_exceeded",
        "threshold_exceeded_previous",
        "standby_time_count",
        "standby_time_count_previous",
    ):
        assert not hasattr(controller, removed), removed
    assert controller.state_of_last_free_pass == xtp.XTPControllerState(
        machine_state=xtp.XtpOperatingPhase.STANDBY,
        command=xtp.XtpCommand(demand_to_system_in_kilowatt=0.0, power_from_battery_in_kilowatt=0.0),
    )
    assert controller.state_at_step_start == controller.state_of_last_free_pass


# ---------------------------------------------------------------------------
# Pure state-machine functions: classify_demand, next_state, command_for_state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("demand_kw", "standby_kw", "expected_regime"),
    [
        (0.0, 1.0, xtp.XtpDemandRegime.BELOW_STANDBY),
        (0.999999, 1.0, xtp.XtpDemandRegime.BELOW_STANDBY),
        (1.0, 1.0, xtp.XtpDemandRegime.AT_OR_ABOVE_STANDBY),
        (1.5, 1.0, xtp.XtpDemandRegime.AT_OR_ABOVE_STANDBY),
        (15.0, 1.0, xtp.XtpDemandRegime.AT_OR_ABOVE_STANDBY),
        (0.0, 0.0, xtp.XtpDemandRegime.AT_OR_ABOVE_STANDBY),
    ],
)
def test_classify_demand_handles_standby_threshold_edges(
    demand_kw: float,
    standby_kw: float,
    expected_regime: xtp.XtpDemandRegime,
) -> None:
    """Catches strict vs non-strict threshold errors in ``XTPController.classify_demand``."""
    assert (
        XTPController.classify_demand(
            demand_in_kilowatt=demand_kw,
            standby_load_in_kilowatt=standby_kw,
        )
        is expected_regime
    )


@pytest.mark.parametrize(
    ("demand_kw", "standby_kw", "match"),
    [
        (-0.1, 1.0, "demand_in_kilowatt"),
        (1.0, -0.1, "standby_load_in_kilowatt"),
    ],
)
def test_classify_demand_rejects_negative_values(demand_kw: float, standby_kw: float, match: str) -> None:
    """Catches silent acceptance of negative demand or standby threshold in ``classify_demand``."""
    with pytest.raises(ValueError, match=match):
        XTPController.classify_demand(demand_in_kilowatt=demand_kw, standby_load_in_kilowatt=standby_kw)


@pytest.mark.parametrize(
    ("operation_mode", "previous_state", "demand_regime", "expected_state"),
    [row[:4] for row in XtpStateMachineSpec.TRANSITIONS],
    ids=[row[4] for row in XtpStateMachineSpec.TRANSITIONS],
)
def test_next_state_matches_every_declared_transition_and_boundary(
    operation_mode: XtpOperationMode,
    previous_state: xtp.XtpMachineState,
    demand_regime: xtp.XtpDemandRegime,
    expected_state: xtp.XtpMachineState,
) -> None:
    """Catches any wrong state transition or timer boundary error in ``XTPController.next_state``."""
    result = XTPController.next_state(
        previous_state=previous_state,
        operation_mode=operation_mode,
        demand_regime=demand_regime,
        seconds_per_timestep=XtpStateMachineSpec.DT_S,
        max_standby_time_in_seconds=XtpStateMachineSpec.MAX_STANDBY_S,
    )
    assert type(result) is type(expected_state)
    if isinstance(result, xtp.XtpTimedStandby) and isinstance(
        expected_state, xtp.XtpTimedStandby
    ):
        assert result.elapsed_standby_time_in_seconds == pytest.approx(
            expected_state.elapsed_standby_time_in_seconds, abs=1e-12
        )
    else:
        assert result == expected_state


def test_transition_table_covers_every_declared_edge_and_takes_no_undeclared_edge() -> None:
    """Catches a dead declared transition or an undeclared edge taken by ``XTPController.next_state``."""
    taken: Set[Tuple[XtpOperationMode, XtpStateKind, XtpStateKind]] = set()
    for mode, prev_state, regime, expected_state, _ in XtpStateMachineSpec.TRANSITIONS:
        result = XTPController.next_state(
            previous_state=prev_state,
            operation_mode=mode,
            demand_regime=regime,
            seconds_per_timestep=XtpStateMachineSpec.DT_S,
            max_standby_time_in_seconds=XtpStateMachineSpec.MAX_STANDBY_S,
        )
        assert _state_kind(result) == _state_kind(expected_state)
        taken.add((mode, _state_kind(prev_state), _state_kind(result)))
    assert len(XtpStateMachineSpec.DECLARED_EDGES) == 17
    assert taken == XtpStateMachineSpec.DECLARED_EDGES


def test_next_state_switches_off_immediately_when_max_standby_time_is_zero() -> None:
    """Catches a wrong boundary check when ``max_standby_time_in_seconds == 0.0``."""
    for start_state in (
        xtp.XtpOperatingPhase.RUNNING,
        xtp.XtpOperatingPhase.STANDBY,
    ):
        result = XTPController.next_state(
            previous_state=start_state,
            operation_mode=XtpOperationMode.STANDBY_AND_OFF_LOAD,
            demand_regime=xtp.XtpDemandRegime.BELOW_STANDBY,
            seconds_per_timestep=60.0,
            max_standby_time_in_seconds=0.0,
        )
        assert result is xtp.XtpOperatingPhase.OFF


@pytest.mark.parametrize(
    ("previous_state", "dt_s", "max_standby_s", "match"),
    [
        (xtp.XtpOperatingPhase.STANDBY, 0.0, 7200.0, "seconds_per_timestep"),
        (xtp.XtpOperatingPhase.STANDBY, -60.0, 7200.0, "seconds_per_timestep"),
        (xtp.XtpOperatingPhase.STANDBY, 60.0, -1.0, "max_standby_time_in_seconds"),
        (xtp.XtpTimedStandby(-1.0), 60.0, 7200.0, "elapsed_standby_time_in_seconds"),
    ],
)
def test_next_state_rejects_invalid_timing_arguments(
    previous_state: xtp.XtpMachineState,
    dt_s: float,
    max_standby_s: float,
    match: str,
) -> None:
    """Catches silent acceptance of non-positive timestep or negative standby durations."""
    with pytest.raises(ValueError, match=match):
        XTPController.next_state(
            previous_state=previous_state,
            operation_mode=XtpOperationMode.STANDBY_AND_OFF_LOAD,
            demand_regime=xtp.XtpDemandRegime.BELOW_STANDBY,
            seconds_per_timestep=dt_s,
            max_standby_time_in_seconds=max_standby_s,
        )


@pytest.mark.parametrize(
    ("machine_state", "demand_kw", "standby_kw", "expected_sys_kw", "expected_bat_kw"),
    [
        (xtp.XtpOperatingPhase.RUNNING, 5.0, 1.0, 5.0, 0.0),
        (xtp.XtpOperatingPhase.RUNNING, 14.0, 1.0, 14.0, 0.0),
        (xtp.XtpOperatingPhase.STANDBY, 0.4, 1.0, 1.0, -1.0),
        (xtp.XtpTimedStandby(1800.0), 0.4, 1.0, 1.0, -1.0),
        (xtp.XtpOperatingPhase.OFF, 0.4, 1.0, 0.0, 0.0),
    ],
)
def test_command_for_state_maps_every_machine_state(
    machine_state: xtp.XtpMachineState,
    demand_kw: float,
    standby_kw: float,
    expected_sys_kw: float,
    expected_bat_kw: float,
) -> None:
    """Catches wrong system demand or battery discharge target for any of the four XtP states."""
    cmd = XTPController.command_for_state(
        machine_state=machine_state,
        demand_in_kilowatt=demand_kw,
        standby_load_in_kilowatt=standby_kw,
    )
    assert cmd.demand_to_system_in_kilowatt == pytest.approx(expected_sys_kw, abs=1e-12)
    assert cmd.power_from_battery_in_kilowatt == pytest.approx(expected_bat_kw, abs=1e-12)


# ---------------------------------------------------------------------------
# End-to-end i_simulate trajectories & random-sweep invariants
# ---------------------------------------------------------------------------


def test_standby_load_mode_holds_standby_indefinitely_and_handles_signed_demand() -> None:
    """Catches ``STANDBY_LOAD`` timing out or dropping ``abs()`` / W-kW unit conversions."""
    controller = _build_controller(XtpOperationMode.STANDBY_LOAD, seconds_per_timestep=1800)
    stsv, demand_source = _wire_demand(controller)

    # 6 steps * 1800 s = 10800 s (> 7200 s): must stay in timerless STANDBY, never switch OFF.
    for step in range(6):
        out = _step_controller(controller, stsv, demand_source, -500.0, timestep=step)  # |-500 W| = 0.5 kW < 1 kW
        assert controller.state_of_last_free_pass.machine_state is xtp.XtpOperatingPhase.STANDBY
        assert out.demand_to_system_in_kilowatt == pytest.approx(1.0, abs=1e-12)
        assert out.power_from_battery_in_watt == pytest.approx(-1000.0, abs=1e-12)

    # Signed demand >= standby_load (|-12000 W| = 12 kW) forwards magnitude and stops battery draw.
    high = _step_controller(controller, stsv, demand_source, -12000.0, timestep=6)
    assert controller.state_of_last_free_pass.machine_state is xtp.XtpOperatingPhase.RUNNING
    assert high.demand_to_system_in_kilowatt == pytest.approx(12.0, abs=1e-12)
    assert high.power_from_battery_in_watt == pytest.approx(0.0, abs=1e-12)


def test_standby_and_off_load_full_7200s_timeout_recovery_and_timer_discard() -> None:
    """Catches wrong 7200 s timeout count, failure to wake from OFF, or a stale timer surviving recovery."""
    # dt = 1800 s, max standby = 7200 s -> 4 steps in XtpTimedStandby (1800, 3600, 5400, 7200), OFF on step 4.
    controller = _build_controller(XtpOperationMode.STANDBY_AND_OFF_LOAD, seconds_per_timestep=1800)
    stsv, demand_source = _wire_demand(controller)

    expected_sequence: list[tuple[float, xtp.XtpMachineState, float, float]] = [
        # (raw_demand_w, expected_state, expected_sys_kw, expected_bat_w)
        (400.0, xtp.XtpTimedStandby(1800.0), 1.0, -1000.0),
        (400.0, xtp.XtpTimedStandby(3600.0), 1.0, -1000.0),
        (400.0, xtp.XtpTimedStandby(5400.0), 1.0, -1000.0),
        (400.0, xtp.XtpTimedStandby(7200.0), 1.0, -1000.0),
        (400.0, xtp.XtpOperatingPhase.OFF, 0.0, 0.0),
        (0.0, xtp.XtpOperatingPhase.OFF, 0.0, 0.0),
        # Recover at exact standby_load (1000 W = 1.0 kW): wakes to RUNNING and discards timer.
        (1000.0, xtp.XtpOperatingPhase.RUNNING, 1.0, 0.0),
        # Dropping below standby again must start a fresh 7200 s timer (1800 s, not OFF).
        (200.0, xtp.XtpTimedStandby(1800.0), 1.0, -1000.0),
    ]
    for step, (raw_w, exp_state, exp_sys_kw, exp_bat_w) in enumerate(expected_sequence):
        out = _step_controller(controller, stsv, demand_source, raw_w, timestep=step)
        assert controller.state_of_last_free_pass.machine_state == exp_state
        assert out.demand_to_system_in_kilowatt == pytest.approx(exp_sys_kw, abs=1e-12)
        assert out.power_from_battery_in_watt == pytest.approx(exp_bat_w, abs=1e-12)


def test_seeded_random_sweep_preserves_xtp_state_machine_invariants() -> None:
    """Catches invariant violations across 5,000 deterministic pseudo-random XtP steps."""
    rng = random.Random(20261228)
    standby_kw = 1.0

    for mode in XtpOperationMode:
        state: xtp.XtpMachineState = (
            xtp.XtpOperatingPhase.STANDBY
        )
        for _ in range(2500):
            dt_s = rng.choice([60.0, 300.0, 900.0, 1800.0, 3600.0])
            max_standby_s = rng.choice([900.0, 3600.0, 7200.0])
            demand_kw = rng.choice([0.0, 0.5, standby_kw, 1.5, 2.0, 5.0, 10.0, 15.0, rng.uniform(0.0, 15.0)])

            regime = XTPController.classify_demand(
                demand_in_kilowatt=demand_kw,
                standby_load_in_kilowatt=standby_kw,
            )
            nxt = XTPController.next_state(
                previous_state=state,
                operation_mode=mode,
                demand_regime=regime,
                seconds_per_timestep=dt_s,
                max_standby_time_in_seconds=max_standby_s,
            )

            # Invariant 1: every edge taken is declared.
            assert (mode, _state_kind(state), _state_kind(nxt)) in XtpStateMachineSpec.DECLARED_EDGES

            # Invariant 2: timed standby and OFF only occur in STANDBY_AND_OFF_LOAD.
            if isinstance(nxt, xtp.XtpTimedStandby):
                assert mode is XtpOperationMode.STANDBY_AND_OFF_LOAD
                assert nxt.elapsed_standby_time_in_seconds > 0.0
            elif nxt is xtp.XtpOperatingPhase.OFF:
                assert mode is XtpOperationMode.STANDBY_AND_OFF_LOAD

            # Invariant 3: command outputs match the resulting state.
            cmd = XTPController.command_for_state(
                machine_state=nxt,
                demand_in_kilowatt=demand_kw,
                standby_load_in_kilowatt=standby_kw,
            )
            if nxt is xtp.XtpOperatingPhase.RUNNING:
                assert cmd.demand_to_system_in_kilowatt == pytest.approx(demand_kw, abs=1e-12)
                assert cmd.power_from_battery_in_kilowatt == 0.0
            elif nxt is xtp.XtpOperatingPhase.OFF:
                assert cmd.demand_to_system_in_kilowatt == 0.0
                assert cmd.power_from_battery_in_kilowatt == 0.0
            else:
                assert cmd.demand_to_system_in_kilowatt == pytest.approx(standby_kw, abs=1e-12)
                assert cmd.power_from_battery_in_kilowatt == pytest.approx(-standby_kw, abs=1e-12)

            state = nxt


# ---------------------------------------------------------------------------
# Save / restore iteration safety across all states
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "saved_machine_state",
    [
        xtp.XtpOperatingPhase.RUNNING,
        xtp.XtpOperatingPhase.STANDBY,
        xtp.XtpTimedStandby(3600.0),
        xtp.XtpTimedStandby(7200.0),
        xtp.XtpOperatingPhase.OFF,
    ],
    ids=[
        "RUNNING",
        "STANDBY",
        "XtpTimedStandby(3600s)",
        "XtpTimedStandby(7200s)",
        "OFF",
    ],
)
def test_save_restore_iteration_safety_across_all_states(
    saved_machine_state: xtp.XtpMachineState,
) -> None:
    """Catches pass-to-pass state or standby-timer leakage across convergence iterations."""
    fresh = _build_controller(XtpOperationMode.STANDBY_AND_OFF_LOAD, seconds_per_timestep=1800)
    fresh_stsv, fresh_source = _wire_demand(fresh)
    iterated = _build_controller(XtpOperationMode.STANDBY_AND_OFF_LOAD, seconds_per_timestep=1800)
    iterated_stsv, iterated_source = _wire_demand(iterated)

    baseline = xtp.XTPControllerState(
        machine_state=saved_machine_state,
        command=xtp.XtpCommand(demand_to_system_in_kilowatt=7.0, power_from_battery_in_kilowatt=-1.0),
    )
    fresh.state_of_last_free_pass = baseline
    fresh.i_save_state()
    iterated.state_of_last_free_pass = baseline
    iterated.i_save_state()

    interfering_passes: list[tuple[float, bool]] = [
        (0.0, False),
        (400.0, False),
        (1000.0, False),
        (5000.0, False),
        (14000.0, False),
        (14000.0, True),
        (0.0, True),
    ]
    for raw_w, forced in interfering_passes:
        iterated.i_restore_state()
        iterated_stsv.values[iterated_source.global_index] = raw_w
        iterated.i_simulate(timestep=5, stsv=iterated_stsv, force_convergence=forced)

    probe_raw_w = 400.0
    fresh.i_restore_state()
    fresh_stsv.values[fresh_source.global_index] = probe_raw_w
    fresh.i_simulate(timestep=5, stsv=fresh_stsv, force_convergence=False)
    expected_outputs = _read_outputs(fresh, fresh_stsv)

    iterated.i_restore_state()
    iterated_stsv.values[iterated_source.global_index] = probe_raw_w
    iterated.i_simulate(timestep=5, stsv=iterated_stsv, force_convergence=False)
    actual_outputs = _read_outputs(iterated, iterated_stsv)

    assert actual_outputs == expected_outputs
    assert iterated.state_of_last_free_pass == fresh.state_of_last_free_pass
    assert iterated.state_at_step_start == baseline

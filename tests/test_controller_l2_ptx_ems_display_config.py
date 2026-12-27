"""Unit, config, state-machine, and iteration-safety tests for ``PTXController``.

Covers:
* Display-config default isolation, output channel naming (``PowerToBattery`` /
  ``EnergyToBattery``), config attribute naming, and legacy ``PtxOperationMode`` wire values.
* Config load-band validation (preserving ``standby_load=None`` passthrough for manufacturer-table
  rows while refusing ``None`` when instantiating ``PTXController``).
* Pure ``evaluate_load``, 4-state ``PtxMachineState`` transition table across all four
  ``PtxOperationMode`` laws, exact timer boundaries, 29-edge coverage check, and
  ``command_for_state`` output mapping.
* End-to-end ``i_simulate`` trajectories for every operating mode, resolution-independent
  ``EnergyToBattery`` integration, deterministic 5,000-step random-sweep invariants, and
  save/restore iteration safety across all states.
"""

from __future__ import annotations

import dataclasses
import json
import random
from typing import Any, ClassVar, NamedTuple, Set, Tuple, Type, Union

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components import controller_l2_ptx_energy_management_system as ptx
from hisim.components.controller_l2_ptx_energy_management_system import (
    PTXController,
    PTXControllerConfig,
    PtxOperationMode,
)
from hisim.config import ComponentID, DisplayConfig
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base

PtxStateKind = Union[ptx.PtxOperatingPhase, Type[ptx.PtxTimedStandby]]


def _state_kind(state: ptx.PtxMachineState) -> PtxStateKind:
    """Return the discrete kind of a PtX machine state, collapsing timed standby to its class."""
    if isinstance(state, ptx.PtxOperatingPhase):
        return state
    return type(state)


class _ControllerSetup(NamedTuple):
    """A wired-up PtX controller plus its ``SingleTimeStepValues`` buffer."""

    controller: PTXController
    stsv: cp.SingleTimeStepValues
    res_load_in_kilowatt: cp.ComponentOutput


class _StepOutputs(NamedTuple):
    """Published outputs read from ``stsv`` after one PtX controller step."""

    load_to_system_in_kilowatt: float
    power_to_battery_in_kilowatt: float
    energy_to_battery_in_kwh: float


def _make_config(
    operation_mode: PtxOperationMode = PtxOperationMode.NOMINAL_LOAD,
    *,
    nom_load: float = 100.0,
    min_load: float = 20.0,
    max_load: float = 100.0,
    standby_load: float = 10.0,
) -> PTXControllerConfig:
    """Return a valid ``PTXControllerConfig`` for instantiation."""
    return PTXControllerConfig(
        component_id=ComponentID(name="L2PtXController"),
        nom_load=nom_load,
        min_load=min_load,
        max_load=max_load,
        standby_load=standby_load,
        operation_mode=operation_mode,
    )


def _make_sim_params(seconds_per_timestep: int = 60) -> SimulationParameters:
    """Return a one-day ``SimulationParameters`` instance for fast unit runs."""
    return SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)


def _build_controller(
    operation_mode: PtxOperationMode = PtxOperationMode.STANDBY_AND_OFF_LOAD,
    *,
    seconds_per_timestep: int = 900,
    config: PTXControllerConfig | None = None,
) -> _ControllerSetup:
    """Build and wire a ``PTXController`` with a fake renewable load input in kW."""
    sim_params = _make_sim_params(seconds_per_timestep=seconds_per_timestep)
    if config is None:
        config = _make_config(operation_mode=operation_mode)
    controller = PTXController(my_simulation_parameters=sim_params, config=config)

    res_load = cp.ComponentOutput(
        "FakeRESLoad",
        PTXController.RESLoad,
        lt.LoadTypes.ELECTRICITY,
        lt.Units.KILOWATT,
        component_id=ComponentID("FakeRESLoad"),
    )
    controller.load_input.source_output = res_load

    components = [res_load, controller]
    number_of_outputs = fft.get_number_of_outputs(components)
    stsv = cp.SingleTimeStepValues(number_of_outputs)
    fft.add_global_index_of_components(components)
    return _ControllerSetup(controller=controller, stsv=stsv, res_load_in_kilowatt=res_load)


def _read_outputs(setup: _ControllerSetup) -> _StepOutputs:
    """Read all published outputs of ``PTXController`` from ``stsv``."""
    return _StepOutputs(
        load_to_system_in_kilowatt=setup.stsv.values[setup.controller.load_to_system.global_index],
        power_to_battery_in_kilowatt=setup.stsv.values[setup.controller.load_to_battery.global_index],
        energy_to_battery_in_kwh=setup.stsv.values[setup.controller.energy_to_battery.global_index],
    )


def _step_controller(
    setup: _ControllerSetup,
    res_load_in_kilowatt: float,
    timestep: int,
    *,
    force_convergence: bool = False,
) -> _StepOutputs:
    """Commit the previous step, restore, run one pass, and return published outputs."""
    setup.controller.i_save_state()
    setup.controller.i_restore_state()
    setup.stsv.values[setup.res_load_in_kilowatt.global_index] = res_load_in_kilowatt
    setup.controller.i_simulate(timestep, setup.stsv, force_convergence)
    return _read_outputs(setup)


class PtxStateMachineSpec:
    """Declared transition table and edges of ``PTXController.next_state``."""

    #: Timestep used in table rows, in s.
    DT_S: ClassVar[float] = 900.0
    #: Maximum battery-backed standby hold duration used in table rows, in s.
    MAX_STANDBY_S: ClassVar[float] = 3600.0
    #: Small offset to probe strict vs non-strict standby timeout boundaries, in s.
    EPS_S: ClassVar[float] = 1e-6

    #: All 29 valid ``(mode, from_kind, to_kind)`` edges for positive ``max_standby_time_in_seconds``.
    _NOM: ClassVar[PtxOperationMode] = PtxOperationMode.NOMINAL_LOAD
    _MIN: ClassVar[PtxOperationMode] = PtxOperationMode.MINIMUM_LOAD
    _SBY: ClassVar[PtxOperationMode] = PtxOperationMode.STANDBY_LOAD
    _SAO: ClassVar[PtxOperationMode] = PtxOperationMode.STANDBY_AND_OFF_LOAD
    _RUN: ClassVar[ptx.PtxOperatingPhase] = ptx.PtxOperatingPhase.RUNNING
    _STB: ClassVar[ptx.PtxOperatingPhase] = ptx.PtxOperatingPhase.STANDBY
    _OFF: ClassVar[ptx.PtxOperatingPhase] = ptx.PtxOperatingPhase.OFF
    _TIMED: ClassVar[Type[ptx.PtxTimedStandby]] = ptx.PtxTimedStandby
    _ACT: ClassVar[ptx.PtxLoadRegime] = ptx.PtxLoadRegime.ACTIVE_BAND
    _SBD: ClassVar[ptx.PtxLoadRegime] = ptx.PtxLoadRegime.STANDBY_BAND
    _BEL: ClassVar[ptx.PtxLoadRegime] = ptx.PtxLoadRegime.BELOW_STANDBY

    DECLARED_EDGES: ClassVar[Set[Tuple[PtxOperationMode, PtxStateKind, PtxStateKind]]] = {
        # NOMINAL_LOAD (4 edges)
        (_NOM, _RUN, _RUN),
        (_NOM, _STB, _RUN),
        (_NOM, _TIMED, _RUN),
        (_NOM, _OFF, _RUN),
        # MINIMUM_LOAD (4 edges)
        (_MIN, _RUN, _RUN),
        (_MIN, _STB, _RUN),
        (_MIN, _TIMED, _RUN),
        (_MIN, _OFF, _RUN),
        # STANDBY_LOAD (8 edges)
        (_SBY, _RUN, _RUN),
        (_SBY, _RUN, _STB),
        (_SBY, _STB, _RUN),
        (_SBY, _STB, _STB),
        (_SBY, _TIMED, _RUN),
        (_SBY, _TIMED, _STB),
        (_SBY, _OFF, _RUN),
        (_SBY, _OFF, _STB),
        # STANDBY_AND_OFF_LOAD (13 edges)
        (_SAO, _RUN, _RUN),
        (_SAO, _RUN, _STB),
        (_SAO, _RUN, _TIMED),
        (_SAO, _STB, _RUN),
        (_SAO, _STB, _STB),
        (_SAO, _STB, _TIMED),
        (_SAO, _TIMED, _RUN),
        (_SAO, _TIMED, _STB),
        (_SAO, _TIMED, _TIMED),
        (_SAO, _TIMED, _OFF),
        (_SAO, _OFF, _RUN),
        (_SAO, _OFF, _STB),
        (_SAO, _OFF, _OFF),
    }

    #: Rows: (operation_mode, previous_state, load_regime, expected_state, description).
    TRANSITIONS: ClassVar[
        Tuple[Tuple[PtxOperationMode, ptx.PtxMachineState, ptx.PtxLoadRegime, ptx.PtxMachineState, str], ...]
    ] = (
        # NOMINAL_LOAD
        (_NOM, _RUN, _ACT, _RUN, "nominal running stays running"),
        (_NOM, _STB, _BEL, _RUN, "nominal standby goes running"),
        (_NOM, _TIMED(900.0), _SBD, _RUN, "nominal timed standby goes running"),
        (_NOM, _OFF, _BEL, _RUN, "nominal off goes running"),
        # MINIMUM_LOAD
        (_MIN, _RUN, _ACT, _RUN, "minimum running stays running"),
        (_MIN, _STB, _BEL, _RUN, "minimum standby goes running"),
        (_MIN, _TIMED(900.0), _SBD, _RUN, "minimum timed standby goes running"),
        (_MIN, _OFF, _BEL, _RUN, "minimum off goes running"),
        # STANDBY_LOAD
        (_SBY, _RUN, _ACT, _RUN, "standby_load running stays running on active"),
        (_SBY, _RUN, _SBD, _STB, "standby_load running enters standby on standby_band"),
        (_SBY, _RUN, _BEL, _STB, "standby_load running enters standby on below_standby"),
        (_SBY, _STB, _ACT, _RUN, "standby_load standby enters running on active"),
        (_SBY, _STB, _BEL, _STB, "standby_load standby stays standby on below_standby"),
        (_SBY, _TIMED(1800.0), _ACT, _RUN, "standby_load timed enters running on active"),
        (_SBY, _TIMED(1800.0), _BEL, _STB, "standby_load timed enters timerless standby"),
        (_SBY, _OFF, _ACT, _RUN, "standby_load off enters running on active"),
        (_SBY, _OFF, _SBD, _STB, "standby_load off enters standby on standby_band"),
        # STANDBY_AND_OFF_LOAD: RUNNING
        (_SAO, _RUN, _ACT, _RUN, "sao running stays running"),
        (_SAO, _RUN, _SBD, _STB, "sao running enters timerless standby"),
        (_SAO, _RUN, _BEL, _TIMED(DT_S), "sao running starts timed standby"),
        # STANDBY_AND_OFF_LOAD: STANDBY
        (_SAO, _STB, _ACT, _RUN, "sao standby enters running"),
        (_SAO, _STB, _SBD, _STB, "sao standby stays timerless standby"),
        (_SAO, _STB, _BEL, _TIMED(DT_S), "sao standby starts timed standby"),
        # STANDBY_AND_OFF_LOAD: PtxTimedStandby
        (_SAO, _TIMED(1800.0), _ACT, _RUN, "sao timed resets to running"),
        (_SAO, _TIMED(1800.0), _SBD, _STB, "sao timed resets to standby"),
        (_SAO, _TIMED(0.0), _BEL, _TIMED(DT_S), "sao timed advances from zero"),
        (_SAO, _TIMED(MAX_STANDBY_S - EPS_S), _BEL, _TIMED(MAX_STANDBY_S - EPS_S + DT_S), "sao timed advances just below limit"),
        (_SAO, _TIMED(MAX_STANDBY_S), _BEL, _OFF, "sao timed switches off at exact limit"),
        (_SAO, _TIMED(MAX_STANDBY_S + EPS_S), _BEL, _OFF, "sao timed switches off above limit"),
        # STANDBY_AND_OFF_LOAD: OFF
        (_SAO, _OFF, _ACT, _RUN, "sao off wakes to running"),
        (_SAO, _OFF, _SBD, _STB, "sao off wakes to standby"),
        (_SAO, _OFF, _BEL, _OFF, "sao off stays off"),
    )


# ---------------------------------------------------------------------------
# Display config, channel naming, and config wire-format tests
# ---------------------------------------------------------------------------


def test_default_display_config_is_independent_per_instance() -> None:
    """Two default-constructed controllers must not share a DisplayConfig."""
    config = _make_config()
    sim_params = _make_sim_params()

    first = PTXController(my_simulation_parameters=sim_params, config=config)
    second = PTXController(my_simulation_parameters=sim_params, config=config)

    # Per KB-3284: rely on identity, not equality, to catch shared references.
    assert first.my_display_config is not second.my_display_config
    assert isinstance(first.my_display_config, DisplayConfig)
    assert isinstance(second.my_display_config, DisplayConfig)


def test_default_display_config_mutation_does_not_propagate() -> None:
    """Mutating one instance's display config must not affect another."""
    config = _make_config()
    sim_params = _make_sim_params()

    first = PTXController(my_simulation_parameters=sim_params, config=config)
    second = PTXController(my_simulation_parameters=sim_params, config=config)

    first.my_display_config.pretty_name = "first"

    assert second.my_display_config.pretty_name is None


def test_explicit_display_config_is_respected() -> None:
    """An explicitly passed DisplayConfig is used as-is."""
    config = _make_config()
    sim_params = _make_sim_params()
    explicit = DisplayConfig(pretty_name="custom")

    controller = PTXController(
        my_simulation_parameters=sim_params,
        config=config,
        my_display_config=explicit,
    )

    assert controller.my_display_config is explicit


def test_output_channel_names_use_battery_not_third() -> None:
    """PowerToBattery/EnergyToBattery replace the misleading PowerToThird/EnergyToThird."""
    assert PTXController.PowerToBattery == "PowerToBattery"
    assert PTXController.EnergyToBattery == "EnergyToBattery"
    # Old misleading names must no longer exist as class attributes.
    assert not hasattr(PTXController, "PowerToThird")
    assert not hasattr(PTXController, "EnergyToThird")


def test_output_channels_registered_with_renamed_field_names() -> None:
    """The output channel objects must carry the renamed field names."""
    config = _make_config()
    sim_params = _make_sim_params()
    controller = PTXController(my_simulation_parameters=sim_params, config=config)

    assert controller.load_to_battery.field_name == "PowerToBattery"
    assert controller.energy_to_battery.field_name == "EnergyToBattery"


def test_ptx_controller_config_attribute_name() -> None:
    """The config is stored as self.ptx_controller_config (not ptxcontrollerconfig)."""
    config = _make_config()
    sim_params = _make_sim_params()
    controller = PTXController(my_simulation_parameters=sim_params, config=config)

    assert controller.ptx_controller_config is config
    assert not hasattr(controller, "ptxcontrollerconfig")
    # write_to_report delegates to the config, so it must still work after the rename.
    assert controller.write_to_report() == config.get_string_dict()


def test_operation_mode_round_trips_as_the_legacy_string() -> None:
    """The enum-typed operation mode keeps the pre-enum wire value.

    ``operation_mode`` used to be a free-text ``str``, and configs already on disk
    spell the mode as ``"NominalLoad"`` and friends. Those literal strings are written
    out here rather than read back off the enum, so the test pins the wire contract
    instead of pinning the enum against itself: every one of them must still decode,
    and the enum must offer exactly them and nothing else.
    """
    config = _make_config()
    legacy_wire_values = ("NominalLoad", "MinimumLoad", "StandbyLoad", "StandbyandOffLoad")

    assert json.loads(config.to_json())["operation_mode"] == "NominalLoad"

    for wire_value in legacy_wire_values:
        payload = json.loads(config.to_json())
        payload["operation_mode"] = wire_value
        assert PTXControllerConfig.from_dict(payload).operation_mode.value == wire_value
        assert PTXControllerConfig.from_json(json.dumps(payload)).operation_mode.value == wire_value

    assert {mode.value for mode in PtxOperationMode} == set(legacy_wire_values)


def test_a_mode_that_names_nothing_is_refused_where_it_is_written() -> None:
    """A misspelt mode is refused by the config, not carried into the control law.

    The mode arrives from a JSON or YAML file, where the type checker cannot see it,
    which is why the misspelling below is typed ``Any``. Before the enum such a value
    never raised: it fell through the ``if``/``elif`` chain into a catch-all that
    quietly followed the load, so the controller ran a law nobody had asked for.
    """
    misspelt_mode: Any = "NominalLoadd"

    with pytest.raises(ValueError) as raised:
        PTXControllerConfig(
            component_id=ComponentID(name="L2PtXController"),
            nom_load=100.0,
            min_load=20.0,
            max_load=100.0,
            standby_load=10.0,
            operation_mode=misspelt_mode,
        )

    message = str(raised.value)
    assert "NominalLoadd" in message
    assert all(mode.value in message for mode in PtxOperationMode)


def test_the_report_names_the_operation_mode_by_its_value() -> None:
    """The report line carries the mode as written, not as ``PtxOperationMode.NOMINAL_LOAD``."""
    assert "Operation mode: NominalLoad" in _make_config().get_string_dict()


def test_replacing_the_mode_with_its_wire_string_yields_the_member() -> None:
    """``dataclasses.replace`` runs ``__post_init__``, so a string becomes the member.

    ``replace`` is how a config is edited in place in a setup, and a mode handed to it
    can come from a file just as the constructor's can, hence the ``Any`` annotation.
    """
    wire_value: Any = "StandbyLoad"

    replaced = dataclasses.replace(_make_config(), operation_mode=wire_value)

    assert replaced.operation_mode is PtxOperationMode.STANDBY_LOAD


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"nom_load": 0.0}, "nom_load"),
        ({"nom_load": -10.0}, "nom_load"),
        ({"min_load": -1.0}, "min_load"),
        ({"standby_load": -1.0}, "standby_load"),
        ({"min_load": 5.0, "standby_load": 10.0}, "min_load"),
        ({"max_load": 15.0, "min_load": 20.0}, "max_load"),
    ],
)
def test_config_rejects_invalid_load_band(kwargs: dict[str, float], match: str) -> None:
    """Catches invalid PtX load bands that would create inverted thresholds or non-positive nominal load."""
    params: dict[str, Any] = {
        "component_id": ComponentID(name="BadPtxConfig"),
        "nom_load": 100.0,
        "min_load": 20.0,
        "max_load": 100.0,
        "standby_load": 10.0,
        "operation_mode": PtxOperationMode.NOMINAL_LOAD,
    }
    params.update(kwargs)
    with pytest.raises(ValueError, match=match):
        PTXControllerConfig(**params)


def test_controller_refuses_null_standby_load_while_config_allows_passthrough() -> None:
    """Catches silent TypeError during simulation if a manufacturer row with ``standby_load=None`` is instantiated."""
    null_standby: Any = None
    config = PTXControllerConfig(
        component_id=ComponentID(name="NullStandbyPtx"),
        nom_load=100.0,
        min_load=20.0,
        max_load=100.0,
        standby_load=null_standby,
        operation_mode=PtxOperationMode.STANDBY_LOAD,
    )
    standby_value: Any = config.standby_load
    assert standby_value is None
    with pytest.raises(ValueError, match="standby_load"):
        PTXController(my_simulation_parameters=_make_sim_params(), config=config)


def test_legacy_implicit_state_attributes_are_removed() -> None:
    """Catches reintroduction of dead stringly-typed state, unused flags, or manual ``*_previous`` mirrors."""
    controller = PTXController(my_simulation_parameters=_make_sim_params(), config=_make_config())
    for removed in (
        "system_state",
        "system_state_previous",
        "threshold_exceeded",
        "threshold_exceeded_previous",
        "standby_time_count",
        "standby_time_count_previous",
        "total_energy_to_battery",
        "total_energy_to_battery_previous",
    ):
        assert not hasattr(controller, removed), removed
    assert controller.state_of_last_free_pass == ptx.PTXControllerState(
        machine_state=ptx.PtxOperatingPhase.STANDBY,
        command=ptx.PtxCommand(load_to_system_in_kilowatt=0.0, power_to_battery_in_kilowatt=0.0),
        total_energy_to_battery_in_kwh=0.0,
    )
    assert controller.state_at_step_start == controller.state_of_last_free_pass


# ---------------------------------------------------------------------------
# Pure state-machine functions: evaluate_load, next_state, command_for_state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "res_kw", "expected_regime", "expected_running_kw"),
    [
        (PtxOperationMode.NOMINAL_LOAD, -5.0, ptx.PtxLoadRegime.BELOW_STANDBY, 80.0),
        (PtxOperationMode.NOMINAL_LOAD, 0.0, ptx.PtxLoadRegime.BELOW_STANDBY, 80.0),
        (PtxOperationMode.NOMINAL_LOAD, 10.0, ptx.PtxLoadRegime.STANDBY_BAND, 80.0),
        (PtxOperationMode.NOMINAL_LOAD, 20.0, ptx.PtxLoadRegime.ACTIVE_BAND, 80.0),
        (PtxOperationMode.NOMINAL_LOAD, 150.0, ptx.PtxLoadRegime.ACTIVE_BAND, 80.0),
        (PtxOperationMode.MINIMUM_LOAD, 5.0, ptx.PtxLoadRegime.BELOW_STANDBY, 20.0),
        (PtxOperationMode.MINIMUM_LOAD, 15.0, ptx.PtxLoadRegime.STANDBY_BAND, 20.0),
        (PtxOperationMode.MINIMUM_LOAD, 20.0, ptx.PtxLoadRegime.ACTIVE_BAND, 20.0),
        (PtxOperationMode.MINIMUM_LOAD, 65.0, ptx.PtxLoadRegime.ACTIVE_BAND, 65.0),
        (PtxOperationMode.MINIMUM_LOAD, 100.0, ptx.PtxLoadRegime.ACTIVE_BAND, 100.0),
        (PtxOperationMode.MINIMUM_LOAD, 130.0, ptx.PtxLoadRegime.ACTIVE_BAND, 100.0),
        (PtxOperationMode.STANDBY_LOAD, 9.999, ptx.PtxLoadRegime.BELOW_STANDBY, 20.0),
        (PtxOperationMode.STANDBY_LOAD, 10.0, ptx.PtxLoadRegime.STANDBY_BAND, 20.0),
        (PtxOperationMode.STANDBY_LOAD, 19.999, ptx.PtxLoadRegime.STANDBY_BAND, 20.0),
        (PtxOperationMode.STANDBY_LOAD, 20.0, ptx.PtxLoadRegime.ACTIVE_BAND, 20.0),
        (PtxOperationMode.STANDBY_AND_OFF_LOAD, 100.001, ptx.PtxLoadRegime.ACTIVE_BAND, 100.0),
    ],
)
def test_evaluate_load_classifies_regimes_and_clamps_running_load(
    mode: PtxOperationMode,
    res_kw: float,
    expected_regime: ptx.PtxLoadRegime,
    expected_running_kw: float,
) -> None:
    """Catches wrong band boundaries or clamping in ``PTXController.evaluate_load``."""
    ev = PTXController.evaluate_load(
        operation_mode=mode,
        res_load_in_kilowatt=res_kw,
        nom_load_in_kilowatt=80.0,
        min_load_in_kilowatt=20.0,
        max_load_in_kilowatt=100.0,
        standby_load_in_kilowatt=10.0,
    )
    assert ev.load_regime is expected_regime
    assert ev.running_load_in_kilowatt == pytest.approx(expected_running_kw, abs=1e-12)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"nom_load_in_kilowatt": 0.0}, "nom_load_in_kilowatt"),
        ({"nom_load_in_kilowatt": -1.0}, "nom_load_in_kilowatt"),
        ({"standby_load_in_kilowatt": -1.0}, "standby_load_in_kilowatt"),
        ({"min_load_in_kilowatt": 5.0, "standby_load_in_kilowatt": 10.0}, "min_load_in_kilowatt"),
        ({"max_load_in_kilowatt": 15.0, "min_load_in_kilowatt": 20.0}, "max_load_in_kilowatt"),
    ],
)
def test_evaluate_load_rejects_invalid_thresholds(kwargs: dict[str, float], match: str) -> None:
    """Catches silent acceptance of invalid load thresholds in ``PTXController.evaluate_load``."""
    base: dict[str, Any] = {
        "operation_mode": PtxOperationMode.STANDBY_AND_OFF_LOAD,
        "res_load_in_kilowatt": 50.0,
        "nom_load_in_kilowatt": 100.0,
        "min_load_in_kilowatt": 20.0,
        "max_load_in_kilowatt": 100.0,
        "standby_load_in_kilowatt": 10.0,
    }
    base.update(kwargs)
    with pytest.raises(ValueError, match=match):
        PTXController.evaluate_load(**base)


@pytest.mark.parametrize(
    ("operation_mode", "previous_state", "load_regime", "expected_state"),
    [row[:4] for row in PtxStateMachineSpec.TRANSITIONS],
    ids=[row[4] for row in PtxStateMachineSpec.TRANSITIONS],
)
def test_next_state_matches_every_declared_transition_and_boundary(
    operation_mode: PtxOperationMode,
    previous_state: ptx.PtxMachineState,
    load_regime: ptx.PtxLoadRegime,
    expected_state: ptx.PtxMachineState,
) -> None:
    """Catches any wrong state transition or timer boundary error in ``PTXController.next_state``."""
    result = PTXController.next_state(
        previous_state=previous_state,
        operation_mode=operation_mode,
        load_regime=load_regime,
        seconds_per_timestep=PtxStateMachineSpec.DT_S,
        max_standby_time_in_seconds=PtxStateMachineSpec.MAX_STANDBY_S,
    )
    assert type(result) is type(expected_state)
    if isinstance(result, ptx.PtxTimedStandby) and isinstance(expected_state, ptx.PtxTimedStandby):
        assert result.elapsed_standby_time_in_seconds == pytest.approx(
            expected_state.elapsed_standby_time_in_seconds, abs=1e-12
        )
    else:
        assert result == expected_state


def test_transition_table_covers_every_declared_edge_and_takes_no_undeclared_edge() -> None:
    """Catches a dead declared transition or an undeclared edge taken by ``PTXController.next_state``."""
    taken: Set[Tuple[PtxOperationMode, PtxStateKind, PtxStateKind]] = set()
    for mode, prev_state, regime, expected_state, _ in PtxStateMachineSpec.TRANSITIONS:
        result = PTXController.next_state(
            previous_state=prev_state,
            operation_mode=mode,
            load_regime=regime,
            seconds_per_timestep=PtxStateMachineSpec.DT_S,
            max_standby_time_in_seconds=PtxStateMachineSpec.MAX_STANDBY_S,
        )
        assert _state_kind(result) == _state_kind(expected_state)
        taken.add((mode, _state_kind(prev_state), _state_kind(result)))
    assert len(PtxStateMachineSpec.DECLARED_EDGES) == 29
    assert taken == PtxStateMachineSpec.DECLARED_EDGES


def test_next_state_switches_off_immediately_when_max_standby_time_is_zero() -> None:
    """Catches a wrong boundary check when ``max_standby_time_in_seconds == 0.0``."""
    for start_state in (ptx.PtxOperatingPhase.RUNNING, ptx.PtxOperatingPhase.STANDBY):
        result = PTXController.next_state(
            previous_state=start_state,
            operation_mode=PtxOperationMode.STANDBY_AND_OFF_LOAD,
            load_regime=ptx.PtxLoadRegime.BELOW_STANDBY,
            seconds_per_timestep=60.0,
            max_standby_time_in_seconds=0.0,
        )
        assert result is ptx.PtxOperatingPhase.OFF


@pytest.mark.parametrize(
    ("previous_state", "dt_s", "max_standby_s", "match"),
    [
        (ptx.PtxOperatingPhase.STANDBY, 0.0, 3600.0, "seconds_per_timestep"),
        (ptx.PtxOperatingPhase.STANDBY, -60.0, 3600.0, "seconds_per_timestep"),
        (ptx.PtxOperatingPhase.STANDBY, 60.0, -1.0, "max_standby_time_in_seconds"),
        (ptx.PtxTimedStandby(-1.0), 60.0, 3600.0, "elapsed_standby_time_in_seconds"),
    ],
)
def test_next_state_rejects_invalid_timing_arguments(
    previous_state: ptx.PtxMachineState,
    dt_s: float,
    max_standby_s: float,
    match: str,
) -> None:
    """Catches silent acceptance of non-positive timestep or negative standby durations."""
    with pytest.raises(ValueError, match=match):
        PTXController.next_state(
            previous_state=previous_state,
            operation_mode=PtxOperationMode.STANDBY_AND_OFF_LOAD,
            load_regime=ptx.PtxLoadRegime.BELOW_STANDBY,
            seconds_per_timestep=dt_s,
            max_standby_time_in_seconds=max_standby_s,
        )


@pytest.mark.parametrize(
    ("machine_state", "res_kw", "running_kw", "standby_kw", "expected_sys_kw", "expected_bat_kw"),
    [
        (ptx.PtxOperatingPhase.RUNNING, 120.0, 100.0, 10.0, 100.0, 20.0),
        (ptx.PtxOperatingPhase.RUNNING, 60.0, 60.0, 10.0, 60.0, 0.0),
        (ptx.PtxOperatingPhase.RUNNING, 5.0, 20.0, 10.0, 20.0, -15.0),
        (ptx.PtxOperatingPhase.STANDBY, 15.0, 20.0, 10.0, 10.0, 5.0),
        (ptx.PtxTimedStandby(900.0), 4.0, 20.0, 10.0, 10.0, -6.0),
        (ptx.PtxOperatingPhase.OFF, 4.0, 20.0, 10.0, 0.0, 0.0),
    ],
)
def test_command_for_state_maps_every_machine_state(
    machine_state: ptx.PtxMachineState,
    res_kw: float,
    running_kw: float,
    standby_kw: float,
    expected_sys_kw: float,
    expected_bat_kw: float,
) -> None:
    """Catches wrong plant or battery power split for any of the four PtX machine states."""
    cmd = PTXController.command_for_state(
        machine_state=machine_state,
        res_load_in_kilowatt=res_kw,
        running_load_in_kilowatt=running_kw,
        standby_load_in_kilowatt=standby_kw,
    )
    assert cmd.load_to_system_in_kilowatt == pytest.approx(expected_sys_kw, abs=1e-12)
    assert cmd.power_to_battery_in_kilowatt == pytest.approx(expected_bat_kw, abs=1e-12)


# ---------------------------------------------------------------------------
# End-to-end i_simulate trajectories, energy integration & random sweep
# ---------------------------------------------------------------------------


def test_nominal_load_mode_holds_nominal_load_and_integrates_battery_energy() -> None:
    """Catches broken power split or energy integration in ``NOMINAL_LOAD`` mode."""
    setup = _build_controller(PtxOperationMode.NOMINAL_LOAD, seconds_per_timestep=1800)

    step0 = _step_controller(setup, 140.0, timestep=0)
    assert setup.controller.state_of_last_free_pass.machine_state is ptx.PtxOperatingPhase.RUNNING
    assert step0.load_to_system_in_kilowatt == pytest.approx(100.0, abs=1e-12)
    assert step0.power_to_battery_in_kilowatt == pytest.approx(40.0, abs=1e-12)
    assert step0.energy_to_battery_in_kwh == pytest.approx(20.0, abs=1e-12)

    step1 = _step_controller(setup, 30.0, timestep=1)
    assert setup.controller.state_of_last_free_pass.machine_state is ptx.PtxOperatingPhase.RUNNING
    assert step1.load_to_system_in_kilowatt == pytest.approx(100.0, abs=1e-12)
    assert step1.power_to_battery_in_kilowatt == pytest.approx(-70.0, abs=1e-12)
    assert step1.energy_to_battery_in_kwh == pytest.approx(-15.0, abs=1e-12)


def test_minimum_load_mode_clamps_to_min_and_max_band() -> None:
    """Catches wrong clamping below ``min_load``, inside ``[min, max]``, or above ``max_load``."""
    setup = _build_controller(PtxOperationMode.MINIMUM_LOAD, seconds_per_timestep=900)

    below = _step_controller(setup, 5.0, timestep=0)
    assert below.load_to_system_in_kilowatt == pytest.approx(20.0, abs=1e-12)
    assert below.power_to_battery_in_kilowatt == pytest.approx(-15.0, abs=1e-12)

    inside = _step_controller(setup, 55.0, timestep=1)
    assert inside.load_to_system_in_kilowatt == pytest.approx(55.0, abs=1e-12)
    assert inside.power_to_battery_in_kilowatt == pytest.approx(0.0, abs=1e-12)

    above = _step_controller(setup, 130.0, timestep=2)
    assert above.load_to_system_in_kilowatt == pytest.approx(100.0, abs=1e-12)
    assert above.power_to_battery_in_kilowatt == pytest.approx(30.0, abs=1e-12)


def test_standby_load_mode_holds_standby_indefinitely_without_switching_off() -> None:
    """Catches ``STANDBY_LOAD`` erroneously timing out into ``OFF`` after 3600 s."""
    setup = _build_controller(PtxOperationMode.STANDBY_LOAD, seconds_per_timestep=900)

    # 8 steps * 900 s = 7200 s (> 3600 s): must stay in timerless STANDBY and never switch OFF.
    for step in range(8):
        out = _step_controller(setup, 2.0, timestep=step)
        assert setup.controller.state_of_last_free_pass.machine_state is ptx.PtxOperatingPhase.STANDBY
        assert out.load_to_system_in_kilowatt == pytest.approx(10.0, abs=1e-12)
        assert out.power_to_battery_in_kilowatt == pytest.approx(-8.0, abs=1e-12)


def test_standby_and_off_load_full_timeout_recovery_and_timer_discard_trajectory() -> None:
    """Catches wrong timeout count, failure to wake from OFF, or a stale timer surviving recovery."""
    # dt = 900 s, max standby = 3600 s -> 4 steps in PtxTimedStandby (900, 1800, 2700, 3600), OFF on step 4.
    setup = _build_controller(PtxOperationMode.STANDBY_AND_OFF_LOAD, seconds_per_timestep=900)

    expected_sequence: list[tuple[float, ptx.PtxMachineState, float, float]] = [
        # (res_load_kw, expected_state, expected_system_kw, expected_battery_kw)
        (4.0, ptx.PtxTimedStandby(900.0), 10.0, -6.0),
        (4.0, ptx.PtxTimedStandby(1800.0), 10.0, -6.0),
        (4.0, ptx.PtxTimedStandby(2700.0), 10.0, -6.0),
        (4.0, ptx.PtxTimedStandby(3600.0), 10.0, -6.0),
        (4.0, ptx.PtxOperatingPhase.OFF, 0.0, 0.0),
        (0.0, ptx.PtxOperatingPhase.OFF, 0.0, 0.0),
        # Recover into STANDBY_BAND [10, 20): wakes to timerless STANDBY and discards timer.
        (14.0, ptx.PtxOperatingPhase.STANDBY, 10.0, 4.0),
        # Dropping below standby again must start a fresh 3600 s countdown (900 s, not OFF).
        (3.0, ptx.PtxTimedStandby(900.0), 10.0, -7.0),
        # Recover into ACTIVE_BAND [20, 100]: resets timer structurally.
        (60.0, ptx.PtxOperatingPhase.RUNNING, 60.0, 0.0),
        (125.0, ptx.PtxOperatingPhase.RUNNING, 100.0, 25.0),
        # Next low-load spell starts fresh from 900 s.
        (2.0, ptx.PtxTimedStandby(900.0), 10.0, -8.0),
    ]
    for step, (res_kw, exp_state, exp_sys_kw, exp_bat_kw) in enumerate(expected_sequence):
        out = _step_controller(setup, res_kw, timestep=step)
        assert setup.controller.state_of_last_free_pass.machine_state == exp_state
        assert out.load_to_system_in_kilowatt == pytest.approx(exp_sys_kw, abs=1e-12)
        assert out.power_to_battery_in_kilowatt == pytest.approx(exp_bat_kw, abs=1e-12)


def test_seeded_random_sweep_preserves_ptx_state_machine_invariants() -> None:
    """Catches invariant violations across 5,000 deterministic pseudo-random PtX steps."""
    rng = random.Random(20261227)
    nom_kw = 80.0
    min_kw = 20.0
    max_kw = 100.0
    standby_kw = 10.0

    for mode in PtxOperationMode:
        state: ptx.PtxMachineState = ptx.PtxOperatingPhase.STANDBY
        for _ in range(1250):
            dt_s = rng.choice([60.0, 300.0, 900.0, 1800.0, 3600.0])
            max_standby_s = rng.choice([600.0, 1800.0, 3600.0])
            res_kw = rng.choice([0.0, 5.0, standby_kw, 15.0, min_kw, 60.0, max_kw, 130.0, rng.uniform(0.0, 140.0)])

            ev = PTXController.evaluate_load(
                operation_mode=mode,
                res_load_in_kilowatt=res_kw,
                nom_load_in_kilowatt=nom_kw,
                min_load_in_kilowatt=min_kw,
                max_load_in_kilowatt=max_kw,
                standby_load_in_kilowatt=standby_kw,
            )
            nxt = PTXController.next_state(
                previous_state=state,
                operation_mode=mode,
                load_regime=ev.load_regime,
                seconds_per_timestep=dt_s,
                max_standby_time_in_seconds=max_standby_s,
            )

            # Invariant 1: every edge taken is declared.
            assert (mode, _state_kind(state), _state_kind(nxt)) in PtxStateMachineSpec.DECLARED_EDGES

            # Invariant 2: timed standby only occurs in STANDBY_AND_OFF_LOAD with positive elapsed time.
            if isinstance(nxt, ptx.PtxTimedStandby):
                assert mode is PtxOperationMode.STANDBY_AND_OFF_LOAD
                assert nxt.elapsed_standby_time_in_seconds > 0.0
            else:
                assert isinstance(nxt, ptx.PtxOperatingPhase)

            # Invariant 3: OFF only occurs in STANDBY_AND_OFF_LOAD.
            if nxt is ptx.PtxOperatingPhase.OFF:
                assert mode is PtxOperationMode.STANDBY_AND_OFF_LOAD

            # Invariant 4: power balance holds for every non-OFF state, and OFF emits (0, 0).
            cmd = PTXController.command_for_state(
                machine_state=nxt,
                res_load_in_kilowatt=res_kw,
                running_load_in_kilowatt=ev.running_load_in_kilowatt,
                standby_load_in_kilowatt=standby_kw,
            )
            if nxt is ptx.PtxOperatingPhase.OFF:
                assert cmd.load_to_system_in_kilowatt == 0.0
                assert cmd.power_to_battery_in_kilowatt == 0.0
            else:
                assert cmd.load_to_system_in_kilowatt + cmd.power_to_battery_in_kilowatt == pytest.approx(
                    res_kw, abs=1e-12
                )

            state = nxt


# ---------------------------------------------------------------------------
# Save / restore iteration safety across all states
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "saved_machine_state",
    [
        ptx.PtxOperatingPhase.RUNNING,
        ptx.PtxOperatingPhase.STANDBY,
        ptx.PtxTimedStandby(1800.0),
        ptx.PtxTimedStandby(3600.0),
        ptx.PtxOperatingPhase.OFF,
    ],
    ids=[
        "RUNNING",
        "STANDBY",
        "PtxTimedStandby(1800s)",
        "PtxTimedStandby(3600s)",
        "OFF",
    ],
)
def test_save_restore_iteration_safety_across_all_states(
    saved_machine_state: ptx.PtxMachineState,
) -> None:
    """Catches pass-to-pass state, standby-timer, or battery-energy leakage across iterations."""
    fresh = _build_controller(PtxOperationMode.STANDBY_AND_OFF_LOAD, seconds_per_timestep=900)
    iterated = _build_controller(PtxOperationMode.STANDBY_AND_OFF_LOAD, seconds_per_timestep=900)

    baseline = ptx.PTXControllerState(
        machine_state=saved_machine_state,
        command=ptx.PtxCommand(load_to_system_in_kilowatt=37.0, power_to_battery_in_kilowatt=5.0),
        total_energy_to_battery_in_kwh=12.5,
    )
    fresh.controller.state_of_last_free_pass = baseline
    fresh.controller.i_save_state()
    iterated.controller.state_of_last_free_pass = baseline
    iterated.controller.i_save_state()

    interfering_passes: list[tuple[float, bool]] = [
        (0.0, False),
        (5.0, False),
        (15.0, False),
        (60.0, False),
        (140.0, False),
        (140.0, True),
        (0.0, True),
    ]
    for res_kw, forced in interfering_passes:
        iterated.controller.i_restore_state()
        iterated.stsv.values[iterated.res_load_in_kilowatt.global_index] = res_kw
        iterated.controller.i_simulate(5, iterated.stsv, forced)

    probe_res_kw = 4.0
    fresh.controller.i_restore_state()
    fresh.stsv.values[fresh.res_load_in_kilowatt.global_index] = probe_res_kw
    fresh.controller.i_simulate(5, fresh.stsv, False)
    expected_outputs = _read_outputs(fresh)

    iterated.controller.i_restore_state()
    iterated.stsv.values[iterated.res_load_in_kilowatt.global_index] = probe_res_kw
    iterated.controller.i_simulate(5, iterated.stsv, False)
    actual_outputs = _read_outputs(iterated)

    assert actual_outputs == expected_outputs
    assert iterated.controller.state_of_last_free_pass == fresh.controller.state_of_last_free_pass
    assert iterated.controller.state_at_step_start == baseline

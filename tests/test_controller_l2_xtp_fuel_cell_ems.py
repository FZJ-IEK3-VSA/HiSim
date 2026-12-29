"""Tests of ``XTPController``: what its configuration refuses, each rule of its decision, and whole runs of steps."""

from __future__ import annotations

import json
import math
from typing import Any, ClassVar

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l2_xtp_fuel_cell_ems import (
    XTPController,
    XTPControllerConfig,
    XtpDemandRegime as Regime,
    XtpMachineState,
    XtpOperatingPhase as Phase,
    XtpOperationMode as Mode,
    XtpTimedStandby as Timed,
)
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class Cell:
    """An XtP controller with 1 kW in standby, the demand it is given and the steps it runs."""

    def __init__(self, mode: Mode, seconds_per_timestep: int = 900, standby_operation_time_in_seconds: float = 1800.0) -> None:
        """Build the controller and wire a source of demand to it."""
        self.controller = XTPController(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep),
            config=XTPControllerConfig(
                ComponentID("Xtp"), standby_load=1.0, operation_mode=mode, standby_operation_time_in_seconds=standby_operation_time_in_seconds
            ),
        )
        self.demand = cp.ComponentOutput("Source", "Demand", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, component_id=ComponentID("Source"))
        self.controller.demand_input.source_output = self.demand
        components = [self.demand, self.controller]
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs(components))
        fft.add_global_index_of_components(components)

    def step(self, *demands_in_watt: float) -> tuple[float, float]:
        """Run one step with a pass for each demand; return the kW asked of the cell and the W exchanged with the battery."""
        self.controller.i_save_state()
        for demand_in_watt in demands_in_watt:
            self.controller.i_restore_state()
            self.stsv.values[self.demand.global_index] = demand_in_watt
            self.controller.i_simulate(0, self.stsv, False)
        return (
            float(self.stsv.values[self.controller.demand_to_system.global_index]),
            float(self.stsv.values[self.controller.load_from_battery.global_index]),
        )


def test_two_controllers_do_not_share_their_display_config() -> None:
    """Catches one default ``DisplayConfig`` for all controllers, so that naming one names every other."""
    first, second = Cell(Mode.STANDBY_LOAD).controller, Cell(Mode.STANDBY_LOAD).controller
    first.my_display_config.pretty_name = "first"
    assert second.my_display_config.pretty_name is None


@pytest.mark.parametrize(("written", "mode"), [("StandbyLoad", Mode.STANDBY_LOAD), ("StandbyandOffLoad", Mode.STANDBY_AND_OFF_LOAD)])
def test_a_written_mode_is_read_and_written_back(written: str, mode: Mode) -> None:
    """Catches a renamed mode, which files already written could not be read with."""
    preset = json.loads(XTPControllerConfig.preset_standard("Xtp").to_json())
    config = XTPControllerConfig.from_dict({**preset, "operation_mode": written})
    assert config.operation_mode is mode
    assert json.loads(config.to_json())["operation_mode"] == written


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"operation_mode": "StandbyLoadd"}, "StandbyLoadd.*StandbyandOffLoad", id="unknown mode"),
        pytest.param({"standby_load": 0.0}, "standby_load must be above 0 kW", id="no standby output"),
        pytest.param({"standby_load": math.nan}, "standby_load must be above 0 kW", id="standby output not a number"),
        pytest.param({"standby_load": math.inf}, "standby_load must be above 0 kW", id="infinite standby output"),
        pytest.param({"standby_operation_time_in_seconds": -1.0}, "at least 0 s", id="negative standby time"),
        pytest.param({"standby_operation_time_in_seconds": math.nan}, "at least 0 s", id="standby time not a number"),
    ],
)
def test_impossible_values_are_refused_when_made_and_when_changed_later(changes: dict[str, Any], message: str) -> None:
    """Catches a cell that cannot be, whether it is written so or changed before the controller is built."""
    with pytest.raises(ValueError, match=message):
        XTPControllerConfig(ComponentID("Xtp"), **changes)

    config = XTPControllerConfig.preset_standard("Xtp")
    for name, value in changes.items():
        setattr(config, name, value)
    with pytest.raises(ValueError, match=message):
        XTPController(my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config=config)


@pytest.mark.parametrize(
    ("demand_in_kilowatt", "expected"),
    [(0.0, Regime.BELOW_STANDBY), (0.999, Regime.BELOW_STANDBY), (1.0, Regime.AT_OR_ABOVE_STANDBY), (15.0, Regime.AT_OR_ABOVE_STANDBY)],
)
def test_the_demand_reaches_the_standby_output_or_not(demand_in_kilowatt: float, expected: Regime) -> None:
    """Catches a shifted border between running and standby."""
    assert XTPController.classify_demand(demand_in_kilowatt=demand_in_kilowatt, standby_load_in_kilowatt=1.0) is expected


class Transitions:
    """What the cell does next, written by hand for steps of 900 s and a standby of 7200 s."""

    #: What the cell did in the step before, in the order of the columns of :attr:`TABLE`.
    BEFORE: ClassVar[tuple[XtpMachineState, ...]] = (Phase.RUNNING, Phase.STANDBY, Timed(1800.0), Timed(7200.0), Phase.OFF)
    #: For each mode and demand, what it does next.
    TABLE: ClassVar[dict[tuple[Mode, Regime], tuple[XtpMachineState, ...]]] = {
        (Mode.STANDBY_LOAD, Regime.AT_OR_ABOVE_STANDBY): (Phase.RUNNING,) * 5,
        (Mode.STANDBY_LOAD, Regime.BELOW_STANDBY): (Phase.STANDBY,) * 5,
        (Mode.STANDBY_AND_OFF_LOAD, Regime.AT_OR_ABOVE_STANDBY): (Phase.RUNNING,) * 5,
        (Mode.STANDBY_AND_OFF_LOAD, Regime.BELOW_STANDBY): (Timed(900.0), Timed(900.0), Timed(2700.0), Phase.OFF, Phase.OFF),
    }


@pytest.mark.parametrize(
    ("mode", "regime", "before", "expected"),
    [
        pytest.param(mode, regime, before, after, id=f"{mode.name}-{regime.name}-{before}")
        for (mode, regime), row in Transitions.TABLE.items()
        for before, after in zip(Transitions.BEFORE, row, strict=True)
    ],
)
def test_next_state_follows_the_table(mode: Mode, regime: Regime, before: XtpMachineState, expected: XtpMachineState) -> None:
    """Catches a wrong step from any state in any mode, and a standby time that is lost or runs on."""
    assert expected == XTPController.next_state(
        previous_state=before, operation_mode=mode, demand_regime=regime, seconds_per_timestep=900.0, max_standby_time_in_seconds=7200.0
    )


@pytest.mark.parametrize(
    ("seconds_per_timestep", "standby_time_in_seconds", "steps_in_standby"),
    [(60, 7200.0, 120), (900, 7200.0, 8), (3600, 7200.0, 2), (900, 1000.0, 2), (3600, 1000.0, 1), (60, 0.0, 0)],
)
def test_standby_lasts_the_whole_steps_that_cover_its_time(seconds_per_timestep: int, standby_time_in_seconds: float, steps_in_standby: int) -> None:
    """Catches a cell that is switched off a step early or late, at any step length."""
    cell = Cell(Mode.STANDBY_AND_OFF_LOAD, seconds_per_timestep, standby_time_in_seconds)
    outputs_in_kilowatt = [cell.step(400.0)[0] for _ in range(steps_in_standby + 2)]
    assert outputs_in_kilowatt == [1.0] * steps_in_standby + [0.0, 0.0]


@pytest.mark.parametrize(
    ("state", "expected"),
    [(Phase.RUNNING, (5.0, 0.0)), (Phase.STANDBY, (1.0, -1.0)), (Timed(900.0), (1.0, -1.0)), (Phase.OFF, (0.0, 0.0))],
    ids=str,
)
def test_command_of_each_state(state: XtpMachineState, expected: tuple[float, float]) -> None:
    """Catches a wrong demand for the cell or a battery power with the wrong sign."""
    assert expected == XTPController.command_for_state(machine_state=state, demand_in_kilowatt=5.0, standby_load_in_kilowatt=1.0)


def test_a_day_of_changing_demands() -> None:
    """Catches a standby time that survives a recovery, a cell that does not wake up, a lost sign and a mix-up of W and kW.

    The steps last 900 s and the standby 1800 s, so the cell is off in the third step below 1 kW.
    """
    cell = Cell(Mode.STANDBY_AND_OFF_LOAD)
    demands_in_watt = (400.0, 400.0, 400.0, 1500.0, 400.0, -12000.0, -400.0)
    assert [cell.step(demand) for demand in demands_in_watt] == [
        (1.0, -1000.0),
        (1.0, -1000.0),
        (0.0, 0.0),
        (1.5, 0.0),
        (1.0, -1000.0),
        (12.0, 0.0),
        (1.0, -1000.0),
    ]


def test_only_the_last_pass_of_a_step_counts() -> None:
    """Catches a standby time that adds up over the passes of one step."""
    cell = Cell(Mode.STANDBY_AND_OFF_LOAD)
    assert cell.step(5000.0, 0.0, 400.0) == (1.0, -1000.0)
    assert cell.step(0.0, 0.0, 0.0, 400.0) == (1.0, -1000.0)
    assert cell.step(5000.0, 400.0) == (0.0, 0.0)

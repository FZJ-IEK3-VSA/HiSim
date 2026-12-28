"""Tests of ``ElectrolyzerController``: what an offered load asks for, the states and their commands, and the counters."""

from __future__ import annotations

import itertools
import math
from typing import Any, ClassVar, List, NamedTuple, Tuple

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l1_electrolyzer_h2 import (
    ElectrolyzerController,
    ElectrolyzerControllerConfig,
    ElectrolyzerControllerState,
    ElectrolyzerMachineState,
    ElectrolyzerPhase as Phase,
    ElectrolyzerTargetMode as Mode,
    StartingFromOff,
    StartingFromStandby,
)
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class Machine:
    """The electrolyzer of these tests: 100 kW, at least 20 and at most 110 kW, 10 kW in standby, with two different start times."""

    #: The step length, in s.
    STEP_IN_SECONDS: ClassVar[int] = 60
    #: How long a start from off and from standby take to 20 kW, in s.
    COLD_IN_SECONDS: ClassVar[float] = 180.0
    WARM_IN_SECONDS: ClassVar[float] = 120.0

    @staticmethod
    def config(**changes: Any) -> ElectrolyzerControllerConfig:
        """Return the configuration, with some fields changed."""
        fields: dict[str, Any] = {
            "nom_load": 100.0, "min_load": 20.0, "max_load": 110.0, "standby_load": 10.0, "cold_start_time": 900.0, "warm_start_time": 600.0,
        }
        return ElectrolyzerControllerConfig(component_id=ComponentID(name="ElectrolyzerController"), **{**fields, **changes})


class Step(NamedTuple):
    """The outputs of the controller after a pass."""

    mode: float
    load_in_kilowatt: float
    off_count: float
    standby_count: float
    curtailed_energy_in_kilowatt_hour: float


class Rig:
    """A controller with a source of its offered load."""

    def __init__(self, seconds_per_timestep: int = Machine.STEP_IN_SECONDS) -> None:
        """Build the controller of :class:`Machine`."""
        self.controller = ElectrolyzerController(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=Machine.config()
        )
        self.offer = cp.ComponentOutput(
            "Source", "Offer", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, component_id=ComponentID("Source")
        )
        self.controller.load_input.source_output = self.offer
        components = [self.offer, self.controller]
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs(components))
        fft.add_global_index_of_components(components)

    def run_pass(self, offered_load_in_kilowatt: float) -> Step:
        """Run one pass from the state at the start of the step, as the simulator does, and return the outputs."""
        self.controller.i_restore_state()
        self.stsv.set_output_value(self.offer, offered_load_in_kilowatt * 1000.0)
        self.controller.i_simulate(0, self.stsv, False)
        outputs = (
            self.controller.current_mode_electrolyzer,
            self.controller.distributed_load,
            self.controller.total_off_count,
            self.controller.standby_count_total,
            self.controller.curtailed_load,
        )
        return Step(*(self.stsv.values[output.global_index] for output in outputs))

    def run_step(self, offered_load_in_kilowatt: float) -> Step:
        """Run a step of one pass."""
        self.controller.i_save_state()
        return self.run_pass(offered_load_in_kilowatt)

    def machine_state(self) -> ElectrolyzerMachineState:
        """Return what the electrolyzer does in the step."""
        return self.controller.state_of_last_free_pass.machine_state

    def start_from(self, state: ElectrolyzerControllerState) -> None:
        """Make a state the one at the start of the step."""
        self.controller.state_of_last_free_pass = state
        self.controller.i_save_state()


@pytest.mark.parametrize(
    ("offered_load_in_kilowatt", "expected"),
    [
        (0.0, (Mode.OFF, 0.0)),
        (9.999, (Mode.OFF, 0.0)),
        (10.0, (Mode.STANDBY, 10.0)),
        (19.999, (Mode.STANDBY, 10.0)),
        (20.0, (Mode.ON, 20.0)),
        (50.0, (Mode.ON, 50.0)),
        (125.0, (Mode.ON, 110.0)),
    ],
)
def test_an_offer_asks_for_a_mode_and_a_load(offered_load_in_kilowatt: float, expected: Tuple[Mode, float]) -> None:
    """Catches a wrong limit of the load band."""
    assert ElectrolyzerController.evaluate_load(
        offered_load_in_kilowatt=offered_load_in_kilowatt, min_load_in_kilowatt=20.0, max_load_in_kilowatt=110.0, standby_load_in_kilowatt=10.0
    ) == expected


@pytest.mark.parametrize("offered_load_in_kilowatt", [-1.0, math.nan])
def test_an_offer_that_is_no_offer_is_refused(offered_load_in_kilowatt: float) -> None:
    """Catches a consumer wired as the source, or a source that is not a number, read as an offer of nothing."""
    with pytest.raises(ValueError, match="at least 0 kW"):
        Rig().run_step(offered_load_in_kilowatt)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"standby_load": None}, "standby_load of the electrolyzer is not known"),
        ({"standby_load": 0.0}, "standby_load 0.0"),
        ({"standby_load": 25.0}, "standby_load 25.0"),
        ({"min_load": 100.5}, "min_load 100.5"),
        ({"nom_load": 111.0}, "nom_load 111.0"),
        ({"nom_load": math.nan}, "nom_load nan"),
        ({"max_load": math.inf}, "max_load inf"),
        ({"warm_start_time": -1.0}, "warm_start_time -1.0"),
        ({"cold_start_time": math.nan}, "cold_start_time nan"),
        ({"cold_start_time": math.inf}, "cold_start_time inf"),
    ],
)
def test_a_configuration_no_machine_can_have_is_refused(changes: dict[str, Any], message: str) -> None:
    """Catches a load band out of order, such as a minimum above the nominal load, which would stretch the start-up."""
    with pytest.raises(ValueError, match=message):
        Machine.config(**changes)


def test_the_edges_of_a_configuration_are_accepted() -> None:
    """Catches a check that refuses equal loads or a machine that starts at once."""
    Machine.config(standby_load=20.0, nom_load=20.0, max_load=20.0, cold_start_time=0.0, warm_start_time=0.0)


class Transitions:
    """What the electrolyzer does next, for each thing it did and each mode asked for."""

    ROWS: ClassVar[List[Tuple[ElectrolyzerMachineState, Mode, ElectrolyzerMachineState]]] = [
        (Phase.OFF, Mode.OFF, Phase.OFF),
        (Phase.OFF, Mode.STANDBY, Phase.OFF),
        (Phase.OFF, Mode.ON, StartingFromOff(180.0)),
        (Phase.SWITCHING_OFF, Mode.OFF, Phase.OFF),
        (Phase.SWITCHING_OFF, Mode.STANDBY, Phase.OFF),
        (Phase.SWITCHING_OFF, Mode.ON, StartingFromOff(180.0)),
        (StartingFromOff(180.0), Mode.OFF, Phase.OFF),
        (StartingFromOff(180.0), Mode.STANDBY, Phase.OFF),
        (StartingFromOff(180.0), Mode.ON, StartingFromOff(120.0)),
        (StartingFromOff(90.0), Mode.ON, StartingFromOff(30.0)),  # half a step is left: one more
        (StartingFromOff(89.0), Mode.ON, Phase.ON),
        (Phase.STANDBY, Mode.OFF, Phase.OFF),
        (Phase.STANDBY, Mode.STANDBY, Phase.STANDBY),
        (Phase.STANDBY, Mode.ON, StartingFromStandby(120.0)),
        (Phase.SWITCHING_STANDBY, Mode.OFF, Phase.OFF),
        (Phase.SWITCHING_STANDBY, Mode.STANDBY, Phase.STANDBY),
        (Phase.SWITCHING_STANDBY, Mode.ON, StartingFromStandby(120.0)),
        (StartingFromStandby(120.0), Mode.OFF, Phase.OFF),
        (StartingFromStandby(120.0), Mode.STANDBY, Phase.STANDBY),
        (StartingFromStandby(120.0), Mode.ON, StartingFromStandby(60.0)),
        (StartingFromStandby(60.0), Mode.ON, Phase.ON),
        (Phase.ON, Mode.OFF, Phase.SWITCHING_OFF),
        (Phase.ON, Mode.STANDBY, Phase.SWITCHING_STANDBY),
        (Phase.ON, Mode.ON, Phase.ON),
    ]

    @staticmethod
    def kind(state: ElectrolyzerMachineState) -> Any:
        """Return the phase, or the class of a start-up."""
        return state if isinstance(state, Phase) else type(state)


@pytest.mark.parametrize(("before", "mode", "after"), Transitions.ROWS, ids=str)
def test_the_next_state(before: ElectrolyzerMachineState, mode: Mode, after: ElectrolyzerMachineState) -> None:
    """Catches a wrong transition, such as a start-up that is skipped, or a cold one taken for a warm one."""
    state = ElectrolyzerController.next_state(
        previous_state=before,
        target_mode=mode,
        seconds_per_timestep=Machine.STEP_IN_SECONDS,
        cold_start_time_to_min_in_seconds=Machine.COLD_IN_SECONDS,
        warm_start_time_to_min_in_seconds=Machine.WARM_IN_SECONDS,
    )
    assert (Transitions.kind(state), state) == (Transitions.kind(after), after)


def test_the_table_holds_every_state_with_every_mode() -> None:
    """Catches a state added without its transitions."""
    listed = {(Transitions.kind(before), mode) for before, mode, _ in Transitions.ROWS}
    assert listed == set(itertools.product([*Phase, StartingFromOff, StartingFromStandby], Mode))


@pytest.mark.parametrize(
    ("start_time_in_seconds", "seconds_per_timestep", "expected_steps"),
    [(0.0, 60, 0), (60.0, 60, 1), (125.0, 60, 2), (600.0, 60, 10), (1800.0, 60, 30), (0.0, 900, 0), (125.0, 900, 0), (600.0, 900, 1), (1800.0, 900, 2)],
)
@pytest.mark.parametrize("before", [Phase.OFF, Phase.STANDBY])
def test_a_start_takes_the_nearest_whole_number_of_steps(
    before: ElectrolyzerMachineState, start_time_in_seconds: float, seconds_per_timestep: int, expected_steps: int
) -> None:
    """Catches a start-up with an extra step, which a run at 900 s would show as 15 minutes without hydrogen."""
    state, steps = before, -1
    while state is not Phase.ON:
        steps += 1
        state = ElectrolyzerController.next_state(
            previous_state=state,
            target_mode=Mode.ON,
            seconds_per_timestep=seconds_per_timestep,
            cold_start_time_to_min_in_seconds=start_time_in_seconds,
            warm_start_time_to_min_in_seconds=start_time_in_seconds,
        )
    assert steps == expected_steps


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (Phase.OFF, (0.0, -1)),
        (Phase.SWITCHING_OFF, (0.0, -1)),
        (StartingFromOff(120.0), (0.0, -1)),
        (Phase.STANDBY, (10.0, 0)),
        (Phase.SWITCHING_STANDBY, (10.0, 0)),
        (StartingFromStandby(60.0), (10.0, 0)),
        (Phase.ON, (75.0, 1)),
    ],
    ids=str,
)
def test_the_command_of_a_state(state: ElectrolyzerMachineState, expected: Tuple[float, int]) -> None:
    """Catches a wrong load or signal, such as a standby at another load than the configured one."""
    assert ElectrolyzerController.command_for_state(machine_state=state, target_load_in_kilowatt=75.0, standby_load_in_kilowatt=10.0) == expected


def test_the_controller_follows_an_offer_through_all_its_states() -> None:
    """Catches a wrong connection of the parts: the units, the timers, the counters or the sum of what was not distributed."""
    rig = Rig()
    rows: List[Tuple[float, ElectrolyzerMachineState, int, float, int, int, float]] = [
        # offer, state, mode, load, times switched off, times switched to standby, offered load not distributed so far, in kW times steps
        (15.0, Phase.OFF, -1, 0.0, 0, 0, 15.0),
        (50.0, StartingFromOff(180.0), -1, 0.0, 0, 0, 65.0),
        (50.0, StartingFromOff(120.0), -1, 0.0, 0, 0, 115.0),
        (15.0, Phase.OFF, -1, 0.0, 0, 0, 130.0),
        (50.0, StartingFromOff(180.0), -1, 0.0, 0, 0, 180.0),
        (50.0, StartingFromOff(120.0), -1, 0.0, 0, 0, 230.0),
        (50.0, StartingFromOff(60.0), -1, 0.0, 0, 0, 280.0),
        (50.0, Phase.ON, 1, 50.0, 0, 0, 280.0),
        (125.0, Phase.ON, 1, 110.0, 0, 0, 295.0),
        (15.0, Phase.SWITCHING_STANDBY, 0, 10.0, 0, 1, 300.0),
        (50.0, StartingFromStandby(120.0), 0, 10.0, 0, 1, 340.0),
        (15.0, Phase.STANDBY, 0, 10.0, 0, 1, 345.0),
        (50.0, StartingFromStandby(120.0), 0, 10.0, 0, 1, 385.0),
        (50.0, StartingFromStandby(60.0), 0, 10.0, 0, 1, 425.0),
        (50.0, Phase.ON, 1, 50.0, 0, 1, 425.0),
        (5.0, Phase.SWITCHING_OFF, -1, 0.0, 1, 1, 430.0),
        (50.0, StartingFromOff(180.0), -1, 0.0, 1, 1, 480.0),
    ]
    for number, (offer, state, *outputs, curtailed_in_kilowatt_steps) in enumerate(rows):
        step = rig.run_step(offer)
        assert (Transitions.kind(rig.machine_state()), rig.machine_state()) == (Transitions.kind(state), state), number
        assert step == pytest.approx((*outputs, curtailed_in_kilowatt_steps / 60.0)), number


@pytest.mark.parametrize(
    ("before", "offered_load_in_kilowatt", "after", "expected"),
    [
        (StartingFromOff(120.0), 125.0, StartingFromOff(60.0), Step(-1, 0.0, 3, 2, 42.5 + 125.0 / 60.0)),
        (Phase.ON, 125.0, Phase.ON, Step(1, 110.0, 3, 2, 42.5 + 15.0 / 60.0)),
    ],
    ids=str,
)
def test_the_passes_before_the_last_leave_nothing_behind(
    before: ElectrolyzerMachineState, offered_load_in_kilowatt: float, after: ElectrolyzerMachineState, expected: Step
) -> None:
    """Catches a pass that counts down the timer, counts a switch or adds a load of a decision the step did not keep."""
    rig = Rig()
    rig.start_from(ElectrolyzerControllerState(machine_state=before, off_count=3, standby_count=2, curtailed_energy_in_kilowatt_hour=42.5))
    for rejected_offer in (0.0, 15.0, 50.0):
        rig.run_pass(rejected_offer)

    assert rig.run_pass(offered_load_in_kilowatt) == pytest.approx(expected)
    assert rig.machine_state() == after


@pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
def test_the_curtailed_energy_does_not_depend_on_the_step_length(seconds_per_timestep: int) -> None:
    """Catches a sum of powers over the steps: an hour at 40 kW above the maximum load curtails 40 kWh at every step length."""
    rig = Rig(seconds_per_timestep)
    rig.start_from(ElectrolyzerControllerState(machine_state=Phase.ON))
    steps = [rig.run_step(150.0) for _ in range(3600 // seconds_per_timestep)]

    assert steps[-1].curtailed_energy_in_kilowatt_hour == pytest.approx(40.0, rel=1e-9)
    assert rig.controller.curtailed_load.unit == lt.Units.KWH


def test_the_report_names_the_counters() -> None:
    """Catches a counter reported as another one, or one that is not the last."""
    rig = Rig(seconds_per_timestep=3600)
    rig.start_from(ElectrolyzerControllerState(machine_state=Phase.ON, off_count=3, standby_count=1))
    rig.run_step(15.0)

    values = dict(line.split(": ", 1) for line in rig.controller.write_to_report() if line.endswith("]") and ": " in line)
    assert values == {
        "Total curtailed load": "5.0 [kWh]",
        "Number of times the system was switched off": "3 [#]",
        "Number of times the system was switched to standby mode": "2 [#]",
    }

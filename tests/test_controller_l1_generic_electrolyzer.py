"""Tests of ``ElectrolyzerController``: what an offered load asks for, the phases that follow each other, and the counters."""

from __future__ import annotations

import itertools
import math
from typing import Any, ClassVar, List, NamedTuple, Tuple

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.component_trace.snapshot import StateSnapshot
from hisim.components.generic_electrolyzer_h2.controller import (
    ElectrolyzerController,
    ElectrolyzerControllerConfig,
    ElectrolyzerControllerState as State,
    ElectrolyzerPhase as Phase,
)
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class Machine:
    """The electrolyzer of these tests: 100 kW, at least 20 and at most 110 kW, 10 kW in standby.

    A start from off takes 180 s to 20 kW, one from standby 120 s.
    """

    @staticmethod
    def config(**changes: Any) -> ElectrolyzerControllerConfig:
        """Return the configuration, with some fields changed."""
        fields: dict[str, Any] = {
            "nom_load": 100.0, "min_load": 20.0, "max_load": 110.0, "standby_load": 10.0, "cold_start_time": 900.0, "warm_start_time": 600.0,
        }
        return ElectrolyzerControllerConfig(component_id=ComponentID(name="ElectrolyzerController"), **{**fields, **changes})

    @classmethod
    def next_state(cls, before: State, offered_load_in_kilowatt: float, **changes: Any) -> State:
        """Return the state that follows in a step of 60 s, or with another step length or configuration."""
        arguments: dict[str, Any] = {"config": cls.config(), "seconds_per_timestep": 60, **changes}
        return ElectrolyzerController.next_state(state=before, offered_load_in_kilowatt=offered_load_in_kilowatt, **arguments)


class Step(NamedTuple):
    """The outputs of the controller after a pass."""

    mode: float
    load_in_kilowatt: float
    off_count: float
    standby_count: float
    curtailed_energy_in_kilowatt_hour: float


class Rig:
    """A controller with a source of its offered load."""

    def __init__(self, seconds_per_timestep: int = 60) -> None:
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

    def start_from(self, state: State) -> None:
        """Make a state the one at the start of the step."""
        self.controller.state_of_last_free_pass = state
        self.controller.i_save_state()


@pytest.mark.parametrize(
    ("offered_load_in_kilowatt", "expected"),
    [
        (0.0, (Phase.OFF, 0.0)),
        (9.999, (Phase.OFF, 0.0)),
        (10.0, (Phase.STANDBY, 10.0)),
        (19.999, (Phase.STANDBY, 10.0)),
        (20.0, (Phase.ON, 20.0)),
        (50.0, (Phase.ON, 50.0)),
        (125.0, (Phase.ON, 110.0)),
    ],
)
def test_the_offer_decides_what_a_running_electrolyzer_does(offered_load_in_kilowatt: float, expected: Tuple[Phase, float]) -> None:
    """Catches a wrong limit of the load band."""
    state = Machine.next_state(State(Phase.ON), offered_load_in_kilowatt)
    assert (state.phase, state.distributed_load_in_kilowatt) == expected


@pytest.mark.parametrize("offered_load_in_kilowatt", [-1.0, math.nan, math.inf])
def test_an_offer_that_is_no_offer_is_refused(offered_load_in_kilowatt: float) -> None:
    """Catches a consumer wired as the source, or a source without a finite number, read as an offer."""
    with pytest.raises(ValueError, match="finite and at least 0 kW"):
        Rig().run_step(offered_load_in_kilowatt)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"standby_load": 0.0}, "standby_load 0.0"),
        ({"standby_load": 25.0}, "standby_load 25.0"),
        ({"min_load": 100.5}, "min_load 100.5"),
        ({"nom_load": 0.0}, "nom_load 0.0"),
        ({"nom_load": 111.0}, "nom_load 111.0"),
        ({"warm_start_time": -1.0}, "warm_start_time -1.0"),
        ({"warm_start_time": 901.0}, "warm_start_time 901.0 and cold_start_time 900.0"),
    ],
)
def test_a_configuration_no_machine_can_have_is_refused(changes: dict[str, Any], message: str) -> None:
    """Catches a load band out of order, such as a minimum above the nominal load, which would stretch the start-up."""
    with pytest.raises(ValueError, match=message):
        Machine.config(**changes)


@pytest.mark.parametrize("field_name", ["nom_load", "min_load", "max_load", "standby_load", "warm_start_time", "cold_start_time"])
@pytest.mark.parametrize("value", [None, True, "20", math.nan, math.inf])
def test_a_figure_that_is_no_finite_number_is_refused_by_its_name(field_name: str, value: Any) -> None:
    """Catches a figure left out of a file or a table, which would stop the run without the name of the field."""
    with pytest.raises(ValueError, match=f"{field_name} of the electrolyzer is not known as a finite number, got {value!r}"):
        Machine.config(**{field_name: value})


def test_the_edges_of_a_configuration_are_accepted() -> None:
    """Catches a check that refuses equal loads or a machine that starts at once."""
    Machine.config(standby_load=20.0, nom_load=20.0, max_load=20.0, cold_start_time=0.0, warm_start_time=0.0)


class Transitions:
    """What the electrolyzer does next, for each thing it did and each offer: 5 kW ask for off, 15 kW for standby and 50 kW for on."""

    ROWS: ClassVar[List[Tuple[Phase, float, float, Phase, float, float]]] = [
        # phase and what is left of the start-up in s, offer in kW; the phase that follows, what is left then, and the load in kW
        (Phase.OFF, 0.0, 5.0, Phase.OFF, 0.0, 0.0),
        (Phase.OFF, 0.0, 15.0, Phase.OFF, 0.0, 0.0),
        (Phase.OFF, 0.0, 50.0, Phase.COLD_START, 120.0, 0.0),
        (Phase.COLD_START, 120.0, 5.0, Phase.OFF, 0.0, 0.0),
        (Phase.COLD_START, 120.0, 15.0, Phase.OFF, 0.0, 0.0),
        (Phase.COLD_START, 120.0, 50.0, Phase.COLD_START, 60.0, 0.0),
        (Phase.COLD_START, 30.0, 50.0, Phase.COLD_START, 0.0, 0.0),  # half a step is left: one more
        (Phase.COLD_START, 29.0, 50.0, Phase.ON, 0.0, 50.0),
        (Phase.STANDBY, 0.0, 5.0, Phase.OFF, 0.0, 0.0),
        (Phase.STANDBY, 0.0, 15.0, Phase.STANDBY, 0.0, 10.0),
        (Phase.STANDBY, 0.0, 50.0, Phase.WARM_START, 60.0, 10.0),
        (Phase.WARM_START, 60.0, 5.0, Phase.OFF, 0.0, 0.0),
        (Phase.WARM_START, 60.0, 15.0, Phase.STANDBY, 0.0, 10.0),
        (Phase.WARM_START, 60.0, 50.0, Phase.WARM_START, 0.0, 10.0),
        (Phase.WARM_START, 0.0, 50.0, Phase.ON, 0.0, 50.0),
        (Phase.ON, 0.0, 5.0, Phase.OFF, 0.0, 0.0),
        (Phase.ON, 0.0, 15.0, Phase.STANDBY, 0.0, 10.0),
        (Phase.ON, 0.0, 50.0, Phase.ON, 0.0, 50.0),
    ]


@pytest.mark.parametrize(("before", "remaining_before", "offer", "after", "remaining_after", "load"), Transitions.ROWS, ids=str)
def test_the_next_state(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    before: Phase, remaining_before: float, offer: float, after: Phase, remaining_after: float, load: float
) -> None:
    """Catches a wrong transition, such as a start-up that is skipped, or a cold one taken for a warm one."""
    state = Machine.next_state(State(before, remaining_before), offer)
    assert state[:3] == (after, remaining_after, load)


def test_the_table_holds_every_phase_with_every_offer() -> None:
    """Catches a phase added without its transitions."""
    assert {(row[0], row[2]) for row in Transitions.ROWS} == set(itertools.product(Phase, (5.0, 15.0, 50.0)))


@pytest.mark.parametrize(
    ("start_time_in_seconds", "seconds_per_timestep", "expected_steps"),
    [(0.0, 60, 0), (60.0, 60, 1), (125.0, 60, 2), (1800.0, 60, 30), (125.0, 900, 0), (600.0, 900, 1), (1800.0, 900, 2)],
)
@pytest.mark.parametrize("before", [Phase.OFF, Phase.STANDBY])
def test_a_start_takes_the_nearest_whole_number_of_steps(
    before: Phase, start_time_in_seconds: float, seconds_per_timestep: int, expected_steps: int
) -> None:
    """Catches a start-up with an extra step, which a run at 900 s would show as 15 minutes without hydrogen."""
    # The machine reaches its minimum load after a fifth of the start time of the configuration.
    config = Machine.config(warm_start_time=5 * start_time_in_seconds, cold_start_time=5 * start_time_in_seconds)
    state, phases = State(before), []
    for _ in range(expected_steps + 1):
        state = Machine.next_state(state, 50.0, config=config, seconds_per_timestep=seconds_per_timestep)
        phases.append(state.phase)
    assert phases == [Phase.COLD_START if before is Phase.OFF else Phase.WARM_START] * expected_steps + [Phase.ON]


def test_the_controller_follows_an_offer_through_all_its_phases() -> None:
    """Catches a wrong connection of the parts: the units, the timers, the counters or the sum of what was not distributed.

    It reads the outputs only, so that it also judges a controller that keeps its memory in another way.
    """
    rig = Rig()
    rows: List[Tuple[float, int, float, int, int, float]] = [
        # offer, mode, load, times switched off, times switched to standby, offered load not distributed so far, in kW times steps
        (15.0, -1, 0.0, 0, 0, 15.0),  # off
        (50.0, -1, 0.0, 0, 0, 65.0),  # cold start
        (50.0, -1, 0.0, 0, 0, 115.0),
        (15.0, -1, 0.0, 0, 0, 130.0),  # off
        (50.0, -1, 0.0, 0, 0, 180.0),  # cold start from the beginning
        (50.0, -1, 0.0, 0, 0, 230.0),
        (50.0, -1, 0.0, 0, 0, 280.0),
        (50.0, 1, 50.0, 0, 0, 280.0),  # on
        (125.0, 1, 110.0, 0, 0, 295.0),
        (15.0, 0, 10.0, 0, 1, 300.0),  # standby
        (50.0, 0, 10.0, 0, 1, 340.0),  # warm start
        (15.0, 0, 10.0, 0, 1, 345.0),  # standby
        (50.0, 0, 10.0, 0, 1, 385.0),  # warm start from the beginning
        (50.0, 0, 10.0, 0, 1, 425.0),
        (50.0, 1, 50.0, 0, 1, 425.0),  # on
        (5.0, -1, 0.0, 1, 1, 430.0),  # off
        (50.0, -1, 0.0, 1, 1, 480.0),  # cold start
    ]
    for number, (offer, *outputs, curtailed_in_kilowatt_steps) in enumerate(rows):
        assert rig.run_step(offer) == pytest.approx((*outputs, curtailed_in_kilowatt_steps / 60.0)), number


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (State(Phase.COLD_START, 120.0), (Phase.COLD_START, 60.0), Step(-1, 0.0, 3, 2, 42.5 + 125.0 / 60.0)),
        (State(Phase.ON), (Phase.ON, 0.0), Step(1, 110.0, 3, 2, 42.5 + 15.0 / 60.0)),
    ],
    ids=["cold start", "on"],
)
def test_the_passes_before_the_last_leave_nothing_behind(before: State, after: Tuple[Phase, float], expected: Step) -> None:
    """Catches a pass that counts down the timer, counts a switch or adds a load of a decision the step did not keep."""
    rig = Rig()
    rig.start_from(before._replace(off_count=3, standby_count=2, curtailed_energy_in_kilowatt_hour=42.5))
    for rejected_offer in (0.0, 15.0, 50.0):
        rig.run_pass(rejected_offer)

    assert rig.run_pass(125.0) == pytest.approx(expected)
    assert rig.controller.state_of_last_free_pass[:2] == after


@pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
def test_the_curtailed_energy_does_not_depend_on_the_step_length(seconds_per_timestep: int) -> None:
    """Catches a sum of powers over the steps: an hour at 40 kW above the maximum load curtails 40 kWh at every step length."""
    rig = Rig(seconds_per_timestep)
    rig.start_from(State(Phase.ON))
    steps = [rig.run_step(150.0) for _ in range(3600 // seconds_per_timestep)]

    assert steps[-1].curtailed_energy_in_kilowatt_hour == pytest.approx(40.0, rel=1e-9)
    assert rig.controller.curtailed_load.unit == lt.Units.KWH


def test_a_snapshot_carries_a_start_up_to_another_controller() -> None:
    """Catches a state whose fields come and go, which the recorder of a component's calls cannot put back."""
    starting, idle = Rig(), Rig()
    starting.run_step(50.0)

    StateSnapshot.restore(idle.controller, StateSnapshot.take(starting.controller))
    assert idle.controller.state_of_last_free_pass == starting.controller.state_of_last_free_pass
    assert idle.controller.state_of_last_free_pass.phase is Phase.COLD_START


def test_the_report_names_the_counters() -> None:
    """Catches a counter reported as another one, or one that is not the last."""
    rig = Rig(seconds_per_timestep=3600)
    rig.start_from(State(Phase.ON, off_count=3, standby_count=1))
    rig.run_step(15.0)

    values = dict(line.split(": ", 1) for line in rig.controller.write_to_report() if line.endswith("]") and ": " in line)
    assert {label: float(value.split()[0]) for label, value in values.items()} == {
        "Total curtailed load": 5.0,
        "Number of times the system was switched off": 3,
        "Number of times the system was switched to standby mode": 2,
    }

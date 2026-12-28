"""Tests of ``PTXController``: what its configuration refuses, each rule of its decision, and whole runs of steps."""

from __future__ import annotations

import dataclasses
import json
import math
from typing import Any, ClassVar

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l2_ptx_energy_management_system import (
    PTXController,
    PTXControllerConfig,
    PtxLoadRegime as Regime,
    PtxMachineState,
    PtxOperatingPhase as Phase,
    PtxOperationMode as Mode,
    PtxTimedStandby as Timed,
)
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class Plant:
    """A PtX controller, the renewable power it is offered and the steps it runs."""

    #: The loads of the plant of these tests, in kW, and its standby time, in s.
    VALUES: ClassVar[dict[str, Any]] = {
        "nom_load": 80.0, "min_load": 20.0, "max_load": 100.0, "standby_load": 10.0, "standby_operation_time_in_seconds": 1800.0,
    }

    def __init__(self, mode: Mode, seconds_per_timestep: int = 900, **changes: Any) -> None:
        """Build the controller and wire a source of renewable power to it."""
        self.controller = PTXController(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep),
            config=self.config(operation_mode=mode, **changes),
        )
        self.offer = cp.ComponentOutput("Source", "Power", lt.LoadTypes.ELECTRICITY, lt.Units.KILOWATT, component_id=ComponentID("Source"))
        self.controller.load_input.source_output = self.offer
        components = [self.offer, self.controller]
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs(components))
        fft.add_global_index_of_components(components)

    @classmethod
    def config(cls, **changes: Any) -> PTXControllerConfig:
        """Return the configuration of the plant of these tests with some values changed."""
        return PTXControllerConfig(**{"component_id": ComponentID("Ptx"), "operation_mode": Mode.NOMINAL_LOAD, **cls.VALUES, **changes})

    def step(self, *offers_in_kilowatt: float) -> tuple[float, float, float]:
        """Run one step with a pass for each offer; return the kW to the plant, the kW to the battery and the kWh to the battery so far."""
        self.controller.i_save_state()
        for offer_in_kilowatt in offers_in_kilowatt:
            self.controller.i_restore_state()
            self.stsv.values[self.offer.global_index] = offer_in_kilowatt
            self.controller.i_simulate(0, self.stsv, False)
        load, power, energy = (
            float(self.stsv.values[output.global_index])
            for output in (self.controller.load_to_system, self.controller.load_to_battery, self.controller.energy_to_battery)
        )
        return load, power, energy


def test_two_controllers_do_not_share_their_display_config() -> None:
    """Catches one default ``DisplayConfig`` for all controllers, so that naming one names every other."""
    first, second = Plant(Mode.NOMINAL_LOAD).controller, Plant(Mode.NOMINAL_LOAD).controller
    first.my_display_config.pretty_name = "first"
    assert second.my_display_config.pretty_name is None


@pytest.mark.parametrize(
    ("written", "mode"),
    [
        ("NominalLoad", Mode.NOMINAL_LOAD),
        ("MinimumLoad", Mode.MINIMUM_LOAD),
        ("StandbyLoad", Mode.STANDBY_LOAD),
        ("StandbyandOffLoad", Mode.STANDBY_AND_OFF_LOAD),
    ],
)
def test_a_written_mode_is_read_and_written_back(written: str, mode: Mode) -> None:
    """Catches a renamed mode, which files already written could not be read with."""
    config = PTXControllerConfig.from_dict({**json.loads(Plant.config().to_json()), "operation_mode": written})
    assert config.operation_mode is mode
    assert json.loads(config.to_json())["operation_mode"] == written


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"operation_mode": "NominalLoadd"}, "NominalLoadd.*StandbyandOffLoad", id="unknown mode"),
        pytest.param({"standby_load": None}, "standby_load of the electrolyzer is not known", id="unknown standby load"),
        pytest.param({"standby_load": 0.0}, "standby_load 0.0", id="no standby load"),
        pytest.param({"standby_load": 25.0}, "standby_load 25.0", id="standby above minimum"),
        pytest.param({"nom_load": 15.0}, "nom_load 15.0", id="nominal below minimum"),
        pytest.param({"nom_load": 101.0}, "nom_load 101.0", id="nominal above maximum"),
        pytest.param({"min_load": math.nan}, "min_load nan", id="minimum not a number"),
        pytest.param({"max_load": math.inf}, "max_load inf", id="infinite maximum"),
        pytest.param({"standby_operation_time_in_seconds": -1.0}, "at least 0 s", id="negative standby time"),
        pytest.param({"standby_operation_time_in_seconds": math.nan}, "at least 0 s", id="standby time not a number"),
    ],
)
def test_impossible_values_are_refused_when_made_and_when_changed_later(changes: dict[str, Any], message: str) -> None:
    """Catches a plant that cannot be, whether it is written so or changed before the controller is built."""
    with pytest.raises(ValueError, match=message):
        Plant.config(**changes)

    config = Plant.config()
    for name, value in changes.items():
        setattr(config, name, value)
    with pytest.raises(ValueError, match=message):
        PTXController(my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config=config)


def test_a_plant_of_one_load_without_standby_time_is_accepted() -> None:
    """Catches a check that refuses the edges of what it allows."""
    changes = {"standby_load": 20.0, "nom_load": 20.0, "max_load": 20.0, "standby_operation_time_in_seconds": 0.0}
    assert dataclasses.asdict(Plant.config(**changes)).items() >= changes.items()


@pytest.mark.parametrize(
    ("mode", "offer_in_kilowatt", "expected"),
    [
        pytest.param(Mode.NOMINAL_LOAD, 0.0, (Regime.BELOW_STANDBY, 80.0), id="nominal without offer"),
        pytest.param(Mode.NOMINAL_LOAD, 130.0, (Regime.ACTIVE_BAND, 80.0), id="nominal above maximum"),
        pytest.param(Mode.MINIMUM_LOAD, 9.999, (Regime.BELOW_STANDBY, 20.0), id="just below standby"),
        pytest.param(Mode.MINIMUM_LOAD, 10.0, (Regime.STANDBY_BAND, 20.0), id="at standby"),
        pytest.param(Mode.MINIMUM_LOAD, 19.999, (Regime.STANDBY_BAND, 20.0), id="just below minimum"),
        pytest.param(Mode.MINIMUM_LOAD, 20.0, (Regime.ACTIVE_BAND, 20.0), id="at minimum"),
        pytest.param(Mode.MINIMUM_LOAD, 130.0, (Regime.ACTIVE_BAND, 100.0), id="minimum mode above maximum"),
        pytest.param(Mode.STANDBY_LOAD, 60.0, (Regime.ACTIVE_BAND, 60.0), id="standby mode follows"),
        pytest.param(Mode.STANDBY_LOAD, 130.0, (Regime.ACTIVE_BAND, 100.0), id="standby mode above maximum"),
        pytest.param(Mode.STANDBY_AND_OFF_LOAD, 60.0, (Regime.ACTIVE_BAND, 60.0), id="off mode follows"),
    ],
)
def test_the_offer_falls_into_a_band_and_gives_a_running_load(mode: Mode, offer_in_kilowatt: float, expected: tuple[Regime, float]) -> None:
    """Catches a shifted border of a band, and a load outside the band of the plant."""
    assert expected == PTXController.evaluate_load(
        operation_mode=mode, res_load_in_kilowatt=offer_in_kilowatt,
        nom_load_in_kilowatt=80.0, min_load_in_kilowatt=20.0, max_load_in_kilowatt=100.0, standby_load_in_kilowatt=10.0,
    )


def test_a_negative_offer_is_refused() -> None:
    """Catches a balance wired as an offer: its negative values would be drawn from the battery."""
    with pytest.raises(ValueError, match="at least 0 kW, got -5.0 kW"):
        Plant(Mode.NOMINAL_LOAD).step(-5.0)


class Transitions:
    """What the plant does next, written by hand for steps of 900 s and a standby of 3600 s."""

    #: What the plant did in the step before, in the order of the columns of :attr:`TABLE`.
    BEFORE: ClassVar[tuple[PtxMachineState, ...]] = (Phase.RUNNING, Phase.STANDBY, Timed(1800.0), Timed(3600.0), Phase.OFF)
    #: For each mode and band, what it does next.
    TABLE: ClassVar[dict[tuple[Mode, Regime], tuple[PtxMachineState, ...]]] = {
        (Mode.NOMINAL_LOAD, Regime.ACTIVE_BAND): (Phase.RUNNING,) * 5,
        (Mode.NOMINAL_LOAD, Regime.STANDBY_BAND): (Phase.RUNNING,) * 5,
        (Mode.NOMINAL_LOAD, Regime.BELOW_STANDBY): (Phase.RUNNING,) * 5,
        (Mode.MINIMUM_LOAD, Regime.ACTIVE_BAND): (Phase.RUNNING,) * 5,
        (Mode.MINIMUM_LOAD, Regime.STANDBY_BAND): (Phase.RUNNING,) * 5,
        (Mode.MINIMUM_LOAD, Regime.BELOW_STANDBY): (Phase.RUNNING,) * 5,
        (Mode.STANDBY_LOAD, Regime.ACTIVE_BAND): (Phase.RUNNING,) * 5,
        (Mode.STANDBY_LOAD, Regime.STANDBY_BAND): (Phase.STANDBY,) * 5,
        (Mode.STANDBY_LOAD, Regime.BELOW_STANDBY): (Phase.STANDBY,) * 5,
        (Mode.STANDBY_AND_OFF_LOAD, Regime.ACTIVE_BAND): (Phase.RUNNING,) * 5,
        (Mode.STANDBY_AND_OFF_LOAD, Regime.STANDBY_BAND): (Phase.STANDBY,) * 5,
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
def test_next_state_follows_the_table(mode: Mode, regime: Regime, before: PtxMachineState, expected: PtxMachineState) -> None:
    """Catches a wrong step from any state in any mode, and a standby time that is lost or runs on."""
    assert expected == PTXController.next_state(
        previous_state=before, operation_mode=mode, load_regime=regime, seconds_per_timestep=900.0, max_standby_time_in_seconds=3600.0
    )


@pytest.mark.parametrize(
    ("seconds_per_timestep", "standby_time_in_seconds", "steps_in_standby"),
    [(60, 3600.0, 60), (900, 3600.0, 4), (3600, 3600.0, 1), (900, 1000.0, 2), (3600, 1000.0, 1), (60, 0.0, 0)],
)
def test_standby_lasts_the_whole_steps_that_cover_its_time(seconds_per_timestep: int, standby_time_in_seconds: float, steps_in_standby: int) -> None:
    """Catches a plant that is switched off a step early or late, at any step length."""
    plant = Plant(Mode.STANDBY_AND_OFF_LOAD, seconds_per_timestep, standby_operation_time_in_seconds=standby_time_in_seconds)
    loads_in_kilowatt = [plant.step(4.0)[0] for _ in range(steps_in_standby + 2)]
    assert loads_in_kilowatt == [10.0] * steps_in_standby + [0.0, 0.0]


@pytest.mark.parametrize(
    ("state", "offer_in_kilowatt", "expected"),
    [
        pytest.param(Phase.RUNNING, 90.0, (60.0, 30.0), id="running with surplus"),
        pytest.param(Phase.RUNNING, 45.0, (60.0, -15.0), id="running with battery"),
        pytest.param(Phase.STANDBY, 15.0, (10.0, 5.0), id="standby with surplus"),
        pytest.param(Timed(900.0), 4.0, (10.0, -6.0), id="standby from battery"),
        pytest.param(Phase.OFF, 4.0, (0.0, 0.0), id="off"),
    ],
)
def test_command_splits_the_offer_between_plant_and_battery(state: PtxMachineState, offer_in_kilowatt: float, expected: tuple[float, float]) -> None:
    """Catches a wrong load of the plant or a battery power with the wrong sign."""
    assert expected == PTXController.command_for_state(
        machine_state=state, res_load_in_kilowatt=offer_in_kilowatt, running_load_in_kilowatt=60.0, standby_load_in_kilowatt=10.0
    )


def test_a_day_of_changing_offers() -> None:
    """Catches a standby time that survives a recovery, a plant that does not wake up, and a wrong sum of the battery energy.

    The steps last 900 s and the standby 1800 s, so the plant is off in the third step below 10 kW.
    """
    plant = Plant(Mode.STANDBY_AND_OFF_LOAD)
    offers_in_kilowatt = (4.0, 4.0, 4.0, 14.0, 6.0, 60.0, 6.0, 120.0)
    assert [plant.step(offer) for offer in offers_in_kilowatt] == [
        (10.0, -6.0, -1.5),
        (10.0, -6.0, -3.0),
        (0.0, 0.0, -3.0),
        (10.0, 4.0, -2.0),
        (10.0, -4.0, -3.0),
        (60.0, 0.0, -3.0),
        (10.0, -4.0, -4.0),
        (100.0, 20.0, 1.0),
    ]


def test_only_the_last_pass_of_a_step_counts() -> None:
    """Catches a standby time or a battery energy that adds up over the passes of one step."""
    plant = Plant(Mode.STANDBY_AND_OFF_LOAD)
    assert plant.step(60.0, 0.0, 120.0, 4.0) == (10.0, -6.0, -1.5)
    assert plant.step(0.0, 0.0, 0.0, 4.0) == (10.0, -6.0, -3.0)
    assert plant.step(60.0, 4.0) == (0.0, 0.0, -3.0)


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_the_battery_energy_does_not_depend_on_the_step_length(seconds_per_timestep: int) -> None:
    """Catches an energy counted per step: 6 kW for the 1800 s of standby are 3 kWh at every step length."""
    plant = Plant(Mode.STANDBY_AND_OFF_LOAD, seconds_per_timestep)
    for _ in range(7200 // seconds_per_timestep):
        _, _, energy_in_kwh = plant.step(4.0)
    assert energy_in_kwh == pytest.approx(-3.0)

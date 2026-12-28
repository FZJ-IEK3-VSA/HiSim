"""Tests of the fuel cell's controller: its phases, start-up times, power target and the demand it does not provide.

The expected values are worked out by hand for a cell of 100 kW nominal and 20 to 110 kW, held at 10 kW in standby. A
cold start of 1500 s to nominal output reaches the minimum output after 300 s, a warm start of 900 s after 180 s.
Saving, restoring and forced passes belong to the base class (``tests/test_explicit_state_controllers.py``).
"""

import math
from typing import List

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l1_fuel_cell import FuelCellController, FuelCellControllerConfig, FuelCellControllerState, FuelCellPhase
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


def cell(**changes: float) -> FuelCellControllerConfig:
    """Return the configuration of the module docstring's cell, with the given fields changed."""
    fields = {"min_output": 20.0, "standby_load": 10.0, "cold_start_time": 1500.0, "warm_start_time": 900.0, **changes}
    return FuelCellControllerConfig(component_id=ComponentID(name="Controller"), **fields)


def follow(
    demands_in_kilowatt: List[float],
    *,
    seconds_per_timestep: float = 60.0,
    config: FuelCellControllerConfig | None = None,
    start: FuelCellControllerState = FuelCellControllerState(),
) -> List[FuelCellControllerState]:
    """Return the state of each step for a demand per step."""
    states = [start]
    for demand_in_kilowatt in demands_in_kilowatt:
        states.append(
            FuelCellController.next_state(
                state=states[-1],
                demand_in_kilowatt=demand_in_kilowatt,
                config=config or cell(),
                seconds_per_timestep=seconds_per_timestep,
            )
        )
    return states[1:]


@pytest.mark.parametrize(
    "phase, demand_in_kilowatt, expected_phase, remaining_in_seconds, power_target_in_kilowatt, not_provided_in_kilowatt",
    [
        # From off: only a demand from the minimum output on starts the cell.
        (FuelCellPhase.OFF, 9.9, FuelCellPhase.OFF, 0.0, 0.0, 9.9),
        (FuelCellPhase.OFF, 10.0, FuelCellPhase.OFF, 0.0, 0.0, 10.0),
        (FuelCellPhase.OFF, 20.0, FuelCellPhase.COLD_START, 240.0, 0.0, 20.0),
        # In a cold start with 100 s left: it goes on, or is given up.
        (FuelCellPhase.COLD_START, 0.0, FuelCellPhase.OFF, 0.0, 0.0, 0.0),
        (FuelCellPhase.COLD_START, 15.0, FuelCellPhase.OFF, 0.0, 0.0, 15.0),
        (FuelCellPhase.COLD_START, 50.0, FuelCellPhase.COLD_START, 40.0, 0.0, 50.0),
        # From standby.
        (FuelCellPhase.STANDBY, 9.9, FuelCellPhase.OFF, 0.0, 0.0, 9.9),
        (FuelCellPhase.STANDBY, 10.0, FuelCellPhase.STANDBY, 0.0, 10.0, 0.0),
        (FuelCellPhase.STANDBY, 50.0, FuelCellPhase.WARM_START, 120.0, 10.0, 40.0),
        # In a warm start with 100 s left.
        (FuelCellPhase.WARM_START, 5.0, FuelCellPhase.OFF, 0.0, 0.0, 5.0),
        (FuelCellPhase.WARM_START, 15.0, FuelCellPhase.STANDBY, 0.0, 10.0, 5.0),
        (FuelCellPhase.WARM_START, 50.0, FuelCellPhase.WARM_START, 40.0, 10.0, 40.0),
        # From on.
        (FuelCellPhase.ON, 5.0, FuelCellPhase.OFF, 0.0, 0.0, 5.0),
        (FuelCellPhase.ON, 19.9, FuelCellPhase.STANDBY, 0.0, 10.0, 9.9),
        (FuelCellPhase.ON, 20.0, FuelCellPhase.ON, 0.0, 20.0, 0.0),
        (FuelCellPhase.ON, 120.0, FuelCellPhase.ON, 0.0, 110.0, 10.0),
    ],
)
def test_every_phase_answers_every_kind_of_demand(
    phase: FuelCellPhase,
    demand_in_kilowatt: float,
    expected_phase: FuelCellPhase,
    remaining_in_seconds: float,
    power_target_in_kilowatt: float,
    not_provided_in_kilowatt: float,
) -> None:
    """Catches a wrong transition, a start-up time that is kept or lost, and unserved demand that is not demand minus target."""
    starting = phase in (FuelCellPhase.COLD_START, FuelCellPhase.WARM_START)
    start = FuelCellControllerState(phase, 100.0 if starting else 0.0, off_count=3, standby_count=5, energy_not_provided_in_kilowatt_hour=7.0)

    state = follow([demand_in_kilowatt], start=start)[0]

    assert state.phase is expected_phase
    assert state.remaining_start_time_in_seconds == pytest.approx(remaining_in_seconds)
    assert state.power_target_in_kilowatt == pytest.approx(power_target_in_kilowatt)
    assert state.energy_not_provided_in_kilowatt_hour == pytest.approx(7.0 + not_provided_in_kilowatt / 60.0)
    switched_off = phase is FuelCellPhase.ON and expected_phase is FuelCellPhase.OFF
    to_standby = phase is FuelCellPhase.ON and expected_phase is FuelCellPhase.STANDBY
    assert (state.off_count, state.standby_count) == (3 + switched_off, 5 + to_standby)


@pytest.mark.parametrize(
    "seconds_per_timestep, cold_start_time_in_seconds, steps_without_power",
    [
        (15.0, 1500.0, 20),
        (60.0, 1500.0, 5),
        (900.0, 1500.0, 1),
        (60.0, 1501.0, 6),
        (60.0, 0.0, 0),
    ],
)
def test_a_cold_start_lasts_the_whole_steps_that_cover_its_time(
    seconds_per_timestep: float, cold_start_time_in_seconds: float, steps_without_power: int
) -> None:
    """Catches a start-up that takes an extra step to begin or to end, so that its length follows the step length.

    A fifth of the configured time brings the cell to its minimum output: 1500 s are 300 s, 1501 s are 300.2 s.
    """
    states = follow(
        [50.0] * (steps_without_power + 1),
        seconds_per_timestep=seconds_per_timestep,
        config=cell(cold_start_time=cold_start_time_in_seconds),
    )

    assert [state.power_target_in_kilowatt for state in states] == [0.0] * steps_without_power + [50.0]
    hours_without_power = steps_without_power * seconds_per_timestep / 3600.0
    assert states[-1].energy_not_provided_in_kilowatt_hour == pytest.approx(50.0 * hours_without_power)


def test_the_pem_preset_switches_off_below_its_minimum_and_never_stands_by() -> None:
    """Catches a band whose equal standby and minimum output of 10 kW no longer leads from on straight to off."""
    config = FuelCellControllerConfig.preset_pem("Controller")

    states = follow([10.0] * 4 + [9.9], config=config)

    assert [state.power_target_in_kilowatt for state in states] == [0.0, 0.0, 0.0, 10.0, 0.0]
    assert (states[-1].phase, states[-1].off_count, states[-1].standby_count) == (FuelCellPhase.OFF, 1, 0)


@pytest.mark.parametrize(
    "changes",
    [
        {"standby_load": 0.0},
        {"standby_load": 21.0},
        {"max_output": 19.0},
        {"max_output": math.inf},
        {"nom_output": 19.0},
        {"min_output": math.nan},
        {"warm_start_time": -1.0},
        {"cold_start_time": -1.0},
        {"cold_start_time": math.nan},
        {"cold_start_time": math.inf},
    ],
)
def test_a_band_or_start_time_no_cell_can_have_is_refused(changes: dict[str, float]) -> None:
    """Catches a configuration whose cell would never start, never switch off or run without delivering anything."""
    with pytest.raises(ValueError, match="Controller: the (outputs|start times) must be"):
        cell(**changes)


def test_the_component_reads_the_demand_and_publishes_its_decision() -> None:
    """Catches a channel that carries another value, and a demand of negative sign that is not taken by its size.

    Steps of 900 s: 60 kW start the cell up, 120 kW exceed its 110 kW, 12 kW leave it in standby, 50 kW start it again.
    The forced pass sees no demand and publishes the decision of the pass before it.
    """
    controller = FuelCellController(SimulationParameters.one_day_only(2021, 900), cell())
    demand = cp.ComponentOutput(
        "Demand", "Demand", lt.LoadTypes.ELECTRICITY, lt.Units.KILOWATT, component_id=ComponentID("Demand")
    )
    controller.demand_profile.source_output = demand
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([demand, controller]))
    fft.add_global_index_of_components([demand, controller])

    def published(demand_in_kilowatt: float, *, forced: bool = False) -> dict[str, float]:
        """Run one pass and return the outputs by name."""
        stsv.values[demand.global_index] = demand_in_kilowatt
        controller.i_restore_state()
        controller.i_simulate(0, stsv, forced)
        return {output.field_name: stsv.values[output.global_index] for output in controller.outputs}

    controller.i_save_state()
    assert published(-60.0) == {
        "PowerTarget": 0.0, "CurrentMode": -1, "PowerNotProvided": 15.0, "OffCount": 0, "StandbyCount": 0
    }
    controller.i_save_state()
    running = {"PowerTarget": 110.0, "CurrentMode": 1, "PowerNotProvided": 17.5, "OffCount": 0, "StandbyCount": 0}
    assert published(-120.0) == running
    assert published(0.0, forced=True) == running
    controller.i_save_state()
    assert published(12.0) == {
        "PowerTarget": 10.0, "CurrentMode": 0, "PowerNotProvided": 18.0, "OffCount": 0, "StandbyCount": 1
    }
    controller.i_save_state()
    assert published(50.0) == {
        "PowerTarget": 10.0, "CurrentMode": 0, "PowerNotProvided": 28.0, "OffCount": 0, "StandbyCount": 1
    }

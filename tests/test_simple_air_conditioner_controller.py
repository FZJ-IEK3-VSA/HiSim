"""Tests of the simple air conditioner's controller: when it cools, and what it reads."""

from typing import List, Tuple

import pytest

from hisim import component as cp
from hisim.components.simple_air_conditioner import SimpleAirConditionerController, SimpleAirConditionerControllerConfig
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


class Room:
    """A room and the controller that cools it, by default to 25 °C with a dead band of 0.5 K on either side."""

    def __init__(self, cooling_set_point_in_celsius: float = 25.0, deadband_in_kelvin: float = 0.5) -> None:
        """Wire the controller to an indoor temperature, a set point and a heating season.

        Args:
            cooling_set_point_in_celsius: What the room thermostat gives as the cooling set point.
            deadband_in_kelvin: The dead band of the controller's configuration.
        """
        self.cooling_set_point_in_celsius = cooling_set_point_in_celsius
        self.controller = SimpleAirConditionerController(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 60),
            config=SimpleAirConditionerControllerConfig(
                component_id=ComponentID(name="SimpleAirConditionerController"), deadband_k=deadband_in_kelvin
            ),
        )
        for index, channel in enumerate(self.controller.inputs):
            channel.source_output = cp.ComponentOutput(
                "Source", channel.field_name, channel.loadtype, channel.unit, component_id=ComponentID("Source")
            )
            channel.source_output.global_index = index
        self.controller.operation_modulating_signal_channel.global_index = len(self.controller.inputs)

    def signal(self, indoor_in_celsius: float, is_heating_season: bool = False, force_convergence: bool = False) -> float:
        """Return the signal of one pass that starts from the committed state."""
        stsv = cp.SingleTimeStepValues(len(self.controller.inputs) + 1)
        values = {
            SimpleAirConditionerController.TemperatureIndoorAir: indoor_in_celsius,
            SimpleAirConditionerController.EffectiveSetCoolingTemperatureInCelsius: self.cooling_set_point_in_celsius,
            SimpleAirConditionerController.HeatingSeason: float(is_heating_season),
        }
        for index, channel in enumerate(self.controller.inputs):
            stsv.values[index] = values[channel.field_name]
        self.controller.i_restore_state()
        self.controller.i_simulate(0, stsv, force_convergence)
        return float(stsv.values[-1])

    def signals_of_steps(self, *steps: Tuple[float, bool]) -> List[float]:
        """Return the signal of each step, given by its indoor temperature and whether it is in the heating season."""
        signals = []
        for indoor_in_celsius, is_heating_season in steps:
            signals.append(self.signal(indoor_in_celsius, is_heating_season))
            self.controller.i_save_state()
        return signals


def test_it_cools_around_the_set_point_of_the_room_thermostat() -> None:
    """It starts above 25.5 °C, stays on inside the band, stops below 24.5 °C and stays off inside the band."""
    steps = ((25.5, False), (25.6, False), (24.5, False), (24.4, False), (25.5, False))
    assert Room().signals_of_steps(*steps) == [0.0, -1.0, -1.0, 0.0, 0.0]


@pytest.mark.parametrize(
    "cooling_set_point_in_celsius, deadband_in_kelvin, starts_above_in_celsius, stops_below_in_celsius",
    [(23.0, 0.5, 23.5, 22.5), (25.0, 1.5, 26.5, 23.5)],
    ids=["another set point", "another dead band"],
)
def test_the_set_point_and_the_dead_band_decide_when_it_switches(
    cooling_set_point_in_celsius: float, deadband_in_kelvin: float, starts_above_in_celsius: float, stops_below_in_celsius: float
) -> None:
    """Catches a controller that works with the default set point or the default dead band whatever it is given."""
    temperatures = (starts_above_in_celsius, starts_above_in_celsius + 0.1, stops_below_in_celsius, stops_below_in_celsius - 0.1)
    signals = Room(cooling_set_point_in_celsius, deadband_in_kelvin).signals_of_steps(*((value, False) for value in temperatures))
    assert signals == [0.0, -1.0, -1.0, 0.0]


def test_it_does_not_cool_in_the_heating_season() -> None:
    """Catches an air conditioner that cools away the boiler's heat in January, however warm the room is."""
    assert Room().signals_of_steps((30.0, True), (30.0, True)) == [0.0, 0.0]


def test_a_running_machine_stops_with_the_heating_season() -> None:
    """Catches a machine that runs on through the winter, because the boiler keeps the room above its switch-off temperature."""
    assert Room().signals_of_steps((26.0, False), (26.0, True), (25.0, False)) == [-1.0, 0.0, 0.0]


def test_a_pass_leaves_nothing_behind_for_the_next_pass() -> None:
    """Catches a state that an earlier pass of the same step changed."""
    room = Room()
    assert room.signal(26.0) == -1.0
    assert room.signal(25.0) == 0.0, "only a committed state keeps the machine on inside the band"


def test_a_forced_pass_sends_the_signal() -> None:
    """Catches a pass that returns early and leaves the machine with the signal of another step."""
    assert Room().signal(26.0, force_convergence=True) == -1.0


def test_its_inputs_are_the_same_in_every_pass_of_a_step() -> None:
    """Catches the indoor temperature of the running pass, which would make the result depend on the order of evaluation."""
    controller = Room().controller
    connections = [
        (connection.source_class_name, connection.source_output_name)
        for connections in controller.default_connections.values()
        for connection in connections
    ]
    assert sorted(connections) == [
        ("Building", "TemperatureIndoorAirAtStartOfStepInCelsius"),
        ("HeatingCurveController", "HeatingSeason"),
        ("RoomThermostat", "EffectiveSetCoolingTemperatureInCelsius"),
    ]


@pytest.mark.parametrize("deadband_in_kelvin", [-0.5, 0.0, float("nan"), float("inf")])
def test_a_dead_band_that_would_switch_wrongly_is_refused(deadband_in_kelvin: float) -> None:
    """Catches a machine that switches every step, the wrong way round or never."""
    with pytest.raises(ValueError, match="deadband_k"):
        SimpleAirConditionerControllerConfig(component_id=ComponentID(name="Controller"), deadband_k=deadband_in_kelvin)

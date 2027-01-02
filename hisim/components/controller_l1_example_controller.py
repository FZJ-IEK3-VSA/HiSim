"""Example L1 controller demonstrating a simple hysteresis gas-heater controller.

Provides ``SimpleController`` and ``SimpleControllerConfig`` as a reference
level-1 controller that toggles a gas heater on/off based on a storage
fill-level threshold.
"""


from dataclasses import dataclass
from typing import ClassVar, NamedTuple

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentInput, ComponentOutput, L1ControllerComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.explicit_state_controller import ExplicitStateController
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class SimpleControllerConfig(ConfigBase):
    """Configuration of the example L1 controller: nothing but the controller's identity.

    The two fill levels the controller switches on are class constants of
    :class:`SimpleController`, not fields, so there is nothing to configure and the one preset
    the class ships::

        SimpleControllerConfig.preset_standard("SimpleController")

    takes the instance name and nothing else. ``standard`` is the name because a controller
    with no parameter has nothing to describe.
    """

    MAIN_CLASS = "hisim.components.controller_l1_example_controller.SimpleController"

    #: Structured identity (name, building, unit) of this controller.
    component_id: ComponentID

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "SimpleControllerConfig":
        """The only configuration this controller has: its identity.

        Args:
            name: Instance name of the controller in the simulation.

        Returns:
            The configuration, fully concrete -- the class has neither a plain field beside the
            identity nor a sizable one.
        """
        return cls(component_id=ComponentID(name=name))


class SimpleControllerState(NamedTuple):
    """The controller's whole memory: whether the gas heater is switched on."""

    heater_is_on: bool = False


class SimpleController(ExplicitStateController[SimpleControllerState], L1ControllerComponent):
    """Example L1 controller that toggles a gas heater via storage fill-level hysteresis.

    Reads the fill level of a storage in %, from 0 to 100, and sets a gas-heater power
    output to 1 (on) when the level drops below 40 % and to 0
    (off) when it exceeds 99 %. In between the heater stays as it is.

    It shows how a controller with a memory is written: the memory is one state,
    :meth:`decide` returns the next one and :meth:`publish` writes its outputs.
    :class:`~hisim.explicit_state_controller.ExplicitStateController` saves and restores
    the state and holds the decision in forced passes.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    StorageFillLevel: str = "FillLevelPercent"
    GasHeaterPowerLevel: str = "GasHeaterPowerLevel"

    LOW_FILL_LEVEL_IN_PERCENT: ClassVar[float] = 40.0
    HIGH_FILL_LEVEL_IN_PERCENT: ClassVar[float] = 99.0

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: SimpleControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Initialize the controller and register its input/output channels.

        Args:
            my_simulation_parameters: Parameters of the current simulation.
            config: Configuration providing the structured component identity.
            my_display_config: Optional display configuration; defaults to a new
                DisplayConfig when None.
        """

        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.storage_fill_level_channel: ComponentInput = self.add_input(
            self.component_name,
            SimpleController.StorageFillLevel,
            lt.LoadTypes.ANY,
            lt.Units.PERCENT,
            True,
        )
        self.gas_heater_power_channel: ComponentOutput = self.add_output(
            self.component_name,
            SimpleController.GasHeaterPowerLevel,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description="The share of its greatest power the gas heater is to run at, from 0 (off) to 1.",
        )

    def i_prepare_simulation(self) -> None:
        """Prepare nothing."""

    def initial_state(self) -> SimpleControllerState:
        """Return the state before the first step: the heater is off."""
        return SimpleControllerState()

    def decide(self, *, timestep: int, stsv: SingleTimeStepValues, state: SimpleControllerState) -> SimpleControllerState:
        """Switch the heater on below the low threshold, off above the high one, and leave it in between.

        Args:
            timestep: The step; not used.
            stsv: The values of the pass, with the fill level.
            state: The state at the start of the step.

        Returns:
            The state of this pass.
        """
        fill_level_in_percent = stsv.get_input_value(self.storage_fill_level_channel)
        if fill_level_in_percent < self.LOW_FILL_LEVEL_IN_PERCENT:
            return SimpleControllerState(heater_is_on=True)
        if fill_level_in_percent > self.HIGH_FILL_LEVEL_IN_PERCENT:
            return SimpleControllerState(heater_is_on=False)
        return state

    def publish(self, *, stsv: SingleTimeStepValues, state: SimpleControllerState) -> None:
        """Write 1 while the heater is on, else 0."""
        stsv.set_output_value(self.gas_heater_power_channel, 1 if state.heater_is_on else 0)

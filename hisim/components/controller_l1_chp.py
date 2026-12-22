"""The L1 controller of the modulating CHP: it turns an L2 electricity offer into the CHP's power target."""

from dataclasses import dataclass
from typing import List

from dataclasses_json import dataclass_json

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.component import CostRelevance
from hisim.config import ConfigBase, ComponentID, DisplayConfig, preset
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class CHPControllerConfig(ConfigBase):
    """Configuration of the modulating CHP's L1 controller, whose only law is the pass-through of the L2 offer.

    The controller has no device parameters to configure: the CHP publishes its own limits and turns the target
    electricity into its control signal, and the energy manager coordinates the house. A preset takes the
    instance name and nothing else.
    """

    MAIN_CLASS = "hisim.components.controller_l1_chp.CHPController"

    component_id: ComponentID

    @preset
    @classmethod
    def preset_pass_through(cls, name: str) -> "CHPControllerConfig":
        """Return the one controller: it passes the energy manager's offer to the CHP unchanged.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class CHPController(cp.StatelessComponent, cp.L1ControllerComponent):
    """Commands one modulating CHP with the electricity target the L2 energy manager offers it.

    The controller's first law is a pass-through: the offer is the electrical power the manager wants the CHP to
    produce, in W, and it is commanded unchanged. For example, an offer of 0 W stops the CHP and an offer of 1,200 W
    asks it for 1,200 W; the CHP itself decides how much of that its power band and minimum run and idle times
    permit, so moving the command from the manager to this controller changes no simulation result.

    An L2 controller coordinates the house through signals to L1 controllers; it never commands a device directly.
    This component is the L1 for :class:`~hisim.components.advanced_fuel_cell.CHP`, so the manager's offer reaches a
    controller and the CHP's target comes from that controller. The offer input is mandatory: a CHP whose controller
    no manager offers to is refused at build time, as a battery with an unconnected ``LoadingPowerInput`` was before,
    instead of running a year with an idle CHP.

    The controller holds no state: every pass reads the offer and publishes the same value, so
    :class:`~hisim.component.StatelessComponent` supplies its save and restore hooks.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    #: A controller is no device: it has no capital or operating cost, no consumption and no KPIs of its own.
    MODELS_NO_DEVICE = True

    #: Input: the electricity target the L2 energy manager offers the CHP, in W; 0 stops it.
    ElectricityOfferFromEMSInWatt = "ElectricityOfferFromEMSInWatt"

    #: Output: the electricity target the CHP is commanded to produce, in W; equals the L2 offer in every pass.
    ElectricityTargetInWatt = "ElectricityTargetInWatt"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: CHPControllerConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Declare the offer input and the target output of one CHP.

        Args:
            my_simulation_parameters: The run's parameters.
            config: The controller's configuration, which holds its name.
            my_display_config: Whether the result columns appear in the webtool and report.
        """
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.electricity_offer_from_ems_channel: cp.ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.ElectricityOfferFromEMSInWatt,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT,
            mandatory=True,
        )
        self.electricity_target_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ElectricityTargetInWatt,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT,
            output_description=(
                "The electrical power the CHP is commanded to produce, in W; it equals the L2 offer in every pass. "
                "A command to one device, not an energy flow."
            ),
        )

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Read the L2 offer and command the CHP with the same power, in W.

        The law is a pass-through: an offer of 0 W commands the CHP off and an offer of 1,200 W commands it to
        produce 1,200 W.

        Args:
            timestep: The index of the step, which a stateless controller does not read.
            stsv: The step values the offer is read from and the command written to.
            force_convergence: Whether the simulator forces convergence; the offer has no edge to hold.
        """
        del timestep, force_convergence
        offer_in_watt = stsv.get_input_value(self.electricity_offer_from_ems_channel)
        stsv.set_output_value(self.electricity_target_channel, offer_in_watt)

    def write_to_report(self) -> List[str]:
        """Return the controller's configuration as report lines."""
        return self.config.get_string_dict()

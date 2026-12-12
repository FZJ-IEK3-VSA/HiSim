"""The L1 controller of the home battery: it turns an L2 electricity offer into the battery's power set point."""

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
class BatteryControllerConfig(ConfigBase):
    """Configuration of the home battery's L1 controller, whose only law is the pass-through of the L2 offer.

    The controller has no device parameters to configure: the battery publishes its own charging limits from its
    physics, and the energy manager coordinates the house. A preset takes the instance name and nothing else.
    """

    MAIN_CLASS = "hisim.components.controller_l1_battery.BatteryController"

    component_id: ComponentID

    @preset
    @classmethod
    def preset_pass_through(cls, name: str) -> "BatteryControllerConfig":
        """Return the one controller: it passes the energy manager's offer to the battery unchanged.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class BatteryController(cp.StatelessComponent, cp.L1ControllerComponent):
    """Commands one home battery with the surplus the L2 energy manager offers it.

    The controller's first law is a pass-through: positive means the battery is to charge with that power, in W, and
    negative means it may discharge to cover a deficit. For example, an offer of 3,000 W commands 3,000 W of charging
    and an offer of -500 W commands 500 W of discharging. The battery itself decides how much of the command its
    state of charge and its inverter permit, so moving the decision from the manager to this controller changes no
    simulation result.

    An L2 controller coordinates the house through signals to L1 controllers; it never commands a device directly.
    This component is the L1 for :class:`~hisim.components.advanced_battery_bslib.Battery`, so the manager's offer
    reaches a controller and the battery's set point comes from that controller. With no manager in the system the
    unconnected offer reads 0 W and the controller commands an idle battery, as an unconnected
    ``LoadingPowerInput`` did before.

    The controller holds no state: every pass reads the offer and publishes the same value, so
    :class:`~hisim.component.StatelessComponent` supplies its save and restore hooks.
    """

    cost_relevance = CostRelevance.FREE_OF_COST

    #: A controller is no device: it has no capital or operating cost, no consumption and no KPIs of its own.
    MODELS_NO_DEVICE = True

    #: Input: the surplus the L2 energy manager offers, in W; negative for a deficit the battery may cover.
    ElectricityOfferFromEMSInWatt = "ElectricityOfferFromEMSInWatt"

    #: Output: the battery's AC power set point, in W; positive while charging, negative while discharging.
    LoadingPowerSetpointInWatt = "LoadingPowerSetpointInWatt"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: BatteryControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Declare the offer input and the set-point output of one battery.

        Args:
            my_simulation_parameters: The run's parameters.
            config: The controller's configuration, which holds its name.
            my_display_config: Whether the result columns appear in the webtool and report.
        """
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
            mandatory=False,
        )
        self.loading_power_setpoint_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.LoadingPowerSetpointInWatt,
            load_type=lt.LoadTypes.ELECTRICITY,
            unit=lt.Units.WATT,
            output_description=(
                "The AC power the battery is to take in, in W; positive while charging, negative while discharging. "
                "It equals the L2 offer in every pass. A command to one device, not an energy flow."
            ),
        )

    @staticmethod
    def loading_power_setpoint_in_watt(*, electricity_offer_in_watt: float) -> float:
        """Return the battery's AC power set point from the L2 offer, in W.

        The first law is a pass-through: the L1 controller leaves the L2 coordination decision unchanged, so positive
        offers command charging and negative offers command discharging. For example, 3,000 W gives 3,000 W,
        -500 W gives -500 W and 0 W gives an idle battery.

        Args:
            electricity_offer_in_watt: The surplus the energy manager offers, in W; negative for a deficit.

        Returns:
            The battery's power set point, in W.
        """
        return electricity_offer_in_watt

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Read the L2 offer and command the battery with the same power, in W.

        Args:
            timestep: The index of the step, which a stateless controller does not read.
            stsv: The step values the offer is read from and the command written to.
            force_convergence: Whether the simulator forces convergence; the offer has no edge to hold.
        """
        del timestep, force_convergence
        offer_in_watt = stsv.get_input_value(self.electricity_offer_from_ems_channel)
        stsv.set_output_value(
            self.loading_power_setpoint_channel,
            self.loading_power_setpoint_in_watt(electricity_offer_in_watt=offer_in_watt),
        )

    def write_to_report(self) -> List[str]:
        """Return the controller's configuration as report lines."""
        return self.config.get_string_dict()

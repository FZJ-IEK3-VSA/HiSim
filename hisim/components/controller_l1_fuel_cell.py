"""Controller L1 for the fuel cell."""

from typing import List
from dataclasses import dataclass
from dataclasses_json import dataclass_json
from hisim.config import ConfigBase, ComponentID, DisplayConfig, preset
from hisim.component import L1ControllerComponent, ComponentInput, ComponentOutput, SingleTimeStepValues

from hisim import loadtypes as lt
from hisim.simulationparameters import SimulationParameters
from hisim.economics.facts import CostRelevance


@dataclass_json
@dataclass
class FuelCellControllerConfig(ConfigBase):
    """Output band and start-up times the L1 controller drives one fuel cell within.

    The controller asks the cell for the demand it is handed, clipped into the band
    ``min_output`` … ``max_output``, holds it at ``standby_load`` when the demand falls short
    and counts the warm or cold start time off before it lets the cell produce again. The
    machine it is sized to is :meth:`preset_pem`'s::

        FuelCellControllerConfig.preset_pem("FuelCellController")
    """

    MAIN_CLASS = "hisim.components.controller_l1_fuel_cell.FuelCellController"

    component_id: ComponentID
    #: Nominal electrical output of the controlled cell, in kW.
    nom_output: float = 100.0
    #: Lowest output the cell may be run at, in kW; below it the controller goes to standby.
    min_output: float = 10.0
    #: Highest output the controller asks for, in kW; anything above it is not provided.
    max_output: float = 110.0
    #: Output the cell is held at while it is idle but not switched off, in kW.
    standby_load: float = 10.0
    #: Seconds a warm cell needs before it produces again.
    warm_start_time: float = 70.0
    #: Seconds a cold cell needs before it produces again.
    cold_start_time: float = 1800.0
    # control_strategy_deactivation: str <-- 'standby' or 'off'

    @preset(note="the 100 kW PEM cell of generic_fuel_cell")
    @classmethod
    def preset_pem(cls, name: str) -> "FuelCellControllerConfig":
        """The controller of the 100 kW PEM cell, running between 10 and 110 kW.

        The field defaults match :meth:`FuelCellConfig.preset_pem` band for band, with a 10 kW
        standby output and start times of 70 s warm and 1800 s cold. The preset is named after
        that machine rather than ``standard``: the band is the cell's, and the two are meant to
        be read together.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            FuelCellControllerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class FuelCellController(L1ControllerComponent):
    """Fuel Cell Controller class."""

    cost_relevance = CostRelevance.FREE_OF_COST

    # Inputs
    DemandProfile = "DemandProfile"

    # Outputs
    CurrentMode = "CurrentMode"
    PowerTarget = "PowerTarget"
    ShutdownCount = "ShutdownCount"
    StandbyCount = "StandbyCount"
    PowerNotProvided = "PowerNotProvided"
    OffCount = "OffCount"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: FuelCellControllerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initialize the class."""
        self.controllerconfig = config

        self.nom_output = config.nom_output
        self.min_output = config.min_output
        self.max_output = config.max_output
        self.standby_load = config.standby_load
        self.warm_start_time = config.warm_start_time
        self.cold_start_time = config.cold_start_time
        self.curtailed_load_count = 0

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        # =================================================================================================================================
        # Input channels

        # Getting the load input
        self.demand_profile: ComponentInput = self.add_input(
            self.component_name,
            FuelCellController.DemandProfile,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,  # KILOWATT
            True,
        )

        # =================================================================================================================================
        # Output channels

        self.power_target: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.PowerTarget,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            output_description="Power to be generated",
        )

        self.current_mode_fuel_cell: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.CurrentMode,
            lt.LoadTypes.ACTIVATION,
            lt.Units.ANY,
            output_description="current mode of fuel cell",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.shut_down_count: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.ShutdownCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Counts the shut down cycles",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.standby: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.StandbyCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Counts the standby cycles",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.power_not_provided: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.PowerNotProvided,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KWH,
            output_description="Sums up the energy which can not be provided from the system",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.total_off_count: ComponentOutput = self.add_output(
            self.component_name,
            FuelCellController.OffCount,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Total count of switching off",
            aggregation=lt.OutputAggregation.LAST,
        )

        # =================================================================================================================================
        # Initialize variables

        self.standby_count = 0.0
        self.current_state = "OFF"  # standby
        self.power_not_provided_count = 0.0
        self.off_count = 0.0
        self.activation_runtime = 0.0

        self.standby_count_previous = self.standby_count
        self.current_state_previous = self.current_state
        self.power_not_provided_count_previous = self.power_not_provided_count
        self.off_count_previous = self.off_count
        self.activation_runtime_previous = self.activation_runtime

    def load_check(self, current_demand, min_output, max_output, standby_load):
        """Make a load check.

        ``power_not_provided_count`` accumulates the *energy* (in kWh) that the
        fuel cell cannot deliver.  Each per-timestep power deficit in kW is
        therefore scaled by the timestep duration ``dt`` (in hours) before being
        added, so the total is independent of the simulation resolution.
        """
        dt = self.my_simulation_parameters.seconds_per_timestep / 3600.0

        if current_demand > max_output:
            current_demand_to_system = max_output
            self.power_not_provided_count += (current_demand - max_output) * dt
            state = "ON"

        elif min_output <= current_demand <= max_output:
            current_demand_to_system = current_demand
            self.power_not_provided_count += 0.0
            state = "ON"

        elif standby_load <= current_demand < min_output:
            current_demand_to_system = standby_load
            self.power_not_provided_count += (current_demand - standby_load) * dt
            state = "STANDBY"

        else:
            current_demand_to_system = 0.0
            self.power_not_provided_count += current_demand * dt
            state = "OFF"

        return current_demand_to_system, state, self.power_not_provided_count

    def state_check(self, target_state, cold_start_time_to_min, warm_start_time_to_min):
        """Make a state check."""

        if target_state == "OFF":
            # System switches OFF
            if self.current_state == "ON":
                self.current_state = "Switching OFF"
                self.off_count += 1
            else:
                self.current_state = "OFF"

        elif target_state == "STANDBY":
            # System switches STANDY
            if self.current_state in ("OFF", "StartingfromOFF"):
                self.current_state = "OFF"
            if self.current_state == "ON":
                self.current_state = "Switching STANDBY"
                self.standby_count += 1
            else:
                self.current_state = "STANDBY"

        else:
            # Test start
            if self.current_state in ["Starting from OFF", "Starting from STANDBY"]:
                # pdb.set_trace()
                if self.activation_runtime <= self.my_simulation_parameters.seconds_per_timestep:
                    self.current_state = "Starting to min"
                    # pdb.set_trace()
                else:
                    self.activation_runtime -= self.my_simulation_parameters.seconds_per_timestep
                    # pdb.set_trace()
                    # self.current_state = self.current_state
                    # starting to min auch unten aufnehmen um so min_load zu verteilen. "Starting to min" kann verwendet werden,
                    # da wenn wir wir durch die else: bedingungen da wieder raus kommen (theoretisch ;))

            # Test end
            elif self.current_state == "OFF":
                self.current_state = "Starting from OFF"
                self.activation_runtime = cold_start_time_to_min
            elif self.current_state == "STANDBY":
                self.current_state = "Starting from STANDBY"
                self.activation_runtime = warm_start_time_to_min
            else:
                if self.activation_runtime > self.my_simulation_parameters.seconds_per_timestep:
                    self.activation_runtime -= self.my_simulation_parameters.seconds_per_timestep
                    # self.current_state = self.current_state
                # elif self.activation_runtime <= self.my_simulation_parameters.seconds_per_timestep:
                #    self.activation_runtime -= self.my_simulation_parameters.seconds_per_timestep
                #    self.current_state = self.current_state
                # elif self.activation_runtime <= 0.0:
                else:
                    self.activation_runtime = 0.0
                    self.current_state = "ON"

        return self.current_state, self.activation_runtime

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation."""
        pass

    def i_save_state(self) -> None:
        """Saves the state."""
        self.standby_count_previous = self.standby_count
        self.current_state_previous = self.current_state
        self.power_not_provided_count_previous = self.power_not_provided_count
        self.off_count_previous = self.off_count
        self.activation_runtime_previous = self.activation_runtime

    def i_restore_state(self) -> None:
        """Restores the state."""
        self.standby_count = self.standby_count_previous
        self.current_state = self.current_state_previous
        self.power_not_provided_count = self.power_not_provided_count_previous
        self.off_count = self.off_count_previous
        self.activation_runtime = self.activation_runtime_previous

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate the component."""
        if force_convergence:
            return

        # current_demand = stsv.get_input_value(self.demand_profile)
        """
        self.nom_output = config.nom_output
        self.min_output = config.min_output
        self.max_output = config.max_output
        self.warm_start_time = config.warm_start_time
        self.cold_start_time = config.cold_start_time
        """
        warm_start_time_to_min = self.warm_start_time * (self.min_output / self.nom_output)
        cold_start_time_to_min = self.cold_start_time * (self.min_output / self.nom_output)

        (current_load_to_system, state, self.curtailed_load_count) = self.load_check(
            (abs(stsv.get_input_value(self.demand_profile))),
            self.min_output,
            self.max_output,
            self.standby_load,
        )  # change standby time
        # pdb.set_trace()
        (self.current_state, self.activation_runtime) = self.state_check(
            state, cold_start_time_to_min, warm_start_time_to_min
        )

        # pdb.set_trace
        if self.current_state in ["OFF", "Starting from OFF", "Switching OFF"]:
            stsv.set_output_value(self.power_target, 0.0)
            stsv.set_output_value(self.current_mode_fuel_cell, -1)
        elif self.current_state in [
            "STANDBY",
            "Starting from STANDBY",
            "Switching STANDBY",
        ]:
            stsv.set_output_value(self.power_target, self.standby_load)
            stsv.set_output_value(self.current_mode_fuel_cell, 0)
        elif self.current_state == "Starting to min":
            # pdb.set_trace()
            stsv.set_output_value(self.power_target, self.min_output)
            stsv.set_output_value(self.current_mode_fuel_cell, 1)

        else:
            stsv.set_output_value(self.power_target, current_load_to_system)
            stsv.set_output_value(self.current_mode_fuel_cell, 1)

        stsv.set_output_value(self.power_not_provided, self.power_not_provided_count)
        stsv.set_output_value(self.total_off_count, self.off_count)
        stsv.set_output_value(self.standby, self.standby_count)

    def write_to_report(self) -> List[str]:
        """Writes a report."""
        lines = []
        lines.append("Controller: " + self.component_name)
        return lines

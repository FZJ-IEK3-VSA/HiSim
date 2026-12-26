"""Generic hydrogen storage module."""

# clean
# -*- coding: utf-8 -*-
# Owned
from typing import Optional, List, Tuple
from dataclasses import dataclass
from dataclasses_json import dataclass_json

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components import generic_chp
from hisim.components import generic_electrolyzer
from hisim.simulationparameters import SimulationParameters
from hisim.config import ConfigBase, ComponentID, DisplayConfig
from hisim.contracts.cost_facts import CostRelevance

__authors__ = "Frank Burkrad, Maximilian Hillen"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt"]
__license__ = ""
__version__ = ""
__maintainer__ = "Johanna Ganglbauer"
__email__ = "johanna.ganglbauer@4wardenergy.at"
__status__ = ""


@dataclass_json
@dataclass
class GenericHydrogenStorageConfig(ConfigBase):
    """Generic hydrogen storage config class."""

    component_id: ComponentID
    #: priority of the device in hierachy: the higher the number the lower the priority
    source_weight: int
    #: minimal fill state of the hydrogen storage in kg of hydrogen
    min_capacity: float
    #: maximal capacity of the hydrogen storage in kg of hydrogen
    max_capacity_in_kg: float
    #: maximal charge rate of the hydrgoen storage in kg/s
    max_charging_rate: float
    #: maximal discharge rate of the hydrgoen storage in kg/s
    max_discharging_rate: float
    #: energy demand for the charging process in Wh/kg
    energy_for_charge: float
    #: energy demand for the discharging process in Wh/kg
    energy_for_discharge: float
    #: permanent hydrogen loss in % per day
    loss_factor_per_day: float

    @staticmethod
    def get_default_config(
        capacity: float = 200,
        max_charging_rate: float = 2 / 3600,
        max_discharging_rate: float = 2 / 3600,
        source_weight: int = 1,
        component_id: Optional[ComponentID] = None,
    ) -> "GenericHydrogenStorageConfig":
        """Returns default configuration for hydrogen storage.

        Args:
            capacity: maximum storage capacity in kg of hydrogen.
            max_charging_rate: maximum charging rate in kg/s.
            max_discharging_rate: maximum discharging rate in kg/s.
            source_weight: priority of the device in hierarchy (lower number = higher
                priority).
            component_id: Structured identity (name, building, unit) of the storage.

        Returns:
            A GenericHydrogenStorageConfig with zero losses, zero charge/discharge
            energy demand, and the given capacity and rates.
        """
        if component_id is None:
            component_id = ComponentID(name="HydrogenStorage")
        config = GenericHydrogenStorageConfig(
            component_id=component_id,
            source_weight=source_weight,
            min_capacity=0,
            max_capacity_in_kg=capacity,
            max_charging_rate=max_charging_rate,
            max_discharging_rate=max_discharging_rate,
            energy_for_charge=0,
            energy_for_discharge=0,
            loss_factor_per_day=0,
        )
        return config


class GenericHydrogenStorageState:
    """Generic hydrogen storage state that saves the state of the hydrogen storage."""

    def __init__(self, fill_level_kg: float = 0) -> None:
        """Initialize the hydrogen storage state.

        Args:
            fill_level_kg: initial hydrogen fill level in kg.
        """
        self.fill_level_kg = fill_level_kg

    def clone(self) -> "GenericHydrogenStorageState":
        """Clones the state."""
        return GenericHydrogenStorageState(fill_level_kg=self.fill_level_kg)


class GenericHydrogenStorage(cp.Component):
    """Generic hydrogen storage is a simple implementation of a hydrogen storage.

    Components to connect to:
    (1) Fuel cell (generic_CHP)
    (2) Electrolyzer (generic_electrolyzer)
    """

    cost_relevance = CostRelevance.PRICED

    # input
    HydrogenInput = "HydrogenInput"  # kg/s
    HydrogenOutput = "HydrogenOutput"  # kg/s

    # output
    HydrogenSOC = "HydrogenSOC"  # %

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: GenericHydrogenStorageConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initialize the generic hydrogen storage component.

        Args:
            my_simulation_parameters: simulation parameters providing timestep
                duration and other global settings.
            config: configuration defining capacity, charge/discharge rates,
                losses, and energy demands.
            my_display_config: display configuration for the component.
        """
        self.my_simulation_parameters = my_simulation_parameters
        self.config: GenericHydrogenStorageConfig = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.config = config
        self.loss_factor_per_timestep: float = (
            (config.loss_factor_per_day / 100) * self.my_simulation_parameters.seconds_per_timestep / (24 * 3600)
        )
        self.state: GenericHydrogenStorageState = GenericHydrogenStorageState()
        self.previous_state: GenericHydrogenStorageState = GenericHydrogenStorageState()

        self.hydrogen_input_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HydrogenInput,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            True,
        )
        self.hydrogen_output_channel: cp.ComponentInput = self.add_input(
            self.component_name,
            self.HydrogenOutput,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            True,
        )

        self.hydrogen_soc: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HydrogenSOC,
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.PERCENT,
            postprocessing_flag=[lt.InandOutputType.STORAGE_CONTENT],
            output_description="Hydrogen state of charge in %",
        )

        self.add_default_connections(self.get_default_connections_from_generic_electrolyzer())
        self.add_default_connections(self.get_default_connections_from_generic_chp())

    def i_prepare_simulation(self) -> None:
        """Prepare the simulation (no-op for this component).

        This component has no pre-simulation setup requirements.
        """
        pass

    def get_default_connections_from_generic_chp(self) -> List[cp.ComponentConnection]:
        """Get default connections from generic chp.

        Returns:
            A list of ComponentConnection linking the storage's hydrogen output
            (resp. input) to the corresponding CHP / electrolyzer output field.
        """

        connections: List[cp.ComponentConnection] = []
        chp_classname = generic_chp.SimpleCHP.get_classname()
        connections.append(
            cp.ComponentConnection(
                GenericHydrogenStorage.HydrogenOutput,
                chp_classname,
                generic_chp.SimpleCHP.FuelDelivered,
            )
        )
        return connections

    def get_default_connections_from_generic_electrolyzer(
        self,
    ) -> List[cp.ComponentConnection]:
        """Get default connections from generic electrolyzer.

        Returns:
            A list of ComponentConnection linking the storage's hydrogen output
            (resp. input) to the corresponding CHP / electrolyzer output field.
        """

        connections: List[cp.ComponentConnection] = []
        electrolyzer_classname = generic_electrolyzer.GenericElectrolyzer.get_classname()
        connections.append(
            cp.ComponentConnection(
                GenericHydrogenStorage.HydrogenInput,
                electrolyzer_classname,
                generic_electrolyzer.GenericElectrolyzer.HydrogenOutput,
            )
        )
        return connections

    def store(self, charging_rate: float) -> Tuple[float, float, float]:
        """Store hydrogen in the tank for one simulation timestep.

        The requested ``charging_rate`` is first clipped to the configured
        ``max_charging_rate`` and then further reduced if the remaining free
        capacity (``max_capacity_in_kg - state.fill_level_kg``) cannot hold the full amount
        over one timestep. The state of charge (``state.fill_level_kg`` in kg) is
        increased by the amount actually stored, and the electrical power
        demand of the charging process is computed from
        ``energy_for_charge`` (Wh/kg).

        :param charging_rate: requested hydrogen charging rate in kg/s.
        :return: a tuple ``(actual_charging_rate, power_demand_w,
            delta_not_stored_kg_s)`` where ``actual_charging_rate`` is the
            rate in kg/s that was actually accepted, ``power_demand_w`` is the
            resulting electrical power demand in W (charging_rate *
            energy_for_charge * 3.6e3), and ``delta_not_stored_kg_s`` is the
            portion of the requested rate in kg/s that could not be stored
            because of the charging-rate or capacity limits.
        """

        # limitation of charging rate
        delta_not_stored: float = 0
        if charging_rate > self.config.max_charging_rate:
            delta_not_stored += charging_rate - self.config.max_charging_rate
            charging_rate = self.config.max_charging_rate

        # limitation of storage size
        if (
            self.state.fill_level_kg + charging_rate * self.my_simulation_parameters.seconds_per_timestep
            < self.config.max_capacity_in_kg
        ):
            # fits completely
            self.state.fill_level_kg += charging_rate * self.my_simulation_parameters.seconds_per_timestep

        elif self.state.fill_level_kg >= self.config.max_capacity_in_kg:
            # tank is already full
            delta_not_stored += charging_rate
            charging_rate = 0

        else:
            # fits partially
            # returns amount which an be put in
            amount_stored = self.config.max_capacity_in_kg - self.state.fill_level_kg
            self.state.fill_level_kg += amount_stored
            delta_not_stored = charging_rate - amount_stored / self.my_simulation_parameters.seconds_per_timestep
            charging_rate = amount_stored / self.my_simulation_parameters.seconds_per_timestep

        power_demand_w = charging_rate * self.config.energy_for_charge * 3.6e3
        return charging_rate, power_demand_w, delta_not_stored

    def withdraw(self, discharging_rate: float) -> Tuple[float, float, float]:
        """Withdraw hydrogen from the tank for one simulation timestep.

        The requested ``discharging_rate`` is first clipped to the configured
        ``max_discharging_rate`` and then further reduced if the available
        hydrogen above the ``min_capacity`` floor cannot cover the full
        request over one timestep. The state of charge (``state.fill_level_kg`` in kg)
        is decreased by the amount actually released, and the electrical
        power demand of the discharging process is computed from
        ``energy_for_discharge`` (Wh/kg).

        :param discharging_rate: requested hydrogen discharging rate in kg/s.
        :return: a tuple ``(actual_discharging_rate, power_demand_w,
            delta_not_released_kg_s)`` where ``actual_discharging_rate`` is
            the rate in kg/s that was actually provided, ``power_demand_w``
            is the resulting electrical power demand in W (discharging_rate *
            energy_for_discharge * 3.6e3), and ``delta_not_released_kg_s`` is
            the portion of the requested rate in kg/s that could not be
            released because of the discharging-rate limit or the
            ``min_capacity`` floor.
        """

        # limitations of discharging rate
        delta_not_released: float = 0
        if discharging_rate > self.config.max_discharging_rate:
            delta_not_released += discharging_rate - self.config.max_discharging_rate
            discharging_rate = self.config.max_discharging_rate

        if (
            self.state.fill_level_kg
            > self.config.min_capacity + discharging_rate * self.my_simulation_parameters.seconds_per_timestep
        ):
            # has enough
            self.state.fill_level_kg -= discharging_rate * self.my_simulation_parameters.seconds_per_timestep

        elif self.state.fill_level_kg <= self.config.min_capacity:
            # empty
            delta_not_released += discharging_rate
            discharging_rate = 0

        else:
            # can provide hydrogen partially,
            # added recently :but in this case to simplify work of CHP, say that no hydrogen can be provided
            amount_released = self.state.fill_level_kg - self.config.min_capacity
            self.state.fill_level_kg -= amount_released
            delta_not_released = discharging_rate - amount_released / self.my_simulation_parameters.seconds_per_timestep
            discharging_rate = amount_released / self.my_simulation_parameters.seconds_per_timestep

        power_demand_w = discharging_rate * self.config.energy_for_discharge * 3.6e3
        return discharging_rate, power_demand_w, delta_not_released

    def storage_losses(self) -> None:
        """Apply the standing hydrogen losses for one simulation timestep.

        Reduces ``self.state.fill_level_kg`` (in kg) by the configured permanent daily
        loss scaled to the timestep length, i.e. by
        ``self.loss_factor_per_timestep`` (``loss_factor_per_day`` converted from a daily
        percentage to a per-timestep fraction). This models the continuous
        leakage/boil-off of the storage and returns nothing.
        """
        self.state.fill_level_kg -= self.state.fill_level_kg * self.loss_factor_per_timestep

    def i_save_state(self) -> None:
        """Saves the state."""
        self.previous_state = self.state.clone()

    def i_restore_state(self) -> None:
        """Restores the state."""
        self.state = self.previous_state.clone()

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate one timestep of hydrogen storage charge/discharge and losses.

        Reads the hydrogen input (charging) and output (discharging) rates from
        the timestep values. If both are positive simultaneously, the net flow is
        computed so only one of `store` or `withdraw` is invoked. Standing losses
        are applied via `storage_losses`, and the resulting state of charge in
        percent is written to the `HydrogenSOC` output.

        Args:
            timestep: current simulation timestep index.
            stsv: single-timestep values object for reading inputs and writing
                outputs.
            force_convergence: unused by this component; accepted for interface
                compatibility.

        Raises:
            ValueError: if the charging or discharging rate read from inputs is
                negative.
        """

        # get input values
        charging_rate = stsv.get_input_value(self.hydrogen_input_channel)
        discharging_rate = stsv.get_input_value(self.hydrogen_output_channel)

        if charging_rate < 0:
            raise ValueError(f"trying to charge with negative amount: {charging_rate}")
        if discharging_rate < 0:
            raise ValueError(f"trying to discharge with negative amount: {discharging_rate}")

        if charging_rate > 0 and discharging_rate > 0:
            # simultaneous charging and discharging has to be prevented
            # hydrogen can be used directly: the net flow determines whether
            # the storage effectively charges or discharges
            net_hydrogen_rate = charging_rate - discharging_rate
            if net_hydrogen_rate >= 0:
                charging_rate = net_hydrogen_rate
                discharging_rate = 0
            else:
                charging_rate = 0
                discharging_rate = -net_hydrogen_rate

        if charging_rate > 0:
            _, _, _ = self.store(charging_rate)

        if discharging_rate > 0:
            _, _, _ = self.withdraw(discharging_rate)

        self.storage_losses()

        # delta not released and delta not stored is not used so far -> must be taken into account later
        hydrogen_soc_percent = 100 * self.state.fill_level_kg / self.config.max_capacity_in_kg

        stsv.set_output_value(self.hydrogen_soc, hydrogen_soc_percent)

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Double-check outputs (no-op for this component).

        Args:
            timestep: current simulation timestep index.
            stsv: single-timestep values object.
        """
        # alle ausgabewerte die zu überprüfen sind können hiermit fehlerausgabeüberprüft werden
        pass

    def write_to_report(self):
        """Writes the information of the current component to the report.

        Returns:
            A string dictionary representation of the storage configuration suitable
            for inclusion in the simulation report.
        """
        return self.config.get_string_dict()

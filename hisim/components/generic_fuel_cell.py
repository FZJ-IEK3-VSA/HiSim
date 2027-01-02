"""Generic fuel cell component modelling hydrogen-to-electricity conversion."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Tuple

import numpy as np
import pandas as pd
from dataclasses_json import dataclass_json
from scipy.interpolate import interp1d

from hisim import component as cp, loadtypes as lt, utils
from hisim.component import ComponentInput, ComponentOutput, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.energy_ratio import EnergyRatio, EnergyRatioName
from hisim.physics_constants import PhysicsConfig
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class FuelCellConfig(ConfigBase):
    """Electrical band, hydrogen flow and cell data of one fuel cell.

    The machine burns hydrogen into electricity between ``min_output_in_kilowatt`` and
    ``max_output_in_kilowatt``, as fast as the two ramp rates allow, and the component reads
    its efficiency off a polarization curve the cell data indexes. The one machine this
    library states is :meth:`preset_pem`::

        FuelCellConfig.preset_pem("FuelCell")
    """

    MAIN_CLASS = "hisim.components.generic_fuel_cell.FuelCell"

    component_id: ComponentID
    #: Cell technology as the polarization data spells it; ``"PEM"`` is the one it carries.
    type: str = "PEM"
    #: Nominal electrical output of the cell, in kW.
    nom_output_in_kilowatt: float = 100.0  # [kW]
    #: Highest electrical output the cell reaches, in kW.
    max_output_in_kilowatt: float = 110.0  # [kW]
    #: Lowest output the cell may be run at, in kW.
    min_output_in_kilowatt: float = 10.0  # [kW]
    #: Hydrogen volume flow at the nominal output, in m3/h.
    nom_h2_flow_rate_in_m3_per_h: float = 65.64  # [m^3/h]
    #: Faraday efficiency of the cell, the share of the current the reaction actually carries.
    faraday_eff: float = 0.90
    #: Nominal current density of the cell, in A/cm2.
    i_cell_nom_in_ampere_per_cm2: float = 0.52
    #: How fast the output may rise, in percent of the nominal output per second.
    ramp_up_rate_in_percent_per_s: float = 0.1  # [%/s]
    #: How fast the output may fall, in percent of the nominal output per second.
    ramp_down_rate_in_percent_per_s: float = 0.2  # [%/s]
    # H_s_h2 = 33.33 #kWh/kg

    @preset(note="proton-exchange-membrane cell, 100 kW nominal")
    @classmethod
    def preset_pem(cls, name: str) -> "FuelCellConfig":
        """The 100 kW proton-exchange-membrane cell, the only fuel cell this library states.

        The field defaults are that machine: a PEM stack rated at 100 kW, running between 10
        and 110 kW, consuming 65.64 m3 of hydrogen an hour at the nominal point, with a Faraday
        efficiency of 0.90, 0.52 A/cm2 of nominal current density and ramps of 0.1 and 0.2 %/s.
        The variant names the preset -- PEM is what the polarization curve behind it belongs to
        -- since a table of other machines was never in this repository to read.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            FuelCellConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))


class FuelCell(cp.PhysicsComponent):
    """PEM fuel cell component that converts hydrogen into electricity.

    The fuel cell consumes hydrogen and oxygen to generate electrical power,
    producing water as a by-product. The power output tracks the configured
    electricity demand subject to minimum/maximum power limits and ramp-rate
    constraints. Efficiency is derived from a polarization curve that maps the
    cell current density to the cell voltage, from which the hydrogen
    consumption rate is interpolated for the current operating point.

    Its energy ports: the hydrogen it consumes as a mass flow in kg/s, ``CurrentHydrogenFlowRate`` (``CONSUMPTION`` of
    hydrogen, which the balance counts by its lower heating value), the electricity it produces, ``PowerOutput``
    (``PRODUCTION``), and the difference of the two, ``ConversionLossInWatt`` (``LOSS`` of hydrogen): the heat the cell
    releases, which nothing uses. The consumption rates are computed in kg/h (its nominal flow is read as kg/h)
    and the hydrogen, oxygen and water flows are published in kg/s. For example,
    0.6247 kg/h of hydrogen are published as 1.735e-4 kg/s, which the balance counts as 20.82 kW of hydrogen.
    """

    cost_relevance = CostRelevance.PRICED

    #: The lower heating value of hydrogen, in J/kg: the energy the hydrogen port counts per kilogram.
    HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = PhysicsConfig.get_properties_for_energy_carrier(
        lt.LoadTypes.GREEN_HYDROGEN
    ).lower_heating_value_in_joule_per_kg
    #: Seconds per hour, to turn the hydrogen consumption rate in kg/h into kg/s.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    #: Watts per kilowatt: the power is held in kW and published in W.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0
    #: The file of the inputs folder with the polarization curves of the technologies.
    POLARIZATION_CURVE_FILE_NAME: ClassVar[str] = "polarization_curve_data_fc.json"

    # Inputs
    DemandProfile = "DemandProfile"
    ControlSignal = "ControlSignal"

    # Outputs
    FuelCellState = "FuelCellState"
    WaterflowOutput = "WaterflowOutput"
    PowerOutput = "PowerOutput"
    TotalEnergyProduced = "TotalEnergyProduced"

    HydrogenDemand = "HydrogenDemand"
    OxygenDemand = "OxygenDemand"
    CurrentHydrogenFlowRate = "CurrentHydrogenFlowRate"
    CurrentOxygenFlowRate = "CurrentOxygenFlowRate"
    CurrentWaterFlowRate = "CurrentWaterFlowRate"
    TotalHydrogenConsumed = "TotalHydrogenConsumed"
    TotalOxygenConsumed = "TotalOxygenConsumed"
    TotalWaterProduced = "TotalWaterProduced"
    NumberofCycles = "NumberofCycles"
    TotalRampUpTime = "TotalRampUpTime"
    TotalRampDownTime = "TotalRampDownTime"
    CurrentEfficiency = "CurrentEfficiency"
    OperatingTime = "OperatingTime"
    #: The hydrogen consumed in the step minus the electricity produced, in W.
    ConversionLossInWatt = "ConversionLossInWatt"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: FuelCellConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ):
        """Constructs all the neccessary attributes."""
        self.fuelcellconfig = config

        self.technology_type = config.type
        self.nom_output_in_kilowatt = config.nom_output_in_kilowatt
        self.max_output_in_kilowatt = config.max_output_in_kilowatt
        self.min_output_in_kilowatt = config.min_output_in_kilowatt
        self.nom_h2_flow_rate_in_m3_per_h = config.nom_h2_flow_rate_in_m3_per_h
        self.faraday_eff = config.faraday_eff
        self.i_cell_nom_in_ampere_per_cm2 = config.i_cell_nom_in_ampere_per_cm2
        self.ramp_up_rate_in_percent_per_s = config.ramp_up_rate_in_percent_per_s
        self.ramp_down_rate_in_percent_per_s = config.ramp_down_rate_in_percent_per_s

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
        self.demand_profile_target: ComponentInput = self.add_input(
            self.component_name,
            FuelCell.DemandProfile,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            True,
        )

        self.control_signal: ComponentInput = self.add_input(
            self.component_name,
            FuelCell.ControlSignal,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            True,
        )
        # =================================================================================================================================
        # Output channels
        # Set state output
        self.fuel_cell_state: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.FuelCellState,
            lt.LoadTypes.ACTIVATION,
            lt.Units.ANY,
            output_description="Current state of the fuel cell",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.total_energy_produced: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.TotalEnergyProduced,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KWH,
            output_description="Total energy produced for demand",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.produced_water: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.WaterflowOutput,
            lt.LoadTypes.WATER,
            lt.Units.KG_PER_SEC,
            output_description="Current water flow rate",
        )

        self.current_power_output: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.PowerOutput,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,  # for hosuehold use case
            postprocessing_flag=[
                lt.InandOutputType.ELECTRICITY_PRODUCTION,
                lt.ComponentType.FUEL_CELL,
            ],
            output_description="The electricity the fuel cell produces in the step, in W, >= 0.",
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )
        self.conversion_loss_channel: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.ConversionLossInWatt,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.WATT,
            output_description=(
                "The energy the fuel cell loses in the step, in W: the hydrogen it consumes by its lower heating value "
                "minus the electricity it produces."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.HYDROGEN),
        )

        self.current_hydrogen_demand: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.HydrogenDemand,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            output_description="Current hydrogen demand",
        )

        self.number_cycles: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.NumberofCycles,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Total number of activation cycles",
            aggregation=lt.OutputAggregation.LAST,
        )

        # Set total ramp-up time output
        self.total_ramp_up_time: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.TotalRampUpTime,
            lt.LoadTypes.TIME,
            lt.Units.SECONDS,
            output_description="Total ramp-up time",
            aggregation=lt.OutputAggregation.LAST,
        )

        # Set total ramp-down time output
        self.total_ramp_down_time: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.TotalRampDownTime,
            lt.LoadTypes.TIME,
            lt.Units.SECONDS,
            output_description="Total ramp-down time",
            aggregation=lt.OutputAggregation.LAST,
        )

        # current hydrogen output
        self.hydrogen_flow_rate: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.CurrentHydrogenFlowRate,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            output_description="The hydrogen the fuel cell consumes in the step, in kg/s, >= 0.",
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.HYDROGEN),
        )
        # Total hydrogen produced
        self.total_hydrogen: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.TotalHydrogenConsumed,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            output_description="Total hydrogen produced during simulation time",
            aggregation=lt.OutputAggregation.LAST,
        )
        # current oxygen output
        self.oxygen_flow_rate: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.CurrentOxygenFlowRate,
            lt.LoadTypes.OXYGEN,
            lt.Units.KG_PER_SEC,
            output_description="The oxygen the fuel cell consumes in the step, in kg/s, >= 0.",
        )
        # Total oxygen produced
        self.total_oxygen: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.TotalOxygenConsumed,
            lt.LoadTypes.OXYGEN,
            lt.Units.KG,
            output_description="Total oxygen produced during simulation time",
            aggregation=lt.OutputAggregation.LAST,
        )
        # current water demand
        self.water_flow_rate: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.CurrentWaterFlowRate,
            lt.LoadTypes.WATER,
            lt.Units.KG_PER_SEC,
            output_description="The water the fuel cell produces in the step, in kg/s, >= 0.",
        )
        # Total water demand
        self.total_water: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.TotalWaterProduced,
            lt.LoadTypes.WATER,
            lt.Units.KG,
            output_description="Total water demand during simulation time",
            aggregation=lt.OutputAggregation.LAST,
        )
        # Current efficiency
        self.current_efficiency_state: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.CurrentEfficiency,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description="Current efficiency based on the efficiency curve, from 0 to 1",
            aggregation=lt.OutputAggregation.RATIO,
        )

        # Total operating time
        self.operating_time: ComponentOutput = self.add_output(
            self.component_name,
            FuelCell.OperatingTime,
            lt.LoadTypes.TIME,
            lt.Units.HOURS,
            output_description="Total time the electorlyzer is operating (on)",
            aggregation=lt.OutputAggregation.LAST,
        )

        # =================================================================================================================================
        # Transfer and storage of states
        self.current_power_state_in_kilowatt = 0.0
        self.total_ramp_up_count_state_in_s = 0.0
        self.total_ramp_down_count_state_in_s = 0.0
        self.total_warm_start_count = 0.0
        self.total_cold_start_count = 0.0
        self.total_warm_start_cycles = 0
        self.total_cold_start_cycles = 0
        self.current_warm_start_count = 0.0
        self.current_cold_start_count = 0.0
        self.total_hydrogen_consumed_in_kg = 0.0
        self.total_oxygen_consumed_in_kg = 0.0
        self.total_water_produced_in_kg = 0.0
        self.total_operating_time_in_h = 0.0
        self.total_energy_in_kilowatt_hour = 0.0

        self.current_power_state_in_kilowatt_previous = self.current_power_state_in_kilowatt
        self.total_ramp_up_count_state_in_s_previous = self.total_ramp_up_count_state_in_s
        self.total_ramp_down_count_state_in_s_previous = self.total_ramp_down_count_state_in_s
        self.total_warm_start_count_previous = self.total_warm_start_count
        self.total_cold_start_count_previous = self.total_cold_start_count
        self.total_warm_start_cycles_previous = self.total_warm_start_cycles
        self.total_cold_start_cycles_previous = self.total_cold_start_cycles
        self.current_warm_start_count_previous = self.current_warm_start_count
        self.current_cold_start_count_previous = self.current_cold_start_count
        self.total_hydrogen_consumed_in_kg_previous = self.total_hydrogen_consumed_in_kg
        self.total_oxygen_consumed_in_kg_previous = self.total_oxygen_consumed_in_kg
        self.total_water_produced_in_kg_previous = self.total_water_produced_in_kg
        self.total_operating_time_in_h_previous = self.total_operating_time_in_h
        self.total_energy_in_kilowatt_hour_previous = self.total_energy_in_kilowatt_hour

        #: The hydrogen flow in kg/h over the power in kW; set by i_prepare_simulation.
        self.hydrogen_consumption_curve: Callable[[float], Any]
        #: The electricity per hydrogen in kWh/kg over the power in kW, likewise.
        self.electricity_per_hydrogen_curve: Callable[[float], Any]

    @staticmethod
    def hydrogen_consumption_curves(
        *,
        fuel_cell_type: str,
        nominal_power_in_kilowatt: float,
        nominal_hydrogen_flow_in_kilogram_per_hour: float,
        faraday_efficiency: float,
        nominal_current_density_in_ampere_per_cm2: float,
    ) -> Tuple[Callable[[float], Any], Callable[[float], Any]]:
        """Return the hydrogen consumption over the electrical power, from the polarization curve of the technology.

        The polarization curve gives the voltage of a cell at each current density. The hydrogen flow is proportional to
        the current, the power of the stack to current times voltage. The auxiliary power is what the stack makes of the
        nominal hydrogen flow beyond the nominal power; it is taken as constant.

        Args:
            fuel_cell_type: The technology as the curve file spells it, ``"PEM"``.
            nominal_power_in_kilowatt: The nominal electrical power.
            nominal_hydrogen_flow_in_kilogram_per_hour: The hydrogen flow at the nominal current density.
            faraday_efficiency: The Faraday efficiency of the cell, 0 to 1.
            nominal_current_density_in_ampere_per_cm2: The current density at which the cell takes the nominal flow.

        Returns:
            Two functions of the electrical power in kW: the hydrogen flow in kg/h, and the electricity per hydrogen in
            kWh/kg.

        Raises:
            ValueError: If there is no polarization curve of the technology.
        """
        data_file = Path(utils.HISIMPATH["inputs"]) / FuelCell.POLARIZATION_CURVE_FILE_NAME
        with data_file.open("r", encoding="utf-8") as file:
            data: Dict[str, Dict[str, List[float]]] = json.load(file)

        # Check if the provided technology is valid
        if fuel_cell_type not in data:
            raise ValueError(
                f"{fuel_cell_type} is invalid technology. Supported technologies are: {', '.join(data.keys())}"
            )

        # Extract the x and y data points for the selected technology
        i_cell_in_ampere_per_cm2 = data[fuel_cell_type]["i_cell"]
        u_cell_in_volt = data[fuel_cell_type]["U_cell"]

        # constants
        f_constant_in_coulomb_per_mol = 96485  # C/mol
        m_h2_in_g_per_mol = 2.01588  # g/mol

        # from the nominal current density to the auxiliary power
        spec_el_stack_consumption_nom_in_kilowatt_hour_per_kg = (
            faraday_efficiency * (np.array(u_cell_in_volt) * (2 * f_constant_in_coulomb_per_mol)) / (m_h2_in_g_per_mol * 3600)
        )  # kWh/kg
        spec_el_consumption_stack_in_kilowatt_hour_per_kg = np.interp(
            nominal_current_density_in_ampere_per_cm2, i_cell_in_ampere_per_cm2, spec_el_stack_consumption_nom_in_kilowatt_hour_per_kg
        )
        aux_power_in_kilowatt = -nominal_power_in_kilowatt + (
            spec_el_consumption_stack_in_kilowatt_hour_per_kg * nominal_hydrogen_flow_in_kilogram_per_hour
        )

        u_cell_nom_in_volt = np.interp(nominal_current_density_in_ampere_per_cm2, i_cell_in_ampere_per_cm2, u_cell_in_volt)  # V
        nominal_power_density_in_watt_per_cm2 = nominal_current_density_in_ampere_per_cm2 * u_cell_nom_in_volt  # W/cm²

        h2_consumption_rate_in_kg_per_h = (
            np.array(i_cell_in_ampere_per_cm2) / nominal_current_density_in_ampere_per_cm2 * nominal_hydrogen_flow_in_kilogram_per_hour
        )  # kg/h
        p_cell_in_watt_per_cm2 = np.array(i_cell_in_ampere_per_cm2) * np.array(u_cell_in_volt)  # W/cm²
        stack_power_in_kilowatt = p_cell_in_watt_per_cm2 / nominal_power_density_in_watt_per_cm2 * nominal_power_in_kilowatt
        system_power_in_kilowatt = stack_power_in_kilowatt - aux_power_in_kilowatt

        # The specific curve leaves out the points at which the cell gives no power, and starts at 0 kW.
        negative_indices = np.where(system_power_in_kilowatt < 0.13081412540092785)
        filtered_system_power = np.delete(system_power_in_kilowatt, negative_indices)
        filtered_system_power[0] = 0.0
        filtered_h2_consumption_rate = np.delete(h2_consumption_rate_in_kg_per_h, negative_indices)
        electricity_per_hydrogen_in_kilowatt_hour_per_kg = filtered_system_power / filtered_h2_consumption_rate

        return (
            interp1d(system_power_in_kilowatt, h2_consumption_rate_in_kg_per_h, kind="quadratic"),
            interp1d(filtered_system_power, electricity_per_hydrogen_in_kilowatt_hour_per_kg, kind="quadratic"),
        )

    def h2_consumption_rate(self, current_power_in_kilowatt: float, state: float) -> Tuple[float, float]:
        """Return the hydrogen consumption and the efficiency at a power, from the curves built with the component.

        Args:
            current_power_in_kilowatt: The electrical power of the step.
            state: Operating state (1 = on, 0 = standby, -1 = off).

        Returns:
            The hydrogen consumption in kg/h, and the efficiency by the lower heating value; the efficiency is 0 unless
            the cell is on.
        """
        if state == 1 and current_power_in_kilowatt > self.min_output_in_kilowatt:
            return (
                float(self.hydrogen_consumption_curve(current_power_in_kilowatt)),
                float(self.electricity_per_hydrogen_curve(current_power_in_kilowatt)) / 33.33,  # LHV H2 33.33 kWh/kg
            )
        if state == 0 and current_power_in_kilowatt >= self.min_output_in_kilowatt:
            return float(self.hydrogen_consumption_curve(current_power_in_kilowatt)), 0.0
        return 0.0, 0.0

    def oxygen_demand(self, current_h2_demand_rate_in_kg_per_h):
        """Oxygen demand.

        Returns the demand flow rate of oxygen,
        based on the current hydrogen flow rate.
        """
        m_o2 = 31.9988
        m_h2_in_g_per_mol = 2.01588
        m_dot_o2 = (m_o2 / m_h2_in_g_per_mol) * 0.5 * current_h2_demand_rate_in_kg_per_h  # Kurzweil (2018) - Elektrolyse von Wasser
        return m_dot_o2

    def water_produced(self, current_h2_demand_rate_in_kg_per_h):
        """Water produced.

        Returns the produced water flow rate,
        based on the current hydrogen flow rate.
        """
        m_h2o = 18.01528
        m_h2_in_g_per_mol = 2.01588
        m_dot_h2o = (m_h2o / m_h2_in_g_per_mol) * current_h2_demand_rate_in_kg_per_h  # Kurzweil (2018) - Elektrolyse von Wasser
        return m_dot_h2o

    def i_save_state(self) -> None:
        """Saves the current state."""
        self.current_power_state_in_kilowatt_previous = self.current_power_state_in_kilowatt
        self.total_ramp_up_count_state_in_s_previous = self.total_ramp_up_count_state_in_s
        self.total_ramp_down_count_state_in_s_previous = self.total_ramp_down_count_state_in_s
        self.total_warm_start_count_previous = self.total_warm_start_count
        self.total_cold_start_count_previous = self.total_cold_start_count
        self.total_warm_start_cycles_previous = self.total_warm_start_cycles
        self.total_cold_start_cycles_previous = self.total_cold_start_cycles
        self.current_warm_start_count_previous = self.current_warm_start_count
        self.current_cold_start_count_previous = self.current_cold_start_count
        self.total_hydrogen_consumed_in_kg_previous = self.total_hydrogen_consumed_in_kg
        self.total_oxygen_consumed_in_kg_previous = self.total_oxygen_consumed_in_kg
        self.total_water_produced_in_kg_previous = self.total_water_produced_in_kg
        self.total_operating_time_in_h_previous = self.total_operating_time_in_h
        self.total_energy_in_kilowatt_hour_previous = self.total_energy_in_kilowatt_hour

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublechecks."""
        pass

    def i_restore_state(self) -> None:
        """Restores previous state."""
        self.current_power_state_in_kilowatt = self.current_power_state_in_kilowatt_previous
        self.total_ramp_up_count_state_in_s = self.total_ramp_up_count_state_in_s_previous
        self.total_ramp_down_count_state_in_s = self.total_ramp_down_count_state_in_s_previous
        self.total_warm_start_count = self.total_warm_start_count_previous
        self.total_cold_start_count = self.total_cold_start_count_previous
        self.total_warm_start_cycles = self.total_warm_start_cycles_previous
        self.total_cold_start_cycles = self.total_cold_start_cycles_previous
        self.current_warm_start_count = self.current_warm_start_count_previous
        self.current_cold_start_count = self.current_cold_start_count_previous
        self.total_hydrogen_consumed_in_kg = self.total_hydrogen_consumed_in_kg_previous
        self.total_oxygen_consumed_in_kg = self.total_oxygen_consumed_in_kg_previous
        self.total_water_produced_in_kg = self.total_water_produced_in_kg_previous
        self.total_operating_time_in_h = self.total_operating_time_in_h_previous
        self.total_energy_in_kilowatt_hour = self.total_energy_in_kilowatt_hour_previous

    def i_prepare_simulation(self) -> None:
        """Read the curve data and build the curves once, since every pass of every step evaluates them."""
        self.hydrogen_consumption_curve, self.electricity_per_hydrogen_curve = self.hydrogen_consumption_curves(
            fuel_cell_type=self.technology_type,
            nominal_power_in_kilowatt=self.nom_output_in_kilowatt,
            nominal_hydrogen_flow_in_kilogram_per_hour=self.nom_h2_flow_rate_in_m3_per_h,
            faraday_efficiency=self.faraday_eff,
            nominal_current_density_in_ampere_per_cm2=self.i_cell_nom_in_ampere_per_cm2,
        )

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Calculate the step from the inputs and the state at its start, in forced passes too."""
        # Variables
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep  # [s/timestep]

        power_demand_in_kilowatt = stsv.get_input_value(self.demand_profile_target)
        state = stsv.get_input_value(self.control_signal)

        # ramp up per timestep calculation
        ramp_up_per_timestep_in_kilowatt = self.nom_output_in_kilowatt * self.ramp_up_rate_in_percent_per_s * seconds_per_timestep
        total_ramp_up_per_timestep = ramp_up_per_timestep_in_kilowatt

        # ramp down per timestep calculation
        ramp_down_per_timestep_in_kilowatt = self.nom_output_in_kilowatt * self.ramp_down_rate_in_percent_per_s * seconds_per_timestep
        total_ramp_down_per_timestep = ramp_down_per_timestep_in_kilowatt

        # calculating the current power demand based on the previous state
        new_target = abs(power_demand_in_kilowatt - self.current_power_state_in_kilowatt)
        if state == 1:
            self.total_operating_time_in_h += seconds_per_timestep / 3600
            """the ramping process"""
            if new_target == self.nom_output_in_kilowatt:
                self.current_power_state_in_kilowatt = self.nom_output_in_kilowatt
                self.total_ramp_up_count_state_in_s += 0
                self.total_ramp_down_count_state_in_s += 0
            if new_target == 0:
                self.current_power_state_in_kilowatt = self.current_power_state_in_kilowatt
                self.total_ramp_up_count_state_in_s += 0
                self.total_ramp_down_count_state_in_s += 0

            # Ramping up
            if new_target >= total_ramp_up_per_timestep and self.current_power_state_in_kilowatt < power_demand_in_kilowatt:
                self.total_ramp_up_count_state_in_s += seconds_per_timestep
                self.current_power_state_in_kilowatt += total_ramp_up_per_timestep
            elif self.current_power_state_in_kilowatt < power_demand_in_kilowatt and new_target < total_ramp_up_per_timestep:
                percentage_ramp_up_per_timestep = new_target / total_ramp_up_per_timestep
                self.total_ramp_up_count_state_in_s += percentage_ramp_up_per_timestep * seconds_per_timestep
                if self.current_power_state_in_kilowatt == 0:
                    self.current_power_state_in_kilowatt += power_demand_in_kilowatt
                else:
                    self.current_power_state_in_kilowatt += new_target

            # Ramping down
            elif total_ramp_down_per_timestep <= new_target and power_demand_in_kilowatt < self.current_power_state_in_kilowatt:
                self.total_ramp_down_count_state_in_s += seconds_per_timestep
                self.current_power_state_in_kilowatt -= new_target

            elif power_demand_in_kilowatt < self.current_power_state_in_kilowatt and new_target < total_ramp_down_per_timestep:
                percentage_ramp_down_per_timestep = new_target / total_ramp_down_per_timestep
                self.total_ramp_down_count_state_in_s += percentage_ramp_down_per_timestep * seconds_per_timestep
                self.current_power_state_in_kilowatt -= new_target

        elif state == 0:
            self.total_ramp_up_count_state_in_s += 0
            self.total_ramp_down_count_state_in_s += 0
            self.current_power_state_in_kilowatt = 0.0

        elif state == -1:
            self.total_ramp_up_count_state_in_s += 0
            self.total_ramp_down_count_state_in_s += 0
            self.current_power_state_in_kilowatt = 0.0

        # Current hydrogen consumption and efficiency
        current_h2_demand_rate_in_kg_per_h, current_eff = self.h2_consumption_rate(self.current_power_state_in_kilowatt, state)
        # Current oxygen and water flow rate
        current_flow_rate_oxygen_in_kg_per_h = self.oxygen_demand(current_h2_demand_rate_in_kg_per_h)
        current_flow_rate_water_in_kg_per_h = self.water_produced(current_h2_demand_rate_in_kg_per_h)
        # Calculating total amount of hydrogen, oxygen and water
        total_hydrogen_consumed_in_kg = current_h2_demand_rate_in_kg_per_h * (seconds_per_timestep / 3600)
        self.total_hydrogen_consumed_in_kg += total_hydrogen_consumed_in_kg
        total_oxygen_consumed_in_kg = current_flow_rate_oxygen_in_kg_per_h * (seconds_per_timestep / 3600)
        self.total_oxygen_consumed_in_kg += total_oxygen_consumed_in_kg
        total_water_produced_in_kg = current_flow_rate_water_in_kg_per_h * (seconds_per_timestep / 3600)
        self.total_water_produced_in_kg += total_water_produced_in_kg

        self.total_energy_in_kilowatt_hour += self.current_power_state_in_kilowatt * (seconds_per_timestep / 3600)
        # Initializing outputs: the rates are computed in kg/h and published in kg/s
        hydrogen_flow_in_kg_per_second = current_h2_demand_rate_in_kg_per_h / self.SECONDS_PER_HOUR
        stsv.set_output_value(self.hydrogen_flow_rate, hydrogen_flow_in_kg_per_second)
        stsv.set_output_value(self.oxygen_flow_rate, current_flow_rate_oxygen_in_kg_per_h / self.SECONDS_PER_HOUR)
        water_flow_in_kg_per_second = current_flow_rate_water_in_kg_per_h / self.SECONDS_PER_HOUR
        stsv.set_output_value(self.water_flow_rate, water_flow_in_kg_per_second)
        stsv.set_output_value(self.fuel_cell_state, state)
        power_output_in_watt = self.current_power_state_in_kilowatt * self.WATTS_PER_KILOWATT  # the energy manager reads W
        stsv.set_output_value(self.current_power_output, power_output_in_watt)
        hydrogen_consumption_in_watt = (
            hydrogen_flow_in_kg_per_second * self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG
        )
        stsv.set_output_value(self.conversion_loss_channel, hydrogen_consumption_in_watt - power_output_in_watt)
        stsv.set_output_value(self.total_energy_produced, self.total_energy_in_kilowatt_hour)
        stsv.set_output_value(self.total_ramp_up_time, self.total_ramp_up_count_state_in_s)
        stsv.set_output_value(self.total_ramp_down_time, self.total_ramp_down_count_state_in_s)
        stsv.set_output_value(self.total_hydrogen, self.total_hydrogen_consumed_in_kg)
        stsv.set_output_value(self.total_oxygen, self.total_oxygen_consumed_in_kg)
        stsv.set_output_value(self.total_water, self.total_water_produced_in_kg)
        stsv.set_output_value(self.operating_time, self.total_operating_time_in_h)
        stsv.set_output_value(self.current_efficiency_state, current_eff)

    def energy_ratios(self, column: Callable[[str], pd.Series]) -> Dict[EnergyRatioName, EnergyRatio]:
        """Return the electricity produced and the hydrogen consumed for it, by its lower heating value."""
        hydrogen_in_watt = column(self.CurrentHydrogenFlowRate) * self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG
        return {EnergyRatioName.CONVERSION: EnergyRatio(column(self.PowerOutput), hydrogen_in_watt)}

    def write_to_report(self) -> list[str]:
        """Writes a report."""
        lines = list(self.fuelcellconfig.get_string_dict())
        lines.append(f"Component Name{self.component_name}")
        lines.append(f"Total operating time during simulation: {self.total_operating_time_in_h} [h]")
        lines.append(f"Total hydrogen consumed during simulation: {self.total_hydrogen_consumed_in_kg} [kg]")
        lines.append(f"Total oxygen consumed during simulation: {self.total_oxygen_consumed_in_kg} [kg]")
        lines.append(f"Total water demand during simulation: {self.total_water_produced_in_kg} [kg]")
        lines.append(f"Total energy produced during simulation: {self.total_energy_in_kilowatt_hour} [kWh]")
        lines.append(f"Total ramp-up time during simulation: {self.total_ramp_up_count_state_in_s} [s]")
        lines.append(f"Total ramp-down time during simulation: {self.total_ramp_down_count_state_in_s} [s]")
        return lines

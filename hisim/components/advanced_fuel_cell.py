"""Advanced fuel cell module."""

from dataclasses import dataclass
import math

from typing import Dict, Optional, ClassVar, List, Tuple
import copy
from dataclasses_json import dataclass_json

import pandas as pd
from hisim.config import ConfigBase, ComponentID, DisplayConfig, preset
from hisim.component import (
    CapexCostDataClass,
    PhysicsComponent,
    ComponentConnection,
    ComponentInput,
    ComponentOutput,
    OpexCostDataClass,
    SingleTimeStepValues,
)
from hisim import loadtypes as lt

from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig, PhysicsConfig
from hisim.energy_port import EnergyPort
from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters
from hisim import log
from hisim.economics.facts import CostRelevance


@dataclass_json
@dataclass
class CHPConfig(ConfigBase):
    """Configuration of the modulating fuel-cell CHP: one machine, its power band and its cost.

    The unit is described by the band it modulates in -- a minimum and a maximum electrical and
    thermal power with an efficiency at each end -- by the fuel it runs on, by how long it must
    stay on and off once it has switched, and by the water circuit it feeds. The named default is
    :meth:`preset_hydrogen`::

        CHPConfig.preset_hydrogen("CHP")

    which is the 3 kW electric, 4 kW thermal hydrogen machine every caller in this repository
    builds; nothing here is sized against a building, so the configuration it returns is complete.

    Besides the machine's operating parameters, the configuration carries the five cost fields
    every costed component in the library declares. They are read as a set: while all five are
    ``None`` -- the default, and what the preset above produces -- postprocessing looks the figures
    up from the device database for the simulated year and country and scales them by ``p_el_max``,
    the unit's electrical rating, which is what a micro-CHP's price is quoted per. Setting all five
    overrides that lookup with the values given here, for a specific quoted machine.
    """

    MAIN_CLASS = "hisim.components.advanced_fuel_cell.CHP"

    component_id: ComponentID
    #: Minimum time the machine stays on once it has started, in s.
    min_operation_time_in_seconds: float = 3600.0
    #: Minimum time the machine stays off once it has stopped, in s.
    min_idle_time_in_seconds: float = 900.0
    #: The fuel burnt, either "Hydrogen" or "Methan"; it decides the load type of the fuel ports.
    gas_type: str = "Hydrogen"
    #: What the machine follows: "heat", "electricity" or "both".
    operating_mode: str = "both"
    #: Whether the machine can run at part load rather than only at its rating.
    is_modulating: bool = True
    p_el_min: float = 2_000  # [W]
    p_th_min: float = 3_000  # [W]
    eff_el_min: float = 0.2  # [-]
    eff_th_min: float = 0.5  # [-]
    mass_flow_max: float = 0.011  # kg/s
    p_el_max: float = 3_000  # [W]; the electrical rating, and the only figure the capex scales by
    p_th_max: float = 4_000  # [W]
    eff_el_max: float = 0.4  # [-]
    eff_th_max: float = 0.55  # [-]
    #: Temperature the machine heats its water circuit to, in degrees Celsius.
    temperature_max: float = 80
    #: Temperature rise of the water across the machine, in Kelvin.
    delta_temperature: float = 10
    #: CO2 footprint of investment in kg
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years
    lifetime_in_years: Optional[float] = None
    #: maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: Optional[float] = None
    #: subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: Optional[float] = None

    def __post_init__(self) -> None:
        """Refuses a non-positive maximum electrical power.

        The investment cost is that rating times a price per kilowatt, so a unit rated at zero or
        less would be costed at nothing and reported as an answer -- a machine that reads as free
        rather than as unrated. The configuration is where that stops.

        Raises:
            ValueError: For a ``p_el_max`` that is not strictly positive.
        """
        if self.p_el_max <= 0.0:
            raise ValueError(
                f"The CHP maximum electrical power must be strictly positive, not {self.p_el_max} W. "
                "It is what the investment cost is scaled by, so an unrated unit would be costed as free."
            )

    @preset
    @classmethod
    def preset_hydrogen(cls, name: str) -> "CHPConfig":
        """The 3 kW electric, 4 kW thermal modulating hydrogen fuel cell, on every field default."""
        return cls(component_id=ComponentID(name=name))


class CHPState:
    """CHP state class."""

    def __init__(
        self,
        # Defaults are int (not int | None = None): start_timestep and
        # cycle_number are used in arithmetic and assigned to int counters
        # without null checks, so None would cause TypeError at runtime and
        # mypy errors statically.  All callers pass explicit values.
        start_timestep: int = 0,
        electricity_output: float = 0.0,
        cycle_number: int = 0,
    ) -> None:
        """Initialize the class."""
        self.start_timestep: int = start_timestep
        self.electricity_output: float = electricity_output
        self.cycle_number: int = cycle_number
        if self.electricity_output == 0.0:
            self.activation: int = 0
        elif self.electricity_output > 0.0:
            self.activation = 1
        else:
            raise ValueError(f"Impossible CHPState: electricity_output={self.electricity_output}")


class CHP(PhysicsComponent):
    """CHP class.

    Simulate chp efficiency (cop) as well as electrical (p_el) &
    thermal power (p_th), massflow (m_dot) and output temperature (t_out).

    Components to connect to:
    (1) CHPController, its L1 controller, which commands :attr:`ElectricityFromCHPTarget`. That
    target input is mandatory: a CHP without its controller is refused at build time rather than
    idling for a whole run at 0 W.

    Its energy ports: the fuel it burns, hydrogen or natural gas, ``GasDemandReal`` in kg/s (``CONSUMPTION``, counted
    by the fuel's lower heating value: a port on a mass-flow channel, :mod:`hisim.energy_port`), the electricity it
    produces, ``ElectricityOutput``, and the heat it gives its water, ``ThermalOutputPower`` (both ``PRODUCTION``), and
    the fuel it burns minus both, ``ConversionLossInWatt`` (``LOSS`` of the fuel). For example, the hydrogen preset at
    full load burns 7,000 W of hydrogen for 1,200 W of electricity and 2,200 W of heat, and loses 3,600 W.
    """

    cost_relevance = CostRelevance.PRICED

    #: Specific heat capacity of water in J/(kg*K), which turns the thermal power the machine
    #: produces into the mass flow and the temperature rise of the circuit it feeds.
    SPECIFIC_HEAT_CAPACITY_WATER: ClassVar[float] = 4182

    # Inputs
    ControlSignal: ClassVar[str] = "ControlSignal"  # at which Procentage is the CHP modulating [0..1]
    MassflowInputTemperature: ClassVar[str] = "MassflowInputTemperature"
    ElectricityFromCHPTarget: ClassVar[str] = "ElectricityFromCHPTarget"
    HydrogenNotReleased: ClassVar[str] = "HydrogenNotReleased"
    # OperatingModelSignal="OperatingModelSignal" #-->Wärme oder Stromgeführt. Nötig?

    # Output
    MassflowOutput: ClassVar[str] = "HotWaterEnergyOutput"
    MassflowOutputTemperature: ClassVar[str] = "MassflowOutputTemperature"
    ElectricityOutput: ClassVar[str] = "ElectricityOutput"
    GasDemandTarget: ClassVar[str] = "GasDemandTarget"
    NumberofCycles: ClassVar[str] = "NumberofCycles"
    ThermalOutputPower: ClassVar[str] = "ThermalOutputPower"
    GasDemandReal: ClassVar[str] = "GasDemandReal"
    #: The fuel burnt in the step minus the electricity and the heat produced, in W.
    ConversionLossInWatt: ClassVar[str] = "ConversionLossInWatt"

    # The names of the four totals the run is summarised by. They are constants because they are
    # keys rather than prose: the KPI entries carry them, :meth:`CHP.read_run_totals` returns them,
    # the operating cost looks the fuel up by one of them, and every refusal names the one it
    # could not read.
    ELECTRICAL_ENERGY_PRODUCED: ClassVar[str] = "Electrical energy produced"
    THERMAL_ENERGY_PRODUCED: ClassVar[str] = "Thermal energy produced"
    FUEL_CONSUMED: ClassVar[str] = "Fuel consumed"
    NUMBER_OF_ACTIVATION_CYCLES: ClassVar[str] = "Number of activation cycles"
    #: The four totals in the order their KPI entries are written, with the unit each declares.
    RUN_TOTALS: ClassVar[Tuple[Tuple[str, str], ...]] = (
        (ELECTRICAL_ENERGY_PRODUCED, "kWh"),
        (THERMAL_ENERGY_PRODUCED, "kWh"),
        (FUEL_CONSUMED, "kg"),
        (NUMBER_OF_ACTIVATION_CYCLES, "-"),
    )

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: CHPConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ) -> None:
        """Initialize the class."""
        self.chp_config: CHPConfig = config
        self.my_simulation_parameters = my_simulation_parameters
        self.config: CHPConfig = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.min_operation_time_in_seconds: float = self.chp_config.min_operation_time_in_seconds
        self.min_idle_time_in_seconds: float = self.chp_config.min_idle_time_in_seconds
        self.gas_type: str = self.chp_config.gas_type  # Gas Type can be "Hydrogen" or "Methan"
        self.operating_mode: str = self.chp_config.operating_mode  # operating_mode=["both","heat","electricity"]

        self.number_of_cycles: int = 0
        self.number_of_cycles_previous: int = copy.deepcopy(self.number_of_cycles)
        self.state: CHPState = CHPState(start_timestep=int(0), cycle_number=0)
        self.previous_state: CHPState = copy.deepcopy(self.state)

        # the 3600 comes from Normalised chp from p_el_max=3600. Look up chp_system_lib for more information
        self.p_el_max: float = self.chp_config.p_el_max
        usually_p_el_max = self.chp_config.p_el_max
        self.p_th_max: float = self.chp_config.p_th_max * (self.p_el_max / usually_p_el_max)
        self.p_th_min: float = self.chp_config.p_th_min
        self.p_el_min: float = self.chp_config.p_el_min

        if self.p_el_max < self.p_el_min or self.p_th_max < self.p_th_min:
            self.p_el_max = self.p_el_min + 100
            self.p_th_max = self.p_th_max + 100

        self.mass_flow_max: float = self.chp_config.mass_flow_max * (self.p_el_max / usually_p_el_max)
        if self.mass_flow_max < self.chp_config.mass_flow_max:
            self.mass_flow_max = self.chp_config.mass_flow_max
        self.eff_th_min: float = self.chp_config.eff_th_min
        self.eff_th_max: float = self.chp_config.eff_th_max
        self.eff_el_min: float = self.chp_config.eff_el_min
        self.eff_el_max: float = self.chp_config.eff_el_max
        self.temperature_max: float = self.chp_config.temperature_max

        self.delta_t: float = self.chp_config.delta_temperature

        # Inputs
        self.control_signal_channel: ComponentInput = self.add_input(
            self.component_name,
            CHP.ControlSignal,
            lt.LoadTypes.ANY,
            lt.Units.PERCENT,
            False,
        )
        # self.operating_mode_signal: ComponentInput = self.add_input(self.ComponentName, CHP.OperatingModelSignal, lt.LoadTypes.Gas, lt.Units.Percent, True)
        self.mass_inp_temp_channel: ComponentInput = self.add_input(
            self.component_name,
            CHP.MassflowInputTemperature,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )
        self.electricity_target_channel: ComponentInput = self.add_input(
            self.component_name,
            CHP.ElectricityFromCHPTarget,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            mandatory=True,
        )
        self.hydrogen_not_released_channel: ComponentInput = self.add_input(
            self.component_name,
            CHP.HydrogenNotReleased,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            False,
        )
        self.add_default_connections(self.get_default_connections_from_chp_controller())

        # Outputs
        self.mass_out_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.MassflowOutput,
            lt.LoadTypes.WATER,
            lt.Units.KG_PER_SEC,
            output_description=f"here a description for {self.MassflowOutput} will follow.",
        )
        self.mass_out_temp_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.MassflowOutputTemperature,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.MassflowOutputTemperature} will follow.",
        )
        # The two gas-demand channels report the fuel the CHP asks for and the fuel it
        # actually gets, both as a mass flow in kg/s.  Which fuel that is depends on the
        # configured gas type, so the load type follows the carrier (see the LoadTypes
        # convention, rule 3): a hydrogen CHP reports GREEN_HYDROGEN, a methane CHP GAS.
        fuel_load_type = self.get_fuel_load_type()
        self.gas_demand_target_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.GasDemandTarget,
            fuel_load_type,
            lt.Units.KG_PER_SEC,
            output_description=f"here a description for {self.GasDemandTarget} will follow.",
        )
        self.el_power_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.ElectricityOutput,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_PRODUCTION, lt.ComponentType.FUEL_CELL],
            output_description="The electricity the CHP produces in the step, in W, >= 0; the KPIs count it as generation.",
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )
        self.number_of_cycles_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.NumberofCycles,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description=f"here a description for CHP {self.NumberofCycles} will follow.",
            aggregation=lt.OutputAggregation.LAST,
        )
        self.th_power_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.ThermalOutputPower,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description=(
                "The heat the CHP gives the water it heats in the step, in W, >= 0: the mass flow times the specific "
                "heat of water times the temperature rise."
            ),
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )
        fuel_carrier = EnergyPort.carrier_of_fuel(fuel_load_type)
        self.gas_demand_real_used_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.GasDemandReal,
            fuel_load_type,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The fuel the CHP burns in the step, in kg/s, >= 0: what it asks for (GasDemandTarget), or 0 in a step "
                "in which its hydrogen tank reports hydrogen not released."
            ),
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, fuel_carrier),
        )
        #: The lower heating value of the fuel, in J/kg: the energy the fuel port counts per kilogram burnt.
        self.fuel_lower_heating_value_in_joule_per_kg: float = EnergyPort.lower_heating_value_in_joule_per_kg(fuel_carrier)
        self.conversion_loss_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.ConversionLossInWatt,
            fuel_load_type,
            lt.Units.WATT,
            output_description=(
                "The energy the CHP loses in the step, in W: the fuel it burns minus the electricity and the heat it "
                "produces."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, fuel_carrier),
        )

    @staticmethod
    def get_default_connections_from_chp_controller() -> List["ComponentConnection"]:
        """Return the one connection that lets the CHP's L1 controller command its power target.

        The CHP is physics and takes no dispatch from the energy manager; its target comes from the L1 controller
        that reads the manager's offer. The target is mandatory, so a system without a controller is refused at
        build time. Because the connection is keyed by the controller's class, a system with more than one
        matching controller must wire the intended one explicitly instead of relying on automatic defaults.

        Returns:
            The connection from the controller's target output to :attr:`ElectricityFromCHPTarget`.
        """
        return [
            ComponentConnection(
                CHP.ElectricityFromCHPTarget,
                "CHPController",
                "ElectricityTargetInWatt",
            )
        ]

    def get_fuel_load_type(self) -> lt.LoadTypes:
        """Translate the configured gas type into the load type of the fuel ports.

        The CHP can be fed either with hydrogen or with methane, and its two gas-demand
        outputs transport whichever of the two was configured.  Following rule 3 of the
        LoadTypes convention, a fuel flow carries the load type of the fuel itself, so
        this helper maps the free-text ``gas_type`` config entry onto the matching
        LoadTypes member, which is then used for the port declarations.

        Returns:
            ``LoadTypes.GREEN_HYDROGEN`` for a hydrogen CHP, ``LoadTypes.GAS`` for a
            methane CHP.

        Raises:
            ValueError: If the configured gas type is neither "Hydrogen" nor "Methan".
        """
        if self.gas_type == "Hydrogen":
            return lt.LoadTypes.GREEN_HYDROGEN
        if self.gas_type == "Methan":
            return lt.LoadTypes.GAS
        raise ValueError(
            f"The gas type '{self.gas_type}' is not integrated in the CHP system. "
            f"Use either 'Hydrogen' or 'Methan'."
        )

    def i_prepare_simulation(self) -> None:
        """Prepares the simulation."""
        pass

    def i_save_state(self) -> None:
        """Saves the state."""
        self.previous_state = copy.deepcopy(self.state)
        self.number_of_cycles_previous = self.number_of_cycles

    def i_restore_state(self) -> None:
        """Restores the state."""
        self.state = copy.deepcopy(self.previous_state)
        self.number_of_cycles = self.number_of_cycles_previous

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doubelchecks."""
        pass

    @staticmethod
    def has_lasted(minimum_time_in_seconds: float, *, start_timestep: int, timestep: int, seconds_per_timestep: int) -> bool:
        """Return whether the machine has kept its state for at least a minimum time.

        For example, a machine that started in step 10 has run for 3600 s from step 70 on at 60 s steps, and from
        step 14 on at 900 s steps.

        Args:
            minimum_time_in_seconds: The time the machine must stay on, or off, in s.
            start_timestep: The step in which it was switched on, or off.
            timestep: The step being simulated.
            seconds_per_timestep: The step length, in s.

        Returns:
            True once the minimum time has passed.
        """
        return (timestep - start_timestep) * seconds_per_timestep >= minimum_time_in_seconds

    def simulate_chp(
        self, control_signal: float, stsv: SingleTimeStepValues, timestep: int
    ) -> tuple[float, float, float, float]:
        """Simulates the component."""

        specific_heat_capacity_water = self.SPECIFIC_HEAT_CAPACITY_WATER
        # Calculation.Electric Energy deliverd
        # CHP is on
        if self.state.activation != 0:
            self.number_of_cycles = self.state.cycle_number
            minimum_operation_time_has_passed = self.has_lasted(
                self.min_operation_time_in_seconds,
                start_timestep=self.state.start_timestep,
                timestep=timestep,
                seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            )

            # Minimium running time has been reached and the CHP wants to shut off -->so it shuts off
            if minimum_operation_time_has_passed and control_signal == 0.0:
                # all Outputs zero
                mass_out_temp: float = 0
                mass_out: float = 0
                el_power: float = 0
                th_power: float = 0
                eff_el_real: float = 0
                eff_th_real: float = 0

                self.state = CHPState(
                    start_timestep=timestep,
                    cycle_number=self.number_of_cycles,
                    electricity_output=el_power,
                )

                stsv.set_output_value(self.mass_out_temp_channel, mass_out_temp)  # mass output temp
                stsv.set_output_value(self.mass_out_channel, mass_out)  # mass output flow
                stsv.set_output_value(self.el_power_channel, el_power)  # mass output flow
                stsv.set_output_value(self.th_power_channel, th_power)  # mass output flow

                # zu ändern, da gas_demand=!gas_power
                stsv.set_output_value(self.number_of_cycles_channel, self.number_of_cycles)
                return el_power, th_power, eff_el_real, eff_th_real

            # Minimium running time has not been reached and the CHP wants to shut off -->so it won't shut off
            if not minimum_operation_time_has_passed and control_signal == 0:
                # CHP doesn't want to run but has to, therefore is going to run in minimum power

                maximum_power_th: float = self.p_th_min
                eff_th_real = self.eff_th_min
                eff_el_real = self.eff_el_min
                maximum_power_el: float = self.p_el_min

                th_power = maximum_power_th * eff_th_real
                el_power = maximum_power_el * eff_el_real

                mass_out_temp = self.delta_t + stsv.get_input_value(self.mass_inp_temp_channel)
                mass_out = th_power / (specific_heat_capacity_water * self.delta_t)

                if mass_out > self.mass_flow_max:
                    mass_out = self.mass_flow_max
                    mass_out_temp = stsv.get_input_value(self.mass_inp_temp_channel) + th_power / (
                        mass_out * specific_heat_capacity_water
                    )

            # CHP doens't want to shut off and its activated--> so its stays activated
            else:
                # Calculate Eff_th
                d_eff_th = self.eff_th_max - self.eff_th_min

                if control_signal * self.p_th_max < self.p_th_min:
                    maximum_power_th = self.p_th_min
                    eff_th_real = self.eff_th_min
                else:
                    maximum_power_th = control_signal * self.p_th_max
                    eff_th_real = self.eff_th_min + d_eff_th * control_signal

                # Calculate Eff_el
                d_eff_el = self.eff_el_max - self.eff_el_min
                maximum_power_el = control_signal * self.p_el_max
                eff_el_real = self.eff_el_min + d_eff_el * control_signal

                if maximum_power_el * eff_el_real < self.p_el_min * self.eff_el_min:
                    maximum_power_el = self.p_el_min
                    eff_el_real = self.eff_el_min

                th_power = maximum_power_th * eff_th_real
                el_power = maximum_power_el * eff_el_real

                mass_out_temp = self.delta_t + stsv.get_input_value(self.mass_inp_temp_channel)
                mass_out = th_power / (specific_heat_capacity_water * self.delta_t)

                if mass_out > self.mass_flow_max:
                    mass_out = self.mass_flow_max
                    mass_out_temp = stsv.get_input_value(self.mass_inp_temp_channel) + th_power / (
                        mass_out * specific_heat_capacity_water
                    )

            th_power = (
                (mass_out_temp - stsv.get_input_value(self.mass_inp_temp_channel))
                * specific_heat_capacity_water
                * mass_out
            )
            stsv.set_output_value(self.th_power_channel, th_power)  # ThermalPowerOutput
            stsv.set_output_value(self.mass_out_temp_channel, mass_out_temp)  # mass output temp
            stsv.set_output_value(self.mass_out_channel, mass_out)  # mass output flow
            stsv.set_output_value(self.el_power_channel, el_power)  # mass output flow
            # zu ändern, da gas_demand=!gas_power
            stsv.set_output_value(self.number_of_cycles_channel, self.number_of_cycles)
            return el_power, th_power, eff_el_real, eff_th_real
            # run in power of control_signal

        # CHP is Off
        # CHP wants to start and waited long enough since last start--> so it starts
        if control_signal != 0 and self.has_lasted(
            self.min_idle_time_in_seconds,
            start_timestep=self.state.start_timestep,
            timestep=timestep,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        ):
            self.number_of_cycles = self.number_of_cycles + 1
            number_of_cycles = self.number_of_cycles

            # Calculate Eff_th
            d_eff_th = self.eff_th_max - self.eff_th_min

            if control_signal * self.p_th_max < self.p_th_min:
                maximum_power_th = self.p_th_min
                eff_th_real = self.eff_th_min
            else:
                maximum_power_th = control_signal * self.p_th_max
                eff_th_real = self.eff_th_min + d_eff_th * control_signal

            # Calculate Eff_el
            d_eff_el = self.eff_el_max - self.eff_el_min
            maximum_power_el = control_signal * self.p_el_max
            eff_el_real = self.eff_el_min + d_eff_el * control_signal

            if maximum_power_el * eff_el_real < self.p_el_min * self.eff_el_min:
                maximum_power_el = self.p_el_min
                eff_el_real = self.eff_el_min

            th_power = maximum_power_th * eff_th_real
            el_power = maximum_power_el * eff_el_real

            mass_out_temp = self.delta_t + stsv.get_input_value(self.mass_inp_temp_channel)
            mass_out = th_power / (specific_heat_capacity_water * self.delta_t)

            if mass_out > self.mass_flow_max:
                mass_out = self.mass_flow_max
                mass_out_temp = stsv.get_input_value(self.mass_inp_temp_channel) + th_power / (
                    mass_out * specific_heat_capacity_water
                )

            self.state = CHPState(
                start_timestep=timestep,
                electricity_output=el_power,
                cycle_number=number_of_cycles,
            )

        # CHP wants to starts but didn't wait long enough since last start -> so it won't start
        else:
            # all Outputs should be zero, because CHP can't start
            mass_out_temp = 0
            mass_out = 0
            el_power = 0
            th_power = 0
            eff_el_real = 0
            eff_th_real = 0

        stsv.set_output_value(self.th_power_channel, th_power)  # ThermalPowerOutput
        stsv.set_output_value(self.mass_out_temp_channel, mass_out_temp)  # mass output temp
        stsv.set_output_value(self.mass_out_channel, mass_out)  # mass output flow
        stsv.set_output_value(self.el_power_channel, el_power)  # mass output flow
        # zu ändern, da gas_demand=!gas_power
        stsv.set_output_value(self.number_of_cycles_channel, self.number_of_cycles)

        return el_power, th_power, eff_el_real, eff_th_real

    def calculate_control_signal(self, stsv: SingleTimeStepValues) -> float:  # pylint: disable=R0911
        """Return the control signal at which the machine makes the electricity it is asked for.

        Below 30 W it is 0, below the lowest power a fixed signal that gives the lowest power, above the highest power 1.
        Between them it solves ``p_el_max * x * (eff_el_min + (eff_el_max - eff_el_min) * x) = target`` for the signal
        ``x``. For example, the hydrogen preset asked for 450 W returns 0.5.

        Args:
            stsv: The values of the step, for the electricity the machine is asked for.

        Returns:
            The control signal, 0 to 1.
        """
        target = stsv.get_input_value(self.electricity_target_channel)
        if target < 30:
            return 0
        if target < self.p_el_min * self.eff_el_min:
            return 0.4
        if target > self.p_el_max * self.eff_el_max:
            return 1

        p_el_max = self.p_el_max
        d_eff = self.eff_el_max - self.eff_el_min
        discriminant = (p_el_max * self.eff_el_min) ** 2 + 4 * (target * p_el_max * d_eff)
        sqrt_disc = math.sqrt(discriminant)
        denom = 2 * p_el_max * d_eff
        x_1 = (-p_el_max * self.eff_el_min - sqrt_disc) / denom
        x_2 = (-p_el_max * self.eff_el_min + sqrt_disc) / denom
        if 0 < x_1 < 1:
            if 0 < x_2 < 1:
                if x_1 < x_2:
                    return x_2

                return x_1

            return x_1

        return x_2

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate the component."""
        control_signal: float = -1
        if self.operating_mode == "heat":
            control_signal = stsv.get_input_value(self.control_signal_channel)
        elif self.operating_mode == "electricity":
            control_signal = self.calculate_control_signal(stsv)
            if control_signal > 1 or control_signal < 0:
                control_signal = 1
        elif self.operating_mode == "both":
            control_signal = self.calculate_control_signal(stsv)
            if control_signal <= stsv.get_input_value(self.control_signal_channel):
                control_signal = stsv.get_input_value(self.control_signal_channel)
            else:
                if control_signal > 1 or control_signal < 0:
                    control_signal = 1

        if control_signal > 1 or control_signal < 0:
            raise ValueError(
                f"Expected a control signal between 0 and 1, got {control_signal}"
            )

        el_power, th_power, eff_el_real, eff_th_real = self.simulate_chp(
            control_signal=control_signal, stsv=stsv, timestep=timestep
        )
        # Check if enough hydrogen is in the tank
        gas_demand_real_used: float = 0
        if el_power == 0 and th_power == 0:
            gas_demand_target: float = 0
            gas_demand_real_used = 0
        else:
            if self.gas_type == "Hydrogen":
                gas_demand_target = ((el_power / eff_el_real) + (th_power / eff_th_real)) / (
                    PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=lt.LoadTypes.GREEN_HYDROGEN).lower_heating_value_in_joule_per_kg
                )
                if stsv.get_input_value(self.hydrogen_not_released_channel) == 0:
                    # Gas Demand can completly be charged from storage
                    gas_demand_real_used = gas_demand_target

                elif stsv.get_input_value(self.hydrogen_not_released_channel) < 0:
                    log.warning("Fault, bc. GasDemandpossible>gasdemandtarget @ " + str(timestep))

                elif stsv.get_input_value(self.hydrogen_not_released_channel) > 0:
                    # not enough Gas for running CHP on power demanded/calculated before
                    # to simplify, turn of CHP complelty, also when minimum running time isn't reached, bec. no Hydrogen is there

                    stsv.set_output_value(self.th_power_channel, 0)  # ThermalPowerOutput
                    stsv.set_output_value(self.mass_out_temp_channel, 0)  # mass output temp
                    stsv.set_output_value(self.mass_out_channel, 0)  # mass output flow
                    stsv.set_output_value(self.el_power_channel, 0)  # mass output flow
                    self.number_of_cycles = self.state.cycle_number
                    el_power = 0
                    self.state = CHPState(
                        start_timestep=timestep,
                        cycle_number=self.number_of_cycles,
                        electricity_output=el_power,
                    )

                    stsv.set_output_value(self.number_of_cycles_channel, self.number_of_cycles)
                    gas_demand_real_used = 0
                    th_power = 0
            elif self.gas_type == "Methan":
                gas_demand_target = (
                    (el_power / eff_el_real) + (th_power / eff_th_real)
                ) / PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=lt.LoadTypes.GAS).lower_heating_value_in_joule_per_kg
                gas_demand_real_used = gas_demand_target
            else:
                raise Exception("No Gas chosen which is integrated in System")

        stsv.set_output_value(self.gas_demand_target_channel, gas_demand_target)  # CHP runs with
        stsv.set_output_value(self.gas_demand_real_used_channel, gas_demand_real_used)  # ThermalPowerOutput
        fuel_consumption_in_watt = gas_demand_real_used * self.fuel_lower_heating_value_in_joule_per_kg
        stsv.set_output_value(self.conversion_loss_channel, fuel_consumption_in_watt - el_power - th_power)

    def read_run_totals(
        self,
        all_outputs: List[ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> Dict[str, float]:
        """Read the four totals that describe what the unit did over the simulated period.

        The electrical and thermal energy are integrated from the two power outputs; the fuel
        mass from the *real* fuel draw, not the requested one, which differs whenever the storage
        could not deliver; and the cycle count is the final value of the cumulative counter, since
        summing it would count every earlier timestep again. Both the KPI entries and the
        operating costs need these totals, which is why they are read once here.

        Args:
            all_outputs: every output column of the run, searched for this component's by name.
            postprocessing_results: the per-timestep values of those columns.

        Returns:
            Dict[str, float]: the four totals, keyed by the KPI names in :attr:`RUN_TOTALS`.

        Raises:
            ValueError: When one of the four output columns is not found for this component, is
                empty, or carries NaN — pandas would silently drop NaN from a sum and an all-NaN
                column would report zero, so a total is either computed from complete values or
                refused by name, never reported wrongly in silence.
        """
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep
        found: Dict[str, float] = {}
        for index, output in enumerate(all_outputs):
            if output.component_name != self.component_name:
                continue
            column = postprocessing_results.iloc[:, index]
            if output.field_name == self.ElectricityOutput and output.unit == lt.Units.WATT:
                found[self.ELECTRICAL_ENERGY_PRODUCED] = self._energy_in_kilowatt_hour(
                    self._checked_column(column, self.ELECTRICAL_ENERGY_PRODUCED), seconds_per_timestep
                )
            elif output.field_name == self.ThermalOutputPower and output.unit == lt.Units.WATT:
                found[self.THERMAL_ENERGY_PRODUCED] = self._energy_in_kilowatt_hour(
                    self._checked_column(column, self.THERMAL_ENERGY_PRODUCED), seconds_per_timestep
                )
            elif output.field_name == self.GasDemandReal and output.unit == lt.Units.KG_PER_SEC:
                found[self.FUEL_CONSUMED] = round(
                    float(self._checked_column(column, self.FUEL_CONSUMED).sum()) * seconds_per_timestep, 6
                )
            elif output.field_name == self.NumberofCycles and output.unit == lt.Units.ANY:
                found[self.NUMBER_OF_ACTIVATION_CYCLES] = float(
                    self._checked_column(column, self.NUMBER_OF_ACTIVATION_CYCLES).iloc[-1]
                )

        for name, _ in self.RUN_TOTALS:
            if name not in found:
                raise ValueError(
                    f"The CHP output for the KPI '{name}' was not found among the run's columns for "
                    f"{self.component_name}; the KPI cannot be reported as absent silently."
                )
        return found

    def get_component_kpi_entries(
        self,
        all_outputs: List[ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the CHP and returns all KPI entries as a list.

        Four indicators describe what the unit did over the simulated period, all four read by
        :meth:`read_run_totals`: the electrical and thermal energy it produced, the fuel mass it
        actually burned, and how many on/off cycles it went through. Cycles are an indicator of
        their own because wear grows with switching, not with runtime.

        Args:
            all_outputs: every output column of the run, searched for this component's by name.
            postprocessing_results: the per-timestep values of those columns.

        Returns:
            List[KpiEntry]: the four entries, tagged as CHP.

        Raises:
            ValueError: When one of the four output columns is missing, empty or carries NaN, via
                :meth:`read_run_totals`.
        """
        found = self.read_run_totals(all_outputs, postprocessing_results)
        return [
            KpiEntry(
                name=name,
                unit=unit,
                value=found[name],
                tag=KpiTagEnumClass.CHP,
                description=self.component_name,
            )
            for name, unit in self.RUN_TOTALS
        ]

    @staticmethod
    def get_cost_capex(config: CHPConfig, simulation_parameters: SimulationParameters) -> CapexCostDataClass:
        """Return the unit's investment cost, embodied CO2, lifetime and maintenance cost.

        A fuel-cell CHP is bought, rated and replaced as one appliance and is priced per kilowatt
        of electrical output (``ComponentType.CHP``), which is how micro-CHP costs are quoted, so
        the figures scale by ``p_el_max`` — stated in watt on the configuration and converted here.
        Where they come from is the all-or-nothing rule stated on :class:`CHPConfig`: the device
        database unless all five cost fields carry values.

        Args:
            config: the CHP configuration, read for ``p_el_max`` and its cost fields.
            simulation_parameters: the simulated year, country and duration, which decide which
                database row applies and what share of the investment falls in the run.

        Returns:
            CapexCostDataClass: the investment cost and embodied CO2, both in total and prorated
            over the simulated period, tagged as CHP.
        """
        capex_cost_data_class = CapexComputationHelperFunctions.compute_capex_costs_and_emissions(
            simulation_parameters=simulation_parameters,
            component_type=lt.ComponentType.CHP,
            unit=lt.Units.KILOWATT,
            size_of_energy_system=config.p_el_max / 1e3,
            config=config,
            kpi_tag=KpiTagEnumClass.CHP,
        )
        CapexComputationHelperFunctions.overwrite_config_values_with_new_capex_values(
            config=config, capex_cost_data_class=capex_cost_data_class
        )
        return capex_cost_data_class

    def get_cost_opex(
        self,
        all_outputs: List[ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Return the unit's operating cost: the fuel it burned, plus maintenance.

        The fuel is the mass the unit really drew, not the mass it asked for, and it is converted
        to energy with the same lower heating value :meth:`i_simulate` divided by to turn power
        into that mass — so the kilowatt-hours priced here are the ones the simulation burned.
        Which fuel it is follows the configured gas type, and so does the tariff: a hydrogen CHP
        is priced at the green-hydrogen factors, a methane one at the gas factors. A hydrogen unit
        therefore reports zero operating CO2, not by omission but because the fuels table gives
        green hydrogen a zero footprint per kWh -- its emissions sit with whatever produced it.

        Args:
            all_outputs: every output column of the run, searched for this component's outputs.
            postprocessing_results: the per-timestep values of those columns.

        Returns:
            OpexCostDataClass: the cost, CO2 and consumption of the fuel burned, plus the
            maintenance cost for the simulated period, tagged as CHP and carrying the fuel's own
            load type.

        Raises:
            ValueError: When one of the run totals is missing, empty or carries NaN, via
                :meth:`read_run_totals`; or when the configured gas type is neither hydrogen nor
                methane, via :meth:`get_fuel_load_type`.
        """
        fuel_load_type = self.get_fuel_load_type()
        fuel_consumed_in_kg = self.read_run_totals(all_outputs, postprocessing_results)[self.FUEL_CONSUMED]
        lower_heating_value_in_kwh_per_kg = (
            PhysicsConfig.get_properties_for_energy_carrier(
                energy_carrier=fuel_load_type
            ).lower_heating_value_in_joule_per_kg
            / 3.6e6
        )
        fuel_consumed_in_kilowatt_hour = fuel_consumed_in_kg * lower_heating_value_in_kwh_per_kg
        emissions_and_cost_factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(
            self.my_simulation_parameters.year, self.my_simulation_parameters.country
        )
        # get_fuel_load_type admits these two carriers and refuses everything else, so the
        # alternative below is the methane one rather than an unhandled case.
        if fuel_load_type == lt.LoadTypes.GREEN_HYDROGEN:
            euro_per_kilowatt_hour = emissions_and_cost_factors.green_hydrogen_gas_costs_in_euro_per_kwh
            co2_in_kg_per_kilowatt_hour = emissions_and_cost_factors.green_hydrogen_gas_footprint_in_kg_per_kwh
        else:
            euro_per_kilowatt_hour = emissions_and_cost_factors.gas_costs_in_euro_per_kwh
            co2_in_kg_per_kilowatt_hour = emissions_and_cost_factors.gas_footprint_in_kg_per_kwh
        return OpexCostDataClass(
            opex_energy_cost_in_euro=fuel_consumed_in_kilowatt_hour * euro_per_kilowatt_hour,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=fuel_consumed_in_kilowatt_hour * co2_in_kg_per_kilowatt_hour,
            total_consumption_in_kwh=fuel_consumed_in_kilowatt_hour,
            loadtype=fuel_load_type,
            kpi_tag=KpiTagEnumClass.CHP,
        )

    def _checked_column(self, column: pd.Series, kpi_name: str) -> pd.Series:
        """Returns a KPI's column only when every value in it is real.

        pandas drops NaN from a sum by default, so an output that was present but never written
        would report zero energy instead of failing, and a NaN in the last row would make the
        cycle count literally NaN — both are the silent absence the missing-output guard exists
        to prevent, arriving through the values instead of through the column list.

        Args:
            column: The output's per-timestep values.
            kpi_name: The KPI the column feeds, for the refusal.

        Returns:
            The column, unchanged.

        Raises:
            ValueError: When the column is empty or carries NaN.
        """
        if column.empty or bool(column.isna().any()):
            raise ValueError(
                f"The CHP output for the KPI '{kpi_name}' of {self.component_name} is "
                f"{'empty' if column.empty else 'carrying NaN'}; the KPI would be silently wrong "
                "rather than absent, so it is refused instead."
            )
        return column

    @staticmethod
    def _energy_in_kilowatt_hour(column: pd.Series, seconds_per_timestep: int) -> float:
        """Integrates one power column to energy, through the one shared conversion.

        Args:
            column: The power values in watt, one per timestep.
            seconds_per_timestep: The constant timestep length.

        Returns:
            The energy in kilowatt-hours, rounded to the three decimals the entries declare.
        """
        return round(
            KpiHelperClass.compute_total_energy_from_power_timeseries(column, seconds_per_timestep), 3
        )

    def write_to_report(self) -> List[str]:
        """Write to report."""
        lines = []
        for config_string in self.chp_config.get_string_dict():
            lines.append(config_string)
        lines.append(f"Component Name: {self.component_name}")
        lines.append("Name: CHP")
        lines.append(f"Min Operation Time [Sec]: {self.min_operation_time_in_seconds}")
        lines.append(f"Min Idle Time [Sec]: {self.min_idle_time_in_seconds}")
        lines.append(f"Gas Type: {self.gas_type}")
        lines.append(f"Operating Mode: {self.operating_mode}")
        lines.append(f"P_el_max [P]: {self.p_el_max}")
        lines.append(f"P_el_min [P]: {self.p_el_min}")
        lines.append(f"Eff_el_min: {self.eff_el_min}")
        lines.append(f"Eff_el_max: {self.eff_el_max}")
        lines.append(f"Mass Flow Max: {self.mass_flow_max}")
        lines.append(f"P_th_min [P]: {self.p_th_min}")
        lines.append(f"P_th_max [P]: {self.p_th_max}")
        lines.append(f"Eff_th_min: {self.eff_th_min}")
        lines.append(f"Eff_th_max: {self.eff_th_max}")
        lines.append(f"Max Temperature [°C]: {self.temperature_max}")
        lines.append(f"Delta T [°C]: {self.delta_t}")

        return lines

"""Advanced fuel cell module."""

import copy
from dataclasses import dataclass
from typing import ClassVar, Dict, List, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import loadtypes as lt, log
from hisim.component import ComponentConnection, ComponentInput, ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class CHPConfig(ConfigBase):
    """Configuration of the modulating fuel-cell CHP: one machine and its power band.

    The unit is described by the band it modulates in -- a minimum and a maximum electrical and
    thermal power with an efficiency at each end -- by the fuel it runs on, by how long it must
    stay on and off once it has switched, and by the water circuit it feeds. The powers are what the
    machine delivers; the efficiencies only set the fuel it burns for them. The named default is
    :meth:`preset_hydrogen`::

        CHPConfig.preset_hydrogen("CHP")

    which is the 3 kW electric, 4 kW thermal hydrogen machine every caller in this repository
    builds; nothing here is sized against a building, so the configuration it returns is complete.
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
    #: Lowest electrical power delivered, in W. Source: BlueGen BG15 and BlueGEN15 in
    #: ``hisim/inputs/chp_system/mock_up_efficiencies.xlsx``, 500 W and 33 % as the smallest modulation; chosen for
    #: this machine by the owner on 2026-12-27.
    p_el_min: float = 500
    #: Lowest thermal power delivered, in W: the heat of the 2,500 W of fuel that ``p_el_min`` needs, 2,500 W x 0.5.
    p_th_min: float = 1_250
    eff_el_min: float = 0.2  # [-]; electricity per fuel at the lowest power
    eff_th_min: float = 0.5  # [-]; heat per fuel at the lowest power
    #: Highest water flow, in kg/s: ``p_th_max`` at a rise of ``delta_temperature`` needs 4,000 / (4,182 x 10) =
    #: 0.0956 kg/s, rounded up; decided by the owner on 2026-12-27.
    mass_flow_max: float = 0.1
    p_el_max: float = 3_000  # [W]; the electrical rating delivered, and the only figure the capex scales by
    p_th_max: float = 4_000  # [W]; the thermal rating delivered
    eff_el_max: float = 0.4  # [-]; electricity per fuel at the highest power
    eff_th_max: float = 0.55  # [-]; heat per fuel at the highest power
    #: Temperature the machine heats its water circuit to, in degrees Celsius.
    temperature_max: float = 80
    #: Temperature rise of the water across the machine, in Kelvin.
    delta_temperature: float = 10

    #: How far the fuel for the electricity and the fuel for the heat may differ at one end of the power band, as a
    #: share of the smaller one. Estimate: room for figures rounded in a datasheet; the preset's differ by 3 %.
    LARGEST_FUEL_DIFFERENCE: ClassVar[float] = 0.1

    def __post_init__(self) -> None:
        """Refuses a machine whose powers and efficiencies contradict each other.

        For example, 2,000 W of electricity at 0.2 need 10,000 W of fuel, more than the 7,368 W the preset burns at
        full load, so they cannot be its lowest power. The checks at the two ends hold for every load between them,
        because the powers and the efficiencies change linearly from one end to the other. A highest electrical power
        of 0 W or less is refused because the investment cost is that rating times a price per kilowatt: the machine
        would read as free rather than as unrated.

        Raises:
            ValueError: For a ``p_el_max`` that is not strictly positive, a lowest power that is not above 0 W or lies
                above the highest, an efficiency that is not above 0, efficiencies that together exceed 1, electricity
                and heat that need different fuel flows, or more fuel at the lowest power than at the highest.
        """
        if not self.p_el_max > 0.0:
            raise ValueError(
                f"The CHP maximum electrical power must be strictly positive, not {self.p_el_max} W. "
                "It is what the investment cost is scaled by, so an unrated unit would be costed as free."
            )
        for kind, lowest_in_watt, highest_in_watt in (
            ("electrical", self.p_el_min, self.p_el_max),
            ("thermal", self.p_th_min, self.p_th_max),
        ):
            if not 0.0 < lowest_in_watt <= highest_in_watt:
                raise ValueError(
                    f"The CHP's lowest {kind} power must lie above 0 W and not above its highest, got {lowest_in_watt} W and {highest_in_watt} W."
                )
        fuel_at_lowest_in_watt = self.checked_fuel_power_in_watt("lowest", self.p_el_min, self.p_th_min, self.eff_el_min, self.eff_th_min)
        fuel_at_highest_in_watt = self.checked_fuel_power_in_watt("highest", self.p_el_max, self.p_th_max, self.eff_el_max, self.eff_th_max)
        if fuel_at_lowest_in_watt > fuel_at_highest_in_watt:
            raise ValueError(
                f"The CHP would burn more fuel at its lowest power ({fuel_at_lowest_in_watt:.0f} W) than at its highest "
                f"({fuel_at_highest_in_watt:.0f} W). Lower p_el_min and p_th_min, or raise eff_el_min and eff_th_min."
            )

    @staticmethod
    def fuel_power_in_watt(
        electrical_power_in_watt: float, thermal_power_in_watt: float, electrical_efficiency: float, thermal_efficiency: float
    ) -> float:
        """Return the fuel that gives both the electricity and the heat, in W.

        One fuel flow gives both, so it is their sum divided by the sum of the efficiencies. For example, 500 W of
        electricity at 0.2 and 1,250 W of heat at 0.5 come from 2,500 W of fuel.

        Args:
            electrical_power_in_watt: The electricity delivered, in W.
            thermal_power_in_watt: The heat delivered, in W.
            electrical_efficiency: The electricity per fuel, 0 to 1.
            thermal_efficiency: The heat per fuel, 0 to 1.

        Returns:
            The fuel burnt, in W of its lower heating value.
        """
        return (electrical_power_in_watt + thermal_power_in_watt) / (electrical_efficiency + thermal_efficiency)

    @staticmethod
    def checked_fuel_power_in_watt(
        end_of_band: str, electrical_power_in_watt: float, thermal_power_in_watt: float, electrical_efficiency: float, thermal_efficiency: float
    ) -> float:
        """Return the fuel at one end of the power band, in W, after checking that its four figures fit together.

        For example, 3,000 W at 0.4 and 4,000 W at 0.55 need 7,500 W and 7,273 W of fuel, close enough to be one flow
        of 7,368 W; 3,000 W at 0.4 and 1,000 W at 0.55 need 7,500 W and 1,818 W and are refused.

        Args:
            end_of_band: "lowest" or "highest", for the message.
            electrical_power_in_watt: The electricity delivered, in W.
            thermal_power_in_watt: The heat delivered, in W.
            electrical_efficiency: The electricity per fuel, 0 to 1.
            thermal_efficiency: The heat per fuel, 0 to 1.

        Returns:
            The fuel burnt, in W of its lower heating value.

        Raises:
            ValueError: For an efficiency that is not above 0, efficiencies that together exceed 1, or electricity and
                heat whose fuel flows differ by more than :attr:`LARGEST_FUEL_DIFFERENCE`.
        """
        if not (electrical_efficiency > 0.0 and thermal_efficiency > 0.0 and electrical_efficiency + thermal_efficiency <= 1.0):
            raise ValueError(
                f"The CHP's efficiencies at its {end_of_band} power must lie above 0 and not exceed 1 together, got "
                f"{electrical_efficiency} electrical and {thermal_efficiency} thermal."
            )
        fuel_for_electricity_in_watt = electrical_power_in_watt / electrical_efficiency
        fuel_for_heat_in_watt = thermal_power_in_watt / thermal_efficiency
        smaller_in_watt, larger_in_watt = sorted((fuel_for_electricity_in_watt, fuel_for_heat_in_watt))
        if larger_in_watt > smaller_in_watt * (1.0 + CHPConfig.LARGEST_FUEL_DIFFERENCE):
            raise ValueError(
                f"The CHP makes electricity and heat from one fuel flow, but at its {end_of_band} power "
                f"{electrical_power_in_watt} W of electricity at {electrical_efficiency} need {fuel_for_electricity_in_watt:.0f} W of fuel and "
                f"{thermal_power_in_watt} W of heat at {thermal_efficiency} need {fuel_for_heat_in_watt:.0f} W."
            )
        return CHPConfig.fuel_power_in_watt(electrical_power_in_watt, thermal_power_in_watt, electrical_efficiency, thermal_efficiency)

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
    by the fuel's lower heating value: a port on a mass-flow channel, :mod:`hisim.contracts.energy_ports`), the electricity it
    produces, ``ElectricityOutput``, and the heat it gives its water, ``ThermalOutputPower`` (both ``PRODUCTION``), and
    the fuel it burns minus both, ``ConversionLossInWatt`` (``LOSS`` of the fuel). For example, the hydrogen preset at
    full load burns 7,368 W of hydrogen for 3,000 W of electricity and 4,000 W of heat, and loses 368 W; at its lowest
    power it burns 2,500 W for 500 W and 1,250 W, and loses 750 W.
    """

    cost_relevance = CostRelevance.PRICED

    #: Specific heat capacity of water in J/(kg*K), which turns the thermal power the machine
    #: produces into the mass flow and the temperature rise of the circuit it feeds.
    SPECIFIC_HEAT_CAPACITY_WATER: ClassVar[float] = 4182

    # Inputs
    #: The share of the highest electrical power to run at, 0 to 1; a share below the lowest power runs at the lowest.
    ControlSignal: ClassVar[str] = "ControlSignal"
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
        self.state: CHPState = CHPState(start_timestep=0, cycle_number=0)
        self.previous_state: CHPState = copy.deepcopy(self.state)

        self.p_el_max: float = self.chp_config.p_el_max
        self.p_th_max: float = self.chp_config.p_th_max
        self.p_th_min: float = self.chp_config.p_th_min
        self.p_el_min: float = self.chp_config.p_el_min
        self.mass_flow_max: float = self.chp_config.mass_flow_max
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

    def operating_point_in_watt(self, control_signal: float) -> Tuple[float, float, float]:
        """Return the electricity and the heat a running machine delivers and the fuel it burns for them, in W.

        The signal sets the electricity, at least the lowest power. The heat and both efficiencies lie at the same
        place between their lowest and highest values as the electricity between its own. For example, the hydrogen
        preset at a signal of 7/12 delivers 1,750 W of electricity and 2,625 W of heat, half way up its band, from
        5,303 W of fuel. A machine whose lowest and highest electrical power are equal always runs at full load.

        Args:
            control_signal: The share of the highest electrical power to run at, 0 to 1.

        Returns:
            The electricity, the heat and the fuel, in W.
        """
        el_power = max(control_signal * self.p_el_max, self.p_el_min)
        electrical_band_in_watt = self.p_el_max - self.p_el_min
        place_in_band = (el_power - self.p_el_min) / electrical_band_in_watt if electrical_band_in_watt > 0.0 else 1.0
        th_power = self.p_th_min + place_in_band * (self.p_th_max - self.p_th_min)
        eff_el = self.eff_el_min + place_in_band * (self.eff_el_max - self.eff_el_min)
        eff_th = self.eff_th_min + place_in_band * (self.eff_th_max - self.eff_th_min)
        return el_power, th_power, CHPConfig.fuel_power_in_watt(el_power, th_power, eff_el, eff_th)

    def simulate_chp(self, control_signal: float, stsv: SingleTimeStepValues, timestep: int) -> Tuple[float, float, float]:
        """Decide whether the machine runs, write its outputs but the fuel, and return its powers.

        Args:
            control_signal: The share of the highest electrical power to run at, 0 to 1; 0 asks it to stop.
            stsv: The values of the step.
            timestep: The step being simulated.

        Returns:
            The electricity, the heat and the fuel, in W; all 0 while the machine is off.
        """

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
                return el_power, th_power, 0.0

            # The machine stays on. If it wants to stop before its minimum running time, the signal 0 gives its lowest power.
            el_power, th_power, fuel_power = self.operating_point_in_watt(control_signal)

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
            return el_power, th_power, fuel_power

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

            el_power, th_power, fuel_power = self.operating_point_in_watt(control_signal)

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
            fuel_power = 0

        stsv.set_output_value(self.th_power_channel, th_power)  # ThermalPowerOutput
        stsv.set_output_value(self.mass_out_temp_channel, mass_out_temp)  # mass output temp
        stsv.set_output_value(self.mass_out_channel, mass_out)  # mass output flow
        stsv.set_output_value(self.el_power_channel, el_power)  # mass output flow
        # zu ändern, da gas_demand=!gas_power
        stsv.set_output_value(self.number_of_cycles_channel, self.number_of_cycles)

        return el_power, th_power, fuel_power

    def calculate_control_signal(self, stsv: SingleTimeStepValues) -> float:
        """Return the control signal at which the machine makes the electricity it is asked for.

        Below 30 W it is 0, which stops the machine; from there it is the share of the highest electrical power, at most
        1. For example, the hydrogen preset asked for 1,500 W returns 0.5. A request below the lowest power gives a
        signal at which the machine runs at its lowest power (:meth:`operating_point_in_watt`).

        Args:
            stsv: The values of the step, for the electricity the machine is asked for.

        Returns:
            The control signal, 0 to 1.
        """
        target_in_watt = stsv.get_input_value(self.electricity_target_channel)
        if target_in_watt < 30:
            return 0.0
        return min(target_in_watt / self.p_el_max, 1.0)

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
            elif control_signal > 1 or control_signal < 0:
                control_signal = 1

        if control_signal > 1 or control_signal < 0:
            raise ValueError(
                f"Expected a control signal between 0 and 1, got {control_signal}"
            )

        el_power, th_power, fuel_power = self.simulate_chp(
            control_signal=control_signal, stsv=stsv, timestep=timestep
        )
        gas_demand_target = fuel_power / self.fuel_lower_heating_value_in_joule_per_kg
        # Check if enough hydrogen is in the tank
        gas_demand_real_used: float = 0
        if el_power == 0 and th_power == 0:
            gas_demand_real_used = 0
        elif self.gas_type == "Hydrogen":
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
                stsv.set_output_value(self.el_power_channel, 0)  # ElectricityOutput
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

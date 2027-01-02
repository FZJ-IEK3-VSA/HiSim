"""Advanced fuel cell module."""

import math
import operator
from dataclasses import dataclass, field, fields, replace
from enum import Enum
from typing import Callable, ClassVar, Dict, List, NamedTuple, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentConnection, ComponentInput, ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.kpi_structure import KpiEntry, KpiHelperClass, KpiTagEnumClass
from hisim.part_load import PartLoadRule
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pumps import FixedLiftPump


class CHPOperatingMode(str, Enum):
    """What the machine follows.

    ``ELECTRICITY`` follows the electricity asked for at :attr:`CHP.ElectricityFromCHPTarget`, ``HEAT`` the share a heat
    controller sends to :attr:`CHP.ControlSignal`, and ``BOTH`` the larger of the two, which is the electricity asked
    for as long as no heat controller is connected.
    """

    HEAT = "HEAT"
    ELECTRICITY = "ELECTRICITY"
    BOTH = "BOTH"


@dataclass_json
@dataclass
class CHPConfig(ConfigBase):
    """Configuration of the modulating fuel-cell CHP: one machine and its power band.

    The unit is described by the band it modulates in -- a minimum and a maximum electrical and
    thermal power with an efficiency at each end -- by the fuel it runs on, by how long it must
    stay on and off once it has switched, and by the water circuit it feeds. A machine that only runs
    at full load has the same figures at both ends.

    The powers are what the machine delivers. The efficiencies only set the fuel, and only their sum
    counts: electricity and heat come from one fuel flow, their sum divided by the sum of the
    efficiencies. For example, the hydrogen preset delivers 3,000 W and 4,000 W at full load from
    7,000 / (0.4 + 0.55) = 7,368 W of fuel. Its electricity is then 0.407 and its heat 0.543 of the fuel,
    not exactly the 0.4 and 0.55 configured, because these four figures do not fit together exactly.
    The named default is :meth:`preset_hydrogen`::

        CHPConfig.preset_hydrogen("CHP")

    which is the 3 kW electric, 4 kW thermal hydrogen machine every caller in this repository
    builds; nothing here is sized against a building, so the configuration it returns is complete.
    """

    MAIN_CLASS = "hisim.components.advanced_fuel_cell.CHP"

    #: How far the fuel for the electricity and the fuel for the heat may differ at one end of the power band, as a
    #: share of the smaller one. Estimate: room for figures rounded in a datasheet; the preset's differ by 3 %.
    LARGEST_FUEL_DIFFERENCE: ClassVar[float] = 0.1
    #: The machine stops when it is asked for less electricity than this, in W; ``p_el_min`` cannot lie below it.
    #: Estimate without a source: 6 % of the preset's lowest power, so little that nearly all the electricity of a start
    #: would be more than was asked for.
    STOPS_BELOW_ELECTRICITY_IN_WATT: ClassVar[float] = 30
    #: The fuels the machine burns.
    FUELS: ClassVar[Tuple[lt.LoadTypes, ...]] = (lt.LoadTypes.GREEN_HYDROGEN, lt.LoadTypes.GAS)
    #: The limits of a power, a flow or a temperature rise, and those of an efficiency.
    ABOVE_ZERO: ClassVar[Dict[str, float]] = {"exclusiveMinimum": 0.0}
    EFFICIENCY: ClassVar[Dict[str, float]] = {"exclusiveMinimum": 0.0, "maximum": 1.0}
    #: The kinds of limit a field declares, each in words and as the comparison a value has to pass.
    LIMITS: ClassVar[Dict[str, Tuple[str, Callable[[float, float], bool]]]] = {
        "minimum": ("at least", operator.ge),
        "exclusiveMinimum": ("above", operator.gt),
        "maximum": ("at most", operator.le),
    }

    component_id: ComponentID
    #: Minimum time the machine stays on once it has started, in s.
    min_operation_time_in_seconds: float = field(default=3600.0, metadata={"minimum": 0.0})
    #: Minimum time the machine stays off once it has stopped, in s.
    min_idle_time_in_seconds: float = field(default=900.0, metadata={"minimum": 0.0})
    #: The fuel, one of :attr:`FUELS`; it decides the load type and the heating value of the fuel ports.
    gas_type: lt.LoadTypes = field(default=lt.LoadTypes.GREEN_HYDROGEN, metadata={"enum": [fuel.name for fuel in FUELS]})
    operating_mode: CHPOperatingMode = CHPOperatingMode.BOTH
    #: Lowest electrical power delivered, in W. Estimate: the preset is a generic machine and no product; 500 W is the
    #: lowest power of two fuel cells in ``hisim/inputs/chp_system/mock_up_efficiencies.xlsx``, BlueGEN15 and BlueGen
    #: BG15, whose other figures differ from the ones here.
    p_el_min: float = field(default=500, metadata={"minimum": STOPS_BELOW_ELECTRICITY_IN_WATT})
    #: Lowest thermal power delivered, in W: the heat of the 2,500 W of fuel that ``p_el_min`` needs, 2,500 W x 0.5.
    p_th_min: float = field(default=1_250, metadata=ABOVE_ZERO)
    eff_el_min: float = field(default=0.2, metadata=EFFICIENCY)  # [-]; electricity per fuel at the lowest power
    eff_th_min: float = field(default=0.5, metadata=EFFICIENCY)  # [-]; heat per fuel at the lowest power
    #: Highest water flow, in kg/s. It has to carry ``p_th_max`` at a rise of ``delta_temperature``: 4,000 W / (4,180 J/(kg K)
    #: x 10 K) = 0.0957 kg/s, rounded up.
    mass_flow_max: float = field(default=0.1, metadata=ABOVE_ZERO)
    p_el_max: float = field(default=3_000, metadata=ABOVE_ZERO)  # [W]; the electrical rating delivered
    p_th_max: float = field(default=4_000, metadata=ABOVE_ZERO)  # [W]; the thermal rating delivered
    eff_el_max: float = field(default=0.4, metadata=EFFICIENCY)  # [-]; electricity per fuel at the highest power
    eff_th_max: float = field(default=0.55, metadata=EFFICIENCY)  # [-]; heat per fuel at the highest power
    #: Temperature rise of the water across the machine, in Kelvin.
    delta_temperature: float = field(default=10, metadata=ABOVE_ZERO)

    def __post_init__(self) -> None:
        """Refuse a configuration that no machine can have, before a run starts.

        For example, 1,600 W of electricity and 4,000 W of heat at 0.2 and 0.5 need 5,600 / 0.7 = 8,000 W of fuel, more
        than the 7,368 W the preset burns at full load, so they cannot be its lowest powers. :class:`CHP` checks again
        when it is built, because a configuration can be changed after it was made.

        Each value has to lie within the limits its field declares; the schema of the energy-system files shows the
        same limits. The powers and the efficiencies are then checked at the two ends of the power band. From them
        follows for every load between: the machine never delivers more than it burns, and more electricity never needs
        less fuel. The rule that the fuel for the electricity and the fuel for the heat are nearly the same holds at the
        two ends only. Between them the share of each product in the fuel follows from the two powers: the preset asked
        for 1,500 W makes 0.312 of its fuel electricity, where a straight line between 0.2 and 0.4 would give 0.28.

        Raises:
            ValueError: For a fuel that is not one of :attr:`FUELS`, an operating mode that is not a
                :class:`CHPOperatingMode`, a value that is no number, not finite or outside the limits of its field, a
                lowest power above the highest, one electrical power with two different heats or efficiencies, a water
                flow too small for the highest thermal power, or efficiencies that do not fit the powers
                (:meth:`_check_fuel`).
        """
        if not isinstance(self.gas_type, lt.LoadTypes) or self.gas_type not in self.FUELS:
            raise ValueError(f"The CHP's gas_type must be one of {', '.join(fuel.name for fuel in self.FUELS)}, got {self.gas_type!r}.")
        if not isinstance(self.operating_mode, CHPOperatingMode):
            raise ValueError(f"The CHP's operating_mode must be one of {', '.join(CHPOperatingMode.__members__)}, got {self.operating_mode!r}.")
        for config_field in fields(self):
            limits = {kind: config_field.metadata[kind] for kind in self.LIMITS if kind in config_field.metadata}
            value = getattr(self, config_field.name)
            is_finite_number = isinstance(value, (int, float)) and not isinstance(value, bool) and -math.inf < value < math.inf
            if limits and not (is_finite_number and all(self.LIMITS[kind][1](value, limit) for kind, limit in limits.items())):
                allowed = " and ".join(f"{self.LIMITS[kind][0]} {limit}" for kind, limit in limits.items())
                raise ValueError(f"The CHP's {config_field.name} must be a finite number {allowed}, got {value!r}.")
        for low, high in (("p_el_min", "p_el_max"), ("p_th_min", "p_th_max")):
            if getattr(self, low) > getattr(self, high):
                raise ValueError(f"The CHP's {low} of {getattr(self, low)} W lies above its {high} of {getattr(self, high)} W.")
        if self.p_el_min == self.p_el_max and (self.p_th_min, self.eff_el_min, self.eff_th_min) != (self.p_th_max, self.eff_el_max, self.eff_th_max):
            raise ValueError(
                f"The CHP's p_el_min and p_el_max are both {self.p_el_max} W, so p_th_min, eff_el_min and eff_th_min must equal p_th_max, eff_el_max and "
                f"eff_th_max; got {self.p_th_min} W, {self.eff_el_min} and {self.eff_th_min} against {self.p_th_max} W, {self.eff_el_max} and {self.eff_th_max}."
            )
        unlimited_pump = FixedLiftPump(target_lift_in_kelvin=self.delta_temperature)
        needed_flow_in_kg_per_second = unlimited_pump.operating_point(
            heat_power_in_watt=self.p_th_max, return_temperature_in_celsius=0.0
        ).mass_flow_in_kg_per_second
        if needed_flow_in_kg_per_second > self.mass_flow_max:
            raise ValueError(
                f"The CHP's p_th_max of {self.p_th_max} W needs {needed_flow_in_kg_per_second:.4f} kg/s of water at a delta_temperature of "
                f"{self.delta_temperature} K, more than its mass_flow_max of {self.mass_flow_max} kg/s."
            )
        self._check_fuel()

    def _check_fuel(self) -> None:
        """Refuse efficiencies that do not fit the powers at one of the two ends of the power band.

        For example, 3,000 W at 0.4 and 4,000 W at 0.55 need 7,500 W and 7,273 W of fuel, close enough to be one flow
        of 7,368 W; 3,000 W at 0.4 and 1,000 W at 0.55 need 7,500 W and 1,818 W and are refused.

        Raises:
            ValueError: For efficiencies that together exceed 1, electricity and heat whose fuel flows differ by more
                than :attr:`LARGEST_FUEL_DIFFERENCE`, more fuel at the lowest power than at the highest, or powers so
                large that their fuel is no finite number.
        """
        fuel_in_watt = []
        for end, electricity_in_watt, heat_in_watt, electrical_efficiency, thermal_efficiency in (
            ("lowest", self.p_el_min, self.p_th_min, self.eff_el_min, self.eff_th_min),
            ("highest", self.p_el_max, self.p_th_max, self.eff_el_max, self.eff_th_max),
        ):
            if electrical_efficiency + thermal_efficiency > 1.0:
                raise ValueError(f"The CHP's efficiencies at its {end} power, {electrical_efficiency} and {thermal_efficiency}, together exceed 1.")
            fuel_for_electricity_in_watt = electricity_in_watt / electrical_efficiency
            fuel_for_heat_in_watt = heat_in_watt / thermal_efficiency
            smaller_in_watt, larger_in_watt = sorted((fuel_for_electricity_in_watt, fuel_for_heat_in_watt))
            if larger_in_watt > smaller_in_watt * (1.0 + self.LARGEST_FUEL_DIFFERENCE):
                raise ValueError(
                    f"The CHP makes electricity and heat from one fuel flow, but at its {end} power {electricity_in_watt} W of electricity at "
                    f"{electrical_efficiency} need {fuel_for_electricity_in_watt:.0f} W of fuel and {heat_in_watt} W of heat at {thermal_efficiency} "
                    f"need {fuel_for_heat_in_watt:.0f} W."
                )
            fuel_in_watt.append((electricity_in_watt + heat_in_watt) / (electrical_efficiency + thermal_efficiency))
        if not fuel_in_watt[0] <= fuel_in_watt[1] < math.inf:
            raise ValueError(
                f"The CHP would burn {fuel_in_watt[0]:.0f} W of fuel at its lowest power and {fuel_in_watt[1]:.0f} W at its highest; the first may not be "
                "larger, and both must be finite. Lower p_el_min and p_th_min, or raise eff_el_min and eff_th_min."
            )

    @preset
    @classmethod
    def preset_hydrogen(cls, name: str) -> "CHPConfig":
        """The 3 kW electric, 4 kW thermal modulating hydrogen fuel cell, on every field default."""
        return cls(component_id=ComponentID(name=name))


class CHPState(NamedTuple):
    """Whether the machine runs, since which step, and how often it has started."""

    start_timestep: int = 0
    is_running: bool = False
    cycle_number: int = 0


class CHPOperatingPoint(NamedTuple):
    """What the machine delivers and burns in one step.

    A machine that is off has only the outlet temperature, ``CHPOperatingPoint(inlet_temperature)``: its water does not
    flow and leaves as warm as it enters, as at the boiler, so that nobody reads a supply of 0 °C.
    """

    water_outlet_temperature_in_celsius: float
    water_flow_in_kg_per_second: float = 0.0
    electricity_in_watt: float = 0.0
    heat_in_watt: float = 0.0
    fuel_in_watt: float = 0.0


class CHP(PhysicsComponent):
    """The modulating fuel-cell CHP: it makes electricity and heat from one fuel flow and heats water with the heat.

    Each step it decides whether it runs (:meth:`next_state`) and, if so, at which electricity, heat, fuel, water flow
    and outlet temperature (:meth:`operating_point`).

    Components to connect to:
    (1) CHPController, its L1 controller, which commands :attr:`ElectricityFromCHPTarget`. The input of the command
    the operating mode follows is mandatory: a CHP without its controller is refused at build time rather than
    idling for a whole run at 0 W.

    Its energy ports: the fuel it burns, hydrogen or natural gas, ``GasDemandReal`` in kg/s (``CONSUMPTION``, counted
    by the fuel's lower heating value: a port on a mass-flow channel, :mod:`hisim.contracts.energy_ports`), the electricity it
    produces, ``ElectricityOutput``, and the heat it gives its water, ``ThermalOutputPower`` (both ``PRODUCTION``), and
    the fuel it burns minus both, ``ConversionLossInWatt`` (``LOSS`` of the fuel). For example, the hydrogen preset at
    full load burns 7,368 W of hydrogen for 3,000 W of electricity and 4,000 W of heat, and loses 368 W; at its lowest
    power it burns 2,500 W for 500 W and 1,250 W, and loses 750 W.

    Two simplifications of its water. The four water channels are no fluid loop, so the heat is booked on
    ``ThermalOutputPower`` alone and no store can take the machine as its generator yet. And the outlet has no highest
    temperature: water that enters at 80 °C leaves at 90 °C, although a real machine would throttle or stop.
    """

    cost_relevance = CostRelevance.PRICED

    # Inputs
    #: The share of the highest electrical power to run at, 0 to 1; a share below the lowest power runs at the lowest and
    #: 0 asks the machine to stop. It means the same for a heat controller, as the heat follows the electricity: the
    #: hydrogen preset at 0.5 delivers 1,500 W of electricity and 2,350 W of heat, not half its heat. A machine in the
    #: mode ``HEAT`` cannot be built into a system without it.
    ControlSignal: ClassVar[str] = "ControlSignal"
    MassflowInputTemperature: ClassVar[str] = "MassflowInputTemperature"
    #: The electricity asked for, in W; a machine in another mode than ``HEAT`` cannot be built into a system without it.
    ElectricityFromCHPTarget: ClassVar[str] = "ElectricityFromCHPTarget"
    #: What the hydrogen tank could not release of the request in ``GasDemandTarget``, in kg; anything above 0 stops the
    #: machine, which does not run on a part of its hydrogen. Without a tank the hydrogen comes from a network that
    #: always delivers.
    HydrogenNotReleased: ClassVar[str] = "HydrogenNotReleased"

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
        """Take a copy of the configuration, which checks it again, and declare the inputs and outputs.

        A later change of the caller's configuration does not reach the machine.

        Raises:
            ValueError: For a configuration that :class:`CHPConfig` refuses.
        """
        config = replace(config)
        self.my_simulation_parameters = my_simulation_parameters
        self.config: CHPConfig = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.pump: FixedLiftPump = FixedLiftPump(
            target_lift_in_kelvin=config.delta_temperature, maximal_mass_flow_in_kg_per_second=config.mass_flow_max
        )
        self.state: CHPState = CHPState()
        self.previous_state: CHPState = self.state

        # Inputs
        self.control_signal_channel: ComponentInput = self.add_input(
            self.component_name,
            CHP.ControlSignal,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            mandatory=config.operating_mode is CHPOperatingMode.HEAT,
        )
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
            mandatory=config.operating_mode is not CHPOperatingMode.HEAT,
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
            output_description="The water the CHP heats, in kg/s: the flow its heat warms by delta_temperature, 0 while it is off.",
        )
        self.mass_out_temp_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.MassflowOutputTemperature,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The temperature the water leaves the CHP at, in °C; that of the water entering while it is off.",
        )
        # The two gas-demand channels report the fuel the CHP asks for and the fuel it
        # actually gets, both as a mass flow in kg/s.  Which fuel that is depends on the
        # configured gas type, so the load type follows the carrier (see the LoadTypes
        # convention, rule 3): a hydrogen CHP reports GREEN_HYDROGEN, a natural-gas CHP GAS.
        fuel_load_type = config.gas_type
        self.gas_demand_target_channel: ComponentOutput = self.add_output(
            self.component_name,
            CHP.GasDemandTarget,
            fuel_load_type,
            lt.Units.KG_PER_SEC,
            output_description=(
                "The fuel the CHP asks for in the step, in kg/s, >= 0: what it burns, or what it would burn in a step in "
                "which its hydrogen tank releases none."
            ),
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
            output_description="How often the CHP has started since the run began; a start without hydrogen does not count.",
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

    def i_prepare_simulation(self) -> None:
        """Prepares the simulation."""
        pass

    def i_save_state(self) -> None:
        """Saves the state."""
        self.previous_state = self.state

    def i_restore_state(self) -> None:
        """Restores the state."""
        self.state = self.previous_state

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

    def calculate_control_signal(self, target_in_watt: float) -> float:
        """Return the control signal at which the machine makes the electricity it is asked for.

        It is the share of the highest electrical power, at most 1. For example, the hydrogen preset asked for 1,500 W
        returns 0.5. Below 30 W it is 0, which asks the machine to stop. A request from there up to the lowest power
        gives a signal at which the machine runs at its lowest power (:meth:`operating_point`). An infinite request
        gives 1; the check of all result columns after the run refuses the column it came from.

        Args:
            target_in_watt: The electricity the machine is asked for, in W.

        Returns:
            The control signal, 0 to 1.

        Raises:
            ValueError: For a request that is not a number.
        """
        if target_in_watt < CHPConfig.STOPS_BELOW_ELECTRICITY_IN_WATT:
            return 0.0
        return PartLoadRule.validated_ratio(min(target_in_watt / self.config.p_el_max, 1.0), "The CHP's ElectricityFromCHPTarget as a share of p_el_max")

    def requested_control_signal(self, stsv: SingleTimeStepValues) -> float:
        """Return the control signal the operating mode follows: the heat controller's, the electricity's or the larger.

        Args:
            stsv: The values of the step.

        Returns:
            The control signal, 0 to 1.

        Raises:
            ValueError: For a signal outside 0 to 1, or one that is not a number.
        """
        mode = self.config.operating_mode
        for_heat = for_electricity = 0.0
        if mode is not CHPOperatingMode.ELECTRICITY:
            for_heat = PartLoadRule.validated_ratio(stsv.get_input_value(self.control_signal_channel), "The CHP's ControlSignal")
        if mode is not CHPOperatingMode.HEAT:
            for_electricity = self.calculate_control_signal(stsv.get_input_value(self.electricity_target_channel))
        return max(for_heat, for_electricity)

    def next_state(self, control_signal: float, timestep: int) -> CHPState:
        """Return whether the machine runs in this step, from its state at the start of the step and the signal.

        A running machine asked to stop goes on until its minimum operation time has passed, and a stopped one asked to
        run waits until its minimum idle time has passed.

        Args:
            control_signal: The share of the highest electrical power to run at; 0 asks the machine to stop.
            timestep: The step being simulated.

        Returns:
            The state of this step; the same one if the machine does not switch.
        """
        state = self.state
        if state.is_running == (control_signal > 0.0):
            return state
        minimum_time_in_seconds = self.config.min_operation_time_in_seconds if state.is_running else self.config.min_idle_time_in_seconds
        if not self.has_lasted(
            minimum_time_in_seconds,
            start_timestep=state.start_timestep,
            timestep=timestep,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
        ):
            return state
        if state.is_running:
            return CHPState(start_timestep=timestep, is_running=False, cycle_number=state.cycle_number)
        return CHPState(start_timestep=timestep, is_running=True, cycle_number=state.cycle_number + 1)

    def operating_point(self, control_signal: float, water_inlet_temperature_in_celsius: float) -> CHPOperatingPoint:
        """Return what a running machine delivers and burns at a control signal.

        The signal sets the electricity, at least the lowest power; 0 therefore gives the lowest power, at which a
        machine runs that is asked to stop before its minimum operation time has passed. The heat and the sum of the
        efficiencies lie at the same place between their lowest and highest values as the electricity between its own.
        For example, the hydrogen preset at a signal of 7/12 delivers 1,750 W of electricity and 2,625 W of heat, half
        way up its band, from 4,375 / 0.825 = 5,303 W of fuel. The pump runs the water flow that heat warms by the
        configured rise.

        Args:
            control_signal: The share of the highest electrical power to run at, 0 to 1.
            water_inlet_temperature_in_celsius: The temperature of the water that enters the machine.

        Returns:
            The operating point.
        """
        config = self.config
        electricity_in_watt = max(control_signal * config.p_el_max, config.p_el_min)
        band_in_watt = config.p_el_max - config.p_el_min
        place_in_band = (electricity_in_watt - config.p_el_min) / band_in_watt if band_in_watt > 0.0 else 1.0
        heat_in_watt = config.p_th_min + place_in_band * (config.p_th_max - config.p_th_min)
        lowest_efficiency = config.eff_el_min + config.eff_th_min
        efficiency = lowest_efficiency + place_in_band * (config.eff_el_max + config.eff_th_max - lowest_efficiency)
        water = self.pump.operating_point(heat_power_in_watt=heat_in_watt, return_temperature_in_celsius=water_inlet_temperature_in_celsius)
        return CHPOperatingPoint(
            water_outlet_temperature_in_celsius=water.supply_temperature_in_celsius,
            water_flow_in_kg_per_second=water.mass_flow_in_kg_per_second,
            electricity_in_watt=electricity_in_watt,
            heat_in_watt=heat_in_watt,
            fuel_in_watt=(electricity_in_watt + heat_in_watt) / efficiency,
        )

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Decide whether the machine runs and write what it delivers and burns.

        Every pass, a forced one too, decides anew from the state at the start of the step and the commands of that pass.
        Holding a decision against a command that flips between the passes is the task of the controllers.

        A machine whose tank does not release the hydrogen it asks for delivers nothing in that step, also within its
        minimum operation time. ``GasDemandTarget`` keeps the request through all passes of the step, so that the tank
        goes on answering the same question. A machine that ran stops: its minimum idle time begins, in which it asks for
        nothing. A machine that was off stays off as if it had not been asked: it has made no start, no idle time begins,
        and it asks again in the next step, so it starts in the first step in which the tank has hydrogen.

        Raises:
            ValueError: For a control signal outside 0 to 1, a request that is not a number, or an amount of hydrogen not
                released that is negative or not a number.
        """
        control_signal = self.requested_control_signal(stsv)
        water_inlet_temperature_in_celsius = stsv.get_input_value(self.mass_inp_temp_channel)
        state_at_start = self.state
        self.state = self.next_state(control_signal, timestep)
        if self.state.is_running:
            point = self.operating_point(control_signal, water_inlet_temperature_in_celsius)
        else:
            point = CHPOperatingPoint(water_inlet_temperature_in_celsius)
        fuel_in_kg_per_second = point.fuel_in_watt / self.fuel_lower_heating_value_in_joule_per_kg
        stsv.set_output_value(self.gas_demand_target_channel, fuel_in_kg_per_second)
        if self.state.is_running and self.config.gas_type is lt.LoadTypes.GREEN_HYDROGEN:
            not_released_in_kg = stsv.get_input_value(self.hydrogen_not_released_channel)
            if not not_released_in_kg >= 0.0:
                raise ValueError(f"The CHP's HydrogenNotReleased must be 0 kg or more, got {not_released_in_kg}.")
            if not_released_in_kg > 0.0:
                self.state = state_at_start
                if state_at_start.is_running:
                    self.state = CHPState(start_timestep=timestep, is_running=False, cycle_number=state_at_start.cycle_number)
                point = CHPOperatingPoint(water_inlet_temperature_in_celsius)
                fuel_in_kg_per_second = 0.0

        stsv.set_output_value(self.el_power_channel, point.electricity_in_watt)
        stsv.set_output_value(self.th_power_channel, point.heat_in_watt)
        stsv.set_output_value(self.mass_out_channel, point.water_flow_in_kg_per_second)
        stsv.set_output_value(self.mass_out_temp_channel, point.water_outlet_temperature_in_celsius)
        stsv.set_output_value(self.gas_demand_real_used_channel, fuel_in_kg_per_second)
        stsv.set_output_value(self.conversion_loss_channel, point.fuel_in_watt - point.electricity_in_watt - point.heat_in_watt)
        stsv.set_output_value(self.number_of_cycles_channel, self.state.cycle_number)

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
        """Return the configuration as report lines."""
        return self.config.get_string_dict()

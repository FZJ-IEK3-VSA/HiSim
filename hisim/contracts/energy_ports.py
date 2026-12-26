"""Plain energy-port, fluid-loop, statistic, and component-kind contracts crossing the component/postprocessing seam.

These value types are declared by components (re-exported through :mod:`hisim.energy_port`) and read by the energy
balance and post-processing through frozen run records (:mod:`hisim.contracts.run_record`) without importing the
component runtime.
"""

from __future__ import annotations

import dataclasses
import enum
import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import ClassVar, Dict, FrozenSet, Mapping, Optional, Tuple

from hisim import hydronics, loadtypes as lt
from hisim.physics_constants import PhysicsConfig


@enum.unique
class ComponentKind(str, enum.Enum):
    """Plain-data enum identifying the five component kind base classes from :mod:`hisim.component`.

    Frozen onto :class:`~hisim.contracts.run_record.ComponentRunRecord` so post-processing (especially
    :class:`~hisim.postprocessing.energy_balance.ports.Exemptions`) can inspect a component's kind without
    importing the component runtime base classes.
    """

    DATA_SOURCE = "DataSourceComponent"
    L2_CONTROLLER = "L2ControllerComponent"
    L1_CONTROLLER = "L1ControllerComponent"
    PHYSICS = "PhysicsComponent"
    METER = "MeterComponent"


def load_types_agree(first: Optional[lt.LoadTypes], second: Optional[lt.LoadTypes]) -> bool:
    """Return whether two outputs can carry the same flow: either is unknown, or the port types agree.

    Matches :meth:`hisim.config.channels.PortTypeCompatibility.load_types_agree` (equal load types or the
    ``ANY`` wildcard) without importing ``hisim.config.channels`` into the post-processing layer.
    """
    return (
        first is None
        or second is None
        or first == second
        or first == lt.LoadTypes.ANY
        or second == lt.LoadTypes.ANY
    )


@dataclass(frozen=True)
class EnergyPort:
    """Role and carrier of one energy-carrying output or input; the wiring finds its peer.

    An electricity ``CONSUMPTION`` or ``LOSS`` port may also say which part of its flow drives cooling for the
    cooling-subsystem Sankey (owner decision of 2026-12-17, bead hisim-i7yq): ``cooling_only`` when the port carries
    cooling electricity alone (a cooling-only unit or a dedicated cooling-mode output), or ``cooling_share_output``
    when the port carries a shared flow and a second, unported output of the same component publishes its cooling
    share in the same unit. Neither changes the energy balance or the meter, which still read the whole flow on this
    port once.
    """

    role: lt.EnergyRole
    carrier: lt.EnergyBalanceCarrier
    #: A boundary node as the peer, instead of a component (``lt.EnvironmentNode``).
    environment: Optional[lt.EnvironmentNode] = None
    #: True when the output is published with the opposite sign of the role (heat leaving as a negative number).
    negated: bool = False
    #: True for an electricity consumption port that carries cooling electricity alone (cooling-subsystem view only).
    cooling_only: bool = False
    #: Name of an unported output on the same component carrying this port's cooling share in the same unit.
    cooling_share_output: Optional[str] = None

    #: Kilowatt hours per step of one unit of an energy output.
    ENERGY_UNITS_IN_KILOWATT_HOUR: ClassVar[Dict[lt.Units, float]] = {
        lt.Units.WATT_HOUR: 1e-3,
        lt.Units.KWH: 1.0,
        lt.Units.KWH_PER_TIMESTEP: 1.0,
        lt.Units.JOULE: 1.0 / 3.6e6,
        lt.Units.KILOJOULE: 1.0 / 3.6e3,
    }
    #: Kilowatts of one unit of a power output.
    POWER_UNITS_IN_KILOWATT: ClassVar[Dict[lt.Units, float]] = {lt.Units.WATT: 1e-3, lt.Units.KILOWATT: 1.0}
    #: Kilograms per second of one unit of a fuel's mass-flow output.
    MASS_FLOW_UNITS_IN_KG_PER_SECOND: ClassVar[Dict[lt.Units, float]] = {lt.Units.KG_PER_SEC: 1.0}
    #: The fuels a port may count as a mass flow, each with the load type under which
    #: :class:`~hisim.physics_constants.PhysicsConfig` states its lower heating value, the one source of the
    #: energy a kilogram of it carries (read-only). A fuel joins with a ``PhysicsConfig`` entry and a line here.
    MASS_FLOW_FUELS: ClassVar[Mapping[lt.EnergyBalanceCarrier, lt.LoadTypes]] = MappingProxyType(
        {
            lt.EnergyBalanceCarrier.HYDROGEN: lt.LoadTypes.GREEN_HYDROGEN,
            lt.EnergyBalanceCarrier.NATURAL_GAS: lt.LoadTypes.GAS,
            lt.EnergyBalanceCarrier.HEATING_OIL: lt.LoadTypes.OIL,
            lt.EnergyBalanceCarrier.PELLETS: lt.LoadTypes.PELLETS,
            lt.EnergyBalanceCarrier.WOOD_CHIPS: lt.LoadTypes.WOOD_CHIPS,
        }
    )
    #: Joules per kilowatt hour.
    JOULES_PER_KILOWATT_HOUR: ClassVar[float] = 3.6e6
    #: The port of heat released into the building's heated zone, ``PRODUCTION`` of ``ROOM_HEAT``.
    HEAT_RELEASED_INTO_THE_HEATED_ZONE: ClassVar["EnergyPort"]

    def __post_init__(self) -> None:
        """Refuse a port whose role or carrier is not one of the enums, or that skips a meter."""
        lt.EnergyRole(self.role)
        lt.EnergyBalanceCarrier(self.carrier)
        if self.environment in (lt.EnvironmentNode.GRID_IMPORT, lt.EnvironmentNode.GRID_EXPORT):
            raise ValueError(
                f"An energy port cannot name {self.environment.value!r} as its environment: the grid is reached only "
                "through the electricity meter's published exchange."
            )
        if (
            self.environment is not None
            and self.carrier in self.METERED_CARRIERS
            and self.role in (lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION)
        ):
            raise ValueError(
                f"A {self.role.value} port of {self.carrier.value} is metered and names no environment "
                f"({self.environment.value!r}): its peer is the meter that reads it."
            )
        if self.cooling_only or self.cooling_share_output is not None:
            if self.carrier != lt.EnergyBalanceCarrier.ELECTRICITY or self.role not in (
                lt.EnergyRole.CONSUMPTION,
                lt.EnergyRole.LOSS,
            ):
                raise ValueError(
                    "cooling_only and cooling_share_output mark the cooling share of an electricity consumption "
                    f"or loss port, not a {self.role.value} port of {self.carrier.value}."
                )
            if self.cooling_only and self.cooling_share_output is not None:
                raise ValueError("An energy port cannot be cooling_only and name a cooling_share_output at once.")
            if self.cooling_share_output is not None and not self.cooling_share_output.strip():
                raise ValueError("cooling_share_output must name an output of the same component.")

    def check_fits_an_input(self, component_name: str, field_name: str, unit: lt.Units) -> None:
        """Refuse this port on an input it cannot describe: an input port books energy exchanged with its source."""
        where = f"The energy port of the input {component_name}.{field_name} ({self.role.value}, {self.carrier.value})"
        if self.cooling_only or self.cooling_share_output is not None:
            raise ValueError(f"{where} marks cooling electricity, which belongs on an output, not on an input.")
        if self.role not in (lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION):
            raise ValueError(f"{where} is no exchange with its source: an input port is consumption or production.")
        if self.environment is not None:
            raise ValueError(
                f"{where} names the environment {self.environment.value!r}; an input port's peer is its source."
            )
        if self.is_metered and unit not in self.MASS_FLOW_UNITS_IN_KG_PER_SECOND:
            raise ValueError(
                f"{where} is metered: a metered carrier is booked on the output its meter reads, and on an input only "
                f"as a fuel's mass flow handed over by another component, not in {unit.value}."
            )

    def pairs_with(self, other: "EnergyPort") -> bool:
        """Whether this port and ``other`` book the two ends of one transfer: the same carrier, opposite exchange roles."""
        exchange = {lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION}
        return self.carrier == other.carrier and {self.role, other.role} == exchange

    @classmethod
    def validate_unit(cls, unit: lt.Units, carrier: lt.EnergyBalanceCarrier) -> None:
        """Refuse a unit a port of ``carrier`` cannot be read in: a power, an energy, or a fuel's mass flow."""
        if unit in cls.ENERGY_UNITS_IN_KILOWATT_HOUR or unit in cls.POWER_UNITS_IN_KILOWATT:
            return
        if unit in cls.MASS_FLOW_UNITS_IN_KG_PER_SECOND and carrier in cls.MASS_FLOW_FUELS:
            return
        raise ValueError(
            f"An energy port must be a power or an energy, or the mass flow (kg/s) of a fuel with a stated lower heating "
            f"value ({', '.join(fuel.value for fuel in cls.MASS_FLOW_FUELS)}); not {unit!r} for {carrier.value}."
        )

    @classmethod
    def lower_heating_value_in_joule_per_kg(cls, carrier: lt.EnergyBalanceCarrier) -> float:
        """The lower heating value of the fuel ``carrier``, in J/kg, as :class:`PhysicsConfig` states it."""
        if carrier not in cls.MASS_FLOW_FUELS:
            raise ValueError(f"{carrier.value} has no stated lower heating value: it is no fuel a port counts as a mass flow.")
        return PhysicsConfig.get_properties_for_energy_carrier(cls.MASS_FLOW_FUELS[carrier]).lower_heating_value_in_joule_per_kg

    @classmethod
    def kilowatt_hours_per_step(cls, unit: lt.Units, seconds_per_timestep: float, carrier: lt.EnergyBalanceCarrier) -> float:
        """The factor that turns one step's value of an output in ``unit``, carrying ``carrier``, into kWh."""
        cls.validate_unit(unit, carrier)
        if unit in cls.ENERGY_UNITS_IN_KILOWATT_HOUR:
            return cls.ENERGY_UNITS_IN_KILOWATT_HOUR[unit]
        if unit in cls.POWER_UNITS_IN_KILOWATT:
            return cls.POWER_UNITS_IN_KILOWATT[unit] * seconds_per_timestep / 3600.0
        return (
            cls.MASS_FLOW_UNITS_IN_KG_PER_SECOND[unit]
            * seconds_per_timestep
            * cls.lower_heating_value_in_joule_per_kg(carrier)
            / cls.JOULES_PER_KILOWATT_HOUR
        )

    #: The balance carrier of a fuel a component names by its :class:`~hisim.loadtypes.LoadTypes` (read-only).
    FUEL_CARRIERS: ClassVar[Mapping[lt.LoadTypes, lt.EnergyBalanceCarrier]] = MappingProxyType(
        {
            lt.LoadTypes.GAS: lt.EnergyBalanceCarrier.NATURAL_GAS,
            lt.LoadTypes.OIL: lt.EnergyBalanceCarrier.HEATING_OIL,
            lt.LoadTypes.PELLETS: lt.EnergyBalanceCarrier.PELLETS,
            lt.LoadTypes.WOOD_CHIPS: lt.EnergyBalanceCarrier.WOOD_CHIPS,
            lt.LoadTypes.GREEN_HYDROGEN: lt.EnergyBalanceCarrier.HYDROGEN,
            lt.LoadTypes.DIESEL: lt.EnergyBalanceCarrier.DIESEL,
            lt.LoadTypes.DISTRICTHEATING: lt.EnergyBalanceCarrier.DISTRICT_HEAT,
            lt.LoadTypes.ELECTRICITY: lt.EnergyBalanceCarrier.ELECTRICITY,
        }
    )

    @classmethod
    def carrier_of_fuel(cls, load_type: lt.LoadTypes) -> lt.EnergyBalanceCarrier:
        """The balance carrier of the fuel ``load_type`` names."""
        if load_type not in cls.FUEL_CARRIERS:
            raise ValueError(f"{load_type!r} is not a fuel with an energy-balance carrier.")
        return cls.FUEL_CARRIERS[load_type]

    #: The carriers bought at the system boundary: a ``CONSUMPTION`` port of one takes it from the carrier's supply node.
    SUPPLIED_CARRIERS: ClassVar[FrozenSet[lt.EnergyBalanceCarrier]] = frozenset(
        {
            lt.EnergyBalanceCarrier.NATURAL_GAS,
            lt.EnergyBalanceCarrier.HEATING_OIL,
            lt.EnergyBalanceCarrier.PELLETS,
            lt.EnergyBalanceCarrier.WOOD_CHIPS,
            lt.EnergyBalanceCarrier.HYDROGEN,
            lt.EnergyBalanceCarrier.DIESEL,
            lt.EnergyBalanceCarrier.DISTRICT_HEAT,
        }
    )

    #: The carriers whose flows a meter counts at the system boundary: electricity and every bought carrier.
    METERED_CARRIERS: ClassVar[FrozenSet[lt.EnergyBalanceCarrier]] = SUPPLIED_CARRIERS | {
        lt.EnergyBalanceCarrier.ELECTRICITY
    }

    #: The boundary node of an ambient-heat port by its role.
    AMBIENT_HEAT_NODES: ClassVar[Mapping[lt.EnergyRole, lt.EnvironmentNode]] = MappingProxyType(
        {
            lt.EnergyRole.CONSUMPTION: lt.EnvironmentNode.AMBIENT_HEAT_SOURCE,
            lt.EnergyRole.PRODUCTION: lt.EnvironmentNode.AMBIENT_HEAT_SINK,
        }
    )

    @staticmethod
    def supply_node_name(carrier: lt.EnergyBalanceCarrier) -> str:
        """The name of the boundary node a bought carrier comes from."""
        return f"{carrier.value.replace('_', ' ')} supply"

    def default_boundary(self) -> Optional[str]:
        """The boundary node this port goes to when the wiring names no peer for it, or None when it has none."""
        if self.environment is not None:
            return self.environment.value
        if self.role == lt.EnergyRole.LOSS:
            unconverted_sunlight = self.carrier == lt.EnergyBalanceCarrier.SOLAR
            sink = lt.EnvironmentNode.UNCONVERTED_SUNLIGHT if unconverted_sunlight else lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS
            return sink.value
        if self.role == lt.EnergyRole.CONSUMPTION and self.carrier in self.SUPPLIED_CARRIERS:
            return self.supply_node_name(self.carrier)
        if self.role == lt.EnergyRole.CONSUMPTION and self.carrier == lt.EnergyBalanceCarrier.VEHICLE_DIESEL:
            return self.supply_node_name(lt.EnergyBalanceCarrier.DIESEL)
        if self.carrier == lt.EnergyBalanceCarrier.AMBIENT_HEAT and self.role in self.AMBIENT_HEAT_NODES:
            return self.AMBIENT_HEAT_NODES[self.role].value
        if self.carrier == lt.EnergyBalanceCarrier.SOLAR and self.role == lt.EnergyRole.CONSUMPTION:
            return lt.EnvironmentNode.SOLAR.value
        return None

    @property
    def is_metered(self) -> bool:
        """Whether a meter is to count this port's flow: a ``CONSUMPTION`` or ``PRODUCTION`` port of electricity or a bought carrier."""
        return self.carrier in self.METERED_CARRIERS and self.role in (lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION)

    def as_dict(self) -> Dict[str, object]:
        """The port as the balance report lists it."""
        return {
            "role": self.role.value,
            "carrier": self.carrier.value,
            "environment": None if self.environment is None else self.environment.value,
            "negated": self.negated,
        }


EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE = EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ROOM_HEAT)


@dataclass(frozen=True)
class MeteredExchange:
    """What a meter publishes as the exchange of one carrier at the system boundary (complete Sankey spec, §4.4)."""

    carrier: lt.EnergyBalanceCarrier
    import_output: str
    export_output: Optional[str] = None

    def __post_init__(self) -> None:
        """Refuse an exchange of a carrier no meter counts, or whose import and export are the same output."""
        if lt.EnergyBalanceCarrier(self.carrier) not in EnergyPort.METERED_CARRIERS:
            raise ValueError(
                f"A metered exchange counts electricity or a bought carrier, not {self.carrier.value}: no meter "
                "stands at the system boundary of it."
            )
        if self.export_output is not None and self.export_output == self.import_output:
            raise ValueError(
                f"A metered exchange names two outputs, one per direction; got {self.import_output!r} for both."
            )

    def import_node(self) -> str:
        """The boundary node the import comes from: "grid import" for electricity, else the carrier's supply node."""
        if self.carrier == lt.EnergyBalanceCarrier.ELECTRICITY:
            return lt.EnvironmentNode.GRID_IMPORT.value
        return EnergyPort.supply_node_name(self.carrier)

    def export_node(self) -> str:
        """The boundary node the export goes to: "grid export" for electricity, else "<carrier> export"."""
        if self.carrier == lt.EnergyBalanceCarrier.ELECTRICITY:
            return lt.EnvironmentNode.GRID_EXPORT.value
        return f"{self.carrier.value.replace('_', ' ')} export"


@enum.unique
class LoopQuantity(str, enum.Enum):
    """Which of a loop member's four quantities a channel is: what the fluid does at it."""

    FLOW_IN = "flow_in"
    FLOW_OUT = "flow_out"
    TEMPERATURE_IN = "temperature_in"
    TEMPERATURE_OUT = "temperature_out"

    @property
    def is_input(self) -> bool:
        """Whether a channel of this quantity is an input: the fluid arriving, its flow or its temperature."""
        return self in (LoopQuantity.FLOW_IN, LoopQuantity.TEMPERATURE_IN)

    @property
    def unit(self) -> lt.Units:
        """The unit of a channel of this quantity: kg/s for a flow, °C for a temperature."""
        if self in (LoopQuantity.FLOW_IN, LoopQuantity.FLOW_OUT):
            return lt.Units.KG_PER_SEC
        return lt.Units.CELSIUS


@enum.unique
class LoopFluid(str, enum.Enum):
    """The fluid a loop carries, which gives the specific heat its heat is derived with."""

    WATER = "water"
    BRINE = "brine"

    @property
    def specific_heat_j_per_kg_k(self) -> float:
        """The fluid's specific heat capacity, in J/(kg K), from :mod:`hisim.hydronics`, where its source is stated."""
        if self is LoopFluid.BRINE:
            return hydronics.Brine.SPECIFIC_HEAT_J_PER_KG_K
        return hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K


class FluidLoopError(ValueError):
    """A fluid-loop declaration that cannot describe a loop, refused when the component declares it."""


@dataclass(frozen=True)
class FluidLoop:
    """One fluid loop as one of its members names it: its name, its heat, its fluid and what this member is to it."""

    name: str
    _: dataclasses.KW_ONLY
    carrier: lt.EnergyBalanceCarrier
    fluid: LoopFluid
    supplies: bool
    may_cool: bool
    pumps: bool
    design_supply_temperature_in_celsius: Optional[float] = field(default=None, compare=False)
    design_limit_source: Optional[str] = field(default=None, compare=False)

    #: The heat a loop can carry while it heats: space heating, hot water, or the environment's heat on a collector loop.
    LOOP_CARRIERS: ClassVar[Tuple[lt.EnergyBalanceCarrier, ...]] = (
        lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT,
        lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT,
        lt.EnergyBalanceCarrier.AMBIENT_HEAT,
    )

    def __post_init__(self) -> None:
        """Refuse an empty name, a carrier that is no loop's heat, a fluid that is no :class:`LoopFluid` and a non-bool flag."""
        if not isinstance(self.name, str) or not self.name.strip():
            raise FluidLoopError(f"A fluid loop's name is a non-empty text, got {self.name!r}.")
        if not isinstance(self.carrier, lt.EnergyBalanceCarrier) or self.carrier not in self.LOOP_CARRIERS:
            raise FluidLoopError(
                f"The fluid loop {self.name!r} carries space-heating, hot-water or ambient heat "
                f"({', '.join(carrier.name for carrier in self.LOOP_CARRIERS)}), got {self.carrier!r}."
            )
        if not isinstance(self.fluid, LoopFluid):
            raise FluidLoopError(f"The fluid loop {self.name!r} names its fluid by LoopFluid, got {self.fluid!r}.")
        for flag, value in (("supplies", self.supplies), ("may_cool", self.may_cool), ("pumps", self.pumps)):
            if not isinstance(value, bool):
                raise FluidLoopError(f"The fluid loop {self.name!r} states {flag} as True or False, got {value!r}.")
        if (self.design_supply_temperature_in_celsius is None) != (self.design_limit_source is None):
            raise FluidLoopError(
                f"The fluid loop {self.name!r} names its design supply limit and its source together, got "
                f"{self.design_supply_temperature_in_celsius!r} and {self.design_limit_source!r}."
            )
        if self.supplies and self.design_supply_temperature_in_celsius is not None:
            raise FluidLoopError(
                f"The fluid loop {self.name!r} supplies its loop (supplies=True) and declares a design supply limit of "
                f"{self.design_supply_temperature_in_celsius!r} °C: the limit belongs to the receiving end's emitters."
            )

    @property
    def flow_in(self) -> "FluidLoopChannel":
        """The tag of the input that reads the mass flow arriving, in kg/s."""
        return FluidLoopChannel(self, LoopQuantity.FLOW_IN)

    @property
    def flow_out(self) -> "FluidLoopChannel":
        """The tag of the output that publishes the mass flow leaving, in kg/s."""
        return FluidLoopChannel(self, LoopQuantity.FLOW_OUT)

    @property
    def temperature_in(self) -> "FluidLoopChannel":
        """The tag of the input that reads the temperature of the fluid arriving, in °C."""
        return FluidLoopChannel(self, LoopQuantity.TEMPERATURE_IN)

    @property
    def temperature_out(self) -> "FluidLoopChannel":
        """The tag of the output that publishes the temperature of the fluid leaving, in °C."""
        return FluidLoopChannel(self, LoopQuantity.TEMPERATURE_OUT)


@dataclass(frozen=True)
class FluidLoopChannel:
    """The loop tag of one channel: which fluid loop of its component, and which of the four quantities."""

    loop: FluidLoop
    quantity: LoopQuantity

    def check_fits(
        self,
        component_name: str,
        field_name: str,
        unit: lt.Units,
        *,
        is_input: bool,
        energy_port: Optional[EnergyPort] = None,
    ) -> None:
        """Refuse this tag on a channel it cannot describe (§3.1 of ``roadmap/fluid_loops_spec.md``)."""
        where = f"{component_name}.{field_name} (loop {self.loop.name!r}, {self.quantity.value})"
        if unit != self.quantity.unit:
            raise FluidLoopError(f"{where} is in {unit.value}; a {self.quantity.value} is in {self.quantity.unit.value}.")
        if is_input != self.quantity.is_input:
            channel_kind = "an input" if is_input else "an output"
            quantity_kind = "an input" if self.quantity.is_input else "an output"
            raise FluidLoopError(f"{where} is {channel_kind}; a {self.quantity.value} is {quantity_kind}.")
        if energy_port is not None:
            raise FluidLoopError(f"{where} also declares an energy port; a channel is a leg of a loop or a power, not both.")


@dataclass(frozen=True)
class LoopChannelRef:
    """Plain reference to a named channel participating in a frozen fluid-loop port set."""

    field_name: str


@dataclass(frozen=True)
class FluidLoopPortSetRecord:
    """Frozen plain-data view of one component's port set on a fluid loop.

    Mirrors :class:`hisim.component.FluidLoopPortSet` using plain channel-name references
    (:class:`LoopChannelRef`) so post-processing reads fluid-loop declarations without importing
    :mod:`hisim.component`.
    """

    component_name: str
    loop: FluidLoop
    channels: Mapping[LoopQuantity, LoopChannelRef]

    def __post_init__(self) -> None:
        """Freeze the channel mapping into a read-only proxy."""
        object.__setattr__(self, "channels", MappingProxyType(dict(self.channels)))

    @property
    def pumped_flow_quantity(self) -> LoopQuantity:
        """The channel through which the member sees the flow the pump owner moves."""
        return LoopQuantity.FLOW_OUT if self.loop.pumps else LoopQuantity.FLOW_IN

    @property
    def label(self) -> str:
        """The set as messages name it, ``component.loop``."""
        return f"{self.component_name}.{self.loop.name}"


@dataclass(frozen=True)
class StatisticTag:
    """Metadata tagging an output for ``balance_report.json`` device and storage statistics (schema 7, §5.2)."""

    role: lt.StatisticRole
    rated_in_watt: Optional[float] = None
    capacity_in_kilowatt_hour: Optional[float] = None
    module_area_in_square_metre: Optional[float] = None

    #: Units accepted for each statistic role (read-only).
    ALLOWED_UNITS: ClassVar[Mapping[lt.StatisticRole, FrozenSet[lt.Units]]] = MappingProxyType(
        {
            lt.StatisticRole.THERMAL_OUTPUT_POWER: frozenset({lt.Units.WATT}),
            lt.StatisticRole.ELECTRIC_OUTPUT_POWER: frozenset({lt.Units.WATT}),
            lt.StatisticRole.START_COUNTER: frozenset({lt.Units.ANY}),
            lt.StatisticRole.STORAGE_TEMPERATURE: frozenset({lt.Units.CELSIUS}),
            lt.StatisticRole.STATE_OF_CHARGE: frozenset({lt.Units.ANY, lt.Units.FRACTION}),
            lt.StatisticRole.INDOOR_AIR_TEMPERATURE: frozenset({lt.Units.CELSIUS}),
            lt.StatisticRole.OUTDOOR_AIR_TEMPERATURE: frozenset({lt.Units.CELSIUS}),
            lt.StatisticRole.OCCUPANTS: frozenset({lt.Units.ANY}),
        }
    )

    def __post_init__(self) -> None:
        """Refuse an unknown role, missing required rating/capacity, or non-positive/non-finite metadata."""
        if not isinstance(self.role, lt.StatisticRole):
            raise ValueError(f"StatisticTag.role must be a StatisticRole, got {self.role!r}.")
        needs_rating = self.role in (lt.StatisticRole.THERMAL_OUTPUT_POWER, lt.StatisticRole.ELECTRIC_OUTPUT_POWER)
        if needs_rating and self.rated_in_watt is None:
            raise ValueError(f"StatisticTag({self.role.value}) requires rated_in_watt.")
        if not needs_rating and self.rated_in_watt is not None:
            raise ValueError(f"StatisticTag({self.role.value}) does not accept rated_in_watt.")
        if self.rated_in_watt is not None and not (math.isfinite(self.rated_in_watt) and self.rated_in_watt > 0.0):
            raise ValueError(f"StatisticTag.rated_in_watt must be finite and > 0, got {self.rated_in_watt!r}.")

        needs_capacity = self.role is lt.StatisticRole.STATE_OF_CHARGE
        if needs_capacity and self.capacity_in_kilowatt_hour is None:
            raise ValueError(f"StatisticTag({self.role.value}) requires capacity_in_kilowatt_hour.")
        if not needs_capacity and self.capacity_in_kilowatt_hour is not None:
            raise ValueError(f"StatisticTag({self.role.value}) does not accept capacity_in_kilowatt_hour.")
        if self.capacity_in_kilowatt_hour is not None and not (
            math.isfinite(self.capacity_in_kilowatt_hour) and self.capacity_in_kilowatt_hour > 0.0
        ):
            raise ValueError(
                f"StatisticTag.capacity_in_kilowatt_hour must be finite and > 0, got {self.capacity_in_kilowatt_hour!r}."
            )

        if self.module_area_in_square_metre is not None:
            if self.role is not lt.StatisticRole.ELECTRIC_OUTPUT_POWER:
                raise ValueError(f"StatisticTag({self.role.value}) does not accept module_area_in_square_metre.")
            if not (math.isfinite(self.module_area_in_square_metre) and self.module_area_in_square_metre > 0.0):
                raise ValueError(
                    "StatisticTag.module_area_in_square_metre must be finite and > 0, got "
                    f"{self.module_area_in_square_metre!r}."
                )

    def check_fits(self, component_name: str, field_name: str, unit: lt.Units) -> None:
        """Refuse this tag on an output whose unit does not match its role."""
        allowed = self.ALLOWED_UNITS[self.role]
        if unit not in allowed:
            expected = ", ".join(sorted(u.value for u in allowed))
            raise ValueError(
                f"StatisticTag({self.role.value}) on {component_name}.{field_name} does not fit unit "
                f"{unit.value!r}; expected {expected}."
            )

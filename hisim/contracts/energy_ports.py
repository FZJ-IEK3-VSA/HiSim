"""What a channel of a component is in that component's energy balance: energy ports, fluid loops, metered exchanges and statistics.

These plain value types are declared by the components and read by the energy balance and the post-processing through
the frozen run record (:mod:`hisim.contracts.run_record`), without importing the component runtime.

A channel that carries energy states it with an :class:`EnergyPort`, passed to
:meth:`hisim.component.Component.add_output` or :meth:`hisim.component.Component.add_input` as ``energy_port=``: its
role in the balance (:class:`~hisim.loadtypes.EnergyRole`) and its carrier
(:class:`~hisim.loadtypes.EnergyBalanceCarrier`). The balance check and the Sankeys in
:mod:`hisim.postprocessing.energy_balance` read nothing else. The check runs in every simulation and fails
the run on a balance that does not close; a component whose channels declare no port and
which states no reason for it is *undeclared*, which fails every run but a demo's.

A port names no other component; the other side is found from the wiring (complete Sankey spec, §4.3, and §3.7 of
``roadmap/fluid_loops_spec.md``, decision D9):

* ``environment`` names a boundary node; the port then names no component.
* An *input port* books the energy that arrives on its input: its series is the column of the output connected to
  the input, and its peer is that output's component. For example, a building that reads a distribution system's
  heat through an input carrying ``EnergyPort(CONSUMPTION, SPACE_HEATING_HEAT)`` books that heat from the
  distribution system. An input port is a ``CONSUMPTION`` or ``PRODUCTION`` port of a carrier no meter counts, or of
  a fuel the input reads as a mass flow from the component that hands it over (:meth:`EnergyPort.check_fits_an_input`);
  an optional input port that is not connected moves nothing and is left out.
* An *output port* that is read through an input carrying a port it pairs with (:meth:`EnergyPort.pairs_with`: the
  same carrier, the other of ``CONSUMPTION`` and ``PRODUCTION``) has that reader as its peer. Otherwise a
  ``PRODUCTION`` port's peer is the component that reads its output (the building reads the heat a distribution
  system delivers).
* A controller is never a peer: it decides, it moves no energy (owner decision D1). Such a component is *exempt*
  (:attr:`hisim.component.Component.ENERGY_PORTS_EXEMPT_BECAUSE`) and the wiring skips it.
* A meter is a node (owner decision Q-J, 2026-10-20): a component that declares what it meters
  (:meth:`hisim.component.Component.metered_exchanges`) stands between the boundary and the devices whose flows it
  reads. A *metered* port (:attr:`EnergyPort.is_metered`: the ``CONSUMPTION`` or ``PRODUCTION`` port of electricity
  or of a bought carrier, but not of a car's diesel, which is bought past the meters,
  :attr:`EnergyPort.BOUGHT_PAST_THE_METERS`) is an output port; it watches its own output, whatever its role, and its
  peer is the component that reads it: a meter of its carrier, or a component that moves energy. The wiring is traced
  through exempt components to the first meter, so a heat pump whose electricity the energy manager reads and passes on
  summed to the electricity meter links to that meter. There is no derived junction: what the meter publishes is
  checked against what it reads, never assumed.
* A port that finds no peer takes its carrier's boundary default (:meth:`EnergyPort.default_boundary`): a bought
  carrier's ``CONSUMPTION`` port that carrier's supply node ("natural gas supply"; a car's vehicle diesel, which no
  meter counts, "diesel supply"), ambient heat and the sun their
  nodes, a ``LOSS`` port of sunlight ``UNCONVERTED_SUNLIGHT`` and every other ``LOSS`` port ``HEAT_LOSS_TO_OUTDOORS``
  (owner decision D-e of ``roadmap/device_location_spec.md``). Electricity and heat have no default; such a port is *unlinked*. A
  metered port whose peer is no meter and no component is *unmetered*, which the balance reports.

A transfer between two components that both declare ports is booked by both: the sender's ``PRODUCTION`` port whose
peer is the receiver, and the receiver's ``CONSUMPTION`` port of the same carrier whose peer is the sender. The check
compares the two totals and fails the run when they disagree beyond its tolerance, and when only one side books
the transfer (owner, 2026-10-02: always fail hard). A one-sided booking is allowed only toward a component that
declares no ports at all, a meter, a boundary node or nobody. A transfer on one wire, the sender's output port read
through the receiver's input port, resolves to one column at both ends and so agrees by construction; the check
still proves each side's own balance.

A power output (W, kW) is converted to energy with the timestep, an energy output (Wh, kWh, kWh per timestep, J,
kJ) is taken per step as it is; any other unit is refused when the output is declared
(:meth:`EnergyPort.validate_unit`), except a fuel's mass flow.

Ports on mass-flow channels
---------------------------

A fuel that one component hands to another travels as a mass flow in kg/s: an electrolyzer publishes the hydrogen it
produces, a tank reads it. Its energy port sits on that channel (owner decision of 2026-10-28 on bead
hisim-hydrogen-transfer-links-m4tx): the balance converts the kilograms with the carrier's lower heating value, which
:class:`hisim.physics_constants.PhysicsConfig` states once per fuel (:meth:`EnergyPort.lower_heating_value_in_joule_per_kg`).
The input that reads the flow carries the paired port, so the transfer links and is checked through the wire that
carries the fuel, as electricity or heat is. A metered carrier is otherwise booked on the output a meter reads; a fuel
handed over between two components passes no meter, so its input port is allowed on a mass flow and nowhere else. The
fuels with a stated heating value are :attr:`EnergyPort.MASS_FLOW_FUELS`: hydrogen, natural gas, heating oil, pellets
and wood chips. Another fuel joins with an entry in ``PhysicsConfig`` that gives its heating value per kilogram and names
its source, and a line in that mapping; diesel has a value per litre only, so a car's diesel is booked on an output in W.
For example, ``EnergyPort(PRODUCTION, HYDROGEN)`` on an output of 1e-3 kg/s counts 119.96 kW
of hydrogen, 29.99 kWh in a step of 900 s.

Fluid loops
-----------

A water loop carries no energy output: each of its members reads the fluid arriving and publishes the fluid
leaving, each as a mass flow and a temperature, and the loop's heat is derived from them, ``m c (T_out - T_in) dt``.
A component says which of its channels belong to a loop with a tag on the channel itself, passed to ``add_input`` or
``add_output`` as ``fluid_loop=`` (:class:`FluidLoopChannel`): which of the component's loops (:class:`FluidLoop`)
and which quantity (:class:`LoopQuantity`). The component's tagged channels, grouped by loop, are its *port sets*
(:meth:`hisim.component.Component.port_sets`): the four channels of the fluid and, where the component tags one, the
output with the heat it books on the loop. Nothing else declares a loop (D8 of ``roadmap/fluid_loops_spec.md``).
Each :class:`FluidLoop` states the facts the wiring cannot tell: the heat the loop carries while it heats
(``carrier``), its fluid (``fluid``, which gives ``c``), whether this member supplies the loop (``supplies``, its
generator end), whether it pumps it (``pumps``) and whether it lets the loop cool (``may_cool``). The member that
pumps publishes the flow it moves; every other member passes the flow it reads on unchanged, so
the flow that returns to the pump owner is the flow it sent. For example, a buffer reads its generator's flow and
supply, publishes the return and passes the flow back::

    self.generator_loop = FluidLoop(
        "generator", carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT, fluid=LoopFluid.WATER,
        supplies=False, may_cool=True, pumps=False,
    )
    self.add_input(..., lt.Units.KG_PER_SEC, True, fluid_loop=self.generator_loop.flow_in)
    self.add_output(..., lt.Units.KG_PER_SEC, ..., fluid_loop=self.generator_loop.flow_out)

The build walks the wiring from port set to port set and finds every loop (:mod:`hisim.fluid_loops`): each loop
closes, each port set is wired whole or not at all, its members agree on carrier and fluid, and exactly one member
pumps it; the loop's id is its pump owner's ``component.loop``.

The balance check (:mod:`hisim.postprocessing.energy_balance.ports`) follows each tagged input to the output
connected to it, so both members of a loop resolve to the same flow and the same two temperatures, derives the
loop's heat once from them and books it by the supplier's sign (§3.4 of the spec): in a step in which the supplier
heats the water, the loop's ``carrier`` goes from the supplier to the other member; in a step in which it cools the
water, ``COOLING`` goes from the other member to the supplier. The rules it applies:

* A loop names no peer. The two members come from the wiring: the component that reads a member's mass-flow output
  is its other member, and the owner of the flow a member reads is its other member. A flow nobody reads (a boiler
  whose distribution system pumps a flow of its own) has as its other member the component that publishes or reads
  the loop's temperatures.
* **One reader.** A mass-flow output read by more than one component that tags a loop on it fails the run: one flow
  cannot deliver its heat twice, and a split is a valve component with one loop per branch.
* **Every member or none.** A loop whose one member tags it while the other member, a component that declares
  ports, does not tag the same loop fails the run. A loop whose other member declares no ports at all is drawn to
  that member as undeclared, as for an :class:`EnergyPort`.
* **Exactly one supplier.** Of the two members of a loop exactly one states ``supplies=True``.
* **An idle member.** A member whose mass flow it reads through an input that is not connected moves no water in
  this run and is left out, as a storage's second generator loop without a second generator is. A member that
  pumps water into a loop whose other quantities it cannot read fails the run.

The rules that need no value of the run fail it right after the build, before it simulates (the energy-port rules
of ``hisim/setup_rules/energy_ports.py``, ``EP-01`` to ``EP-03``), together with the two rules of the
:class:`EnergyPort` wiring (``EP-04`` and ``EP-05``): rule (a) of the owner's decision of 2026-10-02, a ``PRODUCTION``
port that is not metered and is read by more than one component that declares ports is refused unless exactly one
reader tags the reading input with a port it pairs with; and an input port must pair with the port of the output it
reads, if that output declares one. In addition, the domain rule ``EP-06`` (which a demo and a plant waive) requires
that an output releasing heat into the heated zone (:attr:`EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE`) has a
component that reads it, since that heat has no boundary node to go to (owner decision D-h of
``roadmap/device_location_spec.md``).

:class:`EnergyPort` stays for everything a loop does not carry: fuel, electricity, ambient heat and solar, and heat
that leaves a component other than on a loop (a tank's tap, a distribution system's heat to the building).
"""

from __future__ import annotations

import dataclasses
import enum
import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Callable, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Protocol, Sequence, Tuple, Union

from hisim import hydronics, loadtypes as lt
from hisim.contracts.carriers import EnergyCarrier, PricedCarriers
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
        """Refuse a port whose role or carrier is not one of the enums, or that skips a meter.

        A ``CONSUMPTION`` or ``PRODUCTION`` port of electricity or a bought carrier names no ``environment``: its peer
        is the meter that reads it, and a boundary node named on it would take its flow past every meter (owner
        decision Q-J). One of a carrier bought past the meters comes from its supply node and from no other. The grid
        nodes are no port's environment at all: "grid import" and "grid export" are where a meter's published exchange
        comes from and goes to (:meth:`MeteredExchange.import_node`).

        Raises:
            ValueError: For any of the above, naming the port's role, carrier and environment.
        """
        lt.EnergyRole(self.role)
        lt.EnergyBalanceCarrier(self.carrier)
        if self.environment in (lt.EnvironmentNode.GRID_IMPORT, lt.EnvironmentNode.GRID_EXPORT):
            raise ValueError(
                f"An energy port cannot name {self.environment.value!r} as its environment: the grid is reached only "
                "through the electricity meter's published exchange."
            )
        if (
            self.environment is not None
            and self.carrier in self.SUPPLIED_CARRIERS | self.METERED_CARRIERS
            and self.role in (lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION)
        ):
            raise ValueError(
                f"A {self.role.value} port of {self.carrier.value} names no environment ({self.environment.value!r}): "
                "its peer is the meter that reads it, or its supply node when no meter counts the carrier."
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
        """Refuse this port on an input it cannot describe: an input port books energy exchanged with its source.

        An input's other side is the component whose output it reads, so the port is a ``CONSUMPTION`` (energy
        arriving from the source) or a ``PRODUCTION`` (energy given to the source, as cooling leaves a building) and
        names no ``environment``. A metered carrier is booked on the output a meter reads (owner decision Q-J), so
        its port fits an input only where the input reads a fuel's mass flow from the component that hands it over,
        which passes no meter (owner decision of 2026-10-28 on hisim-m4tx). For example,
        ``EnergyPort(CONSUMPTION, SPACE_HEATING_HEAT)`` fits an input in W and ``EnergyPort(CONSUMPTION, HYDROGEN)``
        an input in kg/s, while ``EnergyPort(LOSS, SPACE_HEATING_HEAT)``, ``EnergyPort(CONSUMPTION, ELECTRICITY)``
        and ``EnergyPort(CONSUMPTION, HYDROGEN)`` on an input in W do not.

        Args:
            component_name: The input's component, for the message.
            field_name: The input's name, for the message.
            unit: The input's unit.

        Raises:
            ValueError: If the role is ``LOSS`` or ``STORED_CHANGE``, the port names an environment, or it is metered
                and the input is no mass flow.
        """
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
        """Whether this port and ``other`` book the two ends of one transfer: the same carrier, opposite exchange roles.

        For example, a distribution system's ``EnergyPort(PRODUCTION, SPACE_HEATING_HEAT)`` pairs with a building's
        ``EnergyPort(CONSUMPTION, SPACE_HEATING_HEAT)``, and its ``EnergyPort(CONSUMPTION, COOLING)`` with the
        building's ``EnergyPort(PRODUCTION, COOLING)``; two ``PRODUCTION`` ports, a ``LOSS`` port or two carriers never
        pair.
        """
        exchange = {lt.EnergyRole.CONSUMPTION, lt.EnergyRole.PRODUCTION}
        return self.carrier == other.carrier and {self.role, other.role} == exchange

    def releases_into_the_heated_zone(self) -> bool:
        """Whether an output with this port releases heat into the heated zone: ``PRODUCTION`` of ``ROOM_HEAT``, no environment.

        Example: the occupancy's ``EnergyPort(PRODUCTION, ROOM_HEAT)`` does; the same port naming the environment
        ``HEAT_LOSS_TO_OUTDOORS`` does not, nor does the building's ``EnergyPort(LOSS, ROOM_HEAT)``.
        """
        return self.role == lt.EnergyRole.PRODUCTION and self.carrier == lt.EnergyBalanceCarrier.ROOM_HEAT and self.environment is None

    @classmethod
    def validate_unit(cls, unit: lt.Units, carrier: lt.EnergyBalanceCarrier) -> None:
        """Refuse a unit a port of ``carrier`` cannot be read in: a power, an energy, or a fuel's mass flow.

        A mass flow (kg/s) carries energy only by the fuel's lower heating value, so it is accepted for a carrier of
        :attr:`MASS_FLOW_FUELS` alone. For example, kg/s is accepted for ``HYDROGEN`` and refused for ``ELECTRICITY``,
        and °C is refused for every carrier.

        Args:
            unit: The channel's unit.
            carrier: The port's carrier.

        Raises:
            ValueError: If ``unit`` is neither a power nor an energy nor, for a fuel with a stated lower heating value,
                a mass flow.
        """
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
        """The factor that turns one step's value of an output in ``unit``, carrying ``carrier``, into kWh.

        A power is multiplied by the step, an energy taken as it is, and a fuel's mass flow multiplied by the step and
        the fuel's lower heating value (:meth:`lower_heating_value_in_joule_per_kg`). For example, 1 kg/s of hydrogen
        over 900 s is 29,989 kWh.

        Args:
            unit: The output's unit.
            seconds_per_timestep: The step's length, in s.
            carrier: The carrier the output carries.

        Raises:
            ValueError: If ``unit`` is no unit a port of ``carrier`` can be read in (:meth:`validate_unit`).
        """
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

    #: The carriers whose flows a meter counts at the system boundary: electricity and every bought carrier but those of
    #: :attr:`BOUGHT_PAST_THE_METERS`. They are the carriers a meter's reading can be billed as.
    METERED_CARRIERS: ClassVar[FrozenSet[lt.EnergyBalanceCarrier]] = frozenset(PricedCarriers.BY_BALANCE_CARRIER)

    #: The bought carriers that never pass a meter of the house, each with the carrier whose supply node it comes from
    #: (read-only): a car's diesel comes from a filling station, drawn as "diesel supply" like any other diesel.
    BOUGHT_PAST_THE_METERS: ClassVar[Mapping[lt.EnergyBalanceCarrier, lt.EnergyBalanceCarrier]] = MappingProxyType(
        {lt.EnergyBalanceCarrier.VEHICLE_DIESEL: lt.EnergyBalanceCarrier.DIESEL}
    )

    #: The carriers bought at the system boundary: a ``CONSUMPTION`` port of one takes it from the carrier's supply node.
    SUPPLIED_CARRIERS: ClassVar[FrozenSet[lt.EnergyBalanceCarrier]] = METERED_CARRIERS.union(
        BOUGHT_PAST_THE_METERS
    ) - {lt.EnergyBalanceCarrier.ELECTRICITY}

    #: The boundary node of an ambient-heat port by its role.
    AMBIENT_HEAT_NODES: ClassVar[Mapping[lt.EnergyRole, lt.EnvironmentNode]] = MappingProxyType(
        {
            lt.EnergyRole.CONSUMPTION: lt.EnvironmentNode.AMBIENT_HEAT_SOURCE,
            lt.EnergyRole.PRODUCTION: lt.EnvironmentNode.AMBIENT_HEAT_SINK,
        }
    )

    @staticmethod
    def supply_node_name(carrier: lt.EnergyBalanceCarrier) -> str:
        """The name of the boundary node a bought carrier comes from.

        For example, ``NATURAL_GAS`` comes from "natural gas supply" and ``DISTRICT_HEAT`` from "district heat
        supply". The names are derived from the carrier, so a new fuel needs no new boundary node. A carrier bought past
        the meters shares the node of its fuel (:attr:`BOUGHT_PAST_THE_METERS`): ``VEHICLE_DIESEL`` comes from "diesel supply".

        Args:
            carrier: The bought carrier.

        Returns:
            The value of the carrier, or of the fuel it is, with spaces for underscores, followed by "supply".
        """
        fuel = EnergyPort.BOUGHT_PAST_THE_METERS.get(carrier, carrier)
        return f"{fuel.value.replace('_', ' ')} supply"

    def default_boundary(self) -> Optional[str]:
        """The boundary node this port goes to when the wiring names no peer for it, or None when it has none.

        The table of the complete Sankey spec, §4.3: a ``LOSS`` port, a bought carrier's ``CONSUMPTION`` port, an
        ambient-heat ``CONSUMPTION`` or ``PRODUCTION`` port and a solar ``CONSUMPTION`` port have one; an electricity
        port and a heat port have none, and such a port with no peer is unlinked. For example, a boiler's natural-gas
        ``CONSUMPTION`` port that no meter reads goes to "natural gas supply", a car's vehicle-diesel ``CONSUMPTION``
        port to "diesel supply", a heat pump's ambient-heat ``CONSUMPTION`` port to "ambient heat source", an air
        conditioner's ambient-heat ``PRODUCTION`` port (the heat it rejects while cooling) to "ambient heat sink", a
        collector's solar ``CONSUMPTION`` port to "sun", the solar ``LOSS`` port of a PV system or a collector (the
        sunlight it does not convert) to "unconverted sunlight" and every other ``LOSS`` port, a building's
        ventilation loss or a boiler's flue loss, to "heat loss to outdoors". The source and the sink of ambient heat
        are two nodes (owner decision Q-M of the complete Sankey spec), so the Sankey draws the one left and the other
        right. The two sinks of a loss are chosen by its carrier alone, with no list of devices: a loss of sunlight is
        light that was never converted, every other loss ends as heat outside the house (owner decision D-e of
        ``roadmap/device_location_spec.md``). A port that names its ``environment`` goes there.

        Returns:
            The boundary node's name, or None for a port whose carrier has no boundary default for its role.
        """
        if self.environment is not None:
            return self.environment.value
        if self.role == lt.EnergyRole.LOSS:
            unconverted_sunlight = self.carrier == lt.EnergyBalanceCarrier.SOLAR
            sink = lt.EnvironmentNode.UNCONVERTED_SUNLIGHT if unconverted_sunlight else lt.EnvironmentNode.HEAT_LOSS_TO_OUTDOORS
            return sink.value
        if self.role == lt.EnergyRole.CONSUMPTION and self.carrier in self.SUPPLIED_CARRIERS:
            return self.supply_node_name(self.carrier)
        if self.carrier == lt.EnergyBalanceCarrier.AMBIENT_HEAT and self.role in self.AMBIENT_HEAT_NODES:
            return self.AMBIENT_HEAT_NODES[self.role].value
        if self.carrier == lt.EnergyBalanceCarrier.SOLAR and self.role == lt.EnergyRole.CONSUMPTION:
            return lt.EnvironmentNode.SOLAR.value
        return None

    @property
    def is_metered(self) -> bool:
        """Whether a meter is to count this port's flow: a ``CONSUMPTION`` or ``PRODUCTION`` port of :attr:`METERED_CARRIERS`.

        For example, a heat pump's electricity ``CONSUMPTION`` port and a boiler's natural-gas ``CONSUMPTION`` port are
        metered; a battery's electricity ``LOSS`` port and a car's vehicle-diesel ``CONSUMPTION`` port, which is bought
        past the meters, are not. A metered port names no ``environment`` (:meth:`__post_init__`).
        """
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


class DeclaresExchanges(Protocol):
    """Whatever states what it meters: a component by its method, its run record or economics record by a tuple."""

    @property
    def component_name(self) -> str:
        """The component's name, which a refusal quotes."""

    @property
    def metered_exchanges(self) -> Union[Tuple["MeteredExchange", ...], Callable[[], Sequence["MeteredExchange"]]]:
        """One exchange per carrier the component meters, or the method that returns them; empty when it meters nothing."""


@dataclass(frozen=True)
class MeteredExchange:
    """What a meter publishes as the exchange of one carrier at the system boundary (complete Sankey spec, §4.4).

    A meter that declares an exchange is a node of the energy balance (owner decision Q-J): the published import
    enters it from the carrier's boundary node, the published export leaves it to the export node, and the metered
    ports of the devices it reads (:attr:`EnergyPort.is_metered`) link to it. Per step, what it publishes, import
    minus export, must equal what it reads, the consumers' ``CONSUMPTION`` ports minus the producers' ``PRODUCTION`` ports; a gap is
    the meter's residual, never absorbed. For example, the electricity meter declares
    ``MeteredExchange(ELECTRICITY, "ElectricityFromGridInWatt", "ElectricityToGridInWatt")``. A meter states this
    about itself (:meth:`hisim.component.Component.metered_exchanges`), so the balance depends only on its published
    outputs.

    Attributes:
        carrier: The carrier the meter counts.
        import_output: The meter's output that counts what enters the house, a power or an energy.
        export_output: The meter's output that counts what leaves it, or None for a carrier that is only bought.
        billing_carrier: What the carrier is bought as, where that is not the usual purchase. For example, a gas meter
            behind an LPG tank counts ``NATURAL_GAS`` and is billed as ``LPG``. None for the usual purchase
            (:attr:`pricing_carrier`).
    """

    carrier: lt.EnergyBalanceCarrier
    import_output: str
    export_output: Optional[str] = None
    billing_carrier: Optional[EnergyCarrier] = None

    def __post_init__(self) -> None:
        """Store both carriers as enum members and refuse an exchange that cannot be counted or billed.

        The value of a member is accepted for the member: ``"electricity"`` is stored as ``ELECTRICITY``.

        Raises:
            ValueError: If a carrier is no member of its enum; if no meter counts ``carrier`` (it is not in
                :attr:`EnergyPort.METERED_CARRIERS`); if ``import_output`` and ``export_output`` coincide; or if
                ``carrier`` cannot be bought as ``billing_carrier`` (:class:`~hisim.contracts.carriers.PricedCarriers`),
                such as natural gas as electricity.
        """
        object.__setattr__(self, "carrier", lt.EnergyBalanceCarrier(self.carrier))
        if self.carrier not in EnergyPort.METERED_CARRIERS:
            raise ValueError(
                f"A metered exchange counts electricity or a carrier bought through a meter, not {self.carrier.value}: no "
                "meter stands at the system boundary of it."
            )
        if self.export_output is not None and self.export_output == self.import_output:
            raise ValueError(
                f"A metered exchange names two outputs, one per direction; got {self.import_output!r} for both."
            )
        if self.billing_carrier is not None:
            object.__setattr__(self, "billing_carrier", EnergyCarrier(self.billing_carrier))
            purchases = PricedCarriers.BY_BALANCE_CARRIER[self.carrier]
            if self.billing_carrier not in purchases:
                raise ValueError(
                    f"A meter of {self.carrier.value} cannot be billed as {self.billing_carrier.value}, only as "
                    f"{' or '.join(purchase.value for purchase in purchases)}."
                )

    @property
    def pricing_carrier(self) -> EnergyCarrier:
        """The carrier whose price and emission factor the bill uses: ``billing_carrier``, or the usual purchase of ``carrier``.

        For example, ``DISTRICT_HEATING`` for an exchange of ``DISTRICT_HEAT``.
        """
        return self.billing_carrier or PricedCarriers.BY_BALANCE_CARRIER[self.carrier][0]

    @staticmethod
    def declared_by(component: DeclaresExchanges) -> Tuple["MeteredExchange", ...]:
        """Return the exchanges a component or one of its frozen records declares; empty when it meters nothing.

        The energy balance and the bills read the exchanges here, so what would be counted and billed twice is refused for
        both: a carrier declared twice, and an output named twice, for example the import of the electricity and of the
        gas. A component states its exchanges by a method, a record holds them. Two meters may count one carrier, each for
        devices of its own.

        Args:
            component: The component, its run record or its economics record.

        Returns:
            One exchange per carrier the component meters.

        Raises:
            ValueError: If two of the exchanges have the same carrier or name the same output, or an exchange cannot be
                built (:meth:`__post_init__`).
        """
        declared = component.metered_exchanges
        exchanges: Tuple[MeteredExchange, ...] = tuple(declared() if callable(declared) else declared)
        carriers = [exchange.carrier.value for exchange in exchanges]
        if len(set(carriers)) < len(carriers):
            raise ValueError(f"{component.component_name} declares two metered exchanges of one carrier ({', '.join(carriers)}); a meter declares one per carrier.")
        outputs = [output for exchange in exchanges for output in (exchange.import_output, exchange.export_output) if output is not None]
        if len(set(outputs)) < len(outputs):
            raise ValueError(f"{component.component_name} names an output in two metered exchanges ({', '.join(outputs)}); one output counts one flow.")
        return exchanges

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
    """Which of a loop member's quantities a channel is: one of the four of the fluid, or the heat the member books.

    A member of a fluid loop reads the fluid arriving and publishes the fluid leaving, each as a mass flow and a
    temperature: ``FLOW_IN`` and ``TEMPERATURE_IN`` are inputs, ``FLOW_OUT`` and ``TEMPERATURE_OUT`` outputs. For
    example, a boiler's supply temperature is its ``TEMPERATURE_OUT`` on its space-heating loop, and the return it reads
    from the buffer its ``TEMPERATURE_IN``.

    ``BOOKED_HEAT`` is the output with the heat the member says it exchanged with this loop, in W: the heat a supplier
    adds to the fluid, the heat a receiver takes from it, so it is positive at both while the loop heats and negative
    while it cools. For example, a boiler's ``ThermalOutputPowerSh``. After the run it is compared with the heat the
    four quantities of the fluid give. A member need not tag one.
    """

    FLOW_IN = "flow_in"
    FLOW_OUT = "flow_out"
    TEMPERATURE_IN = "temperature_in"
    TEMPERATURE_OUT = "temperature_out"
    BOOKED_HEAT = "booked_heat"

    @property
    def is_of_the_fluid(self) -> bool:
        """Whether every member of a loop has a channel of this quantity: the two flows and the two temperatures, not the booked heat."""
        return self is not LoopQuantity.BOOKED_HEAT

    @property
    def is_input(self) -> bool:
        """Whether a channel of this quantity is an input: the fluid arriving, its flow or its temperature."""
        return self in (LoopQuantity.FLOW_IN, LoopQuantity.TEMPERATURE_IN)

    @property
    def unit(self) -> lt.Units:
        """The unit of a channel of this quantity: kg/s for a flow, °C for a temperature, W for the booked heat."""
        if self in (LoopQuantity.FLOW_IN, LoopQuantity.FLOW_OUT):
            return lt.Units.KG_PER_SEC
        if self is LoopQuantity.BOOKED_HEAT:
            return lt.Units.WATT
        return lt.Units.CELSIUS


@enum.unique
class LoopFluid(str, enum.Enum):
    """The fluid a loop carries, which gives the specific heat its heat is derived with.

    Water in every heating and hot-water loop, brine in a ground-source collector loop; air, for ventilation, is to
    follow. For example, ``LoopFluid.WATER.specific_heat_j_per_kg_k`` is 4180.0, the value every hydronic component
    books with (:class:`hisim.hydronics.Water`).
    """

    WATER = "water"
    BRINE = "brine"

    @property
    def specific_heat_j_per_kg_k(self) -> float:
        """The fluid's specific heat capacity, in J/(kg K), from :mod:`hisim.hydronics`, where its source is stated."""
        if self is LoopFluid.BRINE:
            return hydronics.Brine.SPECIFIC_HEAT_J_PER_KG_K
        return hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K


class FluidLoopError(ValueError):
    """A fluid-loop declaration that cannot describe a loop, refused when the component declares it.

    Raised by :class:`FluidLoop` for a malformed loop, by ``add_input`` and ``add_output`` for a loop tag that does
    not fit its channel or repeats one of the component's, by :meth:`hisim.component.FluidLoopPortSet.group` for a
    loop tagged by half when its port sets are asked for outside a build, by the record of a run whose port sets
    contradict each other, and by the loop walk for a loop without exactly one pump owner. It is a ``ValueError``, as
    every invalid declaration of this module is. The build refuses a loop tagged by half and a loop wired wrong first, with the
    fluid-loop setup rules (``hisim/setup_rules/fluid_loops.py``, ``FluidLoopWiringError``).
    """


@dataclass(frozen=True)
class FluidLoop:
    """One fluid loop as one of its members names it: its name, its heat, its fluid and what this member is to it.

    A component creates one per loop it can be a member of and tags each channel of that loop with it
    (:class:`FluidLoopChannel`, through :attr:`flow_in`, :attr:`flow_out`, :attr:`temperature_in` and
    :attr:`temperature_out`). The members of a loop each state their own: the balance check books the loop's heat by
    its supplier, and the build refuses a loop with no or two suppliers or with no or two pump owners. For example, a
    buffer's loop to its generator::

        FluidLoop("generator", carrier=lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT, fluid=LoopFluid.WATER,
                  supplies=False, may_cool=True, pumps=False)

    Attributes:
        name: The component's own name for the loop, free text, for example ``"space_heating"`` or
            ``"apartment_3"``: a component may have as many loops as its configuration says. It must differ from the
            names of the component's other loops.
        carrier: The heat the loop carries while it heats, ``SPACE_HEATING_HEAT`` or ``DOMESTIC_HOT_WATER_HEAT``, or
            ``AMBIENT_HEAT`` on a collector loop that brings the heat of the ground or the outside air to a heat pump
            (``SimpleHeatSource``'s brine loop); while it cools, the balance books ``COOLING``.
        fluid: The fluid the loop carries, which gives its specific heat.
        supplies: Whether this member is the loop's generator end, the one whose heat the other member receives.
        may_cool: Whether this member lets heat go back to the supplier: because the supplier cools, or because the
            member holds water that can be warmer than the supply, as a buffer and a distribution system do. A loop may
            do so only if every member allows it; a run in which a loop lets heat go back while any member declares
            ``may_cool=False`` fails.
        pumps: Whether this member moves the loop's fluid, deciding its flow and publishing it as its ``flow_out``;
            every other member of the loop passes the flow it reads on unchanged. Fixed in code where the component
            can only pump or never pumps, from its configuration where it can do either (D16 of
            ``roadmap/fluid_loops_spec.md``, for example a boiler's ``pumps_space_heating_loop``).
        design_supply_temperature_in_celsius: The maximal supply temperature of the emitters at the receiving end on
            the design day, in °C; None where the loop declares no emitter. Only a receiving end
            (``supplies=False``) may declare it. Metadata of that end: it is left out of a loop's identity, since two
            members describe the same loop.
        design_limit_source: Where the design supply limit comes from, for example
            ``"FLOORHEATING design point 35.0/28.0 °C"``; None when no limit is declared.
    """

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
        """Refuse an empty name, a carrier that is no loop's heat, a fluid that is no :class:`LoopFluid` and a non-bool flag.

        A design supply limit and its source belong together: a limit without a source would leave the balance report
        unable to say where the number came from. The limit is the receiving end's emitter's, so a supplying end
        (``supplies=True``) that declares one is refused: the balance report reads the limit of the receiving end only.

        Raises:
            FluidLoopError: For any of the above, naming the loop.
        """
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

    @property
    def booked_heat(self) -> "FluidLoopChannel":
        """The tag of the output with the heat this member books on the loop, in W (:attr:`LoopQuantity.BOOKED_HEAT`)."""
        return FluidLoopChannel(self, LoopQuantity.BOOKED_HEAT)


@dataclass(frozen=True)
class FluidLoopChannel:
    """The loop tag of one channel: which fluid loop of its component, and which quantity.

    Passed to ``add_input`` or ``add_output`` as ``fluid_loop=``, usually through the loop's properties, for example
    ``fluid_loop=self.generator_loop.flow_in``. The tag is the only declaration of a loop: the component's tagged
    channels, grouped by loop, are its port sets (:meth:`hisim.component.Component.port_sets`).
    """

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
        """Refuse this tag on a channel it cannot describe (§3.1 of ``roadmap/fluid_loops_spec.md``).

        A flow is in kg/s, a temperature in °C and the booked heat in W; the fluid arriving is read through an input, the
        fluid leaving and the booked heat published through an output; a channel is a leg of a loop or an energy port,
        never both. For example, the tag ``loop.flow_in`` on an output in °C is refused for its unit first.

        Args:
            component_name: The channel's component, for the message.
            field_name: The channel's name, for the message.
            unit: The channel's unit.
            is_input: Whether the channel is an input.
            energy_port: The channel's energy port, if it declares one.

        Raises:
            FluidLoopError: If the unit, the kind of channel or an energy port beside the tag does not fit.
        """
        where = f"{component_name}.{field_name} (loop {self.loop.name!r}, {self.quantity.value})"
        if unit != self.quantity.unit:
            raise FluidLoopError(f"{where} is in {unit.value}; a {self.quantity.value} is in {self.quantity.unit.value}.")
        if is_input != self.quantity.is_input:
            channel_kind = "an input" if is_input else "an output"
            quantity_kind = "an input" if self.quantity.is_input else "an output"
            raise FluidLoopError(f"{where} is {channel_kind}; a {self.quantity.value} is {quantity_kind}.")
        if energy_port is not None:
            raise FluidLoopError(f"{where} also declares an energy port; a channel is a leg of a loop or a power, not both.")


class LoopChannel(Protocol):
    """What a port set needs to know of one of its channels: the name of the input or output."""

    @property
    def field_name(self) -> str:
        """The name of the input or output, for example ``"WaterOutputMassFlowSh"``."""


@dataclass(frozen=True)
class LoopChannelRef:
    """Plain reference to a named channel participating in a frozen fluid-loop port set."""

    field_name: str


@dataclass(frozen=True)
class FluidLoopEnd:
    """One component's end of one fluid loop with its channels, whatever form these have.

    The live port set (:class:`hisim.component.FluidLoopPortSet`), whose channels are the component's inputs and
    outputs, and its frozen record (:class:`FluidLoopPortSetRecord`), which only names them, are both such an end. The
    loop walk (:mod:`hisim.fluid_loops`) therefore reads the components of a build and the records of a run alike.

    Attributes:
        component_name: The component the channels belong to.
        loop: The loop, as the component states it.
        channels: The channel of each quantity the component tags on the loop, read-only: the walk indexes them once.
    """

    component_name: str
    loop: FluidLoop
    channels: Mapping[LoopQuantity, LoopChannel]

    def __post_init__(self) -> None:
        """Keep a read-only copy of the channels."""
        object.__setattr__(self, "channels", MappingProxyType(dict(self.channels)))

    @staticmethod
    def missing_quantities(channels: Mapping[LoopQuantity, LoopChannel]) -> List[LoopQuantity]:
        """Return the quantities of the fluid these channels lack; a member of a loop has all four, and may lack a booked heat.

        For example, a tank that tags its flow in and both temperatures gives ``[LoopQuantity.FLOW_OUT]``.

        Args:
            channels: A member's channels of one loop by quantity.

        Returns:
            The missing quantities, empty for a whole port set.
        """
        return [quantity for quantity in LoopQuantity if quantity.is_of_the_fluid and quantity not in channels]

    @property
    def pumped_flow_quantity(self) -> LoopQuantity:
        """The channel through which the member sees the flow the pump owner moves.

        The pump owner publishes it as its ``FLOW_OUT``; a member that passes the flow on reads it through its
        ``FLOW_IN``. For example, a boiler that pumps its space-heating loop has ``FLOW_OUT``, the buffer it charges
        ``FLOW_IN``.
        """
        return LoopQuantity.FLOW_OUT if self.loop.pumps else LoopQuantity.FLOW_IN

    @property
    def label(self) -> str:
        """The end as messages name it, ``component.loop``, for example ``"CondensingGasBoiler.space_heating"``."""
        return f"{self.component_name}.{self.loop.name}"


@dataclass(frozen=True)
class FluidLoopPortSetRecord(FluidLoopEnd):
    """Frozen plain-data view of one component's port set on a fluid loop.

    Mirrors :class:`hisim.component.FluidLoopPortSet` using plain channel-name references
    (:class:`LoopChannelRef`) so post-processing reads fluid-loop declarations without importing
    :mod:`hisim.component`.
    """

    channels: Mapping[LoopQuantity, LoopChannelRef]

    def __post_init__(self) -> None:
        """Keep a read-only copy of the channels and refuse a port set without all four quantities of the fluid.

        Raises:
            FluidLoopError: If a quantity is missing, naming the port set and what it lacks.
        """
        super().__post_init__()
        missing = self.missing_quantities(self.channels)
        if missing:
            raise FluidLoopError(f"The record of the port set {self.label} lacks {', '.join(quantity.value for quantity in missing)}.")


@dataclass(frozen=True)
class StatisticTag:
    """Says that ``balance_report.json`` states statistics of an output, and which.

    Passed to :meth:`hisim.component.Component.add_output` as ``statistic=``, for example
    ``StatisticTag(StatisticRole.STATE_OF_CHARGE, capacity_in_kilowatt_hour=10.0)``. Each role fits outputs of certain
    units (:attr:`ALLOWED_UNITS`) and needs the numbers its statistics are related to.
    """

    #: What the output represents.
    role: lt.StatisticRole
    #: The rated power of a generator, in W, for the two power roles: the power it gives, not the fuel it takes.
    rated_in_watt: Optional[float] = None
    #: The capacity a state of charge is a share of, in kWh, for that role.
    capacity_in_kilowatt_hour: Optional[float] = None
    #: The area of a PV array's modules, in m²; only with ``ELECTRIC_OUTPUT_POWER``, left out by other generators.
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
        """Check the role and its numbers.

        Raises:
            ValueError: If the role is no :class:`~hisim.loadtypes.StatisticRole`, if a rating, capacity or module area
                is given to a role that has none, if a power role has no rating or a state of charge no capacity, or if one of
                the numbers is not finite or not above 0.
        """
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
        """Refuse this tag on an output whose unit does not match its role.

        Args:
            component_name: The component that declares the output, for the message.
            field_name: The output's name, for the message.
            unit: The output's unit.

        Raises:
            ValueError: If the unit is none of the role's :attr:`ALLOWED_UNITS`.
        """
        allowed = self.ALLOWED_UNITS[self.role]
        if unit not in allowed:
            expected = ", ".join(sorted(u.value for u in allowed))
            raise ValueError(
                f"StatisticTag({self.role.value}) on {component_name}.{field_name} does not fit unit "
                f"{unit.value!r}; expected {expected}."
            )

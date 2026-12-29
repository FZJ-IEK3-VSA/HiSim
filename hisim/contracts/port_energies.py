"""The energy every declared port of a finished run moved, as the energy balance computed it: plain data for the cost engine.

The energy balance (``hisim/postprocessing/energy_balance/``) reads every energy port the components declare, every
fluid loop they tag and every exchange a meter publishes, converts each to kWh per step and checks that each
component's balance closes. :class:`PortEnergies` is what it hands on from that work: per port its role, carrier,
peer and kWh; per component the fluid loops it tags; per meter what it published and whether that agrees with the
ports it reads. The cost engine reads this record, so the energies it prices are the ones the balance check vouched for.
It adds one figure, the part of a port's energy that went into heating
(:attr:`PortEnergy.heat_energy_of_simulated_period_in_kwh`), because the file it writes keeps no steps to split later.

Terms:

- **Port**: an output or input that declares an :class:`~hisim.contracts.energy_ports.EnergyPort`, or one end of a fluid loop.
- **Peer**: the other side of a port: another component, a meter, a boundary node such as "natural gas supply", the
  component's own store, or nobody (:class:`PeerKind`).
- **Simulated period**: the run from its first to its last step; a one-day run's totals are one day's energy.

:class:`AnnualPortEnergies` is the same record scaled to one year, in kWh per year, as the results of the cost engine
state it. It is a type of its own, so energies of the simulated period and energies per year cannot be mixed up.
"""

from __future__ import annotations

import enum
import math
from dataclasses import dataclass, field
from typing import Any, ClassVar, Dict, Mapping, Optional, Tuple, Type, TypeVar

import numpy as np

from hisim import loadtypes as lt
from hisim.contracts.energy_ports import EnergyPort

EnumMember = TypeVar("EnumMember", bound=enum.Enum)


@enum.unique
class PeerKind(str, enum.Enum):

    """What the other side of a port is.

    ``COMPONENT`` is another component, declared or not; ``METER`` a meter that reads the port; ``BOUNDARY`` a node
    where energy enters or leaves the house ("natural gas supply", "ambient heat source", "unconverted sunlight",
    "heat loss to outdoors", "hot water drawn at the taps"); ``STORE`` the component's own store, the other side of its
    storage change; ``UNLINKED`` nobody, a port whose wiring names no meter and no component that moves energy and
    whose carrier has no default boundary.
    """

    COMPONENT = "component"
    METER = "meter"
    BOUNDARY = "boundary"
    STORE = "store"
    UNLINKED = "unlinked"


@dataclass(frozen=True)
class PortEnergy:
    """The energy one declared port moved over the simulated period, with its role, carrier and peer.

    The sign is already resolved: a ``negated`` port and the supplier's sign of a fluid loop are applied, so a positive
    total is energy moved in the direction the role states. For example, a heat pump's electricity input over a year is
    ``PortEnergy("HeatPump", "ElectricalInputPowerSH", CONSUMPTION, ELECTRICITY, None, "ElectricityMeter",
    METER, 3200.0)``.

    Attributes:
        subject: The component's name, the subject the cost engine prices it under.
        port: The output or input the port is declared on, or, for a fluid-loop end, the loop's label
            (``loop <component>.<mass-flow output>``).
        role: Consumption, production, loss or storage change.
        carrier: The energy carrier the port moves.
        environment: The boundary node the port names as its peer, or None when its peer comes from the wiring.
        peer: The name of the other side: a component, a meter, a boundary node, the component's store or "unlinked".
        peer_kind: What the other side is.
        energy_of_simulated_period_in_kwh: The port's total over the simulated period, in kWh.
        energy_per_step_in_kwh: The port's energy in each step, in kWh, as the balance computed it; None for a record
            read from a file, which keeps only the totals. Left out of equality, so a record read back equals the one
            written.
        heat_energy_of_simulated_period_in_kwh: How much of the port's energy went into heating, in kWh, on the electricity
            or fuel port of a device with two useful outputs. For example, an air conditioner that took 10 kWh to heat
            in winter and 5 kWh to cool in summer states 10. The energy balance leaves it None; the cost engine
            works it out from the energy per step (``HeatCostAttribution.with_heat_attribution``) before the record is
            written, because the file keeps no steps. None on every other port.

    Raises:
        ValueError: If the port's energy is not a finite number, or a heat part is stated on a port that takes no
            electricity or fuel, is negative, or exceeds the port's energy.
    """

    #: How far a heat part may exceed the port's energy, in kWh: the rounding of a sum over the steps of a year.
    ROUNDING_IN_KWH: ClassVar[float] = 1e-6

    subject: str
    port: str
    role: lt.EnergyRole
    carrier: lt.EnergyBalanceCarrier
    environment: Optional[lt.EnvironmentNode]
    peer: str
    peer_kind: PeerKind
    energy_of_simulated_period_in_kwh: float
    energy_per_step_in_kwh: Optional[np.ndarray] = field(default=None, compare=False, repr=False)
    heat_energy_of_simulated_period_in_kwh: Optional[float] = None

    def __post_init__(self) -> None:
        """Refuse an energy that is no finite number, and a heat part that is no part of the electricity or fuel the port took."""
        if not math.isfinite(self.energy_of_simulated_period_in_kwh):
            raise ValueError(f"The energy of the port {self.subject}.{self.port} is {self.energy_of_simulated_period_in_kwh!r} kWh; it has to be a finite number.")
        heat = self.heat_energy_of_simulated_period_in_kwh
        if heat is None:
            return
        takes_a_bought_carrier = self.role is lt.EnergyRole.CONSUMPTION and self.carrier in EnergyPort.METERED_CARRIERS
        if not takes_a_bought_carrier or not 0.0 <= heat <= self.energy_of_simulated_period_in_kwh + self.ROUNDING_IN_KWH:
            raise ValueError(
                f"The port {self.subject}.{self.port} ({self.role.name} of {self.carrier.name}) states that {heat!r} kWh of its "
                f"{self.energy_of_simulated_period_in_kwh!r} kWh went into heating; that is no part of the electricity or fuel it took."
            )

    def to_json(self) -> Dict[str, Any]:
        """Return the port as ``economic_inputs.json`` stores it: its total, without the steps, enums by member name."""
        payload: Dict[str, Any] = {
            "subject": self.subject,
            "port": self.port,
            "role": self.role.name,
            "carrier": self.carrier.name,
            "environment": None if self.environment is None else self.environment.name,
            "peer": self.peer,
            "peer_kind": self.peer_kind.name,
            "energy_of_simulated_period_in_kwh": self.energy_of_simulated_period_in_kwh,
        }
        if self.heat_energy_of_simulated_period_in_kwh is not None:
            payload["heat_energy_of_simulated_period_in_kwh"] = self.heat_energy_of_simulated_period_in_kwh
        return payload

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "PortEnergy":
        """Read a port written by :meth:`to_json`; its energy per step is None, since the file keeps only the total.

        Raises:
            ValueError: If a role, carrier, environment or peer kind is not a member name of its enum, or as the class.
            KeyError: If a field is missing.
        """
        environment = raw["environment"]
        heat_energy = raw.get("heat_energy_of_simulated_period_in_kwh")
        return cls(
            subject=str(raw["subject"]),
            port=str(raw["port"]),
            role=PortEnergies.member_named(lt.EnergyRole, raw["role"]),
            carrier=PortEnergies.member_named(lt.EnergyBalanceCarrier, raw["carrier"]),
            environment=None if environment is None else PortEnergies.member_named(lt.EnvironmentNode, environment),
            peer=str(raw["peer"]),
            peer_kind=PortEnergies.member_named(PeerKind, raw["peer_kind"]),
            energy_of_simulated_period_in_kwh=float(raw["energy_of_simulated_period_in_kwh"]),
            heat_energy_of_simulated_period_in_kwh=None if heat_energy is None else float(heat_energy),
        )


@dataclass(frozen=True)
class LoopTag:
    """One fluid loop a component tags on its channels, whether or not the energy balance books the loop's heat.

    A component that tags a loop of space-heating or hot-water heat takes part in the heating, even where the balance
    does not book the loop. For example, a gas boiler that heats its space-heating loop is ``LoopTag("GasBoiler", "space_heating",
    SPACE_HEATING_HEAT, supplies=True)``.

    Attributes:
        subject: The component's name.
        loop: The loop's name, as the component states it.
        carrier: The heat the loop carries while it heats.
        supplies: Whether the component supplies the loop (heats its water) rather than receives from it.
    """

    subject: str
    loop: str
    carrier: lt.EnergyBalanceCarrier
    supplies: bool

    def to_json(self) -> Dict[str, Any]:
        """Return the loop tag as ``economic_inputs.json`` stores it, the carrier by its member name."""
        return {"subject": self.subject, "loop": self.loop, "carrier": self.carrier.name, "supplies": self.supplies}

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "LoopTag":
        """Read a loop tag written by :meth:`to_json`.

        Raises:
            ValueError: If the carrier is not a member name of ``EnergyBalanceCarrier`` or ``supplies`` is not a boolean.
            KeyError: If a field is missing.
        """
        supplies = raw["supplies"]
        if not isinstance(supplies, bool):
            raise ValueError(f"The loop tag {raw['subject']}.{raw['loop']} states supplies={supplies!r}; expected true or false.")
        return cls(
            subject=str(raw["subject"]),
            loop=str(raw["loop"]),
            carrier=PortEnergies.member_named(lt.EnergyBalanceCarrier, raw["carrier"]),
            supplies=supplies,
        )


@dataclass(frozen=True)
class MeterEnergy:
    """What one meter published of one carrier over the simulated period, and whether it agrees with the ports it reads.

    A meter agrees when, in every step and over the run, its published import minus export equals what the ports it
    reads consume minus produce, within the tolerance of the energy balance. For example, an electricity meter that
    published 2,500 kWh bought and 100 kWh sold is ``MeterEnergy("ElectricityMeter", ELECTRICITY,
    "ElectricityFromGridInWatt", "ElectricityToGridInWatt", 2500.0, 100.0, agrees=True)``.

    Attributes:
        meter: The meter's component name.
        carrier: The carrier the meter counts, by its physics: natural gas also for a house that buys LPG. As what it is
            bought and billed, the ``billing`` rows of the same file say.
        import_output: The output that publishes the import.
        export_output: The output that publishes the export, or None for a carrier the meter counts only bought.
        import_of_simulated_period_in_kwh: The published import over the simulated period, in kWh.
        export_of_simulated_period_in_kwh: The published export over the simulated period, in kWh; 0 without an export.
        agrees: Whether the published exchange equals what the ports the meter reads moved.
    """

    meter: str
    carrier: lt.EnergyBalanceCarrier
    import_output: str
    export_output: Optional[str]
    import_of_simulated_period_in_kwh: float
    export_of_simulated_period_in_kwh: float
    agrees: bool

    def to_json(self) -> Dict[str, Any]:
        """Return the meter's exchange as ``economic_inputs.json`` stores it, the carrier by its member name."""
        return {
            "meter": self.meter,
            "carrier": self.carrier.name,
            "import_output": self.import_output,
            "export_output": self.export_output,
            "import_of_simulated_period_in_kwh": self.import_of_simulated_period_in_kwh,
            "export_of_simulated_period_in_kwh": self.export_of_simulated_period_in_kwh,
            "agrees": self.agrees,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "MeterEnergy":
        """Read a meter's exchange written by :meth:`to_json`.

        Raises:
            ValueError: If the carrier is not a member name of ``EnergyBalanceCarrier`` or ``agrees`` is not a boolean.
            KeyError: If a field is missing.
        """
        agrees = raw["agrees"]
        if not isinstance(agrees, bool):
            raise ValueError(f"The meter {raw['meter']} states agrees={agrees!r}; expected true or false.")
        export_output = raw["export_output"]
        return cls(
            meter=str(raw["meter"]),
            carrier=PortEnergies.member_named(lt.EnergyBalanceCarrier, raw["carrier"]),
            import_output=str(raw["import_output"]),
            export_output=None if export_output is None else str(export_output),
            import_of_simulated_period_in_kwh=float(raw["import_of_simulated_period_in_kwh"]),
            export_of_simulated_period_in_kwh=float(raw["export_of_simulated_period_in_kwh"]),
            agrees=agrees,
        )


@dataclass(frozen=True)
class PortEnergies:
    """Every declared port of a run with its energy, every fluid loop the components tag, and every meter's exchange.

    Filled once by the energy balance after the run, read by the cost engine and written to ``economic_inputs.json``
    (totals only). An empty record is a run in which no component declares a port, tags a loop or meters a carrier.

    Attributes:
        ports: Every declared port, in the order the balance lists them.
        loop_tags: Every loop each component tags, in the order of the run's components.
        meters: Every metered exchange, one per meter and carrier.
    """

    ports: Tuple[PortEnergy, ...] = ()
    loop_tags: Tuple[LoopTag, ...] = ()
    meters: Tuple[MeterEnergy, ...] = ()

    def to_json(self) -> Dict[str, Any]:
        """Return the record as ``economic_inputs.json`` stores it: totals only, every enum by its member name.

        Member names (``ELECTRICITY``, ``CONSUMPTION``) are the spelling every economics file uses for an enum, as an
        energy-system file does. The energy per step stays in memory.
        """
        return {
            "ports": [port.to_json() for port in self.ports],
            "loop_tags": [tag.to_json() for tag in self.loop_tags],
            "meters": [meter.to_json() for meter in self.meters],
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "PortEnergies":
        """Read a record written by :meth:`to_json`; a missing list reads as empty.

        Raises:
            ValueError: If an enum is not spelled by a member name of its enum, or a flag is not a boolean.
            KeyError: If a port, loop tag or meter lacks a field.
        """
        return cls(
            ports=tuple(PortEnergy.from_json(item) for item in raw.get("ports", [])),
            loop_tags=tuple(LoopTag.from_json(item) for item in raw.get("loop_tags", [])),
            meters=tuple(MeterEnergy.from_json(item) for item in raw.get("meters", [])),
        )

    @staticmethod
    def member_named(enum_class: Type[EnumMember], name: Any) -> EnumMember:
        """Return the member of ``enum_class`` whose name is ``name``, as the record's file spells an enum.

        For example, ``member_named(EnergyBalanceCarrier, "ELECTRICITY")`` is ``EnergyBalanceCarrier.ELECTRICITY``; the
        value ``"electricity"`` is refused, so a file in another spelling fails where it is read.

        Args:
            enum_class: The enum to look the name up in.
            name: The member's name, as read from the file.

        Returns:
            The member.

        Raises:
            ValueError: If ``name`` is not the name of a member, listing the names it could be.
        """
        member = enum_class.__members__.get(name) if isinstance(name, str) else None
        if member is None:
            raise ValueError(f"{name!r} is not a member name of {enum_class.__name__}; expected one of {', '.join(enum_class.__members__)}.")
        return member


@dataclass(frozen=True)
class AnnualPortEnergy:
    """The energy one declared port moves in a year, scaled from what it moved over the simulated period.

    For example, a heat pump that took 100 kWh in a simulated tenth of a year is ``AnnualPortEnergy("HeatPump",
    "ElectricalInputPowerSH", CONSUMPTION, ELECTRICITY, 1000.0)``. A negative energy is a port that ran against its
    role over the year, such as a PV inverter whose standby draw exceeded its output.

    Attributes:
        subject: The component's name, as in :class:`PortEnergy`.
        port: The port's name, as in :class:`PortEnergy`.
        role: Consumption, production, loss or storage change.
        carrier: The energy carrier the port moves.
        energy_in_kwh_per_year: The port's energy, in kWh per year.

    Raises:
        ValueError: If the energy is no finite number.
    """

    subject: str
    port: str
    role: lt.EnergyRole
    carrier: lt.EnergyBalanceCarrier
    energy_in_kwh_per_year: float

    def __post_init__(self) -> None:
        """Refuse an energy that is no finite number, which every later comparison would silently pass over."""
        if not math.isfinite(self.energy_in_kwh_per_year):
            raise ValueError(f"The port {self.subject}.{self.port} states {self.energy_in_kwh_per_year!r} kWh per year; expected a finite number.")

    def to_json(self) -> Dict[str, Any]:
        """Return the port as ``lifecycle_costs.json`` stores it, enums by member name."""
        return {
            "subject": self.subject,
            "port": self.port,
            "role": self.role.name,
            "carrier": self.carrier.name,
            "energy_in_kwh_per_year": self.energy_in_kwh_per_year,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "AnnualPortEnergy":
        """Read a port written by :meth:`to_json`.

        Raises:
            ValueError: If a role or carrier is not a member name of its enum, or the energy is no finite number.
            KeyError: If a field is missing.
        """
        return cls(
            subject=str(raw["subject"]),
            port=str(raw["port"]),
            role=PortEnergies.member_named(lt.EnergyRole, raw["role"]),
            carrier=PortEnergies.member_named(lt.EnergyBalanceCarrier, raw["carrier"]),
            energy_in_kwh_per_year=float(raw["energy_in_kwh_per_year"]),
        )


@dataclass(frozen=True)
class AnnualMeterEnergy:
    """What one meter counts of one carrier in a year, scaled from what it published over the simulated period.

    Attributes:
        meter: The meter's component name.
        carrier: The carrier the meter counts.
        import_in_kwh_per_year: The import, in kWh per year.
        export_in_kwh_per_year: The export, in kWh per year; 0 for a carrier the meter counts only bought.

    Raises:
        ValueError: If the import or the export is negative or no finite number.
    """

    meter: str
    carrier: lt.EnergyBalanceCarrier
    import_in_kwh_per_year: float
    export_in_kwh_per_year: float

    def __post_init__(self) -> None:
        """Refuse a count below zero, NaN and infinity: a meter counts each direction from zero upwards."""
        for direction, energy in (("import", self.import_in_kwh_per_year), ("export", self.export_in_kwh_per_year)):
            if not 0.0 <= energy < math.inf:
                raise ValueError(f"The meter {self.meter} states an {direction} of {energy!r} kWh per year; expected a finite number of at least 0.")

    def to_json(self) -> Dict[str, Any]:
        """Return the meter as ``lifecycle_costs.json`` stores it, the carrier by its member name."""
        return {
            "meter": self.meter,
            "carrier": self.carrier.name,
            "import_in_kwh_per_year": self.import_in_kwh_per_year,
            "export_in_kwh_per_year": self.export_in_kwh_per_year,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "AnnualMeterEnergy":
        """Read a meter written by :meth:`to_json`.

        Raises:
            ValueError: If the carrier is not a member name of ``EnergyBalanceCarrier``, or an energy is refused.
            KeyError: If a field is missing.
        """
        return cls(
            meter=str(raw["meter"]),
            carrier=PortEnergies.member_named(lt.EnergyBalanceCarrier, raw["carrier"]),
            import_in_kwh_per_year=float(raw["import_in_kwh_per_year"]),
            export_in_kwh_per_year=float(raw["export_in_kwh_per_year"]),
        )


@dataclass(frozen=True)
class AnnualPortEnergies:
    """The port record of a run per year: every declared port, every tagged fluid loop and every meter.

    The cost engine scales it from the run's :class:`PortEnergies` and writes it to ``lifecycle_costs.json``. It keeps
    what the household electricity balance reads; the peers and the steps stay in the record of the simulated period.

    Attributes:
        ports: Every declared port, in the order of :attr:`PortEnergies.ports`.
        loop_tags: Every loop each component tags; a tag states no energy, so it is the same in both records.
        meters: Every metered exchange, one per meter and carrier.
    """

    ports: Tuple[AnnualPortEnergy, ...] = ()
    loop_tags: Tuple[LoopTag, ...] = ()
    meters: Tuple[AnnualMeterEnergy, ...] = ()

    def to_json(self) -> Dict[str, Any]:
        """Return the record as ``lifecycle_costs.json`` stores it, every enum by its member name."""
        return {
            "ports": [port.to_json() for port in self.ports],
            "loop_tags": [tag.to_json() for tag in self.loop_tags],
            "meters": [meter.to_json() for meter in self.meters],
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> "AnnualPortEnergies":
        """Read a record written by :meth:`to_json`.

        Raises:
            ValueError: If an enum is not spelled by a member name of its enum, or an energy is refused.
            KeyError: If a list, or a field of a port, loop tag or meter, is missing.
        """
        return cls(
            ports=tuple(AnnualPortEnergy.from_json(item) for item in raw["ports"]),
            loop_tags=tuple(LoopTag.from_json(item) for item in raw["loop_tags"]),
            meters=tuple(AnnualMeterEnergy.from_json(item) for item in raw["meters"]),
        )

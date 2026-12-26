"""Which consumer a fuel meter takes its fuel from, in a file where several devices could name it.

A fuel meter states no fuel of its own: its carrier, heating value and density are facts it reads from the burner. With
one burner in the file there is one provider of these facts and nothing to decide. With a gas boiler beside an oil
boiler, or beside a district heating connection, the meter has to read them from the device bound to it. This module
writes that choice into the meter's ``sizing_sources``.

Example: in a file with the boilers ``GasBoiler`` and ``OilBoiler`` the gas meter gets
``energy_carrier: GasBoiler.energy_carrier`` and the oil meter the three facts of ``OilBoiler``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.config import is_auto
from hisim.config.contributions import declared_facts_of
from hisim.config.laws import SizingLaw
from hisim.energy_system.assemblies.addresses import Unit, origin_of
from hisim.energy_system.classes import ClassBinder
from hisim.energy_system.model import SourceReference


@dataclass
class MeteredFuel:
    """One fuel meter of the file and the devices whose fuel it counts.

    Args:
        carrier: The fuel, as the ports name it, such as ``natural_gas``.
        meter: The meter.
        consumers: The devices bound to it, in the order they were bound; a device with two metered outputs is in it twice.
    """

    carrier: str
    meter: Unit
    consumers: List[Unit] = field(default_factory=list)


class FuelMeterPinning:
    """Names the source of every fuel fact that has more than one provider in the file."""

    #: The fact that names the fuel. The other two follow from it.
    CARRIER_FACT: ClassVar[str] = "energy_carrier"

    #: The facts a fuel meter reads from the device it meters.
    FACTS: ClassVar[Tuple[str, ...]] = (CARRIER_FACT, "heating_value_of_fuel_in_kwh_per_liter", "fuel_density_in_kg_per_m3")

    #: The class constant of a device that takes one carrier only, such as a district heating connection.
    CARRIER_CONSTANT: ClassVar[str] = "ENERGY_CARRIER"

    def __init__(self, units: Sequence[Unit]) -> None:
        """Count which components of the file provide each fact.

        Args:
            units: Every component of the file.
        """
        self._facts: Dict[str, Tuple[str, ...]] = {
            unit.name: declared_facts_of(ClassBinder.config_class_of(unit.name, unit.entry)) for unit in units
        }

    def pin(self, metered: MeteredFuel) -> Optional[str]:
        """Write the sources of one meter's facts, and return why it cannot be done.

        A fact with one provider in the file, and one the file already states or gives a source for, gets no line.

        Args:
            metered: The meter and its consumers.

        Returns:
            One sentence when the consumers of the meter burn different fuels, or when their fuel is not known before the
            sizing; ``None`` when the meter is done.
        """
        for fact in self._facts_read(metered.meter):
            if fact in metered.meter.entry.sizing_sources or fact in metered.meter.sizing or self._providers(fact) < 2:
                continue
            sources = {unit.name: unit for unit in metered.consumers if fact in self._facts[unit.name]}
            carriers = {name: self._carrier_of(unit) for name, unit in sources.items()} if len(sources) > 1 else {}
            if len(set(carriers.values())) > 1 or None in carriers.values():
                named = ", ".join(f"{name} burns {carrier or 'a fuel its configuration does not state'}" for name, carrier in carriers.items())
                return f"the meter '{metered.meter.name}' of {metered.carrier} has to count one fuel, but {named}."
            if sources:
                source = next(iter(sources))
                metered.meter.sizing[fact] = (
                    SourceReference(component=source, fact=fact),
                    f"carrier {metered.carrier}: the consumer {source} is bound to this meter",
                )
        return None

    def _providers(self, fact: str) -> int:
        """Return how many components of the file provide a fact."""
        return sum(fact in facts for facts in self._facts.values())

    @classmethod
    def _facts_read(cls, meter: Unit) -> Tuple[str, ...]:
        """Return the fuel facts the meter still has to read, which are those of its fields without a value."""
        fields = cls._fields_of(meter)
        config_class = ClassBinder.config_class_of(meter.name, meter.entry)
        laws = [
            declared.metadata.get(SizingLaw.METADATA_KEY)
            for name, declared in getattr(config_class, "__dataclass_fields__").items()  # noqa: B009  # a plain type to mypy
            if is_auto(fields.get(name))
        ]
        read = {fact for law in laws if isinstance(law, SizingLaw) for fact, _ in law.facts_read()}
        return tuple(fact for fact in cls.FACTS if fact in read)

    @classmethod
    def _carrier_of(cls, consumer: Unit) -> Optional[str]:
        """Return the name of the fuel a device burns, from its configuration, else its class; ``None`` when neither states it."""
        carrier = cls._fields_of(consumer).get(cls.CARRIER_FACT)
        if carrier is None:
            carrier = getattr(ClassBinder.config_class_of(consumer.name, consumer.entry), cls.CARRIER_CONSTANT, None)
        return None if carrier is None or is_auto(carrier) else str(carrier.value)

    @staticmethod
    def _fields_of(unit: Unit) -> Mapping[str, Any]:
        """Return the configuration of a component as far as it is known before sizing: its preset, then its own values."""
        origin, codec = origin_of(unit.entry.name, unit.entry)
        location = f"components.{unit.name}.config"
        written = {name: codec.decode(name, value, f"{location}.{name}", unit.name) for name, value in unit.entry.config.items() if name in codec.fields}
        return {**origin, **written}

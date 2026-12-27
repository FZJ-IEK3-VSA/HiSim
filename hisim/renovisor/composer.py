"""The starting energy system of a renovated house, put together from a site template and assemblies.

A site template under ``hisim/renovisor/sites/`` holds what every house of one shape has: the building, its
thermostat, the residents, the weather and, where it has a water circuit, the heat distribution. The composer adds the
imports: the heat generator with its fuel, hot water, photovoltaics, battery, energy manager, grid and, where the house
has them, the solar collector and the air conditioner.

Example: a house with an oil boiler is ``hydronic_buffer.site.yaml`` plus ``heating/oil_boiler``, ``supply/oil_tank``
and the imports every house gets. A new generator is one new row in :class:`GeneratorBlueprints`, not a new file.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar, Dict, List, Mapping, Optional, Tuple

from hisim.energy_system.imports_model import BindingVerbs, ImportEntry, InstanceEntry
from hisim.energy_system.model import ComponentEntry, EnergySystemFile
from hisim.renovisor.base_models import load_base_model
from hisim.renovisor.request import SemanticChecks
from hisim.renovisor.vocabulary import HeatGenerator
from hisim.renovisor.whitelist import TranslatorError


class SiteShape(str, Enum):
    """How a house distributes its heat, which decides the site template it starts from."""

    HYDRONIC_BUFFER = "hydronic_buffer"
    HYDRONIC_DIRECT = "hydronic_direct"
    DIRECT_ELECTRIC = "direct_electric"

    @property
    def file_name(self) -> str:
        """The file name of the site template, such as ``hydronic_buffer.site.yaml``."""
        return f"{self.value}.site.yaml"


@dataclass(frozen=True)
class FuelSupply:
    """The import that delivers and meters a generator's fuel or heat.

    Args:
        import_key: The name of the import in the file, such as ``gas``.
        assembly: The assembly it imports, such as ``supply/gas_connection``.
    """

    import_key: str
    assembly: str


@dataclass(frozen=True)
class GeneratorBlueprint:
    """What one kind of heat generator needs in the energy system.

    Args:
        heating_assembly: The assembly of the generator, before a boiler is swapped for its older or newer sibling.
        generator_component: The address of the generator in the expanded file, such as ``heating-Boiler``.
        site_shape: The site template the generator is attached to.
        fuel_supply: The import of its fuel; ``None`` for electricity, which every house has.
        ems_ports: The ports of the assembly through which the energy manager shifts the generator into the
            photovoltaic surplus; empty for a generator it does not shift.
    """

    heating_assembly: str
    generator_component: str = "heating-Boiler"
    site_shape: SiteShape = SiteShape.HYDRONIC_BUFFER
    fuel_supply: Optional[FuelSupply] = None
    ems_ports: Tuple[str, ...] = ()


class GeneratorBlueprints:
    """The blueprint of every heat generator a request can name."""

    #: The gas grid and liquefied gas; the translator writes the carrier of the second.
    GAS: ClassVar[GeneratorBlueprint] = GeneratorBlueprint("heating/gas_condensing_boiler", fuel_supply=FuelSupply("gas", "supply/gas_connection"))
    OIL: ClassVar[GeneratorBlueprint] = GeneratorBlueprint("heating/oil_boiler", fuel_supply=FuelSupply("oil", "supply/oil_tank"))
    PELLETS: ClassVar[GeneratorBlueprint] = GeneratorBlueprint("heating/pellet_boiler", fuel_supply=FuelSupply("pellets", "supply/pellet_store"))
    WOOD_CHIPS: ClassVar[GeneratorBlueprint] = GeneratorBlueprint(
        "heating/wood_chip_boiler", fuel_supply=FuelSupply("wood_chips", "supply/wood_chip_store")
    )
    HYDROGEN: ClassVar[GeneratorBlueprint] = GeneratorBlueprint(
        "heating/hydrogen_boiler", fuel_supply=FuelSupply("hydrogen", "supply/hydrogen_connection")
    )
    #: Every heat pump; the ground-source and the hybrid ones are simulated with the assembly of the air-source one.
    HEAT_PUMP: ClassVar[GeneratorBlueprint] = GeneratorBlueprint(
        "heating/air_source_heat_pump", generator_component="heating-HeatPump", ems_ports=("ems_modifier", "ems_modifier_dhw")
    )
    ELECTRIC: ClassVar[GeneratorBlueprint] = GeneratorBlueprint(
        "heating/electric_resistive", generator_component="heating-Heater", site_shape=SiteShape.DIRECT_ELECTRIC
    )
    DISTRICT_HEAT: ClassVar[GeneratorBlueprint] = GeneratorBlueprint(
        "heating/district_heating",
        generator_component="heating-Generator",
        site_shape=SiteShape.HYDRONIC_DIRECT,
        fuel_supply=FuelSupply("district_heat", "supply/district_heating_connection"),
    )

    #: Generator -> its blueprint, one row for each generator a request can name.
    BY_GENERATOR: ClassVar[Mapping[HeatGenerator, GeneratorBlueprint]] = MappingProxyType(
        {
            HeatGenerator.CONDENSING_GAS_HEATING: GAS,
            HeatGenerator.CONVENTIONAL_GAS_HEATING: GAS,
            HeatGenerator.CONVENTIONAL_LPG_HEATING: GAS,
            HeatGenerator.CONDENSING_LPG_HEATING: GAS,
            HeatGenerator.CONVENTIONAL_OIL_HEATING: OIL,
            HeatGenerator.CONDENSING_OIL_HEATING: OIL,
            HeatGenerator.HVO_HEATING: OIL,
            HeatGenerator.PELLET_HEATING: PELLETS,
            HeatGenerator.BIOMASS_HEATING: PELLETS,
            HeatGenerator.WOODCHIP_HEATING: WOOD_CHIPS,
            HeatGenerator.HYDROGEN_HEATING: HYDROGEN,
            HeatGenerator.AIR_SOURCE_HEAT_PUMP: HEAT_PUMP,
            HeatGenerator.GROUND_SOURCE_HEAT_PUMP: HEAT_PUMP,
            HeatGenerator.HYBRID_HEAT_PUMP: HEAT_PUMP,
            HeatGenerator.ELECTRIC_HEATING: ELECTRIC,
            HeatGenerator.DISTRICT_HEATING: DISTRICT_HEAT,
        }
    )

    #: Generator -> the ``boiler_type`` its heating assembly is swapped to, where the blueprint's assembly is the other type.
    BOILER_TYPE: ClassVar[Mapping[HeatGenerator, str]] = MappingProxyType(
        {
            HeatGenerator.CONVENTIONAL_GAS_HEATING: "CONVENTIONAL",
            HeatGenerator.CONVENTIONAL_LPG_HEATING: "CONVENTIONAL",
            HeatGenerator.CONDENSING_OIL_HEATING: "CONDENSING",
        }
    )

    @classmethod
    def of(cls, generator: HeatGenerator) -> GeneratorBlueprint:
        """Return the blueprint of one generator.

        Raises:
            TranslatorError: When the table has no row for the generator, naming it.
        """
        if generator not in cls.BY_GENERATOR:
            raise TranslatorError(SemanticChecks.missing_row_message(generator, "no assembly blueprint"))
        return cls.BY_GENERATOR[generator]


class AssemblyComposer:
    """Puts the starting energy system of a house together from its site template and its imports."""

    #: Where the site templates live.
    SITES_DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent / "sites"

    #: The import that carries the energy manager, which the generator's shifting ports bind to.
    ENERGY_MANAGER_IMPORT: ClassVar[str] = "control"

    #: The import that carries the air conditioner, and the building's port that reads it.
    COOLING_IMPORT: ClassVar[str] = "cooling"

    @classmethod
    def compose(cls, generator: HeatGenerator, with_solar_thermal: bool, with_cooling: bool = False) -> EnergySystemFile:
        """Return the starting energy system of a house, before any value of the request is written into it.

        Photovoltaics, battery and energy manager are always in it; the translator drops what the house does not have.

        Args:
            generator: The renovated house's heat generator.
            with_solar_thermal: Whether the house has a solar collector.
            with_cooling: Whether the house has an air conditioner HiSim simulates.

        Returns:
            The file's model. Each call returns one of its own, so a caller may change nested values.

        Raises:
            TranslatorError: When the generator has no blueprint.
        """
        blueprint = GeneratorBlueprints.of(generator)
        site = load_base_model(cls.SITES_DIRECTORY / blueprint.site_shape.file_name)
        imports = cls._imports(blueprint, with_solar_thermal, with_cooling)
        order = {name: place for place, name in enumerate(cls._evaluation_order(blueprint, with_solar_thermal, with_cooling), start=1)}
        components = site.components if with_cooling else {name: cls._without_port(entry, cls.COOLING_IMPORT) for name, entry in site.components.items()}
        return site.model_copy(
            update={
                "components": {name: entry.model_copy(update={"order": order[name]}) for name, entry in components.items()},
                "imports": {name: entry.model_copy(update={"order": order[name]}) for name, entry in imports.items()},
            }
        )

    @staticmethod
    def _without_port(entry: ComponentEntry, port: str) -> ComponentEntry:
        """Return a site component without one of its ports, its place among the inputs and its binding.

        Example: the ``Building`` of a house without an air conditioner has no port ``cooling``.
        """
        return entry.model_copy(
            update={
                "ports": {name: value for name, value in entry.ports.items() if name != port},
                "placeholders": tuple(placed for placed in entry.placeholders if placed.placeholder.port != port),
                "verbs": entry.verbs.model_copy(
                    update={"optional_bind": {name: partner for name, partner in entry.verbs.optional_bind.items() if name != port}}
                ),
            }
        )

    @classmethod
    def _imports(cls, blueprint: GeneratorBlueprint, with_solar_thermal: bool, with_cooling: bool) -> Dict[str, ImportEntry]:
        """Return the imports of one house by name, without their place in the evaluation order.

        A solar collector charges the cooler lower part of the hot-water tank through a coil of its own, so a house with one has
        the tank whose water is simulated in layers. Every other house has the tank of one temperature.
        """
        cylinder = "dhw/stratified_cylinder" if with_solar_thermal else "dhw/indirect_cylinder"
        entries = [
            ImportEntry(
                name="heating",
                assembly=blueprint.heating_assembly,
                verbs=BindingVerbs(optional_bind=dict.fromkeys(blueprint.ems_ports, cls.ENERGY_MANAGER_IMPORT)),
            ),
            ImportEntry(name="dhw", assembly=cylinder, verbs=BindingVerbs(bind={"circuit": "heating.dhw"})),
            ImportEntry(name="pv", assembly="pv/array", instances={"pv_system": InstanceEntry(name="pv_system")}),
            ImportEntry(name="battery", assembly="storage/battery", instances={"battery": InstanceEntry(name="battery")}),
            ImportEntry(name=cls.ENERGY_MANAGER_IMPORT, assembly="control/ems_self_consumption"),
            ImportEntry(name="grid", assembly="supply/electricity_grid"),
        ]
        if with_solar_thermal:
            entries.append(ImportEntry(name="solar", assembly="heating/solar_thermal"))
        if with_cooling:
            entries.append(ImportEntry(name=cls.COOLING_IMPORT, assembly="cooling/air_conditioner"))
        if blueprint.fuel_supply is not None:
            entries.append(ImportEntry(name=blueprint.fuel_supply.import_key, assembly=blueprint.fuel_supply.assembly))
        return {entry.name: entry for entry in entries}

    @classmethod
    def _evaluation_order(cls, blueprint: GeneratorBlueprint, with_solar_thermal: bool, with_cooling: bool) -> List[str]:
        """Return the site's components and the imports in the order a time step evaluates them.

        It is the order of the files ``energy_systems/household_*_building_sizer.composed.energy_system.yaml``: the heat
        distribution comes after the hot water, but before it in a house with a solar collector.
        """
        solar = ["solar"] if with_solar_thermal else []
        order = ["Building", "RoomThermostat", "Household", "Weather", "pv"]
        if blueprint.site_shape is SiteShape.DIRECT_ELECTRIC:
            order += ["HeatingCurveController", "heating", *solar, "dhw"]
        else:
            order += ["HeatDistributionController", "HeatingCurveController", "heating"]
            order += ["HeatDistributionSystem", *solar, "dhw"] if with_solar_thermal else ["dhw", "HeatDistributionSystem"]
        if with_cooling:
            order.append(cls.COOLING_IMPORT)
        if blueprint.fuel_supply is not None:
            order.append(blueprint.fuel_supply.import_key)
        return order + ["grid", "battery", cls.ENERGY_MANAGER_IMPORT]

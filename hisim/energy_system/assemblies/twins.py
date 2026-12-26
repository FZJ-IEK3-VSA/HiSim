"""The composed houses whose golden references have plain component names, and the table of those names.

Twelve houses got their golden references when each was a Python setup with plain component names, for example
``MoreAdvancedHeatPumpHPLib``. Today a house is a composed file, ``energy_systems/<stem>.composed.energy_system.yaml``: a
site plus imports of ``energy_systems/assemblies/``, whose members have structured addresses such as
``heating-HeatPump``. :attr:`ComposedTwin.rename` maps every member address to the plain name, the site entries have the
plain names already, and :data:`COMPOSED_TWINS` is the one table of these houses. The golden check
(``scripts/golden_check.py``) reads a run's KPIs through it, so a reference keeps its keys and its history.

The functions apply a rename map to the three things a run names after a member: a component reference (``Name`` or
``Name.Output``), a derived port, column or KPI name, which carries the member's port-name part
(:meth:`~hisim.config.names.NameSyntax.port_name_part`, ``heating_HeatPump``), and a KPI address. A KPI address is
renamed field by field (:func:`rename_address`), never by splitting its key. :func:`metered_directly_shape` derives the
same house without battery and energy manager from a composed file. The one committed file of that shape is
``household_heatpump_without_energy_manager``, whose golden week shows a change of the wiring; it has the plain names of the
heat pump house, so the references of the two can be compared key by key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import AbstractSet, ClassVar, Mapping, TypeVar

from hisim.config.names import NameSyntax
from hisim.energy_system.model import ComponentEntry, EnergySystemFile, ImportEntry
from hisim.postprocessing.kpi_computation.kpi_address import KpiAddress
from hisim.postprocessing.kpi_computation.kpi_structure import KpiSource


class UnmappedMemberError(ValueError):
    """A KPI reported for an assembly member the rename map gives no plain name."""


@dataclass(frozen=True)
class ComposedTwin:
    """One composed house and the plain names its golden references use.

    Attributes:
        stem: The house's name in ``scripts/golden_config.json``; its file is
            ``energy_systems/<stem>.composed.energy_system.yaml``.
        rename: Every expanded member address of the composed file to the plain name.
    """

    #: The members every household's composed file imports under the same keys, with their plain names: the cylinder, the
    #: array, the battery, its L1 controller, the energy manager and the grid meter.
    HOUSEHOLD_MEMBERS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "dhw-DHWStorage": "DHWStorage",
            "pv-pv_system-PVSystem": "PVSystem",
            "battery-battery-Battery": "Battery",
            "battery-battery-BatteryController": "BatteryController",
            "control-EMS": "L2EMSElectricityController",
            "grid-ElectricityMeter": "ElectricityMeter",
        }
    )

    stem: str
    rename: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze the rename map, so the table cannot be changed through an entry."""
        object.__setattr__(self, "rename", MappingProxyType(dict(self.rename)))

    @classmethod
    def household(cls, stem: str, generator: Mapping[str, str]) -> "ComposedTwin":
        """The entry of a household with battery: its heat generator's and supply's members plus the shared ones.

        Example: ``ComposedTwin.household("household_oil_building_sizer", {"heating-Boiler": "ConventionalOilBoiler",
        ...})`` maps the boiler, its controller, the buffer and the oil meter as given, and the cylinder, the array,
        the battery and its L1 controller, the energy manager and the grid meter as :attr:`HOUSEHOLD_MEMBERS` does. Every
        such household imports those five assemblies under the same keys, so the table states them once.

        Args:
            stem: The house's name.
            generator: The heat generator's members, and its fuel supply's meter where it has one, to the plain names.

        Returns:
            The entry, its rename map the union of ``generator`` and :attr:`HOUSEHOLD_MEMBERS`.
        """
        return cls(stem, {**generator, **cls.HOUSEHOLD_MEMBERS})

    @property
    def composed(self) -> str:
        """The composed file's name in ``energy_systems/``."""
        return f"{self.stem}.composed.energy_system.yaml"


#: Every composed house with a table of plain names, by its name.
COMPOSED_TWINS: Mapping[str, ComposedTwin] = MappingProxyType(
    {
        twin.stem: twin
        for twin in (
            ComposedTwin.household(
                "household_heatpump_building_sizer",
                {
                    "heating-ControllerDHW": "HeatPumpControllerDHW",
                    "heating-ControllerSH": "MoreAdvancedHeatPumpHPLibControllerSH",
                    "heating-HeatPump": "MoreAdvancedHeatPumpHPLib",
                    "heating-Buffer": "SimpleHotWaterStorage",
                },
            ),
            ComposedTwin.household(
                "household_heatpump_car_building_sizer",
                {
                    "heating-ControllerDHW": "HeatPumpControllerDHW",
                    "heating-ControllerSH": "MoreAdvancedHeatPumpHPLibControllerSH",
                    "heating-HeatPump": "MoreAdvancedHeatPumpHPLib",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "car-Car": "Car_2_22kW_Charging_Power_avg_Speed_30_kmh_0",
                    "car-CarBattery": "CarBattery_1",
                    "car-L1EVChargeControl": "L1EVChargeControl_1",
                },
            ),
            ComposedTwin.household(
                "household_heatpump_solar_thermal_building_sizer",
                {
                    "heating-ControllerDHW": "HeatPumpControllerDHW",
                    "heating-ControllerSH": "MoreAdvancedHeatPumpHPLibControllerSH",
                    "heating-HeatPump": "MoreAdvancedHeatPumpHPLib",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "solar-Collector": "SolarThermalSystem",
                    "solar-Controller": "SolarThermalSystemController",
                },
            ),
            ComposedTwin.household(
                "household_gas_building_sizer",
                {
                    "heating-Boiler": "CondensingGasBoiler",
                    "heating-Controller": "ModulatingBoilerController",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "gas-GasMeter": "GasMeter",
                },
            ),
            ComposedTwin.household(
                "household_gas_solar_thermal_building_sizer",
                {
                    "heating-Boiler": "CondensingGasBoiler",
                    "heating-Controller": "ModulatingBoilerController",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "solar-Collector": "SolarThermalSystem",
                    "solar-Controller": "SolarThermalSystemController",
                    "gas-GasMeter": "GasMeter",
                },
            ),
            ComposedTwin.household(
                "household_oil_building_sizer",
                {
                    "heating-Boiler": "ConventionalOilBoiler",
                    "heating-Controller": "ModulatingBoilerController",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "oil-FuelMeter": "FuelMeter",
                },
            ),
            ComposedTwin.household(
                "household_pellets_building_sizer",
                {
                    "heating-Boiler": "ConventionalPelletBoiler",
                    "heating-Controller": "PelletBoilerController",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "pellets-FuelMeter": "FuelMeter",
                },
            ),
            ComposedTwin.household(
                "household_wood_chips_building_sizer",
                {
                    "heating-Boiler": "ConventionalWoodChipBoiler",
                    "heating-Controller": "WoodChipBoilerController",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "wood_chips-FuelMeter": "FuelMeter",
                },
            ),
            ComposedTwin.household(
                "household_hydrogen_boiler_building_sizer",
                {
                    "heating-Boiler": "CondensingHydrogenBoiler",
                    "heating-Controller": "ModulatingBoilerController",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "hydrogen-GasMeter": "GasMeter",
                },
            ),
            ComposedTwin.household(
                "household_district_heating_building_sizer",
                {
                    "heating-Controller": "DistrictHeatingController",
                    "heating-Generator": "DistrictHeating",
                    "district_heat-FuelMeter": "FuelMeter",
                },
            ),
            ComposedTwin.household(
                "household_electric_heating_building_sizer",
                {
                    "heating-Controller": "ElectricHeatingController",
                    "heating-Heater": "ElectricHeating",
                },
            ),
            ComposedTwin(
                "household_heatpump_without_energy_manager",
                {
                    "heating-ControllerDHW": "HeatPumpControllerDHW",
                    "heating-ControllerSH": "MoreAdvancedHeatPumpHPLibControllerSH",
                    "heating-HeatPump": "MoreAdvancedHeatPumpHPLib",
                    "heating-Buffer": "SimpleHotWaterStorage",
                    "dhw-DHWStorage": "DHWStorage",
                    "pv-pv_system-PVSystem": "PVSystem",
                    "grid-ElectricityMeter": "ElectricityMeter",
                },
            ),
            ComposedTwin(
                "simple_air_conditioner_household_building_sizer",
                {
                    "cooling-SimpleAirConditioner": "SimpleAirConditioner",
                    "cooling-SimpleAirConditionerController": "SimpleAirConditionerController",
                    "grid-ElectricityMeter": "ElectricityMeter",
                },
            ),
        )
    }
)


#: The imports a composed file drops to lose its battery and energy manager, by key and expected assembly.
METERED_DIRECTLY_DROPPED_ASSEMBLIES: Mapping[str, str] = MappingProxyType(
    {"battery": "storage/battery", "control": "control/ems_self_consumption"}
)

#: The keys of the imports a composed file drops to lose its battery and energy manager.
METERED_DIRECTLY_DROPPED_IMPORTS: frozenset[str] = frozenset(METERED_DIRECTLY_DROPPED_ASSEMBLIES)


EntryT = TypeVar("EntryT", ComponentEntry, ImportEntry)


def _without_dropped_optional_bindings(entry: EntryT, dropped: AbstractSet[str]) -> EntryT:
    """Return one entry with its optional bindings to the dropped imports removed, other verbs kept."""
    verbs = entry.verbs
    kept = {
        port: partner
        for port, partner in verbs.optional_bind.items()
        if partner.split(".", 1)[0] not in dropped
    }
    if len(kept) == len(verbs.optional_bind):
        return entry
    return entry.model_copy(update={"verbs": verbs.model_copy(update={"optional_bind": kept})})


def metered_directly_shape(model: EnergySystemFile) -> EnergySystemFile:
    """Return a composed file with the battery and control imports and their optional bindings removed.

    Drops the imports ``battery`` and ``control`` and every ``optional-bind`` entry whose partner names one of
    them, in top-level, group and variant-option components alike, keeping every other binding verb and entry
    unchanged. The result is the house whose meter counts every device itself.

    Raises:
        ValueError: If the composed file does not declare both dropped imports under their expected assemblies,
            or if another import names either assembly, so a wrong file cannot pass as the metered shape.
    """
    missing = sorted(name for name in METERED_DIRECTLY_DROPPED_IMPORTS if name not in model.imports)
    if missing:
        raise ValueError(
            f"the composed file '{model.name}' has no {', '.join(missing)} import; the metered_directly shape "
            f"derives from a file declaring {', '.join(sorted(METERED_DIRECTLY_DROPPED_IMPORTS))}."
        )
    for name, expected_assembly in METERED_DIRECTLY_DROPPED_ASSEMBLIES.items():
        actual_assembly = model.imports[name].assembly
        if actual_assembly != expected_assembly:
            raise ValueError(
                f"the composed file '{model.name}' declares import '{name}' as assembly '{actual_assembly}', not "
                f"'{expected_assembly}'; the metered_directly shape derives only from the battery and EMS imports."
            )
    dropped_assemblies = frozenset(METERED_DIRECTLY_DROPPED_ASSEMBLIES.values())
    extra = sorted(
        name
        for name, entry in model.imports.items()
        if name not in METERED_DIRECTLY_DROPPED_IMPORTS and entry.assembly in dropped_assemblies
    )
    if extra:
        raise ValueError(
            f"the composed file '{model.name}' has extra battery or EMS import(s) {', '.join(extra)}; the "
            "metered_directly shape drops exactly 'battery' and 'control'."
        )
    dropped = METERED_DIRECTLY_DROPPED_IMPORTS
    return model.model_copy(
        update={
            "imports": {
                name: _without_dropped_optional_bindings(entry, dropped)
                for name, entry in model.imports.items()
                if name not in dropped
            },
            "components": {
                name: _without_dropped_optional_bindings(entry, dropped)
                for name, entry in model.components.items()
            },
            "groups": {
                name: group.model_copy(
                    update={
                        "components": {
                            component_name: _without_dropped_optional_bindings(entry, dropped)
                            for component_name, entry in group.components.items()
                        }
                    }
                )
                for name, group in model.groups.items()
            },
            "variants": {
                name: variant.model_copy(
                    update={
                        "options": {
                            option_name: option.model_copy(
                                update={
                                    "components": {
                                        component_name: _without_dropped_optional_bindings(entry, dropped)
                                        for component_name, entry in option.components.items()
                                    }
                                }
                            )
                            for option_name, option in variant.options.items()
                        }
                    }
                )
                for name, variant in model.variants.items()
            },
        }
    )


def rename_reference(text: str, mapping: Mapping[str, str]) -> str:
    """A component reference (``Name`` or ``Name.Output``) with its component renamed to the plain name."""
    component, dot, rest = text.partition(".")
    return mapping.get(component, component) + dot + rest


def rename_port_parts(text: str, mapping: Mapping[str, str]) -> str:
    """A derived port, column or KPI name with every member's port-name part renamed (``heating_HeatPump``).

    The longest part goes first, so a member whose port-name part begins another's never renames inside it.
    """
    for address in sorted(mapping, key=lambda name: (-len(name), name)):
        text = text.replace(NameSyntax.port_name_part(address), mapping[address])
    return text


def rename_column(column: str, mapping: Mapping[str, str]) -> str:
    """A result column, ``<component> - <output> [<unit>]``, with the component and its port-name parts renamed."""
    component, _, output = column.partition(" - ")
    return f"{rename_reference(component, mapping)} - {rename_port_parts(output, mapping)}"


def rename_address(address: KpiAddress, mapping: Mapping[str, str]) -> KpiAddress:
    """A composed run's KPI address as the house's golden reference addresses the same KPI.

    The name has its port-name parts renamed (``Priority for ElectricalInputPowerSHFromheating_HeatPump``). A source
    the map names becomes a site component of the plain name: no import, no path, no assembly. A site source is kept as it is.

    Raises:
        UnmappedMemberError: If the source is an assembly member (it has an address path) the map does not name; its
            KPI would otherwise be compared under the member's address and only show up as missing and new.
    """
    source = address.source
    if source is not None and source.name in mapping:
        source = KpiSource(name=mapping[source.name], member=mapping[source.name])
    elif source is not None and source.path:
        raise UnmappedMemberError(
            f"The KPI '{address.dotted}' is reported for the assembly member '{source.name}', which the rename map "
            f"gives no plain name; the map names {sorted(mapping)}."
        )
    return KpiAddress(
        building=address.building, tag=address.tag, name=rename_port_parts(address.name, mapping), source=source
    )

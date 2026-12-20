"""Turning one renovated house into one runnable energy-system file, and saying what landed where.

``translate`` is pure: a house in, a file and a report out, and no input beyond one base file on
disk. That is what makes it testable exhaustively and what lets the capability document run
hundreds of probes in a second.

It picks the base file from the renovated generator (:class:`BaseFiles`), swaps the three
components that are parameterised by an identifier rather than by a variant onto their named
constructors, writes the request's own numbers into the config blocks the bindings name, selects
the electricity-management variant, dumps the file with the format's own canonical emitter and
loads the dumped text back as a structural self-check.

Decision D-D is why there are no translator-owned base files: the recorded grouped twins in
``energy_systems/`` are the base files, as they stand. What they lack -- a night-setback group,
an air conditioner, an EMS without a battery, solar thermal on a third generator, a car -- is
``not_implemented_yet`` with a note, and base-file work starts after the MVP runs. "No
photovoltaics" is therefore not a missing group but a zero-power pin on the array every twin
carries, which is verified to run and produce nothing.

What may be written is deliberately narrow: configuration values, the arguments of a named
constructor, and the selection of a variant. Authoring an ``inputs`` item, a ``sizing_sources``
block or a component entry is forbidden, because those are the reviewed content of the base file
and a library that writes them has quietly become a second, untested system description.
:class:`DiffRule` is that rule as a check rather than as a promise, and it runs on every
translation.
"""

from dataclasses import dataclass, fields
from enum import Enum
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim import loadtypes as lt
from hisim.components.room_thermostat import RoomThermostatConfig
from hisim.components.weather.config import LocationEnum
from hisim.config import concrete
from hisim.energy_system.emitter import EnergySystemEmitter
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from hisim.energy_system.model import (
    ComponentEntry,
    ConstructorCall,
    EnergySystemFile,
    Group,
    Variant,
    VariantOption,
)
from hisim.renovisor import TRANSLATOR_VERSION
from hisim.renovisor.apply import AppliedPackage, GeneratorRatings, HousePaths, MeasureRegistry, OptionLine, RatingLine, SelectsNothing, apply
from hisim.renovisor.economics import EconomicContextBuilder, MeasureSubjects, RealizedTwin
from hisim.renovisor.emitters import DesignDay, EmitterDesignPoint, EmitterRating, HouseDesignCondition
from hisim.renovisor.constants import (
    BatteryLaw,
    BuildingDefaults,
    DesignTemperatures,
    OccupancyMode,
    PredefinedHousehold,
    RoofDefaults,
    StorageDefaults,
)
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.inventory import InventoryPaths, MissingFromContract
from hisim.renovisor.report import MappingReport
from hisim.renovisor.request import FaceRecords, House, InventorySchema, Measure, Request, SemanticChecks
from hisim.renovisor.tabula import ArchetypeEnvelope, BuildingCode
from hisim.renovisor.vocabulary import (
    HeatDistributionType,
    HeatGenerator,
    ReportStatus,
    RetrofitStatus,
    ThermalElement,
)
from hisim.renovisor.whitelist import TranslatorError, Unmapped, Whitelist
from hisim.loadtypes import HeatDistributionSystemType


class EditKind(str, Enum):
    """What kind of change one :class:`Edit` is.

    They are the three kinds the diff rule permits plus the document's own name and description,
    which carry no simulated meaning. The map page groups the YAML diff by them, and the diff
    check is written against the same list, so a fifth kind cannot appear in one without the
    other.
    """

    VARIANT_SELECTION = "VARIANT_SELECTION"
    GROUP_FLAG = "GROUP_FLAG"
    CONSTRUCTOR_SWAP = "CONSTRUCTOR_SWAP"
    CONFIG_VALUE = "CONFIG_VALUE"
    DOCUMENT = "DOCUMENT"


@dataclass(frozen=True)
class Edit:
    """One change the translator made, with what asked for it.

    Every edit carries its provenance because the mapping report and the map page both have to
    answer "why is this line different from the base file?", and the answer is always a request
    path or a translator default.

    Args:
        kind: Which of the permitted kinds of change this is.
        location: Where in the document it landed, dotted, e.g.
            ``components.Building.config.roof_u_value_in_watt_per_m2_per_kelvin``.
        value: The value written; ``None`` for a removal.
        source: The request path or the default that asked for it.
        note: One phrase a person can read.
    """

    kind: EditKind
    location: str
    value: Any
    source: str
    note: str


class TranslateError(TranslatorError):
    """A translation that produced a file the diff rule or the loader will not accept.

    It is a bug in this package, not in the request: exit 3 like every other translator error.
    """


class DocumentPaths:
    """The dotted spellings of the places in an energy-system document the translator touches.

    Spelled once so that an :class:`Edit`'s location, the diff check's messages and the map
    page's hunk annotations all name the same place the same way.
    """

    #: The top-level blocks.
    COMPONENTS: ClassVar[str] = "components"
    GROUPS: ClassVar[str] = "groups"
    VARIANTS: ClassVar[str] = "variants"

    #: The keys of one component entry.
    CONFIG: ClassVar[str] = "config"
    PRESET: ClassVar[str] = "preset"
    CONSTRUCTOR: ClassVar[str] = "constructor"

    #: The entry keys the translator must never touch: they are the base file's reviewed wiring.
    IMMUTABLE_ENTRY_KEYS: ClassVar[Tuple[str, ...]] = ("class", "inputs", "sizing_sources")

    @classmethod
    def config_field(cls, component: str, field_name: str) -> str:
        """Return the dotted location of one component's configuration field."""
        return f"{cls.COMPONENTS}.{component}.{cls.CONFIG}.{field_name}"

    @classmethod
    def constructor_of(cls, component: str) -> str:
        """Return the dotted location of one component's constructor call."""
        return f"{cls.COMPONENTS}.{component}.{cls.CONSTRUCTOR}"

    @classmethod
    def variant_selection(cls, variant: str) -> str:
        """Return the dotted location of one variant's selection."""
        return f"{cls.VARIANTS}.{variant}.selected"

    @classmethod
    def group_flag(cls, group: str) -> str:
        """Return the dotted location of one group's flag."""
        return f"{cls.GROUPS}.{group}.enabled"


class SystemEditor:
    """A loaded energy-system file, with the four kinds of permitted edit applied to a copy.

    The model is a frozen pydantic document, which is right for everything that reads it and
    awkward for the one stage that writes it, so this class keeps the mutable working copy in one
    place and rebuilds the frozen model once at the end. It also knows *where* a component lives —
    at the top level, inside a group, or inside one option of one variant — which is what lets the
    parametriser ask "does the selected file have a ``HeatDistributionController``?" without
    caring how the file is organised.

    Args:
        model: The base file as :func:`~hisim.energy_system.loader.load_energy_system` returned it.
    """

    def __init__(self, model: EnergySystemFile) -> None:
        """Take a mutable working copy of the document's three component containers."""
        self._model = model
        self._components: Dict[str, ComponentEntry] = dict(model.components)
        self._groups: Dict[str, Tuple[bool, Dict[str, ComponentEntry]]] = {
            name: (group.enabled, dict(group.components)) for name, group in model.groups.items()
        }
        self._variants: Dict[str, Tuple[str, Dict[str, Dict[str, ComponentEntry]]]] = {
            name: (
                variant.selected,
                {option: dict(body.components) for option, body in variant.options.items()},
            )
            for name, variant in model.variants.items()
        }
        self._name = model.name
        self._description = model.description

    def selected_component_names(self) -> Tuple[str, ...]:
        """Return the names of every component of the world the file currently selects, sorted.

        Returns:
            The top-level components, those of the enabled groups and those of the selected
            option of every variant.
        """
        return tuple(sorted(self._selected().keys()))

    def has(self, component: str) -> bool:
        """Return whether the currently selected world carries a component of that name."""
        return component in self._selected()

    def variant_names(self) -> Tuple[str, ...]:
        """Return the file's variant names, sorted."""
        return tuple(sorted(self._variants))

    def group_names(self) -> Tuple[str, ...]:
        """Return the file's group names, sorted."""
        return tuple(sorted(self._groups))

    def variant_selection(self, variant: str) -> str:
        """Return which option a variant currently selects.

        Args:
            variant: The variant's name.

        Returns:
            The selected option's name.

        Raises:
            KeyError: When the file has no such variant.
        """
        return self._variants[variant][0]

    def variant_options(self, variant: str) -> Tuple[str, ...]:
        """Return the option names of one variant, sorted.

        Raises:
            KeyError: When the file has no such variant.
        """
        return tuple(sorted(self._variants[variant][1]))

    def select_variant(self, variant: str, option: str) -> None:
        """Select one option of one variant.

        Args:
            variant: The variant's name.
            option: The option to select.

        Raises:
            KeyError: When the variant or the option does not exist; the parametriser turns that
                into a refusal naming the base file.
        """
        selected, options = self._variants[variant]
        del selected
        if option not in options:
            raise KeyError(option)
        self._variants[variant] = (option, options)

    def enable_group(self, group: str, enabled: bool) -> None:
        """Set one group's flag.

        Args:
            group: The group's name.
            enabled: Whether its components take part in the run.

        Raises:
            KeyError: When the file has no such group.
        """
        _, components = self._groups[group]
        self._groups[group] = (enabled, components)

    def entry(self, component: str) -> ComponentEntry:
        """Return the entry of one component of the selected world.

        Raises:
            KeyError: When the selected world has no component of that name.
        """
        return self._selected()[component]

    def set_config(self, component: str, field: str, value: Any) -> None:
        """Write one configuration value onto one component of the selected world.

        A value already present under that key is replaced; a new key is appended, which keeps
        the emitted order stable because the parametriser writes leaves in a fixed order.

        Args:
            component: The component's recorded key.
            field: The configuration field's HiSim name.
            value: The value, as the inventory carries it.

        Raises:
            KeyError: When the selected world has no component of that name.
        """
        entry = self._selected()[component]
        config = dict(entry.config)
        config[field] = value
        self._replace(component, entry.model_copy(update={"config": config}))

    def swap_constructor(
        self,
        component: str,
        constructor: str,
        arguments: Mapping[str, Any],
        removed_config_keys: Sequence[str],
    ) -> None:
        """Replace a component's preset by a named constructor and drop the keys it now supplies.

        Args:
            component: The component's recorded key.
            constructor: The constructor's name, e.g. ``"for_tabula_code"``.
            arguments: Its arguments, as plain values the file's codec can decode.
            removed_config_keys: Recorded ``config`` keys the constructor now supplies, which must
                not stay behind: a leftover value would override the constructor's own.

        Raises:
            KeyError: When the selected world has no component of that name.
        """
        entry = self._selected()[component]
        config = {key: value for key, value in entry.config.items() if key not in set(removed_config_keys)}
        self._replace(
            component,
            entry.model_copy(
                update={
                    "preset": None,
                    "constructor": ConstructorCall(name=constructor, arguments=dict(arguments)),
                    "config": config,
                }
            ),
        )

    def set_document(self, name: str, description: str) -> None:
        """Set the document's name and description, which carry no simulated meaning."""
        self._name = name
        self._description = description

    def build(self) -> EnergySystemFile:
        """Return the edited document as a frozen model again.

        Returns:
            A new :class:`~hisim.energy_system.model.EnergySystemFile`; the base model handed to
            the constructor is untouched.
        """
        return self._model.model_copy(
            update={
                "name": self._name,
                "description": self._description,
                "components": dict(self._components),
                "groups": {
                    name: Group(name=name, enabled=enabled, components=dict(components))
                    for name, (enabled, components) in self._groups.items()
                },
                "variants": {
                    name: Variant(
                        name=name,
                        selected=selected,
                        options={
                            option: VariantOption(name=option, components=dict(members))
                            for option, members in options.items()
                        },
                    )
                    for name, (selected, options) in self._variants.items()
                },
            }
        )

    def _selected(self) -> Dict[str, ComponentEntry]:
        """Return the components of the currently selected world, by name."""
        merged: Dict[str, ComponentEntry] = dict(self._components)
        for enabled, components in self._groups.values():
            if enabled:
                merged.update(components)
        for selected, options in self._variants.values():
            merged.update(options.get(selected, {}))
        return merged

    def _replace(self, component: str, entry: ComponentEntry) -> None:
        """Put an edited entry back wherever the component lives."""
        if component in self._components:
            self._components[component] = entry
            return
        for name, (enabled, components) in self._groups.items():
            if component in components:
                components[component] = entry
                self._groups[name] = (enabled, components)
                return
        for name, (selected, options) in self._variants.items():
            members = options.get(selected, {})
            if component in members:
                members[component] = entry
                options[selected] = members
                self._variants[name] = (selected, options)
                return
        raise KeyError(component)


class DiffRule:
    """The mechanical form of requirement R4: which differences a translated file may carry.

    It is written as a walk over two rendered documents rather than as a text diff because the
    question is structural — "did anything author an input item?" — and a text diff would answer
    it only as accurately as the formatting allows. The first difference that is not permitted
    raises, naming its place, so a bug in the parametriser reads as one sentence.
    """

    #: The top-level keys a translated document may differ in.
    MUTABLE_TOP_LEVEL_KEYS: ClassVar[Tuple[str, ...]] = ("name", "description")

    #: The entry keys a translated entry may differ in, for the three swapped components.
    SWAPPABLE_ENTRY_KEYS: ClassVar[Tuple[str, ...]] = ("preset", "constructor", "config")

    @classmethod
    def check(cls, base: Mapping[str, Any], translated: Mapping[str, Any]) -> None:
        """Compare two rendered documents and raise on the first forbidden difference.

        Args:
            base: The base file as :meth:`~hisim.energy_system.emitter.EnergySystemEmitter.
                to_document` renders it.
            translated: The translated file, rendered the same way.

        Raises:
            TranslateError: On the first difference requirement R4 does not permit.
        """
        cls._same_keys(base, translated, "the document's top level")
        for key in base:
            if key in cls.MUTABLE_TOP_LEVEL_KEYS:
                continue
            if key == DocumentPaths.COMPONENTS:
                cls._components(base[key], translated[key], DocumentPaths.COMPONENTS)
            elif key == DocumentPaths.GROUPS:
                cls._groups(base[key], translated[key])
            elif key == DocumentPaths.VARIANTS:
                cls._variants(base[key], translated[key])
            elif base[key] != translated[key]:
                raise TranslateError(f"the top-level key '{key}'")

    @classmethod
    def _components(
        cls, base: Mapping[str, Any], translated: Mapping[str, Any], location: str
    ) -> None:
        """Compare two component mappings: the same names, each entry differing only where allowed."""
        cls._same_keys(base, translated, location)
        for name in base:
            cls._entry(base[name], translated[name], f"{location}.{name}", name)

    @classmethod
    def _entry(
        cls, base: Mapping[str, Any], translated: Mapping[str, Any], location: str, name: str
    ) -> None:
        """Compare two rendered entries of one component."""
        swappable = name in ConstructorSwaps.component_keys()
        for key in sorted(set(base) | set(translated)):
            immutable = key in DocumentPaths.IMMUTABLE_ENTRY_KEYS
            if not immutable and key == DocumentPaths.CONFIG:
                continue
            if not immutable and key in cls.SWAPPABLE_ENTRY_KEYS and swappable:
                continue
            if base.get(key) != translated.get(key):
                raise TranslateError(f"'{location}.{key}'")

    @classmethod
    def _groups(cls, base: Mapping[str, Any], translated: Mapping[str, Any]) -> None:
        """Compare two group mappings: the same names, only the flags free to differ."""
        cls._same_keys(base, translated, DocumentPaths.GROUPS)
        for name in base:
            cls._components(
                base[name]["components"],
                translated[name]["components"],
                f"{DocumentPaths.GROUPS}.{name}.components",
            )

    @classmethod
    def _variants(cls, base: Mapping[str, Any], translated: Mapping[str, Any]) -> None:
        """Compare two variant mappings: the same names and options, only the selection free."""
        cls._same_keys(base, translated, DocumentPaths.VARIANTS)
        for name in base:
            options_location = f"{DocumentPaths.VARIANTS}.{name}.options"
            cls._same_keys(base[name]["options"], translated[name]["options"], options_location)
            for option in base[name]["options"]:
                cls._components(
                    base[name]["options"][option]["components"],
                    translated[name]["options"][option]["components"],
                    f"{options_location}.{option}.components",
                )

    @classmethod
    def _same_keys(cls, base: Mapping[str, Any], translated: Mapping[str, Any], location: str) -> None:
        """Raise when two mappings do not carry exactly the same keys."""
        added = sorted(set(translated) - set(base))
        removed = sorted(set(base) - set(translated))
        if added:
            raise TranslateError(f"{location}: it adds {', '.join(added)}")
        if removed:
            raise TranslateError(f"{location}: it removes {', '.join(removed)}")


class BaseFiles:
    """Which recorded grouped twin one heat generator runs, and what has to be re-typed in it.

    Decision D-D: the recorded ``energy_systems/household_*_building_sizer.grouped.energy_system.yaml``
    files are the base files, as they stand. Nine of the eleven are named here; the two the MVP
    never selects are the car twin, because an electric vehicle is ``not_implemented_yet``
    (decision D-C), and nothing else.

    Two generators run a twin whose boiler is of the other kind, which one config override fixes:
    ``conventional_gas_heating`` re-types the gas twin's condensing boiler as ``CONVENTIONAL``
    and ``condensing_oil_heating`` re-types the oil twin's conventional boiler as ``CONDENSING``.
    Every other generator that shares a twin with another is an approximation the whitelist
    carries a note for, not a config change.
    """

    #: Where the recorded files live, relative to the repository root.
    DIRECTORY: ClassVar[str] = "energy_systems"

    #: The suffix every recorded base file carries.
    SUFFIX: ClassVar[str] = ".energy_system.yaml"

    #: generator -> the twin it runs (§5.2 of the calculation-request specification). A generator
    #: the request validation refuses (``SemanticChecks.UNSUPPORTED_GENERATORS``, today
    #: ``solid_fuel_heating``) has no twin, since no translation ever meets it.
    BY_GENERATOR: ClassVar[Dict[HeatGenerator, str]] = {
        HeatGenerator.CONDENSING_GAS_HEATING: "household_gas_building_sizer.grouped",
        HeatGenerator.CONVENTIONAL_GAS_HEATING: "household_gas_building_sizer.grouped",
        HeatGenerator.CONVENTIONAL_LPG_HEATING: "household_gas_building_sizer.grouped",
        HeatGenerator.CONDENSING_LPG_HEATING: "household_gas_building_sizer.grouped",
        HeatGenerator.CONVENTIONAL_OIL_HEATING: "household_oil_building_sizer.grouped",
        HeatGenerator.CONDENSING_OIL_HEATING: "household_oil_building_sizer.grouped",
        HeatGenerator.HVO_HEATING: "household_oil_building_sizer.grouped",
        HeatGenerator.PELLET_HEATING: "household_pellets_building_sizer.grouped",
        HeatGenerator.BIOMASS_HEATING: "household_pellets_building_sizer.grouped",
        HeatGenerator.WOODCHIP_HEATING: "household_wood_chips_building_sizer.grouped",
        HeatGenerator.HYDROGEN_HEATING: "household_hydrogen_boiler_building_sizer.grouped",
        HeatGenerator.AIR_SOURCE_HEAT_PUMP: "household_heatpump_building_sizer.grouped",
        HeatGenerator.GROUND_SOURCE_HEAT_PUMP: "household_heatpump_building_sizer.grouped",
        HeatGenerator.HYBRID_HEAT_PUMP: "household_heatpump_building_sizer.grouped",
        HeatGenerator.ELECTRIC_HEATING: "household_electric_heating_building_sizer.grouped",
        HeatGenerator.DISTRICT_HEATING: "household_district_heating_building_sizer.grouped",
    }

    #: generator -> the twin that also wires a solar thermal collector, for the two that have one.
    WITH_SOLAR_THERMAL: ClassVar[Dict[HeatGenerator, str]] = {
        HeatGenerator.CONDENSING_GAS_HEATING: "household_gas_solar_thermal_building_sizer.grouped",
        HeatGenerator.CONVENTIONAL_GAS_HEATING: "household_gas_solar_thermal_building_sizer.grouped",
        HeatGenerator.AIR_SOURCE_HEAT_PUMP: "household_heatpump_solar_thermal_building_sizer.grouped",
    }

    #: generator -> the ``boiler_type`` its twin has to be re-typed to.
    BOILER_TYPE: ClassVar[Dict[HeatGenerator, str]] = {
        HeatGenerator.CONVENTIONAL_GAS_HEATING: "CONVENTIONAL",
        HeatGenerator.CONVENTIONAL_LPG_HEATING: "CONVENTIONAL",
        HeatGenerator.CONDENSING_OIL_HEATING: "CONDENSING",
    }

    #: twin stem -> the recorded key of its heat generator, which the config overrides address.
    GENERATOR_COMPONENT: ClassVar[Dict[str, str]] = {
        "household_gas_building_sizer.grouped": "CondensingGasBoiler",
        "household_gas_solar_thermal_building_sizer.grouped": "CondensingGasBoiler",
        "household_oil_building_sizer.grouped": "ConventionalOilBoiler",
        "household_pellets_building_sizer.grouped": "ConventionalPelletBoiler",
        "household_wood_chips_building_sizer.grouped": "ConventionalWoodChipBoiler",
        "household_hydrogen_boiler_building_sizer.grouped": "CondensingHydrogenBoiler",
        "household_heatpump_building_sizer.grouped": "MoreAdvancedHeatPumpHPLib",
        "household_heatpump_solar_thermal_building_sizer.grouped": "MoreAdvancedHeatPumpHPLib",
        "household_electric_heating_building_sizer.grouped": "ElectricHeating",
        "household_district_heating_building_sizer.grouped": "DistrictHeating",
    }

    #: The generators whose twin is a heat pump, which alone has a flow temperature to write.
    HEAT_PUMPS: ClassVar[Tuple[HeatGenerator, ...]] = HeatGenerator.heat_pumps()

    #: The generators whose twin is a ``GenericBoiler``, which alone takes a seasonal efficiency.
    BOILERS: ClassVar[Tuple[HeatGenerator, ...]] = HeatGenerator.boilers()

    @classmethod
    def select(cls, generator: HeatGenerator, with_solar_thermal: bool) -> str:
        """Return the file name of the twin one house runs.

        Args:
            generator: The renovated house's heat generator.
            with_solar_thermal: Whether the house has a solar thermal collector *and* the
                generator is one of the two the twins wire a collector for.

        Returns:
            The file name, without a directory.

        Raises:
            TranslatorError: If the generator has no twin, naming it. Either the request validation
                refuses it (``SemanticChecks.UNSUPPORTED_GENERATORS``) and the request reached the
                translator without :meth:`Request.parse`, or the vocabulary has grown a generator
                this table does not know.
        """
        if with_solar_thermal and generator in cls.WITH_SOLAR_THERMAL:
            return cls.WITH_SOLAR_THERMAL[generator] + cls.SUFFIX
        if generator not in cls.BY_GENERATOR:
            raise TranslatorError(SemanticChecks.missing_row_message(generator, "no base twin"))
        return cls.BY_GENERATOR[generator] + cls.SUFFIX

    @classmethod
    def stem(cls, file_name: str) -> str:
        """Return a file name without the format's suffix, for the generator lookup."""
        return file_name[: -len(cls.SUFFIX)] if file_name.endswith(cls.SUFFIX) else file_name

    @classmethod
    def generator_component(cls, file_name: str) -> str:
        """Return the recorded key of one twin's heat generator."""
        return cls.GENERATOR_COMPONENT[cls.stem(file_name)]

    @classmethod
    def has_solar_thermal_wiring(cls, generator: HeatGenerator) -> bool:
        """Return whether a recorded twin wires a solar thermal collector for this generator."""
        return generator in cls.WITH_SOLAR_THERMAL

    @classmethod
    def file_names(cls) -> Tuple[str, ...]:
        """Return the file name of every twin `select` can return, sorted, with or without solar thermal."""
        names = {stem + cls.SUFFIX for stem in cls.BY_GENERATOR.values()}
        names |= {stem + cls.SUFFIX for stem in cls.WITH_SOLAR_THERMAL.values()}
        return tuple(sorted(names))


@dataclass(frozen=True)
class ConstructorSwap:
    """One component whose recorded preset is replaced by a named constructor.

    Three components of every twin are parameterised by an identifier out of an open space -- a
    TABULA code, a weather station, a LoadProfileGenerator household -- rather than by a handful
    of variants, which is why HiSim gives each of them a named constructor and why a preset
    cannot express what a particular dwelling needs.

    Args:
        component_key: The recorded key in the twin, e.g. ``"Building"``.
        constructor: The constructor's name, e.g. ``"for_tabula_code"``.
        removed_config_keys: Recorded ``config`` keys the constructor now supplies, which are
            dropped so that a recorded value cannot override the value this dwelling needs.
    """

    component_key: str
    constructor: str
    removed_config_keys: Tuple[str, ...]


class ConstructorSwaps:
    """The three swaps, and what each of them removes.

    Held as data rather than as three methods so that the diff check can ask "is this component
    allowed to have had its preset swapped?" from the same list the swaps are performed from.
    """

    #: The building: its TABULA code, floor area, apartment count and reference temperature are
    #: constructor arguments. Removing the recorded ``weather_identity`` is the point of the
    #: swap: it is a sized field, so a recorded value pins it, and a building in Dublin carrying
    #: Aachen's weather identity keys its solar-gain cache on a climate it is not simulated in.
    BUILDING: ClassVar[ConstructorSwap] = ConstructorSwap(
        component_key="Building",
        constructor="for_tabula_code",
        removed_config_keys=("weather_identity", "number_of_apartments"),
    )

    #: The weather: the recorded entry carries a complete configuration naming Aachen's files,
    #: and the station's own constructor knows where every catalogue station's data lives, so
    #: the recorded location, path and reader all go. So does the recorded design temperature:
    #: Aachen's -7 °C in the config block overrode the country's design temperature the
    #: constructor is given, so every house was sized for -7 °C while the mapping report named
    #: the country's (bead hisim-renovisor-design-temperature-8e0f).
    WEATHER: ClassVar[ConstructorSwap] = ConstructorSwap(
        component_key="Weather",
        constructor="for_location",
        removed_config_keys=("location", "source_path", "data_source", "heating_reference_temperature_in_celsius"),
    )

    #: The occupancy: the recorded preset is one fixed household read in the local-generator
    #: mode, and the MVP writes the predefined CHR01 profile explicitly so that HiSim's own
    #: fallback chain is never entered (decision D-C).
    OCCUPANCY: ClassVar[ConstructorSwap] = ConstructorSwap(
        component_key="UTSPConnector",
        constructor="for_household",
        removed_config_keys=("data_acquisition_mode",),
    )

    #: All three, in the order they are applied.
    ALL: ClassVar[Tuple[ConstructorSwap, ...]] = (BUILDING, WEATHER, OCCUPANCY)

    @classmethod
    def component_keys(cls) -> Tuple[str, ...]:
        """Return the recorded keys of the three swapped components, sorted."""
        return tuple(sorted(swap.component_key for swap in cls.ALL))


class BatteryCapacityLaw:
    """How ``battery.days_to_cover`` becomes a capacity in kilowatt hours.

    Two things write that field: a request whose ``house.battery`` is sized by days, which the
    request schema still admits, and a ``battery_system`` measure that states neither a capacity nor
    a power (:attr:`~hisim.renovisor.constants.BatteryLaw.DAYS_TO_COVER_WHEN_UNSIZED`). A measure
    that states its capacity never comes here: since contract 882a8c1 the frontend converts days
    into a capacity before it sends anything.

    Decision D-C removed the invented per-resident table the frontend side's spec proposed: in
    the MVP every household runs the precomputed ``CHR01 Couple both at Work`` profile, so the
    daily electricity the battery is sized against is the daily electricity the simulation will
    actually consume. The profile is read once for a whole year at the run's own resolution and
    remembered on the class, because reading it is the most expensive thing this layer does and
    the answer does not depend on the request.

    Sizing over a fixed full year rather than over the requested period is deliberate: two runs
    of the same request with different ``--period`` values must not size two different
    batteries, and a winter week would size one for the worst fortnight of the year.
    """

    #: Watt seconds in a kilowatt hour, for turning a power profile into an energy.
    WATT_SECONDS_PER_KILOWATT_HOUR: ClassVar[float] = 3_600_000.0

    #: Days in the year the annual profile is divided by.
    DAYS_PER_YEAR: ClassVar[float] = 365.0

    #: The resolution and the year the profile is read at; the run's own (F-spec §2.3).
    SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    YEAR: ClassVar[int] = 2019

    #: The remembered daily electricity of the CHR01 profile, in kilowatt hours per day.
    _daily_kilowatt_hours: ClassVar[Optional[float]] = None

    @classmethod
    def daily_kilowatt_hours(cls) -> float:
        """Return the CHR01 household's mean daily electricity use, in kilowatt hours.

        Returns:
            The annual sum of the shipped profile divided by 365, computed once per process.
        """
        if cls._daily_kilowatt_hours is None:
            from hisim.components.loadprofilegenerator_utsp_connector import (
                LpgDataAcquisitionMode,
                UtspLpgConnector,
                UtspLpgConnectorConfig,
            )
            from hisim.simulationparameters import SimulationParameters
            from utspclient.helpers.lpgdata import Households

            parameters = SimulationParameters.full_year(
                year=cls.YEAR, seconds_per_timestep=cls.SECONDS_PER_TIMESTEP
            )
            config = UtspLpgConnectorConfig.for_household(
                ConstructorSwaps.OCCUPANCY.component_key,
                household=Households.CHR01_Couple_both_at_Work,
                data_acquisition_mode=LpgDataAcquisitionMode.USE_PREDEFINED_PROFILE,
            )
            watts = UtspLpgConnector.electricity_consumption_of(config, parameters)
            energy = sum(watts) * cls.SECONDS_PER_TIMESTEP / cls.WATT_SECONDS_PER_KILOWATT_HOUR
            cls._daily_kilowatt_hours = energy / cls.DAYS_PER_YEAR
        return cls._daily_kilowatt_hours

    @classmethod
    def capacity_of(cls, days_to_cover: int) -> Tuple[float, str]:
        """Return the battery capacity for a number of days, and the note explaining it.

        Args:
            days_to_cover: How many days of household electricity the battery should hold.

        Returns:
            ``(capacity in kilowatt hours, the arithmetic with its numbers)``.
        """
        daily = cls.daily_kilowatt_hours()
        capacity = days_to_cover * daily
        note = (
            f"{days_to_cover} day(s) x {daily:.4g} kWh/day, the annual electricity of the "
            f"precomputed {PredefinedHousehold.NAME} profile this run also simulates, divided by "
            f"{cls.DAYS_PER_YEAR:g}; the vehicle and heat-pump terms of the earlier law are "
            "dropped for the MVP"
        )
        return capacity, note


@dataclass(frozen=True)
class TranslatedSystem:
    """One twin with one renovated house written into it.

    Args:
        model: The edited document.
        base_file_name: The twin it came from.
        file_name: What the dumped file is called, ``renovisor_<hash>.energy_system.yaml``.
        yaml_text: The canonical text, byte-stable for one request.
        edits: Every change made, with its provenance.
        report: The mapping report, complete.
        economic_context: What the lifecycle cost engine has to be told about the dwelling that
            the simulation cannot tell it -- the existing-asset register, the envelope cost
            subjects and the applicant. ``run`` attaches it to the simulation parameters beside
            the economic parameters; ``None`` only for a translation built before the context
            existed, which nothing in the package does.
    """

    model: EnergySystemFile
    base_file_name: str
    file_name: str
    yaml_text: str
    edits: Tuple[Edit, ...]
    report: MappingReport
    economic_context: Optional[Any] = None

    def assert_only_permitted_edits(self, base: EnergySystemFile) -> None:
        """Raise when the translation changed something the diff rule does not permit."""
        DiffRule.check(
            EnergySystemEmitter.to_document(base), EnergySystemEmitter.to_document(self.model)
        )


class Targets:
    """The HiSim components and fields the translator writes, spelled once.

    This is the "Target" column of §3 of the calculation-request specification as data. Holding
    the strings here rather than at the call sites is what makes a HiSim rename a change in one
    place, and what lets the capability document name a measure's targets without running one.
    """

    #: The components every twin carries.
    BUILDING: ClassVar[str] = "Building"
    ROOM_THERMOSTAT: ClassVar[str] = "RoomThermostat"
    WEATHER: ClassVar[str] = "Weather"
    OCCUPANCY: ClassVar[str] = "UTSPConnector"
    PV: ClassVar[str] = "PVSystem"
    DHW_STORAGE: ClassVar[str] = "DHWStorage"

    #: The components only some twins carry.
    HEAT_DISTRIBUTION_CONTROLLER: ClassVar[str] = "HeatDistributionController"
    SOLAR_THERMAL: ClassVar[str] = "SolarThermalSystem"
    BATTERY: ClassVar[str] = "Battery"

    #: The variant every twin carries, and the two options the MVP selects between.
    ELECTRICITY_MANAGEMENT: ClassVar[str] = "electricity_management"
    WITH_BATTERY: ClassVar[str] = "ems_with_battery"
    METERED_DIRECTLY: ClassVar[str] = "metered_directly"

    #: Config fields, by their HiSim names.
    HEATING_SYSTEM: ClassVar[str] = "heating_system"
    SET_HEATING_TEMPERATURE: ClassVar[str] = "set_heating_temperature_in_celsius"
    POWER_IN_WATT: ClassVar[str] = "power_in_watt"
    AZIMUTH: ClassVar[str] = "azimuth"
    TILT: ClassVar[str] = "tilt"
    LOCATION: ClassVar[str] = "location"
    STORAGE_VOLUME: ClassVar[str] = "volume_heating_water_storage_in_liter"
    STORAGE_HEAT_TRANSFER: ClassVar[str] = "heat_transfer_coefficient_in_watt_per_m2_per_kelvin"
    BATTERY_CAPACITY: ClassVar[str] = "custom_battery_capacity_generic_in_kilowatt_hour"
    BATTERY_INVERTER: ClassVar[str] = "custom_pv_inverter_power_generic_in_watt"
    COLLECTOR_AREA: ClassVar[str] = "area_m2"
    FLOW_TEMPERATURE: ClassVar[str] = "flow_temperature_in_celsius"
    STANDARDIZED_SCOP_W35: ClassVar[str] = "standardized_scop_en14825_w35"
    STANDARDIZED_SCOP_W55: ClassVar[str] = "standardized_scop_en14825_w55"
    HEATING_ROD_POWER: ClassVar[str] = "heating_rod_rated_electrical_power_in_watt"
    #: The space-heating buffer every boiler and heat-pump twin carries, whose volume a stated
    #: ``storage_volume_in_liter`` pins.
    BUFFER_STORAGE: ClassVar[str] = "SimpleHotWaterStorage"
    #: The config field each generator class takes its rated thermal output in, which a stated
    #: ``power_in_watt`` or heat-pump output pins instead of the sizing law.
    RATED_POWER_BY_CLASS: ClassVar[Dict[str, str]] = {
        "GenericBoiler": "maximal_thermal_power_in_watt",
        "DistrictHeating": "connected_load_in_w",
        "ElectricHeating": "maximum_electric_power_w",
        "MoreAdvancedHeatPumpHPLib": "set_thermal_output_power_in_watt",
    }
    INSTALLATION_YEAR: ClassVar[str] = "installation_year"
    BOILER_TYPE: ClassVar[str] = "boiler_type"
    DOMESTIC_HOT_WATER: ClassVar[str] = "with_domestic_hot_water_preparation"

    #: The percentage a share of the roof is divided by to become a fraction.
    PERCENT: ClassVar[float] = 100.0

    @classmethod
    def element_u_value(cls, element: ThermalElement) -> str:
        """Return the ``Building`` config field carrying one element's U-value."""
        return f"{element.value}_u_value_in_watt_per_m2_per_kelvin"

    @classmethod
    def element_area(cls, element: ThermalElement) -> str:
        """Return the ``Building`` config field carrying one element's area."""
        return f"{element.value}_area_in_m2"

    @classmethod
    def describe(cls, component: str, field_name: str) -> str:
        """Return the ``Component.config.field`` string the mapping report carries as a target."""
        return f"{component}.config.{field_name}"

    @classmethod
    def describe_constructor(cls, component: str, constructor: str, argument: str) -> str:
        """Return the ``Component.constructor.name.argument`` string the report carries."""
        return f"{component}.constructor.{constructor}.{argument}"


class Translator:
    """Writes one renovated house into one recorded twin, and reports every leaf of the request.

    Args:
        base_files_directory: Where the recorded ``*.grouped.energy_system.yaml`` files live.
        whitelist: The parsed ``not_implemented_yet.yaml``; every leaf with no target is asked
            of it and a leaf it does not carry fails the build.
    """

    #: The name and description every translated document carries. Both are deterministic: two
    #: runs of the same request must produce the same bytes.
    NAME_TEMPLATE: ClassVar[str] = "renovisor_{hash}"
    DESCRIPTION_TEMPLATE: ClassVar[str] = (
        "RenoVisor translator {version} from base {base}"
    )

    #: The target the ``used`` lines of the economics-only leaves name. These leaves write no
    #: simulation component; they feed the economic context the engine evaluates.
    ECONOMICS_TARGET: ClassVar[str] = "the economic context the lifecycle engine evaluates"

    #: The path of the outside design temperature's line: a derived line, no request leaf (§4), in v1's
    #: spelling, the only name it has.
    DESIGN_TEMPERATURE_PATH: ClassVar[str] = "house.building.heating_reference_temperature_in_celsius"

    #: The note explaining the transmission adjustment factor a written U-value fixes.
    ADJUSTMENT_NOTE: ClassVar[str] = (
        "overriding this element's U-value also fixes its transmission adjustment factor "
        "(floor 0.5, others 1) instead of taking the TABULA row's"
    )

    #: The loaded base files by path, with the ``(mtime_ns, size)`` stamp each was loaded at, so a
    #: changed file is loaded again and replaces its old entry. Each caller receives a deep copy
    #: so no translation can share mutable nested configuration with another.
    _BASE_MODELS: ClassVar[Dict[str, Tuple[Tuple[int, int], EnergySystemFile]]] = {}

    def __init__(self, base_files_directory: Path, whitelist: Optional[Whitelist] = None) -> None:
        """Store the directory and the list; nothing is read until :meth:`translate`."""
        self._directory = Path(base_files_directory)
        self._whitelist = whitelist if whitelist is not None else Whitelist.load()

    def translate(self, request: Request, applied: AppliedPackage) -> TranslatedSystem:
        """Write one renovated house into its twin and return the file and the report.

        Args:
            request: The validated request, for the country, the content hash and the leaves the
                report has to account for.
            applied: What the package came to, from :func:`hisim.renovisor.apply.apply`.

        Returns:
            The translated system, its diff rule already asserted and its text already loaded
            back as a structural self-check.

        Raises:
            TranslatorError: When a request leaf has no target and ``not_implemented_yet.yaml``
                does not list it, when the diff rule is broken, or when the dumped text does not
                load. All three are exit 3.
        """
        # The house before any measure is written first: its heating load rates the emitters a
        # package without the emitter measure keeps (emitter spec D2), and its twin registers the
        # equipment the house already has. A request with no measure the package acts on is its own
        # base case, a measure matched at measure level in the whitelist acting on nothing.
        base_case = self._base_case_stages(request, applied.code) if applied.occurrences else None
        stages = self._run_stages(request, applied, base_case)
        base_file_name = stages.base_file_name
        editor = stages.editor
        report = stages.report
        edits = stages.edits

        content_hash = request.content_hash()
        name = self.NAME_TEMPLATE.format(hash=content_hash)
        editor.set_document(
            name,
            self.DESCRIPTION_TEMPLATE.format(version=TRANSLATOR_VERSION, base=base_file_name),
        )
        edits.append(
            Edit(
                kind=EditKind.DOCUMENT,
                location="name",
                value=name,
                source="the request's content hash",
                note="the file is named after what it contains, so two identical requests are one file",
            )
        )
        model = editor.build()
        text = dump_energy_system(model)
        file_name = f"{name}{BaseFiles.SUFFIX}"
        report.energy_system_file = file_name
        report.set_measures([line.to_json() for line in applied.measures])
        # The economic context is built from the *edited* model, because its envelope subjects are
        # sized in square metres of the building the run will actually simulate; the equipment the
        # house already has is sized from the twin of the house before the package.
        plan_twin = RealizedTwin.of(model)
        built = EconomicContextBuilder(
            request,
            applied,
            _building_config(model),
            generator_component=BaseFiles.generator_component(base_file_name),
            heating_reference_temperature_in_celsius=_design_temperature(model),
            baseline_twin=plan_twin if base_case is None else RealizedTwin.of(base_case.editor.build()),
            plan_twin=plan_twin,
        ).build()
        # Every measure the package acts on stands for a cost subject, or the result document would
        # have no row for it (renovisorissues #58).
        MeasureSubjects.assert_every_measure_has_subject(applied, built)
        report.set_subjects(built.subjects)
        report.set_unpriced_subjects(built.unpriced_subjects)
        report.set_costless_subjects(built.costless_subjects)
        report.set_subject_notes(built.subject_notes)
        report.set_replaces_subjects(built.replaces_subjects)
        for path, value, note in built.defaults:
            if not report.has(path):
                report.defaulted(path, value, note)
        for path, value, note in built.approximations:
            if not report.has(path):
                report.approximated(path, note, value=value)
        # A stated leaf the early accounting called used, which no figure of this package reads:
        # its line is replaced, so the report does not claim an effect it cannot have (hisim-glv7).
        for path, value, note in built.unread:
            report.approximated(path, note, value=value)
        translated = TranslatedSystem(
            model=model,
            base_file_name=base_file_name,
            file_name=file_name,
            yaml_text=text,
            edits=tuple(edits),
            report=report,
            economic_context=built.context,
        )
        translated.assert_only_permitted_edits(stages.base)
        self._self_check(text, file_name)
        report.assert_complete(request.document)
        return translated

    @classmethod
    def _load_base(cls, path: Path) -> EnergySystemFile:
        """Return the base energy-system file at *path*, loading it once per file stamp.

        The loaded model is frozen and the translator only reads the base; the copy handed out
        keeps nested configuration mappings independent between translations. A missing or
        unreadable file goes through ``load_energy_system`` so its ``EnergySystemFormatError``
        (EF-03) is the error the caller sees, not a raw ``stat`` OSError.
        """
        try:
            status = path.stat()
        except OSError:
            return load_energy_system(path).model_copy(deep=True)
        stamp = (status.st_mtime_ns, status.st_size)
        cached = cls._BASE_MODELS.get(str(path))
        if cached is None or cached[0] != stamp:
            cached = (stamp, load_energy_system(path))
            cls._BASE_MODELS[str(path)] = cached
        return cached[1].model_copy(deep=True)

    def _run_stages(
        self,
        request: Request,
        applied: AppliedPackage,
        base_case: Optional["_Stages"] = None,
    ) -> "_Stages":
        """Select the twin one house runs and write the house into it, reporting every leaf.

        The part of :meth:`translate` that decides the energy system, shared with
        :meth:`_base_case_stages`: everything after it -- the document name, the economic context,
        the self-checks -- is about the one file a calculation writes.

        Args:
            request: The validated request.
            applied: The house to write, with or without its package.
            base_case: The stages of the request's house before any measure, whose heating load
                rates the emitters a package keeps and whose water circuit, or its absence, decides
                whether the package's emitters are kept or new; ``None`` when *applied* acts on no
                measure and its house is its own base case.

        Returns:
            The recorded twin, the editor holding the written house, the report, the edit log, the
            house's heating load, whether the twin has a water circuit (``has_water_circuit``) and the
            house's heat generator.
        """
        house = House.from_dict(applied.house)
        raw = applied.house
        generator = house.heating.type_of_system
        with_solar_thermal = house.solar_thermal_system is not None and BaseFiles.has_solar_thermal_wiring(
            generator
        )
        base_file_name = BaseFiles.select(generator, with_solar_thermal)
        base = self._load_base(self._directory / base_file_name)
        editor = SystemEditor(base)
        report = MappingReport(request.schema_version, request.country.value)
        report.base_file = base_file_name
        # The economics-only leaves are covered before the stages run: the fail-loud stage below
        # accounts for every leftover leaf, and the builder that reads these leaves needs the
        # translated model, which only exists after it.
        for path, value, note in EconomicContextBuilder.stated_leaves(request.document):
            report.used(path, self.ECONOMICS_TARGET, value=value, note=note)
        self._cost_blocks(request, raw, report)
        edits: List[Edit] = []
        state = _TranslationState(
            request=request,
            applied=applied,
            house=house,
            raw=raw,
            base_file_name=base_file_name,
            editor=editor,
            report=report,
            edits=edits,
            whitelist=self._whitelist,
            base_case=base_case,
        )

        _envelope(state)
        _weather(state)
        state.design_condition = _design_condition(state)
        _occupancy(state)
        _heating(state)
        _hot_water(state)
        _comfort(state)
        _devices(state)
        _standing_ratings(state)
        _unstated_keys(state)
        _missing_from_contract(state)
        _unmodelled(state)
        return _Stages(
            base=base,
            base_file_name=base_file_name,
            editor=editor,
            report=report,
            edits=edits,
            heating_load_in_watt=state.design_condition.heating_load_in_watt,
            has_water_circuit=editor.has(Targets.HEAT_DISTRIBUTION_CONTROLLER),
            generator=generator,
        )

    def _base_case_stages(self, request: Request, code: BuildingCode) -> "_Stages":
        """The twin of the request's house as it stands, before any measure of its package.

        Four things read it. Its heating load rates the emitters a package without the emitter
        measure keeps (emitter spec D2): they were sized for this house, through the same building
        sizing as the package. Its generator's design-supply class is the design point those kept
        emitters keep (D12): a gas house's radiators stay 70/55 °C beside a planned heat pump.
        Whether it has a water circuit decides whether such a package keeps the base case's emitters
        or gets new ones: a directly electrically heated house has no emitters to keep, so a package
        that brings its first water circuit gets new emitters (owner decision 2026-12-05,
        ``EmitterOrigin.FIRST_WATER_CIRCUIT``). And the equipment the house
        already has -- its buffer, its cylinder, its emitters, its meters -- is registered at the
        size this twin gives it, which is not the plan twin's: a heat pump's twin buffers at fifty
        litres per kilowatt, an oil boiler's at twenty, and insulation shrinks the load every
        generator is sized from. It is the same twin the reference stage of a plan runs, written by
        the same stages, so the two stages register one and the same equipment. Nothing of it
        reaches the file or the report this calculation writes.

        Args:
            request: The validated request, whose ``house`` is written without its measures.
            code: The TABULA code the translation already selected for *request*.

        Returns:
            The stages of the unrenovated house: its edited twin, its heating load, whether it
            has a water circuit and its generator.
        """
        original = apply(request, (), self._whitelist, code=code)
        return self._run_stages(request, original)

    def _cost_blocks(self, request: Request, house: Mapping[str, Any], report: MappingReport) -> None:
        """Report every ``measures[i].cost`` block: used on an envelope measure, listed on any other.

        The fail-loud stage walks the house, not the package, so a block nobody reads would pass
        it silently. An envelope measure's block prices its cost subject; any other measure is
        priced from HiSim's cost database, and its block is asked of ``not_implemented_yet.yaml``
        like every other leaf the translator does not act on.

        Args:
            request: The validated request.
            house: The renovated house, which the list's conditions are evaluated on.
            report: The report being written.

        Raises:
            TranslatorError: When the list does not carry
                :attr:`~hisim.renovisor.economics.EconomicContextBuilder.UNREAD_COST_ITEM`.
        """
        for path, block, read in EconomicContextBuilder.cost_blocks(request.document):
            if read:
                report.used(path, self.ECONOMICS_TARGET, value=dict(block), note=EconomicContextBuilder.COST_USED_NOTE)
                continue
            entry = self._whitelist.require(Unmapped(EconomicContextBuilder.UNREAD_COST_ITEM), house)
            report.not_implemented_yet(path, entry.note, value=dict(block))

    @classmethod
    def _self_check(cls, text: str, file_name: str) -> None:
        """Load the dumped text back, so that a file HiSim will refuse never reaches a run.

        Raises:
            TranslateError: When the canonical text does not parse, which is a bug in this
                package rather than in the request.
        """
        try:
            load_energy_system(text)
        except Exception as error:  # pylint: disable=broad-except  # re-raised with its own code
            raise TranslateError(
                f"the translated {file_name} does not load back: {type(error).__name__}: {error}",
                "the self-check of §5.1 step 3 failed; the file was not written",
            ) from error


def _building_config(model: EnergySystemFile) -> Mapping[str, Any]:
    """Every ``Building`` configuration field of a translated model, however it is written.

    Two things read this. The envelope cost subjects are sized in square metres of the element
    they cover, and the areas live in the component's ``config`` block: the translator writes them
    from the request, and where the request stated none the archetype derives them, in which case
    the field is absent and the subject is sized with the Building's own scaled TABULA area
    (:class:`~hisim.renovisor.layers.SimulatedEnvelope`). The design
    heat load the existing generator is sized from needs the archetype itself — the TABULA code,
    the conditioned floor area and the apartment count — and those are *constructor arguments*
    after the ``for_tabula_code`` swap rather than config keys.

    Both halves are the same configuration seen through two spellings of the file format, so they
    are merged into one mapping here; a constructor argument wins, because it is what the
    constructor will put on the config the run is built with.

    Args:
        model: The edited energy-system document.

    Returns:
        The merged mapping, or ``{}`` when the model has no building.
    """
    entry = model.components.get(Targets.BUILDING) if isinstance(model.components, Mapping) else None
    return _config_with_constructor_args_of(entry)


def _config_with_constructor_args_of(entry: Optional[ComponentEntry]) -> Mapping[str, Any]:
    """Every configuration field of one entry: its config block merged with its constructor arguments.

    The entry-level half of :func:`_building_config`, which the stages read from the editor before the model is
    built. A constructor argument wins, because it is what the constructor will put on the config.

    Args:
        entry: The component entry, or ``None`` when the twin has none.

    Returns:
        The merged mapping, or ``{}`` for no entry.
    """
    if entry is None:
        return {}
    config = getattr(entry, "config", None)
    merged: Dict[str, Any] = dict(config) if isinstance(config, Mapping) else {}
    constructor = getattr(entry, "constructor", None)
    arguments = getattr(constructor, "arguments", None) if constructor is not None else None
    if isinstance(arguments, Mapping):
        merged.update(arguments)
    return merged


def _design_temperature(model: EnergySystemFile) -> Optional[float]:
    """The outside design temperature the translated ``Weather`` carries, or ``None``.

    The design condition belongs to the place the building stands in, so ``WeatherConfig`` states
    it and the building reads it through the sizing engine (decision D-21). Nothing has run yet
    when the economic context is built, so the value is taken from the weather's own constructor
    argument, which is where the translator wrote the country's reviewed design temperature.

    Args:
        model: The edited energy-system document.

    Returns:
        The temperature in degrees Celsius, or ``None`` when the model has no weather or the
        weather states none.
    """
    entry = model.components.get(Targets.WEATHER) if isinstance(model.components, Mapping) else None
    return _design_temperature_of(entry)


def _design_temperature_of(entry: Optional[ComponentEntry]) -> Optional[float]:
    """The outside design temperature one ``Weather`` entry's constructor carries, or ``None``.

    The entry-level half of :func:`_design_temperature`, which the stages read from the editor.

    Args:
        entry: The ``Weather`` entry, or ``None`` when the twin has none.

    Returns:
        The temperature in degrees Celsius, or ``None`` when the entry states none.
    """
    constructor = getattr(entry, "constructor", None) if entry is not None else None
    arguments = getattr(constructor, "arguments", None) if constructor is not None else None
    if not isinstance(arguments, Mapping):
        return None
    value = arguments.get("heating_reference_temperature_in_celsius")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


@dataclass
class _Stages:
    """What :meth:`Translator._run_stages` leaves behind: the twin chosen and the house written.

    Args:
        base: The recorded twin as it was loaded, for the diff rule.
        base_file_name: Its file name.
        editor: The working copy the stages wrote the house into.
        report: The mapping report the stages filled in.
        edits: The log of changes the stages made.
        heating_load_in_watt: The heating load of the house written, in W, as its building sizes it.
        has_water_circuit: Whether the twin has a heat distribution controller, which a directly
            electrically heated house's twin has not.
        generator: The heat generator of the house written, whose design-supply class the emitters
            a package keeps from it are designed for (emitter spec D12).
    """

    base: EnergySystemFile
    base_file_name: str
    editor: SystemEditor
    report: MappingReport
    edits: List[Edit]
    heating_load_in_watt: float
    has_water_circuit: bool
    generator: HeatGenerator


@dataclass
class _TranslationState:
    """Everything one translation carries between its seven stages.

    A private dataclass rather than seven arguments on seven methods: the stages all read the
    same house and all write into the same editor, the same report and the same edit log, and
    threading them by hand made the signatures longer than the bodies.

    Args:
        request: The validated request.
        applied: What the package came to.
        house: The renovated house, typed.
        raw: The renovated house as plain dictionaries, which every ``when`` is evaluated on.
        base_file_name: The twin being written into.
        editor: The working copy of it.
        report: The mapping report being filled in.
        edits: The log of changes, appended to.
        whitelist: The list every unmapped leaf is asked of.
        design_condition: The house's heating load and room set temperature, set once the
            envelope and the weather are written.
        base_case: The stages of the house before any measure, whose heating load rates the
            emitters a package keeps; ``None`` when the request has no acted-on measures and its
            house is its own base case.
        design_day: The emitters on the design day, set by the heat distribution stage when the
            twin has a water circuit; the heat pump is rated at their supply.
    """

    request: Request
    applied: AppliedPackage
    house: House
    raw: Mapping[str, Any]
    base_file_name: str
    editor: SystemEditor
    report: MappingReport
    edits: List[Edit]
    whitelist: Whitelist
    design_condition: Optional[HouseDesignCondition] = None
    base_case: Optional[_Stages] = None
    design_day: Optional[DesignDay] = None

    def write(self, component: str, field_name: str, value: Any, source: str, note: str) -> bool:
        """Write one config value, log the edit and say whether the twin carries the component.

        Args:
            component: The recorded key of the component.
            field_name: The config field's HiSim name.
            value: The value to write.
            source: The request path or default that asked for it.
            note: One phrase a person can read.

        Returns:
            ``True`` when the value landed; ``False`` when the selected twin has no such
            component, which the caller turns into a whitelist question.
        """
        if not self.editor.has(component):
            return False
        self.editor.set_config(component, field_name, value)
        self.edits.append(
            Edit(
                kind=EditKind.CONFIG_VALUE,
                location=DocumentPaths.config_field(component, field_name),
                value=value,
                source=source,
                note=note,
            )
        )
        return True

    def swap(self, swap: ConstructorSwap, arguments: Mapping[str, Any], source: str, note: str) -> bool:
        """Replace one component's preset by its named constructor and log the edit."""
        if not self.editor.has(swap.component_key):
            return False
        self.editor.swap_constructor(
            swap.component_key, swap.constructor, arguments, swap.removed_config_keys
        )
        self.edits.append(
            Edit(
                kind=EditKind.CONSTRUCTOR_SWAP,
                location=DocumentPaths.constructor_of(swap.component_key),
                value=dict(arguments),
                source=source,
                note=note,
            )
        )
        return True

    def select(self, variant: str, option: str, source: str, note: str) -> None:
        """Select one variant option and log the edit."""
        self.editor.select_variant(variant, option)
        self.edits.append(
            Edit(
                kind=EditKind.VARIANT_SELECTION,
                location=DocumentPaths.variant_selection(variant),
                value=option,
                source=source,
                note=note,
            )
        )

    def listed(self, path: str, value: Any = None) -> None:
        """Report one request leaf as accepted and acted on by nothing, with its list note.

        A ``path:`` entry of ``not_implemented_yet.yaml`` is asked first. A leaf of a stage-0
        occurrence is then asked as the measure item it stands for (route E: the building's
        occurrence and a planned one take the same entries), with its value where it is a scalar:
        ``…already_performed_measures.ventilation_system.type_of_system = mechanical_extract`` is the
        item ``ventilation_system.type_of_system=mechanical_extract``.

        Raises:
            TranslatorError: When the list carries the leaf under neither, which fails the
                translator's build rather than the user's request (rule 6).
        """
        entry = self.whitelist.match(Unmapped(path, value), self.raw)
        item = InventoryPaths.measure_item(path)
        if entry is None and item is not None:
            scalar = value is not None and not isinstance(value, (Mapping, list))
            entry = self.whitelist.match(Unmapped.measure(f"{item}={value}" if scalar else item, value), self.raw)
        if entry is None:
            entry = self.whitelist.require(Unmapped(path, value), self.raw)
        self.report.not_implemented_yet(path, entry.note, value=value)

    def planned(self, measure_id: str) -> Optional[Measure]:
        """Return the package's measure of *measure_id* when translation acted on it, else ``None``.

        A measure matched at measure level in the whitelist is declared by the request but acted on
        by nothing, so it installs and replaces nothing.
        """
        if measure_id not in MeasureSubjects.acted_on(self.applied):
            return None
        return next((measure for measure in self.applied.occurrences if measure.id == measure_id), None)

    def present(self, path: str) -> bool:
        """Return whether the *request* carried one leaf, by its request path.

        The report has to account for what the request sent, so a leaf a measure added is not
        reported as a request leaf and a leaf a measure removed still is.
        """
        return _contains(self.request.document, path)

    def stated(self, path: str) -> Any:
        """Return the value the request states at one path, or ``None`` when it states none."""
        return _leaf_value(self.request.document, path)


def _envelope(state: _TranslationState) -> None:
    """Write the building: its TABULA archetype, its five elements and its room set point.

    The archetype is a constructor swap rather than a config override because a TABULA code is
    an identifier out of a space of hundreds, and because the swap is what drops the recorded
    ``weather_identity`` that would otherwise pin a Dublin building to Aachen's solar gains. The
    code carries the variant ``retrofit_status`` selects, so the swap is also what gives the house
    its row's air infiltration and thermal-bridge surcharge.
    """
    building = state.house.building
    code = state.applied.code
    archetype = state.applied.archetype
    arguments: Dict[str, Any] = {
        "building_code": code.code,
        "absolute_conditioned_floor_area_in_m2": building.absolute_conditioned_floor_area_in_m2,
        "number_of_apartments": BuildingDefaults.NUMBER_OF_APARTMENTS,
    }
    state.swap(
        ConstructorSwaps.BUILDING,
        arguments,
        source=InventoryPaths.GENERAL,
        note=(
            f"the recorded preset became for_tabula_code({code.code}); the recorded "
            "weather_identity was removed so its sizing law recomputes it"
        ),
    )
    _report_archetype(state, code)
    _report_variant(state, code, archetype)
    for element in ThermalElement:
        _element(state, element, archetype)
    _cavity_width(state)
    _set_point(state)


def _heating_set_point_of_twin(editor: SystemEditor) -> Tuple[Any, bool]:
    """Return the heating set point the twin's room thermostat runs with, in °C, and whether the twin records it.

    The value is the one the editor holds now: after :func:`_set_point` has run, a heating setpoint the request
    states has been written there, so every later stage reads the same number. A thermostat that records none runs
    with the ``RoomThermostatConfig`` default. For example, a twin whose thermostat records 20.0 gives ``(20.0, True)``.

    Args:
        editor: The twin being translated.

    Returns:
        The set point, and ``True`` when the twin's thermostat entry states it.

    Raises:
        TranslatorError: If the twin has no ``RoomThermostat``; every base twin carries one.
    """
    if not editor.has(Targets.ROOM_THERMOSTAT):
        raise TranslatorError(
            f"The translated twin has no {Targets.ROOM_THERMOSTAT}, so nothing owns {Targets.SET_HEATING_TEMPERATURE}."
        )
    recorded = _config_with_constructor_args_of(editor.entry(Targets.ROOM_THERMOSTAT)).get(Targets.SET_HEATING_TEMPERATURE)
    if recorded is not None:
        return recorded, True
    return next(entry.default for entry in fields(RoomThermostatConfig) if entry.name == Targets.SET_HEATING_TEMPERATURE), False


def _cavity_width(state: _TranslationState) -> None:
    """Report the facade's cavity width ``used`` where a planned cavity fill filled it.

    A cavity fill states no thickness (contract ``7df3b02``): it is the width times ``fill_extent_in_percent`` / 100, the whole width without one
    (:meth:`MeasureRegistry._cavity_fill_of`), so the width reaches the facade's U-value through the
    layer. Without such a fill the width is on the list: the building's own fill is not applied to the
    facade (hisim-route-e-existing-layers-8b5d). Example: a 60 mm cavity and a planned fill of
    ``fill_extent_in_percent: 50`` write a 30 mm layer, and the width's line is ``used``, value 60.
    """
    path = f"{InventoryPaths.ENVELOPE}.facade.cavity_width_in_mm"
    width = state.stated(path)
    filled = any(layer.measure_id == "cavity_wall_insulation" and layer.thickness_defaulted for layer in state.applied.layers)
    if width is None or not filled:
        return
    state.report.used(
        path, Targets.describe(Targets.BUILDING, Targets.element_u_value(ThermalElement.FACADE)), value=width,
        note="a planned cavity fill is this width times its fill_extent_in_percent / 100, the whole width without one",
    )


def _set_point(state: _TranslationState) -> None:
    """Write the heating setpoint the house states on the room thermostat, or report the thermostat's own.

    The inventory's ``temperature_setpoints`` may state no heating setpoint (``{}``): the
    typology's heating setpoint then stands in (§3.3.6), which in HiSim is the twin's recorded
    ``RoomThermostat`` value, left unwritten, or the ``RoomThermostatConfig`` default where the
    twin records none. The ``defaulted`` line names whichever of the two the run simulates.
    """
    path = InventoryPaths.occurrence_option(*SemanticChecks.ROOM_TEMPERATURE_MEASURE)
    target = Targets.describe(Targets.ROOM_THERMOSTAT, Targets.SET_HEATING_TEMPERATURE)
    stated = state.house.building.set_heating_temperature_in_celsius
    if stated is None:
        kept_in_celsius, recorded = _heating_set_point_of_twin(state.editor)
        state.report.defaulted(
            path,
            kept_in_celsius,
            note=(
                "absent from the request; the room thermostat's own heating setpoint stands, the typology's in HiSim"
                if recorded
                else "absent from the request, and the twin records no heating setpoint; the RoomThermostatConfig "
                "default stands"
            ),
            target=target,
        )
        return
    state.write(
        Targets.ROOM_THERMOSTAT,
        Targets.SET_HEATING_TEMPERATURE,
        stated,
        source=path,
        note="the room set point the room thermostat owns and publishes",
    )
    if state.present(path):
        state.report.used(path, target, value=stated)
    else:
        state.report.defaulted(path, stated, note="absent from the request; the temperature_setpoints measure wrote it", target=target)


def _report_archetype(state: _TranslationState, code: BuildingCode) -> None:
    """Report the leaves the TABULA code was derived from, the floor area and the apartment count."""
    target = Targets.describe_constructor(Targets.BUILDING, "for_tabula_code", "building_code")
    status = ReportStatus.APPROXIMATED if code.is_approximated() else ReportStatus.USED
    note = "; ".join(code.notes) if code.notes else None
    for path in (InventoryPaths.TABULA_BUILDING_TYPE, InventoryPaths.CONSTRUCTION_YEAR):
        state.report.field(path, status, target=target, value=code.code, note=note)
    state.report.used(
        InventoryPaths.CONDITIONED_FLOOR_AREA,
        Targets.describe_constructor(Targets.BUILDING, "for_tabula_code", "absolute_conditioned_floor_area_in_m2"),
        value=state.house.building.absolute_conditioned_floor_area_in_m2,
        note="it scales every area of the TABULA row",
    )
    if state.present(InventoryPaths.NUMBER_OF_APARTMENTS):
        state.listed(InventoryPaths.NUMBER_OF_APARTMENTS, state.stated(InventoryPaths.NUMBER_OF_APARTMENTS))
        return
    state.report.defaulted(
        InventoryPaths.NUMBER_OF_APARTMENTS,
        BuildingDefaults.NUMBER_OF_APARTMENTS,
        note="the translator simulates one dwelling for every building type, the AB archetype included",
        target=Targets.describe_constructor(Targets.BUILDING, "for_tabula_code", "number_of_apartments"),
    )


def _report_variant(state: _TranslationState, code: BuildingCode, archetype: ArchetypeEnvelope) -> None:
    """Report ``retrofit_status``: the TABULA variant it selected, and what that row does whatever the U-values.

    The variant is a whole row (§3.3.2): besides the U-values of the elements the inventory leaves
    out, the ``Building`` reads the row's air infiltration and thermal-bridge surcharge, which no
    request field sets. The line names both, with the variant they came from, so a reader sees
    why two requests with the same U-values but different statuses simulate different houses.
    """
    path = InventoryPaths.RETROFIT_STATUS
    target = Targets.describe_constructor(Targets.BUILDING, "for_tabula_code", "building_code")
    row = (
        f"{code.code}, whose air infiltration {archetype.air_infiltration_rate_per_hour:g} 1/h "
        f"(n_air_infiltration) and thermal-bridge surcharge "
        f"{archetype.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin:g} W/(m2K) (delta_U_ThermalBridging) the "
        "Building reads whatever U-values the request states"
    )
    stated = state.house.building.retrofit_status
    if stated is not None:
        if code.variant_note is not None:
            state.report.approximated(path, f"{code.variant_note}: {row}", target=target, value=stated.value)
        else:
            state.report.used(path, target, value=stated.value, note=f"selects variant {code.variant}: {row}")
        return
    note = f"absent from the request, so {RetrofitStatus.UNRENOVATED.value}: variant {code.variant}, {row}"
    status = code.retrofit_status
    state.report.defaulted(path, status.value if status is not None else code.variant, note=note, target=target)


def _element(state: _TranslationState, element: ThermalElement, archetype: ArchetypeEnvelope) -> None:
    """Write one envelope element's U-value and area, and report both plus its extra fields.

    A U-value the renovated house carries -- the request's, or one a measure wrote -- is written
    and fixes the element's transmission adjustment factor. One it does not carry leaves the config
    field unset, so the ``Building`` keeps the TABULA row's U-value and adjustment factor; the
    line names the value it will use, as the ``Building`` computes it (:class:`ArchetypeEnvelope`).
    The windows' and the doors' U-value, panes, frame and coating are options of their
    occurrences, ``windows`` and ``external_doors`` (:meth:`InventoryPaths.element_field`).
    """
    block = state.house.element(element.value)
    u_path = InventoryPaths.element_field(element, "u_value_in_watt_per_m2_per_kelvin")
    u_target = Targets.describe(Targets.BUILDING, Targets.element_u_value(element))
    layer_note = state.applied.element_note(element)
    row = archetype.elements[element]
    factor = (
        f"the row's transmission adjustment factor {row.adjustment_factor:g}"
        if row.adjustment_factor_from_row
        else f"HiSim's fixed transmission adjustment factor {row.adjustment_factor:g}"
    )
    row_note = (
        f"the TABULA row {archetype.code}'s {row.u_value_in_watt_per_m2_per_kelvin:g} W/(m2K) ({row.origin}), "
        f"with {factor}"
    )
    switch = (
        f"the factor switches from the row's {row.adjustment_factor:g} to the fixed {row.fixed_adjustment_factor:g}"
        if row.adjustment_factor_from_row
        else f"the factor stays HiSim's fixed {row.fixed_adjustment_factor:g}"
    )
    if block.u_value_in_watt_per_m2_per_kelvin is not None:
        state.write(
            Targets.BUILDING,
            Targets.element_u_value(element),
            block.u_value_in_watt_per_m2_per_kelvin,
            source=u_path,
            note=Translator.ADJUSTMENT_NOTE,
        )
        note = f"{layer_note}; {Translator.ADJUSTMENT_NOTE}" if layer_note else Translator.ADJUSTMENT_NOTE
        if state.stated(u_path) is not None:
            state.report.used(u_path, u_target, value=block.u_value_in_watt_per_m2_per_kelvin, note=note)
        else:
            written = layer_note if layer_note else "a measure of the package wrote it"
            state.report.defaulted(
                u_path,
                block.u_value_in_watt_per_m2_per_kelvin,
                note=(
                    f"absent from the request, where the Building would keep {row_note}; {written}; "
                    f"{Translator.ADJUSTMENT_NOTE}: {switch}"
                ),
                target=u_target,
            )
    else:
        state.report.defaulted(
            u_path,
            row.u_value_in_watt_per_m2_per_kelvin,
            note=f"absent from the request; the Building keeps {row_note}",
            target=Targets.describe_constructor(Targets.BUILDING, "for_tabula_code", "building_code"),
        )
    area_path = InventoryPaths.element_field(element, "area_in_m2")
    if block.area_in_m2 is not None:
        state.write(
            Targets.BUILDING,
            Targets.element_area(element),
            block.area_in_m2,
            source=area_path,
            note="the request's own area, instead of the TABULA row's scaled one",
        )
        state.report.used(
            area_path,
            Targets.describe(Targets.BUILDING, Targets.element_area(element)),
            value=block.area_in_m2,
        )
    else:
        state.report.defaulted(
            area_path,
            "TABULA",
            note=(
                "absent from the request; the archetype's own area, scaled to the conditioned "
                "floor area, is used"
            ),
        )
    if element in InventoryPaths.OPENING_OCCURRENCES:
        for name in ("frame_material", "glazing_panes", "low_emissivity_coating"):
            path = InventoryPaths.element_field(element, name)
            if state.present(path):
                state.listed(path, state.stated(path))
    if element is ThermalElement.ROOF:
        shape_path = InventoryPaths.ROOF_SHAPE
        shape = block.shape.value if block.shape is not None else RoofDefaults.SHAPE
        if block.shape is not None:
            state.report.used(
                shape_path,
                Targets.describe(Targets.PV, Targets.TILT),
                value=RoofDefaults.TILT_BY_ROOF_SHAPE[shape],
                note="the roof's shape sets the tilt of anything mounted on it",
            )
        else:
            state.report.defaulted(
                shape_path,
                RoofDefaults.SHAPE,
                note="absent from the request; a pitched roof is assumed, which sets the tilt",
            )


def _weather(state: _TranslationState) -> None:
    """Point the weather at the dwelling's own country, and label the array with it too.

    The recorded entry carries a complete configuration naming Aachen's files and Aachen's -7 °C
    design temperature; the station's own constructor knows where every catalogue station's data
    lives and takes the country's design temperature as an argument, so the recorded location,
    path, reader and design temperature all go. The photovoltaic array carries the same name as a
    label, which is written so that a Dublin array does not read ``AACHEN`` in the file that ran.
    """
    country = state.request.country.value
    if country not in LocationEnum.__members__:
        raise TranslateError(
            f"no weather station of LocationEnum is named '{country}'",
            "the request validation and HiSim's station catalogue disagree, which the request "
            "validation should have caught",
        )
    design_temperature = DesignTemperatures.BY_COUNTRY.get(country)
    if design_temperature is None:
        raise TranslateError(
            f"no reviewed outside design temperature for country '{country}'",
            "Weather.for_location requires one since the weather owns that sizing fact (HiSim #771); add the "
            "country to DesignTemperatures.BY_COUNTRY with its source rather than sizing for Aachen's -7 °C",
        )
    state.swap(
        ConstructorSwaps.WEATHER,
        {"location": country, "heating_reference_temperature_in_celsius": design_temperature},
        source=InventoryPaths.COUNTRY,
        note=(
            f"the recorded Aachen configuration became for_location({country}); its location, "
            "source_path, data_source and heating_reference_temperature_in_celsius were removed"
        ),
    )
    state.write(
        Targets.PV,
        Targets.LOCATION,
        country,
        source=InventoryPaths.COUNTRY,
        note="the array's own label, which the recorded file carried as AACHEN",
    )
    state.report.defaulted(
        Translator.DESIGN_TEMPERATURE_PATH,
        design_temperature,
        note=(
            f"not a request field: the reviewed outside design temperature of {country} (DesignTemperatures.BY_COUNTRY, "
            "to be reviewed), handed to the weather, which owns that sizing fact and hands it to the building"
        ),
        target=Targets.describe_constructor(
            Targets.WEATHER, "for_location", "heating_reference_temperature_in_celsius"
        ),
    )
    state.report.used(
        InventoryPaths.COUNTRY,
        Targets.describe_constructor(Targets.WEATHER, "for_location", "location"),
        value=country,
        note="one weather station per country; the NSRDB 15-minute data set of 2019",
    )


def _design_condition(state: _TranslationState) -> HouseDesignCondition:
    """Return the heating load and the room set temperature of the house the stages have written so far.

    It runs once the envelope and the weather are written, from the editor's ``Building`` and ``Weather`` entries,
    through the same ``BuildingInformation`` the run's building sizes everything with
    (:meth:`~hisim.renovisor.emitters.HouseDesignCondition.of`). The house of the base case is written by the same
    stages, so its load and the package's come from one building sizing (emitter spec D2).

    Raises:
        TranslateError: When the written twin states no design temperature on its weather, which the weather
            stage always writes.
    """
    temperature = _design_temperature_of(state.editor.entry(Targets.WEATHER))
    if temperature is None:
        raise TranslateError(
            "the translated weather states no heating_reference_temperature_in_celsius",
            "the weather stage writes the country's design temperature before the house's heating load is computed",
        )
    return HouseDesignCondition.of(
        _config_with_constructor_args_of(state.editor.entry(Targets.BUILDING)),
        temperature,
        room_set_temperature_in_celsius=float(_heating_set_point_of_twin(state.editor)[0]),
    )


def _occupancy(state: _TranslationState) -> None:
    """Write the one household the MVP image ships a profile for, explicitly (decision D-C).

    Explicitly, and never by leaving the recorded preset in place, because the connector's own
    ``USE_UTSP -> USE_LOCAL_LPG -> USE_PREDEFINED_PROFILE`` fallback chain would otherwise
    decide which household was simulated. Writing the mode and the household together means the
    file says what ran.
    """
    state.swap(
        ConstructorSwaps.OCCUPANCY,
        {
            "household": PredefinedHousehold.reference(),
            "data_acquisition_mode": OccupancyMode.PREDEFINED_CHR01.acquisition_mode,
        },
        source="the MVP occupancy mode",
        note=(
            f"every household is simulated as the precomputed {PredefinedHousehold.NAME} profile "
            "until the LoadProfileGenerator is in the image"
        ),
    )
    if state.present(InventoryPaths.RESIDENTS):
        state.listed(InventoryPaths.RESIDENTS, state.house.occupancy.number_of_residents)


def _heating(state: _TranslationState) -> None:
    """Report the generator that selected the twin, and write what the twin can still be told.

    The line describes the generator simulated, the building's or the one the package installs. A
    value the list carries (a ground-source or hybrid heat pump, LPG, HVO, a storage heater written
    as direct electric heating) is asked of it as the measure item it is, so the building's
    generator and a planned one take one entry (route E).
    """
    generator = state.house.heating.type_of_system
    heating = state.house.heating
    path = InventoryPaths.occurrence_option(*SemanticChecks.HEATING_MEASURE)
    word = _catalogue_word(state, "heating_system", "type_of_system", generator.value)
    entry = state.whitelist.match(Unmapped.measure(f"heating_system.type_of_system={word}", word), state.raw)
    if entry is not None:
        state.report.not_implemented_yet(path, entry.note, value=word)
    else:
        approximated = _generator_note(state, generator)
        if approximated is not None:
            state.report.approximated(path, approximated, target=state.base_file_name, value=word)
        else:
            state.report.used(path, state.base_file_name, value=word, note=_generator_assumption(generator))
    boiler_type = BaseFiles.BOILER_TYPE.get(generator)
    if boiler_type is not None:
        state.write(
            BaseFiles.generator_component(state.base_file_name),
            Targets.BOILER_TYPE,
            boiler_type,
            source=path,
            note=f"the twin's boiler is re-typed as {boiler_type} for this generator",
        )
    _heat_distribution(state, generator)
    _flow_temperature(state, generator, heating)
    _generator_ratings(state, generator)
    _boiler_installation_year(state, generator)


def _catalogue_word(state: _TranslationState, measure_id: str, option: str, fallback: str) -> str:
    """Return the catalogue's word for an occurrence option the house model may have re-spelt.

    The house model writes some values as their stand-in (``electric_storage_heater`` as
    ``electric_heating``) or in its own vocabulary (a hot-water type as a supply), while the report
    and the list speak the catalogue's word: the package's, when one of its measures wrote the
    option, else the building's.

    Args:
        state: The translation.
        measure_id: The occurrence's measure, e.g. ``heating_system``.
        option: The option, e.g. ``type_of_system``.
        fallback: The house model's own value, for an option neither states.

    Returns:
        The word.
    """
    planned = state.planned(measure_id)
    if planned is not None and planned.options.get(option) is not None:
        return str(planned.options[option])
    stated = state.stated(InventoryPaths.occurrence_option(measure_id, option))
    return str(stated) if stated is not None else fallback


def _generator_note(state: _TranslationState, generator: HeatGenerator) -> Optional[str]:
    """Return why a generator is an approximation of its twin, or ``None`` when it is exact.

    Two generators are approximations. ``biomass_heating`` runs the pellet twin, so its logs are
    priced and counted as pellets. ``electric_heating`` runs the electric-heating twin, whose
    ``ElectricHeating`` delivers the heat the moment the building asks for it and buys the
    electricity at the house's one all-day price; a night-storage heater, which charges on a cheap
    night tariff and releases the heat in the day, is not modelled (owner decision of 2026-11-13,
    renovisorissues #100). The note is the line's sentence in the mapping report, and the capability
    document announces the value ``approximated`` with it.

    HVO is not here: it runs the oil twin as heating oil, which ``not_implemented_yet.yaml`` says,
    as it says for LPG running the gas twin (hisim-renovisor-translator-epc.19).
    """
    del state
    if generator is HeatGenerator.BIOMASS_HEATING:
        return (
            "simulated on the pellet twin, which is the nearest recorded solid-fuel boiler; the logs are "
            "priced and their CO2 counted as wood pellets"
        )
    if generator is HeatGenerator.ELECTRIC_HEATING:
        return "direct-acting electric heating at the all-day rate; night-storage heaters are not modelled"
    return None


def _generator_assumption(generator: HeatGenerator) -> Optional[str]:
    """Return the assumption an exactly simulated generator's result rests on, or ``None`` when there is none.

    The generator's twin runs as the request states it, so its line stays ``used``; the sentence
    says what the result takes for granted beyond the request. ``hydrogen_heating`` is the one
    case: the cost database counts hydrogen at 0 kg CO2 per kWh, which is true of hydrogen made
    with renewable electricity only, and the boiler burns ``GREEN_HYDROGEN``. By owner decision of
    2026-11-13 (renovisorissues #91) the factor stays 0 and the report says green hydrogen is
    assumed. The sentence is the line's note in the mapping report, and the capability document
    carries it on the value.

    Args:
        generator: The generator the renovated house carries, one :func:`_generator_note` does not
            call an approximation.

    Returns:
        The sentence for the ``used`` line, or ``None`` when the line needs none.
    """
    if generator is HeatGenerator.HYDROGEN_HEATING:
        return "green hydrogen assumed: 0 kg CO2 per kWh"
    return None


class EmitterSubstitution:
    """The emitter the translator writes when the requested one cannot be carried through.

    HiSim models all three emitters of ``heat_distribution.type_of_system``, but the lifecycle
    cost database for Ireland has no row for the low-temperature radiator, and decision D7 of the cost
    specification aborts a whole evaluation on a subject it cannot price. A heat-pump package
    asking for the emitter a heat-pump retrofit naturally installs would therefore end at exit 5
    with nothing written, which is a worse answer than a stated approximation.

    So that one value is written as surface heating -- ``FLOORHEATING``, the heat pump's other
    low-temperature emitter, which is priced -- and the run reports it as ``not_implemented_yet``
    with the whitelist's sentence beside it. The substitution lives here and the sentence lives
    in ``not_implemented_yet.yaml``; the day ``devices_IE.json`` gains the missing
    cost row, both go away together.
    """

    #: The emitter each substituted request value is written as. An emitter absent from this
    #: table is written as itself.
    WRITTEN_AS: ClassVar[Dict[HeatDistributionType, HeatDistributionType]] = {
        HeatDistributionType.LOW_TEMPERATURE_RADIATOR: HeatDistributionType.SURFACE_HEATING,
    }

    @classmethod
    def written_as(cls, requested: HeatDistributionType) -> HeatDistributionType:
        """Return the emitter written into the energy-system file for *requested*.

        Args:
            requested: The emitter the renovated house carries.

        Returns:
            The substitute when there is one, otherwise *requested* itself.
        """
        return cls.WRITTEN_AS.get(requested, requested)

    @classmethod
    def is_substituted(cls, requested: HeatDistributionType) -> bool:
        """Return whether *requested* is written as a different emitter than itself."""
        return requested in cls.WRITTEN_AS


def _heat_distribution(state: _TranslationState, generator: HeatGenerator) -> None:
    """Tell the heat distribution controller which emitters the dwelling has.

    One of the catalogue's values is written as another (:class:`EmitterSubstitution`): the file
    gets the substitute so the run is priced and completes, and the report gets the list's
    ``not_implemented_yet`` line so nobody reads the result as the emitter they asked for. A house
    whose inventory says nothing about its emitters (null) gets conventional radiators, reported
    ``defaulted`` (§4); ``none`` beside electric heating is the house without a water circuit. A
    package that brings one (a heat pump, boiler or district heating) gives that house conventional
    radiators too, also reported ``defaulted``: the base case's absence describes the old circuit,
    not the package's new one.
    """
    path = InventoryPaths.occurrence_option("heat_distribution_system", "type_of_system")
    key = InventoryPaths.occurrence("heat_distribution_system")
    requested = state.house.heat_distribution
    target = Targets.describe(Targets.HEAT_DISTRIBUTION_CONTROLLER, Targets.HEATING_SYSTEM)
    defaulted = False
    if requested is None:
        has_water_circuit = state.editor.has(Targets.HEAT_DISTRIBUTION_CONTROLLER)
        if state.stated(key) == InventorySchema.NOT_PERFORMED and not has_water_circuit:
            state.report.used(
                key, state.base_file_name, value=InventorySchema.NOT_PERFORMED,
                note=f"no water circuit, which is what the {generator.value} twin simulates",
            )
            return
        requested = HeatDistributionType.CONVENTIONAL_RADIATOR
        if has_water_circuit:
            note = (
                "nobody has said; conventional radiators, the emitters HiSim simulates by default"
                if state.stated(key) != InventorySchema.NOT_PERFORMED
                else (
                    f"the house states no water circuit, but the package's {generator.value} brings one; "
                    "conventional radiators, the emitters HiSim simulates by default"
                )
            )
            state.report.defaulted(
                key, {"type_of_system": requested.value}, note=note, target=target,
            )
            defaulted = True
    member = EmitterSubstitution.written_as(requested).hisim_member
    word = _catalogue_word(state, "heat_distribution_system", "type_of_system", requested.value)
    if not state.write(
        Targets.HEAT_DISTRIBUTION_CONTROLLER,
        Targets.HEATING_SYSTEM,
        member.name,
        source=path,
        note="the emitter, the heating curve and the heat pump's space-heating controller read it as a fact",
    ):
        if not defaulted and (state.present(path) or _writes(state, HousePaths.EMITTER_TYPE)):
            state.listed(path, word)
        return
    _emitter_rating(state, member, generator)
    if defaulted:
        return
    if EmitterSubstitution.is_substituted(requested) and (state.present(path) or _writes(state, HousePaths.EMITTER_TYPE)):
        state.listed(path, word)
        return
    if state.present(path) or _writes(state, HousePaths.EMITTER_TYPE):
        state.report.used(path, target, value=member.name)


def _emitter_rating(state: _TranslationState, emitter_type: HeatDistributionSystemType, generator: HeatGenerator) -> None:
    """Rate the emitters of the package, state their design point and remember them on the design day (emitter spec D2, D3, D12).

    A package without the emitter measure keeps the emitters of the house before any measure: the
    translator writes that house's heating load as their rating, ``emitter_design_load_in_watt``. A
    package with it, or one that gives a house without a water circuit its first one, gets new
    emitters, and the field stays ``AUTO``: its rule sizes them to give
    ``EmitterDesign.EMITTER_SIZING_MARGIN`` times the package's own load in rooms at the house's
    set temperature, a rating stated at 20 °C, and the translator states that rating by calling the
    rule's own function (:meth:`~hisim.renovisor.emitters.EmitterRating.in_watt`). A request without
    measures keeps its own emitters at its own load. Either way the mapping report states the
    rating under :attr:`~hisim.renovisor.emitters.EmitterRating.REPORT_PATH` and says which rule
    gave it (:class:`~hisim.renovisor.emitters.EmitterOrigin`).

    The emitters' design point is their type's under the design-supply class of the generator they
    were designed for (:class:`~hisim.renovisor.emitters.EmitterDesignPoint`). Kept emitters keep
    the base case's generator's, so a gas house's radiators stay 70/55 °C beside a planned heat
    pump; the house's own and new emitters take the class of the generator beside them, so a heat
    pump's radiators are 55/45 °C. The class of every origin is written as
    ``emitter_design_supply_class`` (owner decision of 2026-12-12), so no translated file leaves it
    ``AUTO``. The rating's line in the report names the design point and its source.

    Args:
        state: The translation, its envelope and weather written and the emitter type written onto
            the twin's heat distribution controller.
        emitter_type: The emitter type written, after the substitution of
            :class:`EmitterSubstitution`.
        generator: The heat generator of the house after the package.

    Raises:
        TranslateError: When the stages have not computed the house's design condition, which
            :meth:`Translator._run_stages` does before this stage runs.
    """
    condition = state.design_condition
    if condition is None:
        raise TranslateError(
            "the emitters were rated before the house's heating load was computed",
            "Translator._run_stages computes the design condition right after the weather stage",
        )
    base_case = state.base_case
    origin = EmitterRating.origin(
        own_base_case=base_case is None,
        emitter_measure=HousePaths.EMITTER_TYPE in state.applied.written_paths,
        base_case_has_water_circuit=base_case is not None and base_case.has_water_circuit,
    )
    design_point = EmitterDesignPoint.of(
        origin, house_generator=generator, base_case_generator=base_case.generator if base_case is not None else None
    )
    rating = EmitterRating.in_watt(
        origin=origin,
        package_heating_load_in_watt=condition.heating_load_in_watt,
        base_case_heating_load_in_watt=(
            base_case.heating_load_in_watt if base_case is not None else condition.heating_load_in_watt
        ),
        room_set_temperature_in_celsius=condition.room_set_temperature_in_celsius,
        emitter_type=emitter_type,
        design_supply_class=design_point.design_supply_class,
    )
    if not origin.is_new():
        state.write(
            Targets.HEAT_DISTRIBUTION_CONTROLLER,
            EmitterRating.FIELD,
            rating,
            source="the heating load of the request's house before any measure",
            note="the emitters the house keeps, rated at the heating load of the house they were sized for",
        )
    state.write(
        Targets.HEAT_DISTRIBUTION_CONTROLLER,
        EmitterDesignPoint.FIELD,
        design_point.design_supply_class.name,
        source=f"the design-supply class of the emitters, {design_point.source()}",
        note=design_point.note(),
    )
    state.report.defaulted(
        EmitterRating.REPORT_PATH,
        rating,
        note=EmitterRating.note(
            origin,
            rating,
            condition.heating_load_in_watt,
            condition.room_set_temperature_in_celsius,
            design_point.describe(emitter_type),
        ),
        target=Targets.describe(Targets.HEAT_DISTRIBUTION_CONTROLLER, EmitterRating.FIELD),
    )
    state.design_day = DesignDay(
        building_heating_load_in_watt=condition.heating_load_in_watt,
        emitter_design_load_in_watt=rating,
        room_set_temperature_in_celsius=condition.room_set_temperature_in_celsius,
        emitter_type=emitter_type,
        design_supply_class=design_point.design_supply_class,
    )


def _flow_temperature(state: _TranslationState, generator: HeatGenerator, heating: Any) -> None:
    """Rate a heat pump at the supply its emitters need on the design day, and report the stated flow temperature.

    The heat pump's ``flow_temperature_in_celsius`` is the outlet the translator rates the machine at: the
    translator writes the design-day supply of the emitters, T_dd (emitter spec §4.3, §4.6), but
    not below the twins' 52 °C until hisim-renovisor-drop-52c-rating-floor-3c7r
    (:meth:`~hisim.renovisor.emitters.DesignDay.heat_pump_rating_flow_temperature_in_celsius`), so
    the machine delivers the house's heating load at least at the supply the run's heating curve
    asks for on the design day. A flow temperature the request states describes how the old circuit was run;
    the curve now follows from the emitters, so the stated value is reported as
    ``not_implemented_yet.yaml`` says: ``deliberate`` on a heat pump, tracked by bead
    hisim-component-physics-4g9.4 on every other generator.

    Raises:
        TranslateError: When a heat pump's twin has no water circuit to rate it at, which every
            recorded heat-pump twin has.
    """
    path = InventoryPaths.occurrence_option("heat_distribution_system", "design_flow_temperature_in_celsius")
    if generator in BaseFiles.HEAT_PUMPS:
        design_day = state.design_day
        if design_day is None:
            raise TranslateError(
                f"the heat-pump twin {state.base_file_name} has no heat distribution controller",
                "the heat pump is rated at its emitters' design-day supply, which needs the emitters",
            )
        component = BaseFiles.generator_component(state.base_file_name)
        supply = design_day.supply_temperature_in_celsius()
        state.write(
            component,
            Targets.FLOW_TEMPERATURE,
            design_day.heat_pump_rating_flow_temperature_in_celsius(supply),
            source="the emitters' design-day supply, not below 52 °C",
            note="the heat pump is rated at max(the supply its emitters need on the design day, 52 °C)",
        )
        # No target: the heat pump's field holds max(T_dd, 52 °C), not T_dd; the note names it and its value.
        state.report.defaulted(
            DesignDay.REPORT_PATH, supply, note=design_day.note(Targets.describe(component, Targets.FLOW_TEMPERATURE))
        )
    if not state.present(path):
        return
    if heating.flow_temperature_in_celsius is None:
        state.report.approximated(
            path,
            "a measure of the package replaced the generator or the emitters this value described; a new heat "
            "pump is rated at its emitters' design-day supply (at least 52 °C), and no other generator has a "
            "flow-temperature field",
        )
        return
    state.listed(path, heating.flow_temperature_in_celsius)


def _generator_ratings(state: _TranslationState, generator: HeatGenerator) -> None:
    """Write the ratings the renovated house's generator takes, report the building's and complete a plan's lines.

    The seven rating options of ``heating_system`` (:class:`~hisim.renovisor.apply.GeneratorRatings`)
    reach the house model from the building's occurrence or from a planned generator, which removes
    the old one's first and writes only what the new one takes. Each value the house carries is
    written (:func:`_write_rating`); a stated output pins the field HiSim would otherwise size from
    the heating load, and the components that follow the output (the heat pump's backup rod and
    modulation, the buffer's volume) follow it. A value of the building's occurrence is reported
    here, and one the generator does not take is asked of the list. A planned value's measure line,
    which the measure function recorded before the house had a heating load, gets this house's
    sentence (:func:`_planned_option_line`): an output below the load says so, an output not written
    says why. A rating of the building's stated as null, or replaced by a planned generator, is
    reported once the twin is written, with the value the run uses (:func:`_standing_ratings`).
    """
    heating = state.house.heating
    for option, name in GeneratorRatings.HOUSE_FIELDS.items():
        value = getattr(heating, name)
        if value is None:
            continue
        path = InventoryPaths.occurrence_option("heating_system", option)
        line = GeneratorRatings.line(option, generator, value)
        if line is None:
            state.listed(path, value)
            continue
        target, note = _write_rating(state, option, value, line)
        if f"{HousePaths.HEATING}.{name}" in state.applied.written_paths:
            _planned_option_line(state, option).note = note
        else:
            state.report.field(path, line.status, target=target, value=value, note=note)


def _planned_option_line(state: _TranslationState, option: str) -> OptionLine:
    """Return the line the package's ``heating_system`` measure recorded for one of its options.

    Raises:
        TranslateError: When the measure recorded none, which :meth:`MeasureRegistry.heating_system`
            does for every rating it writes to the house.
    """
    for measure in state.applied.measures:
        for line in measure.options if measure.id == "heating_system" else ():
            if line.name == option:
                return line
    raise TranslateError(
        f"the heating_system measure wrote the house's {option} and recorded no line for it",
        "MeasureRegistry.heating_system records a line for every rating it writes",
    )


def _write_rating(state: _TranslationState, option: str, value: Any, line: RatingLine) -> Tuple[Optional[str], Optional[str]]:
    """Write one rating the generator takes, and return the report's target and note for it.

    ``power_in_watt`` pins the generator's rated-power field (:attr:`Targets.RATED_POWER_BY_CLASS`); a heat
    pump's output pins ``set_thermal_output_power_in_watt`` (:func:`_heat_pump_output`); a SCOP
    calibrates its COP law; the buffer volume pins ``SimpleHotWaterStorage``; ``electric_backup_heater: false``
    on a heat pump sets its rod to 0 W, and every other backup value agrees with the twin and writes
    nothing (its line has no target).

    Args:
        state: The translation, the heat pump's flow temperature written.
        option: A rating option :meth:`GeneratorRatings.line` gave *line* for.
        value: The value the house carries.
        line: What the option comes to on the house's generator.

    Returns:
        ``(target, note)``: the field written, as ``Component.config.field``, or ``None`` when nothing is
        written; and the line's note with the numbers of this house.

    Raises:
        TranslateError: When the twin lacks the component the generator's kind carries.
        KeyError: For an option that is not a rating option.
    """
    component = BaseFiles.generator_component(state.base_file_name)
    if option in GeneratorRatings.HEAT_PUMP_OUTPUTS:
        return _heat_pump_output(state, component, option, float(value))
    if option == "power_in_watt":
        class_name = state.editor.entry(component).class_path.rsplit(".", 1)[-1]
        field_name = Targets.RATED_POWER_BY_CLASS[class_name]
        _write_or_fail(state, component, field_name, float(value), option, "the stated rated output pins the field HiSim would otherwise size")
        return Targets.describe(component, field_name), _join(line.note, _short_of_load(state, float(value)))
    if option in GeneratorRatings.SCOPS:
        field_name = _scop_field(option)
        _write_or_fail(state, component, field_name, value, option, "calibrates the pooled COP law to the stated SCOP")
        return Targets.describe(component, field_name), line.note
    if option == "storage_volume_in_liter":
        _write_or_fail(state, Targets.BUFFER_STORAGE, Targets.STORAGE_VOLUME, value, option, "the stated buffer volume pins the field HiSim would otherwise size")
        return Targets.describe(Targets.BUFFER_STORAGE, Targets.STORAGE_VOLUME), line.note
    if option == "electric_backup_heater":
        if line.target is None:
            return None, line.note
        _write_or_fail(state, component, Targets.HEATING_ROD_POWER, 0.0, option, "a heat pump without an electric backup heater has no rod")
        return Targets.describe(component, Targets.HEATING_ROD_POWER), line.note
    raise KeyError(f"{option!r} is not a rating option of heating_system")


def _heat_pump_output(state: _TranslationState, component: str, option: str, value_in_watt: float) -> Tuple[Optional[str], Optional[str]]:
    """Write a heat pump's stated rated output as its rated capacity, or say why the other output is not written.

    The machine is rated with one output, at the house's design temperature and the flow temperature
    :func:`_flow_temperature` wrote; of two stated outputs the one whose water temperature lies nearer that
    flow temperature is written (:meth:`GeneratorRatings.written_output`). For example, W35 = 9 kW and
    W55 = 8 kW on a heat pump rated at 52 °C write 8000 W, and the W35 line says why it is not written.

    Raises:
        TranslateError: When the twin has no heat distribution, which every heat-pump twin has.
    """
    design_day = state.design_day
    if design_day is None:
        raise TranslateError(
            f"the heat-pump twin {state.base_file_name} has no heat distribution controller",
            "the heat pump's rated output is written at its emitters' design-day supply, which needs the emitters",
        )
    rating_flow_in_celsius = design_day.heat_pump_rating_flow_temperature_in_celsius(design_day.supply_temperature_in_celsius())
    heating = state.house.heating
    stated = {name: float(getattr(heating, name)) for name in GeneratorRatings.HEAT_PUMP_OUTPUTS if getattr(heating, name) is not None}
    written = GeneratorRatings.written_output(stated, rating_flow_in_celsius)
    application = GeneratorRatings.HEAT_PUMP_OUTPUTS[written]
    air = GeneratorRatings.air_machine_note(state.house.heating.type_of_system)
    if option != written:
        return None, _join(
            f"not written: the machine is rated with one output, the {application:g} °C rating, whose water temperature lies "
            f"nearer the {rating_flow_in_celsius:.1f} °C the heat pump is rated at",
            air,
        )
    field_name = Targets.RATED_POWER_BY_CLASS["MoreAdvancedHeatPumpHPLib"]
    _write_or_fail(state, component, field_name, value_in_watt, option, "the stated rated output pins the field HiSim would otherwise size")
    design_temperature = _design_temperature_of(state.editor.entry(Targets.WEATHER))
    note = (
        f"the {application:g} °C rating, {value_in_watt:g} W at {GeneratorRatings.RATED_OUTDOOR_TEMPERATURE_IN_CELSIUS:g} °C "
        f"outside, is written as the rated output at the design temperature {design_temperature:g} °C and the flow "
        f"temperature {rating_flow_in_celsius:.1f} °C; the relative capacity law gives the output elsewhere (interim "
        "fit tracked in hisim-heat-pump-keymark-raw-laws-9k4m)"
    )
    return Targets.describe(component, field_name), _join(_join(note, air), _short_of_load(state, value_in_watt))


def _write_or_fail(state: _TranslationState, component: str, field_name: str, value: Any, option: str, note: str) -> None:
    """Write one rating into the twin, or fail the translator's build when the twin lacks the component.

    Raises:
        TranslateError: When the selected twin has no *component*, which :meth:`GeneratorRatings.line`
            promises for the generator's kind.
    """
    source = f"heating_system.{option}"
    if not state.write(component, field_name, value, source=source, note=note):
        raise TranslateError(
            f"the twin {state.base_file_name} has no {component} for {source}",
            "GeneratorRatings.line promises the component for this generator; give the twin one or change the line",
        )


def _short_of_load(state: _TranslationState, output_in_watt: float) -> Optional[str]:
    """Return the sentence for a stated output below the house's heating load, or ``None`` when it covers it.

    The run is not refused: a generator smaller than the load heats as far as it reaches, and the rooms
    show the shortfall on the coldest days (the owner's rule for a generator that cannot reach the
    emitters' need, emitter spec D6).
    """
    condition = state.design_condition
    if condition is None or output_in_watt >= condition.heating_load_in_watt:
        return None
    return (
        f"it is below the house's heating load of {condition.heating_load_in_watt:.0f} W, so the rooms may fall short "
        "on the coldest days"
    )


def _join(first: Optional[str], second: Optional[str]) -> Optional[str]:
    """Return two optional sentences joined by a semicolon, or the one that is there."""
    if first is None or second is None:
        return first if second is None else second
    return f"{first}; {second}"


@dataclass(frozen=True)
class _StandingRating:
    """What the run's generator has for one rating option, read from the twin as the run builds it.

    Example: on a heat pump whose twin rates 9200 W, ``power_w55_in_watt`` stands at
    ``value=9200.0``, ``target="MoreAdvancedHeatPumpHPLib.config.set_thermal_output_power_in_watt"`` and
    ``sentence="a rated power of 9200 W, which HiSim sizes from the heating load"``.

    Args:
        value: The value the run uses -- a power in W, a SCOP, a volume in l, whether a backup rod is
            there -- or ``None`` when the generator has no such quantity (a boiler's SCOP or W35 output,
            the buffer beside district heating).
        target: The component field the value is read from, as ``Component.config.field``, or ``None``.
        sentence: The value in words with where it comes from, e.g. ``"a rated power of 11000 W, the measure's
            power_w55_in_watt"``.
    """

    value: Any
    target: Optional[str]
    sentence: str


def _standing_ratings(state: _TranslationState) -> None:
    """Report the building's ratings stated as null or replaced by a planned generator, with the value the run uses.

    Such a line has no value of the request's to name, so it names the twin's: the size the
    generator's sizing law gives in this run, the output a rating beside it pinned, the SCOP the
    fit has, read from the twin realized as the run builds it (:class:`~hisim.renovisor.economics.RealizedTwin`,
    so it runs after every stage that writes the twin). A null is ``defaulted`` with that value, or
    with ``none`` where the generator has no such quantity, as a key stated as null is; every default
    names the value HiSim used. A null beside a plan that replaces the generator is decided as a null
    first: nobody stated a value the plan could replace, so it is ``defaulted`` with the new
    generator's value. A stated rating a planned generator replaced is ``approximated``: its line
    says what the new generator runs with instead, and that the measure's own value of the option is
    not read where the new generator does not take it. Example: the building's ``power_w35_in_watt:
    9000`` on a heat pump that a planned heat pump with ``power_w55_in_watt: 11000`` replaces stands at
    11000 W, "the measure's power_w55_in_watt".
    """
    replaced = _writes(state, "heating.type_of_system")
    pending = {
        option: path
        for option, path in ((option, InventoryPaths.occurrence_option("heating_system", option)) for option in GeneratorRatings.HOUSE_FIELDS)
        if state.present(path) and (replaced or state.stated(path) is None)
    }
    if not pending:
        return
    twin = RealizedTwin.of(state.editor.build())
    generator = state.house.heating.type_of_system
    heating_measure = state.planned("heating_system")
    planned = heating_measure.options if heating_measure is not None else {}
    for option, path in pending.items():
        standing = _standing_rating(state, twin, option, replaced)
        if state.stated(path) is None:
            value = InventorySchema.NOT_PERFORMED if standing.value is None else standing.value
            holder = f"the new {generator.value}" if replaced else "the run's generator"
            state.report.defaulted(path, value, note=f"not stated (null); {holder} has {standing.sentence}", target=standing.target)
            continue
        note = f"the heating_system measure replaced the generator this value described; the new {generator.value} has {standing.sentence}"
        if planned.get(option) is not None and GeneratorRatings.line(option, generator, planned[option]) is None:
            note += f"; the measure's own {option} is not read for it (its measure line says not_implemented_yet)"
        state.report.approximated(path, note, target=standing.target, value=standing.value)


def _standing_rating(state: _TranslationState, twin: RealizedTwin, option: str, replaced: bool) -> _StandingRating:
    """Return what the run's generator has for one rating option (:class:`_StandingRating`).

    Args:
        state: The translation, every stage that writes the twin done.
        twin: The written twin, realized.
        option: A rating option (:attr:`GeneratorRatings.HOUSE_FIELDS`).
        replaced: Whether a planned generator replaced the building's, so a rating written beside the
            option is the measure's rather than the building's.
    """
    component = BaseFiles.generator_component(state.base_file_name)
    class_name, config = _realized(twin, component)
    generator = state.house.heating.type_of_system
    heat_pump = generator in BaseFiles.HEAT_PUMPS
    origin = "the measure's" if replaced else "the building's"
    if (option == "power_in_watt" or option in GeneratorRatings.HEAT_PUMP_OUTPUTS) and GeneratorRatings.line(option, generator, None) is None:
        return _StandingRating(None, None, _no_such_output(option, heat_pump))
    if option == "power_in_watt" or option in GeneratorRatings.HEAT_PUMP_OUTPUTS:
        field_name = Targets.RATED_POWER_BY_CLASS[class_name]
        power = float(concrete(getattr(config, field_name)))
        writer = _rating_written_by(state, component, field_name)
        source = "which HiSim sizes from the heating load" if writer is None else f"{origin} {writer}"
        return _StandingRating(power, Targets.describe(component, field_name), f"a rated power of {power:.0f} W, {source}")
    if option in GeneratorRatings.SCOPS:
        return _standing_scop(state, config, option, origin) if heat_pump else _StandingRating(None, None, "no SCOP, being no heat pump")
    if option == "storage_volume_in_liter":
        return _standing_buffer(state, twin, origin)
    if option == "electric_backup_heater":
        return _standing_backup(state, component, config, origin) if heat_pump else _StandingRating(
            False, None, "no electric backup heater, which is what its twin simulates"
        )
    raise KeyError(f"{option!r} is not a rating option of heating_system")


def _no_such_output(option: str, heat_pump: bool) -> str:
    """Return the sentence for a rated output the generator does not have, so no other quantity is reported in its place.

    A heat pump states its outputs at 35 and 55 °C water, every other generator one ``power_in_watt``
    (:meth:`GeneratorRatings.line`). Example: ``_no_such_output("power_w35_in_watt", False)`` is
    ``"no power_w35_in_watt, being no heat pump; its rated output is power_in_watt"``; a boiler's burner
    power is not a 35 °C rating, so the line names none.
    """
    if heat_pump:
        return f"no {option}, being a heat pump; its rated outputs are power_w35_in_watt and power_w55_in_watt"
    return f"no {option}, being no heat pump; its rated output is power_in_watt"


def _standing_scop(state: _TranslationState, config: Any, option: str, origin: str) -> _StandingRating:
    """Return the SCOP the run's heat pump has for one rated-SCOP option, with the SCOPs that calibrate it."""
    component = BaseFiles.generator_component(state.base_file_name)
    written = [name for name in GeneratorRatings.SCOPS if _rating_written_by(state, component, _scop_field(name)) is not None]
    scop = round(_heat_pump_scop_of(config, option), 2)
    source = f"the pooled law calibrated to {origin} {' and '.join(written)}" if written else "the pooled heat pump law"
    return _StandingRating(scop, None, f"an EN 14825 {option[-3:].upper()} SCOP of {scop:g}, {source}")


def _standing_buffer(state: _TranslationState, twin: RealizedTwin, origin: str) -> _StandingRating:
    """Return the space-heating buffer the run's twin carries, or none beside district or electric heating."""
    buffer = next((config for name, _class, config in twin.components if name == Targets.BUFFER_STORAGE), None)
    if buffer is None:
        return _StandingRating(None, None, "no space-heating buffer, which its twin does not carry")
    volume = float(concrete(getattr(buffer, Targets.STORAGE_VOLUME)))
    written = _rating_written_by(state, Targets.BUFFER_STORAGE, Targets.STORAGE_VOLUME) is not None
    source = f"{origin} storage_volume_in_liter" if written else "which HiSim sizes from the generator"
    return _StandingRating(volume, Targets.describe(Targets.BUFFER_STORAGE, Targets.STORAGE_VOLUME), f"a {volume:g} l buffer, {source}")


def _standing_backup(state: _TranslationState, component: str, config: Any, origin: str) -> _StandingRating:
    """Return whether the run's heat pump keeps its backup heating rod, and its size or who removed it."""
    rod = float(concrete(getattr(config, Targets.HEATING_ROD_POWER)))
    target = Targets.describe(component, Targets.HEATING_ROD_POWER)
    if _rating_written_by(state, component, Targets.HEATING_ROD_POWER) is not None:
        return _StandingRating(rod > 0, target, f"no backup heating rod, {origin} electric_backup_heater")
    return _StandingRating(rod > 0, target, f"its backup heating rod of {rod:.0f} W, which HiSim sizes (9 kW or the rated output, the smaller)")


def _realized(twin: RealizedTwin, component: str) -> Tuple[str, Any]:
    """Return the class name and the realized configuration of one component of the twin.

    Raises:
        TranslateError: When the twin has no such component, which every generator twin has for its generator.
    """
    for name, class_name, config in twin.components:
        if name == component:
            return class_name, config
    raise TranslateError(f"the realized twin has no {component}", "every twin carries the generator BaseFiles names")


def _rating_written_by(state: _TranslationState, component: str, field_name: str) -> Optional[str]:
    """Return the rating option whose value the translator wrote into one config field, or ``None`` when none did."""
    location = DocumentPaths.config_field(component, field_name)
    prefix = "heating_system."
    for edit in state.edits:
        if edit.location == location and edit.source.startswith(prefix):
            return edit.source[len(prefix):]
    return None


def _scop_field(option: str) -> str:
    """Return the heat pump field one rated-SCOP option calibrates."""
    return Targets.STANDARDIZED_SCOP_W35 if option.endswith("w35") else Targets.STANDARDIZED_SCOP_W55


def _heat_pump_scop_of(config: Any, option: str) -> float:
    """Return the EN 14825 SCOP the run's heat pump has for the application one rated-SCOP option names.

    The machine is built as ``MoreAdvancedHeatPumpHPLib`` builds it -- its sourced capacity law rated at the
    reference temperature, flow temperature and power, the Carnot-efficiency COP, the calibration to the SCOPs
    its configuration states -- and rated by the component's own bin method
    (:class:`~hisim.components.more_advanced_heat_pump.seasonal_cop.StandardizedSeasonalCop`).

    Args:
        config: The heat pump's realized configuration.
        option: ``scop_en14825_w35`` or ``scop_en14825_w55``.

    Returns:
        The seasonal COP, heat over electricity across the EN 14825 average heating season.
    """
    # Function-local: the machine's module imports the component model, which most translations need none of.
    # pylint: disable=import-outside-toplevel
    from hisim.components.more_advanced_heat_pump.cycling import PartLoadRating
    from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
    from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopApplication, StandardizedSeasonalCop

    machine = MoreAdvancedHeatPumpHPLib.compressor_of(
        model=config.model,
        group_id=config.group_id,
        heating_reference_temperature_in_celsius=float(concrete(config.heating_reference_temperature_in_celsius)),
        flow_temperature_in_celsius=float(config.flow_temperature_in_celsius),
        rated_thermal_power_in_watt=MoreAdvancedHeatPumpHPLib.refuse_an_impossible_thermal_power(config),
    )
    calibration = MoreAdvancedHeatPumpHPLib.calibration_of(config, machine)
    application = ScopApplication.W35 if option.endswith("w35") else ScopApplication.W55
    return StandardizedSeasonalCop.of(machine, application, calibration, part_load=PartLoadRating.of_config(config))


def _boiler_installation_year(state: _TranslationState, generator: HeatGenerator) -> None:
    """Write the existing boiler's installation year, which picks its efficiency row.

    A gas or oil boiler installed before 2000 takes the IWU 2002 row of its decade; without a year,
    or from 2000 on, it takes a current product's data (``BoilerVintage``). A pellet, log or
    wood-chip boiler takes its product data whatever the year, since IWU's solid-fuel rows describe
    log boilers: the year reaches it and changes nothing. The renovated house carries the year only
    for the boiler the request describes: a ``heating_system`` measure removes it with the generator
    it dated, so a new boiler is a current one. The report line stays the economics stage's (the
    year dates the boiler's register row as well); its note says what the year does to the boiler.
    """
    year = state.raw.get("heating", {}).get("installation_year")
    if year is None or generator not in BaseFiles.BOILERS:
        return
    component = BaseFiles.generator_component(state.base_file_name)
    path = InventoryPaths.occurrence_option("heating_system", "installation_year")
    landed = state.write(
        component,
        Targets.INSTALLATION_YEAR,
        int(year),
        source=path,
        note="the boiler's installation year, which picks its efficiency row",
    )
    line = state.report.line(path)
    target = Targets.describe(component, Targets.INSTALLATION_YEAR)
    energy_carrier, _ = SemanticChecks.BOILER_FUEL_AND_TYPE[generator]
    if energy_carrier in (lt.LoadTypes.PELLETS, lt.LoadTypes.WOOD_CHIPS):
        effect = (
            f"it also reaches the boiler ({target}), whose efficiency does not depend on it: a pellet or "
            "wood-chip boiler takes its product data whatever the year"
        )
    else:
        effect = (
            f"it also picks the boiler's efficiency row ({target}): the IWU 2002 decade row before 2000, "
            "a current product's data from 2000 on"
        )
    if landed and line is not None:
        state.report.field(path, line.status, target=line.target, value=line.value, note=f"{line.note}; {effect}")


def _hot_water(state: _TranslationState) -> None:
    """Write the hot-water storage, and report how the water is made.

    Every twin prepares domestic hot water on its own generator whatever the inventory says, so no
    type selects anything: ``from_space_heating_cylinder`` is what the twin simulates and a heat-pump
    water heater on a heat-pump house is modelled as that same machine, both ``approximated``
    (hisim-7hq9). The other combinations have no component and are on the list, which the
    building's type and a planned one share (route E).
    """
    hot_water = state.house.hot_water
    component = BaseFiles.generator_component(state.base_file_name)
    key = InventoryPaths.occurrence("hot_water_system")
    path = InventoryPaths.occurrence_option("hot_water_system", "type_of_system")
    target = Targets.describe(component, Targets.DOMESTIC_HOT_WATER)
    word = _catalogue_word(state, "hot_water_system", "type_of_system", "")
    if not word:
        state.report.defaulted(
            key,
            {"type_of_system": "from_space_heating_cylinder"},
            note="nobody has said; a cylinder heated by the generator that heats the rooms, which every twin simulates",
            target=target,
        )
    else:
        entry = state.whitelist.match(Unmapped.measure(f"hot_water_system.type_of_system={word}", word), state.raw)
        if entry is not None:
            state.report.not_implemented_yet(path, entry.note, value=word)
        else:
            note = (
                SelectsNothing.HOT_WATER_COMBI
                if word == "from_space_heating_combi"
                else SelectsNothing.hot_water_supply(hot_water.supply.value if hot_water and hot_water.supply else None)
            )
            state.report.approximated(path, note, target=target, value=word)
    if hot_water is not None:
        _hot_water_storage(state, hot_water)
    _tank_insulation(state, hot_water)


def _hot_water_storage(state: _TranslationState, hot_water: Any) -> None:
    """Write the storage volume the building states, which pins the field HiSim would otherwise size."""
    if hot_water.volume_heating_water_storage_in_liter is None:
        return
    path = InventoryPaths.occurrence_option("hot_water_system", "storage_volume_in_liter")
    state.write(
        Targets.DHW_STORAGE,
        Targets.STORAGE_VOLUME,
        hot_water.volume_heating_water_storage_in_liter,
        source=path,
        note="the stated storage volume pins the field HiSim would otherwise size",
    )
    state.report.used(
        path,
        Targets.describe(Targets.DHW_STORAGE, Targets.STORAGE_VOLUME),
        value=hot_water.volume_heating_water_storage_in_liter,
    )


def _tank_insulation(state: _TranslationState, hot_water: Any) -> None:
    """Halve the storage's loss coefficient for an insulated tank, and report the key either way (§3.3.6).

    ``{}`` -- the building's, or the measure's -- is an insulated tank and its pipes, ``approximated``
    since the pipe losses have no target; ``none`` or null leaves the storage class's coefficient,
    ``defaulted``.
    """
    key = InventoryPaths.occurrence("hot_water_tank_and_pipe_insulation")
    target = Targets.describe(Targets.DHW_STORAGE, Targets.STORAGE_HEAT_TRANSFER)
    if hot_water is not None and hot_water.tank_and_pipe_insulated:
        state.write(
            Targets.DHW_STORAGE,
            Targets.STORAGE_HEAT_TRANSFER,
            StorageDefaults.TANK_INSULATED_HEAT_TRANSFER,
            source=key,
            note="half the class default; the pipe losses have no HiSim parameter",
        )
        state.report.approximated(
            key,
            "the storage's heat transfer coefficient is halved; the pipe losses have no target",
            target=target,
            value=StorageDefaults.TANK_INSULATED_HEAT_TRANSFER,
        )
        return
    if state.stated(key) == InventorySchema.NOT_PERFORMED:
        state.report.approximated(
            key, "an uninsulated tank: the storage class's own heat transfer coefficient, which the value selects",
            target=target, value=InventorySchema.NOT_PERFORMED,
        )
        return
    state.report.defaulted(
        key, InventorySchema.NOT_PERFORMED, note="nobody has said; the storage class's own heat transfer coefficient", target=target,
    )


class FixedInTheBuilding:
    """The comfort values that agree with what the ``Building`` simulates, and select nothing.

    The ``Building`` reads its air-change rate from the TABULA row, whatever the inventory says
    about ventilation. ``ventilation_system: none`` -- infiltration alone, v1's ``natural`` --
    describes exactly that, and writes nothing, so it is ``approximated`` with the sentence below
    rather than ``used`` (hisim-7hq9); every ventilation system is on the list. As in
    :class:`hisim.renovisor.apply.SelectsNothing`, no sentence says "modelled as": the run
    simulates what was asked.
    """

    #: The target and the sentence of ``ventilation_system: none``.
    NATURAL_VENTILATION: ClassVar[Tuple[str, str]] = (
        "Building (the TABULA row's air-change rate)",
        "the Building takes its air-change rate from the TABULA row whatever the ventilation; "
        "infiltration alone is what that rate describes, and the value selects nothing",
    )


def _comfort(state: _TranslationState) -> None:
    """Report the ventilation when the building has none or nobody has said.

    A ventilation system the building has is an occurrence whose leaves the list carries
    (``measure: ventilation_system``), reported by :func:`_unmodelled` like every other listed
    occurrence leaf; ``none`` is the one state HiSim simulates (:class:`FixedInTheBuilding`).
    """
    key = InventoryPaths.occurrence("ventilation_system")
    stated = state.stated(key)
    if isinstance(stated, Mapping):
        return
    target, note = FixedInTheBuilding.NATURAL_VENTILATION
    if stated == InventorySchema.NOT_PERFORMED:
        state.report.approximated(key, note, target=target, value=stated)
    else:
        state.report.defaulted(key, InventorySchema.NOT_PERFORMED, note=f"nobody has said, so none: {note}", target=target)


def _devices(state: _TranslationState) -> None:
    """Write the three devices the twins carry -- the array, the battery, the collector -- and report the travel routes.

    The household's cars are the stage-0 occurrence ``vehicles`` (contract ``7df3b02``), reported
    with every other listed occurrence; the travel routes that would drive them are listed here.
    """
    _photovoltaics(state)
    _battery(state)
    _solar_thermal(state)
    if state.present(InventoryPaths.TRAVEL_ROUTE_SET):
        state.listed(InventoryPaths.TRAVEL_ROUTE_SET, state.stated(InventoryPaths.TRAVEL_ROUTE_SET))


def _photovoltaics(state: _TranslationState) -> None:
    """Size, orient and, when the house has no PV, silence the PV system every twin carries.

    Decision D-D: no twin has a ``pv`` group, so "no photovoltaics" is a zero-power pin on the
    system rather than a group that is switched off. A recorded value on a sized field pins it,
    so the system stays in the file and produces nothing, which is verified to run. The face
    records (``faces``, contract ``a2dc2f4``) are its power and orientation
    (:meth:`MeasureRegistry.photovoltaic_system`); a building's installation stated without records
    is sized by HiSim's roof-area law.
    """
    array = state.house.pv_system
    key = InventoryPaths.occurrence("photovoltaic_system")
    roof = state.house.building.roof
    shape = roof.shape.value if roof.shape is not None else RoofDefaults.SHAPE
    tilt = array.tilt if array is not None and array.tilt is not None else RoofDefaults.TILT_BY_ROOF_SHAPE[shape]
    azimuth = array.azimuth if array is not None and array.azimuth is not None else RoofDefaults.AZIMUTH
    state.write(Targets.PV, Targets.AZIMUTH, azimuth, source=key, note="180 degrees is due south")
    state.write(Targets.PV, Targets.TILT, tilt, source=key, note=f"the tilt of a {shape} roof")
    if array is None:
        state.write(
            Targets.PV,
            Targets.POWER_IN_WATT,
            0,
            source=key,
            note="the house has no PV system and no twin has a pv group, so the PV system is pinned to zero",
        )
        _absent_device(
            state, key, 0, Targets.describe(Targets.PV, Targets.POWER_IN_WATT),
            "no photovoltaic system, and no recorded base file has a pv group, so the PV system every twin carries is "
            "pinned to zero watt and produces nothing",
        )
        return
    if array.power_in_watt is not None:
        state.write(Targets.PV, Targets.POWER_IN_WATT, array.power_in_watt, source=key, note="the face records' summed peak power pins the PV system")
    else:
        state.report.approximated(
            key,
            "the installation states no face records; HiSim's roof-area law sizes it, "
            f"and the line {EconomicContextBuilder.EQUIPMENT_PATH.format(component=Targets.PV)} states the power it comes to, "
            "which the costs book too",
            target=Targets.describe(Targets.PV, Targets.POWER_IN_WATT),
        )
    if not _writes(state, HousePaths.PV_SYSTEM):
        _report_pv_faces(state, array)
    _report_orienting_face(state, "photovoltaic_system", Targets.PV)
    for name, stated in (("azimuth_in_degree", array.azimuth), ("tilt_in_degree", array.tilt)):
        if stated is None:
            state.report.defaulted(
                f"{key}.faces[].{name}",
                azimuth if name == "azimuth_in_degree" else tilt,
                note=("due south" if name == "azimuth_in_degree" else f"the tilt of a {shape} roof"),
                target=Targets.describe(Targets.PV, Targets.AZIMUTH if name == "azimuth_in_degree" else Targets.TILT),
            )


def _absent_device(state: _TranslationState, key: str, value: Any, target: str, what: str) -> None:
    """Report a device the house does not have: ``used`` where the building states ``none``, ``defaulted`` where nobody has said.

    ``none`` is a statement the translator acts on -- it pins the array to zero, selects the plain
    meter, picks the twin without a collector -- so its line is ``used``; null and an absent key say
    nothing, and the line is the default taken (§4).
    """
    if state.stated(key) == InventorySchema.NOT_PERFORMED:
        state.report.used(key, target, value=value, note=f"the building has none: {what}")
    else:
        state.report.defaulted(key, value, note=f"nobody has said, so none: {what}", target=target)


def _report_pv_faces(state: _TranslationState, array: Any) -> None:
    """Report the building's PV face records: each one's power and the orienting record's azimuth and tilt.

    One record is exactly the PV system simulated. Several are one system of their summed power with
    the orientation of the largest record that names a face (§3.3.6, until the twins carry one
    ``PVSystem`` per face; :meth:`MeasureRegistry.orienting_record` picks it), so each record's power
    is ``approximated`` and so is the orientation of every record but the orienting one.
    """
    key = InventoryPaths.occurrence("photovoltaic_system")
    records = state.stated(f"{key}.faces") or []
    if not isinstance(records, list) or not records:
        return
    mappings = [record if isinstance(record, Mapping) else {} for record in records]
    orienting = MeasureRegistry.orienting_record(mappings)
    single = len(records) == 1
    summed = MeasureRegistry.FACES_SUMMED_NOTE.format(
        count=len(records),
        faces=", ".join(MeasureRegistry.describe_face(record) for record in mappings),
        power=f"{array.power_in_watt:g} W" if array.power_in_watt is not None else "unknown",
    )
    for index, record in enumerate(mappings):
        for name, field_name, value in (
            ("power_in_watt", Targets.POWER_IN_WATT, array.power_in_watt),
            ("azimuth_in_degree", Targets.AZIMUTH, array.azimuth),
            ("tilt_in_degree", Targets.TILT, array.tilt),
        ):
            if name not in record:
                continue
            path = f"{key}.faces[{index}].{name}"
            target = Targets.describe(Targets.PV, field_name)
            if single or (name != "power_in_watt" and index == orienting):
                state.report.used(path, target, value=value)
            else:
                state.report.approximated(path, summed, target=target, value=value)


def _simulated_records(state: _TranslationState, measure_id: str) -> List[Mapping[str, Any]]:
    """Return the face records the run simulates for one measure: the plan's where it states them, else the building's.

    A planned occurrence's records are the whole installation after the measure (contract ``a2dc2f4``);
    a planned collector without records keeps the building's (:meth:`MeasureRegistry.solar_thermal_system`).
    """
    planned = state.planned(measure_id)
    records = planned.options.get("faces") if planned is not None else None
    if not records:
        records = state.stated(f"{InventoryPaths.occurrence(measure_id)}.faces")
    return [record for record in records if isinstance(record, Mapping)] if isinstance(records, list) else []


def _report_orienting_face(
    state: _TranslationState, measure_id: str, component: str, size: Optional[Callable[[Mapping[str, Any]], float]] = None
) -> None:
    """Report the azimuth and tilt of the roof face the orienting record names, ``used`` (owner decision of 2026-12-14).

    The system is oriented as the largest record that names a face (:meth:`MeasureRegistry.orienting_record`),
    looked up in ``roof.faces`` by azimuth and tilt, so that face's two leaves are what the run
    simulates. Its shading and every other face's leaves have no target and are listed.
    """
    records = _simulated_records(state, measure_id)
    orienting = MeasureRegistry.orienting_record(records, size)
    if orienting is None:
        return
    faces = FaceRecords.roof_faces(state.request.document[InventoryPaths.ROOT])
    found = FaceRecords.find(faces, records[orienting])
    if found is None:
        return
    for name, field_name in (("azimuth_in_degree", Targets.AZIMUTH), ("tilt_in_degree", Targets.TILT)):
        path = f"{InventoryPaths.ROOF_FACES}[{found}].{name}"
        if state.present(path) and not state.report.covers(path):
            state.report.used(
                path, Targets.describe(component, field_name), value=faces[found][name],
                note=f"the face the largest {measure_id} record names",
            )


def _battery(state: _TranslationState) -> None:
    """Select the electricity-management variant, and pin the battery when the house has one.

    A house without a battery runs ``metered_directly``: the twins' default is
    ``ems_with_battery``, whose battery sizes itself from the array, and with an array pinned to
    zero the battery library divides by zero. That is the fix of ``c02bc801``, carried over.
    """
    battery = state.house.battery
    key = InventoryPaths.occurrence("battery_system")
    if battery is None:
        state.select(
            Targets.ELECTRICITY_MANAGEMENT,
            Targets.METERED_DIRECTLY,
            source=key,
            note="the house has no battery, so the meter sees the array and the household directly",
        )
        _absent_device(
            state, key, Targets.METERED_DIRECTLY, DocumentPaths.variant_selection(Targets.ELECTRICITY_MANAGEMENT),
            "no battery, so the electricity management is the plain meter rather than the twin's default energy "
            "management system with a battery",
        )
        return
    state.select(
        Targets.ELECTRICITY_MANAGEMENT,
        Targets.WITH_BATTERY,
        source=key,
        note="the house has a battery, so the energy management system runs with one",
    )
    replaced = _writes(state, HousePaths.BATTERY)
    capacity_path = InventoryPaths.occurrence_option("battery_system", "capacity_in_kwh")
    capacity_target = Targets.describe(Targets.BATTERY, Targets.BATTERY_CAPACITY)
    if battery.custom_battery_capacity_generic_in_kilowatt_hour is not None:
        capacity = battery.custom_battery_capacity_generic_in_kilowatt_hour
        rule = None if state.present(capacity_path) else (
            f"absent from the request; read back from the stated power at {BatteryLaw.INVERTER_WATT_PER_KILOWATT_HOUR:g} W per kWh"
        )
    else:
        capacity, rule = BatteryCapacityLaw.capacity_of(int(battery.days_to_cover or 0))
    usable, fade = _usable_capacity(state, capacity, battery.state_of_health_in_percent, replaced)
    if not replaced:
        # Each line carries the capacity the file holds, which the state of health may have faded.
        if battery.custom_battery_capacity_generic_in_kilowatt_hour is None:
            state.report.approximated(capacity_path, "; ".join(filter(None, (rule, fade))), target=capacity_target, value=usable)
        elif rule is not None:
            state.report.defaulted(capacity_path, usable, target=capacity_target, note="; ".join(filter(None, (rule, fade))))
        else:
            state.report.used(capacity_path, capacity_target, value=usable, note=fade)
    # The power is the building's own battery_system.power_in_watt or the battery_system measure's.
    # The measure reports its power, stated or defaulted, on its own option line; the house's here.
    path = InventoryPaths.occurrence_option("battery_system", "power_in_watt")
    target = Targets.describe(Targets.BATTERY, Targets.BATTERY_INVERTER)
    if battery.power_in_watt is not None:
        state.write(Targets.BATTERY, Targets.BATTERY_INVERTER, battery.power_in_watt, source=path,
                    note="the stated charging and discharging power")
        if not replaced:
            state.report.used(path, target, value=battery.power_in_watt)
        return
    power = capacity * BatteryLaw.INVERTER_WATT_PER_KILOWATT_HOUR
    rule = (
        f"{BatteryLaw.INVERTER_WATT_PER_KILOWATT_HOUR:g} W per kWh, the class's own C-rate of 0.5 and the "
        "catalogue's rule for an unstated power"
    )
    state.write(Targets.BATTERY, Targets.BATTERY_INVERTER, power, source=key, note=f"{rule}, pinned so that the two move together")
    if not replaced:
        state.report.defaulted(path, power, note=rule, target=target)


def _usable_capacity(
    state: _TranslationState, rated_capacity_in_kilowatt_hour: float, health_in_percent: Optional[float], replaced: bool
) -> Tuple[float, Optional[str]]:
    """Write the battery's usable capacity, the rated capacity times the state of health, and report the state of health.

    The catalogue defines ``state_of_health_in_percent`` as the current usable capacity in percent of
    the rated capacity, 100 being as new: the remaining capacity, the first of the parameters
    Regulation (EU) 2023/1542, Annex VII, Part A, determines a stationary battery's state of health by,
    beside its remaining power capability. ``Battery`` has no parameter of its own for it, and the
    simulation runs its capacity field as the capacity it can use, so the translator writes the
    product there. Only the capacity fades: the charging and discharging power stays the one of the
    rated battery. The cost engine prices the battery at the rated capacity, the size bought: the
    economic context declares it (:meth:`~hisim.renovisor.economics.EconomicContextBuilder._purchased_sizes`).
    Example: 10 kWh at 80 % writes 8 kWh, priced as 10 kWh. A building's battery stating the state of
    health as null is simulated as new, at 100 %, and reported ``defaulted`` with that value.

    Args:
        state: The translation.
        rated_capacity_in_kilowatt_hour: The capacity the occurrence states or the translator sized.
        health_in_percent: The stated state of health, or ``None`` for a battery as new.
        replaced: Whether a planned battery replaced the building's, whose own line is then not reported here.

    Returns:
        The capacity written, in kWh, and the sentence of its arithmetic, or ``None`` when the
        battery is simulated at its rated capacity.
    """
    key = InventoryPaths.occurrence("battery_system")
    path = InventoryPaths.occurrence_option("battery_system", "state_of_health_in_percent")
    target = Targets.describe(Targets.BATTERY, Targets.BATTERY_CAPACITY)
    if health_in_percent is None:
        state.write(Targets.BATTERY, Targets.BATTERY_CAPACITY, rated_capacity_in_kilowatt_hour, source=key, note="the usable capacity")
        if state.present(path) and not replaced:
            state.report.defaulted(
                path, BatteryLaw.STATE_OF_HEALTH_AS_NEW_IN_PERCENT, target=target,
                note=f"not stated (null); the battery is simulated as new, at its rated {rated_capacity_in_kilowatt_hour:g} kWh",
            )
        return rated_capacity_in_kilowatt_hour, None
    usable = rated_capacity_in_kilowatt_hour * health_in_percent / Targets.PERCENT
    arithmetic = f"{rated_capacity_in_kilowatt_hour:g} kWh rated x {health_in_percent:g} / 100 = {usable:.4g} kWh"
    state.write(Targets.BATTERY, Targets.BATTERY_CAPACITY, usable, source=path, note=f"the usable capacity: {arithmetic}")
    if not replaced:
        state.report.used(
            path, target, value=health_in_percent,
            note=(
                f"the usable capacity is the rated capacity times the state of health: {arithmetic}; "
                f"the cost engine prices the rated {rated_capacity_in_kilowatt_hour:g} kWh, the size bought"
            ),
        )
    return usable, f"the file holds the usable capacity, the rated capacity times the state of health: {arithmetic}"


#: The sentence of a collector the twin records as flat plate, the preset every solar-thermal twin has.
FLAT_PLATE_NOTE = (
    "every solar-thermal twin records the flat-plate collector preset, which is what this value "
    "states; the value selects nothing"
)


def _solar_thermal(state: _TranslationState) -> None:
    """Write the collector when the twin wires one, and report it when the twin does not.

    Both solar-thermal twins wire the collector into the hot-water storage, with the flat-plate
    preset, and no twin has a variant that feeds the space-heating buffer (hisim-l56w). So
    ``supplies`` selects nothing: ``dhw_only`` is ``approximated``, the other value is on the list.
    The collector's store is the hot-water system's.
    """
    collector = state.house.solar_thermal_system
    key = InventoryPaths.occurrence("solar_thermal_system")
    if collector is None:
        _absent_device(state, key, InventorySchema.NOT_PERFORMED, state.base_file_name, "no solar thermal collector: the twin without one")
        return
    if not BaseFiles.has_solar_thermal_wiring(state.house.heating.type_of_system):
        state.listed(key, None)
        return
    faces = f"{key}.faces"
    if collector.area_m2 is not None:
        state.write(Targets.SOLAR_THERMAL, Targets.COLLECTOR_AREA, collector.area_m2, source=faces,
                    note="the face records' shares of their faces' areas, summed")
    roof = state.house.building.roof
    shape = roof.shape.value if roof.shape is not None else RoofDefaults.SHAPE
    if collector.azimuth is not None:
        state.write(Targets.SOLAR_THERMAL, Targets.AZIMUTH, collector.azimuth, source=faces, note="the face of the largest record")
    else:
        state.write(Targets.SOLAR_THERMAL, Targets.AZIMUTH, RoofDefaults.AZIMUTH,
                    source=InventoryPaths.ENVELOPE, note="due south, as for the PV system")
    if collector.tilt is not None:
        state.write(Targets.SOLAR_THERMAL, Targets.TILT, collector.tilt, source=faces, note="the face of the largest record")
    else:
        state.write(Targets.SOLAR_THERMAL, Targets.TILT, RoofDefaults.TILT_BY_ROOF_SHAPE[shape],
                    source=InventoryPaths.ROOF_SHAPE, note=f"the tilt of a {shape} roof")
    _report_collector(state)
    roof_faces = FaceRecords.roof_faces(state.request.document[InventoryPaths.ROOT])
    _report_orienting_face(
        state, "solar_thermal_system", Targets.SOLAR_THERMAL,
        lambda record: MeasureRegistry.record_area_in_m2(record, roof_faces) or 0.0,
    )
    _report_face_areas(state, roof_faces)


def _report_building_supplies(state: _TranslationState, planned: Optional[Any]) -> None:
    """Report the building's collector ``supplies``: approximated when the plan states its own, otherwise as stated.

    A planned ``solar_thermal_system`` measure that states ``supplies`` replaces the building's collector
    and reports the new collector's supplies on the measure itself, so the building's line is ``approximated``
    with a replacement note. A measure that leaves ``supplies`` unset still defaults the simulated collector
    to ``dhw_only``, while the building's stated value is asked of the list just like a building without a plan.
    The twins feed the hot-water storage only whatever the value states (hisim-l56w): a building's ``dhw_only``
    is ``approximated`` with :class:`SelectsNothing`'s sentence, and ``dhw_and_space_heating`` is listed.
    """
    path = InventoryPaths.occurrence_option("solar_thermal_system", "supplies")
    if not state.present(path):
        return
    stated = state.stated(path)
    target = f"{Targets.SOLAR_THERMAL} (the twin's recorded wiring and preset)"
    if stated is None:
        state.report.defaulted(
            path,
            "dhw_only",
            note="null in the request; the twin feeds the hot-water storage only",
            target=target,
        )
        return
    word = str(stated.value) if isinstance(stated, Enum) else str(stated)
    if planned is not None and planned.options.get("supplies") is not None:
        state.report.approximated(
            path,
            "the solar_thermal_system measure replaces the building's collector and states its own supplies (reported on the measure)",
            target=target,
            value=word,
        )
        return
    entry = state.whitelist.match(Unmapped.measure(f"solar_thermal_system.supplies={word}", word), state.raw)
    if entry is not None:
        state.report.not_implemented_yet(path, entry.note, value=word)
    else:
        state.report.approximated(path, SelectsNothing.SOLAR_THERMAL_DHW_ONLY, target=target, value=word)


def _report_collector(state: _TranslationState) -> None:
    """Report the building's collector records and ``supplies``: ``used`` or ``approximated`` as simulated, unless a plan states its own.

    A ``solar_thermal_system`` measure stating ``faces`` describes the new collector field whole, so
    every leaf of the building's records is ``approximated`` with a sentence saying so; a measure
    without records keeps the building's collector (:meth:`MeasureRegistry.solar_thermal_system`).
    Otherwise a record's share is ``used`` where it gives the area of a lone record, ``approximated``
    where several records are summed or where it gives no area (its face is not listed with an
    area), and the orienting record's azimuth and tilt are ``used``, every other record's
    ``approximated`` (:meth:`MeasureRegistry.collector_faces`).
    """
    planned = state.planned("solar_thermal_system")
    _report_building_supplies(state, planned)
    key = InventoryPaths.occurrence("solar_thermal_system")
    records = state.stated(f"{key}.faces")
    if not isinstance(records, list) or not records:
        return
    replaced = planned is not None and bool(planned.options.get("faces"))
    mappings = [record if isinstance(record, Mapping) else {} for record in records]
    roof_faces = FaceRecords.roof_faces(state.request.document[InventoryPaths.ROOT])
    orienting = MeasureRegistry.orienting_record(mappings, lambda record: MeasureRegistry.record_area_in_m2(record, roof_faces) or 0.0)
    collector = state.house.solar_thermal_system
    summed = MeasureRegistry.COLLECTOR_SUMMED_NOTE.format(
        count=len(records), faces="; ".join(MeasureRegistry.describe_face(record) for record in mappings)
    )
    for index, record in enumerate(mappings):
        area = MeasureRegistry.record_area_in_m2(record, roof_faces)
        for name, field_name in (
            (FaceRecords.SHARE, Targets.COLLECTOR_AREA), ("azimuth_in_degree", Targets.AZIMUTH), ("tilt_in_degree", Targets.TILT),
        ):
            if name not in record:
                continue
            path = f"{key}.faces[{index}].{name}"
            target = Targets.describe(Targets.SOLAR_THERMAL, field_name)
            value = getattr(collector, field_name) if collector is not None else None
            if replaced:
                state.report.approximated(
                    path, "the solar_thermal_system measure states its own faces, which the new collector is simulated with",
                    target=target, value=record[name],
                )
            elif name == FaceRecords.SHARE and area is None:
                state.report.approximated(
                    path, "the face this record names is not listed with an area_in_m2, so its share gives no area",
                    target=target, value=record[name],
                )
            elif len(records) == 1 or (name != FaceRecords.SHARE and index == orienting):
                state.report.used(path, target, value=value)
            else:
                state.report.approximated(path, summed, target=target, value=record[name])


def _report_face_areas(state: _TranslationState, roof_faces: Sequence[Mapping[str, Any]]) -> None:
    """Report the area of every roof face a simulated collector record takes its share of, ``used``.

    The collector's area is each record's share of its face's ``area_in_m2``
    (:meth:`MeasureRegistry.record_area_in_m2`), so that face's area is a value the run simulates.
    """
    for record in _simulated_records(state, "solar_thermal_system"):
        found = FaceRecords.find(roof_faces, record)
        if found is None or MeasureRegistry.record_area_in_m2(record, roof_faces) is None:
            continue
        path = f"{InventoryPaths.ROOF_FACES}[{found}].{FaceRecords.FACE_AREA}"
        if not state.report.covers(path):
            state.report.used(
                path, Targets.describe(Targets.SOLAR_THERMAL, Targets.COLLECTOR_AREA), value=roof_faces[found][FaceRecords.FACE_AREA],
                note="the collector covers its record's share of this area",
            )


class UnstatedKeys:
    """What HiSim takes for an ``already_performed_measures`` key that states ``none`` or nothing (§4).

    The stages report the keys whose ``none`` or null reaches a target -- the generator's
    neighbours, the array, the battery, the collector, the ventilation, the tank insulation. Every
    other key's ``none`` or null is one ``defaulted`` line here, at the key, with the sentence below:
    the windows and the doors keep the TABULA row's values, an insulation key the variant's U-value,
    an unmodelled measure nothing at all.
    """

    #: key -> what HiSim takes when the key says none or nothing.
    SENTENCES: ClassVar[Dict[str, str]] = {
        "windows": "the TABULA variant's window values stand",
        "external_doors": "the TABULA variant's door values stand (HiSim's estimated door for a row without one)",
        "temperature_setpoints": "the Building's own heating setpoint stands, and there is no cooling setpoint",
        "air_conditioners": "no air conditioner",
    }

    #: The sentence of an insulation key, and of every other key no stage reports.
    INSULATION: ClassVar[str] = "no existing layer: the element keeps the U-value of the TABULA variant"
    OTHER: ClassVar[str] = "nothing to simulate"

    @classmethod
    def sentence(cls, key: str) -> str:
        """Return what HiSim takes for one key stated as ``none`` or null."""
        if key in cls.SENTENCES:
            return cls.SENTENCES[key]
        if key.endswith("_insulation") and key != "hot_water_tank_and_pipe_insulation":
            return cls.INSULATION
        return cls.OTHER


def _unstated_keys(state: _TranslationState) -> None:
    """Report every ``already_performed_measures`` key the request states as ``none`` or null and no stage reported."""
    stated = state.stated(InventoryPaths.MEASURES)
    if not isinstance(stated, Mapping):
        return
    for key, value in stated.items():
        path = InventoryPaths.occurrence(str(key))
        if isinstance(value, Mapping) or state.report.has(path):
            continue
        planned = state.planned(str(key)) is not None
        if value == InventorySchema.NOT_PERFORMED and not planned:
            state.report.approximated(path, f"none: {UnstatedKeys.sentence(str(key))}, which is what the value states; it selects nothing", value=value)
        elif value == InventorySchema.NOT_PERFORMED:
            state.report.used(
                path, "the house before the package", value=value,
                note=f"none on the building, the house the reference simulates; the package's {key} measure installs one",
            )
        elif planned:
            state.report.defaulted(
                path, InventorySchema.NOT_PERFORMED, target="the house before the package",
                note=f"nobody has said on the building, so none in the house the reference simulates; the package's {key} measure installs one",
            )
        else:
            state.report.defaulted(path, InventorySchema.NOT_PERFORMED, note=f"nobody has said: {UnstatedKeys.sentence(str(key))}")


def _missing_from_contract(state: _TranslationState) -> None:
    """Report the inputs v1 carried and the contract does not, one ``defaulted`` line each (§5, §8)."""
    versions = ContractFiles.contract_versions()
    for missing in MissingFromContract.INPUTS:
        state.report.missing(missing.path, missing.value, MissingFromContract.note_of(missing, versions))


def _unmodelled(state: _TranslationState) -> None:
    """Report the leaves no stage claimed: the wrapper's and everything on the list.

    This is the fail-loud rule in one place. Every leaf the request carried that still has no
    line is asked of ``not_implemented_yet.yaml`` (:meth:`_TranslationState.listed`), and a leaf the
    list does not carry fails the translator's build. Nothing is dropped, and nothing is refused.
    """
    state.report.used(
        InventoryPaths.SCHEMA_VERSION,
        "the translator itself",
        value=state.request.schema_version,
        note=f"this build implements calculation-request schema version {state.request.schema_version}",
    )
    commit = ContractFiles.contract_commit()
    for name, value in ContractFiles.contract_versions().items():
        state.report.used(
            f"{InventoryPaths.CONTRACT}.{name}",
            "the translator itself",
            value=value,
            note=f"the contract revision this release vendors (renovisor-api-contract {commit[:7]})",
        )
    _empty_occurrences(state)
    for path in MappingReport.request_leaves(state.request.document):
        if state.report.covers(path):
            continue
        value = _leaf_value(state.request.document, path)
        replaced_by = _replaced_by(state, path)
        if replaced_by is not None:
            state.report.approximated(
                path,
                f"the {replaced_by} measure replaced the device this value described; the new one is "
                "what the measure states",
                value=value,
            )
            continue
        state.listed(path, value)


def _empty_occurrences(state: _TranslationState) -> None:
    """Report every occurrence the building states as ``{}``: it has the thing, and nothing more (§3.3.6).

    ``{}`` carries no leaf, so nothing else would account for it. The list is asked as for any
    occurrence leaf (an existing insulation layer, a unit HiSim has no model for); a key it does not
    carry is ``used``, every option at its default.
    """
    stated = state.stated(InventoryPaths.MEASURES)
    if not isinstance(stated, Mapping):
        return
    for key, value in stated.items():
        path = InventoryPaths.occurrence(str(key))
        if value != {} or state.report.covers(path):
            continue
        entry = state.whitelist.match(Unmapped(path), state.raw) or state.whitelist.match(Unmapped.measure(str(key)), state.raw)
        if entry is not None:
            state.report.not_implemented_yet(path, entry.note, value=value)
        else:
            state.report.used(path, "the house model", value=value, note="the building has it; every option takes its default")


#: The device occurrences a measure replaces whole rather than edits, with the house block it writes.
_REPLACING_MEASURES: Dict[str, str] = {
    "photovoltaic_system": HousePaths.PV_SYSTEM,
    "battery_system": HousePaths.BATTERY,
}


def _replaced_by(state: _TranslationState, path: str) -> Optional[str]:
    """Return the measure that replaced the device occurrence one request leaf lies in, or ``None``.

    The photovoltaic and the battery measure describe the new device, not an addition to the old
    one (§7.7), so a value of the building's own array or battery has nothing left to size once the
    package replaces it -- unless the list carries it, in which case it is listed as ever.
    """
    for measure_id, block in _REPLACING_MEASURES.items():
        prefix = f"{InventoryPaths.occurrence(measure_id)}."
        if not (path.startswith(prefix) and _writes(state, block)):
            continue
        item = InventoryPaths.measure_item(path)
        value = _leaf_value(state.request.document, path)
        listed = state.whitelist.match(Unmapped(path, value), state.raw) or (
            item is not None and state.whitelist.match(Unmapped.measure(str(item), value), state.raw)
        )
        if not listed:
            return measure_id
    return None


def _writes(state: _TranslationState, house_path: str) -> bool:
    """Return whether a measure of the package wrote one house-model path."""
    return house_path in state.applied.written_paths


def _contains(document: Mapping[str, Any], path: str) -> bool:
    """Return whether a request carries one dotted path, ``[i]`` steps included, even with a null value."""
    current: Any = document
    for part in _steps(path):
        if isinstance(part, int):
            if not isinstance(current, list) or part >= len(current):
                return False
        elif not isinstance(current, Mapping) or part not in current:
            return False
        current = current[part]
    return True


def _leaf_value(document: Mapping[str, Any], path: str) -> Any:
    """Return the value a request carries at one dotted path, ``[i]`` steps included, or ``None``."""
    if not _contains(document, path):
        return None
    current: Any = document
    for part in _steps(path):
        current = current[part]
    return current


def _steps(path: str) -> List[Any]:
    """Return the keys and list indices of one dotted path: ``a.b[2].c`` is ``["a", "b", 2, "c"]``."""
    steps: List[Any] = []
    for part in path.split("."):
        name, _, rest = part.partition("[")
        if name:
            steps.append(name)
        while rest:
            index, _, rest = rest.partition("]")
            steps.append(int(index))
            rest = rest[1:] if rest.startswith("[") else rest
    return steps


def translate(
    request: Request,
    applied: AppliedPackage,
    base_files_directory: Path,
    whitelist: Optional[Whitelist] = None,
) -> TranslatedSystem:
    """Translate one renovated house with the committed tables, in one call.

    Args:
        request: The validated request.
        applied: What applying the package came to.
        base_files_directory: Where the recorded twins live.
        whitelist: The parsed list; the committed one when omitted.

    Returns:
        The translated system.

    Raises:
        TranslatorError: For an unmapped and unlisted leaf, a broken diff rule or a file that
            does not load back.
    """
    return Translator(base_files_directory, whitelist).translate(request, applied)

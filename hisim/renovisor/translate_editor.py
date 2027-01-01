"""Energy-system document editor, structural diff rule, and constructor swap definitions for RenoVisor."""

from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar, Dict, Mapping, Optional, Sequence, Tuple

from hisim.energy_system.model import (
    ComponentEntry,
    ConstructorCall,
    EnergySystemFile,
    Group,
    Variant,
    VariantOption,
)
from hisim.renovisor.whitelist import TranslatorError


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


def config_with_constructor_args_of(entry: Optional[ComponentEntry]) -> Mapping[str, Any]:
    """Every configuration field of one entry: its config block merged with its constructor arguments.

    A constructor argument wins, because it is what the constructor will put on the config.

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


def design_temperature_of(entry: Optional[ComponentEntry]) -> Optional[float]:
    """The outside design temperature one ``Weather`` entry's constructor carries, or ``None``.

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

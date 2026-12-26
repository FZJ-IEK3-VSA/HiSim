"""Energy-system document editor, the rule of permitted changes, and constructor swap definitions for RenoVisor."""

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from typing import AbstractSet, Any, ClassVar, Dict, Mapping, Optional, Sequence, Tuple

from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.imports_model import ImportEntry, InstanceEntry
from hisim.energy_system.model import (
    ComponentEntry,
    ConstructorCall,
    EnergySystemFile,
)
from hisim.renovisor.whitelist import TranslatorError


@lru_cache(maxsize=1)
def default_assembly_resolver() -> AssemblyResolver:
    """Return a single process-cached default :class:`AssemblyResolver`."""
    return AssemblyResolver.default()


class EditKind(str, Enum):
    """What kind of change one :class:`Edit` is.

    They are the permitted kinds of change plus the document's own name and description,
    which carry no simulated meaning.
    """

    CONSTRUCTOR_SWAP = "CONSTRUCTOR_SWAP"
    CONFIG_VALUE = "CONFIG_VALUE"
    IMPORT_PARAMETER = "IMPORT_PARAMETER"
    IMPORT_ASSEMBLY = "IMPORT_ASSEMBLY"
    IMPORT_INSTALLATION_YEAR = "IMPORT_INSTALLATION_YEAR"
    IMPORT_PRESENCE = "IMPORT_PRESENCE"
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
    """A translation that produced a file :class:`ImportRule` or the loader will not accept.

    It is a bug in this package, not in the request: exit 3 like every other translator error.
    """


class DocumentPaths:
    """The dotted spellings of the places in an energy-system document the translator touches.

    Spelled once so that an :class:`Edit`'s location, the diff check's messages and the map
    page's hunk annotations all name the same place the same way.
    """

    #: The top-level blocks.
    COMPONENTS: ClassVar[str] = "components"
    IMPORTS: ClassVar[str] = "imports"

    #: The keys of one component entry.
    CONFIG: ClassVar[str] = "config"
    PRESET: ClassVar[str] = "preset"
    CONSTRUCTOR: ClassVar[str] = "constructor"

    @classmethod
    def config_field(cls, component: str, field_name: str) -> str:
        """Return the dotted location of one component's configuration field."""
        return f"{cls.COMPONENTS}.{component}.{cls.CONFIG}.{field_name}"

    @classmethod
    def constructor_of(cls, component: str) -> str:
        """Return the dotted location of one component's constructor call."""
        return f"{cls.COMPONENTS}.{component}.{cls.CONSTRUCTOR}"

    @classmethod
    def import_parameter(cls, import_key: str, parameter: str, instance_key: Optional[str] = None) -> str:
        """Return the dotted location of one import or instance parameter."""
        if instance_key is not None:
            return f"{cls.IMPORTS}.{import_key}.instances.{instance_key}.{parameter}"
        return f"{cls.IMPORTS}.{import_key}.parameters.{parameter}"

    @classmethod
    def import_assembly(cls, import_key: str) -> str:
        """Return the dotted location of one import's chosen assembly."""
        return f"{cls.IMPORTS}.{import_key}.assembly"

    @classmethod
    def import_installation_year(cls, import_key: str, instance_key: Optional[str] = None) -> str:
        """Return the dotted location of the reserved installation_year field of one import, or of one instance of it."""
        if instance_key is not None:
            return f"{cls.IMPORTS}.{import_key}.instances.{instance_key}.installation_year"
        return f"{cls.IMPORTS}.{import_key}.installation_year"

    @classmethod
    def import_presence(cls, import_key: str) -> str:
        """Return the dotted location of one optional import's presence."""
        return f"{cls.IMPORTS}.{import_key}"


@dataclass(frozen=True)
class ConstructorSwap:
    """One component whose recorded preset is replaced by a named constructor.

    Three components of every base file are parameterised by an identifier out of an open space -- a
    TABULA code, a weather station, a LoadProfileGenerator household -- rather than by a handful
    of variants, which is why HiSim gives each of them a named constructor and why a preset
    cannot express what a particular dwelling needs.

    Args:
        component_key: The key in the base file, e.g. ``"Building"``.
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

    #: The building: its TABULA code, floor area and apartment count are constructor arguments, so a
    #: recorded apartment count goes.
    BUILDING: ClassVar[ConstructorSwap] = ConstructorSwap(
        component_key="Building",
        constructor="for_tabula_code",
        removed_config_keys=("number_of_apartments",),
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
        component_key="Household",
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
    """A base file being edited: its components outside the assemblies, its imports, its name and description.

    The model is a frozen pydantic document, so this class keeps the mutable working copy in one place and builds the
    frozen model once at the end.

    Args:
        model: The base file as :func:`~hisim.energy_system.loader.load_energy_system` returned it.
    """

    def __init__(self, model: EnergySystemFile) -> None:
        """Take a mutable working copy of the document's components and imports."""
        self._model = model
        self._components: Dict[str, ComponentEntry] = dict(model.components)
        self._imports: Dict[str, ImportEntry] = dict(model.imports)
        self._name = model.name
        self._description = model.description

    def has(self, component: str) -> bool:
        """Return whether the house has a component of that name outside its assemblies."""
        return component in self._components

    def entry(self, component: str) -> ComponentEntry:
        """Return the entry of one component of the house.

        Raises:
            KeyError: When the house has no component of that name.
        """
        return self._components[component]

    def set_config(self, component: str, field: str, value: Any) -> None:
        """Write one configuration value onto one component of the house.

        A value already present under that key is replaced; a new key is appended, which keeps
        the emitted order stable because the parametriser writes leaves in a fixed order.

        Args:
            component: The component's recorded key.
            field: The configuration field's HiSim name.
            value: The value, as the inventory carries it.

        Raises:
            KeyError: When the house has no component of that name.
        """
        entry = self._components[component]
        config = dict(entry.config)
        config[field] = value
        self._components[component] = entry.model_copy(update={"config": config})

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
            KeyError: When the house has no component of that name.
        """
        entry = self._components[component]
        config = {key: value for key, value in entry.config.items() if key not in set(removed_config_keys)}
        self._components[component] = entry.model_copy(
            update={"preset": None, "constructor": ConstructorCall(name=constructor, arguments=dict(arguments)), "config": config}
        )

    def has_import(self, import_key: str) -> bool:
        """Return whether the document currently carries an import of that key."""
        return import_key in self._imports

    def import_entry(self, import_key: str) -> ImportEntry:
        """Return one import entry by key."""
        return self._imports[import_key]

    def set_import_parameter(
        self, import_key: str, parameter: str, value: Any, *, instance_key: Optional[str] = None
    ) -> None:
        """Set one parameter on an import or on a named instance of an import.

        Raises:
            TranslateError: If the import has no instance of that name. A misspelled name would otherwise add a second device.
        """
        entry = self._imports[import_key]
        if instance_key is not None:
            instances = dict(entry.instances or {})
            if instance_key not in instances:
                raise TranslateError(f"'imports.{import_key}.instances' has no '{instance_key}'; it has {', '.join(sorted(instances)) or 'none'}")
            instance = instances[instance_key]
            params = dict(instance.parameters)
            params[parameter] = value
            instances[instance_key] = instance.model_copy(update={"parameters": params})
            self._imports[import_key] = entry.model_copy(update={"instances": instances})
            return
        params = dict(entry.parameters)
        params[parameter] = value
        self._imports[import_key] = entry.model_copy(update={"parameters": params})

    def set_import_assembly(self, import_key: str, assembly: str) -> None:
        """Replace the library assembly selected by one import."""
        entry = self._imports[import_key]
        self._imports[import_key] = entry.model_copy(update={"assembly": assembly})

    def set_import_instances(self, import_key: str, instance_keys: Sequence[str]) -> None:
        """Give one import these instances and no others, each without a parameter, to be written afterwards."""
        instances = {key: InstanceEntry(name=key) for key in instance_keys}
        self._imports[import_key] = self._imports[import_key].model_copy(update={"instances": instances})

    def set_import_installation_year(self, import_key: str, year: int, *, instance_key: Optional[str] = None) -> None:
        """Set the reserved installation_year field on one import, or on one named instance of it."""
        entry = self._imports[import_key]
        if instance_key is not None:
            instances = dict(entry.instances or {})
            instances[instance_key] = instances[instance_key].model_copy(update={"installation_year": year})
            self._imports[import_key] = entry.model_copy(update={"instances": instances})
            return
        self._imports[import_key] = entry.model_copy(update={"installation_year": year})

    def drop_imports(self, import_keys: Sequence[str]) -> None:
        """Drop optional imports and strip every optional-bind entry pointing to them."""
        dropped: AbstractSet[str] = frozenset(import_keys)
        for key in dropped:
            self._imports.pop(key, None)
        self._imports = {
            name: _strip_optional_binds(entry, dropped) for name, entry in self._imports.items()
        }
        self._components = {
            name: _strip_optional_binds(entry, dropped) for name, entry in self._components.items()
        }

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
                "imports": dict(self._imports),
            }
        )


def _strip_optional_binds(entry: Any, dropped: AbstractSet[str]) -> Any:
    """Return a component or import entry with optional-bind entries naming dropped imports removed."""
    verbs = entry.verbs
    kept = {
        port: partner
        for port, partner in verbs.optional_bind.items()
        if partner.split(".", 1)[0] not in dropped
    }
    if len(kept) == len(verbs.optional_bind):
        return entry
    return entry.model_copy(update={"verbs": verbs.model_copy(update={"optional_bind": kept})})


class ImportRule:
    """What a translated composed file may change of its base file.

    Permitted are the file's name and description, the configuration values and the three constructor swaps of the base
    file's own components, leaving out the imports ``pv`` and ``battery``, and ``control`` too where the battery is left
    out, with the ``optional-bind`` lines that name them, the names and the number of the solar arrays with the
    installation year of each, the other type of the same boiler, the installation year of ``heating``, and other values
    for the parameters of the assemblies and their instances within the declared ranges.
    """

    #: The imports a house may be without.
    OPTIONAL_IMPORTS: ClassVar[AbstractSet[str]] = frozenset({"pv", "battery", "control"})

    #: The import whose instances the translator decides: one array per face of the roof.
    SOLAR_ARRAYS: ClassVar[str] = "pv"

    #: The heating assemblies a base file's may be exchanged for: the same boiler in both types.
    BOILER_SIBLINGS: ClassVar[Mapping[str, AbstractSet[str]]] = {
        "heating/gas_condensing_boiler": frozenset({"heating/gas_condensing_boiler", "heating/gas_conventional_boiler"}),
        "heating/oil_boiler": frozenset({"heating/oil_boiler", "heating/oil_condensing_boiler"}),
    }

    #: The top-level keys a translated document may differ in.
    MUTABLE_TOP_LEVEL_KEYS: ClassVar[Tuple[str, ...]] = ("name", "description")

    #: What a constructor swap replaces in a component's entry.
    SWAPPABLE_ENTRY_KEYS: ClassVar[Tuple[str, ...]] = ("preset", "constructor", "config")

    @classmethod
    def same_keys(cls, base: Mapping[str, Any], translated: Mapping[str, Any], location: str) -> None:
        """Raise when two mappings do not carry exactly the same keys."""
        added = sorted(set(translated) - set(base))
        removed = sorted(set(base) - set(translated))
        if added:
            raise TranslateError(f"{location}: it adds {', '.join(added)}")
        if removed:
            raise TranslateError(f"{location}: it removes {', '.join(removed)}")

    @classmethod
    def check(cls, base: Mapping[str, Any], translated: Mapping[str, Any]) -> None:
        """Raise :class:`TranslateError` on the first difference between two rendered documents that is not permitted."""
        cls.same_keys(base, translated, "the document's top level")
        base_imports = base.get(DocumentPaths.IMPORTS, {})
        trans_imports = translated.get(DocumentPaths.IMPORTS, {})
        dropped = frozenset(set(base_imports) - set(trans_imports))
        added_imports = sorted(set(trans_imports) - set(base_imports))
        if added_imports:
            raise TranslateError(f"imports: it adds {', '.join(added_imports)}")
        illegal_drops = sorted(dropped - cls.OPTIONAL_IMPORTS)
        if illegal_drops:
            raise TranslateError(f"imports: it removes non-optional import(s) {', '.join(illegal_drops)}")
        if "control" in dropped and "battery" not in dropped:
            raise TranslateError("imports: a battery needs the control import, so control may only be dropped with it")

        for key in base:
            if key in cls.MUTABLE_TOP_LEVEL_KEYS:
                continue
            if key == DocumentPaths.COMPONENTS:
                cls._components(base[key], translated[key], dropped)
            elif key == DocumentPaths.IMPORTS:
                cls._imports(base_imports, trans_imports, dropped)
            elif base[key] != translated[key]:
                raise TranslateError(f"the top-level key '{key}'")

    @classmethod
    def _components(
        cls, base: Mapping[str, Any], translated: Mapping[str, Any], dropped: AbstractSet[str]
    ) -> None:
        """Check site components: same keys, allowed config/constructor edits, only dropped optional-binds."""
        cls.same_keys(base, translated, DocumentPaths.COMPONENTS)
        for name in base:
            swappable = name in ConstructorSwaps.component_keys()
            b_entry, t_entry = base[name], translated[name]
            for key in sorted(set(b_entry) | set(t_entry)):
                if key == DocumentPaths.CONFIG:
                    continue
                if key in cls.SWAPPABLE_ENTRY_KEYS and swappable:
                    continue
                if key == "optional-bind":
                    cls._check_optional_bind(b_entry.get(key, {}), t_entry.get(key, {}), dropped, f"components.{name}")
                    continue
                if b_entry.get(key) != t_entry.get(key):
                    raise TranslateError(f"'components.{name}.{key}'")

    @classmethod
    def _imports(
        cls,
        base: Mapping[str, Any],
        translated: Mapping[str, Any],
        dropped: AbstractSet[str],
    ) -> None:
        """Check surviving imports against the base file and the assembly library."""
        for name, t_entry in translated.items():
            b_entry = base[name]
            base_assembly = b_entry["assembly"]
            trans_assembly = t_entry["assembly"]
            allowed_assemblies = cls.BOILER_SIBLINGS.get(base_assembly, frozenset({base_assembly}))
            if trans_assembly not in allowed_assemblies:
                raise TranslateError(f"'imports.{name}.assembly': {trans_assembly!r} not allowed for base {base_assembly!r}")
            for key in sorted(set(b_entry) | set(t_entry)):
                if key in ("assembly", "parameters", "instances"):
                    continue
                if key == "installation_year" and name == "heating":
                    continue
                if key == "optional-bind":
                    cls._check_optional_bind(b_entry.get(key, {}), t_entry.get(key, {}), dropped, f"imports.{name}")
                    continue
                if b_entry.get(key) != t_entry.get(key):
                    raise TranslateError(f"'imports.{name}.{key}'")
            resolved = default_assembly_resolver().resolve(trans_assembly, f"imports.{name}")
            declared = resolved.model.parameters
            cls._check_parameters(b_entry.get("parameters", {}), t_entry.get("parameters", {}), declared, f"imports.{name}.parameters")
            instances = t_entry.get("instances") or {}
            if name == cls.SOLAR_ARRAYS:
                for array, body in instances.items():
                    cls._check_parameters({}, cls._parameters_of(body), declared, f"imports.{name}.instances.{array}")
            else:
                cls._check_instances(b_entry.get("instances") or {}, instances, declared, f"imports.{name}.instances")

    @classmethod
    def _check_instances(
        cls, base: Mapping[str, Any], translated: Mapping[str, Any], declared: Mapping[str, Any], location: str
    ) -> None:
        """Require the base file's instances, neither more nor fewer, each with permitted parameters and its own installation year and quote."""
        cls.same_keys(base, translated, location)
        for name, body in translated.items():
            for key in ImportEntry.RESERVED_KEYS:
                if base[name].get(key) != body.get(key):
                    raise TranslateError(f"'{location}.{name}.{key}'")
            cls._check_parameters(cls._parameters_of(base[name]), cls._parameters_of(body), declared, f"{location}.{name}")

    @staticmethod
    def _parameters_of(instance: Mapping[str, Any]) -> Dict[str, Any]:
        """The parameters an instance states, without the keys every instance may have, such as its installation year."""
        return {key: value for key, value in instance.items() if key not in ImportEntry.RESERVED_KEYS}

    @classmethod
    def _check_optional_bind(
        cls,
        base_bind: Mapping[str, Any],
        trans_bind: Mapping[str, Any],
        dropped: AbstractSet[str],
        location: str,
    ) -> None:
        """Allow optional-bind to drop only entries whose partner names a dropped optional import."""
        expected = {
            port: partner
            for port, partner in base_bind.items()
            if str(partner).split(".", 1)[0] not in dropped
        }
        if dict(trans_bind) != expected:
            raise TranslateError(f"'{location}.optional-bind'")

    @classmethod
    def _check_parameters(
        cls, base: Mapping[str, Any], written: Mapping[str, Any], declared: Mapping[str, Any], location: str
    ) -> None:
        """Require every parameter of the base file, and every written one to exist on the assembly and lie within its declared range/values."""
        lost = sorted(set(base) - set(written))
        if lost:
            raise TranslateError(f"'{location}': it removes {', '.join(lost)}")
        for param_name, value in written.items():
            if param_name not in declared:
                raise TranslateError(f"'{location}.{param_name}': unknown assembly parameter")
            decl = declared[param_name]
            if decl.range is not None and isinstance(value, (int, float)) and not isinstance(value, bool):
                low, high = decl.range
                if not low <= value <= high:
                    raise TranslateError(
                        f"'{location}.{param_name}': value {value!r} outside declared range [{low}, {high}]"
                    )
            if decl.values is not None and value not in decl.values:
                raise TranslateError(
                    f"'{location}.{param_name}': value {value!r} not in declared values {decl.values!r}"
                )


def config_with_constructor_args_of(entry: Optional[ComponentEntry]) -> Mapping[str, Any]:
    """Every configuration field of one entry: its config block merged with its constructor arguments.

    A constructor argument wins, because it is what the constructor will put on the config.

    Args:
        entry: The component entry, or ``None`` when the house has none.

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
        entry: The ``Weather`` entry, or ``None`` when the house has none.

    Returns:
        The temperature in degrees Celsius, or ``None`` when the entry states none.
    """
    constructor = getattr(entry, "constructor", None) if entry is not None else None
    arguments = getattr(constructor, "arguments", None) if constructor is not None else None
    if not isinstance(arguments, Mapping):
        return None
    value = arguments.get("heating_reference_temperature_in_celsius")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

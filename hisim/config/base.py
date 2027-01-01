"""Configuration base classes: component identity, config base, display config.

Part of the layered ``hisim.config`` package (see the package ``__init__`` for the
layering rule). Holds the three classes every component configuration is built from,
moved verbatim out of ``hisim/component.py``:

    1. class ComponentID - the structured, immutable identity of one component instance.
    2. class ConfigBase - the base class of every component configuration dataclass.
    3. class DisplayConfig - how a component is presented in postprocessing.

and the one error a component raises when it refuses its configuration,
``ConfigurationRefusedError``.

The module imports nothing from outside the ``hisim.config`` package, which is what lets
the sizing machinery be reachable from ``ConfigBase`` (``resolve``/``auto_fields``
delegate to :mod:`hisim.config.sizing`) without closing an import cycle through
``hisim/component.py``.
"""

from __future__ import annotations

import copy
import dataclasses as dc
import enum
import importlib
import sys
import types
import typing
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Optional, Tuple, TypeVar

from dataclasses_json import config as dataclasses_json_config
from dataclasses_json import dataclass_json

# Imported from the submodules rather than through the package, so that this module
# stays importable while ``hisim/config/__init__.py`` is still executing its own first
# line. The aliases keep the module-level functions reachable from the identically named
# ``ConfigBase`` methods that delegate to them.
from hisim.config.context import SizingContext
from hisim.config.names import NameSyntax
from hisim.config.presets import check_builder_declarations
from hisim.config.sizing import (
    SizedFieldMetadata,
    _sizable_decoder,
    auto_fields as sizing_auto_fields,
    resolve_config as sizing_resolve_config,
)


def _field_names_under_construction(config_class: type) -> List[str]:
    """Names that will become dataclass fields of a class whose body has just executed.

    ``dataclasses.fields`` cannot be used yet — the ``@dataclass`` decorator has not run
    when ``__init_subclass__`` fires — so the names are read from the class's own
    annotations plus the fields its bases already contributed. ``ClassVar`` annotations are
    skipped because they never become fields; they are recognised textually, since with
    postponed evaluation an annotation is a string and resolving it here would import every
    module a config's annotations mention.
    """
    inherited = list(getattr(config_class, "__dataclass_fields__", {}))
    own = config_class.__dict__.get("__annotations__", {})
    declared = [
        name for name, annotation in own.items() if not str(annotation).replace("typing.", "").startswith("ClassVar")
    ]
    return inherited + declared


def _sizable_enum_type(annotation: Any, owner_module: Optional[types.ModuleType]) -> Optional[type]:
    """Reads the enum a ``Sizable[SomeEnum]`` annotation names, or ``None`` for anything else.

    The annotation of a field is either the live object — ``Sizable[X]`` expands to a union
    containing ``X`` — or, in a module with postponed evaluation, the source text of it. Both
    forms occur across HiSim's component modules, so both are read: the live form by walking
    the union's members, the textual form by looking the inner name up in the module that
    declared the field, where the enum is necessarily already defined or imported.

    Args:
        annotation: The annotation as it appears in the class's own ``__annotations__``.
        owner_module: The module the config class is being defined in, or ``None`` when it
            cannot be located, in which case a textual annotation cannot be resolved.

    Returns:
        The enum class the field holds, or ``None`` when the field is not an enum-typed
        sizable field or the annotation cannot be resolved.
    """
    if not isinstance(annotation, str):
        for argument in typing.get_args(annotation):
            if isinstance(argument, type) and issubclass(argument, enum.Enum):
                return argument
        return None
    text = annotation.strip()
    prefix, suffix = "Sizable[", "]"
    if not text.startswith(prefix) or not text.endswith(suffix) or owner_module is None:
        return None
    parts = text[len(prefix): -len(suffix)].strip().split(".")
    resolved: Any = getattr(owner_module, parts[0], None)
    for part in parts[1:]:
        resolved = getattr(resolved, part, None)
    return resolved if isinstance(resolved, type) and issubclass(resolved, enum.Enum) else None


def _complete_sizable_enum_codecs(config_class: type) -> None:
    """Gives every enum-typed sizable field a wire decoder that yields the member and names the field.

    A sizable field replaces the serialization layer's own decoder with one that understands
    the ``AUTO`` sentinel, and that replacement is what makes an enum-typed sizable field a
    trap: were the declaration not completed here, a field declared without ``value_type``
    would leave the member name read from a file a plain string. Because HiSim's config enums
    derive from ``str``, the mistake is invisible to every equality comparison and shows up
    only where a component compares by identity — so the declaration is completed here
    instead of being left to be remembered.

    The decoder is installed for a field that declared its ``value_type`` too, because only
    here is the field's name known: ``sized_field`` builds its decoder before the field has a
    name, so its refusal of a misspelled member could not say which field was misspelled.
    Example: ``heating_system: Sizable[HeatDistributionSystemType]`` on
    ``HeatDistributionConfig`` gets a decoder that turns ``"FLOORHEATING"`` into
    ``HeatDistributionSystemType.FLOORHEATING`` and refuses ``"FLOOR"`` naming
    ``HeatDistributionConfig.heating_system``.

    Runs while the subclass object is created, before its ``@dataclass`` decorator has turned
    the field descriptors into fields, which is the last moment at which the descriptor can
    still be edited. A field whose annotation cannot be resolved is left alone: the check can
    only strengthen a declaration it understands, never weaken one it does not. A field that
    declared a ``value_type`` which is not an enum (``str`` for a weather identity) keeps the
    decoder it declared.

    Args:
        config_class: The configuration class whose body has just executed.
    """
    owner_module = sys.modules.get(config_class.__module__)
    for field_name, annotation in config_class.__dict__.get("__annotations__", {}).items():
        descriptor = config_class.__dict__.get(field_name)
        if not isinstance(descriptor, dc.Field):
            continue
        metadata = dict(descriptor.metadata)
        if SizedFieldMetadata.LAW not in metadata:
            continue
        declared_type = metadata.get(SizedFieldMetadata.VALUE_TYPE)
        if declared_type is None:
            enum_type = _sizable_enum_type(annotation, owner_module)
        elif isinstance(declared_type, type) and issubclass(declared_type, enum.Enum):
            enum_type = declared_type
        else:
            enum_type = None
        if enum_type is None:
            continue
        json_config = dict(metadata.get("dataclasses_json", {}))
        json_config["decoder"] = _sizable_decoder(enum_type, f"{config_class.__name__}.{field_name}")
        metadata["dataclasses_json"] = json_config
        metadata[SizedFieldMetadata.VALUE_TYPE] = enum_type
        descriptor.metadata = MappingProxyType(metadata)


def _check_component_identity(config_class: type) -> None:
    """Refuses a configuration class that does not say which component it configures.

    A configuration names its component in one line, ``MAIN_CLASS``; the one exception is a
    class that writes its own :py:meth:`ConfigBase.get_main_classname`, which a handful of
    test doubles with no real component do. A class that declares neither used to be accepted
    until something serialized it — a scenario dump, a recorded twin, the economics adapter —
    and only then raised, far from the class that forgot the line. Checking while the class
    body is being turned into a class moves that failure to the import that defines it.

    Example: ``class SolarThermalSystemConfig(ConfigBase)`` with
    ``MAIN_CLASS = "hisim.components.solar_thermal_system.SolarThermalSystem"`` passes; the
    same class body without that line raises ``TypeError`` naming ``SolarThermalSystemConfig``.

    Args:
        config_class: The configuration class whose body has just executed.

    Raises:
        TypeError: If the class neither carries a non-empty ``MAIN_CLASS`` (its own or an
            inherited one) nor defines ``get_main_classname`` anywhere below ``ConfigBase``;
            the message names the class and says what to declare.
    """
    if getattr(config_class, "MAIN_CLASS", ""):
        return
    if any(
        "get_main_classname" in ancestor.__dict__
        for ancestor in config_class.__mro__
        if ancestor is not ConfigBase
    ):
        return
    raise TypeError(
        f"{config_class.__name__} does not say which component it configures. Declare "
        f"MAIN_CLASS = \"<dotted path of the component class>\" on {config_class.__name__}, "
        "for example MAIN_CLASS = \"hisim.components.generic_pv_system.PVSystem\"."
    )


@dataclass_json
@dataclass(frozen=True)
class AddressStep:
    """One step of an assembly member's address: an import key and, where it has one, an instance.

    ``assemblies_spec.md`` §2.4 (D5): a member's identity is the import it came through, with the
    instance key where the import has instances, plus the member name. ``pv`` with instance ``east``
    is ``AddressStep("pv", "east")``; the single import ``heating`` is ``AddressStep("heating")``.
    Both keys obey the identifier rule, so neither contains the ``-`` a serialized address joins
    them with. In v1 a path has at most one step: assemblies do not nest (D26).
    """

    import_key: str
    instance: Optional[str] = None

    def __post_init__(self) -> None:
        """Validates both keys against the identifier rule.

        Raises:
            ValueError: If the import key, or a present instance key, is not an identifier.
        """
        NameSyntax.require_identifier(self.import_key, "import")
        if self.instance is not None:
            NameSyntax.require_identifier(self.instance, "instance")

    @property
    def parts(self) -> Tuple[str, ...]:
        """The keys this step contributes to a serialized address, in order."""
        return (self.import_key,) if self.instance is None else (self.import_key, self.instance)


@dataclass_json
@dataclass(frozen=True)
class ComponentID:
    """Structured, first-class identity of one component instance in a simulation.

    A component used to be identified by a loose pair of strings on its configuration
    (``name`` plus ``building_name``) that was collapsed into a runtime name by
    ``Component.get_component_name()`` depending on the ``multiple_buildings`` simulation
    parameter. ``ComponentID`` replaces that arrangement with a single immutable value
    object: ``name`` says what the component is, ``building`` says which building object it
    belongs to (``None`` for a plain single-building simulation), and ``unit`` says which
    sub-unit of that building (for example an apartment) owns it. Only ``name`` is required;
    the optional fields are simply absent when the surrounding simulation has no need for
    them.

    The unique runtime identifier is derived by the :py:attr:`key` property, which joins the
    fields that are actually present with underscores in the order *building*, *unit*,
    *name*. Absent fields contribute nothing at all, so ``ComponentID("Weather").key`` is
    ``"Weather"``, ``ComponentID("Weather", building="BUI1").key`` is ``"BUI1_Weather"`` and
    ``ComponentID("HeatPump", building="BUI1", unit="APT2").key`` is
    ``"BUI1_APT2_HeatPump"``. The key is derived-only: it is written into component names,
    output names and result columns, but it is never parsed back into its parts anywhere in
    HiSim. Code that needs to know the building or the unit of a component reads the
    structured fields instead.

    Because the key merely concatenates the present fields, two different tuples can in
    principle produce the same key (for example ``ComponentID("Pump", building="BUI1_APT2")``
    and ``ComponentID("Pump", building="BUI1", unit="APT2")``). No new mechanism is needed to
    catch that: such a collision shows up as two components claiming the same runtime name,
    and the existing duplicate-component-name check performed when outputs are registered
    with the simulator (see ``Simulator.add_component``) raises on it just as it does for any
    other accidental name clash.

    The class is frozen, so instances are hashable and safe to share between a configuration
    and everything derived from it; use :py:func:`dataclasses.replace` to obtain a variant.

    An assembly member (``assemblies_spec.md`` §2.4, D5) also carries its **address**: ``path``,
    the import it came through with its instance key, and ``assembly``, the library path of the
    assembly that owns it (informative: like ``display_name`` below, it takes no part in equality,
    hashing or the key, so one runtime name is one identity). ``name`` stays the member's own name
    inside its assembly, and the key joins building, unit and the serialized address, the path's
    keys and the name joined by ``-``: ``ComponentID("PVSystem", path=(AddressStep("pv", "east"),))``
    has the key ``"pv-east-PVSystem"``. ``display_name`` is the English label the member's
    ``display:`` template renders; it is presentation and takes no part in equality, hashing or the
    key. All three are left out of the serialized form while empty, so a component outside every
    assembly dumps, hashes and caches byte for byte as before.
    """

    name: str
    building: Optional[str] = None
    unit: Optional[str] = None
    path: Tuple[AddressStep, ...] = dc.field(
        default=(), metadata=dataclasses_json_config(exclude=lambda value: not value)
    )
    assembly: Optional[str] = dc.field(
        default=None, compare=False, metadata=dataclasses_json_config(exclude=lambda value: value is None)
    )
    display_name: Optional[str] = dc.field(
        default=None, compare=False, metadata=dataclasses_json_config(exclude=lambda value: value is None)
    )

    #: Building label used for grouping when a component carries no explicit building.
    #: Historically every configuration defaulted to the decorative string ``"BUI1"``, and
    #: postprocessing (KPI collection, OPEX/CAPEX tables, the webtool result JSON) keys its
    #: per-building groups by that string. Keeping the same label for building-less
    #: components means the grouping output of a single-building simulation is byte-for-byte
    #: what it was before ``ComponentID`` existed.
    DEFAULT_BUILDING_LABEL: ClassVar[str] = "BUI1"

    def __post_init__(self) -> None:
        """Validates the identity right after construction, one field at a time.

        Every present field has to be an identifier on its own, because the key joins them
        verbatim: a building label with a space or a leading digit would make the joined key
        fail the name rule at component construction with a message blaming the *name* for a
        string the author never typed. Rejecting each field here means the refusal names the
        field that is actually wrong, at the moment the identity is created — and a key built
        from valid identifier fields is an identifier by construction.

        Raises:
            ValueError: If ``name``, ``building`` or ``unit`` is present and not an
                identifier; the message names the offending field and the rule it broke.
        """
        NameSyntax.require_identifier(self.name, "component")
        if self.building is not None:
            NameSyntax.require_identifier(self.building, "building label")
        if self.unit is not None:
            NameSyntax.require_identifier(self.unit, "unit label")
        # A path given as a list (a JSON round trip) is frozen into the tuple the field declares,
        # so two equal identities hash alike.
        object.__setattr__(self, "path", tuple(self.path))
        for step in self.path:
            if not isinstance(step, AddressStep):
                raise ValueError(f"A component address step must be an AddressStep, not {step!r}.")

    @property
    def address(self) -> str:
        """The serialized address: the path's import and instance keys, then the name, joined by ``-``.

        Without a path this is the name itself. Like the key it is display-only and never parsed
        back (``assemblies_spec.md`` §2.4).
        """
        parts = [part for step in self.path for part in step.parts]
        return NameSyntax.ADDRESS_SEPARATOR.join(parts + [self.name])

    @property
    def key(self) -> str:
        """Derives the unique runtime identifier of this component.

        The key is the string that HiSim uses as the component name, as the prefix of every
        output's full name and therefore as the prefix of every result column. It is built by
        joining the present fields with ``"_"`` in the order building, unit, :attr:`address`;
        fields that are ``None`` simply do not appear, and without a path the address is the
        bare name. The key is derived-only and is never parsed back into its parts anywhere in
        the code base.
        """
        parts = [part for part in (self.building, self.unit, self.address) if part is not None]
        return "_".join(parts)

    if typing.TYPE_CHECKING:

        # pylint: disable-next=unused-argument
        def to_dict(self, encode_json: bool = False) -> Dict[str, Any]:
            """Stub for the dict dump that @dataclass_json injects at runtime."""
            raise NotImplementedError

        @classmethod
        # pylint: disable-next=unused-argument
        def from_dict(cls, kvs: Any, *, infer_missing: bool = False) -> "ComponentID":
            """Stub for the dict decoder that @dataclass_json injects at runtime."""
            raise NotImplementedError

    @property
    def building_label(self) -> str:
        """Returns the building this component is grouped under in postprocessing.

        Postprocessing aggregates results per building object (KPI collections, OPEX and
        CAPEX tables, the building-sizer and webtool JSON exports), and those groups need a
        string key even for components that carry no building of their own. This property
        returns :py:attr:`building` when it is set and :py:attr:`DEFAULT_BUILDING_LABEL`
        otherwise, which reproduces the historical behaviour where every configuration
        carried the decorative default building name.
        """
        return self.building if self.building is not None else self.DEFAULT_BUILDING_LABEL


#: The concrete configuration class ``resolve`` is called on, so the copy it returns keeps
#: that class for the type checker instead of widening to the base.
ConfigBaseT = TypeVar("ConfigBaseT", bound="ConfigBase")


def _rendered_for_report(value: Any) -> Any:
    """Renders one configuration value the way the report should read it.

    The report is prose meant for a human, so an enum-typed field is worth the value it
    is written and serialized as (``"NominalLoad"``) rather than the member spelling
    ``str`` gives it (``PtxOperationMode.NOMINAL_LOAD``), which puts a class name and a
    Python identifier into a line that is meant to name a setting. Containers are walked,
    because a field can hold a list, a tuple, a set or a dict of enum values; everything
    else is returned untouched, so every non-enum field renders exactly as before.
    """
    if isinstance(value, enum.Enum):
        return _rendered_for_report(value.value)
    if isinstance(value, dict):
        return {_rendered_for_report(key): _rendered_for_report(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_rendered_for_report(item) for item in value]
    if isinstance(value, tuple):
        rendered = tuple(_rendered_for_report(item) for item in value)
        # A namedtuple keeps its class, so the report keeps the field names it prints with.
        return type(value)(*rendered) if hasattr(value, "_fields") else rendered
    if isinstance(value, (set, frozenset)):
        return type(value)(_rendered_for_report(item) for item in value)
    return value


class ConfigurationRefusedError(ValueError):
    """A component refuses its configuration at construction: the values are each allowed, their combination is not.

    Example: a heat pump stated with a W55 SCOP above its W35 SCOP. Each SCOP lies in its own
    range, but no unit rated for 55 °C water outperforms its 35 °C rating, so the heat pump's
    constructor raises this error.

    It is a distinct type so that a caller can tell a configuration the component declines,
    on purpose and with a message, from a component that crashed. The assembly test harness
    relies on that: a sample of an assembly's parameter box that a member refuses this way is
    handled, not failed. It derives from ``ValueError``, so an existing ``except ValueError``
    still catches it.
    """


@dataclass
class ConfigBase:
    """Base class for all configurations.

    Every component configuration derives from this class and therefore carries exactly one
    identity field, :py:attr:`component_id`, which replaces the former ``name`` plus
    ``building_name`` string pair. In serialized form the identity is a nested object, i.e.
    ``{"component_id": {"name": ..., "building": ..., "unit": ...}}``.

    Serialization comes from the ``@dataclass_json`` decorator that every concrete config
    class carries, which dumps and parses the dataclass field names verbatim (snake_case).
    The :py:meth:`to_dict` defined here is only the fallback for the base class itself; a
    decorated subclass shadows it with the dataclasses_json implementation.
    """

    component_id: ComponentID

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Validates the named builders a config class declares, before it is a dataclass.

        Runs while the subclass object is created, which is *before* its ``@dataclass``
        decorator processes the annotations — the earliest moment at which both the
        decorated ``@preset``/``@constructor`` methods and the field names are visible.
        Checking here is what turns a builder name that shadows a field into an immediate,
        located error instead of a dataclass silently adopting the classmethod as that
        field's default value. The component identity is checked last, so a class that gets
        both wrong is told about the builder first, that being the more specific mistake.
        """
        super().__init_subclass__(**kwargs)
        check_builder_declarations(cls, _field_names_under_construction(cls))
        _complete_sizable_enum_codecs(cls)
        _check_component_identity(cls)

    #: Dotted import path of the component class this configuration configures, for example
    #: ``"hisim.components.generic_pv_system.PVSystem"``. Declaring it is how a configuration
    #: class says what it is a configuration *of*; :py:meth:`get_main_classname` resolves it,
    #: and ``__init_subclass__`` refuses a subclass that leaves it empty. The one way out is to
    #: override ``get_main_classname``, which a test double with no real component states
    #: deliberately; for a component configuration the one line here is the way.
    MAIN_CLASS: ClassVar[str] = ""

    #: The sizing facts this config class contributes to the scenario-wide fact pool
    #: (resolved engine-side before components are constructed). Empty for the vast majority of
    #: config classes; a class that *is* a fact source — the building, a boiler whose
    #: controller sizes from its power band — overrides it with a tuple of
    #: :class:`~hisim.config.contributions.FactContribution` declarations, usually assigned
    #: right below the class so the compute functions can be written as plain module
    #: functions. Declared here so that every config class has the attribute and the
    #: engine's contract is visible from the base class; the engine reads it by name via
    #: ``FactContribution.CLASS_ATTRIBUTE``. The element type stays ``Any`` deliberately:
    #: :mod:`hisim.config.base` avoids importing ``FactContribution`` at runtime, and a
    #: ``TYPE_CHECKING``-only forward reference on ``ConfigBase`` would fail ``NameError``
    #: when ``dataclasses_json`` calls ``get_type_hints`` in :mod:`hisim.config.base`'s
    #: globals for every subclass.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[Any, ...]] = ()

    if typing.TYPE_CHECKING:
        # Historically ConfigBase inherited dataclass_wizard.JSONWizard, whose missing type
        # stubs made the whole class hierarchy Any-based: mypy accepted any attribute on a
        # ConfigBase-typed value. A lot of code depends on that leniency (components store
        # their config in ConfigBase-typed slots and read/write subclass fields off it), so
        # these type-checker-only escape hatches preserve it deliberately. Field-name
        # correctness is enforced by scripts/check_config_attrs.py instead. Making configs
        # fully mypy-visible would mean a generic Component[TConfig] whose config slot has
        # the concrete subclass type; that is a repo-wide sweep over every component and is
        # deliberately not started here. The classmethod stubs mirror the serialization API
        # that the @dataclass_json decorator injects at runtime on every concrete config class.
        def __getattr__(self, name: str) -> Any:
            """Checking-only escape hatch: reads of undeclared fields resolve to Any."""
            raise NotImplementedError

        def __setattr__(self, name: str, value: Any) -> None:
            """Checking-only escape hatch: writes to undeclared fields are accepted."""

        def to_json(self, *args: Any, **kwargs: Any) -> str:  # pylint: disable=unused-argument
            """Stub for the JSON dump that @dataclass_json injects at runtime."""
            raise NotImplementedError

        @classmethod
        def from_dict(cls, kvs: Any, *args: Any, **kwargs: Any) -> Any:  # pylint: disable=unused-argument
            """Stub for the dict decoder that @dataclass_json injects at runtime."""
            raise NotImplementedError

        @classmethod
        def from_json(cls, data: Any, *args: Any, **kwargs: Any) -> Any:  # pylint: disable=unused-argument
            """Stub for the JSON decoder that @dataclass_json injects at runtime."""
            raise NotImplementedError

    def __init__(self, component_id: ComponentID):
        """Initializes a bare configuration from its structured identity.

        Only :py:class:`ConfigBase` itself uses this constructor; every concrete subclass is a
        dataclass and generates its own ``__init__`` that takes ``component_id`` as its first
        field followed by the component-specific parameters.
        """
        self.component_id = component_id

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns the fully qualified name of the component class this configuration configures.

        Serialized scenarios and postprocessing spell a component by this string, so it has to be
        the one the rest of HiSim uses: the component's own ``get_full_classname()``. The class is
        found through :py:attr:`MAIN_CLASS`, imported at call time (a component module imports its
        configuration, so a module-level import here would close the cycle), and asked for its own
        name. The declared path is where the class is imported from; the returned path is the
        module the class was defined in, and the two agree only where a package pins the class's
        ``__module__`` to the shorter path (``PVSystem``, ``Weather`` do; the building does not).

        Example: ``PVSystemConfig.MAIN_CLASS`` is ``"hisim.components.generic_pv_system.PVSystem"``
        and this returns that same string. ``BuildingConfig.MAIN_CLASS`` is
        ``"hisim.components.building.Building"``, the package path the class is imported from,
        while the returned path is the defining module ``hisim.components.building.building.Building``.

        Returns:
            str: ``<module of the component class>.<name of the component class>``.

        Raises:
            NotImplementedError: If the class reaches this method with ``MAIN_CLASS`` unset —
                ``ConfigBase`` itself, or a subclass whose own override delegates up; the message
                names the class. A subclass that declares neither is already refused at its class
                definition, so this branch is the backstop rather than the usual report.
            ValueError: If ``MAIN_CLASS`` is not a dotted path, names a module that cannot be
                imported, or names an attribute the module does not have; the message names the
                class and the path.
        """
        if not cls.MAIN_CLASS:
            raise NotImplementedError(
                f"{cls.__name__} does not say which component it configures. Declare "
                f"MAIN_CLASS = \"<dotted path of the component class>\" on {cls.__name__}, "
                "or override get_main_classname()."
            )
        module_name, _, class_name = cls.MAIN_CLASS.rpartition(".")
        if not module_name:
            raise ValueError(
                f"{cls.__name__}.MAIN_CLASS is {cls.MAIN_CLASS!r}, which names no module. It is "
                "the dotted path of the component class, for example "
                "\"hisim.components.generic_pv_system.PVSystem\"."
            )
        try:
            component_class = getattr(importlib.import_module(module_name), class_name)
        except (ImportError, AttributeError) as error:
            raise ValueError(
                f"{cls.__name__}.MAIN_CLASS is {cls.MAIN_CLASS!r}, but that class could not be "
                f"imported: {error}"
            ) from error
        return str(component_class.get_full_classname())

    @classmethod
    def get_config_classname(cls):
        """Gets the class name. Helper function for default connections."""
        return cls.__module__ + "." + cls.__name__

    def cache_key_view(self: ConfigBaseT) -> ConfigBaseT:
        """Return the copy of this configuration that is hashed into its cache key.

        Not every field of a configuration affects the cached result. The base rule, applied to every config,
        clears ``component_id.building``: the same PV system computes the same series in every house, so the
        house must not be part of the key. Then the copy is handed to ``_clear_non_key_fields``, which a
        subclass overrides to remove its own non-key fields. The base rule always runs, whatever the subclass
        does; this method is not meant to be overridden.

        The copy is deep, so neither this method nor the hook ever modifies the live configuration.

        Returns:
            A deep copy of this configuration with the non-key fields cleared or normalised.
        """
        view = copy.deepcopy(self)
        component_id = getattr(view, "component_id", None)
        if component_id is not None:
            # The identity is frozen, hence the replacement rather than an assignment.
            # The address and the display name are cleared with it: where a member sits in a
            # system decides as little about the series it computes as which house it sits in.
            setattr(
                view,
                "component_id",
                dc.replace(component_id, building=None, path=(), assembly=None, display_name=None),
            )
        self._clear_non_key_fields(view)
        return view

    def _clear_non_key_fields(self: ConfigBaseT, view: ConfigBaseT) -> None:
        """Remove from ``view`` the fields of this configuration that do not decide the cached result.

        ``view`` is the deep copy that ``cache_key_view`` is about to hash, with the building already
        cleared. A subclass overrides this to clear fields that only place a run (where a result file is
        written, which worker index was used) and to make file paths portable (relative to the inputs
        directory instead of absolute), so that an entry computed on one machine can be found on another.
        The override mutates ``view`` in place and does not need to call ``super()``. The default clears
        nothing.

        Args:
            view: the copy to adjust; the live configuration is a different object.
        """

    def record_view(self: ConfigBaseT) -> ConfigBaseT:
        """Return the configuration a realized record states for this one: by default this configuration itself.

        A subclass whose configuration names a lookup returns a copy that states the looked-up facts instead, so a
        record does not depend on a catalogue a later version could answer differently; the run keeps its own
        configuration. ``BuildingConfig`` states a TABULA building as its description.
        """
        return self

    def to_dict(self) -> Dict[str, Any]:
        """Dumps this configuration as a plain dict of its dataclass fields.

        Every concrete config class shadows this method through its ``@dataclass_json``
        decorator, so this fallback only serves the bare base class (and would serve an
        accidentally undecorated subclass with a plain, non-JSON-normalized dataclass dump
        rather than an AttributeError).
        """
        return dc.asdict(self)

    def resolve(self: ConfigBaseT, ctx: SizingContext) -> ConfigBaseT:
        """Returns a copy in which every AUTO field is computed by its declared law.

        This is the sizing entry point on every config:
        idempotent no-op (still returning a fresh copy) when sizable fields exist but none
        currently says AUTO, a ``NothingToSizeError`` when the class declares no sizable
        field at all, and a hard error naming field and law when a law cannot be
        evaluated against the given context. The returned copy carries its per-field
        provenance as the ``sizing_record`` attribute. The copy has the caller's concrete
        class, so ``BoilerConfig.preset_x(...).resolve(ctx)`` is a ``BoilerConfig`` to the
        type checker as well as at run time.
        """
        return sizing_resolve_config(self, ctx)

    def auto_fields(self) -> tuple:
        """Names the fields of this config that still carry the AUTO sentinel.

        Empty for a fully concrete config. ``Component.__init__`` uses this to reject
        configs that still require sizing before they can reach a running simulation.
        """
        return sizing_auto_fields(self)

    def get_string_dict(self) -> List[str]:
        """Turns the config into a str list for the report.

        Every field renders as ``str`` gives it, with one exception: an enum value renders
        as its wire value, through :func:`_rendered_for_report`. A mode field therefore
        reads ``Operation mode: NominalLoad`` rather than naming the enum class and the
        member identifier. This holds for every enum-typed field of every config in the
        repository, values nested in a list or a dict included.
        """
        my_dict = self.to_dict()
        my_list = []
        if len(my_dict) > 0:
            for entry in my_dict.items():
                label = " ".join(entry[0].rsplit("_")).capitalize()
                my_list.append(label + ": " + str(_rendered_for_report(entry[1])))
        return my_list


@dataclass
class DisplayConfig:
    """Configure how to display this component in postprocessing."""

    pretty_name: str | None = None
    display_in_webtool: bool = False

    @classmethod
    def show(cls, pretty_name):
        """Shortcut for showing in webtool with a specified name."""
        return DisplayConfig(pretty_name, display_in_webtool=True)

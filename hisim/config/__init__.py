"""The configuration layer of HiSim: config base classes and the sizing machinery.

This package is the *bottom* layer of HiSim. It holds everything a component
configuration is made of, deliberately separated from the component runtime so that the
dependency direction is unambiguous — ``hisim/component.py`` imports this package, never
the other way round:

    - :mod:`hisim.config.base` — ``ComponentID`` (with its ``AddressStep``), ``ConfigBase`` and ``DisplayConfig``,
      the three classes every component configuration is built from, and ``ConfigurationRefusedError``,
      what a component raises when it refuses its configuration.
    - :mod:`hisim.config.names` — ``NameSyntax``: the one identifier grammar a component
      name, an energy-system file key and a reference all obey, kept here because its two
      enforcers (``hisim/component.py`` and ``hisim/energy_system/model.py``) sit on
      opposite sides of the dependency direction and can only share a definition below both.
    - :mod:`hisim.config.presets` — the ``@preset`` and ``@constructor`` decorators
      giving a config class its typed named defaults and named constructors, their
      registries (``presets_of``, ``constructors_of``) and the preset-provenance stamp.
    - :mod:`hisim.config.laws` — the ``SizingLaw`` expression algebra (including the
      ``Self`` sibling term, the ``Many`` read over every provider and its aggregation ``Sum``)
      and the sizing errors:
      *how* a sized value derives from the surrounding system.
    - :mod:`hisim.config.law_formatter` — ``SizingLawFormatter``: deterministic rendering of
      live ``SizingLaw`` ASTs into readable developer-English sentences for the realized audit.
    - :mod:`hisim.config.context` — the ``SizingContext`` fact snapshot and the
      ``Size`` term vocabulary over exactly its fields: *what* laws may read.
    - :mod:`hisim.config.contributions` — ``FactContribution``: what a config class
      declares it computes for the other configs of the scenario.
    - :mod:`hisim.config.sizing` — the sizable field machinery: the ``AUTO`` sentinel,
      ``sized_field`` and the ``resolve_config`` resolver.
    - :mod:`hisim.config.report` — the ``ResolutionReport``: the structured record of
      every decision one engine run makes, for tests, logs and the audit artifact.
    - :mod:`hisim.config.engine` — the sizing-fact engine, resolving cross-component
      sizing to a fixed point over a scenario's configs.
    - :mod:`hisim.config.introspection` — ``describe_config``: the machine-readable
      description of a config class, for schema exporters, tools and tests.
    - :mod:`hisim.config.channels` — the channels an aggregating component declares it accepts
      and the record of one feed resolved onto them: the second kind of class-level declaration
      a component makes, and the only module here that reads ``hisim.loadtypes``.

The submodules are listed in dependency order; the imports below are sorted by name, which
changes nothing, since each module imports what it needs itself: ``names``, ``presets``, ``laws`` and ``report`` are leaves, ``context`` builds its
``Size`` terms from ``laws``, ``law_formatter`` reads ``laws``, ``sizing`` uses ``laws``, ``law_formatter`` and
``presets`` (to normalize field rules, word them for the audit and carry the preset stamp onto a resolved copy), ``base`` uses ``context``,
``sizing`` and ``presets`` (whose builder-name check it runs from
``ConfigBase.__init_subclass__``), ``engine`` uses all three sizing modules plus the
report, and ``introspection`` reads all of the declaration modules without being read by
any of them.

**Layering rule.** No module in this package imports anything from the rest of HiSim at
module level, with three sanctioned exceptions, each of them a module that imports nothing
of HiSim itself and therefore cannot close a cycle. First, ``hisim.log``: consistent logging
across the whole application beats a package-local workaround, and ``hisim/log.py``
imports only the standard library. Second, ``hisim.loadtypes``, which
:mod:`hisim.config.channels` reads: a channel declaration is made of load types, units and
tags, that module is likewise pure standard library, and duplicating its enumerations here
would give HiSim two vocabularies for one thing. Third,
:meth:`hisim.config.context.SizingContext.for_building` imports the building package
inside the method body: the building physics is what turns a ``BuildingConfig`` into
sizing facts, and the building package necessarily imports ``ConfigBase`` from here,
so a module-level import in the other direction would close an import cycle.

**ConfigBase annotations rule.** ``dataclasses_json`` calls ``typing.get_type_hints`` on
every config subclass, walking the MRO and evaluating each class's own annotations in that
class's defining module:

- Annotations declared on ``ConfigBase`` itself are evaluated in :mod:`hisim.config.base`'s
  globals for every subclass, so never put a ``TYPE_CHECKING``-only name or unresolvable
  forward reference on ``ConfigBase`` — it raises ``NameError`` in every config class, even
  when the subclass's own module imports that name.
- Annotations declared on a subclass — and any shared type aliases expanded inside them — are
  evaluated in the subclass's defining module, so define shared aliases with live references
  rather than string forward references.

Where :mod:`hisim.config.base` deliberately avoids importing a type at runtime — as with
``ConfigBase.SIZING_CONTRIBUTIONS``, whose elements are
:class:`~hisim.config.contributions.FactContribution` objects consumed by the engine — keep
the annotation's element type ``Any`` instead of naming a type that :mod:`hisim.config.base`
does not import at runtime.

Importing the names from this package — ``from hisim.config import ConfigBase`` — is the
canonical spelling; the submodules are equally importable for code that prefers the
fully-qualified path.
"""

from hisim.config.base import AddressStep, ComponentID, ConfigBase, ConfigurationRefusedError, DisplayConfig
from hisim.config.channels import (
    ChannelDeclarationError,
    ChannelEnergyPort,
    ConnectionTag,
    DispatchRule,
    DynamicConnectionChannel,
    FeedSourceComponent,
    FeedSourcePort,
    ResolvedDispatch,
    ResolvedDynamicConnection,
    ResolvedDynamicWire,
)
from hisim.config.context import ContributionContext, Size, SizingContext
from hisim.config.contributions import FactContribution, ProvenanceCallable, ProvenanceInputs, ProvenanceSpec, declared_facts_of
from hisim.config.engine import SizingFactEngine, resolve_all
from hisim.config.introspection import ConfigDescription, ConstructorInfo, FieldInfo, ParameterInfo, PresetInfo, SizableFieldInfo, SizableFieldKind, describe_config
from hisim.config.law_formatter import SizingLawFormatter
from hisim.config.laws import Cardinality, ConfigSizingError, Many, Min, NothingToSizeError, Self, SizingError, SizingLaw, Sum, law
from hisim.config.names import NameSyntax
from hisim.config.presets import (
    BuilderKind,
    ConfigBuilder,
    canonical_preset,
    check_builder_declarations,
    constructor,
    constructors_of,
    preset,
    preset_provenance,
    presets_of,
    replace_config,
)
from hisim.config.report import ResolutionReport
from hisim.config.sizing import (
    AUTO,
    AutoSize,
    OwnFields,
    Sizable,
    SizedTogether,
    SizingRecordEntry,
    auto_fields,
    concrete,
    describe_auto_fields,
    encode_sizable,
    field_notes,
    is_auto,
    resolve_config,
    sizable_fields,
    sized_field,
)

__all__ = [
    "AUTO",
    "AutoSize",
    "AddressStep",
    "BuilderKind",
    "Cardinality",
    "ChannelDeclarationError",
    "ChannelEnergyPort",
    "ComponentID",
    "ConfigBase",
    "ConfigBuilder",
    "ConfigDescription",
    "ConfigSizingError",
    "ConfigurationRefusedError",
    "ConnectionTag",
    "ConstructorInfo",
    "DispatchRule",
    "DisplayConfig",
    "DynamicConnectionChannel",
    "FactContribution",
    "FeedSourceComponent",
    "FeedSourcePort",
    "ProvenanceCallable",
    "ProvenanceInputs",
    "ProvenanceSpec",
    "declared_facts_of",
    "FieldInfo",
    "Many",
    "Min",
    "NameSyntax",
    "NothingToSizeError",
    "OwnFields",
    "ParameterInfo",
    "PresetInfo",
    "ResolutionReport",
    "ResolvedDispatch",
    "ResolvedDynamicConnection",
    "ResolvedDynamicWire",
    "Self",
    "Sizable",
    "SizableFieldInfo",
    "SizableFieldKind",
    "SizedTogether",
    "Size",
    "SizingContext",
    "ContributionContext",
    "SizingError",
    "SizingFactEngine",
    "SizingLaw",
    "SizingLawFormatter",
    "SizingRecordEntry",
    "Sum",
    "auto_fields",
    "canonical_preset",
    "check_builder_declarations",
    "concrete",
    "constructor",
    "constructors_of",
    "describe_auto_fields",
    "describe_config",
    "encode_sizable",
    "field_notes",
    "is_auto",
    "law",
    "preset",
    "preset_provenance",
    "replace_config",
    "presets_of",
    "resolve_all",
    "resolve_config",
    "sizable_fields",
    "sized_field",
]

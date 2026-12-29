"""The document-stage subjects of the declarative energy-system setup rules.

One frozen object per declarative hook. ``LoadedDocument`` is the energy-system file as the reader built it,
and in a run both the declared file before expansion and the file after its imports and groups were expanded
(stage ``LOAD``). ``ImportedAssemblies`` and ``ExpandedImports`` are a file's imports as expansion meets them
(stage ``BUILD``). ``BoundDocument``, ``ConfiguredDocument`` and ``BuiltDocument`` are the expanded file after
class binding, configuring/sizing, and component construction/wiring (stage ``BUILD``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Mapping, Optional, Tuple

from hisim.setup_rules.rule import RuleStage, RuleSubject

if TYPE_CHECKING:
    from hisim.energy_system.assemblies.record import SourceMap
    from hisim.energy_system.assemblies.resolver import ResolvedAssembly
    from hisim.energy_system.bindings import ClassBindings
    from hisim.energy_system.configure import ConfigurationOutcome
    from hisim.energy_system.errors import ImportRefusal
    from hisim.energy_system.model import EnergySystemFile
    from hisim.energy_system.path_resolver import PathResolver
    from hisim.energy_system.wiring import WiredSystem


@dataclass(frozen=True)
class LoadedDocument(RuleSubject):
    """An energy-system file as it will be built.

    ``model`` is the file the rules check: the file as the reader built it when it is only loaded
    (``load_energy_system``); in a run, the declared file first, then the file after its imports and groups were
    expanded, the selected world the run builds. The declared pass checks the entries of disabled groups and
    unselected options before any class is imported; expanding the imports of a schema-4 file can import component
    classes before the expanded file is checked, and the expanded pass checks the members imports produced only once
    they are expanded. ``document`` is the top-level mapping the reader parsed it from, for a rule that needs to point
    at a key the model does not keep, empty when the caller holds none; ``file`` is the file's path, ``None`` for a
    document read from text. ``source_map`` says which import produced a component, for a message to name it
    (``None`` for a file without imports). ``rerun`` says whether a run declared itself the re-run of a record:
    ``True`` or ``False`` in a run, ``None`` when the file is only loaded.
    """

    STAGE: ClassVar[RuleStage] = RuleStage.LOAD

    model: EnergySystemFile
    document: Mapping[str, object]
    file: Optional[str] = None
    source_map: Optional[SourceMap] = None
    rerun: Optional[bool] = None


@dataclass(frozen=True)
class ImportedAssemblies(RuleSubject):
    """The assemblies an energy-system file imports, as the expansion of its imports found them, before it selects anything.

    ``model`` is the file as read, its ``imports`` block unexpanded. ``assemblies`` maps each import key to the
    assembly it names, for every import whose assembly was found once; ``refusals`` holds what the lookup of the
    others recorded (an assembly found nowhere, or in two library directories). ``file`` is the file's path,
    ``None`` for a file read from text. The library check reads the assemblies; nothing is selected or bound before
    the rules of this subject found nothing.
    """

    STAGE: ClassVar[RuleStage] = RuleStage.BUILD

    model: EnergySystemFile
    assemblies: Mapping[str, ResolvedAssembly]
    refusals: Tuple[ImportRefusal, ...] = ()
    file: Optional[str] = None


@dataclass(frozen=True)
class ExpandedImports(RuleSubject):
    """An energy-system file's imports after the expansion selected their parameters, bound their ports and ordered them.

    ``model`` is the file as read; ``refusals`` holds what the expansion could not do: a parameter or a constraint an
    import breaks, a port it cannot bind, an evaluation order that names one number twice, a record whose components
    left the sequence its import record states. The expansion stops at the first of its stages that recorded a
    refusal, since the next would read what the refusal left undecided, so the refusals are those of one stage.
    ``file`` is the file's path, ``None`` for a file read from text. A file without imports is this subject too, with
    the one check a re-run record of an expansion gets: its sequence.
    """

    STAGE: ClassVar[RuleStage] = RuleStage.BUILD

    model: EnergySystemFile
    refusals: Tuple[ImportRefusal, ...] = ()
    file: Optional[str] = None


@dataclass(frozen=True)
class BuiltDocument(RuleSubject):
    """An energy-system file after its imports and groups were expanded and its components built and wired.

    ``model`` is the expanded file, ``wired`` holds the constructed components, the connections the file asks for
    (made only once the rules found nothing) and what the wiring could not do, ``path_resolver`` turns the file's
    ``${name}`` references into paths (``None`` for the machine's default), ``file`` is the file's path, ``None`` for
    a document read from text, and ``source_map`` says which import produced a component, for a message to name it
    (``None`` for a file without imports).
    """

    STAGE: ClassVar[RuleStage] = RuleStage.BUILD

    model: EnergySystemFile
    wired: WiredSystem
    path_resolver: Optional[PathResolver] = None
    file: Optional[str] = None
    source_map: Optional[SourceMap] = None


@dataclass(frozen=True)
class BoundDocument(RuleSubject):
    """An energy-system file after its imports and groups were expanded, its entries bound to the classes they name.

    The binding of a declarative build hands it over before any configuration is built. ``model`` is the expanded
    file; ``bindings`` holds, per entry whose class resolved, the component class, the configuration class, its
    description and the preset or constructor the entry names when the class declares it, and the refusals of the
    entries whose class did not resolve (``ClassBindings.refusals``); ``file`` is the file's path, ``None`` for a
    document read from text or a model built in Python; ``source_map`` says which import produced a component, for a
    message to name it (``None`` for a file without imports).
    """

    STAGE: ClassVar[RuleStage] = RuleStage.BUILD

    model: EnergySystemFile
    bindings: ClassBindings
    file: Optional[str] = None
    source_map: Optional[SourceMap] = None


@dataclass(frozen=True)
class ConfiguredDocument(RuleSubject):
    """An energy-system file with its configurations built and its sizing resolved, before any component exists.

    The configuring of a declarative build hands it over once every entry's configuration was built and the sizing
    kernel ran. ``model`` is the expanded file; ``outcome`` holds the configurations, the refusals of the entries
    whose configuration could not be built (a value that does not decode, a path variable nobody registered) and
    what the sizing kernel did: its report, or the failure it raised, or nothing when an entry was refused and the
    sizing did not run. ``file`` and ``source_map`` are those of :class:`BoundDocument`.
    """

    STAGE: ClassVar[RuleStage] = RuleStage.BUILD

    model: EnergySystemFile
    outcome: ConfigurationOutcome
    file: Optional[str] = None
    source_map: Optional[SourceMap] = None

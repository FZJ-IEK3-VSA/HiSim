"""Building every configuration of an energy-system file and resolving its sizing.

This is the stage between checking a file and constructing components: it turns each entry
into the configuration object its component will be handed, and then hands the whole set to
the sizing kernel so that every field left open by a law comes back as a number. Doing it in
that order — configurations complete and sized before the first component exists — is what
lets a file be rejected for a sizing contradiction without anything having been built, and it
is what lets a run write down what it would have built even when it is not going to run.

Three things happen per entry, in a fixed order. The configuration's *origin* is realized:
the named preset is called, or the named constructor is called with the entry's arguments —
each decoded into the type its parameter asks for, exactly as a ``config`` value is — or
the entry's own complete block is deserialized. The *overrides* are applied on top, each value
decoded into the type its field holds, with the bare word ``AUTO`` re-opening a field that the
preset had pinned. Then the *paths* are expanded, turning the portable ``${inputs}/…``
spelling of the file into locations on this machine.

An entry has overrides only when it named a builder. Its own complete block *is* the origin, and
re-applying it field by field on top of itself would be worse than redundant: the field-by-field
decoder writes a nested mapping onto a nested dataclass unchanged, so a configuration holding a
``Coordinates`` — correctly rebuilt a moment earlier by the class's own deserializer, which is the
only thing that knows how — would come back out as a plain ``dict`` and fail in the component that
reads it. The two paths are therefore exclusive rather than sequential.

What follows is one call into the sizing kernel for the whole system. The file's
``sizing_sources`` blocks are handed over as the kernel's per-consumer mapping — a plain
translation, since the format was designed to carry exactly what the kernel asks for — and the
kernel's failure modes come back as the sizing rules of the setup rules
(:mod:`hisim.setup_rules.sizing`) classify them, located at the entry that caused them, its own
message kept verbatim because it already names the candidates and prints the block an author can
paste. A provider nobody read is not a failure but a warning: it is legal, occasionally intended,
and always worth saying out loud.

An entry whose value does not decode or whose path names an unregistered variable does not stop
the stage: its error is recorded (:class:`EntryRefusal`), the other entries are built, and the
binding rules (:mod:`hisim.setup_rules.bindings`) refuse every recorded entry at once; the sizing
kernel then does not run, since it sizes the whole system or nothing.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Tuple

from hisim.config import ComponentID
from hisim.config.presets import ConfigBuilder, replace_config
from hisim.config.report import ResolutionReport
from hisim.energy_system.bindings import ClassBinding, ClassBindings
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.codec import ConfigValueCodec
from hisim.energy_system.errors import (
    EnergySystemBindingError,
    EnergySystemCatalogueError,
    EnergySystemErrorId,
    EnergySystemPreparationError,
)
from hisim.energy_system.model import EnergySystemFile
from hisim.energy_system.path_resolver import PathFieldCodec, PathResolver
from hisim.energy_system.sizing_bridge import SizingOutcome, resolve_sizing, sizing_sources_bridge
from hisim.preparation.phase import PreparationError, PreparationPhase
from hisim.preparation.plan import PreparationPlanError
from hisim.preparation.store import PreparedSeriesStore
from hisim.setup_rules.document import NoAbsolutePath
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import RuleStage, SetupRuleViolation
from hisim.setup_rules.sizing import UnconsumedFact
from hisim.setup_rules.subjects import ConfiguredDocument

if TYPE_CHECKING:
    from hisim.energy_system.assemblies.record import SourceMap
    from hisim.simulationparameters import SimulationParameters


@dataclass(frozen=True)
class ConfiguredSystem:
    """Every configuration of one energy-system file, resolved and ready to be built from.

    The result of the configuring stage: the configurations in file order, each one complete
    — no field left ``AUTO`` — together with the sizing report that says where every number
    came from and the warnings that a run should print but not stop for.

    Keeping the bindings alongside means the constructing stage never re-imports a class, and
    keeping the report means the record writer can state, per sized field, which component
    provided the fact it was computed from.
    """

    configs: Tuple[Tuple[str, Any], ...]
    report: ResolutionReport
    warnings: Tuple[str, ...]
    bindings: ClassBindings
    origins: Tuple[Tuple[str, Any], ...] = ()

    def origin_of(self, name: str) -> Any:
        """Returns one component's configuration as its preset or constructor produced it.

        The value a run record calls a *preset default*: what the entry would have been
        configured with had it written no ``config`` block at all. Keeping it is what lets an
        audit state, per overridden field, the value the author replaced rather than only the
        value they wrote.

        Args:
            name: The component's name, which is its key in the file.

        Returns:
            The configuration before the entry's own overrides were applied.

        Raises:
            KeyError: If the system holds no component of that name.
        """
        for component_name, config in self.origins:
            if component_name == name:
                return config
        raise KeyError(name)

    def config_of(self, name: str) -> Any:
        """Returns the configuration of one component.

        Args:
            name: The component's name, which is its key in the file.

        Returns:
            The resolved configuration object.

        Raises:
            KeyError: If the system holds no component of that name.
        """
        for component_name, config in self.configs:
            if component_name == name:
                return config
        raise KeyError(name)


@dataclass(frozen=True)
class EntryRefusal:
    """One entry whose configuration could not be built: its name and the catalogue error building it raised.

    Example: ``EntryRefusal("boiler", EnergySystemBindingError(EF-1A, "components.boiler.config.seasonal_efficiency",
    ...))`` for a boiler whose ``seasonal_efficiency`` is written ``very high``. The binding rules ``EF-1A`` and
    ``EF-04`` refuse the recorded errors, with the message each raised.
    """

    name: str
    error: EnergySystemCatalogueError


@dataclass(frozen=True)
class BuiltEntries:
    """Every entry's configuration, built from its preset or constructor and its overrides, and the entries refused.

    Example: a file whose boiler writes ``seasonal_efficiency: very high`` gives the other entries' configurations and
    one refusal; :meth:`ConfigurationOutcome.attempt` records it for the binding rules, and ``hisim energy-system
    prepare`` raises it.
    """

    #: The names of the entries built, in file order.
    names: Tuple[str, ...]
    #: Their configurations as the preset or constructor produced them.
    origins: Tuple[Any, ...]
    #: Their configurations with the file's overrides and paths applied.
    configs: Tuple[Any, ...]
    #: The entries that could not be built, in file order.
    refusals: Tuple[EntryRefusal, ...]

    @classmethod
    def of(cls, model: EnergySystemFile, bindings: ClassBindings, resolver: PathResolver, recorded: FrozenSet[EnergySystemErrorId]) -> BuiltEntries:
        """Builds every entry's configuration, recording the entries refused with an error of ``recorded``.

        Args:
            model: The energy system, after group expansion and validation.
            bindings: The class bindings of its entries.
            resolver: The registry expanding ``${var}`` path references.
            recorded: The catalogue conditions recorded as a refusal instead of raised.

        Returns:
            The built configurations and the refusals.

        Raises:
            EnergySystemCatalogueError: For a condition of the catalogue not in ``recorded``.
        """
        names: List[str] = []
        origins: List[Any] = []
        configs: List[Any] = []
        refusals: List[EntryRefusal] = []
        for binding in bindings:
            try:
                origin, config = EntryConfigurator(binding, resolver, model.addresses.get(binding.name)).build()
            except EnergySystemCatalogueError as error:
                if error.error_id not in recorded:
                    raise
                refusals.append(EntryRefusal(binding.name, error))
                continue
            names.append(binding.name)
            origins.append(origin)
            configs.append(config)
        return cls(names=tuple(names), origins=tuple(origins), configs=tuple(configs), refusals=tuple(refusals))


@dataclass(frozen=True)
class ConfigurationOutcome:
    """What configuring a file did: every entry's configuration, the entries that could not be built, and the sizing.

    ``names`` and ``origins`` hold, in file order, each entry that was built: its name and its configuration as its
    preset or constructor produced it. ``refusals`` holds the entries that could not be built, in file order.
    ``sizing`` is what the sizing kernel did over the built configurations, their overrides and paths applied, or
    ``None`` when an entry was refused and the kernel did not run. The binding rules of the configured file and the
    sizing rules judge it; :meth:`configured` turns an outcome they accepted into the system the next stage builds
    from.
    """

    bindings: ClassBindings
    names: Tuple[str, ...]
    origins: Tuple[Any, ...]
    refusals: Tuple[EntryRefusal, ...]
    sizing: Optional[SizingOutcome]

    #: The catalogue conditions building one entry's configuration records instead of raising: a value that does not
    #: decode (``EF-1A``) and a path variable nobody registered (``EF-04``).
    RECORDED: ClassVar[FrozenSet[EnergySystemErrorId]] = frozenset(
        {EnergySystemErrorId.UNDECODABLE_VALUE, EnergySystemErrorId.UNRESOLVABLE_PATH_VARIABLE}
    )

    @classmethod
    def attempt(
        cls,
        model: EnergySystemFile,
        bindings: ClassBindings,
        resolver: PathResolver,
        simulation_parameters: Optional["SimulationParameters"] = None,
        prepared_series: Optional[PreparedSeriesStore] = None,
    ) -> ConfigurationOutcome:
        """Builds every entry's configuration, recording the entries that cannot be built, then prepares and sizes them when all were built.

        Example: a file whose boiler writes ``seasonal_efficiency: very high`` and whose storage writes
        ``${nowhere}/profile.csv`` gives two refusals, no preparation and no sizing; a file whose entries all build
        gives the sizing kernel's outcome, its failure included. Between the two, with a run, the preparation phase
        prepares every configuration's series (``roadmap/preparation_phase_spec.md`` §4.1).

        Args:
            model: The energy system, after group expansion and validation.
            bindings: The class bindings of its entries.
            resolver: The registry expanding ``${var}`` path references.
            simulation_parameters: The run's parameters, for the preparation phase and the year the sizing kernel is
                seeded with; ``None`` without a run, where neither the phase runs nor a year is known.
            prepared_series: The calculation's prepared series, which the phase fills and the sizing's contributions
                read; a new store when ``None`` and the run's parameters are given.

        Returns:
            The outcome.

        Raises:
            EnergySystemCatalogueError: For a condition of the catalogue other than ``EF-1A`` and ``EF-04``, among them
                ``EF-4L`` when the preparation phase failed, before anything was sized.
        """
        built = BuiltEntries.of(model, bindings, resolver, cls.RECORDED)
        names, configs = list(built.names), list(built.configs)
        if built.refusals:
            return cls(bindings=bindings, names=built.names, origins=built.origins, refusals=built.refusals, sizing=None)
        year = None
        if simulation_parameters is not None:
            year = simulation_parameters.year
            prepared_series = prepared_series if prepared_series is not None else PreparedSeriesStore()
            cls.prepare(configs, names, simulation_parameters, prepared_series)
        sizing = resolve_sizing(configs, sizing_sources_bridge(model), names, year, prepared_series)
        return cls(bindings=bindings, names=built.names, origins=built.origins, refusals=built.refusals, sizing=sizing)

    @staticmethod
    def prepare(
        configs: List[Any], names: List[str], simulation_parameters: "SimulationParameters", prepared_series: PreparedSeriesStore
    ) -> None:
        """Runs the preparation phase over the built configurations, refusing a failure as ``EF-4L``.

        Example: a file whose occupancy computes two households the LoadProfileGenerator cannot run is refused at
        ``components.<occupancy>`` with both households' failures in one message, before anything is sized.

        Args:
            configs: The built configurations, in file order.
            names: Their entry names, in the same order.
            simulation_parameters: The run's parameters.
            prepared_series: The calculation's prepared series, which receives the results.

        Raises:
            EnergySystemPreparationError: ``EF-4L``, at the entry of the first failed configuration, or at
                ``components`` when the steps could not be planned; raised from the phase's error.
        """
        try:
            PreparationPhase.run(configs, simulation_parameters, prepared_series)
        except PreparationError as error:
            entries = {config.component_id.key: name for config, name in zip(configs, names)}
            first = entries.get(error.failures[0][0], error.failures[0][0]) if error.failures else ""
            raise EnergySystemPreparationError(
                EnergySystemErrorId.PREPARATION_FAILED, f"components.{first}" if first else "components", str(error)
            ) from error
        except PreparationPlanError as error:
            raise EnergySystemPreparationError(EnergySystemErrorId.PREPARATION_FAILED, "components", str(error)) from error

    @classmethod
    def of_configured(cls, configured: ConfiguredSystem) -> ConfigurationOutcome:
        """Returns the outcome a configured system was made from, as the rules saw it, for a tool that runs them again.

        Example: ``hisim setup-rules check`` hands the outcome of a built file to the binding and sizing rules once more,
        to report what they log (the facts nobody reads) beside the other stages.

        Args:
            configured: A configured system, its entries all built and sized.

        Returns:
            The outcome: no refusal, and the sizing that resolved the configurations.
        """
        names = tuple(name for name, _ in configured.configs)
        sizing = SizingOutcome(configs=tuple(config for _, config in configured.configs), report=configured.report, names=names)
        return cls(
            bindings=configured.bindings,
            names=names,
            origins=tuple(origin for _, origin in configured.origins),
            refusals=(),
            sizing=sizing,
        )

    def cause(self) -> Optional[BaseException]:
        """The exception behind the first fault, for a refusal to be raised from: the first entry's error, else the kernel's failure."""
        if self.refusals:
            return self.refusals[0].error
        return self.sizing.failure if self.sizing is not None else None

    def configured(self) -> ConfiguredSystem:
        """Returns the configured system of an outcome whose entries were all built and sized.

        Raises:
            ValueError: If an entry was refused or the sizing failed, which the rules refuse first.
        """
        if self.sizing is None or self.sizing.failure is not None:
            raise ValueError("this configuration was refused by the setup rules; it holds no sized system")
        return ConfiguredSystem(
            configs=tuple(zip(self.names, self.sizing.configs)),
            report=self.sizing.report,
            warnings=UnconsumedFact.lines(self.sizing.report),
            bindings=self.bindings,
            origins=tuple(zip(self.names, self.origins)),
        )


class EntryConfigurator:
    """Turns one component entry into the configuration object its component takes.

    Built per entry from its class binding, so the configuration class, its description and
    the builder the entry named are already resolved. The work is the three-step sequence the
    format prescribes — realize the origin, apply the overrides, expand the paths — and the
    steps are separate methods because each has its own failure mode and its own message.

    Nothing here decides whether the entry is *allowed* to say what it says; the class-bound
    validator has answered that. What is left is doing it, and reporting the two things that
    can still go wrong: a builder that raises, and a value that does not fit its field.
    """

    #: Nouns that make a configuration field path-valued, matching the rule the structural
    #: rule ``EF-05`` uses to find the paths it forbids to be absolute. A field is a path when its
    #: name is one of these or ends in one after an underscore.
    PATH_KEY_NOUNS: ClassVar[Tuple[str, ...]] = NoAbsolutePath.PATH_KEY_NOUNS

    def __init__(self, binding: ClassBinding, resolver: PathResolver, identity: Optional[ComponentID] = None) -> None:
        """Prepares the configurator for one entry.

        Args:
            binding: The entry resolved against its component and configuration classes.
            resolver: The registry that expands the file's ``${var}`` path references.
            identity: The structured address the expansion of imports gave an assembly member
                (``assemblies_spec.md`` §2.4); ``None`` for a component whose identity is its name.
        """
        self.binding = binding
        self.resolver = resolver
        self.identity = identity
        self.codec = ConfigValueCodec(binding.config_class)

    def build(self) -> Tuple[Any, Any]:
        """Builds the entry's configuration object, overrides and paths applied.

        The overrides step is skipped for an entry configured by its own complete block, because
        such a block is not an override of anything: it was already read, as a whole, by the
        configuration class's own deserializer, and applying it a second time field by field would
        flatten every nested dataclass that deserializer had rebuilt.

        Returns:
            A pair of the configuration as the origin produced it — the preset or constructor
            default a record compares an override against — and the finished configuration,
            with every field the file set written and every field a law owns still open for
            the sizing stage.

        Raises:
            EnergySystemBindingError: ``EF-1A`` for a value that does not fit its field, or a
                builder that refused the arguments the entry passed.
        """
        origin = self._realize_origin()
        if self.origin_is_the_entrys_own_block:
            # The block is origin and configuration at once, and path expansion mutates its
            # target in place — expanding a copy keeps the returned origin at the file's own
            # ${var} spelling instead of quietly reporting the expanded value.
            config = self._copy_with_provenance(origin)
        else:
            config = self._apply_overrides(origin)
        return origin, self._expand_paths(config)

    @staticmethod
    def _copy_with_provenance(config: Any) -> Any:
        """Copies a configuration, carrying the preset stamp the copy would otherwise lose.

        Args:
            config: The configuration to copy.

        Returns:
            A fresh instance equal to ``config``, provenance included.
        """
        return replace_config(config)

    @property
    def origin_is_the_entrys_own_block(self) -> bool:
        """Whether this entry's configuration comes from its own complete ``config`` block.

        The format's three origins are exclusive and the block is the last of them, so an entry is
        configured by its own block exactly when it selected neither a preset nor a named
        constructor. The question is asked twice — once to realize the origin, once to decide
        whether that block is also a set of overrides — and both readings go through
        :meth:`_selected_builder`, so the two cannot drift apart.

        Returns:
            ``True`` when the entry names no builder and states its configuration in full.
        """
        return self._selected_builder()[0] is None

    def _selected_builder(self) -> Tuple[Optional[ConfigBuilder], Mapping[str, Any]]:
        """Returns the builder this entry selected and the arguments it passes, if it selected one.

        A preset takes no arguments and a named constructor takes the entry's own, which is the
        whole difference between the two; an entry that named neither is configured by its block.
        The validator has already ruled out an entry naming both, so the order here is a reading
        order rather than a precedence.

        Returns:
            The builder and its arguments, or ``None`` and an empty mapping.
        """
        entry = self.binding.entry
        if self.binding.preset is not None:
            return self.binding.preset, {}
        if self.binding.constructor is not None and entry.constructor is not None:
            return self.binding.constructor, dict(entry.constructor.arguments)
        return None, {}

    def _realize_origin(self) -> Any:
        """Calls the preset or the constructor, or deserializes the entry's own block.

        The instance name handed to a builder is the entry's key, which is the component's
        whole identity in this format; a complete ``config`` block gets the same identity
        injected, since the block itself is identity-free by rule.

        Returns:
            The configuration before any override is applied.

        Raises:
            EnergySystemBindingError: ``EF-1A`` when the builder or the deserialization
                raises, with the underlying message kept.
        """
        entry = self.binding.entry
        builder, arguments = self._selected_builder()
        if builder is not None:
            config = self._call_builder(builder, arguments)
            if self.identity is not None:
                # A builder names its configuration by the member's own name, an identifier; the
                # member's address is given to it here.
                config.component_id = self.identity
            return config
        payload = self.codec.to_deserializer_payload(
            entry.config, f"components.{entry.name}.config", entry.name
        )
        payload["component_id"] = self.identity.to_dict() if self.identity is not None else {"name": entry.name}
        try:
            return getattr(self.binding.config_class, "from_dict")(payload)
        except Exception as error:  # pylint: disable=broad-except
            raise EnergySystemBindingError(
                EnergySystemErrorId.UNDECODABLE_VALUE,
                f"components.{entry.name}.config",
                f"the config block of '{entry.name}' could not be read by "
                f"{self.binding.config_class.__name__}: {error}.",
            ) from error

    def _call_builder(self, builder: ConfigBuilder, arguments: Mapping[str, Any]) -> Any:
        """Calls one preset or named constructor with the entry's key as the instance name.

        The arguments are decoded before the call, not handed over as the file wrote them: a
        constructor is an ordinary Python classmethod asking for an enum member or a nested
        object, and a file can only write a string, a number or a mapping. Passing those
        through unconverted made the builder fail somewhere inside itself — ``'str' object has
        no attribute 'value'`` for a weather location — which named neither the argument nor
        the spellings that would have worked.

        Args:
            builder: The declared builder the entry selected.
            arguments: The arguments the entry passes; empty for a preset.

        Returns:
            The configuration the builder produced.

        Raises:
            EnergySystemBindingError: ``EF-1A`` for an argument that does not fit its
                parameter, or when the builder itself raises, naming the builder and keeping
                its own message.
        """
        entry = self.binding.entry
        decoded = self._decode_arguments(builder, arguments)
        try:
            return builder.build(self.identity.name if self.identity is not None else entry.name, **decoded)
        except Exception as error:  # pylint: disable=broad-except
            raise EnergySystemBindingError(
                EnergySystemErrorId.UNDECODABLE_VALUE,
                f"components.{entry.name}.{builder.kind.value}",
                f"the {builder.kind.explain()} '{builder.name}' of '{entry.name}' failed: "
                f"{error}.",
            ) from error

    def _decode_arguments(
        self, builder: ConfigBuilder, arguments: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """Decodes a builder's written arguments into the types its parameters ask for.

        Each argument goes through the same codec a ``config`` value does, against the
        parameter's own resolved annotation rather than against a field's, so the two forms
        accept the same spellings and refuse the same mistakes with the same sentence. The
        annotations are the ones the ``@constructor`` decorator resolved when the class was
        declared, read off the builder rather than resolved again here: a parameter's type is
        part of the file format, and resolving it twice is how two readings of it start.

        The decoded value is then checked against the shape its parameter asks for, which the
        field path leaves to the configuration class. A constructor argument has no such
        second reader — it goes straight into a Python call — so a mapping nothing rebuilt or
        a list where one object belongs is refused here, at the argument's own key.

        The argument names are already known to be parameters — the class-bound validator
        checked that, with the parameter list in its message — so the only question left here
        is whether each value fits.

        A path-valued argument is expanded last, for the reason given at
        :meth:`_expand_argument_path`: the builder consumes it, so the expansion a field gets
        after the call would come too late for it.

        Args:
            builder: The declared builder the entry selected.
            arguments: The arguments the entry passes.

        Returns:
            The arguments, each decoded into the type its parameter holds.

        Raises:
            EnergySystemBindingError: ``EF-1A`` for an argument that does not fit its
                parameter, located at the parameter that refused it.
        """
        if not arguments:
            return {}
        entry = self.binding.entry
        location = f"components.{entry.name}.{builder.kind.value}.{builder.name}"
        decoded: Dict[str, Any] = {}
        for key, value in arguments.items():
            annotation = builder.parameter_types.get(key)
            argument_location = f"{location}.{key}"
            decoded[key] = self.codec.decode_argument(
                annotation, value, argument_location, entry.name, key
            )
            self.codec.check_argument_shape(
                annotation, decoded[key], argument_location, entry.name, key
            )
            decoded[key] = self._expand_argument_path(key, decoded[key])
        return decoded

    def _expand_argument_path(self, parameter: str, value: Any) -> Any:
        """Turns the portable ``${var}`` spelling of a path-valued argument into a local path.

        A constructor that takes a filesystem location is handed the same kind of string a
        path *field* holds, and the file spells it the same way: symbolically, because the
        structural validator refuses an absolute path under a path-valued key wherever it
        appears, constructor arguments included. The expansion a field gets afterwards is no
        use to an argument, which has already been consumed by the builder -- and a builder
        that checks its file is there would have been handed the literal ``${inputs}/...``.
        So an argument is expanded before the call, by the same resolver and under the same
        name rule that decides a field.

        Args:
            parameter: The parameter's name, which is what makes its value a path.
            value: The decoded argument.

        Returns:
            The argument, expanded when it is a non-empty path-valued string and unchanged
            otherwise.

        Raises:
            EnergySystemFormatError: ``EF-04`` when the string references a variable the
                resolver does not know.
        """
        if not self.is_path_field(parameter) or not isinstance(value, str) or not value:
            return value
        return self.resolver.resolve(value)

    def _apply_overrides(self, config: Any) -> Any:
        """Writes the entry's sparse ``config`` block onto the configuration it built.

        Reached only for an entry that named a preset or a constructor, so the block this writes is
        always the sparse one the format calls an override. A complete block never arrives here:
        it is the origin, the class's own deserializer has already read it whole, and a field-level
        second pass would flatten the nested objects that deserializer built.

        The overrides are applied as one replacement rather than one assignment per field, so
        that a configuration class validating itself on construction sees the final values and
        not an intermediate state. A preset's provenance stamp is carried across, because the
        replacement produces a fresh instance and losing the stamp would make a record forget
        which preset an entry came from.

        Args:
            config: The configuration as the origin produced it.

        Returns:
            The configuration with the overrides applied, or the same object when the entry
            overrides nothing.

        Raises:
            EnergySystemBindingError: ``EF-1A`` for a value that does not fit its field.
        """
        entry = self.binding.entry
        if not entry.config:
            return config
        decoded = {
            key: self.codec.decode(key, value, f"components.{entry.name}.config.{key}", entry.name)
            for key, value in entry.config.items()
        }
        return replace_config(config, **decoded)

    def _expand_paths(self, config: Any) -> Any:
        """Turns the portable ``${var}`` spelling of the path fields into local paths.

        Args:
            config: The configuration with its overrides applied.

        Returns:
            The same configuration, its path fields expanded.

        Raises:
            EnergySystemFormatError: ``EF-04`` when a field references a variable the
                resolver does not know.
        """
        path_fields = [
            field.name
            for field in dataclasses.fields(self.binding.config_class)
            if self.is_path_field(field.name)
        ]
        if not path_fields:
            return config
        return PathFieldCodec.resolve(config, path_fields, self.resolver)

    @classmethod
    def is_path_field(cls, field_name: str) -> bool:
        """Whether a field name marks its value as a filesystem location.

        Args:
            field_name: The configuration field's name.

        Returns:
            ``True`` when the name is one of the path nouns or ends in one.
        """
        return any(
            field_name == noun or field_name.endswith(f"_{noun}") for noun in cls.PATH_KEY_NOUNS
        )


def configure_energy_system(
    model: EnergySystemFile,
    *,
    bindings: Optional[ClassBindings] = None,
    path_resolver: Optional[PathResolver] = None,
    file: Optional[str] = None,
    source_map: Optional[SourceMap] = None,
    simulation_parameters: Optional["SimulationParameters"] = None,
    prepared_series: Optional[PreparedSeriesStore] = None,
) -> ConfiguredSystem:
    """Builds, prepares and sizes every configuration of an energy-system file.

    The configuring and sizing stage of the lifecycle in one call, because they are one unit from
    outside: the configurations are only meaningful once they are sized, and the sizing can
    only run once they all exist. With a run, the preparation phase prepares every configuration's
    fixed input series between the two (``roadmap/preparation_phase_spec.md`` §4.1), so a fact
    summed over a profile reads the prepared profile. The binding rules of the configured file and the sizing rules
    of the setup rules judge the result. On return every configuration is complete, the report
    says where each computed number came from, and the warnings list the providers nobody read.

    The sizing kernel is called with no seed context but the run's year. Every fact this system
    uses comes from a component of this system, which is the property that makes a file
    self-contained: there is no second place — a Python setup, a command line — where a number
    could enter and quietly override what the file says. The year is no component's: it is the
    calendar year of the run, which a fact summed over a profile reads (the occupancy's yearly
    electricity). Without it, as when a command sizes a file without running it, such a fact is
    refused as provided by nobody (``EF-4A``) if a law reads it, and nothing changes otherwise.

    Args:
        model: The energy system to configure, after group expansion and validation.
        bindings: The class bindings, when a caller has already produced them; they are
            computed here otherwise.
        path_resolver: The registry expanding ``${var}`` path references; the default registry
            for this machine when omitted.
        file: The file's path, for the faults to name; ``None`` for a model built in Python.
        source_map: Which import produced a component, for a fault to name it; ``None`` for a
            file without imports.
        simulation_parameters: The run's parameters, for the preparation phase, which runs before the sizing, and
            for the year (``SimulationParameters.year``) the sizing is seeded with; ``None`` when sizing without a
            run, where the phase is skipped.
        prepared_series: The calculation's prepared series, which the run creates before this stage and later hands
            to its simulator; a contribution reads its configuration's results there, the occupancy its households'.
            A new store when ``None`` and the run's parameters are given.

    Returns:
        The configured system: configurations in file order, the sizing report and the
        warnings.

    Raises:
        EnergySystemClassBindingError: Listing every entry whose configuration cannot be built: a
            value that does not fit its field (``EF-1A``), a path variable nobody registered (``EF-04``).
        EnergySystemPreparationError: ``EF-4L`` when the preparation phase failed, before the sizing.
        EnergySystemSizingError: ``EF-4A`` … ``EF-4H`` for the kernel's eight failure modes,
            ``EF-4J`` for a group of fields sized together stated only in part and ``EF-4X`` for a
            failure that matches none, keeping the kernel's own message and naming the file
            location that caused it; raised from the kernel's exception.
    """
    resolved_bindings = bindings if bindings is not None else validate_classes(model, file=file, source_map=source_map)
    resolver = path_resolver if path_resolver is not None else PathResolver.default()
    outcome = ConfigurationOutcome.attempt(model, resolved_bindings, resolver, simulation_parameters, prepared_series)
    subject = ConfiguredDocument(model=model, outcome=outcome, file=file, source_map=source_map)
    try:
        SetupRuleRegistry.collect().run(RuleStage.BUILD, subject, model.setup_kind)
    except SetupRuleViolation as violation:
        cause = outcome.cause()
        if cause is None:
            raise
        raise violation from cause
    return outcome.configured()

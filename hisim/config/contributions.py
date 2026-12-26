"""Sizing-fact contributions: what a config class declares it computes for its siblings.

This module holds the *declaration* side of cross-component sizing: a config class that
is a source of sizing facts (the building contributing the heating load, a boiler
contributing its power band for its controller) declares that as a tuple of
:class:`FactContribution` objects on the class attribute named by
:attr:`FactContribution.CLASS_ATTRIBUTE`. The *resolution* side — reading these
declarations, validating the resulting dependency graph and computing the values at the
right moment — lives in :mod:`hisim.config.engine`.

Keeping declaration and resolution separate means a component author touching a config
class only ever reads this small module, while the engine's fixed-point machinery stays
out of sight. Like every module of the ``hisim.config`` package it imports nothing from
the rest of HiSim.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Set, Tuple, Union

from hisim.config.context import SizingContext
from hisim.config.laws import SizingError

#: One-step provenance of a contributed fact: ``(source, value)`` pairs naming the provider config
#: fields (or read context facts) the fact was computed from.
ProvenanceInputs = Tuple[Tuple[str, Any], ...]

#: Dynamic provenance provider for a :class:`FactContribution`: receives the resolved config and
#: contribution context, and returns ``{fact: ((source, value), ...)}`` for every declared fact.
ProvenanceCallable = Callable[[Any, SizingContext], Mapping[str, ProvenanceInputs]]

#: Static or dynamic provenance declaration on :class:`FactContribution`:
#: - a mapping ``{fact: (field_name, ...)}`` naming dataclass fields of the provider config
#:   (or facts in ``reads``), with ``()`` for a class constant; or
#: - a :data:`ProvenanceCallable` for conditional or context-dependent contributions.
ProvenanceSpec = Union[Mapping[str, Tuple[str, ...]], ProvenanceCallable]


@dataclass(frozen=True)
class FactContribution:
    """One declared output of a config class: which facts it computes, from what.

    The ``facts`` names are **static per class**: the set never depends on
    resolution, only the values do — ``compute`` may return ``None`` for a fact whose
    feature is off, and a consumer reading such a null fact fails hard with a
    "provided as null by X" attribution. ``compute`` receives the (by then fully
    resolved) config and the context view, a :class:`~hisim.config.context.ContributionContext` that carries the
    facts it reads and the prepared series of the calculation being sized, and must return exactly the declared keys.

    Which consumer reads which provider is deliberately *not* declared here: every
    declaring instance is addressable as ``"<instance name>.<fact>"``, a bare fact binds
    when exactly one instance in the resolved set declares it, and every other case is
    decided by the consumer's explicit sources mapping.

    An ``on_demand`` contribution is computed only when a configuration of the resolved set reads one of its facts,
    through a law of a field still to be sized or the reads of another contribution that is computed. Its facts are
    declared as always, so binding and ambiguity do not depend on it; it is for a value that costs something to
    compute, such as the yearly sum of the occupancy's load profile, which would otherwise load the profile in every
    sizing run, whether anything reads the sum or not.

    ``provenance`` declares what each contributed fact was computed from on the provider configuration (one step
    back), so the realized audit can trace a computed fact back to configuration fields. It is either a static
    mapping ``{fact: (field_name, ...)}`` (``()`` for a class constant) or a callable ``(config, ctx) -> {fact:
    ((source, value), ...)}``. ``None`` leaves provenance undeclared for anonymous test fixtures; production
    contributions are required to declare it by contract test.
    """

    #: Name of the class attribute under which a config class declares its
    #: contributions, e.g. ``BuildingConfig.SIZING_CONTRIBUTIONS = (FactContribution(...),)``.
    #: The engine reads the declarations through this name.
    CLASS_ATTRIBUTE: ClassVar[str] = "SIZING_CONTRIBUTIONS"

    facts: Tuple[str, ...]
    compute: Callable[[Any, SizingContext], Mapping[str, Any]]
    reads: Tuple[str, ...] = ()
    on_demand: bool = False
    #: The kinds of prepared results of its own configuration the contribution reads
    #: (``hisim.preparation.step.PreparedKind`` members; typed ``Any`` because this layer imports nothing of the
    #: preparation package). The engine refuses the contribution before computing it when the sizing was given no
    #: prepared series holding them.
    prepared: Tuple[Any, ...] = ()
    #: Explicit 1-step provenance of every declared fact, as static field names per fact or a callable.
    provenance: Optional[ProvenanceSpec] = None

    def __post_init__(self) -> None:
        """Validates the declared fact names and any static provenance mapping up front.

        Every engine fact must be a ``SizingContext`` field, so laws can read it and the
        single vocabulary of facts (one Size term per context field) extends to contributions.
        A static ``provenance`` mapping must cover exactly ``facts`` and map each fact to a
        tuple of field-name strings.
        """
        known = {field.name for field in dataclasses.fields(SizingContext)}
        unknown = [name for name in self.facts if name not in known]
        if unknown:
            raise SizingError(
                f"FactContribution declares unknown fact(s) {unknown}; every fact must be "
                "a SizingContext field (add the field and its Size term first)."
            )
        if isinstance(self.provenance, Mapping):
            if set(self.provenance) != set(self.facts):
                raise SizingError(
                    f"FactContribution provenance declares keys {sorted(self.provenance)} but "
                    f"contribution declares facts {sorted(self.facts)}; provenance must cover every declared fact."
                )
            for fact, fields in self.provenance.items():
                if not isinstance(fields, tuple) or not all(isinstance(name, str) and name for name in fields):
                    raise SizingError(
                        f"FactContribution provenance for '{fact}' must be a tuple of non-empty field-name "
                        f"strings, got {fields!r}."
                    )

    @classmethod
    def with_provenance(
        cls,
        provenance: Mapping[str, Tuple[str, ...]],
        *,
        compute: Callable[[Any, SizingContext], Mapping[str, Any]],
        reads: Tuple[str, ...] = (),
        on_demand: bool = False,
        prepared: Tuple[Any, ...] = (),
    ) -> "FactContribution":
        """Builds a :class:`FactContribution` whose declared facts are the keys of ``provenance``.

        Avoids listing the same fact names twice when every fact has static config-field provenance.

        Args:
            provenance: Mapping ``{fact: (field_name, ...)}`` in declaration order.
            compute: Callable computing the fact values from ``(config, ctx)``.
            reads: Context facts the contribution reads.
            on_demand: Whether to compute only when a consumer reads one of these facts.
            prepared: Prepared result kinds required by the contribution.

        Returns:
            The constructed :class:`FactContribution`.
        """
        return cls(
            facts=tuple(provenance),
            compute=compute,
            reads=reads,
            on_demand=on_demand,
            prepared=prepared,
            provenance=provenance,
        )

    def resolve_provenance(
        self,
        producer: str,
        config: Any,
        ctx: SizingContext,
        read_sources: Optional[Mapping[str, str]] = None,
    ) -> Optional[Dict[str, ProvenanceInputs]]:
        """Resolves the 1-step provenance of every fact this contribution produces.

        Bare field names are qualified with ``"<producer>."`` (for dataclass fields of ``config``)
        or ``"<read_provider>."`` (for facts listed in :attr:`reads`). Already-qualified names
        (containing a dot) are preserved, and any reference to ``producer`` is checked against
        the dataclass fields of ``config`` so typos fail loudly.

        Args:
            producer: The contributing config instance's address/name.
            config: The resolved provider configuration.
            ctx: The contribution context carrying any facts in :attr:`reads`.
            read_sources: Mapping from each fact in :attr:`reads` to its bound provider name.

        Returns:
            ``{fact: ((qualified_source, value), ...)}`` for every fact in :attr:`facts`, or
            ``None`` when :attr:`provenance` is undeclared.

        Raises:
            SizingError: If provenance keys do not match :attr:`facts`, an entry has the wrong
                shape, or a referenced field does not exist on ``config`` or in ``reads``.
        """
        if self.provenance is None:
            return None
        config_fields: Set[str] = (
            {field.name for field in dataclasses.fields(config)} if dataclasses.is_dataclass(config) else set()
        )
        reads_map = read_sources or {}
        if isinstance(self.provenance, Mapping):
            resolved: Dict[str, ProvenanceInputs] = {}
            for fact, names in self.provenance.items():
                pairs: List[Tuple[str, Any]] = []
                for field_name in names:
                    if field_name in config_fields:
                        pairs.append((f"{producer}.{field_name}", getattr(config, field_name)))
                    elif field_name in reads_map:
                        pairs.append((f"{reads_map[field_name]}.{field_name}", getattr(ctx, field_name)))
                    else:
                        raise SizingError(
                            f"{type(config).__name__} '{producer}' provenance for '{fact}' names "
                            f"unknown field '{field_name}'; known fields: {sorted(config_fields)}"
                        )
                resolved[fact] = tuple(pairs)
            return resolved
        raw = dict(self.provenance(config, ctx))
        if set(raw) != set(self.facts):
            raise SizingError(
                f"{type(config).__name__} '{producer}' computed provenance for {sorted(raw)} "
                f"but declared {sorted(self.facts)}; provenance must cover every declared fact."
            )
        resolved = {}
        for fact, entries in raw.items():
            pairs = []
            for entry in entries:
                if not isinstance(entry, tuple) or len(entry) != 2 or not isinstance(entry[0], str) or not entry[0]:
                    raise SizingError(
                        f"{type(config).__name__} '{producer}' provenance for '{fact}' must yield "
                        f"(source, value) pairs, got {entry!r}."
                    )
                source, value = entry
                pairs.append((self._qualify_source(producer, config, fact, source, config_fields, reads_map), value))
            resolved[fact] = tuple(pairs)
        return resolved

    @staticmethod
    def _qualify_source(
        producer: str,
        config: Any,
        fact: str,
        source: str,
        config_fields: Set[str],
        reads_map: Mapping[str, str],
    ) -> str:
        """Qualifies one provenance source name and validates any field named on ``config``."""
        if "." not in source:
            if source in config_fields:
                return f"{producer}.{source}"
            if source in reads_map:
                return f"{reads_map[source]}.{source}"
            raise SizingError(
                f"{type(config).__name__} '{producer}' provenance for '{fact}' names "
                f"unknown field '{source}'; known fields: {sorted(config_fields)}"
            )
        owner, field_name = source.split(".", 1)
        if owner == producer and config_fields and field_name not in config_fields:
            raise SizingError(
                f"{type(config).__name__} '{producer}' provenance for '{fact}' names "
                f"unknown field '{field_name}' on '{producer}'; known fields: {sorted(config_fields)}"
            )
        return source


def declared_facts_of(config_class: type) -> Tuple[str, ...]:
    """Lists the sizing facts one config class declares it computes, in declaration order.

    The engine's provider table (``SizingFactEngine.register``) and the machine-readable class description
    (``hisim.config.introspection``) both read it here, so they count a fact named twice the same way.

    Duplicates are collapsed — two contributions may legitimately name the same fact — and the
    declaration order is kept, because that order is what an author reads in the source.

    Example: a class declaring ``FactContribution(facts=("roof_area_in_m2", "number_of_apartments"))``
    and ``FactContribution(facts=("roof_area_in_m2",))`` yields
    ``("roof_area_in_m2", "number_of_apartments")``.

    Args:
        config_class: The configuration class to read; a class with no declarations answers with
            an empty tuple rather than raising, since not declaring anything is the normal case.

    Returns:
        The declared fact names, deduplicated, in declaration order.
    """
    ordered: List[str] = []
    for contribution in getattr(config_class, FactContribution.CLASS_ATTRIBUTE, ()) or ():
        for fact in contribution.facts:
            if fact not in ordered:
                ordered.append(fact)
    return tuple(ordered)

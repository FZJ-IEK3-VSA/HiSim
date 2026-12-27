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
import operator
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Tuple, Union

from hisim.config.context import SizingContext
from hisim.config.laws import SizingError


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

    ``provenance`` names what each fact is computed from, so that the realized audit can lead a sized value back to the
    configuration. It maps every fact to the names of its inputs: fields of the configuration, a part of a field with
    dots (``"description.roof"``), or facts of ``reads``; ``()`` says that the fact is a constant of the class.
    A configuration whose own values decide which inputs count gives a function of itself that returns the mapping.
    Example: ``{"maximal_thermal_power_in_watt": ("connected_load_in_w",)}``. The names stand beside the computation
    and are not derived from it, so ``tests/test_contribution_inputs.py`` compares the two for every component. ``None``,
    no statement, is for the configurations of tests.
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
    #: The names of the inputs of every fact, or a function of the configuration returning them.
    provenance: Optional[Union[Mapping[str, Tuple[str, ...]], Callable[[Any], Mapping[str, Tuple[str, ...]]]]] = None

    def __post_init__(self) -> None:
        """Validates the declared fact names against the SizingContext registry.

        Every engine fact must be a ``SizingContext`` field, so laws can read it and the
        single vocabulary of facts (one Size term per context field) extends to contributions.
        """
        known = {field.name for field in dataclasses.fields(SizingContext)}
        unknown = [name for name in self.facts if name not in known]
        if unknown:
            raise SizingError(
                f"FactContribution declares unknown fact(s) {unknown}; every fact must be "
                "a SizingContext field (add the field and its Size term first)."
            )

    @classmethod
    def with_provenance(cls, provenance: Mapping[str, Tuple[str, ...]], *, compute: Callable[[Any, SizingContext], Mapping[str, Any]]) -> "FactContribution":
        """Declares a contribution whose facts are the keys of ``provenance``, so that no fact is named twice.

        Example: ``with_provenance({"pv_peak_power_in_watt": ("power_in_watt",)}, compute=sizing_facts)``.

        Args:
            provenance: The names of the inputs of every fact, as :attr:`provenance` takes them.
            compute: Computes the facts from the configuration and the context.

        Returns:
            The contribution.
        """
        return cls(facts=tuple(provenance), compute=compute, provenance=provenance)

    def resolve_provenance(
        self, producer: str, config: Any, ctx: SizingContext, read_sources: Mapping[str, str]
    ) -> Optional[Dict[str, Tuple[Tuple[str, Any], ...]]]:
        """Returns the inputs of every fact as ``(source, value)`` pairs, or ``None`` when none are declared.

        Example: the producer ``"pv"`` with ``{"pv_peak_power_in_watt": ("power_in_watt",)}`` gives
        ``{"pv_peak_power_in_watt": (("pv.power_in_watt", 5000.0),)}``. A fact of :attr:`reads` is named after its
        provider instead, for example ``"<seed>.simulation_year"``.

        Args:
            producer: The name of the contributing configuration.
            config: That configuration, resolved.
            ctx: The facts the contribution read.
            read_sources: The provider of each of those facts.

        Raises:
            SizingError: If the declaration does not cover exactly :attr:`facts`, or names an input that is neither a
                field of the configuration nor a fact the contribution read.
        """
        if self.provenance is None:
            return None
        declared = self.provenance(config) if callable(self.provenance) else self.provenance
        if set(declared) != set(self.facts):
            raise SizingError(
                f"{type(config).__name__} '{producer}' declares provenance for {sorted(declared)} but contributes {sorted(self.facts)}."
            )
        config_fields = {field.name for field in dataclasses.fields(config)}
        resolved: Dict[str, Tuple[Tuple[str, Any], ...]] = {}
        for fact, names in declared.items():
            inputs: List[Tuple[str, Any]] = []
            for name in names:
                if name.partition(".")[0] in config_fields:
                    inputs.append((f"{producer}.{name}", operator.attrgetter(name)(config)))
                elif name in read_sources:
                    inputs.append((f"{read_sources[name]}.{name}", getattr(ctx, name)))
                else:
                    raise SizingError(
                        f"{type(config).__name__} '{producer}' declares '{name}' as an input of '{fact}', which is neither one of its "
                        f"fields nor a fact the contribution reads; its fields: {sorted(config_fields)}."
                    )
            resolved[fact] = tuple(inputs)
        return resolved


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

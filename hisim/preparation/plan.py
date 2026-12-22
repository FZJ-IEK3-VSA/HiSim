"""The plan of a preparation phase: which configuration's step runs in which order, and whose results it reads."""

from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple

from hisim.preparation.step import PreparationStep, PreparedKind, UnsizedConfigView


class PreparationPlanError(ValueError):
    """Raised for a plan that cannot run: a read without exactly one provider, a cycle, or a name given twice."""


@dataclass(frozen=True)
class PlannedStep:
    """One configuration's step in a plan."""

    #: The configuration's component name, ``config.component_id.key``; the store files its results under it.
    configuration_name: str
    configuration: Any
    step: PreparationStep


class PreparationPlan:
    """Orders the steps of a calculation's configurations and binds every read to its provider.

    Example: an occupancy declares ``LPG_HOUSEHOLD_RESULT`` and ``HOUSEHOLD_RUN_SERIES``, which reads the first; the
    plan runs the LPG kind first, and binds the run series to the occupancy's own LPG results.

    - **Binding.** A step that reads a kind is bound to the configuration it names, where it names one
      (``PreparationStep.provider_name_of``); else to its own configuration when that declares the kind, and
      otherwise to the one configuration of the calculation that does. No provider, or several unnamed ones, fail the plan
      (``roadmap/preparation_phase_spec.md`` §4.3, D15).
    - **Order.** The kinds are sorted topologically by what they read, in the order they first appear among the
      configurations; within a kind the configurations keep the order they were given. A cycle fails the plan.
    """

    def __init__(self, configurations: Sequence[Any]) -> None:
        """Plans the steps of the configurations, in the order given.

        Args:
            configurations: every configuration of the calculation; those without ``PREPARATION_STEPS`` are left out.

        Raises:
            PreparationPlanError: for two configurations of one name that declare steps, a read without exactly one
                provider, or a cycle between kinds.
        """
        self.steps: Tuple[PlannedStep, ...] = tuple(
            PlannedStep(configuration_name=config.component_id.key, configuration=config, step=step)
            for config in configurations
            for step in PreparationStep.steps_of(type(config))
        )
        self.refuse_names_given_twice(self.steps)
        self.providers: Dict[Tuple[str, PreparedKind], str] = {
            (planned.configuration_name, kind): self.provider_of(planned, kind, self.steps)
            for planned in self.steps
            for kind in planned.step.reads
        }
        self.kinds: Tuple[PreparedKind, ...] = self.order_of(self.steps)

    def steps_of_kind(self, kind: PreparedKind) -> Tuple[PlannedStep, ...]:
        """Return the planned steps of one kind, in the order of their configurations."""
        return tuple(planned for planned in self.steps if planned.step.kind is kind)

    @staticmethod
    def refuse_names_given_twice(steps: Sequence[PlannedStep]) -> None:
        """Refuse two configurations of one component name that both declare steps, as their results would mix.

        Example: two occupancies both named ``Occupancy`` are refused, naming ``Occupancy``; one occupancy with two
        steps is one name and passes.

        Args:
            steps: the planned steps.

        Raises:
            PreparationPlanError: naming every name two configurations share.
        """
        owners: Dict[str, List[int]] = {}
        for planned in steps:
            identities = owners.setdefault(planned.configuration_name, [])
            if id(planned.configuration) not in identities:
                identities.append(id(planned.configuration))
        shared = sorted(name for name, identities in owners.items() if len(identities) > 1)
        if shared:
            raise PreparationPlanError(f"Several configurations with preparation steps are named {shared}; a name is given once.")

    @staticmethod
    def provider_of(reader: PlannedStep, kind: PreparedKind, steps: Sequence[PlannedStep]) -> str:
        """Return the name of the configuration whose results of a kind a step reads.

        Example: an occupancy's run series read its own LPG results, even beside a second occupancy; a PV system's
        series read the one weather of the system, and two weathers are refused; a car's series read the occupancy its
        configuration names.

        Args:
            reader: the step that reads.
            kind: the kind it reads.
            steps: every planned step of the calculation.

        Returns:
            The provider's component name.

        Raises:
            PreparationPlanError: if the configuration the reader names does not provide the kind; or if it names
                none, its own does not provide the kind and the calculation holds no other provider or several. The
                message names the reader, the kind and the candidates.
        """
        candidates = list(dict.fromkeys(planned.configuration_name for planned in steps if planned.step.kind is kind))
        if reader.step.provider_name_of is not None:
            named = reader.step.provider_name_of(UnsizedConfigView(reader.configuration, reader.step.kind))
            if named not in candidates:
                raise PreparationPlanError(
                    f"The preparation step {reader.step.kind.name} of {reader.configuration_name} reads {kind.name} of '{named}', "
                    f"which no configuration of that name provides. The configurations that provide it: {', '.join(candidates) or 'none'}."
                )
            return named
        if reader.configuration_name in candidates:
            return reader.configuration_name
        if len(candidates) != 1:
            raise PreparationPlanError(
                f"The preparation step {reader.step.kind.name} of {reader.configuration_name} reads {kind.name}, which "
                f"{'no configuration provides' if not candidates else 'several configurations provide: ' + ', '.join(candidates)}. "
                "A read needs exactly one provider (roadmap/preparation_phase_spec.md §4.3)."
            )
        return candidates[0]

    @staticmethod
    def order_of(steps: Sequence[PlannedStep]) -> Tuple[PreparedKind, ...]:
        """Sort the kinds of the steps so that every kind comes after the kinds it reads.

        Kinds without a dependency between them keep the order they first appear in. Example: steps of
        ``HOUSEHOLD_RUN_SERIES`` (reading ``LPG_HOUSEHOLD_RESULT``) and of ``LPG_HOUSEHOLD_RESULT``, in that order, give
        ``(LPG_HOUSEHOLD_RESULT, HOUSEHOLD_RUN_SERIES)``.

        Args:
            steps: the planned steps.

        Returns:
            Every kind of the steps, once.

        Raises:
            PreparationPlanError: for a cycle, naming the kinds on it.
        """
        reads: Dict[PreparedKind, set] = {}
        for planned in steps:
            reads.setdefault(planned.step.kind, set()).update(planned.step.reads)
        ordered: List[PreparedKind] = []
        pending = list(reads)
        while pending:
            ready = next((kind for kind in pending if all(read in ordered or read not in reads for read in reads[kind])), None)
            if ready is None:
                raise PreparationPlanError(
                    f"The preparation steps read each other in a cycle: {', '.join(kind.name for kind in pending)}."
                )
            ordered.append(ready)
            pending.remove(ready)
        return tuple(ordered)

"""Adapter wiring :class:`~hisim.setup_rules.registry.SetupRuleRegistry` into :class:`~hisim.component_system.SimulationHooks`.

Drivers (such as :class:`~hisim.energy_system.executor.EnergySystemExecutor`) build hooks via
:meth:`RuleHooks.for_catalogue` and attach them to :class:`~hisim.simulator.Simulator`. Neither
``hisim.simulator`` nor ``hisim.postprocessing`` imports ``hisim.setup_rules``: the simulator calls
the neutral hooks, and AFTER_RUN rules run here before post-processing writes any files.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from hisim.component_system import AddedSystem, BuiltSystem, SimulationHooks
from hisim.contracts.setup_kind import SetupKind
from hisim.setup_rules.catalogue import CORE_RULES
from hisim.setup_rules.registry import RuleCatalogue, SetupRuleRegistry
from hisim.setup_rules.results import EnergyBalanceError
from hisim.setup_rules.rule import RuleStage
from hisim.setup_rules.subjects import RunResults

if TYPE_CHECKING:
    from hisim.postprocessing.energy_balance import EnergyBalanceReport
    from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer


class RuleHooks:
    """Factory that connects setup-rule registries to the simulator's neutral lifecycle hooks."""

    @classmethod
    def for_registry(cls, registry: SetupRuleRegistry) -> SimulationHooks:
        """Return simulation hooks that run ``registry`` at the BUILD and AFTER_RUN lifecycle points."""

        def _on_added(added: AddedSystem, kind: Optional[SetupKind]) -> None:
            registry.run(RuleStage.BUILD, added, kind)

        def _on_built(built: BuiltSystem, kind: Optional[SetupKind]) -> None:
            registry.run(RuleStage.BUILD, built, kind)

        return SimulationHooks(
            on_system_added=_on_added,
            on_system_built=_on_built,
            on_results_ready=lambda ppdt: cls.judge_results(ppdt, registry=registry),
        )

    @classmethod
    def for_catalogue(cls, catalogue: RuleCatalogue) -> SimulationHooks:
        """Return simulation hooks backed by a registry built from ``catalogue``."""
        return cls.for_registry(SetupRuleRegistry.from_catalogue(catalogue))

    @classmethod
    def default(cls) -> SimulationHooks:
        """Return simulation hooks backed by :data:`~hisim.setup_rules.catalogue.CORE_RULES`."""
        return cls.for_catalogue(CORE_RULES)

    @staticmethod
    def judge_results(
        ppdt: PostProcessingDataTransfer,
        subject: Optional[RunResults] = None,
        registry: Optional[SetupRuleRegistry] = None,
    ) -> EnergyBalanceReport:
        """Run the AFTER_RUN setup rules on a finished run and return the judged energy balance.

        The registry runs every rule of the stage ``AFTER_RUN`` the run's kind does not waive
        (``hisim/setup_rules/results.py``, ``hisim/setup_rules/meters.py``) and raises one violation listing every
        fault. A run whose energy balance the rules refuse (:class:`EnergyBalanceError`) first writes
        ``balance_report.json`` and the Sankeys when ``EXPORT_ENERGY_BALANCE`` asks for them, via
        :meth:`~hisim.postprocessing.postprocessing_main.PostProcessor.export_failed_energy_balance`, unless a
        declared port is not finite. A run whose result columns are not finite fails before its balance is read.

        Args:
            ppdt: The finished run: its options, its result directory and its setup kind.
            subject: Optional pre-built :class:`RunResults` (used by unit tests); built from ``ppdt`` when omitted.
            registry: Optional :class:`SetupRuleRegistry`; defaults to :data:`CORE_RULES`.

        Returns:
            The run's energy balance, for :meth:`~hisim.postprocessing.postprocessing_main.PostProcessor.run`.

        Raises:
            UndeclaredSetupKindError: If the run carries no setup kind.
            SetupRuleViolation: Listing every fault of the enforced rules after the run, as the family's error
                (``NonFiniteResultsError``, ``EnergyBalanceError``) when one family found them all.
        """
        from hisim.postprocessing.postprocessing_main import PostProcessor  # pylint: disable=import-outside-toplevel

        active_registry = registry if registry is not None else SetupRuleRegistry.from_catalogue(CORE_RULES)
        active_subject = (
            subject
            if subject is not None
            else RunResults(
                results=ppdt.results,
                outputs=tuple(ppdt.all_outputs),
                components=tuple(wrapped.my_component for wrapped in ppdt.wrapped_components),
                timesteps=ppdt.simulation_parameters.timesteps,
                read_energy_balance=lambda: PostProcessor.check_energy_balance(ppdt),
            )
        )
        try:
            active_registry.run(RuleStage.AFTER_RUN, active_subject, ppdt.setup_kind)
        except EnergyBalanceError:
            PostProcessor.export_failed_energy_balance(ppdt, active_subject.energy_balance)
            raise
        return active_subject.energy_balance

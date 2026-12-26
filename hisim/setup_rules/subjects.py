"""The result-stage subject of the setup rules: what the AFTER_RUN hook hands to its rules.

``RunResults`` is the result table and the outputs after the run, with the energy balance read from them when a rule
first asks for it (stage ``AFTER_RUN``). The build-stage system records ``AddedSystem`` and ``BuiltSystem`` live in
:mod:`hisim.component_system` (re-exported here temporarily while callers migrate); the declarative document subjects
live in :mod:`hisim.energy_system.rules.subjects`.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Callable, ClassVar, Tuple

from hisim.component_system import AddedSystem, BuiltSystem
from hisim.setup_rules.rule import RuleStage, RuleSubject

if TYPE_CHECKING:
    import pandas as pd

    from hisim.component import Component, ComponentOutput
    from hisim.postprocessing.energy_balance import EnergyBalanceReport

__all__ = ["AddedSystem", "BuiltSystem", "RunResults"]


@dataclass(frozen=True)
class RunResults(RuleSubject):
    """The results of one run, as the simulator hands them to the post-processing, and the run's energy balance.

    ``results`` is the result table, one row per step and one column per output; ``outputs`` are the outputs in the
    order of the columns; ``components`` are the components of the run in the order they were added; ``timesteps``
    is the number of steps the simulation parameters ask for, which the table has one row for each.
    ``read_energy_balance`` computes the run's energy balance (the declared ports, each component's balance, the links
    and the meters, :class:`~hisim.postprocessing.energy_balance.EnergyBalanceReport`) from those; :attr:`energy_balance`
    calls it once, when the first rule reads the balance. A rule that requires the finite-results rule therefore
    never makes the balance read a table that holds NaN, and the post-processing writes the report and the Sankeys
    from the same balance the rules judged. The subject imports nothing of the post-processing: the hook hands the
    function over.
    """

    STAGE: ClassVar[RuleStage] = RuleStage.AFTER_RUN

    results: pd.DataFrame
    outputs: Tuple[ComponentOutput, ...]
    components: Tuple[Component, ...]
    timesteps: int
    read_energy_balance: Callable[[], EnergyBalanceReport]

    @cached_property
    def energy_balance(self) -> EnergyBalanceReport:
        """Return the run's energy balance, computed by ``read_energy_balance`` on the first call and kept for the next.

        Example: the component-balance rule and the link rule of ``hisim/setup_rules/results.py`` both read it, and the
        balance is computed once for the two.

        Raises:
            ValueError: As :meth:`~hisim.postprocessing.energy_balance.ports.DeclaredPorts.collect` raises it, for a
                port or a loop the result table cannot be read for.
        """
        return self.read_energy_balance()

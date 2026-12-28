"""The result-stage subject of the setup rules: what the AFTER_RUN hook hands to its rules.

``RunResults`` is the result table and the outputs after the run, with the energy balance read from them when a rule
first asks for it (stage ``AFTER_RUN``). The build-stage system records ``AddedSystem`` and ``BuiltSystem`` live in
:mod:`hisim.component_system`; the declarative document subjects live in :mod:`hisim.energy_system.rules.subjects`.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Callable, ClassVar, Dict, Tuple, Union

from hisim.contracts.energy_ports import FluidLoopError
from hisim.setup_rules.rule import RuleStage, RuleSubject

if TYPE_CHECKING:
    import numpy as np
    import pandas as pd

    from hisim.component import Component, ComponentOutput
    from hisim.contracts.energy_ports import FluidLoopEnd, LoopQuantity
    from hisim.contracts.run_record import ComponentOutputRecord, ComponentRunRecord
    from hisim.fluid_loops import FluidLoopWalk, FluidLoopWiring
    from hisim.postprocessing.energy_balance import EnergyBalanceReport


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
    outputs: Tuple[Union[ComponentOutput, ComponentOutputRecord], ...]
    components: Tuple[Union[Component, ComponentRunRecord], ...]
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

    @cached_property
    def fluid_loop_walk(self) -> FluidLoopWalk:
        """Return the wiring of the run's fluid loops as its components declare and connect them, read once for all the rules.

        Raises:
            FluidLoopError: If a component tags a loop by half, which the build refuses first.
        """
        # The walk imports the component layer, which collecting the rules must not.
        from hisim.fluid_loops import FluidLoopWalk  # pylint: disable=import-outside-toplevel

        return FluidLoopWalk(self.components)

    @cached_property
    def fluid_loops(self) -> Tuple[FluidLoopWiring, ...]:
        """Return every closed fluid loop of the run, found once for all the rules.

        Raises:
            FluidLoopError: If a loop has no or two pump owners, which the build refuses first.
        """
        return self.fluid_loop_walk.loops()

    @cached_property
    def column_of(self) -> Dict[Tuple[str, str], int]:
        """Return the position of every output's column in the table, by its component and its name."""
        return {(output.component_name, output.field_name): column for column, output in enumerate(self.outputs)}

    def loop_column(self, member: FluidLoopEnd, quantity: LoopQuantity) -> np.ndarray:
        """Return one quantity of a fluid loop at one of its members, per step.

        It is the column of the output that holds the quantity (:meth:`~hisim.fluid_loops.FluidLoopWalk.source_of`): the
        member's own for what leaves it, the output its input reads for what arrives.

        Args:
            member: A member of a closed loop of the run.
            quantity: The quantity; the member tags a channel with it.

        Returns:
            The values, in the unit of the quantity.

        Raises:
            FluidLoopError: If the result table has no column for it, naming the member, the quantity and the output.
        """
        source = self.fluid_loop_walk.source_of(member, quantity)
        column = None if source is None else self.column_of.get(source)
        if column is None:
            output = "an input that is not connected" if source is None else f"{'.'.join(source)}, an output the run does not have"
            raise FluidLoopError(f"the {quantity.value} of {member.label} is {output}")
        values: np.ndarray = self.results.iloc[:, column].to_numpy(dtype=float)
        return values

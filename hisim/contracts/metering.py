"""How the exchanges the meters of a run declare are read: the energy of each step, and what a bill may be made from.

The energy balance and the lifecycle cost engine both read a meter by what it declares with ``metered_exchanges()``
(:class:`~hisim.contracts.energy_ports.MeteredExchange`). They share the two readers here, so that they cannot disagree
about a meter: :class:`MeterColumns` for the energy it counted, :class:`BilledExchanges` for the rule that its cost role
fits its exchanges, which the setup rule ``CB-15`` applies before a run and the cost engine after it.
"""

from __future__ import annotations

from typing import Any, Dict, Sequence, Tuple

import numpy as np
import pandas as pd

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort, MeteredExchange


class MeterColumns:
    """The result columns of a run, read as the energy a meter counted in each step."""

    def __init__(self, all_outputs: Sequence[Any], results: pd.DataFrame, seconds_per_timestep: float) -> None:
        """Remember the column of every output.

        Args:
            all_outputs: The run's outputs or their records, in the order of the frame's columns.
            results: The results, one column per output and one row per step.
            seconds_per_timestep: The length of one step, in s.
        """
        self.all_outputs = all_outputs
        self.results = results
        self.seconds_per_timestep = seconds_per_timestep
        self._column_of: Dict[Tuple[str, str], int] = {
            (output.component_name, output.field_name): column for column, output in enumerate(all_outputs)
        }

    def missing_outputs(self, component_name: str, exchange: MeteredExchange) -> Tuple[str, ...]:
        """Return the outputs an exchange names that the run does not have, the import first; empty when it can be read."""
        named = (exchange.import_output, exchange.export_output)
        return tuple(field_name for field_name in named if field_name is not None and (component_name, field_name) not in self._column_of)

    @staticmethod
    def describe_missing_output(component_name: str, exchange: MeteredExchange, field_name: str) -> str:
        """Return the sentence the energy balance and the bill report an output with that the run does not have."""
        return f"{component_name} declares that it meters {exchange.carrier.value} on its output {field_name}, which it does not have."

    def output(self, component_name: str, field_name: str) -> Any:
        """Return the declaration of one output of the run."""
        return self.all_outputs[self._column_of[(component_name, field_name)]]

    def kilowatt_hours(self, component_name: str, exchange: MeteredExchange) -> Tuple[np.ndarray, np.ndarray]:
        """Return the import and the export of one exchange in each step, in kWh; the export is 0 where none is declared.

        Each step is converted by the unit its output is declared in (:meth:`EnergyPort.kilowatt_hours_per_step`). For
        example, 4000 W over a step of 900 s are 1 kWh. A caller that sums the steps gets the energy the balance reports.

        Args:
            component_name: The meter's name.
            exchange: One of its exchanges, of which no output is missing (:meth:`missing_outputs`).

        Raises:
            ValueError: If an output is in a unit that gives no energy, such as °C.
        """
        energies = [np.zeros(len(self.results)), np.zeros(len(self.results))]
        for direction, field_name in enumerate((exchange.import_output, exchange.export_output)):
            if field_name is not None:
                column = self._column_of[(component_name, field_name)]
                factor = EnergyPort.kilowatt_hours_per_step(self.all_outputs[column].unit, self.seconds_per_timestep, exchange.carrier)
                energies[direction] = self.results.iloc[:, column].to_numpy(dtype=float) * factor
        return energies[0], energies[1]


class BilledExchanges:
    """The one rule for the exchanges a component is billed from."""

    @staticmethod
    def of(component: Any, class_name: str, relevance: CostRelevance) -> Tuple[MeteredExchange, ...]:
        """Return the exchanges a component is billed from, and refuse one whose declarations contradict each other.

        For example, the electricity meter gives its grid exchange, a boiler nothing. A component that declares
        ``PRICED`` is billed from the exchanges it declares as well.

        Args:
            component: The component or its frozen economics record, which holds the reason if its exchanges were refused
                when it was made (``metered_exchanges_error``).
            class_name: The name of the component's class.
            relevance: The cost role the class declares.

        Returns:
            What it declares to count at the system boundary, one exchange per carrier; empty for one that is no meter.

        Raises:
            CostDataError: If its exchanges cannot be read, for example because it declares a carrier twice
                (:meth:`MeteredExchange.declared_by`); if a ``METER`` declares none, or a ``FREE_OF_COST`` component
                declares one: what it measured would be missing from the bill without a word.
        """
        refusal = getattr(component, "metered_exchanges_error", None)
        if refusal is not None:
            raise CostDataError(refusal)
        try:
            exchanges = MeteredExchange.declared_by(component)
        except ValueError as err:
            raise CostDataError(str(err)) from err
        if relevance == CostRelevance.METER and not exchanges:
            raise CostDataError(
                f"The class {class_name} declares cost_relevance METER but no metered_exchanges(), so nothing it "
                "measures can be billed. Declare the exchange it counts at the system boundary, or FREE_OF_COST for a meter inside the house."
            )
        if relevance == CostRelevance.FREE_OF_COST and exchanges:
            raise CostDataError(
                f"The class {class_name} declares cost_relevance FREE_OF_COST, yet it meters "
                f"{', '.join(exchange.carrier.value for exchange in exchanges)}, which would not be billed. Declare METER."
            )
        return exchanges

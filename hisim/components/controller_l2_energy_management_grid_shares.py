"""How the energy manager's KPIs split the grid import over the loads, calculated from the result columns after a run."""

from typing import List

import pandas as pd

from hisim.component import ComponentOutput


class GridShares:
    """The calculations behind the energy manager's KPIs of the electricity each load takes from the grid."""

    @staticmethod
    def offered_participant_uncovered_draw_in_watt(
        surplus_offered_in_watt: pd.Series, realized_draw_in_watt: pd.Series
    ) -> pd.Series:
        """Return what generation left uncovered of the draw of a participant that is offered the surplus, per step, in W.

        A participant offered the surplus (the electric car, the battery) covers its draw from the offer as far as the
        offer reaches. A negative offer is a deficit and covers nothing. For example, an offer of 3,000 W and a draw of
        11,000 W leave 8,000 W uncovered; an offer of 5,000 W and a draw of 4,000 W leave 0 W; an offer of -2,000 W and
        a draw of 11,000 W leave 11,000 W. A discharging battery draws nothing and leaves 0 W.

        Why: the dispatch signal of these participants is the surplus offered to them, not what is left after them, so
        its negative part is not their uncovered draw, as it is for the other consumers.

        Args:
            surplus_offered_in_watt: The surplus offered to the participant in every step, in W.
            realized_draw_in_watt: The participant's realized draw in every step, in W; negative while it discharges.

        Returns:
            The participant's uncovered draw in every step, in W, zero or positive.

        Raises:
            ValueError: If the two series differ in length.
        """
        if len(surplus_offered_in_watt) != len(realized_draw_in_watt):
            raise ValueError(
                f"The offer ({len(surplus_offered_in_watt)} steps) and the realized draw "
                f"({len(realized_draw_in_watt)} steps) must cover the same steps."
            )
        offer_in_watt = surplus_offered_in_watt.to_numpy(dtype=float).clip(min=0.0)
        draw_in_watt = realized_draw_in_watt.to_numpy(dtype=float)
        return pd.Series((draw_in_watt - offer_in_watt).clip(min=0.0), index=surplus_offered_in_watt.index)

    @staticmethod
    def shares_of_grid_import_in_watt(
        grid_balance_in_watt: pd.Series, uncovered_draws_in_watt: List[pd.Series]
    ) -> List[pd.Series]:
        """Return how much of the grid import each load takes, per step, in W.

        The import of a step is split over the loads in proportion to what generation left uncovered of each. For
        example, loads with 300 W and 100 W uncovered and an import of 200 W take 150 W and 50 W; the other 200 W
        came from the battery, or from a CHP or fuel cell that the manager ranks after the loads.

        Why: a discharging battery covers the loads together and not one before the other, so each gets the same
        part of its uncovered draw from it; the electricity of a CHP or fuel cell is divided in the same way. The shares
        add up to the import in every step. Only an import for something that is not among the loads stays out: no load
        gets more than its uncovered draw.

        Args:
            grid_balance_in_watt: The manager's balance in every step, in W; negative for an import.
            uncovered_draws_in_watt: For each load, what generation left uncovered of its draw, in W, zero or positive.

        Returns:
            Each load's share of the import in every step, in W, in the order of ``uncovered_draws_in_watt``.
        """
        total_in_watt = sum(uncovered_draws_in_watt, start=pd.Series(0.0, index=grid_balance_in_watt.index))
        imported_part = ((-grid_balance_in_watt).clip(lower=0.0) / total_in_watt.where(total_in_watt > 0.0, 1.0)).clip(upper=1.0)
        return [uncovered_in_watt * imported_part for uncovered_in_watt in uncovered_draws_in_watt]

    @staticmethod
    def result_column_in_watt(
        output: ComponentOutput, all_outputs: List[ComponentOutput], postprocessing_results: pd.DataFrame
    ) -> pd.Series:
        """Return an output's result column, found by its global index, its position in ``all_outputs``.

        Args:
            output: The output whose column is wanted.
            all_outputs: Every output of the simulation.
            postprocessing_results: The result time series, column-aligned with ``all_outputs``.

        Returns:
            The output's values in every step, in W.

        Raises:
            ValueError: If the output is not at its global index. One that was never registered has the index -1,
                which would read the last column without a word.
        """
        index = output.global_index
        if not (0 <= index < len(all_outputs) and all_outputs[index] is output):
            raise ValueError(
                f"{output.full_name} is not at its global index {index} in the outputs, so its result column is unknown."
            )
        return postprocessing_results.iloc[:, index]

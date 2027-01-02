"""How the energy manager's KPIs split the grid import over the loads, calculated from the result columns after a run."""

from typing import List

import pandas as pd


class GridShares:
    """The calculations behind the energy manager's KPIs of the electricity each load takes from the grid.

    Every series is a column of one run's result table, or calculated from such columns, so all have the same steps.
    """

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
        """
        return (realized_draw_in_watt - surplus_offered_in_watt.clip(lower=0.0)).clip(lower=0.0)

    @staticmethod
    def imported_part_of_uncovered_draws(
        grid_import_in_watt: pd.Series, uncovered_draws_in_watt: List[pd.Series]
    ) -> pd.Series:
        """Return which part of its uncovered draw every load takes from the grid, per step, from 0 to 1.

        The import of a step is split over the loads in proportion to what generation left uncovered of each. For
        example, loads with 300 W and 100 W uncovered and an import of 200 W each take the part 0.5, which is 150 W and
        50 W; the other 200 W came from the battery, or from a CHP or fuel cell that covers the loads' deficit.

        Why: a discharging battery, a CHP or a fuel cell covers the deficit of the loads together and not one load
        before the other, so each load gets the same part of its uncovered draw from them.

        The loads' shares add up to the import as long as the import is for these loads. An import that is larger than
        all uncovered draws together is for something that is not among them, such as the surplus controller of a
        district: the part is then 1, and the rest of the import is in no load's share.

        Args:
            grid_import_in_watt: The import from the grid in every step, in W, zero or positive.
            uncovered_draws_in_watt: For each load, what generation left uncovered of its draw, in W, zero or positive.

        Returns:
            The part in every step, the same for every load; 0 where nothing is uncovered and nothing is imported.
        """
        total_in_watt = sum(uncovered_draws_in_watt, start=pd.Series(0.0, index=grid_import_in_watt.index))
        return (grid_import_in_watt / total_in_watt.where(total_in_watt > 0.0, 1.0)).clip(upper=1.0)

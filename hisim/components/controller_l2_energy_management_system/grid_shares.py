"""How the energy manager's KPIs split the grid import over the loads, calculated from the result columns after a run."""

from typing import List

import pandas as pd


class GridShares:
    """The calculations behind the energy manager's KPIs of the electricity each load takes from the grid.

    Every series is a column of one run's result table, or calculated from such columns, so all have the same steps.
    """

    @staticmethod
    def offered_participant_uncovered_draw_in_watt(
        *, surplus_offered_in_watt: pd.Series, realized_draw_in_watt: pd.Series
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
    def surplus_controller_uncovered_draw_in_watt(*, signal_in_watt: pd.Series, draw_in_watt: pd.Series) -> pd.Series:
        """Return what generation left uncovered of the draw of a district's surplus controller, per step, in W.

        The manager sends it what its draw leaves of the surplus, and counts the draw in the house's balance only where
        there is a surplus. For example, with a surplus of 300 W and a draw of 1,000 W the signal is -700 W and 700 W
        are uncovered. Without a surplus the signal is the whole draw, -1,000 W, which is not in the balance: 0 W.

        Args:
            signal_in_watt: The manager's signal to the controller in every step, in W.
            draw_in_watt: The controller's draw in every step, in W, zero or positive.

        Returns:
            The uncovered draw that is in the house's balance, in every step, in W, zero or positive.
        """
        return (-signal_in_watt).clip(lower=0.0).where(signal_in_watt + draw_in_watt > 0.0, 0.0)

    @staticmethod
    def imported_part_of_uncovered_draws(
        *, grid_import_in_watt: pd.Series, uncovered_draws_in_watt: List[pd.Series]
    ) -> pd.Series:
        """Return which part of its uncovered draw every participant takes from the grid, per step, from 0 to 1.

        The import of a step is split in proportion to what generation left uncovered of each draw. For example, loads
        with 300 W and 100 W uncovered and an import of 200 W each take the part 0.5, which is 150 W and 50 W; the
        other 200 W came from the battery, a CHP or a fuel cell.

        What is uncovered follows the manager's ranking: solar power covers the draws in that order, and what a CHP or
        fuel cell delivers beyond the deficit before it covers those after it. The rest of its electricity and that of
        the battery count for all uncovered draws alike, wherever they are ranked. For example, residents draw 100 W, a
        CHP after them delivers 300 W and a heat pump after it draws 400 W: 100 W and 200 W are uncovered, and of the
        200 W imported the residents take 66.7 W and the heat pump 133.3 W.

        Why: the ranking says who is offered electricity first, not whose deficit the battery or a CHP fills.

        Args:
            grid_import_in_watt: The import from the grid in every step, in W, zero or positive.
            uncovered_draws_in_watt: What generation left uncovered of each draw in the balance, in W, zero or positive.

        Returns:
            The part in every step, the same for everyone; 0 where nothing is uncovered or nothing is imported. It is at
            most 1, also where the import exceeds the uncovered draws by the tolerance to which a step converges.
        """
        total_in_watt = sum(uncovered_draws_in_watt, start=pd.Series(0.0, index=grid_import_in_watt.index))
        return (grid_import_in_watt / total_in_watt.where(total_in_watt > 0.0, 1.0)).clip(upper=1.0)

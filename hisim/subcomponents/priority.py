"""Hot-water priority time limit shared by boiler and heat-pump controllers.

When a single generator serves both domestic hot water and space heating, an uninterrupted hot-water charge can
starve the space-heating buffer. :class:`HotWaterPriorityLimit` and its per-step state record
:class:`HotWaterPriorityTimer` alternate hot-water charges with space-heating intervals whenever both circuits ask
for heat.
"""

import math
from dataclasses import dataclass
from typing import NamedTuple, Tuple

from hisim.subcomponents.base import Subcomponent


class HotWaterPriorityTimer(NamedTuple):
    """Where a hot-water charge stands against its maximum priority time, at the start or the end of a step.

    ``charge_time_in_seconds`` is how long the charge has had priority since it started or resumed;
    ``space_heating_interval_left_in_seconds`` how much of the space-heating interval after an interruption is left;
    ``charge_interrupted`` whether a charge waits for its interval to end, so a controller that latches its charge on
    its own mode (the boiler's diverter valve) can keep the charge pending while it heats the space. The idle timer,
    all zero and not interrupted, is the state of a generator with no charge running; a controller starts with it, and
    every other timer comes from :meth:`HotWaterPriorityLimit.decide`, whose times are never below 0 s. A
    ``NamedTuple``, not a dataclass, because :meth:`HotWaterPriorityLimit.decide` returns one in every pass of every step.
    """

    charge_time_in_seconds: float = 0.0
    space_heating_interval_left_in_seconds: float = 0.0
    charge_interrupted: bool = False


@dataclass(frozen=True, kw_only=True)
class HotWaterPriorityLimit(Subcomponent):
    """The maximum time a hot-water charge has priority over space heating, and the space-heating interval after it.

    A charge that has had priority for the maximum time while space heating asks for heat is interrupted for the
    space-heating interval; it then resumes, and repeats this until the tank reaches its target. A charge is never
    interrupted while space heating does not ask for heat (outside the heating season, or a space-heating circuit at
    its set temperature), and an interval ends early when space heating stops asking. The charge time counts the share
    of each step the charge actually runs, its part-load ratio (1 for a whole step, and 0 for a step in which the
    generator runs no charge, as a pellet burner in its minimum pause); the interval counts whole steps. Both are
    compared at the start of a step, so they round up to whole steps: with 15 / 15 minutes at 900 s whole-step charges
    and space heating take turns step by step, at 60 s 15 steps each, and a 900 s charge that runs 0.4 of its first step
    keeps priority for a second one. A maximum time of 0 s switches the limit off, and hot water has absolute priority.

    Sources: heat-pump system controllers interrupt a hot-water charge after an installer-set maximum time and then
    block it for a while, so space heating gets the generator: Vaillant multiMATIC VRC 700 ("Max. cylinder charge
    time", off or 20 to 120 min, default 45 min; "DHW req. anti-cycling time", 0 to 120 min, default 30 min),
    Mitsubishi Ecodan FTC3 PAC-IF041B-E ("DHW max. operation time", 30 to 120 min, default 60 min; "DHW mode
    restriction", 30 to 120 min, default 30 min). Siemens Albatros2 boiler and heat-pump controllers (operating
    line 5030 "Ladezeitbegrenzung", 10 to 600 min) interrupt the charge after the set time for as long again, give
    the generator's power to the heating circuits in the pause, and do not interrupt it while the heating circuits are
    off (summer, eco). The defaults of the boiler's and the heat pump's controllers are shorter than those factory
    settings, for the reason given at their fields.

    Args:
        maximum_hot_water_priority_time_in_seconds: How long a charge has priority before it is interrupted, in s; 0
            switches the limit off.
        space_heating_interval_after_hot_water_priority_in_seconds: How long space heating has the generator after an
            interruption, in s.
    """

    maximum_hot_water_priority_time_in_seconds: float
    space_heating_interval_after_hot_water_priority_in_seconds: float

    def __post_init__(self) -> None:
        """Refuse a negative time, and a limit without a space-heating interval, naming both values.

        For example, 900 s and 900 s are accepted, as is a maximum time of 0 s (no limit) with an interval of 0 s or
        more; an interval of 0 s beside a maximum time is refused, since an interruption without an interval would
        resume the charge on the step it was interrupted.

        Raises:
            ValueError: If a time is negative or not finite, or the maximum time is above 0 s and the interval is 0 s.
        """
        maximum = self.maximum_hot_water_priority_time_in_seconds
        interval = self.space_heating_interval_after_hot_water_priority_in_seconds
        both_are_times = 0.0 <= maximum < math.inf and 0.0 <= interval < math.inf
        if not both_are_times or (maximum > 0.0 and interval == 0.0):
            raise ValueError(
                "A hot-water priority limit needs maximum_hot_water_priority_time_in_seconds of at least 0 s (0 means "
                "no limit) and space_heating_interval_after_hot_water_priority_in_seconds of at least 0 s, above 0 s with "
                f"a limit, got {maximum!r} s and {interval!r} s."
            )

    def decide(
        self,
        *,
        timer: HotWaterPriorityTimer,
        charge_requested: bool,
        space_heating_requested: bool,
        seconds_per_timestep: float,
        charged_share_of_step: float,
    ) -> Tuple[bool, HotWaterPriorityTimer]:
        """Return whether the charge runs in this step, and the timer at the step's end.

        The rules, the first that applies winning:

        | condition | the charge runs | timer at the end of the step |
        |---|---|---|
        | the limit is off (maximum time 0) or no charge is requested | as requested | idle |
        | space heating asks for heat and an interval is running | no | interval less one step |
        | space heating asks for heat and the charge has had its maximum time | no | full interval less one step |
        | otherwise (an interval ends early when space heating stops asking) | yes | charge time plus the share run |

        A step the charge yields marks the timer ``charge_interrupted``; a step it runs clears the mark.

        For example, at 900 s with 15 / 15 minutes and space heating asking throughout, a charge requested on five
        whole steps runs on the first, third and fifth and yields the second and fourth to space heating; a charge
        that runs 0.4 of its first step has had 360 s of priority and runs the second step as well. Why the share: a
        charge that stops inside a step at its target has spent only that share of the step on hot water, as the
        same charge at 60 s would have.

        Args:
            timer: The timer at the start of the step.
            charge_requested: Whether the controller's own charge rule asks for a charge in this step.
            space_heating_requested: Whether the space-heating circuit asks for heat in this step.
            seconds_per_timestep: The step length, in s. The simulation parameters refuse one that is not a finite
                number above 0.
            charged_share_of_step: The share of the step the charge runs if it runs, its part-load ratio, from 0 to 1:
                the requested ratio of :meth:`hisim.part_load.PartLoadControl.next_requested_ratio` or the actual ratio
                the device reports (:meth:`hisim.part_load.PartLoadControl.actual_ratio`), both checked there.

        Returns:
            Whether the charge runs in this step, and the timer at the step's end.
        """
        if self.maximum_hot_water_priority_time_in_seconds == 0.0 or not charge_requested:
            return charge_requested, HotWaterPriorityTimer()
        if space_heating_requested and (
            timer.space_heating_interval_left_in_seconds > 0.0
            or timer.charge_time_in_seconds >= self.maximum_hot_water_priority_time_in_seconds
        ):
            interval_left_in_seconds = (
                timer.space_heating_interval_left_in_seconds
                if timer.space_heating_interval_left_in_seconds > 0.0
                else self.space_heating_interval_after_hot_water_priority_in_seconds
            )
            return False, HotWaterPriorityTimer(
                charge_time_in_seconds=0.0,
                space_heating_interval_left_in_seconds=max(interval_left_in_seconds - seconds_per_timestep, 0.0),
                charge_interrupted=True,
            )
        return True, HotWaterPriorityTimer(
            charge_time_in_seconds=timer.charge_time_in_seconds + charged_share_of_step * seconds_per_timestep,
            space_heating_interval_left_in_seconds=0.0,
            charge_interrupted=False,
        )

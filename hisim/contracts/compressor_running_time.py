"""The operating modes a heat pump publishes, and how long its compressor runs, read from what it publishes in each step.

The heat pump calculates with these rules, and the charts and the plausibility audit read the results with them.
"""

from dataclasses import dataclass
from enum import Enum, unique
from typing import ClassVar, List, Optional, Tuple, Union

import numpy as np


@unique
class HeatPumpMode(int, Enum):
    """The operating modes of the heat pump, with the values of its mode signals.

    The heat pump reads them on ``OnOffSwitchSH`` (space heating, cooling or off) and ``OnOffSwitchDHW`` (hot water or
    off) and publishes the mode it ran on ``OnOffStateHeatpump``. It turns each signal into a member once, where it reads
    it, and ``HeatPumpMode(signal)`` refuses a value without a mode; behind that point every function takes a member. For
    example, ``HeatPumpMode(2.0)`` is ``HeatPumpMode.DHW``, and ``HeatPumpMode(3.0)`` raises a ValueError.
    """

    #: Cooling the building through the space-heating circuit.
    COOLING = -1
    #: Neither heating nor cooling.
    OFF = 0
    #: Heating the building through the space-heating circuit.
    SPACE_HEATING = 1
    #: Heating the domestic hot water. A step longer than a cycle can cool in the rest of its time.
    DHW = 2


@dataclass(frozen=True)
class HeatingRuns:
    """The lengths of the compressor's runs that heat, from each start to its stop, each longer than 0.

    Attributes:
        for_the_rooms_in_minutes: The runs with space heating in them, also those that heat the hot water in between.
        for_hot_water_only_in_minutes: The runs that heat only the hot water.
    """

    #: Below this median the runs for the rooms count as too short, in min. An estimate of HiSim's plausibility audit
    #: that has no source.
    SHORTEST_MEDIAN_RUN_IN_MINUTES: ClassVar[float] = 30.0

    for_the_rooms_in_minutes: Tuple[float, ...]
    for_hot_water_only_in_minutes: Tuple[float, ...]


class CompressorRunningTime:
    """How long the compressor runs: the one rule for the brine pump, the defrost, hot-water starts and the heating time.

    The compressor modulates down to its minimum output and cycles below it. A hot-water charge does not modulate: it
    runs at the full output for the part-load ratio's share of the step.
    """

    @staticmethod
    def share_of_space_heating_step(
        *, heat_in_watt: float, share_of_full_output: float, minimum_output_in_watt: float
    ) -> float:
        """Return the fraction of a space-heating step the compressor runs, from 0 to 1.

        A step whose mean heat lies at or above the minimum output is one continuous run, even where the part-load
        ratio asks for the full output in only a part of it. Below the minimum the compressor cycles and runs the
        heat's share of the minimum. Where its full output is below its minimum, while it starts up or at a cold
        source, it runs the heat's share of that full output, the larger of the two. A minimum of 0 W is a compressor
        that modulates down to nothing: it never cycles and runs the whole step.

        For example, with a minimum of 2000 W and a full output of 8000 W, 4000 W give 1 and 1000 W give 0.5; with a
        full output of 1500 W, 1500 W give 1.

        Args:
            heat_in_watt: The heat of the step, its mean over the step, in W.
            share_of_full_output: That heat over the most the compressor could deliver in the whole step, from 0 to 1.
            minimum_output_in_watt: The compressor's minimum thermal output, in W, 0 or more.

        Returns:
            The running share.
        """
        if share_of_full_output <= 0.0:
            return 0.0
        if minimum_output_in_watt == 0.0 or heat_in_watt >= minimum_output_in_watt:
            return 1.0
        return max(share_of_full_output, heat_in_watt / minimum_output_in_watt)

    @classmethod
    def heating_time_in_hours(
        cls,
        *,
        on_off_state: np.ndarray,
        space_heating_thermal_power_in_watt: np.ndarray,
        space_heating_ratio: np.ndarray,
        hot_water_ratio: np.ndarray,
        minimum_output_in_watt: float,
        seconds_per_timestep: int,
    ) -> float:
        """Return the time the heat pump heated in the simulated period, space heating and hot water, in h.

        A hot-water step (published state 2) counts its part-load ratio. A space-heating step (1) counts
        :meth:`share_of_space_heating_step` of its heat, with its part-load ratio as the share of the full output; at a
        ratio of 1 that is the whole step, also where only the backup rod or a defrost ran. The published heat of a
        step in which the machine starts is already reduced by the start-up, so such a step below the minimum output
        counts a little less than the compressor ran. For example, at 900 s a space-heating step at a ratio of 0.2 that
        delivers half the minimum output adds 450 s, and a hot-water step at a ratio of 0.4 adds 360 s.

        Args:
            on_off_state: The published ``OnOffStateHeatpump`` per step.
            space_heating_thermal_power_in_watt: The published ``ThermalOutputPowerSH`` per step, in W.
            space_heating_ratio: The published ``ActualPartLoadRatioSh`` per step, from 0 to 1.
            hot_water_ratio: The published ``ActualPartLoadRatioDhw`` per step, from 0 to 1.
            minimum_output_in_watt: The compressor's minimum thermal output, in W, 0 or more.
            seconds_per_timestep: The step length, in s.

        Returns:
            The heating time, in h.
        """
        shares = cls.share_of_each_step(
            on_off_state=on_off_state,
            space_heating_thermal_power_in_watt=space_heating_thermal_power_in_watt,
            space_heating_ratio=space_heating_ratio,
            hot_water_ratio=hot_water_ratio,
            minimum_output_in_watt=minimum_output_in_watt,
        )
        # Not one sum over all shares: that adds them in another order and moves the last digits of the KPI.
        running_steps = float(shares[on_off_state == HeatPumpMode.DHW].sum()) + sum(shares[on_off_state == HeatPumpMode.SPACE_HEATING])
        return running_steps * seconds_per_timestep / 3600

    @classmethod
    def share_of_each_step(
        cls,
        *,
        on_off_state: np.ndarray,
        space_heating_thermal_power_in_watt: np.ndarray,
        space_heating_ratio: np.ndarray,
        hot_water_ratio: Optional[np.ndarray],
        minimum_output_in_watt: Union[float, np.ndarray],
    ) -> np.ndarray:
        """Return the fraction of every step in which the compressor heats, from 0 to 1.

        A hot-water step counts its part-load ratio, a space-heating step :meth:`share_of_space_heating_step`, and a
        cooling or off step 0. For example, a hot-water step at a ratio of 0.4 and an off step give 0.4 and 0.

        Args:
            on_off_state: The published ``OnOffStateHeatpump`` per step.
            space_heating_thermal_power_in_watt: The published ``ThermalOutputPowerSH`` per step, in W.
            space_heating_ratio: The published ``ActualPartLoadRatioSh`` per step, from 0 to 1.
            hot_water_ratio: The published ``ActualPartLoadRatioDhw`` per step, from 0 to 1, or None for a heat pump that
                heats no hot water and does not publish it.
            minimum_output_in_watt: The compressor's minimum thermal output, in W, 0 or more; one value or one per step.

        Returns:
            One share per step.

        Raises:
            ValueError: If the values differ in length, if a ratio is not from 0 to 1, or if there is a hot-water step
                without a ratio for it.
        """
        heats_the_rooms, heats_hot_water = on_off_state == HeatPumpMode.SPACE_HEATING, on_off_state == HeatPumpMode.DHW
        if hot_water_ratio is None:
            if heats_hot_water.any():
                raise ValueError("The heat pump heats hot water, but its part-load ratio for it is missing.")
            hot_water_ratio = np.zeros(len(on_off_state))
        minimum_of_each_step = np.broadcast_to(minimum_output_in_watt, on_off_state.shape)
        cls.refuse_different_lengths(on_off_state, space_heating_thermal_power_in_watt, space_heating_ratio, hot_water_ratio)
        shares = np.where(heats_hot_water, hot_water_ratio, np.where(heats_the_rooms, space_heating_ratio, 0.0))
        if not ((shares >= 0.0) & (shares <= 1.0)).all():
            raise ValueError(f"The part-load ratios of a heat pump lie from 0 to 1, got {shares.min()} to {shares.max()}.")
        of_the_rooms = (values[heats_the_rooms].tolist() for values in (space_heating_thermal_power_in_watt, space_heating_ratio, minimum_of_each_step))
        shares[heats_the_rooms] = [
            cls.share_of_space_heating_step(heat_in_watt=heat_in_watt, share_of_full_output=ratio, minimum_output_in_watt=minimum_in_watt)
            for heat_in_watt, ratio, minimum_in_watt in zip(*of_the_rooms, strict=True)
        ]
        return shares

    @staticmethod
    def refuse_different_lengths(*values_by_step: np.ndarray) -> None:
        """Refuse values that do not cover the same steps, which would otherwise be cut to the shortest without a word.

        Raises:
            ValueError: If the values differ in length.
        """
        lengths = [len(values) for values in values_by_step]
        if len(set(lengths)) > 1:
            raise ValueError(f"The published values of a heat pump cover the same steps, got {', '.join(map(str, lengths))} steps.")

    @classmethod
    def heating_runs(cls, *, on_off_state: np.ndarray, counter_on_off: np.ndarray, running_minutes: np.ndarray) -> "HeatingRuns":
        """Return how long the compressor runs from each start to its stop, for the runs that heat.

        A stretch is a row of neighbouring steps of space heating or hot water; a change between the two does not stop
        the compressor. A step longer than a cycle can hold several starts, which the heat pump adds to its count; the
        stretch then counts as so many runs of equal length. Example: two space-heating steps of 900 s, each on for half
        its time with a start of its own, are two runs of 7.5 min and not one of 15.

        In such long steps the heat pump adds up fractions of starts and counts one when they are whole. The running time
        of a stretch without a counted start therefore belongs to the run that is counted next. Example: five stretches
        of 2 min with one counted start in the last are one run of 10 min.

        A run that is under way when the simulation begins or ends counts with its part in the simulation. As in the heat
        pump's KPI, the growth of the count is what counts, so a start in the first step is such a run too. Hot water at a
        part-load ratio of 0 can count a start although the compressor does not run; that is no run.

        Only the runs that heat are returned, as in :meth:`heating_time_in_hours`: active cooling runs the compressor and
        passive cooling does not, and neither is in them.

        Args:
            on_off_state: The published ``OnOffStateHeatpump`` per step.
            counter_on_off: The published ``CounterOnOff`` per step.
            running_minutes: How long the compressor heats in each step, :meth:`share_of_each_step` of its length, in min.

        Returns:
            The lengths of the runs.

        Raises:
            ValueError: If the values differ in length.
        """
        cls.refuse_different_lengths(on_off_state, counter_on_off, running_minutes)
        for_the_rooms: List[float] = []
        for_hot_water_only: List[float] = []
        open_minutes, open_heats_the_rooms = 0.0, False
        starts_in_step = np.diff(counter_on_off, prepend=counter_on_off[:1])
        edges = np.flatnonzero(np.diff(np.concatenate(([0], (on_off_state > 0.0).astype(int), [0]))))
        # The sums over each stretch; the 0 behind the last step lets a stretch last until the end.
        minutes, starts, steps_for_the_rooms = (
            np.add.reduceat(np.append(values, 0.0), edges)[::2].tolist()
            for values in (running_minutes, starts_in_step, on_off_state == HeatPumpMode.SPACE_HEATING)
        )
        for first, end, minutes_of_stretch, starts_of_stretch, steps in zip(edges[::2], edges[1::2], minutes, starts, steps_for_the_rooms, strict=True):
            open_minutes += minutes_of_stretch
            open_heats_the_rooms |= steps > 0.0
            # The heat pump counts no start where it ran before: before the simulation, or for cooling right before the stretch.
            ran_before = first == 0 or on_off_state[first - 1] < 0.0
            count = round(starts_of_stretch) + int(ran_before)
            if count == 0 and end == edges[-1]:
                count = 1
            if count > 0:
                runs = for_the_rooms if open_heats_the_rooms else for_hot_water_only
                if open_minutes > 0.0:
                    runs.extend([open_minutes / count] * count)
                open_minutes, open_heats_the_rooms = 0.0, False
        return HeatingRuns(for_the_rooms_in_minutes=tuple(for_the_rooms), for_hot_water_only_in_minutes=tuple(for_hot_water_only))

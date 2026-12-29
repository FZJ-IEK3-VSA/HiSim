"""The heat pump's operating mode and how long it has lasted: :class:`OperatingTrack`, alone and through steps of the heat pump."""

import math
from typing import ClassVar, Dict, List, Tuple

import pytest

from hisim.component_trace.snapshot import StateSnapshot
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib as HeatPump, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import OperatingTrack
from hisim.contracts.compressor_running_time import HeatPumpMode
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base

OFF, ROOMS, WATER, COOLING = HeatPumpMode.OFF, HeatPumpMode.SPACE_HEATING, HeatPumpMode.DHW, HeatPumpMode.COOLING


class TestTheTrack:
    """The track without a heat pump, against tables written out by hand."""

    @pytest.mark.parametrize(
        ("mode", "requests_in_time", "released_at_in_seconds"),
        [
            # what becomes of a request for off, space heating, hot water and cooling before the time is over
            (ROOMS, (ROOMS, ROOMS, WATER, COOLING), 600),
            (WATER, (WATER, ROOMS, WATER, COOLING), 600),
            (COOLING, (COOLING, COOLING, COOLING, COOLING), 600),
            (OFF, (OFF, OFF, OFF, OFF), 1200),
        ],
    )
    def test_the_minimum_times_hold_until_exactly_their_end(
        self, mode: HeatPumpMode, requests_in_time: Tuple[HeatPumpMode, ...], released_at_in_seconds: int
    ) -> None:
        """Run for 600 s, pause for 1200 s: two different times, so that reading one for the other fails."""
        for requested, held in zip((OFF, ROOMS, WATER, COOLING), requests_in_time, strict=True):
            for elapsed, expected in ((released_at_in_seconds - 1, held), (released_at_in_seconds, requested)):
                assert OperatingTrack(mode, elapsed).apply_minimum_times(
                    requested_mode=requested, minimum_running_time_in_seconds=600, minimum_idle_time_in_seconds=1200
                ) is expected

    @pytest.mark.parametrize(
        ("mode", "times_in_seconds", "after_a_step_in_seconds"),
        [
            # heating, cooling and off so far; the time after 60 s of off, space heating, hot water and cooling
            (OFF, (0, 0, 600), (660, 60, 60, 60)),
            (ROOMS, (600, 0, 0), (60, 660, 660, 60)),
            (WATER, (600, 0, 0), (60, 660, 660, 60)),
            (COOLING, (0, 600, 0), (60, 60, 60, 660)),
        ],
    )
    def test_the_time_goes_on_or_begins_anew(
        self, mode: HeatPumpMode, times_in_seconds: Tuple[int, int, int], after_a_step_in_seconds: Tuple[int, ...]
    ) -> None:
        """Space heating and hot water share one time; every other change begins with the step."""
        track = OperatingTrack(mode, 600)
        assert (track.time_on_heating_in_seconds, track.time_on_cooling_in_seconds, track.time_off_in_seconds) == times_in_seconds
        for following, elapsed in zip((OFF, ROOMS, WATER, COOLING), after_a_step_in_seconds, strict=True):
            assert track.advance(next_mode=following, seconds_per_timestep=60) == OperatingTrack(following, elapsed)


class TestTheHeatPump:
    """Steps of a whole heat pump, which carries its two tracks from step to step."""

    HEAT_THE_ROOMS: ClassVar[Dict[str, float]] = {HeatPump.OnOffSwitchSH: 1.0}
    HEAT_THE_WATER: ClassVar[Dict[str, float]] = {HeatPump.OnOffSwitchDHW: 2.0}
    STAND_STILL: ClassVar[Dict[str, float]] = {}

    @staticmethod
    def heat_pump(seconds_per_timestep: int, before: OperatingTrack) -> HeatPump:
        """Return a heat pump that runs for 600 s and pauses for 900 s at least, with both tracks at ``before``."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep, cycling_mode=True)
        heat_pump.minimum_running_time_in_seconds, heat_pump.minimum_idle_time_in_seconds = 600, 900
        heat_pump.state.control = heat_pump.state.published = before
        return heat_pump

    @staticmethod
    def step(heat_pump: HeatPump, signals: Dict[str, float]) -> Dict[str, float]:
        """Run one step at 7 °C outside, or 30 °C where it cools, and return the outputs."""
        temperatures = {
            HeatPump.TemperatureAmbient: 30.0 if signals.get(HeatPump.OnOffSwitchSH) == -1.0 else 7.0,
            HeatPump.TemperatureInputSecondarySH: 30.0,
            HeatPump.TemperatureInputSecondaryDHW: 45.0,
            HeatPump.SetHeatingTemperatureSH: 35.0,
            HeatPump.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
        }
        return SingleStep.step(heat_pump, {**temperatures, **signals})

    def test_a_day_with_changes_holds_and_starts(self) -> None:
        """Steps of 300 s: a change to hot water in the minimum time, a stop at its end, a pause held for 900 s, a run held for 600 s."""
        heat_pump = self.heat_pump(300, OperatingTrack(OFF, 900))
        requests = [self.HEAT_THE_ROOMS, self.HEAT_THE_WATER, self.STAND_STILL] + 3 * [self.HEAT_THE_ROOMS] + 2 * [self.STAND_STILL]
        fields = (HeatPump.HeatPumpOnOffState, HeatPump.TimeOnHeating, HeatPump.TimeOff, HeatPump.CounterOnOff)
        published: List[Tuple[float, ...]] = [tuple(outputs[field] for field in fields) for outputs in (self.step(heat_pump, request) for request in requests)]
        assert published == [
            (1, 300, 0, 1),
            (2, 600, 0, 1),
            (0, 0, 300, 1),
            (0, 0, 600, 1),  # asked to heat and held
            (0, 0, 900, 1),  # held again
            (1, 300, 0, 2),
            (1, 600, 0, 2),  # asked to stop and held
            (0, 0, 300, 2),
        ]

    def test_a_step_at_ratio_0_parts_the_two_tracks_and_a_snapshot_keeps_them(self) -> None:
        """At 900 s the control track heats on while the published one is off; restored elsewhere the modes are members again."""
        heat_pump = self.heat_pump(900, OperatingTrack(ROOMS, 600))
        self.step(heat_pump, {**self.HEAT_THE_ROOMS, HeatPump.RequestedPartLoadRatioSh: 0.0})
        other = self.heat_pump(900, OperatingTrack(COOLING, 1800))
        StateSnapshot.restore(other, StateSnapshot.take(heat_pump))
        for state in (heat_pump.state, other.state):
            assert (state.control, state.published) == (OperatingTrack(ROOMS, 1500), OperatingTrack(OFF, 900))
            assert state.control.mode is ROOMS and state.published.mode is OFF

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_the_passes_before_the_last_one_leave_no_trace(self, seconds_per_timestep: int) -> None:
        """Passes in every other mode, each followed by a restore, change neither the outputs nor the state of the last pass."""
        before = OperatingTrack(ROOMS, 600)
        restless, calm = self.heat_pump(seconds_per_timestep, before), self.heat_pump(seconds_per_timestep, before)
        restless.i_save_state()
        for signals in (self.HEAT_THE_WATER, self.STAND_STILL, {HeatPump.OnOffSwitchSH: -1.0}):
            self.step(restless, signals)
            assert restless.state.control != before
            restless.i_restore_state()
        assert self.step(restless, self.HEAT_THE_ROOMS) == self.step(calm, self.HEAT_THE_ROOMS)
        assert restless.state == calm.state

    @pytest.mark.parametrize("signals", [{HeatPump.OnOffSwitchSH: 3.0}, {HeatPump.OnOffSwitchSH: math.nan}, {HeatPump.OnOffSwitchDHW: 0.5}])
    def test_an_unknown_signal_is_refused(self, signals: Dict[str, float]) -> None:
        """Also a wrong signal for the rooms beside a hot-water charge, which would hide it."""
        for beside in ({}, self.HEAT_THE_WATER):
            with pytest.raises(ValueError, match="is not a valid HeatPumpMode"):
                self.step(self.heat_pump(60, OperatingTrack(OFF, 900)), {**beside, **signals})

    def test_a_ratio_of_0_publishes_off_except_for_hot_water(self) -> None:
        """The published mode of each control mode at ratio 0, and at a small ratio the control mode itself."""
        for mode, at_ratio_0 in ((OFF, OFF), (ROOMS, OFF), (WATER, WATER), (COOLING, OFF)):
            assert HeatPump.published_mode(on_off=mode, actual_ratio=0.0) is at_ratio_0
            assert HeatPump.published_mode(on_off=mode, actual_ratio=0.1) is mode

    def test_a_mode_without_the_compressor_has_no_full_load(self) -> None:
        """Off, and cooling through the brine, are refused by name."""
        heat_pump = self.heat_pump(60, OperatingTrack.idle())
        heat_pump.passive_cooling_with_brine = True
        for mode in (OFF, COOLING):
            with pytest.raises(ValueError, match="compressor does not run in the mode"):
                heat_pump.full_load_electrical_power_of_mode_in_watt(
                    on_off=mode, conditions=None, space_heating_full_load_electrical_power_in_watt=1000.0  # type: ignore[arg-type]
                )

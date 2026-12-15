"""The cycling term of the heat-pump model rework, step (b): Cdh in the rating and a loss at every start.

The certified A12/W24 and A12/W30 points are the part-load points of the EN 14825 rating, where an on/off machine
cycles and an inverter does not. The Keymark population file of hisim-x2mu is not in the repository, so this module
uses the medians quoted in ``roadmap/heat_pump_model_rework_spec.md`` and in step (a)'s tests
(``tests/test_heat_pump_carnot_cop.py``): air 1,743 units, brine 176 units, brine at 0 °C. Comparing the model with
them means calibrating to the population's SCOP pair and applying the rating's Cdh at the bin's capacity ratio.

Every compressor start of a simulation owes ``P_el,full * t_start_loss`` of electricity that never becomes heat, booked
on its own consumption and loss ports, where ``P_el,full`` is the compressor's full-load electricity of the step in the
mode the start enters. A step books it only up to the headroom between the compressor's draw and its full load; the rest
carries over into the next running steps and is dropped at a stop (owner decision of 2026-12-14). The
step-length-independent tests here drive the heat pump with commanded starts, which is how the space-heating
controller's fractional hysteresis-cycle estimate reaches the device.
"""

import dataclasses
import math
from typing import ClassVar, Dict, List, Tuple

import pytest
from hplib import hplib as hpl

from hisim import hydronics
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.cycling import (
    CompressorControl,
    En14825Cycling,
    PartLoadRating,
    StartUpLossEnergyByMode,
    StartUpLossLedger,
)
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.hplib_operation import HeatPumpOperation
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopApplication, ScopCalibration, StandardizedSeasonalCop
from tests.test_heat_pump_flow_booking import SingleStep, flow_thermal_power_in_watt

pytestmark = pytest.mark.base


def generic(group_id: int) -> CarnotCopHeatPump:
    """Return hplib's generic 10 kW machine of group 1 (air) or 2 (brine), at the 5 K lift."""
    heatpump = CarnotCopHeatPump(
        hpl.HeatPump(hpl.get_parameters("Generic", group_id, -7 if group_id == 1 else 0, 52, 10000))
    )
    heatpump.delta_t = 5
    return heatpump


class TestTheStartUpLossTime:
    """The equivalent full-power time of one start, derived from EN 14825's Cdh test cycle."""

    def test_the_whole_cdh_deficit_gives_sixty_seconds(self) -> None:
        """A 600 s on-time at CR 0.5 with Cdh 0.9 gives t_start_loss = 600 * 0.1 * 0.5 / 0.5 = 60 s."""
        assert En14825Cycling.CDH_TEST_CYCLE_ON_TIME_IN_SECONDS == 600.0
        assert En14825Cycling.CDH_TEST_PART_LOAD_RATIO == 0.5
        assert En14825Cycling.DEGRADATION_COEFFICIENT[CompressorControl.ON_OFF] == 0.9
        assert En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS == pytest.approx(60.0)

    def test_the_rating_formula_reproduces_the_test_cycles_cop(self) -> None:
        """A start whose loss is 60 s of full-power electricity gives the standard's cyclic COP at CR 0.5.

        Catches a derivation that subtracts the start-up ramp's withheld heat from the deficit: the ramp is a delay at
        the law's COP, not a loss, and the Cdh test cycle's whole deficit is the loss.
        """
        full_load_cop = 4.0
        on_time = En14825Cycling.CDH_TEST_CYCLE_ON_TIME_IN_SECONDS
        loss_time = En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS
        from_deficit = full_load_cop * on_time / (on_time + loss_time)
        from_rating = StandardizedSeasonalCop.cycling_cop(
            full_load_cop=full_load_cop,
            capacity_ratio=En14825Cycling.CDH_TEST_PART_LOAD_RATIO,
            cycling_degradation_coefficient=En14825Cycling.DEGRADATION_COEFFICIENT[CompressorControl.ON_OFF],
        )
        assert from_deficit == pytest.approx(from_rating)


class TestTheLossEnergyOfAStep:
    """The energy a step's compressor starts owe, and its edges."""

    #: A compressor's full-load electricity for the hand numbers, in W: the household twin's machine on a mild April
    #: day (median at its start steps, 1-8 April 2021).
    FULL_LOAD_IN_WATT: ClassVar[float] = 1237.0

    @pytest.mark.parametrize(("number_of_starts", "expected_in_joule"), [(0, 0.0), (1, 74220.0), (2, 148440.0), (3, 222660.0)])
    def test_every_start_owes_sixty_seconds_of_full_load(self, number_of_starts: int, expected_in_joule: float) -> None:
        """N starts owe N * 1237 W * 60 s: one start is 74,220 J, 20.6 Wh, at any step length."""
        assert MoreAdvancedHeatPumpHPLib.start_up_loss_energy_in_joule(
            number_of_starts=number_of_starts, full_load_electrical_power_in_watt=self.FULL_LOAD_IN_WATT
        ) == pytest.approx(expected_in_joule, abs=1e-6)

    def test_a_compressor_without_full_load_owes_nothing(self) -> None:
        """A full load of 0 W, where the backup rod alone would carry a whole step, owes no loss for its start."""
        assert MoreAdvancedHeatPumpHPLib.start_up_loss_energy_in_joule(number_of_starts=1, full_load_electrical_power_in_watt=0.0) == 0.0

    @pytest.mark.parametrize(
        ("number_of_starts", "full_load", "message"),
        [(-1, 1237.0, "0 or more compressor starts"), (1, -1.0, "0 W or more"), (1, math.nan, "0 W or more")],
    )
    def test_impossible_arguments_are_refused(self, number_of_starts: int, full_load: float, message: str) -> None:
        """A negative start count or a negative or missing full load would owe a negative or NaN loss.

        The NaN case is hplib's group-3 Generic row, whose every parameter is NaN: the loss refuses it loudly.
        """
        with pytest.raises(ValueError, match=message):
            MoreAdvancedHeatPumpHPLib.start_up_loss_energy_in_joule(
                number_of_starts=number_of_starts, full_load_electrical_power_in_watt=full_load
            )


class TestTheEnergiesByMode:
    """The start-up loss energies kept by the mode of their start."""

    @pytest.mark.parametrize(
        ("mode", "expected"),
        [
            (1, StartUpLossEnergyByMode(15.0, 20.0, 30.0)),
            (2, StartUpLossEnergyByMode(10.0, 25.0, 30.0)),
            (-1, StartUpLossEnergyByMode(10.0, 20.0, 35.0)),
        ],
    )
    def test_an_energy_adds_to_its_modes_share(self, mode: float, expected: StartUpLossEnergyByMode) -> None:
        """10, 20 and 30 J of space heating, hot water and cooling plus 5 J of one mode add the 5 J there alone."""
        energies = StartUpLossEnergyByMode(10.0, 20.0, 30.0)
        assert energies.plus(mode=mode, energy_in_joule=5.0) == expected
        assert expected.total_in_joule == pytest.approx(65.0)

    def test_two_sets_of_energies_add_mode_by_mode(self) -> None:
        """10, 20 and 30 J combined with 1, 2 and 3 J give 11, 22 and 33 J."""
        assert StartUpLossEnergyByMode(10.0, 20.0, 30.0).combined_with(StartUpLossEnergyByMode(1.0, 2.0, 3.0)) == (
            StartUpLossEnergyByMode(11.0, 22.0, 33.0)
        )

    def test_nothing_added_needs_no_mode(self) -> None:
        """An off step drops 0 J under mode 0, and the energies stay as they are."""
        energies = StartUpLossEnergyByMode(10.0, 20.0, 30.0)
        assert energies.plus(mode=0, energy_in_joule=0.0) is energies

    @pytest.mark.parametrize(("mode", "energy", "message"), [(0, 5.0, "space heating"), (1, -1.0, "0 J or more"), (1, math.nan, "0 J or more")])
    def test_an_energy_of_no_compressor_mode_or_below_zero_is_refused(self, mode: float, energy: float, message: str) -> None:
        """Energy under the off mode, a negative or a NaN energy would corrupt the run's split by mode."""
        with pytest.raises(ValueError, match=message):
            StartUpLossEnergyByMode().plus(mode=mode, energy_in_joule=energy)


class TestTheStartUpLossLedger:
    """The full-load cap with carry-over, on hand numbers: a 2,000 W full load whose start owes 120 kJ."""

    #: The compressor's full-load electricity of the hand numbers, in W.
    FULL_LOAD_IN_WATT: ClassVar[float] = 2000.0

    #: The energy one start of that compressor owes, in J: 2,000 W * 60 s.
    ONE_START_IN_JOULE: ClassVar[float] = 120000.0

    @classmethod
    def step(
        cls,
        ledger: StartUpLossLedger,
        *,
        compressor_in_watt: float,
        starts: int = 0,
        mode: float = 1,
        seconds_per_timestep: float = 60.0,
    ) -> Tuple[float, StartUpLossLedger]:
        """Return the booked mean power of every mode and the ledger after one step of the hand-number compressor."""
        booked, after = ledger.after_step(
            mode=mode,
            created_energy_in_joule=starts * cls.ONE_START_IN_JOULE,
            full_load_electrical_power_in_watt=cls.FULL_LOAD_IN_WATT,
            compressor_electrical_power_in_watt=compressor_in_watt,
            seconds_per_timestep=seconds_per_timestep,
        )
        return booked.total_in_joule / seconds_per_timestep, after

    @pytest.mark.parametrize(
        ("pending", "running", "seconds_per_timestep", "expected_in_watt"),
        [
            (120000.0, 800.0, 60.0, 1200.0),
            (30000.0, 800.0, 60.0, 500.0),
            (120000.0, 2000.0, 60.0, 0.0),
            (120000.0, 2100.0, 60.0, 0.0),
            (120000.0, 1000.0, 900.0, 133.33333),
            (360000.0, 1900.0, 900.0, 100.0),
            (0.0, 800.0, 60.0, 0.0),
        ],
    )
    def test_a_step_books_the_pending_energy_up_to_its_headroom(
        self, pending: float, running: float, seconds_per_timestep: float, expected_in_watt: float
    ) -> None:
        """min(pending / dt, full load - running draw), at least 0: 120 kJ over 60 s at 800 W of 2,000 W book 1,200 W.

        A running draw above the full load leaves no headroom and books 0 W, never a negative loss.
        """
        assert StartUpLossLedger.booked_power_in_watt(
            pending_energy_in_joule=pending,
            full_load_electrical_power_in_watt=self.FULL_LOAD_IN_WATT,
            compressor_electrical_power_in_watt=running,
            seconds_per_timestep=seconds_per_timestep,
        ) == pytest.approx(expected_in_watt, abs=1e-4)

    @pytest.mark.parametrize(
        ("pending", "full_load", "running", "seconds_per_timestep", "message"),
        [
            (-1.0, 2000.0, 800.0, 60.0, "pending start-up loss"),
            (math.nan, 2000.0, 800.0, 60.0, "pending start-up loss"),
            (1.0, -1.0, 800.0, 60.0, "full-load electricity"),
            (1.0, 2000.0, -1.0, 60.0, "running electricity"),
            (1.0, 2000.0, 800.0, 0.0, "more than 0 s"),
        ],
    )
    def test_impossible_arguments_are_refused(
        self, pending: float, full_load: float, running: float, seconds_per_timestep: float, message: str
    ) -> None:
        """A negative or NaN energy or power, or no step, would book a negative, NaN or infinite loss."""
        with pytest.raises(ValueError, match=message):
            StartUpLossLedger.booked_power_in_watt(
                pending_energy_in_joule=pending,
                full_load_electrical_power_in_watt=full_load,
                compressor_electrical_power_in_watt=running,
                seconds_per_timestep=seconds_per_timestep,
            )

    def test_a_part_load_start_books_its_headroom_and_the_rest_in_the_next_step(self) -> None:
        """(a) At 40 % of full load (800 W) a 60 s start step books 0.6 * 2,000 W = 1,200 W, 72 kJ; the next books 48 kJ.

        Catches a loss booked on top of the running draw (2,000 W in the start step, 2,800 W in all) and a remainder
        that is lost instead of carried.
        """
        booked_in_watt, ledger = self.step(StartUpLossLedger(), compressor_in_watt=800.0, starts=1)
        assert booked_in_watt == pytest.approx(1200.0)
        assert ledger.pending_energy_in_joule == pytest.approx(48000.0)
        booked_in_watt, ledger = self.step(ledger, compressor_in_watt=800.0)
        assert booked_in_watt == pytest.approx(800.0)
        assert ledger.pending_energy_in_joule == 0.0
        assert ledger.booked.total_in_joule == pytest.approx(self.ONE_START_IN_JOULE)
        assert ledger.created == StartUpLossEnergyByMode(space_heating_in_joule=self.ONE_START_IN_JOULE)
        assert ledger.dropped.total_in_joule == 0.0

    def test_a_full_load_start_books_nothing_until_headroom_appears(self) -> None:
        """(b) A hot-water start at 2,000 W books 0 W, so does a second full-load step; 1,000 W of draw then books 1,000 W twice.

        Catches the doubled peak of a full-load start (4,000 W in the start step, the July-week finding of 2026-12-14).
        """
        booked_in_watt, ledger = self.step(StartUpLossLedger(), compressor_in_watt=2000.0, starts=1, mode=2)
        assert booked_in_watt == 0.0
        assert ledger.pending_energy_in_joule == pytest.approx(self.ONE_START_IN_JOULE)
        booked_in_watt, ledger = self.step(ledger, compressor_in_watt=2000.0, mode=2)
        assert booked_in_watt == 0.0
        for expected_pending_in_joule in (60000.0, 0.0):
            booked_in_watt, ledger = self.step(ledger, compressor_in_watt=1000.0, mode=1)
            assert booked_in_watt == pytest.approx(1000.0)
            assert ledger.pending_energy_in_joule == pytest.approx(expected_pending_in_joule, abs=1e-9)
        assert ledger.booked.total_in_joule == pytest.approx(self.ONE_START_IN_JOULE)
        assert ledger.created == StartUpLossEnergyByMode(hot_water_in_joule=self.ONE_START_IN_JOULE)

    def test_a_new_start_adds_its_energy_to_what_is_pending(self) -> None:
        """A start at 1,600 W leaves 96 kJ pending (24 kJ booked); a second start makes 216 kJ, of which 24 kJ are booked."""
        _booked, ledger = self.step(StartUpLossLedger(), compressor_in_watt=1600.0, starts=1)
        assert ledger.pending_energy_in_joule == pytest.approx(96000.0)
        booked_in_watt, ledger = self.step(ledger, compressor_in_watt=1600.0, starts=1)
        assert booked_in_watt == pytest.approx(400.0)
        assert ledger.pending_energy_in_joule == pytest.approx(192000.0)
        assert ledger.created.total_in_joule == pytest.approx(2 * self.ONE_START_IN_JOULE)

    def test_a_stop_drops_what_is_pending_and_counts_it(self) -> None:
        """(d) A full-load hot-water start owes 120 kJ; the next step's compressor is off, so it books 0 W and drops 120 kJ.

        Catches an off step that books electricity, and a dropped energy that disappears without a trace.
        """
        _booked, ledger = self.step(StartUpLossLedger(), compressor_in_watt=2000.0, starts=1, mode=2)
        booked_in_watt, ledger = self.step(ledger, compressor_in_watt=0.0, mode=0)
        assert booked_in_watt == 0.0
        assert ledger.pending_energy_in_joule == 0.0
        assert ledger.dropped == StartUpLossEnergyByMode(hot_water_in_joule=self.ONE_START_IN_JOULE)
        assert ledger.booked.total_in_joule == 0.0
        assert ledger.created.total_in_joule == pytest.approx(self.ONE_START_IN_JOULE)
        booked_in_watt, ledger = self.step(ledger, compressor_in_watt=0.0, mode=0)
        assert booked_in_watt == 0.0
        assert ledger.dropped.total_in_joule == pytest.approx(self.ONE_START_IN_JOULE)

    def test_a_step_without_compressor_cannot_create_energy(self) -> None:
        """A passive-cooling start runs no compressor: a ledger told it owes a loss refuses it loudly."""
        with pytest.raises(ValueError, match="starts no compressor"):
            self.step(StartUpLossLedger(), compressor_in_watt=0.0, starts=1, mode=-1)

    def test_a_900_s_step_with_a_part_time_run_books_within_the_step_average_bound(self) -> None:
        """(f) Half of a 900 s step at full load averages 1,000 W; its start books 120 kJ / 900 s = 133.3 W, all of it.

        Three starts of a step averaging 1,900 W owe 360 kJ, 400 W over the step, but book only the 100 W of headroom.
        """
        booked_in_watt, ledger = self.step(StartUpLossLedger(), compressor_in_watt=1000.0, starts=1, seconds_per_timestep=900.0)
        assert booked_in_watt == pytest.approx(133.33333, abs=1e-4)
        assert booked_in_watt <= self.FULL_LOAD_IN_WATT - 1000.0
        assert ledger.pending_energy_in_joule == pytest.approx(0.0, abs=1e-9)
        booked_in_watt, ledger = self.step(StartUpLossLedger(), compressor_in_watt=1900.0, starts=3, seconds_per_timestep=900.0)
        assert booked_in_watt == pytest.approx(100.0)
        assert ledger.pending_energy_in_joule == pytest.approx(270000.0)

    def test_the_summary_reports_the_created_booked_and_dropped_energy_in_kilowatt_hours(self) -> None:
        """10.8 MJ created by hot-water starts, 7.2 MJ booked and 3.6 MJ dropped read 3, 2 and 1 kWh, 33.3 % dropped."""
        ledger = StartUpLossLedger(
            pending=(),
            created=StartUpLossEnergyByMode(hot_water_in_joule=10.8e6),
            booked=StartUpLossEnergyByMode(hot_water_in_joule=7.2e6),
            dropped=StartUpLossEnergyByMode(hot_water_in_joule=3.6e6),
        )
        assert ledger.summary() == (
            "start-up loss created 3.000 kWh (space heating 0.000, hot water 3.000, cooling 0.000 kWh), "
            "booked 2.000 kWh (space heating 0.000, hot water 2.000, cooling 0.000 kWh), "
            "dropped 1.000 kWh (33.3 % of created; space heating 0.000, hot water 1.000, cooling 0.000 kWh), "
            "pending at the end 0.000 kWh"
        )

    @pytest.mark.parametrize(
        ("energy", "expected_taken", "expected_left"),
        [
            (150.0, StartUpLossEnergyByMode(50.0, 100.0, 0.0), ((1, 30.0),)),
            (100.0, StartUpLossEnergyByMode(0.0, 100.0, 0.0), ((1, 80.0),)),
            (40.0, StartUpLossEnergyByMode(0.0, 40.0, 0.0), ((2, 60.0), (1, 80.0))),
            (math.inf, StartUpLossEnergyByMode(80.0, 100.0, 0.0), ()),
            (0.0, StartUpLossEnergyByMode(), ((2, 100.0), (1, 80.0))),
        ],
    )
    def test_the_oldest_start_s_energy_is_taken_first(
        self, energy: float, expected_taken: StartUpLossEnergyByMode, expected_left: Tuple[Tuple[float, float], ...]
    ) -> None:
        """From 100 J of hot water queued before 80 J of space heating, 150 J take all the hot water and 50 J of heating."""
        taken, left = StartUpLossLedger.taken_oldest_first(((2, 100.0), (1, 80.0)), energy)
        assert taken == expected_taken
        assert left == expected_left

    def test_taking_a_negative_energy_is_refused(self) -> None:
        """A negative booking would give energy back to the queue."""
        with pytest.raises(ValueError, match="0 J or more"):
            StartUpLossLedger.taken_oldest_first(((2, 100.0),), -1.0)

    def test_a_hot_water_start_s_loss_stays_hot_water_when_space_heating_books_it(self) -> None:
        """A full-load hot-water start leaves 120 kJ of hot water; space heating at 1,000 W books 60 kJ of it as hot water.

        A space-heating start then queues 120 kJ of space heating behind the remaining 60 kJ of hot water; a step at
        500 W books 90 kJ, the hot water first: 60 kJ of hot water and 30 kJ of space heating. A stop drops the last
        90 kJ as space heating. Catches loss counted under the mode the compressor runs in rather than the start's.
        """
        _booked, ledger = self.step(StartUpLossLedger(), compressor_in_watt=2000.0, starts=1, mode=2)
        booked, ledger = ledger.after_step(
            mode=1,
            created_energy_in_joule=0.0,
            full_load_electrical_power_in_watt=self.FULL_LOAD_IN_WATT,
            compressor_electrical_power_in_watt=1000.0,
            seconds_per_timestep=60.0,
        )
        assert booked == StartUpLossEnergyByMode(hot_water_in_joule=60000.0)
        assert ledger.pending == ((2.0, 60000.0),)
        booked, ledger = ledger.after_step(
            mode=1,
            created_energy_in_joule=self.ONE_START_IN_JOULE,
            full_load_electrical_power_in_watt=self.FULL_LOAD_IN_WATT,
            compressor_electrical_power_in_watt=500.0,
            seconds_per_timestep=60.0,
        )
        assert booked.hot_water_in_joule == pytest.approx(60000.0)
        assert booked.space_heating_in_joule == pytest.approx(30000.0)
        assert [mode for mode, _energy in ledger.pending] == [1.0]
        assert ledger.pending_energy_in_joule == pytest.approx(90000.0)
        _booked, ledger = self.step(ledger, compressor_in_watt=0.0, mode=0)
        assert dataclasses.astuple(ledger.dropped) == pytest.approx((90000.0, 0.0, 0.0))
        assert dataclasses.astuple(ledger.booked) == pytest.approx((30000.0, 120000.0, 0.0))


class TestThePublishedStep:
    """Steps of the component book their compressor starts on two energy ports, under the full load, and close the balance."""

    #: Inputs of a whole space-heating step at 2 °C outside, a 30 °C return, a 30 °C buffer at the start of the step and
    #: a 35 °C set point.
    HEATING_STEP: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.0,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
    }

    #: Inputs of a whole hot-water step at 2 °C outside and a 45 °C tank return.
    HOT_WATER_STEP: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
    }

    #: The test machine's full-load space-heating electricity at :attr:`HEATING_STEP`, in W: hplib's generic 10 kW
    #: air/water machine at A2, a 30 °C return and its 5 K lift, 10,673 W of heat at the Carnot-efficiency COP of
    #: 3.71 (``ElectricalPowerAtFullLoadSpaceHeatingInWatt``).
    FULL_LOAD_IN_WATT: ClassVar[float] = 2863.44

    #: The compressor's draw in :attr:`HEATING_STEP` at 60 s, in W: the outlet held at 35 °C over the nominal
    #: 0.333 kg/s, about 65 % of the full load, so 999.11 W of headroom.
    RUNNING_AT_60_S_IN_WATT: ClassVar[float] = 1864.34

    @staticmethod
    def step(number_of_starts: int, seconds_per_timestep: int = 60) -> Tuple[MoreAdvancedHeatPumpHPLib, Dict[str, float]]:
        """Return the heat pump and the outputs of one step with ``number_of_starts`` commanded starts."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        outputs = SingleStep.step(
            heat_pump,
            {**TestThePublishedStep.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: float(number_of_starts)},
        )
        return heat_pump, outputs

    @staticmethod
    def started_from_off(heat_pump: MoreAdvancedHeatPumpHPLib) -> MoreAdvancedHeatPumpHPLib:
        """Return the heat pump with the state of a machine that has been off for ten minutes, so its next run starts."""
        heat_pump.state = dataclasses.replace(
            heat_pump.state,
            on_off_previous=0,
            published_on_off_previous=0,
            time_on_heating=0,
            published_time_on_heating=0,
            time_off=600,
            published_time_off=600,
        )
        return heat_pump

    @staticmethod
    def loss_in_watt_hour(outputs: Dict[str, float], seconds_per_timestep: int) -> float:
        """Return the step's booked start-up loss, in Wh."""
        return (
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
            * seconds_per_timestep
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )

    def test_one_start_at_60_s_books_its_headroom_and_carries_the_rest_until_all_47_72_wh_are_booked(self) -> None:
        """(a) 2863.44 W * 60 s = 47.72 Wh owed; the start step books the 999.11 W of headroom, the next two the rest.

        The compressor draws 1,864.34 W of the 2,863.44 W full load, so 999.11 W (16.65 Wh) fit in the start step; the
        next step's draw rises a little with the start-up ramp, so it fits 16.58 Wh, and the third books the last
        14.49 Wh. Catches a loss scaled by anything but the step's full-load electricity (hplib's
        ``p_el_ref`` of 7,193 W above all), and a loss booked on top of the running draw. The space-heating
        electricity carries the loss of the space-heating start, so it publishes the full load.
        """
        heat_pump, outputs = self.step(1)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt] == pytest.approx(
            self.FULL_LOAD_IN_WATT, abs=0.01
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(999.11, abs=0.01)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(
            self.RUNNING_AT_60_S_IN_WATT + 999.11, abs=0.01
        )
        losses_in_watt_hour = [self.loss_in_watt_hour(outputs, 60)]
        for _ in range(2):
            outputs = SingleStep.step(heat_pump, {**self.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: 0.0})
            losses_in_watt_hour.append(self.loss_in_watt_hour(outputs, 60))
        assert losses_in_watt_hour == pytest.approx([16.65, 16.58, 14.49], abs=0.01)
        assert sum(losses_in_watt_hour) == pytest.approx(47.72, abs=0.01)
        assert heat_pump.state.start_up_loss.pending_energy_in_joule == pytest.approx(0.0, abs=1e-6)

    def test_one_start_at_900_s_books_its_whole_loss_within_the_step(self) -> None:
        """At 900 s the 47.72 Wh are 190.90 W over the step, far inside its 990 W of step-average headroom."""
        heat_pump, outputs = self.step(1, 900)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(
            self.FULL_LOAD_IN_WATT * 60.0 / 900.0, abs=0.01
        )
        assert self.loss_in_watt_hour(outputs, 900) == pytest.approx(47.72, abs=0.01)
        assert heat_pump.state.start_up_loss.pending_energy_in_joule == pytest.approx(0.0, abs=1e-6)

    def test_three_starts_fill_the_headroom_and_the_ports_agree(self) -> None:
        """Three estimated starts in one 60 s step owe 3 * 47.72 Wh; the step books exactly up to full load, counted once.

        The space-heating electricity, which carries the loss, publishes the full load; the total is the sum of the
        per-mode, brine-pump and rod electricity with no separate loss term, and the loss port repeats the loss.
        """
        heat_pump, outputs = self.step(3)
        full_load_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
        loss_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(full_load_in_watt)
        assert loss_in_watt == pytest.approx(full_load_in_watt - self.RUNNING_AT_60_S_IN_WATT, abs=0.01)
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod]
        )
        assert heat_pump.state.start_up_loss.pending_energy_in_joule == pytest.approx(
            3 * full_load_in_watt * 60.0 - loss_in_watt * 60.0
        )

    def test_a_hot_water_start_books_nothing_in_its_full_load_step_and_the_loss_where_headroom_appears(self) -> None:
        """(b) A hot-water charge from off runs at its full load (3,959.74 W at the 45 °C return): its start books 0 W.

        A second hot-water step books 0 W as well. When the machine then switches to space heating, which is no start,
        the headroom of that step, early in the start-up ramp, books part of the hot-water start's loss, and that loss is
        hot-water electricity: ``ElectricalInputPowerDHW`` carries it while ``ElectricalInputPowerSH`` stays the
        compressor's draw. Catches the doubled start-step draw of the July week (2 x full load at a hot-water start) and
        a loss counted under the mode the compressor runs in rather than the start's.
        """
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL))
        outputs = SingleStep.step(heat_pump, self.HOT_WATER_STEP)
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW] == pytest.approx(3959.74, abs=0.01)
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(0.0, abs=1e-6)
        owed_in_joule = 3959.74 * En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS
        assert heat_pump.state.start_up_loss.pending_energy_in_joule == pytest.approx(owed_in_joule, abs=1.0)
        assert heat_pump.state.start_up_loss.created.hot_water_in_joule == pytest.approx(owed_in_joule, abs=1.0)
        outputs = SingleStep.step(heat_pump, self.HOT_WATER_STEP)
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(0.0, abs=1e-6)
        outputs = SingleStep.step(heat_pump, {**self.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: 0.0})
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
            - outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH]
        )
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
        )
        assert heat_pump.state.start_up_loss.pending_energy_in_joule == pytest.approx(
            owed_in_joule - outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] * 60.0, abs=1.0
        )

    def test_an_active_cooling_start_owes_the_loss_and_a_stop_drops_it(self) -> None:
        """(d) An air/water machine that starts cooling runs its compressor at full cooling load: it owes 60 s of it.

        The full-load step has no headroom and books 0 W; the next step is off, so the whole loss is dropped as cooling.
        The counterpart of the passive-cooling test in ``tests/test_heat_pump_flow_booking.py``, whose start runs no
        compressor and owes nothing: what decides is the compressor's electricity, not the mode.
        """
        heat_pump = self.started_from_off(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL))
        outputs = SingleStep.step(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 28.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 28.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 25.0,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 20.0,
            },
        )
        cooling_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling]
        owed_in_joule = cooling_in_watt * En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS
        assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
        assert cooling_in_watt > 0.0
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(0.0, abs=1e-6)
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] == pytest.approx(
            outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss]
        )
        assert heat_pump.state.start_up_loss.created.cooling_in_joule == pytest.approx(owed_in_joule, rel=1e-9)
        outputs = SingleStep.step(heat_pump, {MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 28.0})
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == 0.0
        assert heat_pump.state.start_up_loss.pending_energy_in_joule == 0.0
        assert heat_pump.state.start_up_loss.dropped.cooling_in_joule == pytest.approx(owed_in_joule, rel=1e-6)

    def test_the_declared_ports_close_the_components_energy_balance(self) -> None:
        """Electricity and ambient heat in equal the circuit's heat, the heat rejected and both losses out.

        The start-up loss enters through the per-mode electricity, which carries it, and leaves on its loss port.
        Catches a loss counted twice (a consumption port of its own beside the per-mode electricity) or not at all
        (no loss port): either would leave the balance open by the step's whole loss.
        """
        _heat_pump, outputs = self.step(2)
        assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] > 0.0
        delivered_heat_in_watt = flow_thermal_power_in_watt(
            outputs,
            MoreAdvancedHeatPumpHPLib.MassFlowOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSH,
        )
        consumption_in_watt = sum(
            outputs[field]
            for field in (
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod,
                MoreAdvancedHeatPumpHPLib.HeatFromAmbientInWatt,
            )
        )
        production_and_loss_in_watt = sum(
            outputs[field]
            for field in (
                MoreAdvancedHeatPumpHPLib.HeatToAmbientInWatt,
                MoreAdvancedHeatPumpHPLib.ElectricityLostInWatt,
                MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt,
            )
        ) + delivered_heat_in_watt
        assert consumption_in_watt == pytest.approx(production_and_loss_in_watt, rel=1e-9)

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_a_run_with_n_starts_books_n_times_e_start_and_never_exceeds_full_load(self, seconds_per_timestep: int) -> None:
        """(c) 1, 0, 2, 0 and 1 commanded starts, then running steps: 4 * 47.724 Wh booked, and every step stays at full load.

        At 60 s the 999 W of headroom per step books the 191 Wh over twelve steps; at 900 s every step books its own
        starts at once. In every step the compressor's draw plus the booked loss stays at or below the full load.
        """
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        starts_per_step: List[int] = [1, 0, 2, 0, 1] + [0] * 10
        loss_energy_in_watt_hour = 0.0
        for starts in starts_per_step:
            outputs = SingleStep.step(
                heat_pump,
                {**self.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: float(starts)},
            )
            assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] <= outputs[
                MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt
            ] * (1.0 + 1e-12)
            loss_energy_in_watt_hour += self.loss_in_watt_hour(outputs, seconds_per_timestep)
        expected_in_watt_hour = (
            sum(starts_per_step)
            * self.FULL_LOAD_IN_WATT
            * En14825Cycling.START_UP_LOSS_TIME_IN_SECONDS
            / hydronics.UnitConversion.JOULES_PER_WATT_HOUR
        )
        assert expected_in_watt_hour == pytest.approx(4 * 47.724, abs=0.01)
        assert loss_energy_in_watt_hour == pytest.approx(expected_in_watt_hour, rel=1e-5)
        assert heat_pump.state.start_up_loss.pending_energy_in_joule == pytest.approx(0.0, abs=1e-6)
        assert heat_pump.state.start_up_loss.dropped.total_in_joule == 0.0

    def test_a_repeated_pass_of_a_step_books_its_start_once(self) -> None:
        """(e) Saving the state, running a step's pass, restoring and running it again books one start, not two.

        Catches pending energy kept outside the step state: the second pass would add a second 47.72 Wh.
        """
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        values = {**self.HEATING_STEP, MoreAdvancedHeatPumpHPLib.CompressorStartsInStep: 1.0}
        heat_pump.i_save_state()
        SingleStep.step(heat_pump, values)
        heat_pump.i_restore_state()
        outputs = SingleStep.step(heat_pump, values)
        ledger = heat_pump.state.start_up_loss
        assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == pytest.approx(999.11, abs=0.01)
        assert ledger.created.total_in_joule == pytest.approx(self.FULL_LOAD_IN_WATT * 60.0, abs=1.0)
        assert ledger.booked.total_in_joule == pytest.approx(999.11 * 60.0, abs=1.0)
        assert ledger.pending_energy_in_joule == pytest.approx((self.FULL_LOAD_IN_WATT - 999.11) * 60.0, abs=1.0)


class TestTheSteppedEnergyTotals:
    """The step's energies and running totals, with the start-up loss in the total and in the electricity of its start's mode."""

    @staticmethod
    def operation() -> HeatPumpOperation:
        """A 900 s space-heating step's powers: 6,000 W of heat for 1,500 W of compressor and 500 W of rod electricity."""
        return HeatPumpOperation(
            thermal_power_space_heating_in_watt=6000.0,
            thermal_power_hot_water_in_watt=0.0,
            electrical_power_space_heating_in_watt=1500.0,
            electrical_power_hot_water_in_watt=0.0,
            electrical_power_cooling_in_watt=0.0,
            electrical_power_brine_pump_in_watt=0.0,
            electrical_power_heating_rod_in_watt=500.0,
            cop=3.0,
            eer=0.0,
            outlet_temperature_space_heating_in_celsius=35.0,
            outlet_temperature_hot_water_in_celsius=45.0,
            mass_flow_space_heating_in_kg_per_second=0.3,
            mass_flow_hot_water_in_kg_per_second=0.0,
        )

    @pytest.mark.parametrize(
        ("loss", "expected_space_heating_in_watt_hour", "expected_hot_water_in_watt_hour"),
        [
            (StartUpLossEnergyByMode(space_heating_in_joule=900000.0), 625.0, 0.0),
            (StartUpLossEnergyByMode(hot_water_in_joule=900000.0), 375.0, 250.0),
        ],
    )
    def test_the_loss_enters_the_total_and_the_electricity_of_its_start_s_mode(
        self, loss: StartUpLossEnergyByMode, expected_space_heating_in_watt_hour: float, expected_hot_water_in_watt_hour: float
    ) -> None:
        """2,000 W of the step and 900 kJ (250 Wh) of start-up loss over 900 s: 750 Wh in the total.

        A space-heating start's loss adds its 250 Wh to the 375 Wh of space heating; a hot-water start's loss booked in
        this space-heating step adds them to hot water instead. Catches a loss left out of the cumulative electrical
        total (the meter would see more than the heat pump's own total), left out of the per-mode electricity that
        feeds the SPF, or booked under the mode the compressor runs in rather than the start's.
        """
        state = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL).state
        state = dataclasses.replace(
            state,
            cumulative_electrical_energy_tot_in_watt_hour=100.0,
            cumulative_electrical_energy_space_heating_in_watt_hour=40.0,
            cumulative_thermal_energy_tot_in_watt_hour=300.0,
        )
        totals = MoreAdvancedHeatPumpHPLib.stepped_energy_totals(
            operation=self.operation(), state=state, seconds_per_timestep=900, start_up_loss=loss
        )
        assert totals.electrical_total_in_watt_hour == pytest.approx(750.0)
        assert totals.cumulative_electrical_total_in_watt_hour == pytest.approx(850.0)
        assert totals.electrical_space_heating_in_watt_hour == pytest.approx(expected_space_heating_in_watt_hour)
        assert totals.cumulative_electrical_space_heating_in_watt_hour == pytest.approx(40.0 + expected_space_heating_in_watt_hour)
        assert totals.electrical_hot_water_in_watt_hour == pytest.approx(expected_hot_water_in_watt_hour)
        assert totals.thermal_total_in_watt_hour == pytest.approx(1500.0)
        assert totals.cumulative_thermal_total_in_watt_hour == pytest.approx(1800.0)

    def test_without_a_loss_the_total_is_the_steps_electricity(self) -> None:
        """No start in the step: the electrical total is the 2,000 W of the step alone, 500 Wh over 900 s."""
        state = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL).state
        totals = MoreAdvancedHeatPumpHPLib.stepped_energy_totals(
            operation=self.operation(), state=state, seconds_per_timestep=900, start_up_loss=StartUpLossEnergyByMode()
        )
        assert totals.electrical_total_in_watt_hour == pytest.approx(500.0)


class TestTheKeymarkA12Points:
    """The calibrated law at the certified A12 points, with the rating's Cdh by machine type.

    The population file is on the owner's machine, outside the repository, so the medians below are the ones the
    rework spec and step (a)'s tests quote. "Before" is the pre-step-(b) rating without a cycling term (Cdh 1.0
    everywhere); "after" is the default of each machine's hplib group, on/off for brine and inverter for air.
    """

    #: The population's stated SCOP pair, W35 and W55, by hplib group.
    STATED_SCOPS: ClassVar[Dict[int, Tuple[float, float]]] = {1: (4.60, 3.39), 2: (5.20, 3.90)}

    #: Group, application, outlet at A12, median certified COP, the machine's compressor control, and the model's
    #: error against the certified COP before and after the cycling term, in percent (measured 2026-12-12: 5.529 and
    #: 5.213 at brine A12/W30, 6.648 and 6.276 at brine A12/W24, 8.419 and 6.285 for air either way).
    A12_POINTS: ClassVar[Tuple[Tuple[int, ScopApplication, float, float, CompressorControl, float, float], ...]] = (
        (1, ScopApplication.W35, 24.0, 7.920, CompressorControl.INVERTER, 6.3, 6.3),
        (1, ScopApplication.W55, 30.0, 6.230, CompressorControl.INVERTER, 0.9, 0.9),
        (2, ScopApplication.W35, 24.0, 5.755, CompressorControl.ON_OFF, 15.5, 9.1),
        (2, ScopApplication.W55, 30.0, 4.660, CompressorControl.ON_OFF, 18.6, 11.9),
    )

    #: How far a reported error may lie from its pinned value, in percentage points: the rounding of the report.
    ERROR_TOLERANCE_IN_PERCENTAGE_POINTS: ClassVar[float] = 0.05

    @staticmethod
    def capacity_ratio(heatpump: CarnotCopHeatPump, application: ScopApplication, part_load: PartLoadRating) -> float:
        """Return the A12 bin's demand over the machine's minimum output, dimensionless, as the rating computes it."""
        sizing = heatpump.simulate(t_in_primary=-7.0 if heatpump.group_id == 1 else 0.0, t_in_secondary=47.0, t_amb=-7.0, mode=1, p_th_min=0)
        design_load_in_watt = float(sizing["P_th"]) / StandardizedSeasonalCop.DESIGN_SIZING_PART_LOAD
        flow = StandardizedSeasonalCop.flow_temperature(application, 12.0)
        at_a12 = heatpump.simulate(
            t_in_primary=12.0 if heatpump.group_id == 1 else 0.0,
            t_in_secondary=flow - StandardizedSeasonalCop.SECONDARY_TEMPERATURE_RISE,
            t_amb=12.0,
            mode=1,
            p_th_min=0,
        )
        demand_in_watt = design_load_in_watt * StandardizedSeasonalCop.part_load(12.0)
        minimum_output_in_watt = (
            float(part_load.minimum_thermal_output_power_in_watt)
            if part_load.compressor_control is CompressorControl.INVERTER
            and part_load.minimum_thermal_output_power_in_watt is not None
            else float(at_a12["P_th"])
        )
        return demand_in_watt / minimum_output_in_watt

    @classmethod
    def errors_in_percent(cls, group_id: int, application: ScopApplication, outlet: float, certified: float, control: CompressorControl) -> Tuple[float, float]:
        """Return the model's error against the certified COP before and after the cycling term, in percent."""
        heatpump = generic(group_id)
        w35, w55 = cls.STATED_SCOPS[group_id]
        without_cycling = PartLoadRating(CompressorControl.INVERTER, 2500.0)
        with_cycling = PartLoadRating(control, 2500.0 if control is CompressorControl.INVERTER else None)
        source = 12.0 if group_id == 1 else 0.0
        law_cop = CarnotEfficiencyCop.cop(HeatSourceType.AIR if group_id == 1 else HeatSourceType.BRINE, source, outlet)
        before = law_cop * ScopCalibration.of(heatpump, w35, w55, part_load=without_cycling).factor(outlet)
        after_full_load_cop = law_cop * ScopCalibration.of(heatpump, w35, w55, part_load=with_cycling).factor(outlet)
        capacity_ratio = cls.capacity_ratio(heatpump, application, with_cycling)
        after = StandardizedSeasonalCop.cycling_cop(
            full_load_cop=after_full_load_cop,
            capacity_ratio=capacity_ratio,
            cycling_degradation_coefficient=with_cycling.cycling_degradation_coefficient,
        )
        print(
            f"A12 group {group_id} {application.value}: before {before:.3f} ({100 * (before / certified - 1):+.1f} %), "
            f"after {after:.3f} ({100 * (after / certified - 1):+.1f} %), certified {certified:.3f}, CR {capacity_ratio:.3f}"
        )
        return 100.0 * (before / certified - 1.0), 100.0 * (after / certified - 1.0)

    @pytest.mark.parametrize(
        ("group_id", "application", "outlet", "certified", "control", "expected_before", "expected_after"), A12_POINTS
    )
    def test_the_brine_error_moves_towards_zero_and_the_air_error_is_not_worse(
        self,
        group_id: int,
        application: ScopApplication,
        outlet: float,
        certified: float,
        control: CompressorControl,
        expected_before: float,
        expected_after: float,
    ) -> None:
        """The on/off brine unit's A12 error falls by about 6.5 points; an inverter's Cdh of 1.0 changes nothing.

        Brine A12/W30 moves from +18.6 % to +11.9 %, A12/W24 from +15.5 % to +9.1 %; air stays at +6.3 % and +0.9 %.
        Catches a Cdh applied to inverters (their air points would worsen), a calibration that still absorbs the
        cycling loss (the brine points would stay at their old error), and any drift of the reported numbers.
        """
        before, after = self.errors_in_percent(group_id, application, outlet, certified, control)
        assert before == pytest.approx(expected_before, abs=self.ERROR_TOLERANCE_IN_PERCENTAGE_POINTS)
        assert after == pytest.approx(expected_after, abs=self.ERROR_TOLERANCE_IN_PERCENTAGE_POINTS)
        if group_id == 1:
            assert after == pytest.approx(before, abs=1e-9)
        else:
            assert 0.0 < after < before

    def test_the_pooled_brine_fit_is_not_refitted(self) -> None:
        """Step (b) leaves the pooled Keymark fit of eta and d alone; only the rating's cycling term moves."""
        assert CarnotEfficiencyCop.CARNOT_EFFICIENCY[HeatSourceType.BRINE] == 0.568
        assert CarnotEfficiencyCop.TEMPERATURE_OFFSET_IN_KELVIN[HeatSourceType.BRINE] == 4.50
        w35, w55 = self.STATED_SCOPS[2]
        heatpump = generic(2)
        without_cycling = ScopCalibration.of(heatpump, w35, w55, part_load=PartLoadRating(CompressorControl.INVERTER, 2500.0))
        with_cycling = ScopCalibration.of(heatpump, w35, w55, part_load=PartLoadRating(CompressorControl.ON_OFF))
        print(
            "pooled brine fit unchanged; W35/W55 factors before "
            f"{without_cycling.factors[ScopApplication.W35]:.4f}/{without_cycling.factors[ScopApplication.W55]:.4f}, "
            f"after {with_cycling.factors[ScopApplication.W35]:.4f}/{with_cycling.factors[ScopApplication.W55]:.4f}"
        )
        assert with_cycling.factors[ScopApplication.W55] > without_cycling.factors[ScopApplication.W55]

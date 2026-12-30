"""Tests of the run time and the starts a part-loaded device publishes in a step.

Covers:
* :class:`hisim.part_load.PartLoadRunTimeEstimator`, with and without minimum run and idle times;
* :class:`hisim.part_load.OperatingTimeAndStartsOutputs`, the KPIs it sums per device;
* :class:`hisim.components.generic_boiler.GenericBoiler` in space heating, hot water, both in one step, on the
  distribution system's flow, throttled, and with a burner its minimum times hold lit or out;
* :class:`hisim.components.solar_thermal_system.SolarThermalSystem`.

``tests/test_part_load_twins.py`` compares whole houses at 60 s and 900 s.
"""

import math
from typing import Callable, Dict, List, Optional, Tuple

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig
from hisim.components.generic_boiler_burner import BurnerTimes
from hisim.components.solar_thermal_system import SolarThermalSystem
from hisim.config import SizingContext
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.loadtypes import HeatingMode
from hisim.part_load import OperatingTimeAndStartsOutputs, PartLoadRunTimeEstimator
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig, CollectorRig, Rig
from tests.test_generic_boiler import BoilerStep

pytestmark = pytest.mark.base


class TestPartLoadRunTimeEstimator:
    """The estimator alone."""

    @pytest.mark.parametrize(
        ("seconds_per_timestep", "minimum_times_in_seconds", "run_time_fraction", "was_running", "run_time_in_seconds", "starts"),
        [
            pytest.param(900.0, (0.0, 0.0), 0.0, True, 0.0, 0.0, id="rests"),
            pytest.param(900.0, (0.0, 0.0), 1.0, False, 900.0, 1.0, id="runs-through-after-a-rest"),
            pytest.param(900.0, (0.0, 0.0), 1.0, True, 900.0, 0.0, id="runs-on"),
            pytest.param(900.0, (0.0, 0.0), 1.0 - 1e-12, True, 900.0, 0.0, id="a-rounding-below-the-whole-step-runs-on"),
            pytest.param(900.0, (0.0, 0.0), 0.4, True, 360.0, 1.0, id="cycles-without-minimum-times"),
            # max(1800 / 0.5, 900 / 0.5) = 3600 s per cycle
            pytest.param(900.0, (1800.0, 900.0), 0.5, True, 450.0, 0.25, id="the-run-sets-the-cycle"),
            # max(1800 / 0.8, 900 / 0.2) = 4500 s per cycle
            pytest.param(900.0, (1800.0, 900.0), 0.8, True, 720.0, 0.2, id="the-rest-sets-the-cycle"),
            pytest.param(900.0, (600.0, 0.0), 0.25, True, 225.0, 0.375, id="only-a-minimum-run"),
            pytest.param(900.0, (0.0, 600.0), 0.75, True, 675.0, 0.375, id="only-a-minimum-rest"),
            # the times count in seconds although the step is longer than both
            pytest.param(3600.0, (1800.0, 900.0), 0.8, True, 2880.0, 0.8, id="a-step-longer-than-the-minimum-times"),
            pytest.param(60.0, (0.0, 0.0), 0.5, False, 30.0, 1.0, id="a-fine-step-run-in-part-after-a-rest"),
            pytest.param(60.0, (0.0, 0.0), 0.5, True, 30.0, 0.0, id="a-fine-step-run-in-part-after-a-run"),
        ],
    )
    def test_run_time_and_starts_of_a_step(
        self,
        seconds_per_timestep: float,
        minimum_times_in_seconds: Tuple[float, float],
        run_time_fraction: float,
        was_running: bool,
        run_time_in_seconds: float,
        starts: float,
    ) -> None:
        """A step counts its share as run time, and off-to-on changes or cycles as starts."""
        estimator = PartLoadRunTimeEstimator(
            seconds_per_timestep=seconds_per_timestep,
            runs_part_load=seconds_per_timestep > 600.0,
            minimum_running_time_in_seconds=minimum_times_in_seconds[0],
            minimum_idle_time_in_seconds=minimum_times_in_seconds[1],
        )
        step = estimator.step(run_time_fraction=run_time_fraction, was_running=was_running)
        assert step.run_time_in_seconds == pytest.approx(run_time_in_seconds)
        assert step.starts_in_step == pytest.approx(starts)

    @pytest.mark.parametrize("name", ["seconds_per_timestep", "minimum_running_time_in_seconds", "minimum_idle_time_in_seconds"])
    @pytest.mark.parametrize("seconds", [-1.0, math.nan, math.inf])
    def test_a_time_out_of_range_is_refused_when_built(self, name: str, seconds: float) -> None:
        """A negative or non-finite step length or minimum time is refused, and the message names it."""
        times = {"seconds_per_timestep": 900.0, "minimum_running_time_in_seconds": 0.0, "minimum_idle_time_in_seconds": 0.0, name: seconds}
        with pytest.raises(ValueError, match=name):
            PartLoadRunTimeEstimator(runs_part_load=True, **times)

    def test_a_step_without_a_length_is_refused(self) -> None:
        """A step of 0 s has no share a device could run."""
        with pytest.raises(ValueError, match="seconds_per_timestep"):
            PartLoadRunTimeEstimator(
                seconds_per_timestep=0.0, runs_part_load=True, minimum_running_time_in_seconds=0.0, minimum_idle_time_in_seconds=0.0
            )

    @pytest.mark.parametrize("run_time_fraction", [-0.1, 1.1, math.nan])
    def test_a_share_outside_the_step_is_refused(self, run_time_fraction: float) -> None:
        """A share below 0, above 1 or NaN is refused."""
        estimator = PartLoadRunTimeEstimator(
            seconds_per_timestep=900.0, runs_part_load=True, minimum_running_time_in_seconds=0.0, minimum_idle_time_in_seconds=0.0
        )
        with pytest.raises(ValueError, match="fraction from 0 to 1"):
            estimator.step(run_time_fraction=run_time_fraction, was_running=False)


class TestOperatingTimeAndStartsOutputs:
    """The KPIs of the two outputs."""

    @staticmethod
    def collectors() -> Tuple[SolarThermalSystem, SolarThermalSystem]:
        """Return two collectors of different names, whose outputs have the same field names."""
        return CollectorRig.build(900, name="East"), CollectorRig.build(900, name="West")

    def test_each_device_sums_its_own_outputs(self) -> None:
        """Two devices with equal field names in one run get their own hours and starts."""
        east, west = self.collectors()
        all_outputs = [*east.outputs, *west.outputs]
        rows = [[0.0] * len(all_outputs), [0.0] * len(all_outputs)]
        for device, seconds, starts in ((east, (900.0, 900.0), (1.0, 0.25)), (west, (5400.0, 1800.0), (2.0, 1.0))):
            for step in range(2):
                rows[step][all_outputs.index(device.operating_time_and_starts.operating_time_channel)] = seconds[step]
                rows[step][all_outputs.index(device.operating_time_and_starts.starts_channel)] = starts[step]
        results = pd.DataFrame(rows, columns=[output.get_pretty_name() for output in all_outputs])
        for device, expected in ((east, [("Operating hours", 0.5), ("Number of starts", 1)]), (west, [("Operating hours", 2.0), ("Number of starts", 3)])):
            entries = device.operating_time_and_starts.kpi_entries(all_outputs, results, tag=KpiTagEnumClass.SOLAR_THERMAL)
            assert [(entry.name, entry.value) for entry in entries] == expected
            assert {entry.description for entry in entries} == {device.component_name}

    def test_an_output_missing_from_the_run_is_refused(self) -> None:
        """The total of an output the run does not have names that output instead of counting 0."""
        east, west = self.collectors()
        results = pd.DataFrame([[0.0] * len(west.outputs)])
        with pytest.raises(ValueError, match="East # OperatingTimeInSeconds"):
            OperatingTimeAndStartsOutputs.total_of(east.operating_time_and_starts.operating_time_channel, west.outputs, results)


class TestBoilerRunTimeAndStarts:
    """The boiler's burner."""

    #: Commands ``(control signal, operating mode, lift in K, requested space-heating ratio)``.
    ON: Tuple[float, float, float, float] = (1.0, float(HeatingMode.SPACE_HEATING.value), 10.0, 1.0)
    OFF: Tuple[float, float, float, float] = (0.0, float(HeatingMode.OFF.value), 0.0, 0.0)

    @staticmethod
    def run(
        preset: Callable[[str], GenericBoilerConfig],
        seconds_per_timestep: int,
        commands: List[Tuple[float, float, float, float]],
        *,
        is_modulating: bool,
        minimum_firing_time_in_seconds: Optional[float] = None,
        minimum_pause_in_seconds: Optional[float] = None,
        space_heating_return_in_celsius: float = 35.0,
    ) -> Tuple[List[float], List[float], Dict[str, float]]:
        """Step a boiler through ``commands``; return its operating times in s, its starts and its KPIs by name.

        Every step runs two passes from the same start-of-step state.
        """
        config = preset("Boiler").resolve(SizingContext(heating_load_in_watt=12_000.0, number_of_apartments=1))
        config.minimum_firing_time_in_seconds = minimum_firing_time_in_seconds
        config.minimum_pause_in_seconds = minimum_pause_in_seconds
        boiler = GenericBoiler(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)
        stsv, fakes = AllInputsRig.build(boiler)
        rows: List[List[float]] = []
        operating_times_in_seconds: List[float] = []
        starts: List[float] = []
        for timestep, (signal, mode, lift_in_kelvin, space_heating_ratio) in enumerate(commands):
            values = {
                GenericBoiler.ControlSignal: signal,
                GenericBoiler.OperatingMode: mode,
                GenericBoiler.TemperatureDelta: lift_in_kelvin,
                GenericBoiler.WaterInputTemperatureSh: space_heating_return_in_celsius,
                GenericBoiler.WaterInputTemperatureDhw: 45.0,
                GenericBoiler.SupplyTemperatureSetForDHWInCelsius: BoilerStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
                GenericBoiler.RequestedPartLoadRatioDhw: 1.0,
                GenericBoiler.RequestedPartLoadRatioSh: space_heating_ratio,
                GenericBoiler.IsModulating: 1.0 if is_modulating else 0.0,
            }
            for _ in range(2):
                boiler.i_restore_state()
                outputs = AllInputsRig.step(boiler, stsv, fakes, values, timestep=timestep)
            boiler.i_save_state()
            operating_times_in_seconds.append(outputs[GenericBoiler.OperatingTimeInSeconds])
            starts.append(outputs[GenericBoiler.NumberOfStarts])
            rows.append([Rig.output(stsv, output) for output in boiler.outputs])
        results = pd.DataFrame(rows, columns=[output.get_pretty_name() for output in boiler.outputs])
        kpis = {entry.name: float(entry.value) for entry in boiler.get_component_kpi_entries(boiler.outputs, results) if entry.value is not None}
        return operating_times_in_seconds, starts, kpis

    @pytest.mark.parametrize(
        ("preset", "is_modulating", "minimum_times_in_seconds", "seconds_per_timestep", "burning", "starts"),
        [
            (GenericBoilerConfig.preset_condensing_gas, True, (0.0, 0.0), 60, [1, 1, 0, 1, 1], [1, 0, 0, 1, 0]),
            (GenericBoilerConfig.preset_condensing_gas, True, (0.0, 0.0), 900, [1, 1, 0, 1, 1], [1, 0, 0, 1, 0]),
            (GenericBoilerConfig.preset_oil, True, (0.0, 0.0), 900, [1, 1, 0, 1, 1], [1, 0, 0, 1, 0]),
            (GenericBoilerConfig.preset_hydrogen, True, (0.0, 0.0), 900, [1, 1, 0, 1, 1], [1, 0, 0, 1, 0]),
            # held lit through the step that asks for no fire
            (GenericBoilerConfig.preset_pellets, False, (1800.0, 900.0), 60, [1, 1, 1, 1, 1], [1, 0, 0, 0, 0]),
            (GenericBoilerConfig.preset_pellets, False, (1800.0, 900.0), 900, [1, 1, 0, 1, 1], [1, 0, 0, 1, 0]),
            # held out for one step more than asked
            (GenericBoilerConfig.preset_pellets, False, (1800.0, 1800.0), 900, [1, 1, 0, 0, 1], [1, 0, 0, 0, 1]),
            (GenericBoilerConfig.preset_pellets, False, (1800.0, 900.0), 3600, [1, 1, 0, 1, 1], [1, 0, 0, 1, 0]),
        ],
        ids=["gas-60", "gas-900", "oil-900", "hydrogen-900", "pellets-60-held-lit", "pellets-900", "pellets-900-held-out", "pellets-3600"],
    )
    def test_whole_steps_count_the_burning_steps_and_the_changes_from_off_to_on(
        self,
        preset: Callable[[str], GenericBoilerConfig],
        is_modulating: bool,
        minimum_times_in_seconds: Tuple[float, float],
        seconds_per_timestep: int,
        burning: List[int],
        starts: List[int],
    ) -> None:
        """Two steps on, one off, two on: whole burning steps, a start per change, and both KPIs summed from them."""
        operating_times_in_seconds, counted_starts, kpis = self.run(
            preset,
            seconds_per_timestep,
            [self.ON, self.ON, self.OFF, self.ON, self.ON],
            is_modulating=is_modulating,
            minimum_firing_time_in_seconds=minimum_times_in_seconds[0],
            minimum_pause_in_seconds=minimum_times_in_seconds[1],
        )
        assert operating_times_in_seconds == pytest.approx([seconds_per_timestep * step for step in burning])
        assert counted_starts == starts
        assert kpis["Operating hours"] == round(sum(burning) * seconds_per_timestep / 3600.0, 1)
        assert kpis["Number of starts"] == sum(starts)

    def test_both_outputs_are_summed_over_the_run(self) -> None:
        """Daily and monthly summaries add up seconds and starts instead of averaging them."""
        boiler, _, _ = BoilerStep.build()
        assert boiler.operating_time_and_starts.operating_time_channel.aggregation == lt.OutputAggregation.SUM
        assert boiler.operating_time_and_starts.starts_channel.aggregation == lt.OutputAggregation.SUM

    @pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
    def test_a_pellet_burner_counts_its_cycles_from_its_minimum_times(self, seconds_per_timestep: int) -> None:
        """Two hours at half duty are one hour of fire in cycles of an hour: 2 starts, also in steps of an hour."""
        half_duty = (*self.ON[:3], 0.5)
        operating_times_in_seconds, starts, kpis = self.run(
            GenericBoilerConfig.preset_pellets, seconds_per_timestep, [half_duty] * (7200 // seconds_per_timestep), is_modulating=False
        )
        assert sum(operating_times_in_seconds) == pytest.approx(3600.0)
        assert sum(starts) == pytest.approx(2.0)
        assert (kpis["Operating hours"], kpis["Number of starts"]) == (1.0, 2)

    @pytest.mark.parametrize(
        ("minimum_firing_time_in_seconds", "minimum_pause_in_seconds", "ratio", "operating_time_in_seconds", "starts"),
        [
            # the burner modulates down to a fifth: a ratio of 0.1 burns at that power for half the step
            pytest.param(0.0, 0.0, 0.1, 450.0, 1.0, id="none"),
            # 120 s and 600 s: the shortest cycle at half the step lasts 1200 s
            pytest.param(None, None, 0.1, 450.0, 0.75, id="the-gas-burner-s-own"),
            pytest.param(1800.0, 900.0, 0.1, 450.0, 0.25, id="both"),
            pytest.param(1800.0, 0.0, 0.16, 720.0, 0.4, id="firing-time-at-a-share-of-0.8"),
            pytest.param(1800.0, 900.0, 0.16, 720.0, 0.2, id="pause-at-a-share-of-0.8"),
        ],
    )
    def test_the_minimum_times_of_the_configuration_set_the_starts_of_a_cycling_step(
        self,
        minimum_firing_time_in_seconds: Optional[float],
        minimum_pause_in_seconds: Optional[float],
        ratio: float,
        operating_time_in_seconds: float,
        starts: float,
    ) -> None:
        """The stated times, or without them the fuel's own, reach the estimate; none changes the operating time."""
        operating_times_in_seconds, counted_starts, _ = self.run(
            GenericBoilerConfig.preset_condensing_gas,
            900,
            [(*self.ON[:3], ratio)],
            is_modulating=True,
            minimum_firing_time_in_seconds=minimum_firing_time_in_seconds,
            minimum_pause_in_seconds=minimum_pause_in_seconds,
        )
        assert operating_times_in_seconds == pytest.approx([operating_time_in_seconds])
        assert counted_starts == pytest.approx([starts])

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_a_throttled_burner_burns_the_same_share_of_a_fine_and_a_coarse_step(self, seconds_per_timestep: int) -> None:
        """A 30 K lift on a 70 °C return stops at 80 °C, so the burner carries a third of its heat in a third of the step."""
        throttled = (*self.ON[:2], 30.0, 1.0)
        operating_times_in_seconds, _, _ = self.run(
            GenericBoilerConfig.preset_condensing_gas,
            seconds_per_timestep,
            [throttled],
            is_modulating=True,
            space_heating_return_in_celsius=70.0,
        )
        assert operating_times_in_seconds == pytest.approx([seconds_per_timestep / 3.0])

    @pytest.mark.parametrize(
        ("inputs", "share_of_the_step"),
        [
            pytest.param({"requested_hot_water_ratio": 0.6, "is_modulating": 0.0}, 0.6, id="on-off"),
            pytest.param(
                {"requested_hot_water_ratio": 0.5, "requested_space_heating_ratio": 0.25, "remainder_signal": 1.0, "remainder_lift": 10.0, "is_modulating": 0.0},
                0.75,
                id="on-off-with-a-remainder",
            ),
            # 0.05 of 20 kW at the 2 kW minimum
            pytest.param({"requested_hot_water_ratio": 0.05, "requested_space_heating_ratio": 0.0}, 0.5, id="modulating"),
            # a remainder of 0.25 of 20 kW fills the other half at 10 kW
            pytest.param(
                {"requested_hot_water_ratio": 0.05, "requested_space_heating_ratio": 0.25, "remainder_signal": 1.0, "remainder_lift": 10.0},
                1.0,
                id="modulating-with-a-remainder-that-fills-the-step",
            ),
            # and one of 0.02 runs a fifth of the step at 2 kW
            pytest.param(
                {"requested_hot_water_ratio": 0.05, "requested_space_heating_ratio": 0.02, "remainder_signal": 1.0, "remainder_lift": 10.0},
                0.7,
                id="modulating-with-a-remainder-below-the-minimal-power",
            ),
        ],
    )
    def test_a_hot_water_step_counts_the_run_time_of_both_circuits(self, inputs: Dict[str, float], share_of_the_step: float) -> None:
        """The hot-water charge and the space-heating charge in the rest of the step add up."""
        boiler, output = BoilerStep.run(
            control_signal=1.0,
            operating_mode=HeatingMode.DOMESTIC_HOT_WATER.value,
            lift=20.0,
            hot_water_return=45.0,
            space_heating_return=35.0,
            **inputs,
        )
        assert output(boiler.operating_time_and_starts.operating_time_channel) == pytest.approx(900.0 * share_of_the_step)

    @pytest.mark.parametrize(
        ("space_heating_set_in_celsius", "is_modulating", "ratio", "expected_seconds"),
        [
            # 0.27 kg/s by 1 K are 1128.6 W of heat: 1172 W of fuel at 0.963, at the 2 kW minimum
            pytest.param(36.0, 1.0, 1.0, 900.0 * 1128.6 / 0.963 / 2000.0, id="modulating-below-the-minimal-power"),
            # the on/off burner burns at 20 kW, where the efficiency is 0.952
            pytest.param(36.0, 0.0, 1.0, 900.0 * 1128.6 / 0.952 / 20000.0, id="on-off"),
            pytest.param(45.0, 1.0, 1.0, 900.0, id="modulating-within-the-power-band"),
            # a ratio runs its share of the step at the power of the whole step
            pytest.param(45.0, 1.0, 0.25, 225.0, id="modulating-for-a-quarter-of-the-step"),
        ],
    )
    def test_a_burner_on_the_distribution_flow_counts_the_time_its_heat_needs(
        self, space_heating_set_in_celsius: float, is_modulating: float, ratio: float, expected_seconds: float
    ) -> None:
        """Without a buffer the flow and the set temperature, not the control signal, decide how long the burner burns."""
        boiler, output = BoilerStep.run(
            space_heating_flow_in_kg_per_second=0.27,
            control_signal=1.0,
            operating_mode=HeatingMode.SPACE_HEATING.value,
            space_heating_return=35.0,
            space_heating_set=space_heating_set_in_celsius,
            requested_space_heating_ratio=ratio,
            is_modulating=is_modulating,
        )
        assert output(boiler.operating_time_and_starts.operating_time_channel) == pytest.approx(expected_seconds, rel=1e-9)

    @pytest.mark.parametrize("field_name", ["minimum_firing_time_in_seconds", "minimum_pause_in_seconds"])
    @pytest.mark.parametrize("seconds", [-10.0, math.nan, math.inf, True])
    def test_a_minimum_time_out_of_range_is_refused(self, field_name: str, seconds: float) -> None:
        """The configuration refuses a negative or non-finite time and a truth value, and names the field."""
        config = GenericBoilerConfig.preset_condensing_gas("Boiler")
        setattr(config, field_name, seconds)
        with pytest.raises(ValueError, match=field_name):
            config.__post_init__()

    def test_a_minimum_time_changed_after_the_configuration_was_built_is_refused_by_the_boiler(self) -> None:
        """The burner checks its times again, so a boiler never runs with a negative one."""
        with pytest.raises(ValueError, match="minimum_pause_in_seconds"):
            self.run(GenericBoilerConfig.preset_pellets, 900, [self.ON], is_modulating=False, minimum_pause_in_seconds=-1.0)

    def test_one_stated_minimum_time_leaves_the_other_at_the_fuel_s_default(self) -> None:
        """A pellet burner with a stated pause keeps its 30 minutes of fire, and one with a stated fire its 15 minutes of rest."""
        assert BurnerTimes.resolved(energy_carrier=lt.LoadTypes.PELLETS, minimum_pause_in_seconds=60.0) == BurnerTimes(
            minimum_firing_time_in_seconds=1800.0, minimum_pause_in_seconds=60.0, pause_holds_back_hot_water=True
        )
        assert BurnerTimes.resolved(energy_carrier=lt.LoadTypes.PELLETS, minimum_firing_time_in_seconds=0.0) == BurnerTimes(
            minimum_firing_time_in_seconds=0.0, minimum_pause_in_seconds=900.0, pause_holds_back_hot_water=True
        )


class TestSolarThermalRunTimeAndStarts:
    """The solar pump."""

    @pytest.mark.parametrize(
        ("seconds_per_timestep", "starts", "operating_hours"),
        [(60, [1.0, 0.0, 0.0, 1.0, 0.0], 0.0), (900, [1.0, 0.0, 0.0, 1.0, 1.0], 0.7)],
    )
    def test_the_pump_counts_changes_in_fine_steps_and_one_start_per_part_run_in_coarse_ones(
        self, seconds_per_timestep: int, starts: List[float], operating_hours: float
    ) -> None:
        """Two whole steps, a rest and two steps of 0.4: 2.8 steps of run time at every step length."""
        collector = CollectorRig.build(seconds_per_timestep)
        assert collector.operating_time_and_starts.operating_time_channel.aggregation == lt.OutputAggregation.SUM
        assert collector.operating_time_and_starts.starts_channel.aggregation == lt.OutputAggregation.SUM
        stsv, fakes = AllInputsRig.build(collector)
        operating_times_in_seconds: List[float] = []
        counted_starts: List[float] = []
        rows: List[List[float]] = []
        for timestep, (control_signal, requested_ratio) in enumerate([(1.0, 1.0), (1.0, 1.0), (0.0, 0.0), (1.0, 0.4), (1.0, 0.4)]):
            values = CollectorRig.sunny_inputs(control_signal=control_signal, requested_ratio=requested_ratio)
            for _ in range(2):
                collector.i_restore_state()
                outputs = AllInputsRig.step(collector, stsv, fakes, values, timestep=timestep)
            collector.i_save_state()
            operating_times_in_seconds.append(outputs[SolarThermalSystem.OperatingTimeInSeconds])
            counted_starts.append(outputs[SolarThermalSystem.NumberOfStarts])
            rows.append([Rig.output(stsv, output) for output in collector.outputs])
        assert operating_times_in_seconds == pytest.approx([seconds_per_timestep * share for share in (1.0, 1.0, 0.0, 0.4, 0.4)])
        assert counted_starts == starts
        results = pd.DataFrame(rows, columns=[output.get_pretty_name() for output in collector.outputs])
        kpis = {entry.name: entry.value for entry in collector.get_component_kpi_entries(collector.outputs, results)}
        assert kpis["Operating hours"] == operating_hours
        assert kpis["Number of starts"] == sum(starts)

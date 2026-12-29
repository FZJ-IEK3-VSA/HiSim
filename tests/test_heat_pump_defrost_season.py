"""The air/water heat pump's defrost over a German test reference year and over two frosty January weeks, at 60 s and 900 s.

The seasonal checks of step (c) of the heat-pump model rework: the coarse-step model agrees with the fine-step model
within 1 % of the yearly electricity and of the seasonal performance factor (decision 14; the SPF counts net heat at
both step lengths, owner decision D3 of 2026-12-14). The year also holds the defrost to the targets the owner restated
on 2026-12-18: the space-heating electricity rises 5 to 8 % over the defrost-free model, and the defrost draws about
6 % of the heat delivered in the frost hours. The full year runs a 60 s, a 900 s and a defrost-free 900 s year, about
10 minutes, so it is in the nightly tier (``assemblies-nightly.yml``); two frosty
January weeks keep the same comparison in every pull request's CI. Every run's own after-run rule checks the energy
balance, so a defrost draw the buffer does not see fails the run itself.
"""

from pathlib import Path
from typing import ClassVar, Dict, NamedTuple, Tuple

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost, DefrostAir
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.energy_system.executor import run_energy_system
from tests.time_resolution_tolerances import COARSE_STEP_ENERGY_RELATIVE_TOLERANCE, RELAXED_TOLERANCES


class SeasonRun(NamedTuple):
    """The heat pump's sums over one run, in kWh, and its seasonal performance factor."""

    heat_in_kilowatt_hour: float
    electricity_in_kilowatt_hour: float
    defrost_heat_in_kilowatt_hour: float
    seasonal_performance_factor: float
    #: The compressor's space-heating electricity, in kWh.
    space_heating_electricity_in_kilowatt_hour: float
    #: The net heat of both circuits in the frost hours, the steps whose outdoor air can frost the coil, in kWh.
    frost_hours_heat_in_kilowatt_hour: float
    #: The defrost heat drawn from the water in the frost hours, in kWh.
    frost_hours_defrost_heat_in_kilowatt_hour: float

    @property
    def defrost_share_of_heat_in_percent(self) -> float:
        """Return the defrost heat over the run's net heat, in %."""
        return 100.0 * self.defrost_heat_in_kilowatt_hour / self.heat_in_kilowatt_hour

    @property
    def frost_hours_defrost_share_in_percent(self) -> float:
        """Return the defrost heat of the frost hours over the net heat delivered in them, in %."""
        return 100.0 * self.frost_hours_defrost_heat_in_kilowatt_hour / self.frost_hours_heat_in_kilowatt_hour


class Season:
    """The recorded heat-pump twin on its German TRY over a period, and how its run is read."""

    ENERGY_SYSTEM: ClassVar[Path] = (
        Path(__file__).resolve().parents[1] / "energy_systems/household_heatpump_building_sizer.composed.energy_system.yaml"
    )
    #: All of 2021.
    YEAR: ClassVar[Tuple[str, str]] = ("2021-01-01T00:00:00", "2022-01-01T00:00:00")
    #: The first two weeks of 2021 on the Aachen TRY: daily means from -4.0 to 9.4 °C at 42 to 90 % relative humidity,
    #: so frosty and frost-free hours alternate (the 1st to the 5th and the 14th frost all day, the 6th to the 10th in
    #: their colder hours, the 11th to the 13th hardly or not at all).
    FROSTY_WEEKS: ClassVar[Tuple[str, str]] = ("2021-01-01T00:00:00", "2021-01-15T00:00:00")

    @staticmethod
    def column(frame: pd.DataFrame, field_name: str) -> pd.Series:
        """Return one heat pump output's column."""
        return frame[next(col for col in frame.columns if col.startswith(f"heating-HeatPump - {field_name} ["))]

    @classmethod
    def energy_in_kilowatt_hour(cls, frame: pd.DataFrame, field_name: str, seconds_per_timestep: int) -> float:
        """Return one heat pump output's energy over the run, in kWh."""
        return float(cls.column(frame, field_name).sum()) * seconds_per_timestep / 3.6e6

    @staticmethod
    def frost_hours(frame: pd.DataFrame) -> np.ndarray:
        """Return which steps are frost hours: the outdoor air the defrost reads has a humidity ratio above saturation at the coil.

        The air is the weather's instantaneous temperature, relative humidity and station pressure, the inputs of the
        heat pump's defrost, judged by its own law (:meth:`AirSourceDefrost.frost_conditions`): below 5 °C and below
        the coil's dew point. The window does not depend on whether the machine runs.
        """
        def weather(name: str) -> np.ndarray:
            """Return one weather output's column."""
            column: np.ndarray = frame[next(col for col in frame.columns if col.startswith(f"Weather - {name} ["))].to_numpy(dtype=float)
            return column

        memo: Dict[Tuple[float, float, float], bool] = {}
        window = np.zeros(len(frame), dtype=bool)
        for index, air in enumerate(zip(weather("TemperatureOutside"), weather("RelativeHumidity"), weather("Pressure"), strict=True)):
            if air not in memo:
                memo[air] = AirSourceDefrost.frost_conditions(DefrostAir(*air)).humidity_ratio_difference_in_kg_per_kg > 0.0
            window[index] = memo[air]
        return window

    @classmethod
    def run(cls, period: Tuple[str, str], seconds_per_timestep: int, directory: Path) -> SeasonRun:
        """Simulate the twin over a period and return the heat pump's net heat, electricity, defrost heat and SPF."""
        directory.mkdir()
        parameters = directory / "season.simulation.yaml"
        start, end = period
        parameters.write_text(
            yaml.safe_dump(
                {
                    "start_date": start,
                    "end_date": end,
                    "seconds_per_timestep": seconds_per_timestep,
                    "country": "DE",
                    "logging_level": 2,
                    "post_processing_options": ["COMPUTE_KPIS"],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        built = run_energy_system(cls.ENERGY_SYSTEM, parameters, result_directory=str(directory / "results"))
        frame = built.simulator.results_data_frame
        heat = cls.energy_in_kilowatt_hour(frame, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH, seconds_per_timestep)
        heat += cls.energy_in_kilowatt_hour(frame, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW, seconds_per_timestep)
        # The SPF as the component's KPI computes it: the space-heating heat net of the defrost draw over the
        # space-heating electricity and the backup rod's electricity in space-heating steps.
        mode = cls.column(frame, MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState).to_numpy(dtype=float)
        space_heating_heat, _ = MoreAdvancedHeatPumpHPLib.space_heating_and_cooling_energies_in_kilowatt_hour(
            space_heating_thermal_power_in_watt=cls.column(frame, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH).to_numpy(dtype=float),
            on_off_state=mode,
            cooling_power_drawn_in_watt=cls.column(frame, MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling).to_numpy(dtype=float),
            seconds_per_timestep=seconds_per_timestep,
        )
        space_heating_electricity = cls.energy_in_kilowatt_hour(frame, MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH, seconds_per_timestep)
        rod_in_space_heating = float(
            cls.column(frame, MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod).to_numpy(dtype=float)[mode == 1.0].sum()
        ) * seconds_per_timestep / 3.6e6
        spf = space_heating_heat / (space_heating_electricity + rod_in_space_heating)
        frost = cls.frost_hours(frame)
        net_heat_in_watt = cls.column(frame, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH).to_numpy(dtype=float) + cls.column(
            frame, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW
        ).to_numpy(dtype=float)
        defrost_in_watt = cls.column(frame, MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt).to_numpy(dtype=float)
        return SeasonRun(
            heat_in_kilowatt_hour=heat,
            electricity_in_kilowatt_hour=cls.energy_in_kilowatt_hour(
                frame, MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal, seconds_per_timestep
            ),
            defrost_heat_in_kilowatt_hour=cls.energy_in_kilowatt_hour(
                frame, MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt, seconds_per_timestep
            ),
            seasonal_performance_factor=spf,
            space_heating_electricity_in_kilowatt_hour=space_heating_electricity,
            frost_hours_heat_in_kilowatt_hour=float(net_heat_in_watt[frost].sum()) * seconds_per_timestep / 3.6e6,
            frost_hours_defrost_heat_in_kilowatt_hour=float(defrost_in_watt[frost].sum()) * seconds_per_timestep / 3.6e6,
        )

    @classmethod
    def both(cls, period: Tuple[str, str], tmp_path: Path) -> Dict[int, SeasonRun]:
        """Run a period at 60 s and at 900 s, one after the other."""
        return {seconds: cls.run(period, seconds, tmp_path / str(seconds)) for seconds in (60, 900)}


@pytest.mark.nightly
def test_a_full_year_of_the_try_meets_the_defrost_and_step_length_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The step lengths agree within 1 %; the defrost raises the space-heating electricity 5 to 8 % and draws about 6 % in the frost hours.

    Decision 14 holds the yearly electricity to the 1 % step-length rule of ``system_docs/modelling_guide.md``; D3
    holds the SPF, which counts net heat at both step lengths, to the same rule.

    The defrost targets are the owner's of 2026-12-18 (spec §3.3), which replaced "4 to 7 % of the seasonal heat":

    - The space-heating electricity of the 900 s year over a defrost-free 900 s year (the same run with the frost and
      defrost laws switched off) rises 5 to 8 %, the prototype's "+5 to +8 % seasonal electricity" on German TRYs.
      Measured 2026-12-19: 3027.6 against 2844.2 kWh, +6.4 %; the defrost-free baseline also moved, from 2837.1 kWh,
      because this change rewired the COP and capacity to the hourly outdoor temperature.
    - The defrost heat of the frost hours over the net heat delivered in them is about the A2 calibration's 6.3 %
      (6.28 % at 60 s, 6.38 % at 900 s at full load); 5 to 7.5 % leaves room for the frost hours' spread of humidity
      and load around A2. Measured: 6.15 % at 60 s and 6.31 % at 900 s, in the steps whose outdoor air can
      frost the coil (1,888 h, 43 % of the year's heat).
    - The defrost share of the whole year's net heat is informative; it depends on the climate and on how hard the
      machine works in the frost hours (2.7 % here, 1.4 % in Dublin, 5.0 % if ice grew at the rated evaporator heat).
      It is held only to 1 to 10 %, which fails a defrost that is switched off or runs away. Measured 2.66 and 2.73 %.

    Measured 2026-12-19 at 60 s and 900 s: 4193.3 and 4205.8 kWh (+0.30 %), SPF 3.945 and 3.940 (-0.13 %), defrost heat
    406.0 and 416.0 kWh.
    """
    runs = Season.both(Season.YEAR, tmp_path)
    with monkeypatch.context() as defrost_free:
        defrost_free.setattr(
            MoreAdvancedHeatPumpHPLib, "defrost_at_step_start", lambda heat_pump, conditions: (None, heat_pump.state.defrost, 1.0)
        )
        dry = Season.run(Season.YEAR, 900, tmp_path / "defrost_free")
    assert dry.defrost_heat_in_kilowatt_hour == 0.0
    for run in runs.values():
        assert 1.0 <= run.defrost_share_of_heat_in_percent <= 10.0
        assert 5.0 <= run.frost_hours_defrost_share_in_percent <= 7.5
    assert 1.05 <= runs[900].space_heating_electricity_in_kilowatt_hour / dry.space_heating_electricity_in_kilowatt_hour <= 1.08
    assert runs[900].electricity_in_kilowatt_hour == pytest.approx(
        runs[60].electricity_in_kilowatt_hour, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
    )
    assert runs[900].seasonal_performance_factor == pytest.approx(
        runs[60].seasonal_performance_factor, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
    )


@pytest.mark.extendedbase
def test_two_frosty_weeks_meet_the_step_length_rule(tmp_path: Path) -> None:
    """The CI equivalent of the full year: two January weeks at 60 s and 900 s, about a minute.

    Frost and no frost alternate (:attr:`Season.FROSTY_WEEKS`). The electricity and the SPF are held to the same 1 %
    step-length rule as the year: measured 2026-12-19 at 308.87 and 309.28 kWh (+0.14 %) and SPF 3.729 and 3.729
    (+0.01 %), against the year's +0.30 % and -0.13 %. The defrost heat, a small difference of two models (the
    ice-mass events against the time fraction) over a short period, is held to 3 %: 40.24 and 40.60 kWh (+0.91 %; the
    year +2.47 %), with room for the end-of-period state (an event the 60 s run has started and not finished).
    """
    runs = Season.both(Season.FROSTY_WEEKS, tmp_path)
    assert runs[60].defrost_heat_in_kilowatt_hour > 0.0
    assert runs[900].defrost_heat_in_kilowatt_hour == pytest.approx(
        runs[60].defrost_heat_in_kilowatt_hour,
        rel=RELAXED_TOLERANCES["defrost_heat_two_frosty_weeks_900s"].tolerance,
    )
    assert runs[900].electricity_in_kilowatt_hour == pytest.approx(
        runs[60].electricity_in_kilowatt_hour, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
    )
    assert runs[900].seasonal_performance_factor == pytest.approx(
        runs[60].seasonal_performance_factor, rel=COARSE_STEP_ENERGY_RELATIVE_TOLERANCE
    )

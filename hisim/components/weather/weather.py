""" Handles all the weather data processing.

Part of the ``hisim.components.weather`` package (see the package ``__init__`` for the layout): this
module holds the component. Its configuration is in :mod:`hisim.components.weather.config`, and the
processing itself in :mod:`hisim.components.weather.calculation` -- a static producer whose cache key
carries a fingerprint of its own source, so a change to the way the series is computed can no longer be
served from a cache written before it (the #628 cache finding, and ``roadmap/cache_service_spec.md`` §3).
The preparation phase runs it before sizing (:mod:`hisim.components.weather.preparation`), and the component
looks the finished series up. What is left here is the component around that series -- its outputs, the location entry, the 24 h
temperature forecast and the series over the run's window the PV system and the Building read.
"""

from typing import Any, ClassVar, FrozenSet, List, Optional

import numpy as np
import pandas as pd

from hisim import loadtypes as lt
from hisim import log, utils
from hisim.components.weather.calculation import WeatherSourceFiles, get_coordinates
from hisim.components.weather.config import WeatherConfig
from hisim.components.weather.preparation import WeatherYearNotImplementedError, WeatherYearSeries
from hisim.config import DisplayConfig
from hisim.component import (
    DataSourceComponent,
    ComponentOutput,
    SingleTimeStepValues,
    OpexCostDataClass,
    CapexCostDataClass,
)
from hisim.preparation.step import PreparedKind
from hisim.simulationparameters import SimulationParameters
from hisim.economics.facts import CostRelevance
from hisim.window_offset import WindowOffset

__authors__ = "Vitor Hugo Bellotto Zago, Noah Pflugradt"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Noah Pflugradt"

""" The functions cited in this module are at some degree based on the tsib project:

[tsib-kotzur]: Kotzur, Leander, Detlef Stolten, and Hermann-Josef Wagner. Future grid load of the residential building sector.
No. RWTH-2018-231872. Lehrstuhl für Brennstoffzellen (FZ Jülich), 2019.
ID: http://hdl.handle.net/2128/21115
    http://nbn-resolving.org/resolver?verb=redirect&identifier=urn:nbn:de:0001-2019020614

The implementation of the tsib project can be found under the following repository:
https://github.com/FZJ-IEK3-VSA/tsib
"""


class Weather(DataSourceComponent):
    """Provide thermal and solar conditions of local weather."""

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Why this component declares no energy port; the balance lists it as exempt and never draws it
    #: (:attr:`hisim.component.Component.ENERGY_PORTS_EXEMPT_BECAUSE`).
    ENERGY_PORTS_EXEMPT_BECAUSE = (
        "it publishes the weather, no energy: the sun and the ambient heat enter the balance as the boundary "
        "nodes of the ports that take them"
    )

    # The weather is not a device: there is nothing to buy, nothing to run and no indicator of its own
    # to report. See Component.MODELS_NO_DEVICE, which answers the cost and KPI hooks for it.
    MODELS_NO_DEVICE: ClassVar[bool] = True

    # Inputs
    # None

    # Outputs
    TemperatureOutside: str = "TemperatureOutside"
    DirectNormalIrradiance: str = "DirectNormalIrradiance"
    DiffuseHorizontalIrradiance: str = "DiffuseHorizontalIrradiance"
    DirectNormalIrradianceExtra: str = "DirectNormalIrradianceExtra"
    GlobalHorizontalIrradiance: str = "GlobalHorizontalIrradiance"
    Altitude: str = "Altitude"
    Azimuth: str = "Azimuth"
    ApparentZenith: str = "ApparentZenith"
    WindSpeed: str = "WindSpeed"
    Pressure: str = "Pressure"
    RelativeHumidity: str = "RelativeHumidity"
    Weather_Temperature_Forecast_24h: str = "Weather_Temperature_Forecast_24h"
    DailyAverageOutsideTemperatures: str = "DailyAverageOutsideTemperatures"
    PreviousThreeDaysAverageOutsideTemperature: str = "PreviousThreeDaysAverageOutsideTemperature"

    #: The key this component publishes the identity of its produced series under, in the
    #: per-simulation repository. The value is the digest of the series' cache key, which is what
    #: ``roadmap/cache_service_spec.md`` §3.1 calls the artifact key: a downstream producer that
    #: computes from the weather -- the PV series is the first -- takes this string as key material and
    #: the series themselves as payload, so that the two keys chain Merkle-style and any change to the
    #: weather, its code included, moves every key downstream of it.
    SERIES_ARTIFACT_KEY: str = "weather_series_artifact_key"

    #: The key this component publishes the year of the weather it delivers under: the run's
    #: ``weather_year`` when set, otherwise the single year the data file declares, otherwise ``None``
    #: (a test reference year, or a file declaring several years). The economics echo it
    #: (``roadmap/weather_year.md``, decision 6).
    WEATHER_YEAR_EFFECTIVE_KEY: str = "weather_year_effective"

    # Keys under which this component publishes its series over the run's window -- the simulated
    # period, one value per timestep -- into the per-simulation repository
    # (``self.simulation_repository``). They live here, on the writer, so that the readers -- the PV
    # system and the solar gains of the Building -- import the name instead of repeating a string
    # literal that could drift away from the writer's. Each series starts at the run's start, also for
    # a run that does not start on 1 January; see run_window_of.
    RUN_WINDOW_TEMPERATURE_OUTSIDE: str = "weather_run_window_temperature_outside_in_celsius"
    RUN_WINDOW_DIFFUSE_HORIZONTAL_IRRADIANCE: str = (
        "weather_run_window_diffuse_horizontal_irradiance_in_watt_per_square_meter"
    )
    RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE: str = "weather_run_window_direct_normal_irradiance_in_watt_per_square_meter"
    RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE_EXTRA: str = (
        "weather_run_window_direct_normal_irradiance_extra_in_watt_per_square_meter"
    )
    RUN_WINDOW_GLOBAL_HORIZONTAL_IRRADIANCE: str = (
        "weather_run_window_global_horizontal_irradiance_in_watt_per_square_meter"
    )
    RUN_WINDOW_AZIMUTH: str = "weather_run_window_azimuth_in_degrees"
    RUN_WINDOW_APPARENT_ZENITH: str = "weather_run_window_apparent_zenith_in_degrees"
    RUN_WINDOW_WIND_SPEED: str = "weather_run_window_wind_speed_in_meter_per_second"
    # The pressure list is in hectopascal; the per-timestep output converts it to pascal.

    @utils.measure_execution_time
    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: WeatherConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Initialize the Weather component and register its outputs.

        Args:
            my_simulation_parameters: Simulation parameters controlling time
                stepping and duration.
            config: Weather configuration specifying location, data source, and
                file path.
            my_display_config: Optional display configuration; defaults to a
                new DisplayConfig if None.
        """
        if my_simulation_parameters is None:
            raise ValueError("my_simulation_parameters was None")
        WeatherYearNotImplementedError.refuse(my_simulation_parameters)
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.last_timestep_with_update = -1
        self.weather_config = config
        self.parameter_string = my_simulation_parameters.get_unique_key()

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.air_temperature_output: ComponentOutput = self.add_output(
            self.component_name,
            self.TemperatureOutside,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.TemperatureOutside} will follow.",
        )

        self.dni_output: ComponentOutput = self.add_output(
            self.component_name,
            self.DirectNormalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            output_description=f"here a description for {self.DirectNormalIrradiance} will follow.",
        )

        self.dni_extra_output: ComponentOutput = self.add_output(
            self.component_name,
            self.DirectNormalIrradianceExtra,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            output_description=f"here a description for {self.DirectNormalIrradianceExtra} will follow.",
        )

        self.dhi_output: ComponentOutput = self.add_output(
            self.component_name,
            self.DiffuseHorizontalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            output_description=f"here a description for {self.DiffuseHorizontalIrradiance} will follow.",
        )

        self.ghi_output: ComponentOutput = self.add_output(
            self.component_name,
            self.GlobalHorizontalIrradiance,
            lt.LoadTypes.IRRADIANCE,
            lt.Units.WATT_PER_SQUARE_METER,
            output_description=f"here a description for {self.GlobalHorizontalIrradiance} will follow.",
        )

        self.altitude_output: ComponentOutput = self.add_output(
            self.component_name,
            self.Altitude,
            lt.LoadTypes.ANY,
            lt.Units.DEGREES,
            output_description=f"here a description for {self.Altitude} will follow.",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.azimuth_output: ComponentOutput = self.add_output(
            self.component_name,
            self.Azimuth,
            lt.LoadTypes.ANY,
            lt.Units.DEGREES,
            output_description=f"here a description for {self.Azimuth} will follow.",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.apparent_zenith_output: ComponentOutput = self.add_output(
            self.component_name,
            self.ApparentZenith,
            lt.LoadTypes.ANY,
            lt.Units.DEGREES,
            output_description=f"here a description for {self.ApparentZenith} will follow.",
            aggregation=lt.OutputAggregation.NONE,
        )

        self.wind_speed_output: ComponentOutput = self.add_output(
            self.component_name,
            self.WindSpeed,
            lt.LoadTypes.SPEED,
            lt.Units.METER_PER_SECOND,
            output_description=f"here a description for {self.WindSpeed} will follow.",
        )

        self.pressure_output: ComponentOutput = self.add_output(
            self.component_name,
            self.Pressure,
            lt.LoadTypes.PRESSURE,
            lt.Units.PASCAL,
            output_description=f"here a description for {self.Pressure} will follow.",
        )

        self.relative_humidity_output: ComponentOutput = self.add_output(
            self.component_name,
            self.RelativeHumidity,
            lt.LoadTypes.HUMIDITY,
            lt.Units.PERCENT,
            output_description=(
                "The outdoor relative humidity in percent, 0 (dry air) to 100 (saturated air), from the weather "
                "data file of every data source (calculation.RelativeHumidity says where each takes it from)."
            ),
        )

        self.daily_average_outside_temperature_output: ComponentOutput = self.add_output(
            self.component_name,
            self.DailyAverageOutsideTemperatures,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=f"here a description for {self.DailyAverageOutsideTemperatures} will follow.",
        )

        self.previous_three_days_average_outside_temperature_output: ComponentOutput = self.add_output(
            self.component_name,
            self.PreviousThreeDaysAverageOutsideTemperature,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "Mean outdoor temperature of the three finished days before the current calendar day (72 h, past only; "
                "day 0 of the weather year uses its own mean, days 1 and 2 use the earlier days available), in °C."
            ),
        )

        #: The series of the source's whole year, a reference to the calculation's prepared result. Set in
        #: i_prepare_simulation.
        self.year_series: WeatherYearSeries
        #: The row of the series the run's timestep 0 reads; 0 for a run starting on 1 January.
        #: Timestep ``t`` reads row ``window_offset_in_timesteps + t``. Set in i_prepare_simulation.
        self.window_offset_in_timesteps: int = 0

    def write_to_report(self):
        """Write configuration to the report."""
        return self.weather_config.get_string_dict()

    def i_save_state(self) -> None:
        """Saves the current state."""
        pass

    def i_restore_state(self) -> None:
        """Restores the previous state. Not needed for weather."""
        pass

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Double chekc."""
        pass

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Performs the simulation."""
        if self.last_timestep_with_update == timestep:
            return
        if force_convergence:
            return
        # The series keep the source's whole year; the run's timestep reads the row of its window.
        row = self.window_offset_in_timesteps + timestep
        series = self.year_series
        stsv.set_output_value(self.air_temperature_output, series.temperature_outside_in_celsius[row])
        stsv.set_output_value(self.dni_output, series.direct_normal_irradiance_in_watt_per_square_meter[row])
        stsv.set_output_value(self.dni_extra_output, series.direct_normal_irradiance_extra_in_watt_per_square_meter[row])
        stsv.set_output_value(self.dhi_output, series.diffuse_horizontal_irradiance_in_watt_per_square_meter[row])
        stsv.set_output_value(self.ghi_output, series.global_horizontal_irradiance_in_watt_per_square_meter[row])
        stsv.set_output_value(self.altitude_output, series.altitude_in_degrees[row])
        stsv.set_output_value(self.azimuth_output, series.azimuth_in_degrees[row])
        stsv.set_output_value(self.wind_speed_output, series.wind_speed_in_meter_per_second[row])
        stsv.set_output_value(self.apparent_zenith_output, series.apparent_zenith_in_degrees[row])
        stsv.set_output_value(
            self.pressure_output, series.pressure_in_hectopascal[row] * 100
        )  # *100 umrechnung von hPA bzw mbar in PA
        stsv.set_output_value(
            self.daily_average_outside_temperature_output,
            series.daily_average_temperature_outside_in_celsius[row],
        )
        stsv.set_output_value(
            self.previous_three_days_average_outside_temperature_output,
            series.previous_three_days_average_temperature_outside_in_celsius[row],
        )
        stsv.set_output_value(self.relative_humidity_output, series.relative_humidity_in_percent[row])

        # set the temperature forecast: the next 24 h of the source's year, which near the end of the
        # window reaches past it, as it always has, and stops at the end of the year
        if self.weather_config.predictive_control:
            timesteps_24h = 24 * 3600 / self.my_simulation_parameters.seconds_per_timestep
            last_forecast_row = int(row + timesteps_24h)
            last_forecast_row = min(last_forecast_row, len(series.temperature_outside_in_celsius))
            temperatureforecast = series.temperature_outside_in_celsius[row:last_forecast_row]
            self.simulation_repository.set_entry(self.Weather_Temperature_Forecast_24h, temperatureforecast)
        self.last_timestep_with_update = timestep

    def i_prepare_simulation(self) -> None:
        """Looks the weather's series up in the calculation's prepared series and publishes them over the run's window.

        The preparation phase read or computed the series before sizing (``WEATHER_SERIES``,
        :class:`hisim.components.weather.preparation.WeatherSeriesStep`); nothing is computed here. A component whose
        configuration did not pass the phase raises :class:`hisim.preparation.store.SeriesNotPreparedError`.
        """
        log.information("Weather config: " + self.weather_config.to_json())  # type: ignore
        # First, so that a weather the phase left out is refused as such and not by an error of its data file.
        [prepared] = self.prepared_series.prepared_results_for(self.component_name, PreparedKind.WEATHER_SERIES)
        self.year_series = prepared.result
        location_dict = get_coordinates(
            filepath=self.weather_config.source_path,
            source_enum=self.weather_config.data_source,
        )
        self.simulation_repository.set_entry("weather_location", location_dict)
        self.publish_weather_year()

        self.window_offset_in_timesteps = WindowOffset.resolve(
            labels=self.year_series.standard_time_labels,
            window_start=self.my_simulation_parameters.start_date,
            timesteps=self.my_simulation_parameters.timesteps,
            seconds_per_timestep=self.my_simulation_parameters.seconds_per_timestep,
            source=(
                f"The weather series of {self.weather_config.source_path} "
                f"({self.weather_config.data_source.value})"
            ),
        )

        # Publish the weather series over the run's window into this simulation's repository,
        # unconditionally. The PV system needs the whole window rather than the current timestep: it
        # runs one vectorized pvlib pass over it in its own i_prepare_simulation, and the Building
        # computes its solar gains the same way. Both run after this component, because
        # prepare_calculation walks the components in the order the setup added them
        # (hisim/simulator.py, prepare_calculation) -- the Weather therefore has to be added before
        # them, and the PV says so if it is not.
        # What is published are views of the prepared arrays, not copies, until the readers take the
        # series in the preparation phase themselves.
        # It is the per-simulation repository, created by the Simulator and cleared when the run
        # ends, so no array outlives the run that computed it and a second simulation in the same
        # process cannot read this one's weather.
        published_series = {
            self.RUN_WINDOW_TEMPERATURE_OUTSIDE: self.year_series.temperature_outside_in_celsius,
            self.RUN_WINDOW_DIFFUSE_HORIZONTAL_IRRADIANCE: self.year_series.diffuse_horizontal_irradiance_in_watt_per_square_meter,
            self.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE: self.year_series.direct_normal_irradiance_in_watt_per_square_meter,
            self.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE_EXTRA: self.year_series.direct_normal_irradiance_extra_in_watt_per_square_meter,
            self.RUN_WINDOW_GLOBAL_HORIZONTAL_IRRADIANCE: self.year_series.global_horizontal_irradiance_in_watt_per_square_meter,
            self.RUN_WINDOW_AZIMUTH: self.year_series.azimuth_in_degrees,
            self.RUN_WINDOW_APPARENT_ZENITH: self.year_series.apparent_zenith_in_degrees,
            self.RUN_WINDOW_WIND_SPEED: self.year_series.wind_speed_in_meter_per_second,
        }
        for repository_key, series in published_series.items():
            self.simulation_repository.set_entry(repository_key, self.run_window_of(series))

        # Publish which series these are, so that a component computing from them can name them in its
        # own cache key without knowing anything about how they were made (spec §3.1). The digest is
        # enough: it already stands for the producer's code, its libraries and every input.
        self.simulation_repository.set_entry(self.SERIES_ARTIFACT_KEY, prepared.key)

    def run_window_of(self, series: np.ndarray) -> np.ndarray:
        """Return the part of one of this component's series that covers the run's window.

        The window is the simulated period: ``timesteps`` values from the row the run's start was
        found at (:attr:`window_offset_in_timesteps`). Example: a one-week run from 1 July 2021 at
        60 s publishes the 10 080 values from row 260 640 of a Berlin series that covers the year, and
        a one-day run from 1 January publishes its first 1440. The window is a view of the series, not a
        copy, and as read-only as the series.

        :meth:`i_prepare_simulation` has refused a window the series does not cover, so the slice is
        always ``timesteps`` long there; called on a shorter series, it returns what there is, and the
        readers say which series fell short.

        Args:
            series: One of the arrays of :attr:`year_series`.

        Returns:
            The values of the series over the run's window.
        """
        offset = self.window_offset_in_timesteps
        return series[offset: offset + self.my_simulation_parameters.timesteps]

    def publish_weather_year(self) -> None:
        """Publish the year of the weather this run reads, and say when it is not the calendar year.

        The readers lay the file's rows onto the calendar year by position and read no year from it
        (``roadmap/weather_year.md``). The year the file itself declares is published under
        :attr:`WEATHER_YEAR_EFFECTIVE_KEY` when it declares exactly one, and a file whose rows declare
        years the calendar year is not among is said so at INFO: it is how every run so far has
        worked, and not a fault.
        """
        calendar_year = self.my_simulation_parameters.year
        weather_year = self.my_simulation_parameters.weather_year
        try:
            declared = WeatherSourceFiles.data_years(self.weather_config.data_source, self.weather_config.source_path)
        except (ValueError, UnicodeDecodeError) as error:
            # Unset, the year is only reported, never used: a file whose year cannot be read runs as it
            # always has, with its year unknown.
            log.information(f"the weather data file declares no readable year ({error}); its year is unknown")
            declared = None
        self.simulation_repository.set_entry(
            self.WEATHER_YEAR_EFFECTIVE_KEY, self.effective_weather_year(weather_year, declared)
        )
        if weather_year is None and declared is not None and calendar_year not in declared:
            log.information(self.positional_weather_note(declared, calendar_year))

    @staticmethod
    def effective_weather_year(weather_year: Optional[int], declared: Optional[FrozenSet[int]]) -> Optional[int]:
        """The year of the weather a run delivers.

        Args:
            weather_year: the run's ``weather_year``, or ``None``.
            declared: the years the data file declares, or ``None`` for a source with no data year.

        Returns:
            Optional[int]: ``weather_year`` when set; otherwise the file's year when it declares exactly
            one; otherwise ``None``.
        """
        if weather_year is not None:
            return weather_year
        if declared is not None and len(declared) == 1:
            return next(iter(declared))
        return None

    @staticmethod
    def positional_weather_note(declared: FrozenSet[int], calendar_year: int) -> str:
        """The one line that says a file's weather is laid onto another calendar year by position.

        Args:
            declared: the years the data file declares.
            calendar_year: the run's calendar year.

        Returns:
            str: the note.
        """
        years = ", ".join(str(year) for year in sorted(declared))
        return (
            f"weather of {years} laid onto {calendar_year} by position; set weather_year to select a year "
            "(hisim-weather-year-wps1.3)"
        )

    def calc_sun_position2(self, hoy: Any) -> Any:
        """Calculates the sun position."""
        return self.year_series.altitude_in_degrees[hoy], self.year_series.azimuth_in_degrees[hoy]

    def get_cost_opex(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> OpexCostDataClass:
        """Calculate OPEX costs, consisting of electricity costs and revenues."""
        opex_cost_data_class = OpexCostDataClass.get_default_opex_cost_data_class()
        return opex_cost_data_class

    @staticmethod
    def get_cost_capex(config: WeatherConfig, simulation_parameters: SimulationParameters) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Returns investment cost, CO2 emissions and lifetime."""
        capex_cost_data_class = CapexCostDataClass.get_default_capex_cost_data_class()
        return capex_cost_data_class


# The public name of this class is the package, not the submodule. ``get_full_classname`` and the
# energy-system recorder derive a component's class path from ``__module__``, and 33 recorded twins plus
# the generated JSON schema spell the weather ``hisim.components.weather.Weather``. The pin lives here,
# beside the class, rather than in the package ``__init__``: the facade is lazy, so it has not
# necessarily run when someone imports this module directly, and the class must carry its public name
# however it was reached. Its one cost is that ``inspect.getsourcelines(Weather)`` no longer finds the
# class body (the code-overview generator already handles that case); imports, pickling, ``describe``
# and the JSON class resolution are unaffected.
Weather.__module__ = "hisim.components.weather"

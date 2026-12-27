""" Handles all the weather data processing.

Part of the ``hisim.components.weather`` package (see the package ``__init__`` for the layout): this
module holds the component. Its configuration is in :mod:`hisim.components.weather.config`, and the
processing itself in :mod:`hisim.components.weather.calculation` -- a static producer whose cache key
carries a fingerprint of its own source, so a change to the way the series is computed can no longer be
served from a cache written before it (the #628 cache finding, and ``roadmap/cache_service_spec.md`` §3).
The preparation phase runs it before sizing (:mod:`hisim.components.weather.preparation`), and the component
looks the finished series up. What is left here is the component around that series: its outputs. The PV
system and the Building take their part of the series in the preparation phase too, not from this component.
"""

from typing import Any, ClassVar, FrozenSet, Optional

from hisim import loadtypes as lt, log, utils
from hisim.component import ComponentOutput, DataSourceComponent, SingleTimeStepValues
from hisim.components.weather.calculation import WeatherSourceFiles
from hisim.components.weather.config import WeatherConfig
from hisim.components.weather.preparation import WeatherYearSeries
from hisim.config import DisplayConfig
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import StatisticTag
from hisim.preparation.step import PreparedKind
from hisim.simulationparameters import SimulationParameters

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
    # to report. See Component.MODELS_NO_DEVICE, which answers the KPI hook for it.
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
    DailyAverageOutsideTemperatures: str = "DailyAverageOutsideTemperatures"
    PreviousThreeDaysAverageOutsideTemperature: str = "PreviousThreeDaysAverageOutsideTemperature"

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
            statistic=StatisticTag(lt.StatisticRole.OUTDOOR_AIR_TEMPERATURE),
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
        self.last_timestep_with_update = timestep

    def i_prepare_simulation(self) -> None:
        """Looks the weather's series up in the calculation's prepared series and finds the run's window in them.

        The preparation phase read or computed the series before sizing (``WEATHER_SERIES``,
        :class:`hisim.components.weather.preparation.WeatherSeriesStep`); nothing is computed here. A component whose
        configuration did not pass the phase raises :class:`hisim.preparation.store.SeriesNotPreparedError`.
        """
        log.information("Weather config: " + self.weather_config.to_json())  # type: ignore
        # First, so that a weather the phase left out is refused as such and not by an error of its data file.
        self.year_series = self.prepared_series.result_for(self.component_name, PreparedKind.WEATHER_SERIES)
        self.window_offset_in_timesteps = self.year_series.run_window_offset(self.my_simulation_parameters)
        self.note_the_weather_year()

    def declared_weather_years(self) -> Optional[FrozenSet[int]]:
        """Return the calendar years declared by this weather source's data file, or ``None`` if yearless or unreadable.

        Delegates to :meth:`WeatherSourceFiles.data_years`. Sources with no calendar year (such as DWD TRY or EPW)
        and files that cannot be opened or parsed return ``None`` rather than failing, so an unset ``weather_year``
        leaves the effective year unknown.

        Returns:
            Optional[FrozenSet[int]]: The distinct calendar years declared by the file, or ``None``.
        """
        try:
            return WeatherSourceFiles.data_years(self.weather_config.data_source, self.weather_config.source_path)
        except (OSError, ValueError, UnicodeDecodeError):
            return None

    def note_the_weather_year(self) -> None:
        """Log at INFO when the weather file's year differs from the run's calendar year.

        When ``weather_year`` is set, the producer selected that year's rows and remapped them onto the
        calendar year by same date; a mismatch is noted as a date remapping. When ``weather_year`` is
        unset, the readers lay the file's rows onto the calendar year by position and a mismatch between
        the file's declared years and the calendar year is noted at INFO (never a warning).
        """
        calendar_year = self.my_simulation_parameters.year
        weather_year = self.my_simulation_parameters.weather_year
        if weather_year is not None:
            if weather_year != calendar_year:
                log.information(f"weather of {weather_year} remapped onto {calendar_year} by date")
            return
        try:
            declared = WeatherSourceFiles.data_years(self.weather_config.data_source, self.weather_config.source_path)
        except (ValueError, UnicodeDecodeError) as error:
            # Unset, the year is only reported, never used: a file whose year cannot be read runs as it
            # always has, with its year unknown.
            log.information(f"the weather data file declares no readable year ({error}); its year is unknown")
            declared = None
        if declared is not None and calendar_year not in declared:
            log.information(self.positional_weather_note(declared, calendar_year))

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
        return f"weather of {years} laid onto {calendar_year} by position; set weather_year to select a year"

    def calc_sun_position2(self, hoy: Any) -> Any:
        """Calculates the sun position."""
        return self.year_series.altitude_in_degrees[hoy], self.year_series.azimuth_in_degrees[hoy]


# The public name of this class is the package, not the submodule. ``get_full_classname`` derives a
# component's class path from ``__module__``, and the energy-system files and the generated JSON schema
# spell the weather ``hisim.components.weather.Weather``. The pin lives here,
# beside the class, rather than in the package ``__init__``: the facade is lazy, so it has not
# necessarily run when someone imports this module directly, and the class must carry its public name
# however it was reached. Its one cost is that ``inspect.getsourcelines(Weather)`` no longer finds the
# class body (the code-overview generator already handles that case); imports, pickling, ``describe``
# and the JSON class resolution are unaffected.
Weather.__module__ = "hisim.components.weather"

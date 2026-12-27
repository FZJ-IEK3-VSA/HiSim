"""The cooling a translated house needs, from which an air conditioner of unstated size is sized."""

import datetime
from typing import ClassVar

from hisim.components.building.design_cooling_load import CoolingLoadYear, DesignCoolingLoad
from hisim.components.heating_curve import HeatingCurveControllerConfig
from hisim.components.weather import LocationEnum, WeatherConfig
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.step import PreparedKind
from hisim.preparation.store import PreparedSeriesStore
from hisim.renovisor.apply_types import RoomSetPoint
from hisim.renovisor.layers import SimulatedEnvelope
from hisim.renovisor.roles import SystemNames
from hisim.renovisor.simulation import SimulationSetup
from hisim.renovisor.translate_editor import SystemEditor, config_with_constructor_args_of
from hisim.simulationparameters import SimulationParameters
from hisim.write_guard import CalculationDirectories


class HouseCoolingLoad:
    """Reads the building, the weather and the cooling set point out of a translated house and computes its cooling load."""

    #: The weather is read for the whole year whatever days are simulated, so the size of a unit does not depend on them.
    SECONDS_PER_TIMESTEP: ClassVar[int] = DesignCoolingLoad.SECONDS_PER_HOUR

    @classmethod
    def in_watt(cls, editor: SystemEditor, names: SystemNames, number_of_residents: int) -> float:
        """Return the cooling power the house needs on the day with the fourth highest load, in W (:meth:`DesignCoolingLoad.in_watt`).

        The weather and the sun's heat through the windows, the walls and the roof are the series the simulation prepares, at one value per hour. They are
        kept in the cache directories the running calculation was given, for example with ``--cache-dir``.

        Args:
            editor: The translated house, its building, weather and room thermostat written.
            names: The names of its components.
            number_of_residents: How many people live in it.
        """
        site = config_with_constructor_args_of(editor.entry(names.weather))
        weather = WeatherConfig.for_location(
            names.weather, location=LocationEnum[site["location"]],
            heating_reference_temperature_in_celsius=site["heating_reference_temperature_in_celsius"],
        )
        building = config_with_constructor_args_of(editor.entry(names.building))
        envelope = SimulatedEnvelope(building, site["heating_reference_temperature_in_celsius"])
        building_config = envelope.building_config()
        information = envelope.information()
        store = PreparedSeriesStore()
        configurations = [weather, building_config]
        parameters = SimulationParameters(
            datetime.datetime(SimulationSetup.CALENDAR_YEAR, 1, 1),
            datetime.datetime(SimulationSetup.CALENDAR_YEAR + 1, 1, 1),
            cls.SECONDS_PER_TIMESTEP,
            weather_year=SimulationSetup.WEATHER_YEAR,
        )
        running = CalculationDirectories.running()
        parameters.cache_directories = [] if running is None else list(running.cache_directories)
        PreparationPhase.run(configurations, parameters, store)
        series = store.result_for(weather.component_id.key, PreparedKind.WEATHER_SERIES)
        gains = store.result_for(building_config.component_id.key, PreparedKind.BUILDING_SOLAR_GAIN_SERIES)
        limit_in_celsius = HeatingCurveControllerConfig.HEATING_LIMIT_TEMPERATURE_IN_CELSIUS
        year = CoolingLoadYear(
            temperature_outside_in_celsius=series.temperature_outside_in_celsius,
            solar_gains_through_windows_in_watt=gains.solar_gain_through_windows_in_watt,
            solar_gains_through_opaque_elements_in_watt=gains.solar_gain_through_opaque_elements_in_watt,
            is_heating_season=series.previous_three_days_average_temperature_outside_in_celsius <= limit_in_celsius,
        )
        set_point_in_celsius, _is_recorded = RoomSetPoint.COOLING.of_twin(editor, names)
        return DesignCoolingLoad.in_watt(
            information, year, set_point_in_celsius=float(set_point_in_celsius), number_of_residents=number_of_residents
        )

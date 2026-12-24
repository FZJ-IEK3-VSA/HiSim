"""Tests for the PV system's preparation step (hisim/components/generic_pv_system/preparation.py) and what the component does with it."""

import dataclasses
import pathlib
from typing import Any, ClassVar, Dict, List, Mapping, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim import utils
from hisim.caching.keys import CanonicalJson
from hisim.component import SingleTimeStepValues
from hisim.components.generic_pv_system import PVLibModuleAndInverterEnum, PvSeriesColumn, PvSeriesInputs, PVSystem, PVSystemConfig, calculation
from hisim.components.generic_pv_system.preparation import PvPowerRatioSeries, PvSeriesStep
from hisim.components.weather import LocationEnum, Weather, WeatherConfig
from hisim.components.weather.preparation import WeatherSeriesStep
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.plan import PreparationPlan, PreparationPlanError
from hisim.preparation.step import PreparationReadsSizedFieldError, PreparationStep, PreparedKind, PreparedResult, UnsizedConfigView
from hisim.preparation.store import PreparedSeriesStore, SeriesNotPreparedError
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests import functions_for_testing as fft

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Given:
    """The weathers, arrays and runs the tests share."""

    #: Every way the producer models an array: the generic inverter, none, and a named microinverter with either module model.
    MODES: ClassVar[Dict[str, Mapping[str, Any]]] = {
        "generic inverter": {},
        "no inverter": {"integrate_inverter": False},
        "named row, Sandia modules": {
            "module_name": "Hanwha HSL60P6-PA-4-250T [2013]",
            "module_database": PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE,
            "inverter_name": "ABB__MICRO_0_25_I_OUTD_US_208_208V__CEC_2014_",
            "inverter_database": PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE,
        },
        "named row, CEC modules": {
            "inverter_name": "ABB__MICRO_0_25_I_OUTD_US_208_208V__CEC_2014_",
            "inverter_database": PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE,
        },
        "parameters fetched online": {"load_module_data": True},
    }

    @staticmethod
    def parameters(cache_directory: pathlib.Path) -> SimulationParameters:
        """Return the parameters of 1 January 2021 at one hour, with a cache directory of their own."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.cache_directories = [str(cache_directory)]
        return parameters

    @classmethod
    def upstream(cls) -> Mapping[PreparedKind, Tuple[PreparedResult, ...]]:
        """Return the synthetic weather as the phase hands it to the step."""
        return {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=fft.synthetic_weather_year(24)),)}

    @staticmethod
    def array(name: str = "PVSystem", power_in_watt: Any = 10_000.0, **fields: Any) -> PVSystemConfig:
        """Return a rooftop array with a stated power and the given fields."""
        config = dataclasses.replace(PVSystemConfig.preset_rooftop(name), installation_location=lt.InstallationLocation.OUTDOORS, **fields)
        config.power_in_watt = power_in_watt
        return config

    @classmethod
    def request(cls, config: PVSystemConfig) -> PvSeriesInputs:
        """Return an array's request, asked for through the phase's view."""
        view = UnsizedConfigView(config, PreparedKind.PV_POWER_RATIO_SERIES)
        [request] = PvSeriesStep.requests_of(view, SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600), cls.upstream())
        return request


def test_the_prepared_key_is_the_key_the_pv_series_always_had() -> None:
    """Catches a moved key, after which every PV series would be computed again.

    The kind, the key module and the request's canonical JSON are pinned; the rest of the key is the code of the producer.
    """
    [step] = PreparationStep.steps_of(PVSystemConfig)
    request = Given.request(Given.array())
    database_hash = calculation.content_hash(PvSeriesStep.database_path(request.module_database, load_module_data=False))

    assert step.kind.value == calculation.ARTIFACT_KIND == "pv_series" and step.key_module is calculation
    assert request.weather_artifact_key == "a" * 64
    assert CanonicalJson.dumps(request) == (
        '{"azimuth_in_degrees":180.0,"integrate_inverter":true,"inverter_database":"CEC_INVERTER_DATABASE",'
        '"inverter_database_content_hash":null,"inverter_name":"Generic PVWatts V5 inverter","load_module_data":false,'
        f'"module_database":"CEC_MODULE_DATABASE","module_database_content_hash":"{database_hash}",'
        '"module_name":"Trina Solar TSM-435NE09RC.05","number_of_timesteps":24,"system_loss_in_percent":14.0,"tilt_in_degrees":30.0,'
        f'"weather_artifact_key":"{request.weather_artifact_key}","window_start":"2021-01-01T00:00:00"}}'
    )


def test_the_plan_prepares_the_weather_first_whatever_the_order_of_the_configurations() -> None:
    """Catches an array asked for its request before the weather it reads exists, as when a setup adds the PV system first."""
    configurations = [Given.array("PVSouth"), Given.array("PVEast", azimuth=90), WeatherConfig.preset_aachen("Weather")]

    plan = PreparationPlan(configurations)

    assert plan.kinds == (PreparedKind.WEATHER_SERIES, PreparedKind.PV_POWER_RATIO_SERIES)
    assert plan.providers == {(name, PreparedKind.WEATHER_SERIES): "Weather" for name in ("PVSouth", "PVEast")}


def test_an_array_without_a_weather_is_refused_by_name_and_so_is_one_beside_two(tmp_path: pathlib.Path) -> None:
    """Catches a PV system computed from nothing, or from whichever of two weathers comes first."""
    parameters = Given.parameters(tmp_path)
    simulator = Simulator(module_directory=str(tmp_path), module_filename="no_weather", my_simulation_parameters=parameters)
    simulator.add_component(PVSystem(my_simulation_parameters=parameters, config=Given.array()))

    with pytest.raises(PreparationPlanError, match="PV_POWER_RATIO_SERIES of PVSystem reads WEATHER_SERIES, which no configuration provides"):
        simulator.prepare_calculation()
    with pytest.raises(PreparationPlanError, match="several configurations provide: Aachen, Again"):
        PreparationPlan([Given.array(), WeatherConfig.preset_aachen("Aachen"), WeatherConfig.preset_aachen("Again")])


@pytest.mark.parametrize("mode", list(Given.MODES))
def test_no_mode_reads_the_arrays_size(mode: str) -> None:
    """Catches ratios that depend on the peak power: the phase runs before the sizing knows it, and arrays of all sizes share them.

    An array whose power is not sized yet, one of 1 kWp and one of 50 kWp give one key in every mode, and the request
    carries no power. A step that read the power would be refused.
    """
    unsized = dataclasses.replace(PVSystemConfig.preset_rooftop("PVSystem"), **Given.MODES[mode])
    sizes = [unsized, Given.array(power_in_watt=1_000.0, **Given.MODES[mode]), Given.array(power_in_watt=50_000.0, **Given.MODES[mode])]
    [step] = PreparationStep.steps_of(PVSystemConfig)

    assert len({step.key_of(Given.request(config)) for config in sizes}) == 1
    assert not [field.name for field in dataclasses.fields(PvSeriesInputs) if "power" in field.name or "share" in field.name]
    with pytest.raises(PreparationReadsSizedFieldError, match="power_in_watt"):
        getattr(UnsizedConfigView(sizes[1], step.kind), "power_in_watt")


@pytest.mark.parametrize("mode", list(Given.MODES))
def test_two_system_losses_give_two_keys(mode: str) -> None:
    """Catches an array served the series of one with another loss, whose inverter limits at other times, in any mode.

    The loss written as the integer 14 gives the key of 14.0, because a file and a Python setup may write either.
    """
    [step] = PreparationStep.steps_of(PVSystemConfig)

    keys = [step.key_of(Given.request(Given.array(system_loss_in_percent=loss, **Given.MODES[mode]))) for loss in (0.0, 14.0, 30.0, 14)]

    assert len(set(keys)) == 3 and keys[1] == keys[3]


@pytest.mark.parametrize("mode", [mode for mode in Given.MODES if mode != "parameters fetched online"])
def test_the_output_of_an_array_is_its_ratio_times_its_size(mode: str, tmp_path: pathlib.Path) -> None:
    """Catches a size or a system loss that enters the output twice, or a size not at all, in any mode that runs without the internet."""
    parameters = Given.parameters(tmp_path)
    [ratios] = PvSeriesStep.produce_missing([Given.request(Given.array(**Given.MODES[mode]))], parameters)
    assert ratios.ac_power_ratio.max() > 0.01
    for power_in_watt in (1_000.0, 50_000.0):
        array = PVSystem(my_simulation_parameters=parameters, config=Given.array(power_in_watt=power_in_watt, **Given.MODES[mode]))
        store = PreparedSeriesStore()
        store.file("k", ratios)
        store.assign("PVSystem", PreparedKind.PV_POWER_RATIO_SERIES, ("k",))
        array.set_prepared_series(store)
        array.i_prepare_simulation()
        for global_index, output in enumerate(array.outputs):
            output.global_index = global_index
        stsv = SingleTimeStepValues(len(array.outputs))
        sunniest = int(ratios.ac_power_ratio.argmax())
        array.i_simulate(sunniest, stsv, False)
        assert stsv.values[array.electricity_output_channel.global_index] == ratios.ac_power_ratio[sunniest] * power_in_watt
        assert stsv.values[array.dc_power_channel.global_index] == ratios.dc_power_ratio[sunniest] * power_in_watt
        assert stsv.values[array.solar_power_on_modules_channel.global_index] == ratios.solar_power_on_modules_ratio[sunniest] * power_in_watt


def test_arrays_of_equal_orientation_share_one_series_whatever_their_size(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches one series per array: three roofs, two of them facing south, ask the producer for two series and hold two."""
    asked: List[Tuple[float, float]] = []

    def series_of(request: PvSeriesInputs, _parameters: SimulationParameters) -> PvPowerRatioSeries:
        """Answer each request with a series of its own."""
        asked.append((request.azimuth_in_degrees, request.tilt_in_degrees))
        return PvPowerRatioSeries(np.zeros(24), np.zeros(24), np.zeros(24))

    monkeypatch.setattr(PvSeriesStep, "series_of", series_of)
    monkeypatch.setattr(WeatherSeriesStep, "series_of", lambda _request, _parameters: fft.synthetic_weather_year(24))
    arrays = [Given.array("South", 5_000.0), Given.array("East", 5_000.0, azimuth=90, tilt=45), Given.array("SouthToo", 12_000.0, azimuth=180.0, tilt=30.0)]
    store = PreparedSeriesStore()

    PreparationPhase.run([*arrays, WeatherConfig.preset_aachen("Weather")], Given.parameters(tmp_path), store)

    assert asked == [(180.0, 30.0), (90.0, 45.0)]
    south, east, south_too = (store.result_for(name, PreparedKind.PV_POWER_RATIO_SERIES) for name in ("South", "East", "SouthToo"))
    assert south is south_too and south is not east


def test_the_payload_is_a_view_of_the_prepared_weather_over_the_runs_window() -> None:
    """Catches the weather copied for every array, or a window read from the start of the year."""
    year = fft.synthetic_weather_year(72)
    second_day = SimulationParameters(pd.Timestamp("2021-01-02").to_pydatetime(), pd.Timestamp("2021-01-03").to_pydatetime(), 3600)

    window = PvSeriesStep.weather_over_the_window(year, second_day)

    assert list(window.dni) == [100.0 + hour for hour in range(24, 48)]
    for series, name in (
        (window.dni_extra, "direct_normal_irradiance_extra_in_watt_per_square_meter"),
        (window.dni, "direct_normal_irradiance_in_watt_per_square_meter"),
        (window.dhi, "diffuse_horizontal_irradiance_in_watt_per_square_meter"),
        (window.ghi, "global_horizontal_irradiance_in_watt_per_square_meter"),
        (window.azimuth, "azimuth_in_degrees"),
        (window.apparent_zenith, "apparent_zenith_in_degrees"),
        (window.temperature, "temperature_outside_in_celsius"),
        (window.wind_speed, "wind_speed_in_meter_per_second"),
    ):
        assert len(series) == 24 and np.shares_memory(series, getattr(year, name)), name


def test_a_database_is_read_from_its_bundled_file_unless_it_is_fetched_online() -> None:
    """Catches a database looked up under another file, or a file named for a run that fetches its parameters."""
    cec = PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE

    expected = str(utils.HISIMPATH["photovoltaic"][calculation.DATABASE_FILE_KEYS[cec]])
    assert PvSeriesStep.database_path(cec, load_module_data=False) == expected
    assert PvSeriesStep.database_path(cec, load_module_data=True) is None


def test_the_series_are_read_only_and_a_frame_of_another_length_is_refused() -> None:
    """Catches a reader that could change a series two arrays share, columns mixed up, or a truncated cache entry."""
    frame = pd.DataFrame({column.value: [index + 0.1, index + 0.2] for index, column in enumerate(PvSeriesColumn)})

    series = PvPowerRatioSeries.of_frame(frame, 2, "here")

    for name, column in (
        ("ac_power_ratio", PvSeriesColumn.AC_POWER_RATIO),
        ("dc_power_ratio", PvSeriesColumn.DC_POWER_RATIO),
        ("solar_power_on_modules_ratio", PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO),
    ):
        array = getattr(series, name)
        assert list(array) == list(frame[column.value]) and not array.flags.writeable, name
    with pytest.raises(ValueError, match="from here has 2 rows, but the run has 3 timesteps"):
        PvPowerRatioSeries.of_frame(frame, 3, "here")


def test_an_array_that_was_not_prepared_is_refused() -> None:
    """Catches a component that computes its series on its own when the phase left it out."""
    array = PVSystem(my_simulation_parameters=SimulationParameters.one_day_only(year=2021), config=Given.array())
    array.set_prepared_series(PreparedSeriesStore())

    with pytest.raises(SeriesNotPreparedError, match="PVSystem has no prepared PV_POWER_RATIO_SERIES"):
        array.i_prepare_simulation()


def test_two_calculations_in_one_process_never_see_each_others_array(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches a series kept per class or per name: two simulators with equal arrays under two weathers have two series.

    The arrays are equal and have one name, the cache directory is shared, and the PV system is added before the weather.
    """
    skies = {LocationEnum.AACHEN: 100.0, LocationEnum.SEVILLE: 600.0}
    irradiance_by_path = {WeatherConfig.for_location("Weather", place, 0.0).source_path: value for place, value in skies.items()}
    monkeypatch.setattr(
        WeatherSeriesStep, "series_of", lambda request, _parameters: fft.synthetic_weather_year(24, first_irradiance=irradiance_by_path[request.source_path])
    )
    arrays: List[PVSystem] = []
    for place in skies:
        parameters = Given.parameters(tmp_path / "cache")
        parameters.result_directory = str(tmp_path / place.name)
        simulator = Simulator(module_directory=str(tmp_path), module_filename=place.name, my_simulation_parameters=parameters)
        array = PVSystem(my_simulation_parameters=parameters, config=Given.array())
        simulator.add_component(array)
        simulator.add_component(Weather(my_simulation_parameters=parameters, config=WeatherConfig.for_location("Weather", place, 0.0)))
        simulator.prepare_calculation()
        arrays.append(array)

    aachen, seville = arrays[0], arrays[1]
    assert aachen.power_ratio_series is not seville.power_ratio_series
    assert not np.shares_memory(aachen.power_ratio_series.ac_power_ratio, seville.power_ratio_series.ac_power_ratio)
    assert (seville.power_ratio_series.solar_power_on_modules_ratio > 2 * aachen.power_ratio_series.solar_power_on_modules_ratio).all()
    assert len(list((tmp_path / "cache").glob("pv_series_*.cache"))) == 2

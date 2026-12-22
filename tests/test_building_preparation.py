"""Tests for the building's preparation step (hisim/components/building/preparation.py) and what the component does with it."""

import dataclasses
import pathlib
from typing import Any, Dict, List, Mapping, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.caching import CacheSettings
from hisim.caching.keys import CanonicalJson
from hisim.components.building import Building, BuildingConfig, BuildingInformation, solar_gains
from hisim.components.building.preparation import SolarGainSeries, SolarGainsStep
from hisim.components.building.solar_gains import SolarGainsInputs, WindowGeometry
from hisim.components.weather import LocationEnum, Weather, WeatherConfig
from hisim.components.weather.preparation import WeatherSeriesStep
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.plan import PreparationPlan, PreparationPlanError
from hisim.preparation.step import PreparationReadsSizedFieldError, PreparationStep, PreparedKind, PreparedResult, UnsizedConfigView
from hisim.preparation.store import PreparedSeriesStore, SeriesNotPreparedError
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests import functions_for_testing as fft
from tests.test_building_one_day_snapshot import OneDaySnapshot

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Given:
    """The buildings and runs the tests share."""

    @staticmethod
    def parameters(cache_directory: pathlib.Path) -> SimulationParameters:
        """Return the parameters of 1 January 2021 at one hour, with a cache directory of their own."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.cache_directories = [str(cache_directory)]
        return parameters

    @staticmethod
    def house(name: str = "Building", **fields: Any) -> BuildingConfig:
        """Return the reference house with every sized field stated, and the given fields."""
        stated = {
            "heating_reference_temperature_in_celsius": -7.0,
            "weather_identity": "test",
            "technical_room_location": lt.InstallationLocation.UNHEATED_SPACE,
        }
        return dataclasses.replace(BuildingConfig.preset_german_single_family_home(name), **{**stated, **fields})

    @staticmethod
    def upstream(hours: int = 24) -> Mapping[PreparedKind, Tuple[PreparedResult, ...]]:
        """Return a synthetic weather as the phase hands it to the step."""
        return {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=fft.synthetic_weather_year(hours)),)}

    @classmethod
    def request(cls, config: BuildingConfig) -> SolarGainsInputs:
        """Return a building's request, asked for through the phase's view."""
        view = UnsizedConfigView(config, PreparedKind.BUILDING_SOLAR_GAIN_SERIES)
        [request] = SolarGainsStep.requests_of(view, SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600), cls.upstream())
        return request

    @classmethod
    def key(cls, config: BuildingConfig) -> str:
        """Return the prepared key of a building's gains."""
        [step] = PreparationStep.steps_of(BuildingConfig)
        return step.key_of(cls.request(config))


def test_the_prepared_key_is_the_key_the_solar_gains_always_had() -> None:
    """Catches a moved key, after which every solar-gain series would be computed again.

    The kind, the key module and the request's canonical JSON are pinned; the rest of the key is the code of the producer.
    """
    [step] = PreparationStep.steps_of(BuildingConfig)
    request = Given.request(Given.house())

    assert step.kind.value == solar_gains.ARTIFACT_KIND == "building_solar_gains" and step.key_module is solar_gains
    assert request.weather_artifact_key == "a" * 64
    windows = ",".join(
        f'{{"area_in_m2":{area},"azimuth_angle_in_degrees":{azimuth},"external_shading_vertical_reduction_factor":0.6,'
        '"frame_area_fraction_reduction_factor":0.3,"glass_solar_transmittance":0.6,"nonperpendicular_reduction_factor":0.9,'
        f'"tilt_angle_in_degrees":{tilt}}}'
        for area, azimuth, tilt in (("6.3", "180.0", "90.0"), ("5.7", "90.0", "90.0"), ("4.1", "0.0", "90.0"), ("8.9", "270.0", "90.0"), ("0.0", "null", "0.0"))
    )
    assert CanonicalJson.dumps(request) == (
        f'{{"seconds_per_timestep":3600,"timesteps":24,"weather_artifact_key":"{request.weather_artifact_key}",'
        f'"window_start":"2021-01-01T00:00:00","windows":[{windows}],"year":2021}}'
    )


def test_the_gains_do_not_depend_on_anything_the_sizing_decides() -> None:
    """Catches a request that needs the design temperature, the technical room or the weather's identity, which the phase does not know yet.

    The three are the building's sized fields. A house with none of them, and houses with different ones, give one key.
    """
    unsized = BuildingConfig.preset_german_single_family_home("Building")
    sized = [
        Given.house(heating_reference_temperature_in_celsius=temperature, technical_room_location=room, weather_identity=identity)
        for temperature, room, identity in (
            (-7.0, lt.InstallationLocation.UNHEATED_SPACE, "one"),
            (-16.0, lt.InstallationLocation.HEATED_ZONE, "another"),
        )
    ]

    assert len({Given.key(config) for config in [unsized, *sized]}) == 1
    with pytest.raises(PreparationReadsSizedFieldError, match="heating_reference_temperature_in_celsius"):
        BuildingInformation(UnsizedConfigView(unsized, PreparedKind.BUILDING_SOLAR_GAIN_SERIES))  # type: ignore[arg-type]  # a view of one


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"window_area_in_m2": 40.0},
        {"absolute_conditioned_floor_area_in_m2": 250.0},
        {"absolute_conditioned_floor_area_in_m2": None, "total_base_area_in_m2": 90.0},
        {"building_code": "DE.N.SFH.11.Gen.ReEx.001.002"},
        {"building_code": "IE.N.SFH.02.Gen.ReEx.001.001", "absolute_conditioned_floor_area_in_m2": None},
    ],
)
def test_the_windows_before_the_sizing_are_the_windows_after_it(fields: Mapping[str, Any]) -> None:
    """Catches the two ways to the windows drifting apart: the phase's short one and the building's whole pipeline."""
    config = Given.house(**fields)

    windows = BuildingInformation.window_geometries_of(UnsizedConfigView(config, PreparedKind.BUILDING_SOLAR_GAIN_SERIES))

    information = BuildingInformation(config)
    assert windows == information.window_geometries()
    assert [window.area_in_m2 for window in windows] == information.scaled_window_areas_in_m2
    assert [(window.tilt_angle_in_degrees, window.azimuth_angle_in_degrees) for window in windows] == [
        (90.0, 180.0), (90.0, 90.0), (90.0, 0.0), (90.0, 270.0), (0.0, None),
    ]
    assert windows[0].glass_solar_transmittance == information.total_solar_energy_transmittance_for_perpedicular_radiation
    assert windows[0].frame_area_fraction_reduction_factor == information.reduction_factor_for_frame_area_fraction_of_window
    assert windows[0].nonperpendicular_reduction_factor == information.reduction_factor_for_non_perpedicular_radiation
    assert windows[0].external_shading_vertical_reduction_factor == information.reduction_factor_for_external_vertical_shading


def test_two_stages_with_different_windows_have_two_series_and_equal_windows_share_the_entry(tmp_path: pathlib.Path) -> None:
    """Catches a renovation stage that keeps the solar gains of the old windows, or one that computes equal gains again.

    The stages are separate calculations over one cache directory. More window area and another TABULA row's glass change
    the gains; a better U-value, an insulated wall and another boiler room do not.
    """
    parameters = Given.parameters(tmp_path)
    stages: Dict[str, Dict[str, Any]] = {
        "as built": {},
        "better panes": {"window_u_value_in_watt_per_m2_per_kelvin": 0.7},
        "insulated walls": {"facade_u_value_in_watt_per_m2_per_kelvin": 0.2, "technical_room_location": lt.InstallationLocation.HEATED_ZONE},
        "larger windows": {"window_area_in_m2": 50.0},
    }
    gains = {}
    for name, fields in stages.items():
        gains[name] = SolarGainsStep.series_of(Given.request(Given.house(**fields)), parameters).solar_gain_through_windows_in_watt

    assert len(list(tmp_path.glob("building_solar_gains_*.cache"))) == 2
    assert gains["as built"].tobytes() == gains["better panes"].tobytes() == gains["insulated walls"].tobytes()
    assert gains["larger windows"].sum() > 1.5 * gains["as built"].sum() > 0.0
    other_glass = dataclasses.replace(Given.request(Given.house()).windows[0], glass_solar_transmittance=0.5)
    request = Given.request(Given.house())
    [step] = PreparationStep.steps_of(BuildingConfig)
    assert step.key_of(dataclasses.replace(request, windows=(other_glass, *request.windows[1:]))) != step.key_of(request)


def test_the_plan_prepares_the_weather_first_and_refuses_a_building_without_one_or_beside_two(tmp_path: pathlib.Path) -> None:
    """Catches a building asked for its request before the weather exists, computed without one, or with whichever comes first."""
    plan = PreparationPlan([Given.house(), WeatherConfig.preset_aachen("Weather")])
    assert plan.kinds == (PreparedKind.WEATHER_SERIES, PreparedKind.BUILDING_SOLAR_GAIN_SERIES)

    parameters = Given.parameters(tmp_path)
    simulator = Simulator(module_directory=str(tmp_path), module_filename="no_weather", my_simulation_parameters=parameters)
    simulator.add_component(Building(my_simulation_parameters=parameters, config=Given.house()))
    with pytest.raises(PreparationPlanError, match="BUILDING_SOLAR_GAIN_SERIES of Building reads WEATHER_SERIES, which no configuration provides"):
        simulator.prepare_calculation()
    with pytest.raises(PreparationPlanError, match="several configurations provide: Aachen, Again"):
        PreparationPlan([Given.house(), WeatherConfig.preset_aachen("Aachen"), WeatherConfig.preset_aachen("Again")])


def test_buildings_with_equal_windows_share_one_series(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches one series per building: two of three houses have equal windows, so the producer is asked twice."""
    asked: List[Tuple[WindowGeometry, ...]] = []

    def series_of(request: SolarGainsInputs, _parameters: SimulationParameters) -> SolarGainSeries:
        """Answer each request with a series of its own."""
        asked.append(request.windows)
        return SolarGainSeries(np.zeros(24))

    monkeypatch.setattr(SolarGainsStep, "series_of", series_of)
    monkeypatch.setattr(WeatherSeriesStep, "series_of", lambda _request, _parameters: fft.synthetic_weather_year(24))
    houses = [Given.house("One"), Given.house("Large", window_area_in_m2=60.0), Given.house("Two", roof_u_value_in_watt_per_m2_per_kelvin=0.1)]
    store = PreparedSeriesStore()

    PreparationPhase.run([*houses, WeatherConfig.preset_aachen("Weather")], Given.parameters(tmp_path), store)

    one, large, two = (store.result_for(name, PreparedKind.BUILDING_SOLAR_GAIN_SERIES) for name in ("One", "Large", "Two"))
    assert len(asked) == 2 and one is two and one is not large


def test_the_request_carries_views_of_the_runs_window_and_the_producer_gets_python_floats() -> None:
    """Catches the weather copied into every request, a window read from the start of the year, or numpy scalars in the optics."""
    upstream = Given.upstream(72)
    year = upstream[PreparedKind.WEATHER_SERIES][0].result
    second_day = SimulationParameters(pd.Timestamp("2021-01-02").to_pydatetime(), pd.Timestamp("2021-01-03").to_pydatetime(), 3600)

    [request] = SolarGainsStep.requests_of(Given.house(), second_day, upstream)
    for_the_producer = SolarGainsStep.with_python_floats(request)

    assert request.window_start == "2021-01-02T00:00:00" and request.timesteps == 24
    for name in SolarGainsStep.WEATHER_SERIES:
        view, floats = getattr(request, name), getattr(for_the_producer, name)
        assert np.shares_memory(view, getattr(year, name)), name
        assert floats == tuple(getattr(year, name)[24:48]) and {type(value) for value in floats} == {float}, name
    [step] = PreparationStep.steps_of(BuildingConfig)
    assert step.key_of(for_the_producer) == step.key_of(request)
    payload = [field.name for field in dataclasses.fields(SolarGainsInputs) if field.metadata]
    assert sorted(payload) == sorted(SolarGainsStep.WEATHER_SERIES)


def test_a_miss_is_computed_and_filed_once_and_a_hit_gives_the_same_values(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches a computed series that is not filed, or a cached one that differs."""
    parameters = Given.parameters(tmp_path)
    request = Given.request(Given.house())

    [cold] = SolarGainsStep.produce_missing([request], parameters)
    monkeypatch.delattr(solar_gains, "produce_solar_gains")
    [warm] = SolarGainsStep.produce_missing([request], parameters)

    assert cold.solar_gain_through_windows_in_watt.max() > 100.0
    assert list(warm.solar_gain_through_windows_in_watt) == pytest.approx(list(cold.solar_gain_through_windows_in_watt), rel=1e-15)


def test_the_series_is_read_only_and_a_frame_of_another_length_is_refused() -> None:
    """Catches a reader that could change a series two buildings share, or a truncated cache entry read as if whole."""
    frame = pd.DataFrame({solar_gains.SERIES_COLUMN: [1.5, 2.5]})

    series = SolarGainSeries.of_frame(frame, 2, "here").solar_gain_through_windows_in_watt

    assert list(series) == [1.5, 2.5] and not series.flags.writeable
    with pytest.raises(ValueError, match="from here have 2 rows, but the run has 3 timesteps"):
        SolarGainSeries.of_frame(frame, 3, "here")


def test_a_building_that_was_not_prepared_is_refused() -> None:
    """Catches a building that computes its gains on its own when the phase left it out."""
    building = Building(my_simulation_parameters=SimulationParameters.one_day_only(year=2021), config=Given.house())
    building.set_prepared_series(PreparedSeriesStore())

    with pytest.raises(SeriesNotPreparedError, match="Building has no prepared BUILDING_SOLAR_GAIN_SERIES"):
        building.i_prepare_simulation()


class ClosedRepository(SimRepository):
    """A simulation repository that refuses every read."""

    def get_entry(self, key: Any) -> Any:
        """Refuse."""
        raise AssertionError(f"the building read {key} from the simulation repository")

    def entry_exists(self, key: Any) -> bool:
        """Refuse."""
        raise AssertionError(f"the building asked the simulation repository for {key}")


def test_the_building_reads_nothing_from_the_simulation_repository(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches a read left behind when the weather stops publishing its series."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    hand_over = OneDaySnapshot.hand_over_the_synthetic_day

    def with_a_closed_repository(building: Building) -> None:
        """Hand the day over, then close the repository."""
        hand_over(building)
        building.set_sim_repo(ClosedRepository())

    monkeypatch.setattr(OneDaySnapshot, "hand_over_the_synthetic_day", with_a_closed_repository)

    assert max(OneDaySnapshot.run(OneDaySnapshot.DEFAULT_VARIANT_NAME).output_vectors[Building.SolarGainThroughWindows]) != 0.0


def test_two_calculations_in_one_process_never_see_each_others_gains(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches gains kept per class or per name: equal houses of one name under two weathers have two series.

    The cache directory is shared, and the building is added before the weather, as most setups do.
    """
    skies = {LocationEnum.AACHEN: 100.0, LocationEnum.SEVILLE: 600.0}
    irradiance_by_path = {WeatherConfig.for_location("Weather", place, 0.0).source_path: value for place, value in skies.items()}
    monkeypatch.setattr(
        WeatherSeriesStep, "series_of", lambda request, _parameters: fft.synthetic_weather_year(24, first_irradiance=irradiance_by_path[request.source_path])
    )
    gains: List[np.ndarray] = []
    for place in skies:
        parameters = Given.parameters(tmp_path / "cache")
        parameters.result_directory = str(tmp_path / place.name)
        simulator = Simulator(module_directory=str(tmp_path), module_filename=place.name, my_simulation_parameters=parameters)
        building = Building(my_simulation_parameters=parameters, config=Given.house())
        simulator.add_component(building)
        simulator.add_component(Weather(my_simulation_parameters=parameters, config=WeatherConfig.for_location("Weather", place, 0.0)))
        simulator.prepare_calculation()
        gains.append(building.solar_gain_series.solar_gain_through_windows_in_watt)

    aachen, seville = gains[0], gains[1]
    assert not np.shares_memory(aachen, seville) and (seville > 2 * aachen).all()
    assert len(list((tmp_path / "cache").glob("building_solar_gains_*.cache"))) == 2

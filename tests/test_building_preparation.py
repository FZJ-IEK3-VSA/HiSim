"""Tests for the building's preparation step (hisim/components/building/preparation.py) and what the component does with it."""

import dataclasses
import pathlib
from typing import Any, Dict, List, Mapping, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.caching.keys import CanonicalJson
from hisim.components.building import Building, BuildingConfig, solar_gains
from hisim.components.building.preparation import SolarGainSeries, SolarGainsStep
from hisim.components.building.solar_gains import SolarGainsInputs
from hisim.components.weather import LocationEnum, Weather, WeatherConfig
from hisim.components.weather.preparation import WeatherSeriesStep
from hisim.config.laws import ConfigSizingError
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.plan import PreparationPlan, PreparationPlanError
from hisim.preparation.step import PreparationStep, PreparedKind, PreparedResult, UnsizedConfigView
from hisim.preparation.store import PreparedSeriesStore, SeriesNotPreparedError
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests import functions_for_testing as fft
from tests.test_building_one_day_snapshot import OneDaySnapshot, SyntheticDayProfiles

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
    planes = [
        (tilt, azimuth, shading * (0.6 * 0.04 * u_value * area_in_m2))
        for tilt, shading, u_value, area_in_m2 in (
            ("90.0", 0.6, 0.234, 35.3), ("35.0", 0.8, 0.41, 42.225), ("90.0", 0.0, 0.213, 2.175),
        )
        for azimuth in ("180.0", "90.0", "0.0", "270.0")
    ]
    surfaces = ",".join(
        f'{{"azimuth_angle_in_degrees":{azimuth},"shaded_collecting_area_in_m2":{area!r},"tilt_angle_in_degrees":{tilt}}}' for tilt, azimuth, area in planes
    )
    assert CanonicalJson.dumps(request) == (
        f'{{"opaque_surfaces":[{surfaces}],"seconds_per_timestep":3600,"timesteps":24,"weather_artifact_key":"{request.weather_artifact_key}",'
        f'"window_start":"2021-01-01T00:00:00","windows":[{windows}],"year":2021}}'
    )


def test_the_gains_do_not_depend_on_anything_the_sizing_decides() -> None:
    """Catches a request that needs the design temperature or the technical room, which the phase does not know yet.

    The two are the building's sized fields. A house with neither, and houses with different ones, give one key. The whole
    model parameters would need the design temperature and refuse such a house, so the step takes the geometry alone.
    """
    unsized = BuildingConfig.preset_german_single_family_home("Building")
    sized = [
        Given.house(heating_reference_temperature_in_celsius=temperature, technical_room_location=room)
        for temperature, room in ((-7.0, lt.InstallationLocation.UNHEATED_SPACE), (-16.0, lt.InstallationLocation.HEATED_ZONE))
    ]

    assert len({Given.key(config) for config in [unsized, *sized]}) == 1
    with pytest.raises(ConfigSizingError):
        UnsizedConfigView(unsized, PreparedKind.BUILDING_SOLAR_GAIN_SERIES).model_parameters()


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
def test_the_windows_walls_and_roof_before_the_sizing_are_those_after_it(fields: Mapping[str, Any]) -> None:
    """Catches the two ways to the geometry drifting apart: the phase's short one and the building's whole pipeline."""
    config = Given.house(**fields)

    windows, opaque_surfaces = SolarGainsStep.solar_geometries_of(UnsizedConfigView(config, PreparedKind.BUILDING_SOLAR_GAIN_SERIES))

    information = config.model_parameters()
    assert information.tabula_facts is not None
    assert windows == information.window_geometries()
    assert opaque_surfaces == information.opaque_surface_geometries() and len(opaque_surfaces) == len(information.description.sky_facing_surfaces) > 0
    assert [window.area_in_m2 for window in windows] == list(information.tabula_facts.scaled_window_areas_in_m2)
    assert [(window.tilt_angle_in_degrees, window.azimuth_angle_in_degrees) for window in windows] == [
        (90.0, 180.0), (90.0, 90.0), (90.0, 0.0), (90.0, 270.0), (0.0, None),
    ]
    assert windows[0].glass_solar_transmittance == information.tabula_facts.total_solar_energy_transmittance_for_perpedicular_radiation
    assert windows[0].frame_area_fraction_reduction_factor == information.tabula_facts.reduction_factor_for_frame_area_fraction_of_window
    assert windows[0].nonperpendicular_reduction_factor == information.tabula_facts.reduction_factor_for_non_perpedicular_radiation
    assert windows[0].external_shading_vertical_reduction_factor == information.tabula_facts.reduction_factor_for_external_vertical_shading


def test_two_stages_with_different_windows_have_two_series_and_equal_windows_share_the_entry(tmp_path: pathlib.Path) -> None:
    """Catches a renovation stage that keeps the solar gains of the old windows, or one that computes equal gains again.

    The stages are separate calculations over one cache directory. More window area and another TABULA row's glass change
    the gains through the windows, and an insulated or a brighter wall those through the walls; a better U-value of the
    windows and another boiler room change neither.
    """
    parameters = Given.parameters(tmp_path)
    stages: Dict[str, Dict[str, Any]] = {
        "as built": {},
        "better panes": {"window_u_value_in_watt_per_m2_per_kelvin": 0.7},
        "other boiler room": {"technical_room_location": lt.InstallationLocation.HEATED_ZONE},
        "insulated walls": {"facade_u_value_in_watt_per_m2_per_kelvin": 0.1},
        "white walls and roof": {"opaque_solar_absorptance": 0.3},
        "larger windows": {"window_area_in_m2": 50.0},
    }
    [step] = PreparationStep.steps_of(BuildingConfig)
    gains = {}
    for name, fields in stages.items():
        [gains[name]] = PreparedDiskCache.resolve(step, [Given.request(Given.house(**fields))], parameters)

    assert len(list(tmp_path.glob("building_solar_gains_*.cache"))) == 4
    windows = {name: series.solar_gain_through_windows_in_watt for name, series in gains.items()}
    opaque = {name: series.solar_gain_through_opaque_elements_in_watt for name, series in gains.items()}
    assert len({windows[name].tobytes() for name in stages if name != "larger windows"}) == 1
    assert opaque["as built"].tobytes() == opaque["better panes"].tobytes() == opaque["other boiler room"].tobytes()
    assert windows["larger windows"].sum() > 1.5 * windows["as built"].sum() > 0.0
    assert opaque["as built"].sum() > opaque["insulated walls"].sum() > 0.0
    assert opaque["white walls and roof"].sum() == pytest.approx(0.5 * opaque["as built"].sum())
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


def test_buildings_with_equal_windows_walls_and_roof_share_one_series(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches one series per building: two of four houses differ in nothing the sun sees, so the producer is asked three times."""
    asked: List[SolarGainsInputs] = []

    def series_of(request: SolarGainsInputs) -> SolarGainSeries:
        """Answer each request with a series of its own."""
        asked.append(request)
        return SolarGainSeries(np.zeros(24), np.zeros(24))

    monkeypatch.setattr(SolarGainsStep, "series_of", series_of)
    monkeypatch.setattr(WeatherSeriesStep, "series_of", lambda _request: fft.synthetic_weather_year(24))
    houses = [
        Given.house("One"),
        Given.house("Large", window_area_in_m2=60.0),
        Given.house("Two", window_u_value_in_watt_per_m2_per_kelvin=0.7, sky_temperature_difference_in_kelvin=13.0),
        Given.house("Insulated", roof_u_value_in_watt_per_m2_per_kelvin=0.1),
    ]
    store = PreparedSeriesStore()

    PreparationPhase.run([*houses, WeatherConfig.preset_aachen("Weather")], Given.parameters(tmp_path), store)

    one, large, two, insulated = (store.result_for(house.component_id.name, PreparedKind.BUILDING_SOLAR_GAIN_SERIES) for house in houses)
    assert len(asked) == 3 and one is two and len({id(one), id(large), id(insulated)}) == 3


def test_the_request_carries_views_of_the_runs_window() -> None:
    """Catches the weather copied into every request, or a window read from the start of the year."""
    upstream = Given.upstream(72)
    year = upstream[PreparedKind.WEATHER_SERIES][0].result
    second_day = SimulationParameters(pd.Timestamp("2021-01-02").to_pydatetime(), pd.Timestamp("2021-01-03").to_pydatetime(), 3600)

    [request] = SolarGainsStep.requests_of(Given.house(), second_day, upstream)

    assert request.window_start == "2021-01-02T00:00:00" and request.timesteps == 24
    for name in SolarGainsStep.WEATHER_SERIES:
        view = getattr(request, name)
        assert np.shares_memory(view, getattr(year, name)) and view.tolist() == getattr(year, name)[24:48].tolist(), name
    payload = [field.name for field in dataclasses.fields(SolarGainsInputs) if field.metadata]
    assert sorted(payload) == sorted(SolarGainsStep.WEATHER_SERIES)


def test_a_miss_is_computed_and_filed_once_and_a_hit_gives_the_same_values(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches a computed series that is not filed, or a cached one that differs."""
    parameters = Given.parameters(tmp_path)
    [step] = PreparationStep.steps_of(BuildingConfig)
    request = Given.request(Given.house())

    [cold] = PreparedDiskCache.resolve(step, [request], parameters)
    monkeypatch.delattr(solar_gains, "produce_solar_gains")
    [warm] = PreparedDiskCache.resolve(step, [request], parameters)

    assert cold.solar_gain_through_windows_in_watt.max() > 100.0 and cold.solar_gain_through_opaque_elements_in_watt.max() > 10.0
    for name in ("solar_gain_through_windows_in_watt", "solar_gain_through_opaque_elements_in_watt"):
        assert np.array_equal(getattr(warm, name).view(np.uint64), getattr(cold, name).view(np.uint64)), name


def test_the_series_is_read_only_and_a_frame_of_another_length_is_refused() -> None:
    """Catches a reader that could change a series two buildings share, or a truncated cache entry read as if whole."""
    frame = pd.DataFrame({"solar_gain_through_opaque_elements": [0.5, 0.25], "solar_gain_through_windows": [1.5, 2.5]})

    series = SolarGainSeries.of_frame(frame, 2, "here")

    assert list(series.solar_gain_through_windows_in_watt) == [1.5, 2.5] and not series.solar_gain_through_windows_in_watt.flags.writeable
    assert list(series.solar_gain_through_opaque_elements_in_watt) == [0.5, 0.25] and not series.solar_gain_through_opaque_elements_in_watt.flags.writeable
    with pytest.raises(ValueError, match="from here have 2 rows, but the run has 3 timesteps"):
        SolarGainSeries.of_frame(frame, 3, "here")


def test_a_building_that_was_not_prepared_is_refused() -> None:
    """Catches a building that computes its gains on its own when the phase left it out."""
    building = Building(my_simulation_parameters=SimulationParameters.one_day_only(year=2021), config=Given.house())
    building.set_prepared_series(PreparedSeriesStore())

    with pytest.raises(SeriesNotPreparedError, match="Building has no prepared BUILDING_SOLAR_GAIN_SERIES"):
        building.i_prepare_simulation()


def test_two_calculations_in_one_process_never_see_each_others_gains(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Catches gains kept per class or per name: equal houses of one name under two weathers have two series.

    The cache directory is shared, and the building is added before the weather, as most setups do.
    """
    skies = {LocationEnum.AACHEN: 100.0, LocationEnum.SEVILLE: 600.0}
    irradiance_by_path = {WeatherConfig.for_location("Weather", place, 0.0).source_path: value for place, value in skies.items()}
    monkeypatch.setattr(
        WeatherSeriesStep, "series_of", lambda request: fft.synthetic_weather_year(24, first_irradiance=irradiance_by_path[request.source_path])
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


class _ForbiddenPreparedSeriesStore(PreparedSeriesStore):
    """Prepared-series store that fails on any lookup after ``i_prepare_simulation``."""

    def __getattribute__(self, name: str) -> Any:
        """Raise if ``Building.i_simulate`` tries to read any store attribute or method."""
        if name in ("__class__", "__repr__"):
            return super().__getattribute__(name)
        raise AssertionError(f"Building.i_simulate accessed prepared_series.{name} after i_prepare_simulation.")


def _step_building_for_synthetic_day(building: Building) -> Dict[str, List[float]]:
    """Wire a prepared building to the synthetic day and step it through all 96 timesteps.

    Runs two convergence passes on the first timestep and on the midday save/restore step to
    cover both first-step initialization and repeated-pass iteration.

    Args:
        building: A building whose ``i_prepare_simulation`` has already run.

    Returns:
        Every output channel's values over the synthetic day, keyed by field name.
    """
    source_outputs = OneDaySnapshot.wire_synthetic_inputs(building)
    input_vectors = OneDaySnapshot.input_vectors_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    fft.add_global_index_of_components([*source_outputs.values(), building])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))

    recorded: Dict[str, List[float]] = {output.field_name: [] for output in building.outputs}
    for timestep in range(SyntheticDayProfiles.TIMESTEPS):
        for channel_name, source_output in source_outputs.items():
            stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
        building.i_save_state()
        pass_count = 2 if timestep in (0, OneDaySnapshot.SAVE_RESTORE_TIMESTEP) else 1
        for _ in range(pass_count):
            building.i_restore_state()
            building.i_simulate(timestep, stsv, False)
        for field_name, value in OneDaySnapshot.read_outputs(building, stsv).items():
            recorded[field_name].append(value)
    return recorded


def test_i_simulate_never_accesses_repository_or_prepared_series_after_prepare() -> None:
    """Catches any repository or prepared-series lookup left in ``Building.i_simulate``.

    The building must finish all series lookups in ``i_prepare_simulation`` so that stepping
    depends only on its state, its ports and the prepared ``SolarGainSeries`` array already
    bound to the instance. Replaces ``prepared_series`` with a failing guard after preparation
    and checks that stepping all 96 timesteps of the synthetic day stays bit-identical to an
    unguarded reference run.
    """
    parameters = OneDaySnapshot.simulation_parameters()
    config = OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME)
    reference = Building(config=config, my_simulation_parameters=parameters)
    isolated = Building(config=config, my_simulation_parameters=parameters)

    OneDaySnapshot.hand_over_the_synthetic_day(reference)
    isolated.set_prepared_series(reference.prepared_series)
    reference.i_prepare_simulation()
    isolated.i_prepare_simulation()

    assert not hasattr(isolated, "simulation_repository")
    assert not hasattr(isolated, "published_weather_series")
    assert not hasattr(isolated, "weather_artifact_key")
    guard = _ForbiddenPreparedSeriesStore()
    with pytest.raises(AssertionError, match=r"prepared_series\.result_for"):
        guard.result_for(isolated.component_name, PreparedKind.BUILDING_SOLAR_GAIN_SERIES)
    isolated.set_prepared_series(guard)

    reference_outputs = _step_building_for_synthetic_day(reference)
    isolated_outputs = _step_building_for_synthetic_day(isolated)

    assert max(isolated_outputs[Building.SolarGainThroughWindows]) > 0.0
    assert max(isolated_outputs[Building.SolarGainThroughOpaqueElementsInWatt]) > 0.0
    assert isolated_outputs == reference_outputs

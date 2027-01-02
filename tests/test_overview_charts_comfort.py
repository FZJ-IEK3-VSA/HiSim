"""Tests of the temperature of the rooms rated by EN 16798-1 (Chart 10)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, ClassVar, List, Tuple

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.collections import PolyCollection, QuadMesh

from hisim.component import Component
from hisim.components.air_conditioner import AirConditioner, AirConditionerConfig
from hisim.components.building import Building
from hisim.components.generic_heat_pump import GenericHeatPump, GenericHeatPumpConfig
from hisim.components.heat_distribution_system import HeatDistribution, HeatDistributionConfig
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.idealized_electric_heater import IdealizedElectricHeater, IdealizedHeaterConfig
from hisim.components.weather import Weather
from hisim.config import SizingContext
from hisim.loadtypes import EnergyBalanceCarrier, EnergyRole, HeatDistributionSystemType
from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.en16798_comfort import CHART_ID, ComfortBand, ComfortLimits, RoomTemperatures, draw_en16798_comfort, render_en16798_comfort
from hisim.postprocessing.overview_charts.runner import generate_overview_charts
from hisim.simulationparameters import SimulationParameters
from scripts.audit_images_vlm import GroundTruth
from tests.test_energy_balance_generators import run_household

pytestmark = pytest.mark.base


class House:
    """Results of four days in steps of two hours at 15 °C outdoors, of which the first two are in the heating season.

    The operative temperature takes the values of ``OPERATIVE_IN_CELSIUS`` every day; the air is 1 K warmer than the surfaces.
    """

    AIR = f"Building - {Building.TemperatureIndoorAir} [Temperature - °C]"
    SURFACE = f"Building - {Building.TemperatureInternalSurface} [Temperature - °C]"
    OUTDOOR = f"Weather - {Weather.TemperatureOutside} [Temperature - °C]"
    SEASON = f"HeatingCurveController - {HeatingCurveController.HeatingSeason} [Any - binary]"
    HAS_COOLING_DEVICE = f"Building - {Building.RoomsHaveACoolingDevice} [Any - binary]"
    COOLING = f"AirConditioner - {AirConditioner.HeatDrawnForCoolingInWatt} [Cooling - W]"

    OPERATIVE_IN_CELSIUS = (17.0, 17.0, 19.0, 19.0, 19.0, 20.5, 22.5, 22.5, 22.5, 26.5, 27.5, 28.5)
    #: The hours of two days by band, and last those that are not rated.
    HOURS_HEATING: ClassVar[List[float]] = [8.0, 12.0, 4.0, 12.0, 0.0, 0.0, 12.0, 0.0]
    HOURS_WITHOUT_COOLING: ClassVar[List[float]] = [8.0, 12.0, 4.0, 12.0, 4.0, 4.0, 4.0, 0.0]
    HOURS_COOLED: ClassVar[List[float]] = [24.0, 12.0, 0.0, 0.0, 0.0, 4.0, 8.0, 0.0]

    #: What the emitters take from their surroundings.
    EMITTERS: ClassVar[SizingContext] = SizingContext(
        water_mass_flow_rate_in_kg_per_second=0.3,
        emitter_design_load_in_watt=8000.0,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        conditioned_floor_area_in_m2=120.0,
        heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
        heat_distribution_cooling_enabled=True,
    )

    @classmethod
    def results(cls) -> pd.DataFrame:
        """Return the results of the house, which has no device that cools."""
        operative = np.tile(cls.OPERATIVE_IN_CELSIUS, 4)
        index = pd.date_range("2021-04-01", periods=len(operative), freq="2h")
        season = np.where(index.day <= 2, 1.0, 0.0)
        columns = {cls.AIR: operative + 0.7, cls.SURFACE: operative - 0.3, cls.OUTDOOR: 15.0, cls.SEASON: season, cls.HAS_COOLING_DEVICE: 0.0}
        return pd.DataFrame(columns, index=index)

    @classmethod
    def temperatures(cls, results: pd.DataFrame) -> RoomTemperatures:
        """Return what the chart reads from results."""
        temperatures, missing = RoomTemperatures.from_context(cls.context(results))
        assert temperatures is not None and missing == ""
        return temperatures

    @classmethod
    def context(cls, results: pd.DataFrame, output_dir: Path = Path("not_written")) -> OverviewChartContext:
        """Return the results as the chart gets them."""
        return OverviewChartContext(results=results, output_dir=output_dir, formats=("png", "pdf"), dpi=60)

    @classmethod
    def hours(cls, results: pd.DataFrame) -> List[List[float]]:
        """Return the hours by band of each season."""
        return [season.hours_by_band().tolist() for season in cls.temperatures(results).by_season()]


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(House.context(House.results(), tmp_path))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_10_en16798_adaptive_comfort.png", tmp_path / "overview_10_en16798_adaptive_comfort.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_a_real_household_gets_the_chart(tmp_path: Path) -> None:
    """The chart finds what it needs in a run of three days of a house with a heat pump, and its file is written."""
    results = run_household(tmp_path, "household_heatpump_building_sizer", start="2021-03-26", end="2021-03-29", post_processing_options=("PLOT_SYSTEM_OVERVIEW",))
    assert (results / "overview_charts" / "overview_10_en16798_adaptive_comfort.png").stat().st_size > 5_000


@pytest.mark.parametrize(
    "limits, at_20_in_celsius, at_25_in_celsius",
    [
        (ComfortLimits.for_heating(), [18.0, 20.0, 21.0, 25.0, 25.0, 25.0], [18.0, 20.0, 21.0, 25.0, 25.0, 25.0]),
        (ComfortLimits.for_cooled_house(), [22.0, 23.0, 23.5, 25.5, 26.0, 27.0], [22.0, 23.0, 23.5, 25.5, 26.0, 27.0]),
        (ComfortLimits.for_house_without_cooling(), [20.4, 21.4, 22.4, 27.4, 28.4, 29.4], [22.05, 23.05, 24.05, 29.05, 30.05, 31.05]),
    ],
    ids=["heating", "cooled", "no_cooling"],
)
def test_only_the_limits_of_a_house_without_cooling_follow_the_outdoor_temperature(
    limits: ComfortLimits, at_20_in_celsius: List[float], at_25_in_celsius: List[float]
) -> None:
    """The six limits rise from the lower one of category III to the upper one of category III."""
    np.testing.assert_allclose(limits.at(np.array([20.0, 25.0])).T, [at_20_in_celsius, at_25_in_celsius])


def test_a_temperature_equal_to_a_limit_is_within_the_category() -> None:
    """On the limits of a cooled house the category is the stricter one, just outside them the next."""
    limits = ComfortLimits.for_cooled_house()
    operative = np.array([21.9, 22.0, 23.0, 23.5, 25.5, 25.6, 26.0, 26.1, 27.0, 27.1])
    assert limits.bands_of(operative, np.full(10, 20.0)).tolist() == [0, 1, 2, 3, 3, 4, 4, 5, 5, 6]
    on_adaptive_limits = np.array([20.4, 21.4, 22.4, 27.4, 28.4, 29.4])
    assert ComfortLimits.for_house_without_cooling().bands_of(on_adaptive_limits, np.full(6, 20.0)).tolist() == [1, 2, 3, 3, 4, 5]


def test_the_adaptive_limits_hold_only_from_10_to_30_degrees() -> None:
    """Outside this range of the running mean an hour is not rated, whatever its temperature."""
    bands = ComfortLimits.for_house_without_cooling().bands_of(np.array([22.0, 22.0, 28.0, 28.0]), np.array([9.9, 10.0, 30.0, 30.1]))
    assert bands.tolist() == [ComfortBand.NOT_RATED, 3, 3, ComfortBand.NOT_RATED]


def test_the_running_mean_counts_the_days_before() -> None:
    """A warmer day shows from the next day on, and the first day stands for the days before the run."""
    np.testing.assert_allclose(RoomTemperatures.running_mean_of_days_before(np.array([10.0, 20.0, 20.0, 20.0, 20.0])), [10.0, 10.0, 12.0, 13.6, 14.88])
    assert RoomTemperatures.running_mean_of_days_before(np.array([7.0])).tolist() == [7.0]


def test_the_running_mean_comes_from_the_means_of_the_days_and_bounds_the_areas() -> None:
    """Days of 2, 22, 22 and 22 °C with a cold night give running means of 2, 2, 6 and 9.2 °C, and 11.76 °C a day later.

    The limits hold from 10 °C on, so only the last of the five days is rated, and the areas begin there.
    """
    index = pd.date_range("2021-04-01", periods=60, freq="2h")
    outdoor = np.repeat([2.0, 22.0, 22.0, 22.0, 22.0], 12) + np.tile([-9.0, 9.0], 30)
    columns = {House.AIR: 21.0, House.SURFACE: 21.0, House.OUTDOOR: outdoor, House.SEASON: 0.0, House.HAS_COOLING_DEVICE: 0.0}
    house = House.temperatures(pd.DataFrame(columns, index=index))
    np.testing.assert_allclose(house.running_mean_in_celsius, np.repeat([2.0, 2.0, 6.0, 9.2, 11.76], 12))
    panel = list(draw_en16798_comfort(house).axes)[0]
    assert panel.get_title() == "Outside the heating season, no cooling:\n100 % of 24 rated hours in category I or II"
    areas = [np.asarray(area.get_paths()[0].vertices) for area in panel.collections if isinstance(area, PolyCollection)]
    assert [(area[:, 0].min(), round(area[:, 0].max(), 6)) for area in areas] == [(10.0, 12.76)] * 3
    np.testing.assert_allclose([(area[:, 1].min(), area[:, 1].max()) for area in areas], [(17.1, 27.0108), (18.1, 26.0108), (19.1, 25.0108)])


def test_the_operative_temperature_counts_the_surfaces_more_than_the_air() -> None:
    """With the air at 22 °C and the surfaces at 20 °C it is 20.6 °C."""
    results = House.results().assign(**{House.AIR: 22.0, House.SURFACE: 20.0})
    np.testing.assert_allclose(House.temperatures(results).operative_in_celsius, 20.6)


def test_each_season_has_its_own_limits() -> None:
    """The same temperatures are rated differently in the heating season, outside it, and in a house that is cooled."""
    assert House.hours(House.results()) == [House.HOURS_HEATING, House.HOURS_WITHOUT_COOLING]
    cooled = House.results().assign(**{House.COOLING: 0.0})
    assert House.hours(cooled)[1] == House.HOURS_WITHOUT_COOLING
    cooled.iloc[-1, cooled.columns.get_loc(House.COOLING)] = 500.0
    assert House.hours(cooled) == [House.HOURS_HEATING, House.HOURS_COOLED]


def test_a_cooling_device_that_never_runs_makes_a_cooled_house() -> None:
    """The limits follow what is installed, so an air conditioner that stays off does not bring the milder ones."""
    idle = House.results().assign(**{House.HAS_COOLING_DEVICE: 1.0, House.COOLING: 0.0})
    assert House.hours(idle) == [House.HOURS_HEATING, House.HOURS_COOLED]


@pytest.mark.parametrize(
    "make_device",
    [
        lambda parameters: AirConditioner(parameters, AirConditionerConfig.preset_generic_split("AirConditioner").resolve(SizingContext())),
        lambda parameters: GenericHeatPump(parameters, GenericHeatPumpConfig.preset_vitocal_300_a("HeatPump")),
        lambda parameters: IdealizedElectricHeater(parameters, IdealizedHeaterConfig.preset_standard("IdealizedHeater")),
        lambda parameters: HeatDistribution(HeatDistributionConfig.preset_building_derived("Emitters").resolve(House.EMITTERS), parameters),
    ],
    ids=["air_conditioner", "generic_heat_pump", "idealized_heater", "emitters"],
)
def test_every_device_that_cools_a_room_is_found(make_device: Callable[[SimulationParameters], Component]) -> None:
    """The output with which the device books the heat it draws from the room is the one the chart reads."""
    device = make_device(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900))
    drawn = [
        output.get_pretty_name()
        for output in device.outputs
        if output.energy_port is not None and (output.energy_port.role, output.energy_port.carrier) == (EnergyRole.CONSUMPTION, EnergyBalanceCarrier.COOLING)
    ]
    assert len(drawn) == 1
    assert House.temperatures(House.results().assign(**{drawn[0]: 1.0})).is_cooled


def test_cooling_in_another_unit_counts_and_one_that_is_no_power_is_an_error() -> None:
    """The unit of the header is read, so that no cooled house passes for one without cooling."""
    in_kw, in_kwh = (House.COOLING.replace("- W]", f"- {unit}]") for unit in ("kW", "kWh"))
    assert House.temperatures(House.results().assign(**{in_kw: 0.5})).is_cooled
    with pytest.raises(ValueError, match="kWh"):
        House.temperatures(House.results().assign(**{in_kwh: 0.5}))


@pytest.mark.parametrize("step, days", [("15min", 4), ("1h", 4), ("1D", 4), ("1D", 1)])
def test_the_hours_do_not_depend_on_the_length_of_the_steps(step: str, days: int) -> None:
    """Four days are 96 hours at every step, also at one longer than an hour, and a single step of a day is 24 hours."""
    index = pd.date_range("2021-04-01", periods=int(pd.Timedelta(days=days) / pd.Timedelta(step)), freq=step)
    results = pd.DataFrame({House.AIR: 22.0, House.SURFACE: 22.0, House.OUTDOOR: 15.0, House.SEASON: 1.0, House.HAS_COOLING_DEVICE: 0.0}, index=index)
    assert House.hours(results) == [[0.0, 0.0, 0.0, 24.0 * days, 0.0, 0.0, 0.0, 0.0]]


def test_the_panels_show_the_limits_and_the_hours_they_are_rated_by() -> None:
    """Titles, limits and bars follow from the values of the house, and the bars hold all hours."""
    figure = draw_en16798_comfort(House.temperatures(House.results()))
    heating, other, hours = [ax for ax in list(figure.axes) if ax.get_title()]
    assert heating.get_title() == "Heating season:\n33 % of 48 rated hours in category I or II"
    assert other.get_title() == "Outside the heating season, no cooling:\n42 % of 48 rated hours in category I or II"
    drawn = [[float(np.asarray(line.get_ydata())[0]) for line in ax.lines] for ax in (heating, other)]
    np.testing.assert_allclose(drawn[0], [18.0, 20.0, 21.0, 25.0, 25.0, 25.0])
    np.testing.assert_allclose(drawn[1], [18.42, 19.42, 20.42, 25.42, 26.42, 27.42], err_msg="the limits at 14 °C, the left end")
    widths = [[patch.get_width() for patch in container] for container in hours.containers]
    assert widths == [House.HOURS_HEATING[:7], House.HOURS_WITHOUT_COOLING[:7]]
    assert [label.get_text() for label in hours.get_yticklabels()] == [
        "Colder than category III", "Category III, cold side", "Category II, cold side", "Category I",
        "Category II, warm side", "Category III, warm side", "Warmer than category III",
    ]
    assert hours.texts[0].get_text() == "16.0 h (16.7 %)"


def test_the_cells_hold_all_hours_at_their_temperatures() -> None:
    """Each temperature of the house is in the cell drawn at it, with its hours, and the legend lies outside the panel."""
    figure = draw_en16798_comfort(House.temperatures(House.results()))
    figure.canvas.draw()
    panel = list(figure.axes)[0]
    mesh = next(drawn for drawn in panel.collections if isinstance(drawn, QuadMesh))
    hours, corners = np.ma.filled(np.ma.asarray(mesh.get_array()), 0.0), np.asarray(mesh.get_coordinates())
    rows, columns = np.nonzero(hours)
    expected = {17.0: 8.0, 19.0: 12.0, 20.5: 4.0, 22.5: 12.0, 26.5: 4.0, 27.5: 4.0, 28.5: 4.0}
    assert hours[rows, columns].tolist() == list(expected.values())
    for row, column, temperature in zip(rows, columns, expected, strict=True):
        (left, bottom), (right, top) = corners[row, column], corners[row + 1, column + 1]
        assert left <= 15.0 <= right and bottom <= temperature <= top
    assert corners[0, 0].tolist() == [14.0, 16.0] and corners[-1, -1].tolist() == [16.0, 29.5], "the cells fill the panel"
    legend = panel.get_legend()
    assert legend is not None and not legend.get_window_extent().overlaps(panel.get_window_extent())


def test_hours_without_limits_get_a_bar_of_their_own() -> None:
    """Outside the heating season at 5 °C outdoors nothing is rated, and a season the run does not touch has no panel."""
    figure = draw_en16798_comfort(House.temperatures(House.results().assign(**{House.OUTDOOR: 5.0, House.SEASON: 0.0})))
    other, hours = [ax for ax in list(figure.axes) if ax.get_title()]
    assert other.get_title() == "Outside the heating season, no cooling:\nno limits at these outdoor temperatures"
    assert not other.lines and other.get_legend() is None and not [area for area in other.collections if isinstance(area, PolyCollection)]
    assert [patch.get_width() for patch in hours.containers[0]] == [0.0] * 7 + [96.0]
    assert hours.get_yticklabels()[-1].get_text() == "Not rated, no limits at\nthis running mean"


@pytest.mark.parametrize(
    "results, reason",
    [
        (House.results().iloc[:0], "The results have no steps."),
        (House.results().drop(columns=[House.AIR]), "The run has no building that publishes its room temperature in °C."),
        (House.results().drop(columns=[House.OUTDOOR]), "The run has no outdoor temperature in °C."),
        (House.results().drop(columns=[House.SEASON]), "The run has no heating curve that tells the heating season, and the limits depend on it."),
        (
            House.results().iloc[:7],
            "The run does not consist of whole days that begin at midnight, which the running mean of the outdoor temperature needs.",
        ),
    ],
    ids=["no_steps", "no_room", "no_outdoor", "no_season", "no_whole_days"],
)
def test_the_chart_is_left_out_with_a_reason(tmp_path: Path, results: pd.DataFrame, reason: str) -> None:
    """A run that lacks something the rating needs gets no file and says what it lacks."""
    outcome = render_en16798_comfort(House.context(results, tmp_path))
    assert (outcome.paths, outcome.skipped_reason) == ((), reason)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "fault",
    [
        (House.AIR, np.nan),
        (House.SURFACE, np.inf),
        (House.OUTDOOR, np.nan),
        (House.SEASON, np.nan),
        (House.HAS_COOLING_DEVICE, np.nan),
        (House.COOLING, np.nan),
    ],
    ids=["air", "surface", "outdoor", "season", "cooling_device", "cooling"],
)
def test_a_value_that_is_not_finite_is_an_error(tmp_path: Path, fault: Tuple[str, float]) -> None:
    """One such value would falsify the running mean or drop hours, so the message names the column with its component."""
    column, value = fault
    results = House.results().assign(**{House.COOLING: 0.0, House.COOLING.replace("AirConditioner", "HeatPump"): 0.0})
    results.iloc[5, results.columns.get_loc(column)] = value
    with pytest.raises(ValueError, match=f"not finite in {re.escape(column)}\\."):
        render_en16798_comfort(House.context(results, tmp_path))


@pytest.mark.parametrize(
    "column, message",
    [(House.SURFACE, "'Building' publishes no TemperatureInternalSurface"), (House.HAS_COOLING_DEVICE, "'Building' does not publish RoomsHaveACoolingDevice")],
    ids=["surface", "cooling_device"],
)
def test_a_building_without_a_column_that_every_one_publishes_is_an_error(tmp_path: Path, column: str, message: str) -> None:
    """A missing column is a fault and no reason to leave the chart out."""
    with pytest.raises(ValueError, match=message):
        render_en16798_comfort(House.context(House.results().drop(columns=[column]), tmp_path))


def test_the_image_auditor_knows_every_column_of_the_chart() -> None:
    """The auditor of the images gets the numbers of all columns the chart reads."""
    read = {column.split(" - ")[1].split(" [")[0] for column in [*House.results().columns, House.COOLING]}
    assert read <= set(GroundTruth.OVERVIEW_OUTPUTS)

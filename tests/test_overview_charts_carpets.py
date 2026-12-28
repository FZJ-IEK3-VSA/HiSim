"""Unit tests for the shared chart code of the overview charts and Chart 01 (Synchronized Carpets)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Tuple

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.contour import ContourSet
from matplotlib.figure import Figure

from hisim import log
from hisim.postprocessing.overview_charts import runner, sync_carpets
from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    design_supply_temp_in_celsius,
    humanize_component_name,
    load_lifecycle_jsons,
    reshape_to_carpet,
    save_figure,
)
from hisim.postprocessing.overview_charts.runner import generate_overview_charts
from hisim.postprocessing.overview_charts.sync_carpets import CHART_STEM, render_sync_carpets

pytestmark = pytest.mark.base


def _make_synthetic_df(days: int = 365, freq: str = "60min") -> pd.DataFrame:
    """Build a synthetic multi-component result DataFrame for unit tests."""
    index = pd.date_range("2021-01-01", periods=days * 24 if freq == "60min" else days * 96, freq=freq)
    n = len(index)
    hour = index.hour.to_numpy(dtype=float)
    doy = index.dayofyear.to_numpy(dtype=float)
    solar = np.maximum(0.0, np.sin((hour - 6.0) * np.pi / 12.0)) * (0.3 + 0.7 * np.sin((doy - 80.0) * np.pi / 365.0) ** 2)
    pv_east_w = 5000.0 * solar
    pv_west_w = 4000.0 * np.roll(solar, 1)
    hh_w = 400.0 + 300.0 * np.sin(hour * np.pi / 12.0) ** 2
    net_export_w = np.maximum(pv_east_w + pv_west_w - hh_w, 0.0)
    net_import_w = np.maximum(hh_w - (pv_east_w + pv_west_w), 0.0)
    soc = np.clip(0.25 + 0.65 * solar, 0.05, 0.98)
    ems_sh = np.where(net_export_w > 1000.0, 8.0, 0.0)
    ems_dhw = np.where(net_export_w > 500.0, 10.0, 0.0)
    emitter_in = 28.0 + 9.0 * (1.0 - np.sin((doy - 30.0) * np.pi / 365.0) ** 2) + 0.5 * ems_sh
    t_in = 21.0 + 4.0 * np.sin((doy - 100.0) * np.pi / 365.0) ** 2
    t_in[min(n - 1, 270 * 24)] = 15.2  # one cold step, which the chart marks
    return pd.DataFrame(
        {
            "custom-meter - ElectricityToGridInWatt [Electricity - W]": net_export_w,
            "custom-meter - ElectricityFromGridInWatt [Electricity - W]": net_import_w,
            "roof_east-PVSystem - ElectricityOutput [Electricity - W]": pv_east_w,
            "roof_west-PVSystem - ElectricityOutput [Electricity - W]": pv_west_w,
            "home-Battery - StateOfCharge [Any - -]": soc,
            "home-Battery - ChargingPower [Electricity - W]": 1000.0 * solar,
            "my-EMS - SpaceHeatingWaterStorageTemperatureModifier [Temperature - °C]": ems_sh,
            "my-EMS - DomesticHotWaterStorageTemperatureModifier [Temperature - °C]": ems_dhw,
            "hds-FloorLoop - EffectiveSupplyTemperatureInCelsius [Temperature - °C]": emitter_in,
            "hds-FloorLoop - WaterTemperatureInlet [Temperature - °C]": emitter_in + 20.0,
            "hds-FloorLoop - WaterMassFlowHDS [WarmWater - kg/s]": np.where(hour < 12.0, 0.2, 0.0),
            "bldg_1-Building - TemperatureIndoorAir [Temperature - °C]": t_in,
        },
        index=index,
    )


@pytest.fixture(name="drawn")
def fixture_drawn(monkeypatch: pytest.MonkeyPatch) -> List[Figure]:
    """Collect the figures of Chart 01 instead of writing them."""
    figures: List[Figure] = []

    def keep(fig: Figure, output_dir: Path, stem: str, **_: Any) -> Tuple[Path, ...]:
        figures.append(fig)
        return (output_dir / f"{stem}.png",)

    monkeypatch.setattr(sync_carpets, "save_figure", keep)
    return figures


def _track_axes(figure: Figure) -> List[Any]:
    """Return the axes of the tracks, without those of the colour bars."""
    return [axis for axis in figure.axes if axis.get_title(loc="left")]


def _contours(axis: Any) -> int:
    """Return the number of contours drawn on the axes of a track."""
    return sum(isinstance(artist, ContourSet) for artist in axis.collections)


def test_sync_carpets_renders_png_and_pdf_without_mutating_rcparams(tmp_path: Path) -> None:
    """The chart is written in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    ctx = OverviewChartContext(results=_make_synthetic_df(days=60), output_dir=tmp_path, formats=("png", "pdf"), dpi=60)
    outcome = render_sync_carpets(ctx)
    assert outcome.paths == (tmp_path / f"{CHART_STEM}.png", tmp_path / f"{CHART_STEM}.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_sync_carpets_draws_five_tracks_with_their_values(tmp_path: Path, drawn: List[Figure]) -> None:
    """Every track shows its own output in its own unit, and the time of day lies at the edges of the rows."""
    results = _make_synthetic_df(days=60)
    render_sync_carpets(OverviewChartContext(results=results, output_dir=tmp_path, metadata={"design_supply_temp_in_celsius": 38.0}))
    axes = _track_axes(drawn[0])
    titles = [axis.get_title(loc="left") for axis in axes]
    assert [title[:12] for title in titles] == ["A. Signed Ne", "B. Battery S", "C. EMS Stora", "D. Emitter I", "E. Indoor Ai"]
    emitter = results["hds-FloorLoop - EffectiveSupplyTemperatureInCelsius [Temperature - °C]"]
    net_export_in_watt = results["custom-meter - ElectricityToGridInWatt [Electricity - W]"] - results["custom-meter - ElectricityFromGridInWatt [Electricity - W]"]
    expected = (
        net_export_in_watt / 1000.0,
        100.0 * results["home-Battery - StateOfCharge [Any - -]"],
        results[[column for column in results if "TemperatureModifier" in column]].max(axis=1),
        emitter,
        results["bldg_1-Building - TemperatureIndoorAir [Temperature - °C]"],
    )
    for axis, values in zip(axes, expected, strict=True):
        np.testing.assert_allclose(axis.images[0].get_array(), values.to_numpy().reshape(60, 24).T)
    assert "home-Battery" in titles[1] and "bldg_1-Building" in titles[4]
    hours_above_with_flow = int(((emitter > 38.0) & (emitter.index.hour < 12)).sum())
    assert hours_above_with_flow > 0
    assert f"design supply 38 °C (cyan contour), {hours_above_with_flow:,} h above it with flow" in titles[3]
    assert _contours(axes[3]) == 1
    assert [text.get_text() for text in axes[4].texts] == ["Mar 01: 15.20 °C"]
    np.testing.assert_allclose(axes[0].get_yticks(), [-0.5, 5.5, 11.5, 17.5, 23.5])


def test_sync_carpets_names_no_limit_that_is_not_known_or_not_reached(tmp_path: Path, drawn: List[Figure]) -> None:
    """Without a design supply the title states none; a limit above every value is stated without a contour."""
    results = _make_synthetic_df(days=30)
    render_sync_carpets(OverviewChartContext(results=results, output_dir=tmp_path))
    render_sync_carpets(OverviewChartContext(results=results, output_dir=tmp_path, metadata={"design_supply_temp_in_celsius": 70.0}))
    without, not_reached = (_track_axes(figure)[3].get_title(loc="left") for figure in drawn)
    assert "design supply" not in without
    assert "design supply 70 °C, 0 h above it with flow" in not_reached
    assert not _contours(_track_axes(drawn[1])[3])


def test_sync_carpets_counts_no_hours_without_a_flow(tmp_path: Path, drawn: List[Figure], monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the flow is not published, the title states the limit alone and the log says why."""
    warnings: List[str] = []
    monkeypatch.setattr(log, "warning", warnings.append)
    results = _make_synthetic_df(days=30).drop(columns="hds-FloorLoop - WaterMassFlowHDS [WarmWater - kg/s]")
    render_sync_carpets(OverviewChartContext(results=results, output_dir=tmp_path, metadata={"design_supply_temp_in_celsius": 38.0}))
    assert _track_axes(drawn[0])[3].get_title(loc="left").endswith("design supply 38 °C (cyan contour)")
    assert len(warnings) == 1 and "no water flow" in warnings[0]


def test_sync_carpets_refuses_a_value_that_is_not_finite(tmp_path: Path) -> None:
    """A gap in one track is an error that names the track, not a track that is drawn with a hole."""
    results = _make_synthetic_df(days=30)
    results.iloc[5, results.columns.get_loc("home-Battery - StateOfCharge [Any - -]")] = np.nan
    with pytest.raises(ValueError, match="not finite in soc"):
        render_sync_carpets(OverviewChartContext(results=results, output_dir=tmp_path))


def test_sync_carpets_draws_a_run_of_daily_steps(tmp_path: Path, drawn: List[Figure]) -> None:
    """One step per day gives carpets of one row, which have no contour even where the values cross the limit."""
    results = _make_synthetic_df(days=60).iloc[::24]
    emitter = results["hds-FloorLoop - EffectiveSupplyTemperatureInCelsius [Temperature - °C]"]
    limit_in_celsius = float(emitter.median())
    assert emitter.min() < limit_in_celsius < emitter.max()
    assert render_sync_carpets(OverviewChartContext(results=results, output_dir=tmp_path, metadata={"design_supply_temp_in_celsius": limit_in_celsius})).rendered
    axes = _track_axes(drawn[0])
    assert axes[0].images[0].get_array().shape == (1, 60)
    emitter_axis = next(axis for axis in axes if "Emitter Inlet" in axis.get_title(loc="left"))
    assert not _contours(emitter_axis)


def test_sync_carpets_handles_partial_system_and_short_window(tmp_path: Path, drawn: List[Figure], monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent and inactive tracks are left out and named in the log; a short window or a run without any track gives a reason."""
    messages: List[str] = []
    monkeypatch.setattr(log, "information", messages.append)
    full_df = _make_synthetic_df(days=35)
    partial_df = full_df[["custom-meter - ElectricityFromGridInWatt [Electricity - W]", "bldg_1-Building - TemperatureIndoorAir [Temperature - °C]"]].copy()
    partial_df["my-EMS - SpaceHeatingWaterStorageTemperatureModifier [Temperature - °C]"] = 0.0
    assert render_sync_carpets(OverviewChartContext(results=partial_df, output_dir=tmp_path)).rendered
    assert [axis.get_title(loc="left")[:12] for axis in _track_axes(drawn[0])] == ["A. Signed Ne", "B. Indoor Ai"]
    assert [part for message in messages for part in ("'soc'", "'emitter'", "never raises") if part in message] == ["'soc'", "never raises", "'emitter'"]

    short = render_sync_carpets(OverviewChartContext(results=_make_synthetic_df(days=10), output_dir=tmp_path))
    assert short.skipped_reason == "Requires at least 28 days (got 10.0)."
    one_step = render_sync_carpets(OverviewChartContext(results=full_df.iloc[:1], output_dir=tmp_path))
    assert one_step.skipped_reason == "Requires at least 28 days (got 1.0)."
    other = pd.DataFrame({"a - b [Any - -]": 1.0}, index=full_df.index)
    without_tracks = render_sync_carpets(OverviewChartContext(results=other, output_dir=tmp_path))
    assert without_tracks.skipped_reason is not None and without_tracks.skipped_reason.startswith("No compatible grid")


def test_a_carpet_needs_whole_days_from_midnight() -> None:
    """A carpet has one column per day; values that start later or end within a day give none."""
    hours = pd.Series(np.arange(48.0), index=pd.date_range("2021-01-31", periods=48, freq="60min"))
    carpet = reshape_to_carpet(hours, 24)
    assert carpet is not None
    np.testing.assert_allclose(carpet.matrix[:, 1], np.arange(24.0, 48.0))
    assert carpet.month_labels == ("Jan", "Feb") and carpet.month_starts == (0, 1)
    assert reshape_to_carpet(hours.iloc[:-1], 24) is None
    assert reshape_to_carpet(hours.iloc[1:25], 24) is None
    assert reshape_to_carpet(hours, 12) is None
    with pytest.raises(ValueError, match="at least one step per day"):
        reshape_to_carpet(hours, 0)


def test_the_context_refuses_what_no_chart_can_be_drawn_from(tmp_path: Path) -> None:
    """Row numbers, irregular times, unknown formats, no resolution and a text as a number are refused before a chart is drawn."""
    results = _make_synthetic_df(days=2)
    context = OverviewChartContext(results=results, output_dir=tmp_path)
    assert (context.timestep_in_hours, context.steps_per_day, context.number_of_days) == (1.0, 24, 2.0)
    with pytest.raises(TypeError, match="RangeIndex"):
        OverviewChartContext(results=results.reset_index(drop=True), output_dir=tmp_path)
    for irregular in (results.drop(results.index[5]), results.iloc[::-1], results.iloc[[0, 0, 0]]):
        with pytest.raises(ValueError, match="regular times"):
            OverviewChartContext(results=irregular, output_dir=tmp_path)
    with pytest.raises(ValueError, match="does not divide"):
        OverviewChartContext(results=results.iloc[::7], output_dir=tmp_path)
    for dpi in (0, -1):
        with pytest.raises(ValueError, match="resolution"):
            OverviewChartContext(results=results, output_dir=tmp_path, dpi=dpi)
    for value in ("38", None, float("nan")):
        with pytest.raises(ValueError, match="finite numbers"):
            OverviewChartContext(results=results, output_dir=tmp_path, metadata={"design_supply_temp_in_celsius": value})
    for formats in ((), ("png", "bogus")):
        with pytest.raises(ValueError, match="format"):
            OverviewChartContext(results=results, output_dir=tmp_path, formats=formats)
    with pytest.raises(ValueError, match="cannot be read from results with 0 rows"):
        _ = OverviewChartContext(results=pd.DataFrame(), output_dir=tmp_path).timestep_in_seconds


def test_a_figure_that_fails_in_one_format_leaves_no_file(tmp_path: Path) -> None:
    """The file of the first format is removed when the second format fails."""
    with pytest.raises(ValueError, match="bogus"):
        save_figure(create_figure((1.0, 1.0)), tmp_path, "chart", formats=("png", "bogus"), dpi=60)
    assert not list(tmp_path.iterdir())


def test_a_result_has_either_files_or_a_reason() -> None:
    """A chart result with both, or with neither, is refused."""
    for paths, reason in (((Path("a.png"),), "too short"), ((), None), ((), "")):
        with pytest.raises(ValueError, match="either files or a reason"):
            OverviewChartResult(chart_id="a", stem="a", paths=paths, skipped_reason=reason)


def test_a_failing_chart_is_logged_with_its_traceback_and_the_others_are_drawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chart that raises is an error in the log and a reason in the outcome, not a chart without data."""
    errors: List[str] = []
    monkeypatch.setattr(log, "error", errors.append)

    def broken(_: OverviewChartContext) -> OverviewChartResult:
        raise KeyError("no such column")

    monkeypatch.setattr(runner, "CHART_REGISTRY", (runner.ChartSpec("broken", "broken", broken), runner.ChartSpec("carpets", CHART_STEM, render_sync_carpets)))
    pack = generate_overview_charts(OverviewChartContext(results=_make_synthetic_df(days=30), output_dir=tmp_path, dpi=60))
    assert [result.skipped_reason for result in pack.results] == ["it failed with KeyError: 'no such column'", None]
    assert pack.results[1].paths == (tmp_path / f"{CHART_STEM}.png",)
    assert len(errors) == 1 and "Traceback" in errors[0]


def test_the_design_supply_comes_from_the_loops_of_the_run() -> None:
    """The one limit the loops declare is returned, also from a loop of the balance alone, and none where no loop declares one or two differ."""

    def component(*limits: Any, of_the_balance: bool = False) -> Any:
        loops = tuple(SimpleNamespace(loop=SimpleNamespace(design_supply_temperature_in_celsius=limit)) for limit in limits)
        return SimpleNamespace(port_sets=() if of_the_balance else loops, balance_port_sets=loops if of_the_balance else ())

    assert design_supply_temp_in_celsius([component(None, 35.0), component(35.0)]) == 35.0
    assert design_supply_temp_in_celsius([component(None), component(45.0, of_the_balance=True)]) == 45.0
    assert design_supply_temp_in_celsius([component(None), component()]) is None
    assert design_supply_temp_in_celsius([component(35.0), component(55.0)]) is None


def test_component_names_become_labels() -> None:
    """The KPI tag comes first, then the asset class, then the last part of the component's name; an unknown name is split into words."""
    assert humanize_component_name("pv-pv_system-PVSystem") == "PV System"
    assert humanize_component_name("heating-Unknown", {"kpi_tag": "Heat Pump For SH and DHW"}) == "Heat Pump"
    assert humanize_component_name("heating-Unknown", {"kpi_tag": "Rooftop PV"}) == "Rooftop PV"
    assert humanize_component_name("heating-Unknown", {"asset_class": "Battery"}) == "Battery Storage"
    assert humanize_component_name("roof-SolarArray") == "Solar Array"


def test_lifecycle_files_are_read_where_they_exist(tmp_path: Path) -> None:
    """An absent file gives None; one that is broken or holds a list raises."""
    (tmp_path / "lifecycle_costs.json").write_text('{"a": 1}', encoding="utf-8")
    assert load_lifecycle_jsons(tmp_path) == ({"a": 1}, None)
    for content in ("{", "[]"):
        (tmp_path / "component_costs.json").write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            load_lifecycle_jsons(tmp_path)

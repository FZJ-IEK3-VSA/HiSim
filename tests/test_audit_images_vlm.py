"""Tests of ``scripts/audit_images_vlm.py``: the numbers an image is compared with, and what becomes of an answer."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List

import pytest

from hisim.components.advanced_battery_bslib import BatteryConfig
from hisim.components.air_conditioner import AirConditionerConfig
from hisim.components.generic_boiler import GenericBoilerConfig
from hisim.components.generic_pv_system import PVSystemConfig
from hisim.components.heat_distribution_system import HeatDistributionConfig, HeatDistributionControllerConfig
from hisim.components.heating_curve import HeatingCurveControllerConfig
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLibConfig
from hisim.components.simple_water_storage import SimpleHotWaterStorageConfig
from hisim.components.solar_thermal_system import SolarThermalSystemConfig
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.exports import write_cash_flow_timeline, write_lifecycle_costs_json
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective
from hisim.economics.serialization import read_results
from scripts.audit_images_vlm import ChartFamily, DefectCategory, GroundTruth, ImageAuditor, ImageDefect, ImageVerdict, Prompts, discover_pngs, main
from scripts.plausibility_audit_lib.models import ScenarioAuditResult, Severity
from scripts.plausibility_audit_lib.report import ImageFindings
from scripts.plausibility_audit_lib.run_data import RunData
from tests.test_find_duplicate_purposes import FakeJudgeServer
from tests.test_plausibility_audit import CleanHouse, House

PASS: Dict[str, Any] = {"verdict": "pass", "highest_severity": "none", "findings": []}
DEFECT: Dict[str, Any] = {
    "severity": "P0", "category": "unit_or_value_mismatch", "summary": "The peak is 1,000 times too small",
    "quoted_text": "Peak grid import: 0.01 kW", "expected_vs_observed": "5 kW, 0.01 kW", "location": "data panel",
}
FAIL: Dict[str, Any] = {"verdict": "fail", "highest_severity": "P0", "findings": [DEFECT]}


@pytest.fixture(name="run_dir")
def fixture_run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the result directory of a sound house with an image of every family, and drop the pause between attempts."""
    monkeypatch.setattr(ImageAuditor, "PAUSE_IN_SECONDS", 0.0)
    directory = CleanHouse.build().write(tmp_path / "house")
    warning = {"component": House.TANK, "kind": "unmet_dhw", "value": "5 kWh unmet"}
    (directory / GroundTruth.LAYOUT_FILE).write_text(json.dumps({"warnings": [warning]}), encoding="utf-8")
    (directory / "Building" / "TemperatureIndoorAir").mkdir(parents=True)
    for image in (
        "Building/TemperatureIndoorAir/line.png", "energy_sankeys/overall.png", "lifecycle_cost_treemap_gross.png", "new_chart.png", "overview_01_carpets.png",
    ):
        (directory / image).write_bytes(image.encode("utf-8"))
    return directory


def run_script(run_dir: Path, *arguments: str) -> int:
    """Run the script on a directory, one image after the other, with the cache beside it."""
    return main(["--results-dir", str(run_dir), "--concurrency", "1", "--cache-dir", str(run_dir.parent / "cache"), *arguments])


def read_report(run_dir: Path) -> Dict[str, Any]:
    """Return the report the script wrote."""
    report: Dict[str, Any] = json.loads((run_dir / ImageFindings.FILE_NAME).read_text(encoding="utf-8"))
    return report


@pytest.mark.base
def test_every_png_is_found_and_the_patterns_choose_among_them(run_dir: Path) -> None:
    """Catches an image in a subdirectory that nobody looks at, and a pattern that matches only paths or only names."""
    assert discover_pngs(run_dir) == [
        "Building/TemperatureIndoorAir/line.png", "energy_sankeys/overall.png", "lifecycle_cost_treemap_gross.png", "new_chart.png", "overview_01_carpets.png",
    ]
    assert discover_pngs(run_dir, include_globs=["energy_sankeys/*", "line.png"]) == ["Building/TemperatureIndoorAir/line.png", "energy_sankeys/overall.png"]
    assert discover_pngs(run_dir, include_globs=["*over*"], exclude_globs=["*carpets*"]) == ["energy_sankeys/overall.png"]


@pytest.mark.base
@pytest.mark.parametrize(
    ("image", "family"),
    [
        ("energy_sankeys/overall.png", ChartFamily.SANKEY_OVERALL),
        ("cost_audit_timeline_heatmap.png", ChartFamily.LIFECYCLE),
        ("lifecycle_perspective_costs.png", ChartFamily.LIFECYCLE),
        ("overview_02_hp_operating_map.png", ChartFamily.SYSTEM_OVERVIEW),
        ("overview_charts/overview_09_economics_waterfall_bubbles.png", ChartFamily.LIFECYCLE),
        ("heating-HeatPump/COP/carpet.png", ChartFamily.PER_OUTPUT),
        ("System.png", ChartFamily.NONE),
        ("folder/chart.png", ChartFamily.NONE),
    ],
)
def test_the_family_follows_from_the_path(image: str, family: ChartFamily) -> None:
    """Catches an image that is compared with the numbers of another kind of chart."""
    assert ChartFamily.of(image) is family


@pytest.mark.base
def test_the_sankey_is_compared_with_the_kpis_and_warnings_it_prints(run_dir: Path) -> None:
    """Catches a KPI under a wrong unit or component, and a lost warning."""
    sidecar = GroundTruth(RunData.load(run_dir)).sidecar("energy_sankeys/overall.png")
    assert sidecar["kpis"] == {
        f"Max power from grid ({House.METER}) [kW]": 5.0, f"Max power to grid ({House.METER}) [kW]": 0.8, f"Total energy from grid ({House.METER}) [kWh]": 1500.0,
    }
    assert (sidecar["balance_verdict"], sidecar["cooling_enabled"], sidecar["missing_inputs"]) == ("closes", False, [])
    # The tank's statistics in the balance report of the house.
    assert sidecar["component_metrics"][House.TANK]["tank_hours_below_40_celsius"] == 5.0
    assert [warning["kind"] for warning in sidecar["layout_warnings"]] == ["unmet_dhw"]


@pytest.mark.base
def test_a_run_of_a_few_days_gets_no_figure_per_year(tmp_path: Path) -> None:
    """Catches the sum over a week that is handed to the model under a name per year."""
    house = CleanHouse.build()
    house.simulation["end_date"] = "2021-01-08T00:00:00"
    house.balance["timesteps"] = 168
    sidecar = GroundTruth(RunData.load(house.write(tmp_path / "house"))).sidecar("energy_sankeys/overall.png")
    assert "tank_hours_below_40_celsius" not in sidecar["component_metrics"].get(House.TANK, {})


@pytest.mark.base
def test_a_cost_chart_is_compared_with_the_perspective_it_draws(run_dir: Path) -> None:
    """Catches costs of another perspective, or totals that differ from those the cost engine wrote."""
    matrix = read_results(str(run_dir))
    assert matrix is not None
    result = matrix.results["gross"]
    ground_truth = GroundTruth(RunData.load(run_dir))
    sidecar = ground_truth.sidecar("lifecycle_cost_treemap_gross.png")
    totals = sidecar["perspectives"]["gross"]
    assert sidecar["drawn_perspective"] == "gross"
    assert totals["npv_in_euro"] == pytest.approx(result.total_npv_in_euro.best_estimate, rel=1e-5)
    assert totals["npv_band_width_in_euro"] == pytest.approx(result.total_npv_in_euro.maximum - result.total_npv_in_euro.minimum, rel=1e-5)
    assert totals["subsidies_npv_in_euro"] == 0.0
    assert math.isclose(sum(sidecar["npv_by_component_in_euro"].values()), totals["npv_in_euro"], rel_tol=1e-4)
    assert math.isclose(sum(sidecar["npv_by_category_in_euro"].values()), totals["npv_in_euro"], rel_tol=1e-4)
    of_all = ground_truth.sidecar("lifecycle_perspective_costs.png")
    assert (of_all["drawn_perspective"], of_all["perspective_of_the_parts"]) == (None, "gross")


@pytest.mark.base
def test_the_overview_of_the_costs_is_compared_with_the_headline_perspective(tmp_path: Path) -> None:
    """Catches the costs of the first perspective beside a chart that draws the one with subsidies."""
    house = CleanHouse.build()
    directory = house.write(tmp_path / "house")
    perspectives = [Perspective(id=name, installation_context=InstallationContext.GREENFIELD) for name in ("greenfield_gross", "greenfield_net")]
    matrix = EconomicEvaluator(CostDatabase(), EconomicParameters(price_basis_year=2026)).evaluate_matrix(CleanHouse.economics(), perspectives)
    write_lifecycle_costs_json(matrix, str(directory))
    write_cash_flow_timeline(matrix, str(directory))
    sidecar = GroundTruth(RunData.load(directory)).sidecar("overview_charts/overview_09_economics_waterfall_bubbles.png")
    assert (sidecar["drawn_perspective"], sidecar["perspective_of_the_parts"]) == ("greenfield_net", "greenfield_net")
    assert sidecar["bars_in_euro"]["Investment & financing"] == sidecar["npv_by_category_in_euro"]["INVESTMENT"] > 0.0
    lowest, highest = sidecar["range_of_the_total_in_euro"]
    assert lowest <= sidecar["perspectives"]["greenfield_net"]["npv_in_euro"] <= highest
    devices = sidecar["investment_and_further_costs_of_the_devices_in_euro"]
    assert devices and sum(investment for investment, _ in devices.values()) == pytest.approx(sidecar["bars_in_euro"]["Investment & financing"], rel=1e-3)


@pytest.mark.base
def test_without_the_cash_flows_the_costs_are_left_out_and_not_zero(run_dir: Path) -> None:
    """Catches costs of 0 EUR, or an audit that ends with an error, when the file of the cash flows is missing."""
    assert "burden_per_month_in_year_1_in_euro" in GroundTruth(RunData.load(run_dir)).sidecar("lifecycle_a_gross.png")["perspectives"]["gross"]
    (run_dir / "cash_flow_timeline.csv").unlink()
    sidecar = GroundTruth(RunData.load(run_dir)).sidecar("lifecycle_a_gross.png")
    assert sidecar["missing_inputs"] == ["cash_flow_timeline.csv"]
    assert sidecar["perspectives"] == {}
    assert "No cash_flow_timeline.csv" in sidecar["why_no_costs"]


@pytest.mark.base
def test_costs_of_an_older_hisim_are_left_out_with_the_reason(run_dir: Path) -> None:
    """Catches an audit that ends with an error at one old run, and one that calls its costs missing."""
    path = run_dir / "lifecycle_costs.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    del stored["schema_version"]
    path.write_text(json.dumps(stored), encoding="utf-8")
    sidecar = GroundTruth(RunData.load(run_dir)).sidecar("lifecycle_a_gross.png")
    assert (sidecar["missing_inputs"], sidecar["perspectives"]) == ([], {})
    assert "schema_version is None, this HiSim reads 1" in sidecar["why_no_costs"]


@pytest.mark.base
def test_a_plot_of_one_output_is_compared_with_its_column(tmp_path: Path) -> None:
    """Catches statistics of another column, and steps without a number that vanish."""
    house = CleanHouse.build()
    house.set_column("Building", "TemperatureIndoorAir", [float("nan")] + [18.0] * 8000 + [22.0] * 759)
    ground_truth = GroundTruth(RunData.load(house.write(tmp_path / "house")))
    sidecar = ground_truth.sidecar("Building/TemperatureIndoorAir/line.png")
    assert sidecar["result_columns"] == {
        "Building - TemperatureIndoorAir [Any - -]": {
            "min": 18.0, "mean": 18.3466, "p95": 22.0, "max": 22.0, "sum": 160698.0, "steps_without_a_number": 1,
        }
    }
    assert sidecar["device_sizes"]["PV"] == {"power_in_watt": 10000.0}
    unknown = ground_truth.sidecar("Building/NoSuchOutput/line.png")
    assert (unknown["missing_inputs"], unknown["result_columns"]) == (["all_results.csv: Building - NoSuchOutput"], {})


@pytest.mark.base
def test_an_overview_gets_the_columns_of_the_whole_system(tmp_path: Path) -> None:
    """Catches an output chosen because its name merely contains that of another one, and a calendar without its warm water."""
    house = CleanHouse.build()
    house.results["Household - WaterConsumption [WarmWater - L]"] = 0.5
    sidecar = GroundTruth(RunData.load(house.write(tmp_path / "house"))).sidecar("overview_05_calendar_heatmaps.png")
    assert {name.split(" [")[0] for name in sidecar["result_columns"]} == {
        "Building - TemperatureIndoorAir", "Building - SetHeatingTemperatureOfStepInCelsius", "RoomThermostat - SetHeatingTemperatureInCelsius",
        "heating-HeatPump - ThermalOutputPowerSH", "heating-HeatPump - ThermalOutputPowerDHW", "heating-HeatPump - ThermalPowerDrawnForCooling",
        "heating-HeatPump - DefrostHeatFromCircuitInWatt", "heating-HeatPump - DefrostTimeInSeconds", "Household - WaterConsumption",
        f"{House.METER} - ElectricityFromGridInWatt", f"{House.METER} - ElectricityToGridInWatt",
    }


@pytest.mark.base
def test_the_size_fields_are_fields_of_the_configurations() -> None:
    """Catches a configuration field that was renamed and would silently vanish from every sidecar."""
    configs = (
        BatteryConfig, AirConditionerConfig, GenericBoilerConfig, PVSystemConfig, HeatDistributionConfig, HeatDistributionControllerConfig,
        HeatingCurveControllerConfig, MoreAdvancedHeatPumpHPLibConfig, SimpleHotWaterStorageConfig, SolarThermalSystemConfig,
    )
    assert set(GroundTruth.SIZE_FIELDS) <= {name for config in configs for name in config.__dataclass_fields__}


@pytest.mark.base
@pytest.mark.parametrize(("value", "rounded"), [(80155.2057, 80155.2), (0.000123456789, 0.000123457), (float("nan"), None), (float("inf"), None)])
def test_a_number_is_shortened_without_losing_a_small_one(value: float, rounded: float) -> None:
    """Catches a small flow rounded to 0, and a value JSON cannot hold."""
    assert GroundTruth.rounded(value) == rounded


@pytest.mark.base
def test_the_prompt_names_every_category_and_severity() -> None:
    """Catches a category the answers are checked for and the model never heard of."""
    assert all(f"{category.value} (P" in Prompts.SYSTEM for category in DefectCategory)
    assert all(f'"{severity}"' in Prompts.SYSTEM for severity in Severity.ALL)


@pytest.mark.base
def test_an_answer_in_the_asked_form_is_read() -> None:
    """Catches a field of a defect that is lost on the way into the report."""
    assert ImageVerdict.from_json(FAIL).to_json() == FAIL
    assert ImageVerdict.from_json(PASS).to_json() == PASS
    minor = ImageDefect.from_json({**DEFECT, "severity": "P2"})
    assert ImageVerdict((minor, replace(minor, severity="P1"))).highest_severity == "P1"


@pytest.mark.base
@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ([], "list of findings"),
        ({"verdict": "pass"}, "list of findings"),
        ({**PASS, "verdict": "fail"}, "states verdict 'fail'"),
        ({**FAIL, "verdict": "pass"}, "states verdict 'pass'"),
        ({**FAIL, "highest_severity": "P1"}, "states highest_severity 'P1'"),
        ({**FAIL, "findings": ["a defect"]}, "no text for severity"),
        ({**FAIL, "findings": [{**DEFECT, "severity": "critical"}]}, "severity 'critical'"),
        ({**FAIL, "findings": [{**DEFECT, "category": "ugly"}]}, "category 'ugly'"),
        ({**FAIL, "findings": [{**DEFECT, "summary": " "}]}, "empty summary"),
        ({**FAIL, "findings": [{**DEFECT, "location": None}]}, "no text for location"),
    ],
)
def test_an_answer_in_another_form_is_refused(answer: Any, message: str) -> None:
    """Catches an answer that is bent into the form: an unknown severity that becomes a harmless one, for instance."""
    with pytest.raises(ValueError, match=message):
        ImageVerdict.from_json(answer)


@pytest.mark.base
def test_an_image_without_a_verdict_is_an_error_and_the_others_are_kept(run_dir: Path) -> None:
    """Catches a failed image that stops the others, looks like a pass, or is not asked again in the next run."""
    unknown = {**FAIL, "findings": [{**DEFECT, "severity": "critical"}]}
    answers: List[str] = [json.dumps(PASS), f"```json\n{json.dumps(FAIL)}\n```", json.dumps(PASS), "It looks good.", json.dumps(unknown)]
    with FakeJudgeServer(answers) as server:
        assert run_script(run_dir, "--base-url", server.url, "--max-retries", "0") == 1
    report = read_report(run_dir)
    assert [image["verdict"] for image in report["images"]] == ["pass", "fail", "pass", "error", "error"]
    assert "It looks good." in report["images"][3]["error"]
    assert "critical" in report["images"][4]["error"]
    assert report["images"][1]["findings"] == [DEFECT]
    assert report["images_without_family"] == ["new_chart.png"]
    assert ["chart `energy_sankeys/overall.png`" in json.dumps(request) for _, request in server.requests] == [False, True, False, False, False]

    with FakeJudgeServer([json.dumps(PASS)]) as server:
        assert run_script(run_dir, "--base-url", server.url) == 0
    assert len(server.requests) == 2
    assert read_report(run_dir)["summary"]["cache_hits"] == 3

    result = ScenarioAuditResult("house", str(run_dir), str(run_dir))
    ImageFindings.attach(result, report)
    assert [(finding.severity, finding.check_id) for finding in result.findings] == [
        ("P0", "vlm_unit_or_value_mismatch"), ("P1", "vlm_image_not_judged"), ("P1", "vlm_image_not_judged"),
    ]


@pytest.mark.base
def test_a_failed_request_is_repeated(run_dir: Path) -> None:
    """Catches an answer in the wrong form that is taken as final, and a server that is asked forever."""
    only_one = ("--include-glob", "new_chart.png", "--max-retries", "1")
    with FakeJudgeServer(["no JSON", json.dumps(PASS)]) as server:
        assert run_script(run_dir, "--base-url", server.url, *only_one) == 0
    assert len(server.requests) == 2
    with FakeJudgeServer(["busy"], status=503) as server:
        assert run_script(run_dir, "--base-url", server.url, "--model", "another", *only_one) == 1
    assert len(server.requests) == 2
    assert "no verdict after 2 attempt(s): the endpoint returned HTTP 503" in read_report(run_dir)["images"][0]["error"]


@pytest.mark.base
@pytest.mark.parametrize("change", ["image", "ground truth", "model", "prompt"])
def test_a_changed_question_is_asked_again(run_dir: Path, change: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a kept verdict on an image, a run, a model or a prompt that is no longer the one judged."""
    only_one = ("--include-glob", "new_chart.png")
    with FakeJudgeServer([json.dumps(PASS)]) as server:
        for _ in range(2):
            assert run_script(run_dir, "--base-url", server.url, *only_one) == 0
        assert len(server.requests) == 1
        if change == "image":
            (run_dir / "new_chart.png").write_bytes(b"redrawn")
        elif change == "ground truth":
            (run_dir / RunData.REALIZED_FILE).unlink()
        elif change == "prompt":
            monkeypatch.setattr(Prompts, "SYSTEM", "Look.")
        assert run_script(run_dir, "--base-url", server.url, "--model", "another" if change == "model" else "deepseek-v4.1", *only_one) == 0
    assert len(server.requests) == 2


@pytest.mark.base
def test_a_missing_file_is_named_and_the_images_are_judged(run_dir: Path) -> None:
    """Catches a missing file that stops the audit, or that passes for a house without the thing it describes."""
    for name in (RunData.REALIZED_FILE, GroundTruth.LAYOUT_FILE, "lifecycle_costs.json", RunData.RESULTS_FILE):
        (run_dir / name).unlink()
    assert run_script(run_dir, "--dry-run") == 0
    report = read_report(run_dir)
    assert set(report["missing_inputs"]) == {RunData.REALIZED_FILE, GroundTruth.LAYOUT_FILE, "lifecycle_costs.json", RunData.RESULTS_FILE}
    sankey = next(image for image in report["images"] if image["chart_family"] == ChartFamily.SANKEY_OVERALL.value)
    assert sankey["missing_inputs"] == sankey["sidecar"]["missing_inputs"] == [RunData.REALIZED_FILE, GroundTruth.LAYOUT_FILE]
    assert (sankey["sidecar"]["cooling_enabled"], sankey["sidecar"]["layout_warnings"]) == (None, None)


@pytest.mark.base
def test_a_dry_run_writes_the_requests_and_asks_nobody(run_dir: Path) -> None:
    """Catches a dry run that contacts the server, or that leaves out a part of what would be sent."""
    with FakeJudgeServer([json.dumps(PASS)]) as server:
        assert run_script(run_dir, "--dry-run", "--base-url", server.url) == 0
    assert not server.requests
    report = read_report(run_dir)
    assert [image["verdict"] for image in report["images"]] == ["dry_run"] * 5
    for image in report["images"]:
        system, user = image["payload"]["messages"]
        assert system["content"] == Prompts.SYSTEM
        assert json.dumps(image["sidecar"], sort_keys=True, ensure_ascii=False) in user["content"][0]["text"]
        assert user["content"][1]["image_url"]["url"].endswith(f"bytes of {image['image_path']}>")


@pytest.mark.base
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (("--include-glob", "nothing*"), "no PNG to audit that the patterns let through"),
        (("--concurrency", "0"), "--concurrency"),
        (("--timeout", "0"), "--timeout"),
        (("--max-retries", "-1"), "--max-retries"),
    ],
)
def test_arguments_that_judge_nothing_are_refused(run_dir: Path, arguments: List[str], message: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Catches an audit of nothing that looks like a clean one."""
    with pytest.raises(SystemExit) as stop:
        run_script(run_dir, "--dry-run", *arguments)
    assert stop.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.base
def test_a_directory_without_images_or_without_a_run_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Catches a mistyped directory, or a run whose charts were not drawn, that passes as a clean audit."""
    house = CleanHouse.build().write(tmp_path / "house")
    (tmp_path / "empty").mkdir()
    for directory, message in ((house, "holds no PNG to audit"), (tmp_path / "empty", "is no HiSim result directory")):
        with pytest.raises(SystemExit) as stop:
            run_script(directory)
        assert stop.value.code == 2
        assert message in capsys.readouterr().err

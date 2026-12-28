#!/usr/bin/env python3
"""Shows every PNG of a finished HiSim run to a vision model and collects the faults it sees.

A fault such as a clipped label or an empty panel is visible only in the picture. The model gets each image with a
sidecar: a small JSON object with the numbers of the run the image should show, its ground truth. Example::

    python scripts/audit_images_vlm.py --results-dir results/house --base-url http://localhost:8000/v1

The server is any OpenAI-compatible one with a vision model. The answers go into ``audit_vlm.json`` in the result
directory, where ``scripts/plausibility_audit.py`` finds them. ``--dry-run`` asks no server and writes the requests
instead. The exit code is 1 when an image could not be judged, 2 for arguments that do not fit or a directory without
images, 0 otherwise, also with defects found.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from enum import Enum
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# pylint: disable=wrong-import-position
from hisim.components.advanced_battery_bslib import Battery  # noqa: E402
from hisim.components.building import Building  # noqa: E402
from hisim.components.electricity_meter import ElectricityMeter  # noqa: E402
from hisim.components.heat_distribution_system import HeatDistribution  # noqa: E402
from hisim.components.heating_curve import HeatingCurveController  # noqa: E402
from hisim.components.lpg_household import LpgHousehold  # noqa: E402
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib  # noqa: E402
from hisim.components.room_thermostat import RoomThermostat  # noqa: E402
from hisim.components.simple_water_storage import SimpleDHWStorage  # noqa: E402
from hisim.components.weather import Weather  # noqa: E402
from hisim.economics.cost_overview import cost_overview_of  # noqa: E402
from hisim.economics.exports import ExportFileNames  # noqa: E402
from hisim.economics.results import EvaluationMatrix, LifecycleCostResult  # noqa: E402
from hisim.economics.serialization import read_results  # noqa: E402
from hisim.economics.timeline import CostCategory  # noqa: E402
from hisim.economics.views import monthly_burden_series  # noqa: E402
from hisim.postprocessing.energy_balance.figure.graph import GraphBuilder  # noqa: E402
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs  # noqa: E402
from hisim.postprocessing.energy_balance.figure.metrics import Metrics  # noqa: E402
from hisim.postprocessing.overview_charts.columns import ThermalGeneratorSeries  # noqa: E402
from hisim.postprocessing.overview_charts.econ_waterfall import CHART_STEM as COST_CHART_STEM  # noqa: E402
from scripts.chat_client import ChatClientError, ChatSettings, chat_payload, content_hash, read_verdicts, request_answer, strip_code_fence, write_verdicts  # noqa: E402
from scripts.plausibility_audit_lib.checks_p0 import ConsistencyChecks, is_cooling_enabled  # noqa: E402
from scripts.plausibility_audit_lib.models import Severity, flatten_kpis, load_json_optional  # noqa: E402
from scripts.plausibility_audit_lib.report import ImageFindings  # noqa: E402
from scripts.plausibility_audit_lib.run_data import RunData  # noqa: E402


class DefectCategory(str, Enum):
    """The kinds of defect the model looks for."""

    UNIT_OR_VALUE_MISMATCH = "unit_or_value_mismatch"
    PHYSICAL_VIOLATION = "physical_or_thermodynamic_violation"
    TEXT_COLLISION = "text_collision_or_clipping"
    LEGIBILITY = "contrast_or_legibility"
    LEGEND_OR_AXIS = "legend_axis_or_colormap_error"
    RAW_IDENTIFIER = "raw_identifiers_or_typos"
    EMPTY_OR_DUPLICATE = "blank_degenerate_or_duplicate"


class Verdict(str, Enum):
    """What the report says about an image."""

    PASS = "pass"
    FAIL = "fail"
    #: The model gave no answer, or none in the asked form.
    ERROR = "error"
    #: The image was listed and not shown to a model.
    DRY_RUN = ImageFindings.DRY_RUN


class Prompts:
    """What the model is told."""

    SYSTEM: ClassVar[str] = """You are an adversarial building-energy physicist and scientific-chart QA reviewer.
Do NOT rubber-stamp charts as "looks good". Compare every visible number, unit, label, legend, and physical pattern in the image
against the provided ground-truth JSON sidecar and physical laws (1st/2nd law of thermodynamics, building comfort, hydronic limits).

Check all 7 categories strictly:
1. unit_or_value_mismatch (P0): Displayed numbers/units contradict ground-truth sidecar (e.g. 1,000x W<->kW error, wrong sign, wrong perspective).
2. physical_or_thermodynamic_violation (P0/P1): COP < 1 when running, active cooling curves when cooling_enabled is false,
   indoor air < 17 °C, underfloor heating above its design limit, Year-0 operating reserve, negative standby loss mismatch.
3. text_collision_or_clipping (P1): Labels overlapping ribbons, curves, bars, other text, or clipped at panel borders.
4. contrast_or_legibility (P1): Dark text on dark cells/bars, unreadable tiny fonts, missing labels on large treemap tiles.
5. legend_axis_or_colormap_error (P1): Unexplained visual marks/ticks, sequential colormap on signed +/- data,
   wrong axis unit (e.g. Timesteps on binary 0/1), misleading axis scale.
6. raw_identifiers_or_typos (P1/P2): Raw Python field names (HeatLossInWatt, battery-battery-Battery) or spelling typos (self-suffiency).
7. blank_degenerate_or_duplicate (P1/P2): >80% empty plot, degenerate [X | X] bands, identical left/right panels, or flat-zero series plotted without reason.

How to read the sidecar: the result_columns are statistics over every step of the run, standstill included. Names end in
their unit or carry it in brackets. Costs are positive, income is negative. What missing_inputs lists is not in the
sidecar; that a number is absent from the sidecar is no defect of the image.

Return ONLY valid JSON matching this exact schema (no prose outside JSON):
{
  "verdict": "pass" | "fail",
  "highest_severity": "none" | "P2" | "P1" | "P0",
  "findings": [
    {
      "severity": "P0" | "P1" | "P2",
      "category": "<one of the 7 categories above>",
      "summary": "<concise defect statement>",
      "quoted_text": "<exact text visible in image if applicable, else empty string>",
      "expected_vs_observed": "<sidecar ground truth vs image observation>",
      "location": "<panel or visual region>"
    }
  ]
}
The verdict is "fail" exactly when there is a finding, and highest_severity is that of the worst finding."""
    USER: ClassVar[str] = (
        "Audit the scientific simulation chart `{image}`.\n"
        "Ground-truth sidecar JSON (authoritative simulation data):\n```json\n{sidecar}\n```\n"
        "Inspect every label, number, unit, colorbar, axis, legend, and physical behavior in the image. "
        "Return ONLY the strict JSON verdict object."
    )

    @classmethod
    def version(cls) -> str:
        """Return a short hash of the prompts: a reworded prompt asks again, and nobody has to count a version up."""
        return content_hash([cls.SYSTEM.encode("utf-8"), cls.USER.encode("utf-8")])[:12]


@dataclass(frozen=True)
class ImageDefect:
    """One defect the model names in an image.

    Attributes:
        severity: One of :attr:`Severity.ALL`.
        category: The value of a :class:`DefectCategory`.
        summary: The defect in one sentence.
        quoted_text: The text of the image it is about, or empty.
        expected_vs_observed: What the sidecar says and what the image shows.
        location: Where in the image it is.
    """

    severity: str
    category: str
    summary: str
    quoted_text: str
    expected_vs_observed: str
    location: str

    @classmethod
    def from_json(cls, item: Any) -> "ImageDefect":
        """Return the defect of one entry of the model's list; keys the form does not have are left out.

        Raises:
            ValueError: If a field is missing or no text, the severity or the category is an unknown one, or the
                summary is empty.
        """
        names = tuple(cls.__dataclass_fields__)
        texts: Dict[str, Any] = {name: item.get(name) for name in names} if isinstance(item, dict) else {}
        wrong = [name for name in names if not isinstance(texts.get(name), str)]
        if wrong:
            raise ValueError(f"a finding has no text for {', '.join(wrong)}")
        defect = cls(**texts)
        if defect.severity not in Severity.ALL:
            raise ValueError(f"a finding has the severity {defect.severity!r}, not one of {', '.join(Severity.ALL)}")
        if defect.category not in {category.value for category in DefectCategory}:
            raise ValueError(f"a finding has the unknown category {defect.category!r}")
        if not defect.summary.strip():
            raise ValueError("a finding has an empty summary")
        return defect


@dataclass(frozen=True)
class ImageVerdict:
    """The model's judgement of one image: its defects, none of them for a sound image."""

    #: The highest severity of an image without a defect.
    NO_SEVERITY: ClassVar[str] = "none"

    findings: Tuple[ImageDefect, ...]

    @property
    def highest_severity(self) -> str:
        """The severity of the worst defect."""
        return min((defect.severity for defect in self.findings), key=Severity.ALL.index, default=self.NO_SEVERITY)

    def to_json(self) -> Dict[str, Any]:
        """Return the verdict in the form the model is asked for."""
        return {
            "verdict": (Verdict.FAIL if self.findings else Verdict.PASS).value,
            "highest_severity": self.highest_severity,
            "findings": [asdict(defect) for defect in self.findings],
        }

    @classmethod
    def from_json(cls, document: Any) -> "ImageVerdict":
        """Return the verdict of a parsed answer.

        Raises:
            ValueError: If the answer does not have the asked form, or its verdict or highest severity contradicts its
                findings: such an answer says nothing reliable about the image.
        """
        findings = document.get("findings") if isinstance(document, dict) else None
        if not isinstance(findings, list):
            raise ValueError("the answer is no JSON object with a list of findings")
        verdict = cls(tuple(ImageDefect.from_json(item) for item in findings))
        for name in ("verdict", "highest_severity"):
            stated, expected = document.get(name), verdict.to_json()[name]
            if stated != expected:
                raise ValueError(f"the answer states {name} {stated!r}, its {len(findings)} finding(s) mean {expected!r}")
        return verdict


class ChartFamily(str, Enum):
    """The groups of images that share a kind of ground truth."""

    SANKEY_OVERALL = "sankey_overall"
    LIFECYCLE = "lifecycle"
    SYSTEM_OVERVIEW = "system_overview"
    #: One output of one component, drawn as ``<component>/<output>/<plot>.png``.
    PER_OUTPUT = "per_output"
    #: None of the others: a chart nobody wrote a sidecar for yet.
    NONE = "none"

    @classmethod
    def of(cls, image: str) -> "ChartFamily":
        """Return the family of an image by its path below the result directory, written with slashes."""
        path = PurePosixPath(image)
        if path.name == "overall.png":
            return cls.SANKEY_OVERALL
        if path.name.startswith(("lifecycle_", "cost_audit_", COST_CHART_STEM)):
            return cls.LIFECYCLE
        if path.name.startswith("overview_"):
            return cls.SYSTEM_OVERVIEW
        return cls.PER_OUTPUT if len(path.parts) == 3 else cls.NONE


class GroundTruth:
    """The numbers of one run its images are compared with, by image.

    Example: ``GroundTruth(RunData.load(directory)).sidecar("energy_sankeys/overall.png")``.
    """

    LAYOUT_FILE: ClassVar[str] = "energy_sankeys/overall.layout.json"
    #: The files behind the sidecar of each family.
    INPUT_FILES: ClassVar[Mapping[ChartFamily, Tuple[str, ...]]] = {
        ChartFamily.SANKEY_OVERALL: (RunData.KPI_FILE, RunData.BALANCE_FILE, RunData.REALIZED_FILE, SankeyInputs.VIEW_PATHS[0], LAYOUT_FILE),
        ChartFamily.LIFECYCLE: (ExportFileNames.LIFECYCLE_COSTS_FILE_NAME, ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME),
        ChartFamily.SYSTEM_OVERVIEW: (RunData.REALIZED_FILE, RunData.RESULTS_FILE),
        ChartFamily.PER_OUTPUT: (RunData.REALIZED_FILE, RunData.RESULTS_FILE),
        ChartFamily.NONE: (RunData.REALIZED_FILE, RunData.RESULTS_FILE),
    }
    #: The KPIs the overall Sankey prints.
    SANKEY_KPIS: ClassVar[Tuple[str, ...]] = tuple(
        [kpi_name for _, kpi_name, _ in ConsistencyChecks.PEAKS] + [kpi_name for kpi_name, _ in (*Metrics.GRID_KPIS, *Metrics.RATE_KPIS)]
    )
    #: The configuration fields that say how large a device is and what temperatures it is built for.
    SIZE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "heating_load_of_building_in_watt", "heating_system", "cooling_enabled",
        "emitter_design_supply_temperature_in_celsius", "emitter_design_return_temperature_in_celsius",
        "set_thermal_output_power_in_watt", "heating_rod_rated_electrical_power_in_watt", "maximal_thermal_power_in_watt",
        "cooling_points", "power_in_watt", "area_m2", "custom_battery_capacity_generic_in_kilowatt_hour",
        "volume_heating_water_storage_in_liter", "heat_transfer_coefficient_in_watt_per_m2_per_kelvin",
    )
    #: The outputs behind the charts of the whole system.
    OVERVIEW_OUTPUTS: ClassVar[Tuple[str, ...]] = (
        Building.TemperatureIndoorAir, Building.TemperatureInternalSurface, Building.SetHeatingTemperatureOfStepInCelsius, RoomThermostat.SetHeatingTemperatureInCelsius,
        Weather.TemperatureOutside, HeatingCurveController.HeatingSeason,
        MoreAdvancedHeatPumpHPLib.COP, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerTotal,
        MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH, MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW,
        MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling,
        MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt, MoreAdvancedHeatPumpHPLib.DefrostTimeInSeconds,
        *ThermalGeneratorSeries.SPACE_HEATING_OUTPUTS, *ThermalGeneratorSeries.HOT_WATER_OUTPUTS,
        *ThermalGeneratorSeries.UNDIVIDED_OUTPUTS, *ThermalGeneratorSeries.SIMPLE_HEAT_PUMP_OUTPUTS,
        HeatDistribution.EffectiveSupplyTemperatureInCelsius, HeatDistribution.WaterTemperatureOutput, HeatDistribution.HeatDrawnForCoolingInWatt,
        SimpleDHWStorage.WaterTemperatureAtEndOfStepInCelsius, SimpleDHWStorage.ThermalEnergyUnmetDHWInWattHour, Battery.StateOfCharge,
        ElectricityMeter.ElectricityFromGridInWatt, ElectricityMeter.ElectricityToGridInWatt, LpgHousehold.WaterConsumption,
    )
    #: Digits of a number in a sidecar: more than a chart prints, and few enough to keep the request small.
    SIGNIFICANT_DIGITS: ClassVar[int] = 6

    def __init__(self, run: RunData) -> None:
        """Take the files of the run; what an image needs of them is worked out when it is asked for."""
        self.run = run
        self._statistics: Dict[str, Dict[str, Any]] = {}

    def sidecar(self, image: str) -> Dict[str, Any]:
        """Return the ground truth of an image as a JSON-compatible object.

        Args:
            image: The path of the image below the result directory, written with slashes.

        Returns:
            The family of the image, the files of the run its ground truth lacks (``missing_inputs``), and the numbers.
        """
        family = ChartFamily.of(image)
        missing = [name for name in self.INPUT_FILES[family] if not Path(self.run.path(name)).is_file()]
        if family is ChartFamily.SANKEY_OVERALL:
            numbers = self._of_sankey()
        elif family is ChartFamily.LIFECYCLE:
            numbers = self._of_lifecycle(image)
        else:
            outputs = [key for key in self.run.columns if key[1] in self.OVERVIEW_OUTPUTS]
            if family is ChartFamily.PER_OUTPUT:
                component, output, _ = PurePosixPath(image).parts
                outputs = [(component, output)]
                if self.run.results is not None and (component, output) not in self.run.columns:
                    missing.append(f"{RunData.RESULTS_FILE}: {component} - {output}")
                    outputs = []
            numbers = self._of_outputs(outputs if self.run.results is not None else [])
        return {"image": image, "chart_family": family.value, "missing_inputs": missing, **numbers}

    @classmethod
    def rounded(cls, value: float) -> Optional[float]:
        """Return a number with :attr:`SIGNIFICANT_DIGITS` digits, or None for one that is not finite, which JSON cannot hold."""
        return float(f"{value:.{cls.SIGNIFICANT_DIGITS}g}") if math.isfinite(value) else None

    @cached_property
    def _cooling_enabled(self) -> Optional[bool]:
        """Whether the house cools; None when the run does not record its components."""
        return None if self.run.realized is None else is_cooling_enabled(self.run.realized)

    @cached_property
    def _figure_metrics(self) -> Dict[str, Dict[str, Optional[float]]]:
        """The seasonal performance factor, the battery's round trip and the like, by component, as the Sankey defines them.

        The KPIs of the same names count differently: that of the heat pump leaves out the hot water. A figure per year
        is left out of a run shorter than a year, and scaled to one year for a longer one.
        """
        if self.run.balance is None or not (self.run.results_dir / SankeyInputs.VIEW_PATHS[0]).is_file():
            return {}
        inputs = SankeyInputs.from_result_directory(self.run.results_dir)
        graph = GraphBuilder.build(inputs)
        metrics: Dict[str, Dict[str, Optional[float]]] = {}
        for node in graph.nodes:
            for metric, value in Metrics.node_metric_values(graph, node, inputs).items():
                is_annual = metric in Metrics.ANNUAL_METRICS
                if not is_annual or self.run.is_full_year:
                    stated = Metrics.per_year(value, inputs.run_hours) if is_annual else value
                    metrics.setdefault(node.name, {})[metric] = self.rounded(stated)
        return metrics

    def _of_sankey(self) -> Dict[str, Any]:
        """Return the numbers and warnings the overall Sankey prints."""
        layout = load_json_optional(self.run.results_dir / self.LAYOUT_FILE)
        return {
            "cooling_enabled": self._cooling_enabled,
            "balance_verdict": None if self.run.balance is None else self.run.balance["verdict"],
            "kpis": {
                f"{key} [{unit}]": self.rounded(value)
                for key, (value, unit, _tag, name) in flatten_kpis(self.run.raw_kpis).items()
                if name in self.SANKEY_KPIS and value is not None
            },
            "component_metrics": self._figure_metrics,
            "layout_warnings": None if layout is None else layout["warnings"],
        }

    @cached_property
    def _costs(self) -> Optional[EvaluationMatrix]:
        """The lifecycle costs of the run by perspective; None when it wrote none."""
        return read_results(str(self.run.results_dir))

    def _of_lifecycle(self, image: str) -> Dict[str, Any]:
        """Return the totals of every perspective, and the parts of the one the chart draws.

        A perspective is one way to count the costs, ``operating`` for instance, and the last part of the file name. A
        chart of all perspectives gets the parts of the first, which the cost audit is made for. The overview chart of the
        costs draws the headline perspective without naming it in its file name, and sums the categories to bars, so its bars
        and devices are there as well.
        """
        results = {} if self._costs is None else self._costs.results
        if self._costs is None or not results:
            return {"perspectives": {}}
        stem = PurePosixPath(image).stem
        overview = cost_overview_of(self._costs) if stem == COST_CHART_STEM else None
        drawn: Optional[str]
        chart: Dict[str, Any] = {}
        if overview is not None:
            total = overview.npv_in_euro
            drawn = overview.perspective
            chart = {
                "bars_in_euro": {part.name: self.rounded(part.npv_in_euro) for part in overview.parts},
                "range_of_the_total_in_euro": [self.rounded(total.minimum), self.rounded(total.maximum)],
                "investment_and_further_costs_of_the_devices_in_euro": {
                    device.name: [self.rounded(device.investment_npv_in_euro), self.rounded(device.further_npv_in_euro)] for device in overview.devices
                },
            }
        else:
            drawn = max((perspective for perspective in results if stem.endswith(f"_{perspective}")), key=len, default=None)
        detailed = drawn or next(iter(results))
        return {
            **chart,
            "drawn_perspective": drawn,
            "perspectives": {perspective: self._cost_totals(result) for perspective, result in results.items()},
            "perspective_of_the_parts": detailed,
            "npv_by_category_in_euro": {
                category.value: self.rounded(value.best_estimate) for category, value in results[detailed].npv_by_category.items()
            },
            "npv_by_component_in_euro": {
                subject: self.rounded(value.best_estimate) for subject, value in results[detailed].npv_by_component.items()
            },
        }

    def _cost_totals(self, result: LifecycleCostResult) -> Dict[str, Optional[float]]:
        """Return the headline costs of one perspective; without the cash-flow file the burden of year 1 is left out."""
        npv, subsidies = result.total_npv_in_euro, result.npv_by_category.get(CostCategory.SUBSIDY)
        totals = {
            "npv_in_euro": npv.best_estimate,
            "npv_band_width_in_euro": npv.maximum - npv.minimum,
            "equivalent_annual_cost_in_euro": result.equivalent_annual_cost_in_euro.best_estimate,
            "subsidies_npv_in_euro": 0.0 if subsidies is None else subsidies.best_estimate,
        }
        if (self.run.results_dir / ExportFileNames.CASH_FLOW_TIMELINE_FILE_NAME).is_file():
            burden = monthly_burden_series(result)
            totals["burden_per_month_in_year_1_in_euro"] = burden.series[1].best_estimate
            totals["replacement_reserve_per_month_in_euro"] = burden.replacement_reserve_per_month
        return {name: self.rounded(value) for name, value in totals.items()}

    def _of_outputs(self, outputs: Sequence[Tuple[str, str]]) -> Dict[str, Any]:
        """Return the sizes of the devices and the statistics of some outputs, each given by component and name."""
        sizes = {
            name: {
                field: self.rounded(value) if isinstance(value, float) else value
                for field in self.SIZE_FIELDS
                if (value := self.run.config(name).get(field)) is not None
            }
            for name in self.run.components
        }
        return {
            "cooling_enabled": self._cooling_enabled,
            "device_sizes": {name: fields for name, fields in sizes.items() if fields},
            "result_columns": {self.run.columns[key]: self._statistics_of(key) for key in outputs},
        }

    def _statistics_of(self, output: Tuple[str, str]) -> Dict[str, Any]:
        """Return the smallest, mean, 95th percentile, largest and summed value of an output, which several plots share.

        Steps without a finite number are left out of them and counted beside them.
        """
        column = self.run.columns[output]
        if column not in self._statistics:
            values = self.run.series(*output)
            finite = values[values.map(math.isfinite)]
            statistics = {"min": finite.min(), "mean": finite.mean(), "p95": finite.quantile(0.95), "max": finite.max(), "sum": finite.sum()}
            self._statistics[column] = {name: self.rounded(float(value)) for name, value in statistics.items()}
            if len(finite) < len(values):
                self._statistics[column]["steps_without_a_number"] = len(values) - len(finite)
        return self._statistics[column]


@dataclass(frozen=True)
class ImageAuditor:
    """Judges images with a vision model and writes one entry of the report for each.

    Attributes:
        settings: The model.
        cache_dir: Holds one file per judged image, by the hash of all the model was given; several runs may share it.
        timeout_in_seconds: How long the server may stay silent, in s.
        max_retries: How often a failed request is repeated.
        is_dry_run: Whether the request is written into the report instead of sent.
    """

    #: The pause before the first repetition, in s; each further one is longer by as much.
    PAUSE_IN_SECONDS: ClassVar[float] = 0.5

    settings: ChatSettings
    cache_dir: Path
    timeout_in_seconds: float
    max_retries: int
    is_dry_run: bool

    def judge(self, path: Path, sidecar: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the report's entry of an image: its verdict, or the cause why there is none.

        Args:
            path: The PNG file.
            sidecar: Its ground truth, from :meth:`GroundTruth.sidecar`.

        Returns:
            The JSON-compatible entry. ``cache_hit`` says that the verdict was kept from an earlier run.
        """
        image_bytes = path.read_bytes()
        sidecar_json = json.dumps(sidecar, sort_keys=True, ensure_ascii=False, allow_nan=False)
        key = content_hash([image_bytes, *(text.encode("utf-8") for text in (sidecar_json, Prompts.version(), self.settings.model))])
        entry = {
            "image_path": sidecar["image"], "chart_family": sidecar["chart_family"], "missing_inputs": sidecar["missing_inputs"],
            "sha256": key, "cache_hit": False, "highest_severity": None, "findings": [],
        }
        user_prompt = Prompts.USER.format(image=sidecar["image"], sidecar=sidecar_json)
        payload = chat_payload(self.settings, system_prompt=Prompts.SYSTEM, user_prompt=user_prompt, png_image=image_bytes)
        if self.is_dry_run:
            image_part = payload["messages"][1]["content"][1]["image_url"]
            image_part["url"] = f"data:image/png;base64,<{len(image_bytes)} bytes of {sidecar['image']}>"
            return {**entry, "verdict": Verdict.DRY_RUN.value, "sidecar": dict(sidecar), "payload": payload}
        cache_file = self.cache_dir / f"{key}.json"
        try:
            kept = read_verdicts(cache_file)
            verdict = ImageVerdict.from_json(kept.get(key)) if kept else self._ask(payload)
        except (ChatClientError, ValueError) as error:
            return {**entry, "verdict": Verdict.ERROR.value, "error": str(error)}
        if not kept:
            write_verdicts(cache_file, {key: verdict.to_json()})
        return {**entry, **verdict.to_json(), "cache_hit": bool(kept)}

    def _ask(self, payload: Mapping[str, Any]) -> ImageVerdict:
        """Return the model's verdict, asking again after a failed request or an answer in the wrong form.

        Raises:
            ChatClientError: If the last attempt failed too; the message ends with the answer when there was one.
        """
        attempt = 0
        while True:
            answer = ""
            try:
                answer = request_answer(self.settings, payload, timeout_in_seconds=self.timeout_in_seconds)
                return ImageVerdict.from_json(json.loads(strip_code_fence(answer)))
            except (ChatClientError, ValueError) as error:
                attempt += 1
                if attempt > self.max_retries:
                    said = f"; the model answered: {answer}" if answer else ""
                    raise ChatClientError(f"no verdict after {attempt} attempt(s): {error}{said}") from error
            time.sleep(self.PAUSE_IN_SECONDS * attempt)


def discover_pngs(results_dir: Path, *, include_globs: Sequence[str] = (), exclude_globs: Sequence[str] = ()) -> List[str]:
    """Return every PNG below a directory, sorted, as its path below it written with slashes.

    Args:
        results_dir: The directory.
        include_globs: Keep only images whose path or file name matches one of these patterns; empty keeps all.
        exclude_globs: Leave out images whose path or file name matches one of these patterns.

    Returns:
        The images.
    """

    def matches(image: str, patterns: Sequence[str]) -> bool:
        """Return whether the path or the file name of an image matches one of the patterns."""
        return any(fnmatch.fnmatch(text, pattern) for text in (image, PurePosixPath(image).name) for pattern in patterns)

    images = sorted(path.relative_to(results_dir).as_posix() for path in results_dir.rglob("*.png") if path.is_file())
    return [image for image in images if (not include_globs or matches(image, include_globs)) and not matches(image, exclude_globs)]


def audit_images(run: RunData, images: Sequence[str], auditor: ImageAuditor, concurrency: int) -> Dict[str, Any]:
    """Judge images of a run and return the report, the content of ``audit_vlm.json``.

    Args:
        run: The files of the run.
        images: The images, from :func:`discover_pngs`.
        auditor: Judges one image.
        concurrency: How many images are judged at the same time.

    Returns:
        The report. ``images`` keeps the order of ``images``; ``images_without_family`` lists the charts that have no
        ground truth of their own, and ``missing_inputs`` all that any sidecar lacks.
    """
    started = time.perf_counter()
    ground_truth = GroundTruth(run)
    sidecars = [ground_truth.sidecar(image) for image in images]
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        entries = list(pool.map(auditor.judge, [run.results_dir / image for image in images], sidecars))
    verdicts = Counter(entry["verdict"] for entry in entries)
    return {
        "schema_version": 1,
        "prompt_version": Prompts.version(),
        "model": auditor.settings.model,
        "url": auditor.settings.url,
        "results_dir": str(run.results_dir),
        "elapsed_seconds": round(time.perf_counter() - started, 4),
        "summary": {
            "total_images": len(entries),
            **{verdict.value: verdicts[verdict.value] for verdict in Verdict},
            "cache_hits": sum(entry["cache_hit"] for entry in entries),
            "chart_families": dict(Counter(entry["chart_family"] for entry in entries)),
        },
        "missing_inputs": sorted({name for entry in entries for name in entry["missing_inputs"]}),
        "images_without_family": [entry["image_path"] for entry in entries if entry["chart_family"] == ChartFamily.NONE.value],
        "images": entries,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """Return the parser of the command line."""
    parser = argparse.ArgumentParser(description="Show every PNG of a HiSim result directory to a vision model and collect the faults it sees.")
    parser.add_argument("--results-dir", type=Path, required=True, help="finished result directory")
    parser.add_argument("--csv-dir", type=Path, help="where all_results.csv lies, when it is not in the result directory")
    parser.add_argument("--base-url", default="http://localhost:8000/v1", help="address of the OpenAI-compatible server (default: %(default)s)")
    parser.add_argument("--model", default="deepseek-v4.1", help="name of the vision model on the server (default: %(default)s)")
    parser.add_argument("--api-key", default="EMPTY", help="key of the server (default: %(default)s)")
    parser.add_argument("--max-tokens", type=int, default=16384, help="longest answer in tokens, reasoning included (default: %(default)s)")
    parser.add_argument("--concurrency", type=int, default=4, help="requests at the same time (default: %(default)s)")
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/vlm_audit"), help="keeps the verdicts (default: %(default)s)")
    parser.add_argument("--out", type=Path, help=f"report to write (default: {ImageFindings.FILE_NAME} in the result directory)")
    parser.add_argument("--dry-run", action="store_true", help="write sidecars and requests, without the image bytes, and ask no server")
    parser.add_argument("--include-glob", action="append", default=[], help="judge only images whose path or name matches; may be repeated")
    parser.add_argument("--exclude-glob", action="append", default=[], help="leave out images whose path or name matches; may be repeated")
    parser.add_argument("--timeout", type=float, default=120.0, help="time limit of a request in s (default: %(default)s)")
    parser.add_argument("--max-retries", type=int, default=2, help="repetitions of a failed request (default: %(default)s)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Judge the images, write the report and return the exit code, 1 when an image has no verdict."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.concurrency < 1 or args.max_tokens < 1 or args.max_retries < 0 or not 0 < args.timeout < math.inf:
        parser.error("--concurrency and --max-tokens must be at least 1, --max-retries at least 0 and --timeout above 0")
    try:
        run = RunData.load(args.results_dir.resolve(), args.csv_dir.resolve() if args.csv_dir else None)
    except ValueError as error:
        parser.error(str(error))
    images = discover_pngs(run.results_dir, include_globs=args.include_glob, exclude_globs=args.exclude_glob)
    if not images:
        parser.error(f"{run.results_dir} holds no PNG to audit" + (" that the patterns let through" if args.include_glob or args.exclude_glob else ""))

    settings = ChatSettings(
        url=ChatSettings.chat_completions_url(args.base_url), model=args.model, api_key=args.api_key,
        temperature=0.0, top_p=1.0, max_tokens=args.max_tokens,
    )
    auditor = ImageAuditor(settings, args.cache_dir, timeout_in_seconds=args.timeout, max_retries=args.max_retries, is_dry_run=args.dry_run)
    report = audit_images(run, images, auditor, args.concurrency)
    out = args.out or run.results_dir / ImageFindings.FILE_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    summary = report["summary"]
    print(f"{summary['total_images']} image(s): " + ", ".join(f"{summary[verdict.value]} {verdict.value}" for verdict in Verdict))
    print(f"  {summary['cache_hits']} verdict(s) kept from earlier runs, {len(report['images_without_family'])} image(s) without a ground truth of their own")
    print(f"  {out}")
    return 1 if summary[Verdict.ERROR.value] else 0


if __name__ == "__main__":
    raise SystemExit(main())

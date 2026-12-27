"""End-to-end RenoVisor stage-to-stage device exchange tests through `python -m hisim.economics staged`.

Pins all four scenarios of hisim-pv-stage-against-stage-7c1e from real translated RenoVisor requests (Ireland):
1. Air-source heat pump in stage 1 exchanged for ground-source heat pump in stage 2 -> both paid in full.
2. Battery 5 kWh / 2,500 W in stage 1 exchanged for 5 kWh / 5,000 W in stage 2 -> both paid in full.
3. PV south 3 kWp (50 %) in stage 1 exchanged for 3 kWp or 3.5 kWp (25 %) in stage 2 -> full second array paid.
4. Building's existing south PV array taken down in stage 1 and re-added in stage 2 -> paid again (Option A).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Sequence, Tuple

import pytest

from hisim.economics.__main__ import main as economics_main
from hisim.economics.bridge import _merge_context
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants
from hisim.economics.serialization import write_inputs
from hisim.economics.staged_cli import StagedCli
from hisim.loadtypes import ComponentType
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import EconomicsStageRecords, RealizedTwin
from hisim.renovisor.roles import ComposedNames
from hisim.renovisor.translate import TranslatedSystem
from tests.renovisor.test_pv_per_array import Roof
from tests.renovisor.test_translate import translate

pytestmark = pytest.mark.base


class StagedRenovisorPlan:
    """Translates real RenoVisor requests into stage directories and prices them with `staged`."""

    PRICE_RISE_PER_YEAR = 1.02
    COUNTRY = "IE"
    PRICE_BASIS_YEAR = 2026

    @classmethod
    def write_stage(cls, directory: Path, translated: TranslatedSystem) -> None:
        """Write `economic_inputs.json` and `mapping_report.json` (with v3 `economics_stage`) for one stage."""
        directory.mkdir(parents=True, exist_ok=True)
        twin = RealizedTwin.of(translated.model)
        cost_facts: List[SubjectCostFacts] = []
        for name, _class_name, _config in twin.components:
            facts = twin.facts_of_component(name)
            if facts is not None:
                cost_facts.append(SubjectCostFacts(name, facts))
        inputs = EvaluationInputs(
            simulation_year=cls.PRICE_BASIS_YEAR,
            simulated_period_fraction=1.0,
            cost_facts=cost_facts,
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=4000.0)],
        )
        assert translated.economic_context is not None
        _merge_context(inputs, translated.economic_context)
        write_inputs(inputs, str(directory), country=cls.COUNTRY, price_basis_year=cls.PRICE_BASIS_YEAR)
        report = EconomicsStageRecords.completed(translated.report.to_json())
        (directory / StagedCli.MAPPING_REPORT_FILE_NAME).write_text(json.dumps(report), encoding="utf-8")

    @classmethod
    def price(cls, tmp_path: Path, stages: Sequence[Tuple[int, Mapping[str, Any]]]) -> Dict[str, Any]:
        """Translate each `(from_year, request_document)` stage, run `staged`, and return `economics_result.json`."""
        arguments: List[str] = ["staged", "--perspective", "brownfield_net", "--out", str(tmp_path / "plan" / "economics_result.json")]
        for index, (from_year, document) in enumerate(stages):
            stage_dir = tmp_path / f"stage{index}"
            cls.write_stage(stage_dir, translate(copy.deepcopy(dict(document))))
            arguments += ["--stage", f"{stage_dir}:{from_year}:stage {index}"]
        parameters_path = tmp_path / "parameters.json"
        parameters_path.write_text(
            json.dumps({
                "horizon_years": 20,
                "interest_rate": 0.03,
                "perspective_id": "brownfield_net",
                "financing": {"kind": "cash"},
                "subsidy_mode": "none",
            }),
            encoding="utf-8",
        )
        assert economics_main([*arguments, "--parameters", str(parameters_path)]) == 0
        result: Dict[str, Any] = json.loads((tmp_path / "plan" / "economics_result.json").read_text(encoding="utf-8"))
        return result

    @staticmethod
    def request_with_measures(measures: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        """Return the vendored Irish mockup request with the given package measures."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = [copy.deepcopy(dict(measure)) for measure in measures]
        return document

    @staticmethod
    def rows_by_subject(document: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Return the plan's `by_subject` rows keyed by subject name."""
        return {row["subject"]: row for row in document["plan"]["by_subject"]}


class TestHeatPumpExchange:
    """Scenario 1: air-source heat pump in stage 1 exchanged for ground-source heat pump in stage 2."""

    def test_ground_source_heat_pump_in_stage_2_is_paid_again(self, tmp_path: Path) -> None:
        """Exchanging air-source HP for ground-source HP at the same size books a full second purchase in stage 2."""
        baseline = StagedRenovisorPlan.request_with_measures([])
        stage1 = StagedRenovisorPlan.request_with_measures([{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}])
        stage2 = StagedRenovisorPlan.request_with_measures([{"id": "heating_system", "options": {"type_of_system": "ground_source_heat_pump"}}])

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (0, stage1), (5, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)

        ashp = rows["heating-HeatPump"]
        gshp = rows["heating-HeatPump#exchange_stage2"]
        ashp_cost = ashp["investment_by_stage"][0]["investment_in_euro"]["best"]
        gshp_cost = gshp["investment_by_stage"][0]["investment_in_euro"]["best"]
        assert [part["stage"] for part in ashp["investment_by_stage"]] == [1]
        assert [part["stage"] for part in gshp["investment_by_stage"]] == [2]
        assert ashp_cost > 0.0
        assert gshp_cost == pytest.approx(ashp_cost * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**5, rel=1e-6)
        assert ashp["residual_value_in_euro"]["best"] == 0.0
        assert gshp["residual_value_in_euro"]["best"] < 0.0
        assert "ground-source" in str(gshp["note"])

    def test_unchanged_air_source_heat_pump_in_stage_2_is_not_paid_again(self, tmp_path: Path) -> None:
        """Repeating the same air-source HP in stage 2 beside a new measure keeps it without charging a second time."""
        baseline = StagedRenovisorPlan.request_with_measures([])
        ashp_measure = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}
        stage1 = StagedRenovisorPlan.request_with_measures([ashp_measure])
        stage2 = StagedRenovisorPlan.request_with_measures([ashp_measure, {"id": "temperature_setpoints", "options": {}}])

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (0, stage1), (5, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)

        assert "heating-HeatPump" in rows
        assert "heating-HeatPump#exchange_stage2" not in rows
        assert [part["stage"] for part in rows["heating-HeatPump"]["investment_by_stage"]] == [1]


class TestBatteryExchange:
    """Scenario 2: battery 5 kWh / 2,500 W in stage 1 exchanged for 5 kWh / 5,000 W in stage 2."""

    def test_battery_with_different_power_in_stage_2_is_paid_again(self, tmp_path: Path) -> None:
        """Exchanging a 5 kWh / 2,500 W battery for a 5 kWh / 5,000 W battery books a full second purchase."""
        baseline = StagedRenovisorPlan.request_with_measures([])
        stage1 = StagedRenovisorPlan.request_with_measures([{"id": "battery_system", "options": {"capacity_in_kwh": 5, "power_in_watt": 2500}}])
        stage2 = StagedRenovisorPlan.request_with_measures([{"id": "battery_system", "options": {"capacity_in_kwh": 5, "power_in_watt": 5000}}])

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (0, stage1), (5, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)

        battery = ComposedNames.SHARED.battery
        first = rows[battery]
        second = rows[f"{battery}#exchange_stage2"]
        first_cost = first["investment_by_stage"][0]["investment_in_euro"]["best"]
        second_cost = second["investment_by_stage"][0]["investment_in_euro"]["best"]
        assert [part["stage"] for part in first["investment_by_stage"]] == [1]
        assert [part["stage"] for part in second["investment_by_stage"]] == [2]
        assert first_cost > 0.0
        assert second_cost == pytest.approx(first_cost * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**5, rel=1e-6)

    def test_unchanged_battery_in_stage_2_is_not_paid_again(self, tmp_path: Path) -> None:
        """Repeating the same 5 kWh / 2,500 W battery in stage 2 does not charge it again."""
        baseline = StagedRenovisorPlan.request_with_measures([])
        battery_measure = {"id": "battery_system", "options": {"capacity_in_kwh": 5, "power_in_watt": 2500}}
        stage1 = StagedRenovisorPlan.request_with_measures([battery_measure])
        stage2 = StagedRenovisorPlan.request_with_measures([battery_measure, {"id": "temperature_setpoints", "options": {}}])

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (0, stage1), (5, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)
        battery = ComposedNames.SHARED.battery

        assert battery in rows
        assert f"{battery}#exchange_stage2" not in rows
        assert [part["stage"] for part in rows[battery]["investment_by_stage"]] == [1]


class TestPvArrayExchangesAndReaddition:
    """Scenarios 3 and 4 through `staged`: replaced modules on smaller roof share, and removed-then-re-added array."""

    BAND: ClassVar[Dict[str, Any]] = {**Roof.BAND, "min_in_euro_per_kwp": 1200, "max_in_euro_per_kwp": 1200}

    @pytest.mark.parametrize("stage2_power_in_watt, expected_base_cost_in_euro", [(3000, 3600.0), (3500, 4200.0)])
    def test_south_array_exchanged_on_smaller_roof_share_pays_full_second_array(
        self, tmp_path: Path, stage2_power_in_watt: int, expected_base_cost_in_euro: float
    ) -> None:
        """South 3 kWp (50 %) in stage 1 exchanged for 3 kWp or 3.5 kWp (25 %) in stage 2 pays full second array."""
        baseline = Roof.document([])
        stage1 = Roof.document([], [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 50, "power_in_watt": 3000}], self.BAND)
        stage2 = Roof.document([], [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25, "power_in_watt": stage2_power_in_watt}], self.BAND)

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (2, stage1), (4, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)

        first = rows["pv-azimuth_180_tilt_30-PVSystem"]
        second = rows["pv-azimuth_180_tilt_30-PVSystem#exchange_stage2"]
        assert first["investment_by_stage"][0]["investment_in_euro"]["best"] == pytest.approx(3600.0 * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**2)
        assert second["investment_by_stage"][0]["investment_in_euro"]["best"] == pytest.approx(
            expected_base_cost_in_euro * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**4
        )

    def test_building_south_array_removed_in_stage_1_and_readded_in_stage_2_is_paid_again(self, tmp_path: Path) -> None:
        """The building's existing south PV array removed in stage 1 and stated again in stage 2 is paid again (Option A)."""
        baseline = Roof.document([Roof.SOUTH])
        stage1 = Roof.document([Roof.SOUTH], [Roof.EAST], self.BAND)
        stage2 = Roof.document([Roof.SOUTH], [Roof.EAST, Roof.SOUTH], self.BAND)

        document = StagedRenovisorPlan.price(tmp_path, [(0, baseline), (2, stage1), (4, stage2)])
        rows = StagedRenovisorPlan.rows_by_subject(document)

        readded = rows["pv-azimuth_180_tilt_30-PVSystem#exchange_stage2"]
        expected_db = CostDatabase(None).get_device_entry(ComponentType.PV, StagedRenovisorPlan.PRICE_BASIS_YEAR, "IE").investment_for_size(3.0).best_estimate
        assert [part["stage"] for part in readded["investment_by_stage"]] == [2]
        assert readded["investment_by_stage"][0]["investment_in_euro"]["best"] == pytest.approx(
            expected_db * StagedRenovisorPlan.PRICE_RISE_PER_YEAR**4
        )

"""A stage that starts after the observation period changes no figure of the plan, and its faults are refused all the same.

A stage of year ``T + 1`` is accepted and never starts within ``0..T``. The plan with it is priced exactly as the plan
without it; the document only lists the stage and the reader's quotes for it.
"""

import json
from dataclasses import fields, replace
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Sequence

import pytest

from hisim.contracts.tariffs import SupplyKind, TariffContract, TariffSupply
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.__main__ import main
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.exports import ExportFileNames
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, Perspective, SubsidyMode
from hisim.economics.results import LifecycleCostResult
from hisim.economics.serialization import write_inputs
from hisim.economics.staged import InvestmentOverride, Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_cli import StagedCli
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_parameters import ParameterKeys
from hisim.economics.subsidies import BenefitKind, OperationalBenefit, PayoutKind, ShareBenefit, SubsidyCatalog, TaxCreditBenefit
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType
from tests.economics.synthetic_stages import StageReports, SyntheticPlan, always_eligible_scheme, baseline_stage, heat_pump_stage
from tests.economics.test_missing_energy_effect import LetHome
from tests.economics.test_staged_renewal_prices import Windows

pytestmark = pytest.mark.base


class LatePlan:
    """The let house with its facade insulated in year 4, and a heat pump instead of the gas boiler in a year to choose."""

    HORIZON: ClassVar[int] = LetHome.PARAMETERS.observation_period_in_years
    PARAMETERS: ClassVar[EconomicParameters] = replace(LetHome.PARAMETERS, apply_subsidies=True)
    #: Embodied CO2 of one installation of each part, in kg.
    EMBODIED_CO2_IN_KG: ClassVar[Dict[str, float]] = {
        SyntheticPlan.BOILER_SUBJECT: 461.0, SyntheticPlan.ENVELOPE_SUBJECT: 2000.0, SyntheticPlan.HEAT_PUMP_SUBJECT: 1000.0,
    }
    #: The landlord's view with subsidies: the one in which a purchase raises a rent as well.
    PERSPECTIVE: ClassVar[Perspective] = replace(LetHome.perspective(ActorScope.LANDLORD), subsidy_mode=SubsidyMode.full())

    @classmethod
    def stages(cls, heat_pump_year: int) -> List[Stage]:
        """Return the three stages; only the last one burns no gas."""
        stages = []
        for stage, from_year in zip(LetHome.stages((1.0, 1.0, 1.0)), (0, 4, heat_pump_year), strict=True):
            facts = [
                replace(part, facts=replace(part.facts, embodied_co2_override_in_kg=cls.EMBODIED_CO2_IN_KG[part.subject]))
                for part in stage.inputs.cost_facts
            ]
            stages.append(replace(stage, from_year=from_year, inputs=replace(stage.inputs, cost_facts=facts)))
        return stages

    @classmethod
    def faulty_heat_pump_stage(cls) -> Stage:
        """Return the heat pump of year T + 1 with everything that would show, or stop the calculation, if it were counted.

        It bills electricity under a tariff of its own, has a part that no database prices, and comes from an older
        version that did not record which subject is which component.
        """
        stage = cls.stages(cls.HORIZON + 1)[2]
        tariff = TariffContract(
            id="own_tariff", carrier=EnergyCarrier.ELECTRICITY, country=cls.PARAMETERS.country, region=None, valid_from_year=2024,
            supply=TariffSupply(kind=SupplyKind.FLAT, working_price_in_euro_per_kwh=UncertainValue.exact(0.9)),
            standing_charge_in_euro_per_year=UncertainValue.exact(0.0),
        )
        unknown = replace(stage.inputs.cost_facts[0].facts, asset_class=ComponentType.CHP, investment_cost_override_in_euro=None)
        inputs = replace(
            stage.inputs, tariff_contracts={EnergyCarrier.ELECTRICITY: tariff}, component_sources=None,
            cost_facts=[*stage.inputs.cost_facts, SubjectCostFacts("chp_unit", unknown)],
        )
        return replace(stage, inputs=inputs)

    @classmethod
    def catalog(cls) -> SubsidyCatalog:
        """Return a grant, a tax credit over three years and a payment per kWh over five."""
        schemes = [
            always_eligible_scheme("TEST_GRANT", BenefitKind.SHARE_OF_ELIGIBLE_COST, ShareBenefit(rate=0.2), PayoutKind.UPFRONT_GRANT),
            always_eligible_scheme("TEST_CREDIT", BenefitKind.TAX_CREDIT, TaxCreditBenefit(rate=0.1, years=3), PayoutKind.TAX_CREDIT_SCHEDULE),
            always_eligible_scheme(
                "TEST_OPERATIONAL", BenefitKind.OPERATIONAL,
                OperationalBenefit(rate_per_kwh=0.05, carrier=EnergyCarrier.ELECTRICITY, duration_years=5), PayoutKind.OPERATIONAL,
            ),
        ]
        country = cls.PARAMETERS.country
        return SubsidyCatalog(
            [replace(scheme, country=country) for scheme in schemes], questions={}, snapshot_date=None, overall_cap_share=None, base_path="", country=country
        )

    @classmethod
    def evaluate(cls, stages: Sequence[Stage], *quotes: InvestmentOverride) -> StagedResult:
        """Price the plan."""
        return StagedEvaluator(CostDatabase()).evaluate(stages, cls.PARAMETERS, cls.PERSPECTIVE, cls.catalog(), investment_overrides=quotes)

    @classmethod
    def document(cls, result: StagedResult) -> Dict[str, Any]:
        """Return the document as it is written, which checks it against its schema and every measure for its row."""
        measure_ids: Dict[str, Optional[str]] = dict(LetHome.MEASURE_IDS)
        document = StagedDocument(result, cls.PARAMETERS, cls.PERSPECTIVE, measure_ids=measure_ids).to_json()
        StagedDocument.validate(document)
        StagedDocument.assert_every_measure_has_row(document)
        return document

    @staticmethod
    def comparable(value: Any) -> Any:
        """Return a result with every ledger replaced by its records, because two ledgers are never equal."""
        if isinstance(value, StagedResult):
            return {field.name: LatePlan.comparable(getattr(value, field.name)) for field in fields(value)}
        if isinstance(value, LifecycleCostResult):
            assert value.ledger is not None
            return replace(value, ledger=None), value.ledger.records
        return tuple(LatePlan.comparable(item) for item in value) if isinstance(value, tuple) else value


class TestThePlanWithALateStage:
    """The evaluator and the document."""

    def test_the_whole_result_is_that_of_the_plan_without_it(self) -> None:
        """Every field and every ledger record is equal; only the late stage and the quote for it stand beside them."""
        late = LatePlan.faulty_heat_pump_stage()
        quote = InvestmentOverride(
            stage=2, measure_id="heating_system", amount_in_euro=9000.0, source="installer", main_subject=SyntheticPlan.HEAT_PUMP_SUBJECT
        )
        kept = LatePlan.stages(LatePlan.HORIZON + 1)[:2]
        without, with_late = LatePlan.evaluate(kept), LatePlan.evaluate([*kept, late], quote)

        assert (with_late.stages_after_period, with_late.investment_overrides) == ((late,), (quote,))
        assert LatePlan.comparable(replace(with_late, stages_after_period=(), investment_overrides=())) == LatePlan.comparable(without)

        expected, document = LatePlan.document(without), LatePlan.document(with_late)
        row = {"index": 2, "label": "stage 2", "from_year": LatePlan.HORIZON + 1, "job_id": "job-heat-pump", "measures": ["heating_system"]}
        expected["stages"].append(row)
        expected["parameters"]["investment_overrides"].append({"stage": 2, "measure_id": "heating_system", "amount_in_euro": 9000.0, "source": "installer"})
        assert document == expected

    def test_the_same_stage_a_year_earlier_cannot_be_priced(self) -> None:
        """What nobody can price stops a plan that buys it, so the comparison above is not empty."""
        stages = LatePlan.stages(LatePlan.HORIZON)
        with pytest.raises(CostDataError, match="CHP"):
            LatePlan.evaluate([*stages[:2], replace(LatePlan.faulty_heat_pump_stage(), from_year=LatePlan.HORIZON)])

    @pytest.mark.parametrize("years_after_the_period, counts", [(0, 1.0), (1, 0.0)])
    def test_the_last_year_of_the_period_still_counts(self, years_after_the_period: int, counts: float) -> None:
        """A heat pump of year T is bought, supported and written against the boiler; one of year T + 1 is not.

        It costs 3,600 euro in year 0 and 2 % more every year, and the grant is a fifth of it. The boiler of 6,000 euro
        lives ten years and is renewed in 2027 and 2037, so it is one year old in 2038 and 5,400 euro are written off.
        """
        result = LatePlan.evaluate(LatePlan.stages(LatePlan.HORIZON + years_after_the_period))
        plan, block = result.plan, LatePlan.document(result)["plan"]
        booked = {
            (entry.year, entry.category): entry.amount_in_euro.best_estimate
            for entry in plan.timeline.entries if entry.subject == SyntheticPlan.HEAT_PUMP_SUBJECT and not entry.category.name.startswith("RESIDUAL")
        }
        price_in_euro = 3600.0 * 1.02 ** 12

        assert booked == ({} if not counts else {
            (12, CostCategory.INVESTMENT): pytest.approx(price_in_euro), (12, CostCategory.SUBSIDY): pytest.approx(-0.2 * price_in_euro)
        })
        assert plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(5400.0 * counts)
        assert plan.lifecycle_co2_result.embodied_by_subject_in_kg.get(SyntheticPlan.HEAT_PUMP_SUBJECT, 0.0) == pytest.approx(1000.0 * counts)
        assert (EnergyCarrier.ELECTRICITY.value in plan.lifecycle_co2_result.emission_factor_by_carrier_in_kg_per_kwh) is bool(counts)
        assert [row["stage"] for row in block["by_subject"] if row["subject"] == SyntheticPlan.HEAT_PUMP_SUBJECT] == ([2] if counts else [])
        assert {row["stage"] for row in block["subsidies"]} == ({1, 2} if counts else {1})


class LateJobs:
    """The same question asked of the command: job directories of a plan whose last stage a caller moves past the period.

    The house has old windows without a price and buys a heat pump in year 0. The last stage buys new windows with a
    price, has a second heat pump under the name of the first, and says that this one has no price.
    """

    COUNTRY: ClassVar[str] = "DE"
    HORIZON: ClassVar[int] = 12
    LATE_NOTE: ClassVar[str] = "HiSim holds no price for the second heat pump"
    #: The reader's quote for the windows of the last stage.
    QUOTE: ClassVar[Dict[str, Any]] = {"stage": 2, "measure_id": "windows", "amount_in_euro": 15000.0, "source": "glazier"}

    @classmethod
    def write(cls, directory: Path, windows_in_year_0: SubjectCostFacts) -> None:
        """Write the three job directories `old`, `pump` and `late`; the second one has the given windows."""
        old, pump = baseline_stage(), heat_pump_stage(0)
        reports: Dict[str, Dict[str, Any]] = {
            "old": {"unpriced_subjects": [Windows.OLD], "subject_notes": {Windows.OLD: Windows.REASON}},
            "pump": {
                "subjects": {SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system"}, "subject_notes": {SyntheticPlan.HEAT_PUMP_SUBJECT: "the first heat pump"},
                "unpriced_subjects": [windows_in_year_0.subject], "replaces_subjects": {SyntheticPlan.HEAT_PUMP_SUBJECT: [SyntheticPlan.BOILER_SUBJECT]},
            },
            "late": {
                "measures": [{"id": "windows", "status": "used"}],
                "subjects": {SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system"},
                "unpriced_subjects": [SyntheticPlan.HEAT_PUMP_SUBJECT], "subject_notes": {SyntheticPlan.HEAT_PUMP_SUBJECT: cls.LATE_NOTE},
                "replaces_subjects": {SyntheticPlan.HEAT_PUMP_SUBJECT: []},
            },
        }
        for name, stage, windows in (("old", old, Windows.old()), ("pump", pump, windows_in_year_0), ("late", pump, Windows.new())):
            (directory / name).mkdir()
            if Windows.NEW == windows.subject:
                reports[name].setdefault("subjects", {})[Windows.NEW] = "windows"
                reports[name]["replaces_subjects"][Windows.NEW] = [Windows.OLD]
            write_inputs(replace(stage.inputs, cost_facts=[*stage.inputs.cost_facts, windows]), str(directory / name))
            StageReports.write(directory / name, **reports[name])

    @classmethod
    def run(cls, directory: Path, late_year: Optional[int], quotes: Sequence[Dict[str, Any]] = ()) -> int:
        """Price the plan, without the last stage when it has no year, into `result.json`; return the exit code."""
        parameters = {
            ParameterKeys.COUNTRY: cls.COUNTRY, ParameterKeys.PRICE_BASIS_YEAR: 2026, ParameterKeys.HORIZON_YEARS: cls.HORIZON,
            ParameterKeys.INVESTMENT_OVERRIDES: list(quotes),
        }
        (directory / "parameters.json").write_text(json.dumps(parameters), encoding="utf-8")
        stages = [("old", 0), ("pump", 0)] + ([] if late_year is None else [("late", late_year)])
        arguments = [argument for name, year in stages for argument in ("--stage", f"{directory / name}:{year}:{name}")]
        return main(
            ["staged", *arguments, "--parameters", str(directory / "parameters.json"), "--perspective", "brownfield_gross",
             "--out", str(directory / "result.json")]
        )

    @staticmethod
    def written(directory: Path) -> List[Any]:
        """Return the document and the provenance ledger of the last run."""
        return [json.loads((directory / name).read_text(encoding="utf-8")) for name in ("result.json", ExportFileNames.PROVENANCE_FILE_NAME)]


class TestTheCommandWithALateStage:
    """What the mapping report of the late stage says reaches no row, and its faults are refused."""

    @pytest.mark.parametrize("windows_in_year_0, unpriced", [(Windows.old(), []), (Windows.unpriced_new(), [Windows.NEW])])
    def test_the_document_and_the_ledger_are_those_of_the_plan_without_it(
        self, tmp_path: Path, windows_in_year_0: SubjectCostFacts, unpriced: List[str]
    ) -> None:
        """The first heat pump keeps its price and its note, and the old windows get no price from new ones of year T + 1.

        That also holds where the plan has new windows without a price in year 0 already. Then the last stage only keeps
        them, so there is nothing to quote.
        """
        LateJobs.write(tmp_path, windows_in_year_0)
        quotes = [] if unpriced else [LateJobs.QUOTE]
        assert LateJobs.run(tmp_path, None) == 0
        expected, ledger = LateJobs.written(tmp_path)
        assert LateJobs.run(tmp_path, LateJobs.HORIZON + 1, quotes) == 0
        document, late_ledger = LateJobs.written(tmp_path)
        assert LateJobs.run(tmp_path, LateJobs.HORIZON) == 0
        counted, _ledger = LateJobs.written(tmp_path)

        expected["stages"].append({"index": 2, "label": "late", "from_year": LateJobs.HORIZON + 1, "job_id": None, "measures": ["windows"]})
        expected["parameters"]["investment_overrides"].extend(quotes)
        assert document == expected and late_ledger == ledger
        notes = [
            {row["subject"]: row["note"] for row in each["plan"]["by_subject"]}[SyntheticPlan.HEAT_PUMP_SUBJECT] for each in (document, counted)
        ]
        assert notes == ["the first heat pump", LateJobs.LATE_NOTE]
        subjects = [(each["unpriced_investment"] or {"unpriced_subjects": []})["unpriced_subjects"] for each in (document, counted)]
        assert subjects == [unpriced, [SyntheticPlan.HEAT_PUMP_SUBJECT, *unpriced]]

    @pytest.mark.parametrize("fault", ["no mapping_report.json", "does not carry out 'photovoltaic_system'"])
    def test_a_fault_of_the_late_stage_is_refused(self, tmp_path: Path, fault: str) -> None:
        """What is wrong with the request is said, also where it would change no figure."""
        LateJobs.write(tmp_path, Windows.old())
        quotes = []
        if fault == "no mapping_report.json":
            (tmp_path / "late" / StagedCli.MAPPING_REPORT_FILE_NAME).unlink()
        else:
            quotes = [{**LateJobs.QUOTE, "measure_id": "photovoltaic_system"}]

        assert LateJobs.run(tmp_path, LateJobs.HORIZON + 1, quotes) == StagedCli.PLAN_REFUSED
        (problem,) = json.loads((tmp_path / StagedCli.PROBLEMS_FILE_NAME).read_text(encoding="utf-8"))["problems"]
        assert fault in problem["message"]
        assert not (tmp_path / "result.json").exists()

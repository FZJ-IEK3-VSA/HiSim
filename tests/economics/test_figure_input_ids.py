"""The figures no cash-flow entry carries name the ledger records they are computed from (cost provenance spec §4.6).

Every money figure is a filter of the timeline, so its inputs are what its entries cite. Five figures are not: the
operational CO2 (emission factor times energy bought, per carrier), the sunk cost written off, the maximum of a subsidy
scheme, the peak a capacity charge bills (cited by its entry) and the heat the levelized cost of heat divides by. Each
now carries the ids of its records, in the evaluation and in a staged plan, so the input list of a published value can
point at them. No number changes.
"""

from dataclasses import replace
from typing import List, Set

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.provenance import ParameterOrigin, StatedProvenance
from hisim.contracts.tariffs import CapacityCharge, CapacityChargeKind
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.aggregation import DeliveredHeatRecords
from hisim.economics.calculators.annualization import SimulatedEnergyRecords
from hisim.economics.calculators.co2 import accumulate_operational_emissions
from hisim.economics.calculators.context_resolution import CostingInput
from hisim.economics.calculators.energy import CarrierEmissions, EnergyFlowResult
from hisim.economics.calculators.subsidy_application import maximum_provenance_ids
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters
from hisim.economics.result_records import EmbodiedCo2Basis, LifecycleCo2Result
from hisim.economics.results import LifecycleCostResult
from hisim.economics.serialization import result_from_json
from hisim.economics.staged import StagedEvaluator
from hisim.economics.staged_side_figures import PlanSideFigures
from hisim.economics.staged_years import StageYears
from hisim.economics.subsidies import BenefitKind, OperationalBenefit, SubsidyCatalog
from hisim.economics.timeline import CostCategory
from tests.economics.ledger_completeness import LedgerCompleteness
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, brownfield_perspective, heat_pump_stage, write_database
from tests.economics.test_entry_citations import Ids, _costing
from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES, make_inputs
from tests.test_economics_stated_provenance import _flat_contract
from tests.test_economics_unrecorded_reads import _gas_inputs

pytestmark = pytest.mark.base

BROWNFIELD_NET = PERSPECTIVES[1]


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


@pytest.fixture(name="result", scope="module")
def fixture_result(database) -> LifecycleCostResult:
    """The report fixture with a gas bill under the DE catalogue, brownfield with subsidies."""
    return EconomicEvaluator(database, PARAMETERS, subsidy_catalog=SubsidyCatalog.load("DE")).evaluate(_gas_inputs(), BROWNFIELD_NET)


def _parameters(result: LifecycleCostResult, ids) -> List[str]:
    """The parameters of the records the ids name."""
    assert result.ledger is not None
    return [result.ledger.get(record_id).parameter for record_id in ids]


class TestOperationalCo2:
    """Each carrier's operational mass cites its emission factor and its energy bought."""

    def test_each_carrier_cites_its_factor_and_its_energy(self, result):
        """Gas and electricity are billed; each mass names exactly its two operands."""
        ids = result.lifecycle_co2_result.operational_provenance_ids_by_carrier
        assert set(ids) == set(result.lifecycle_co2_result.operational_co2_by_carrier_in_kg)
        for carrier, carrier_ids in ids.items():
            parameters = _parameters(result, carrier_ids)
            assert f"simulation.{carrier}.energy_bought" in parameters
            assert any(parameter.endswith(".emission_factor_in_kg_per_kwh") and f".{carrier}@" in parameter for parameter in parameters)
            assert len(parameters) == 2

    def test_two_meters_of_one_carrier_join_their_ids(self):
        """A carrier billed by two meters adds both masses, so it cites both meters' records."""
        energy = EnergyFlowResult(
            emissions=[
                CarrierEmissions("ELECTRICITY", 100.0, 0.25, provenance_ids=(4, 1)),
                CarrierEmissions("ELECTRICITY", 50.0, 0.25, provenance_ids=(4, 9)),
            ]
        )
        co2 = LifecycleCo2Result(operational_co2_by_year_in_kg=[0.0] * 3)
        accumulate_operational_emissions(energy, co2, horizon=2)
        assert co2.operational_provenance_ids_by_carrier == {"ELECTRICITY": [1, 4, 9]}
        assert co2.operational_co2_by_carrier_in_kg == {"ELECTRICITY": 300.0}

    def test_the_ids_survive_the_json_round_trip_and_a_file_without_them_is_refused(self, result):
        """`lifecycle_costs.json` carries them under `lifecycle_co2`, beside the embodied ids."""
        raw = result.to_json()
        restored = result_from_json(raw, result.timeline, result.ledger)
        assert restored.lifecycle_co2_result.operational_provenance_ids_by_carrier == result.lifecycle_co2_result.operational_provenance_ids_by_carrier
        del raw["lifecycle_co2"]["operational_provenance_ids_by_carrier"]
        with pytest.raises(CostDataError, match="lifecycle_co2: 'operational_provenance_ids_by_carrier' is missing"):
            result_from_json(raw, result.timeline, None)


class TestSunkCost:
    """The sunk cost cites the replaced asset's price, size, life and age."""

    def test_the_replaced_gas_heater_is_cited_under_the_heat_pump(self, result):
        """The fixture's heat pump replaces a gas heater of 2007; the windows replace old windows."""
        ids = result.sunk_cost_provenance_ids_by_subject
        assert set(ids) == {"HeatPump", "Envelope.Windows"}
        parameters = _parameters(result, ids["HeatPump"])
        assert "devices_DE.GAS_HEATER@2026.specific_investment" in parameters
        assert "devices_DE.GAS_HEATER@2026.service_life_in_years" in parameters
        assert any(parameter.startswith("existing_assets.GAS_HEATER.") and parameter.endswith("size") for parameter in parameters)
        assert any("installation_year" in parameter for parameter in parameters)

    def test_the_ids_survive_the_json_round_trip(self, result):
        """Written beside `sunk_cost_written_off_in_euro`; a file without them is refused."""
        raw = result.to_json()
        assert result_from_json(raw, result.timeline, result.ledger).sunk_cost_provenance_ids_by_subject == result.sunk_cost_provenance_ids_by_subject
        del raw["sunk_cost_provenance_ids_by_subject"]
        with pytest.raises(CostDataError, match="'sunk_cost_provenance_ids_by_subject' is missing"):
            result_from_json(raw, result.timeline, None)


class TestDeliveredHeat:
    """The heat the levelized cost of heat divides by is a record the figure's explanation lists."""

    def test_a_simulated_heat_is_a_simulation_output_in_kwh_per_year(self):
        """Annualized from the simulated period, with the fraction in the detail."""
        record = DeliveredHeatRecords.record_of(None, 9600.0, 0.25)
        assert record is not None
        assert (record.parameter, record.value, record.unit, record.origin) == (
            "simulation.useful_heat_delivered", 9600.0, "kWh/a", ParameterOrigin.SIMULATION_OUTPUT,
        )
        assert "0.2500" in (record.detail or "")

    def test_a_declared_demand_keeps_its_stated_origin_or_is_the_setups(self):
        """A builder's statement wins; without one the setup stated it."""
        request = StatedProvenance(ParameterOrigin.REQUEST, source_text="house.heat_demand")
        stated = DeliveredHeatRecords.record_of(12000.0, 12000.0, 1.0, request)
        setup = DeliveredHeatRecords.record_of(12000.0, 12000.0, 1.0)
        assert stated is not None and setup is not None
        assert (stated.parameter, stated.origin, stated.source_text) == ("economic_context.annual_heat_demand_in_kwh", ParameterOrigin.REQUEST, "house.heat_demand")
        assert (setup.origin, setup.unit) == (ParameterOrigin.CONFIG_OVERRIDE, "kWh/a")

    @pytest.mark.parametrize("heat", [None, 0.0])
    def test_no_heat_no_record(self, heat):
        """Without a heat the figure is not computed, so nothing is recorded."""
        assert DeliveredHeatRecords.record_of(None, heat, 1.0) is None

    def test_the_explanation_of_the_figure_lists_the_heat_as_its_divisor(self, result):
        """`explain` lists the heat costs, each with the share that counts, and the declared heat of 15000 kWh/a.

        The shares times the discounted amounts are the numerator again, so nothing that counts is left out.
        """
        report = result.explain("levelized_cost_of_heat_in_euro_per_kwh")
        assert report.value == result.levelized_cost_of_heat_in_euro_per_kwh
        assert {entry.subject: entry.counted_share for entry in report.entries} == pytest.approx({"HeatPump": 1.0, "ELECTRICITY": 0.7})
        rate = result.parameters.interest_rate
        counted = sum(entry.counted_share * entry.amount.best_estimate / (1.0 + rate) ** entry.year for entry in report.entries)
        assert counted == pytest.approx(result.heat_cost_npv_in_euro.best_estimate, rel=1e-12)
        assert " x 0.7000" in report.render_text() and all("counted_share" in entry for entry in report.to_json()["entries"])
        assert [(record.parameter, record.value) for record in report.divisor_parameters] == [("economic_context.annual_heat_demand_in_kwh", 15000.0)]
        assert "divided by:" in report.render_text() and report.to_json()["divisor_parameters"]
        assert result.explain("total_npv_in_euro").divisor_parameters == []


class TestSchemeMaxima:
    """Every scheme maximum with an amount cites the scheme, its answers and the cost it is bounded by."""

    def test_every_assessed_scheme_with_an_amount_has_ids(self, result):
        """The fixture's heat pump is assessed against the BEG schemes, awarded or not."""
        maxima = [(decision, scheme_id, maximum) for decision in result.subsidy_decisions for scheme_id, maximum in decision.maximum_by_scheme.items()]
        assert any(maximum.amount_in_euro is not None for _, _, maximum in maxima)
        for decision, scheme_id, maximum in maxima:
            if maximum.amount_in_euro is None:
                assert maximum.provenance_ids == ()
                continue
            parameters = _parameters(result, maximum.provenance_ids)
            assert f"subsidy.{scheme_id}" in parameters, (decision.measure_subject, scheme_id)

    def test_an_unawarded_scheme_cites_the_cost_it_is_bounded_by(self, result):
        """A scheme that was not applied still names the heat pump's price records."""
        applied = {(decision.measure_subject, award.scheme_id) for decision in result.subsidy_decisions for award in decision.applied}
        unawarded = [
            (decision.measure_subject, maximum)
            for decision in result.subsidy_decisions
            for scheme_id, maximum in decision.maximum_by_scheme.items()
            if (decision.measure_subject, scheme_id) not in applied and maximum.amount_in_euro is not None
        ]
        assert unawarded
        subject, maximum = next(item for item in unawarded if item[0] == "HeatPump")
        assert "HeatPump.investment_cost_override_in_euro" in _parameters(result, maximum.provenance_ids), subject

    def test_the_ids_by_benefit_kind(self, database):
        """A share scheme cites its counted blocks, a per-kWh payment none, a soft loan every purchase block."""
        catalog = SubsidyCatalog.load("DE")
        costing = _costing(database)
        share = next(scheme for scheme in catalog.schemes if scheme.benefit_kind == BenefitKind.SHARE_OF_ELIGIBLE_COST and scheme.eligible_cost.basis == "GROSS")
        expected: Set[int] = {1, 2}
        for category in share.eligible_cost.categories:
            expected |= set(costing.purchase_ids_by_category().get(category, ()))
        assert set(maximum_provenance_ids(1, share, costing, (2,))) == expected
        net = replace(share, eligible_cost=replace(share.eligible_cost, basis="NET"))
        assert set(maximum_provenance_ids(1, net, costing)) == (expected - {2}) | Ids.of(CostingInput.VAT_RATE)
        net_empty = replace(share, eligible_cost=replace(share.eligible_cost, categories=[], basis="NET"))
        assert maximum_provenance_ids(1, net_empty, costing) == (1,)
        loan = next(scheme for scheme in catalog.schemes if scheme.benefit_kind == BenefitKind.SOFT_LOAN)
        assert set(maximum_provenance_ids(1, loan, costing)) == {1}.union(*costing.purchase_ids_by_category().values())
        per_kwh = replace(
            share, benefit_kind=BenefitKind.OPERATIONAL, benefit=OperationalBenefit(rate_per_kwh=0.1, carrier=EnergyCarrier.ELECTRICITY, duration_years=10)
        )
        assert maximum_provenance_ids(1, per_kwh, costing, (5,)) == (1, 5)


class TestCapacityCharge:
    """The capacity charge entry cites the billed peak, a simulation output in kW."""

    @pytest.mark.parametrize(
        "kind, billed", [(CapacityChargeKind.NONE, 0.0), (CapacityChargeKind.ANNUAL_PEAK, 9.5), (CapacityChargeKind.MONTHLY_PEAK, 11.0)]
    )
    def test_the_billed_peak_by_kind(self, kind, billed):
        """The annual peak, or the sum of the period peaks, or nothing without a charge."""
        determinants = BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=0.0, annual_peak_in_kw=9.5, peak_per_billing_period_in_kw=[5.0, 6.0])
        assert CapacityCharge(kind=kind).billed_peak_in_kw(determinants) == billed

    def test_the_record_of_the_peak(self):
        """Named after the carrier, in kW, saying which peaks and over which interval."""
        record = SimulatedEnergyRecords.billed_peak(EnergyCarrier.ELECTRICITY, 9.5, "ANNUAL_PEAK", 15)
        assert (record.parameter, record.value, record.unit, record.origin) == ("simulation.ELECTRICITY.billed_peak", 9.5, "kW", ParameterOrigin.SIMULATION_OUTPUT)
        assert "ANNUAL_PEAK" in (record.detail or "") and "15 min" in (record.detail or "")

    def test_the_entry_cites_the_peak_and_the_price(self, database):
        """An explicit contract with an annual-peak charge: every capacity entry cites the 9.5 kW and the EUR/kW."""
        contract = _flat_contract(
            source_ids=("src_test",),
            capacity_charge=CapacityCharge(kind=CapacityChargeKind.ANNUAL_PEAK, price_in_euro_per_kw=UncertainValue.exact(40.0)),
        )
        inputs = make_inputs()
        inputs.billing[0] = replace(inputs.billing[0], annual_peak_in_kw=9.5)
        inputs.tariff_contracts = {EnergyCarrier.ELECTRICITY: contract}
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, PERSPECTIVES[0])
        entries = [entry for entry in result.timeline.entries if entry.category == CostCategory.ENERGY_CAPACITY_CHARGE]
        assert entries and entries[0].amount_in_euro.best_estimate == pytest.approx(380.0)
        for entry in entries:
            parameters = _parameters(result, entry.provenance_ids)
            assert "simulation.ELECTRICITY.billed_peak" in parameters
            assert "tariffs.TEST_FLAT.capacity_charge.price_in_euro_per_kw" in parameters


class TestTheStagedPlan:
    """The plan composes the stages' ids by the rule it composes their figures by."""

    @pytest.fixture(name="staged", scope="class")
    def fixture_staged(self, tmp_path_factory):
        """Baseline, then a heat pump replacing the boiler from year 3, priced with the synthetic database."""
        database = write_database(str(tmp_path_factory.mktemp("figure_ids_database")))
        parameters = EconomicParameters(
            observation_period_in_years=SyntheticPlan.HORIZON,
            interest_rate=SyntheticPlan.INTEREST_RATE,
            country=SyntheticPlan.COUNTRY,
            price_basis_year=SyntheticPlan.YEAR,
            co2_price_scenario="none",
            apply_subsidies=False,
        )
        return StagedEvaluator(database).evaluate([baseline_stage(), heat_pump_stage(from_year=3)], parameters, brownfield_perspective())

    def test_the_plan_cites_every_active_stages_operational_records(self, staged):
        """Both stages are active, so the plan's electricity mass cites both stages' energy bought."""
        plan_ids = set(staged.plan.lifecycle_co2_result.operational_provenance_ids_by_carrier["ELECTRICITY"])
        for stage in staged.per_stage:
            assert set(stage.lifecycle_co2_result.operational_provenance_ids_by_carrier["ELECTRICITY"]) <= plan_ids

    def test_the_plan_writes_off_what_the_heat_pump_stage_writes_off(self, staged):
        """Only the heat pump stage replaces an asset; the plan lists its ids."""
        assert staged.per_stage[0].sunk_cost_provenance_ids_by_subject == {}
        assert staged.plan.sunk_cost_provenance_ids_by_subject == staged.per_stage[1].sunk_cost_provenance_ids_by_subject != {}

    def test_the_plan_divides_by_the_heat_of_every_active_stage(self, staged):
        """Both stages declare 11000 kWh/a, which is one record."""
        assert staged.plan.delivered_heat_provenance_ids == staged.per_stage[0].delivered_heat_provenance_ids
        assert _parameters(staged.plan, staged.plan.delivered_heat_provenance_ids) == ["economic_context.annual_heat_demand_in_kwh"]


class TestPlanSideFigures:
    """`PlanSideFigures` on hand-built stage results."""

    @staticmethod
    def _stage(result: LifecycleCostResult, **co2) -> LifecycleCostResult:
        """The result with its CO2 accounting replaced."""
        return replace(result, lifecycle_co2_result=LifecycleCo2Result(**co2))

    def test_the_operational_ids_of_an_inactive_stage_are_not_cited(self, result):
        """Stage 1 starts after the horizon: its carrier is not the plan's."""
        first = self._stage(result, operational_co2_by_year_in_kg=[0.0, 10.0, 10.0], operational_co2_by_carrier_in_kg={"GAS": 20.0},
                            operational_provenance_ids_by_carrier={"GAS": [1, 2]})
        second = self._stage(result, operational_co2_by_year_in_kg=[0.0, 5.0, 5.0], operational_co2_by_carrier_in_kg={"ELECTRICITY": 10.0},
                             operational_provenance_ids_by_carrier={"ELECTRICITY": [3, 4]})
        co2 = PlanSideFigures.splice_co2([first, second], [0, 5], [{}, {}], StageYears.of_plan([0, 5], 2))
        assert co2.operational_provenance_ids_by_carrier == {"GAS": [1, 2]}
        assert co2.operational_co2_by_year_in_kg == [0.0, 10.0, 10.0]

    @staticmethod
    def _basis(mass_in_kg: float, installations: int) -> EmbodiedCo2Basis:
        """One unit of the given mass, installed so many times in the stage's own evaluation."""
        return EmbodiedCo2Basis(factor_in_kg_per_unit=mass_in_kg, size=1.0, size_unit="-", per_installation_in_kg=mass_in_kg, installations=installations)

    def test_the_plan_counts_the_installations_it_makes_with_their_ids(self, result):
        """Horizon 20, the heat pump comes in year 0: the boiler's two replacements are not made, the kept tank's one is.

        The heat pump is bought and replaced in year 16; the tank stands in both evaluations and counts for the one installed.
        """
        one = UncertainValue.exact(1.0)
        first = replace(
            self._stage(result, embodied_basis_by_subject={"Boiler": self._basis(461.0, 2), "Tank": self._basis(375.0, 1)},
                        embodied_provenance_ids_by_subject={"Boiler": [1], "Tank": [2]}),
            replacement_flows=[("Boiler", 1, one), ("Boiler", 17, one), ("Tank", 9, one)],
        )
        second = replace(
            self._stage(result, embodied_basis_by_subject={"HeatPump": self._basis(1000.0, 2), "Tank": self._basis(375.0, 1)},
                        embodied_provenance_ids_by_subject={"HeatPump": [3], "Tank": [2, 4]}),
            replacement_flows=[("HeatPump", 16, one), ("Tank", 9, one)],
        )
        co2 = PlanSideFigures.splice_co2([first, second], [0, 0], [{"Boiler": 1.0, "Tank": 1.0}, {"HeatPump": 1.0}], StageYears.of_plan([0, 0], 20))
        assert co2.embodied_by_subject_in_kg == {"HeatPump": 2000.0, "Tank": 375.0}
        assert co2.embodied_provenance_ids_by_subject == {"HeatPump": [3], "Tank": [2, 4]}
        assert co2.embodied_co2_in_kg == 2375.0

    def test_a_replacement_counts_for_the_stage_installed_in_its_year(self, result):
        """The heat pump comes in year 5: the boiler's replacement in year 1 is made, the ones in years 5 and 17 not; the pump's moves to 21."""
        one = UncertainValue.exact(1.0)
        first = replace(self._stage(result, embodied_basis_by_subject={"Boiler": self._basis(461.0, 3)}),
                        replacement_flows=[("Boiler", 1, one), ("Boiler", 5, one), ("Boiler", 17, one)])
        second = replace(self._stage(result, embodied_basis_by_subject={"HeatPump": self._basis(1000.0, 2)}), replacement_flows=[("HeatPump", 16, one)])
        installed = StageYears.of_plan([0, 5], 20).installed
        assert PlanSideFigures.surviving_replacements(first, 0, 0, {"Boiler": 1.0}, installed) == [("Boiler", 1, one)]
        assert PlanSideFigures.installations(first, 0, 0, {"Boiler": 1.0}, installed) == {"Boiler": 1}
        assert PlanSideFigures.installations(second, 1, 5, {"HeatPump": 1.0}, installed) == {"HeatPump": 1}

    def test_a_subject_two_stages_install_cites_both(self, result):
        """The first stage buys the pump, the second renews it; each rests on records the other does not cite."""
        first = replace(self._stage(result, embodied_basis_by_subject={"HeatPump": self._basis(1000.0, 1)},
                                    embodied_provenance_ids_by_subject={"HeatPump": [1]}), replacement_flows=[])
        second = replace(self._stage(result, embodied_basis_by_subject={"HeatPump": self._basis(1000.0, 1)},
                                     embodied_provenance_ids_by_subject={"HeatPump": [2]}), replacement_flows=[("HeatPump", 16, UncertainValue.exact(1.0))])
        co2 = PlanSideFigures.splice_co2([first, second], [0, 5], [{"HeatPump": 1.0}, {}], StageYears.of_plan([0, 5], 20))
        assert co2.embodied_by_subject_in_kg == {"HeatPump": 2000.0}
        assert co2.embodied_provenance_ids_by_subject == {"HeatPump": [1, 2]}

    def test_a_plan_of_one_stage_holds_the_mass_of_its_own_evaluation(self, result):
        """The reference is one stage priced alone, so both ways of counting must agree on it."""
        own = result.lifecycle_co2_result
        horizon = PARAMETERS.observation_period_in_years
        co2 = PlanSideFigures.splice_co2([result], [0], [dict.fromkeys(own.embodied_by_subject_in_kg, 1.0)], StageYears.of_plan([0], horizon))
        assert own.embodied_co2_in_kg > 0
        assert co2.embodied_co2_in_kg == pytest.approx(own.embodied_co2_in_kg)
        assert co2.total_co2_in_kg == pytest.approx(own.total_co2_in_kg)

    def test_the_sunk_cost_ids_join_over_stages(self, result):
        """A subject two stages write off cites both."""
        first = replace(result, sunk_cost_provenance_ids_by_subject={"HeatPump": [3, 1]})
        second = replace(result, sunk_cost_provenance_ids_by_subject={"HeatPump": [2], "Windows": [7]})
        assert PlanSideFigures.sunk_cost_ids([first, second]) == {"HeatPump": [1, 2, 3], "Windows": [7]}

    def test_the_heat_ids_of_the_active_stages_only(self, result):
        """Stage 2 is never active in years 1..T; stage 0 is active only in year 0, which divides nothing."""
        stages = [replace(result, delivered_heat_provenance_ids=[index]) for index in (10, 11, 12)]
        assert PlanSideFigures.delivered_heat_ids(stages, active=(0, 1, 1), horizon=2) == [11]

    @pytest.mark.parametrize("heat, expected", [([9000.0, 9000.0], 9000.0), ([9000.0, None], None), ([9000.0, 6000.0], 7522.167488)])
    def test_the_equivalent_annual_heat(self, heat, expected):
        """By hand, 9,000 kWh in year 1 and 6,000 in year 2 at 3 %: (9,000 x 1.03 + 6,000) / (1.03 + 1) = 7,522.17 kWh/a."""
        parameters = EconomicParameters(observation_period_in_years=2, interest_rate=0.03)
        found = PlanSideFigures.equivalent_annual_heat(heat, active=(0, 0, 1), parameters=parameters)
        assert found == (expected if expected is None else pytest.approx(expected))


class TestTheCompletenessCheck:
    """`LedgerCompleteness.side_figure_problems` finds a figure stripped of its ids."""

    def test_the_fixture_passes(self, result):
        """Every side figure of the report fixture names its records."""
        assert result.ledger is not None
        assert LedgerCompleteness.side_figure_problems("fixture", result, result.ledger) == []

    def test_each_stripped_figure_is_named(self, result):
        """Strip every id map; each figure with a value is one line."""
        assert result.ledger is not None
        co2 = replace(result.lifecycle_co2_result, operational_provenance_ids_by_carrier={}, embodied_provenance_ids_by_subject={})
        decisions = [
            replace(decision, maximum_by_scheme={scheme_id: replace(maximum, provenance_ids=()) for scheme_id, maximum in decision.maximum_by_scheme.items()})
            for decision in result.subsidy_decisions
        ]
        stripped = replace(
            result, lifecycle_co2_result=co2, subsidy_decisions=decisions, delivered_heat_provenance_ids=[],
            sunk_cost_provenance_ids_by_subject={subject: [] for subject in result.sunk_cost_provenance_ids_by_subject},
        )
        lines = LedgerCompleteness.side_figure_problems("fixture", stripped, result.ledger)
        for figure in ("operational CO2 of ELECTRICITY", "operational CO2 of NATURAL_GAS", "embodied CO2 of HeatPump", "the sunk cost", "the sunk cost of HeatPump",
                       "the levelized cost of heat's heat", "the maximum of"):
            assert any(line.startswith(f"fixture: {figure}") for line in lines), figure

    def test_an_id_outside_the_ledger_is_named(self, result):
        """An id is an index into the ledger it was recorded in; one past its end is a broken citation."""
        assert result.ledger is not None
        stripped = replace(result, delivered_heat_provenance_ids=[len(result.ledger)])
        assert LedgerCompleteness.side_figure_problems("fixture", stripped, result.ledger) == [
            f"fixture: the levelized cost of heat's heat names the unknown record {len(result.ledger)}"
        ]

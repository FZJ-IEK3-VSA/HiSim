"""The answers, facts and energy a subsidy award rests on are ledger records, and its entries cite them.

Cost provenance spec §4.5: the applicant's and the building's answers that decide a scheme's eligibility and caps,
the measure facts its conditions read, the size a per-unit amount is priced on and the energy a per-kWh payment is paid
on were read without a record. Each is now recorded with its origin (`SubsidyInputRecords`), and the SUBSIDY entries
of the award cite the records.
"""

from dataclasses import replace

import pytest

from hisim.economics import bridge
from hisim.economics.bridge import EconomicContext
from hisim.economics.calculators.annualization import SimulatedEnergyRecords
from hisim.economics.calculators.subsidy_inputs import SubsidyInputRecords
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import CostDataError
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineDefaults
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.facts import ExistingAsset, InstallationYearOrigin
from hisim.economics.financing import FinancingPlan
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.serialization import subsidy_context_from_json, subsidy_context_to_json
from hisim.economics.sources import SourceRegistry
from hisim.economics.subsidies import (
    ApplicantProfile,
    BenefitKind,
    Condition,
    LoanTermsBenefit,
    OperationalBenefit,
    PayoutKind,
    PerUnitBenefit,
    SubsidyBuildingContext,
    SubsidyContext,
)
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.test_economics_report_goldens import PARAMETERS, make_inputs
from tests.test_economics_subsidy_solver import make_catalog, make_scheme
from tests.test_economics_unrecorded_reads import Views, _cited

pytestmark = pytest.mark.base

REQUEST = StatedProvenance(ParameterOrigin.REQUEST, source_text="the calculation request (applicant.role)")


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


def _leaf(field_name: str, op: str, value) -> Condition:
    """One condition on one field."""
    return Condition(kind="leaf", fieldname=field_name, op=op, value=value)


def _heat_pump() -> ComponentCostFacts:
    """A 10 kW heat pump with an SCOP of 4.2."""
    return ComponentCostFacts(asset_class=ComponentType.HEAT_PUMP, size=10.0, size_unit=Units.KILOWATT, technical_attributes={"scop": 4.2})


class TestFieldsRead:
    """`SubsidyInputRecords.fields_read`: the condition fields, derived ones replaced, the size of a per-unit amount."""

    def test_a_condition_field_is_read(self):
        """The one field the eligibility tests."""
        scheme = make_scheme("X", _leaf("applicant.actor", "==", "OWNER_OCCUPIER"))
        assert SubsidyInputRecords.fields_read(scheme) == ("applicant.actor",)

    def test_the_residential_share_is_the_two_floor_areas_behind_it(self):
        """A derived field is no answer of its own; its record is the answers it is computed from."""
        scheme = make_scheme("X", _leaf("building.residential_share", ">=", 0.5))
        assert SubsidyInputRecords.fields_read(scheme) == ("building.commercial_floor_area_in_m2", "building.residential_floor_area_in_m2")

    def test_a_per_unit_amount_reads_the_measures_size(self):
        """The amount is a price per unit of the size, so the size decides it."""
        scheme = make_scheme("X", Condition(kind="all"), BenefitKind.PER_UNIT, PerUnitBenefit(amount=100.0, size_unit=Units.KILOWATT))
        assert SubsidyInputRecords.fields_read(scheme) == ("measure.size",)

    def test_a_regional_scheme_reads_applicant_region(self):
        """A scheme scoped to a region depends on applicant.region."""
        scheme = replace(make_scheme("REG", Condition(kind="all")), region="BY")
        assert SubsidyInputRecords.fields_read(scheme) == ("applicant.region",)


class TestRecordedValue:
    """`SubsidyInputRecords.recorded_value`: an answer as a ledger record states it."""

    @pytest.mark.parametrize(
        "answer, expected",
        [(True, "true"), (False, "false"), (3, 3.0), (4.2, 4.2), ("OWNER_OCCUPIER", "OWNER_OCCUPIER"), (("HeatPump", "PV"), "HeatPump, PV")],
    )
    def test_each_type_of_answer(self, answer, expected):
        """A truth value is not a number; a list is one text."""
        assert SubsidyInputRecords.recorded_value(answer) == expected

    def test_a_nested_dataclass_or_mapping_is_recorded_as_present(self):
        """An exists condition on building.existing_heating resolves to ExistingAsset and records cleanly."""
        asset = ExistingAsset(asset_class=ComponentType.GAS_HEATER, size=18.0, size_unit=Units.KILOWATT, installation_year=2005)
        assert SubsidyInputRecords.recorded_value(asset) == "present"
        assert SubsidyInputRecords.recorded_value({"scop": 4.2}) == "present"
        scheme = make_scheme("EXISTS", Condition(kind="leaf", fieldname="building.existing_heating", op="exists"))
        context = SubsidyContext(building=SubsidyBuildingContext(existing_heating=asset))
        ledger = ProvenanceLedger()
        ids = SubsidyInputRecords.record_answers(ledger, scheme, context, "HeatPump", _heat_pump())
        assert [(ledger.get(record_id).parameter, ledger.get(record_id).value) for record_id in ids] == [
            ("subsidy_context.building.existing_heating", "present")
        ]

    def test_a_whole_object_is_refused(self):
        """An arbitrary opaque object has no value a record could state."""
        with pytest.raises(TypeError, match="cannot be recorded"):
            SubsidyInputRecords.recorded_value(object())


class TestAnswerRecord:
    """`SubsidyInputRecords.answer_record`: stated origin, else the engine's default, else the setup's statement."""

    def test_a_stated_answer_carries_its_statement(self):
        """The translator's REQUEST statement, with its source text."""
        context = SubsidyContext(stated_origins={"applicant.actor": REQUEST})
        record = SubsidyInputRecords.answer_record(context, "applicant.actor", "OWNER_OCCUPIER")
        assert (record.parameter, record.origin, record.source_text) == ("subsidy_context.applicant.actor", ParameterOrigin.REQUEST, REQUEST.source_text)

    def test_an_answer_at_the_contexts_default_is_an_engine_default(self):
        """One dwelling unit nobody stated is the engine's assumption, citing its default table."""
        record = SubsidyInputRecords.answer_record(SubsidyContext(), "building.dwelling_units", 1.0)
        assert (record.origin, record.source_ids, record.unit) == (ParameterOrigin.ENGINE_DEFAULT, (EngineDefaults.SOURCE_ID,), "1")
        assert (record.evidence_class, record.author) == (EvidenceClass.JUDGEMENT, EvidenceAuthor.HUMAN)

    def test_an_answer_the_setup_gives_is_its_statement(self):
        """A construction year differs from the unanswered default, so the setup stated it."""
        context = SubsidyContext(building=SubsidyBuildingContext(construction_year=1985))
        record = SubsidyInputRecords.answer_record(context, "building.construction_year", 1985.0)
        assert (record.origin, record.source_text) == (ParameterOrigin.CONFIG_OVERRIDE, "stated in the subsidy context (building.construction_year)")

    def test_an_int_answer_carries_its_unit_and_enters_the_ledger(self):
        """An int answer like household_size=4 gets its unit and does not fail the ledger's unit check."""
        context = SubsidyContext(applicant=ApplicantProfile(household_size=4))
        record = SubsidyInputRecords.answer_record(context, "applicant.household_size", 4)
        assert record.unit == "1"
        assert ProvenanceLedger().record(record) == 0


class TestFactRecord:
    """`SubsidyInputRecords.fact_record`: a measure fact with the origin its facts state, else the setup's."""

    def test_an_unstated_attribute_is_the_setups_statement(self):
        """The record names the subject and the field below ``measure``."""
        record = SubsidyInputRecords.fact_record("HeatPump", _heat_pump(), "technical_attributes.scop", 4.2)
        assert (record.parameter, record.value, record.origin) == ("HeatPump.technical_attributes.scop", 4.2, ParameterOrigin.CONFIG_OVERRIDE)
        assert record.source_text == "stated in the subject's cost facts (technical_attributes.scop)"

    def test_a_stated_attribute_carries_the_facts_statement(self):
        """The statement of ``technical_attributes`` covers every attribute."""
        facts = replace(_heat_pump(), stated_provenance={"technical_attributes": REQUEST})
        assert SubsidyInputRecords.fact_record("HeatPump", facts, "technical_attributes.scop", 4.2).origin is ParameterOrigin.REQUEST

    def test_one_attributes_own_statement_wins_over_the_one_for_all(self):
        """A statement under ``technical_attributes.scop`` covers that attribute alone."""
        computed = StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text="the translator's computation")
        facts = replace(_heat_pump(), stated_provenance={"technical_attributes": REQUEST, ComponentCostFacts.attribute_field("scop"): computed})
        assert SubsidyInputRecords.fact_record("HeatPump", facts, "technical_attributes.scop", 4.2).source_text == "the translator's computation"
        assert SubsidyInputRecords.fact_record("HeatPump", facts, "technical_attributes.refrigerant", "R290").origin is ParameterOrigin.REQUEST

    def test_an_int_fact_carries_its_unit_and_enters_the_ledger(self):
        """An int numeric fact gets its unit and enters the ledger cleanly."""
        record = SubsidyInputRecords.fact_record("HeatPump", _heat_pump(), "technical_attributes.scop", 4)
        assert record.unit == "1"
        assert ProvenanceLedger().record(record) == 0


class TestRecordAnswers:
    """`SubsidyInputRecords.record_answers`: every answered field an award rests on, interned."""

    def test_answers_facts_and_size_are_recorded_and_the_unanswered_skipped(self):
        """The household size is unanswered and has no record; the package root is the evaluator's own."""
        condition = Condition(
            kind="all",
            children=(
                _leaf("applicant.actor", "==", "OWNER_OCCUPIER"),
                _leaf("applicant.household_size", ">=", 1),
                _leaf("measure.technical_attributes.scop", ">=", 3.0),
                _leaf("package.installed_asset_classes", "contains", "PV"),
            ),
        )
        scheme = make_scheme("X", condition, BenefitKind.PER_UNIT, PerUnitBenefit(amount=100.0, size_unit=Units.KILOWATT))
        ledger = ProvenanceLedger()
        ids = SubsidyInputRecords.record_answers(ledger, scheme, SubsidyContext(), "HeatPump", _heat_pump())
        assert sorted(ledger.get(record_id).parameter for record_id in ids) == [
            "HeatPump.size",
            "HeatPump.technical_attributes.scop",
            "subsidy_context.applicant.actor",
        ]
        assert list(ids) == sorted(ids)

    def test_a_scheme_without_conditions_rests_on_no_answer(self):
        """An unconditional share records nothing."""
        ledger = ProvenanceLedger()
        assert not SubsidyInputRecords.record_answers(ledger, make_scheme("X", Condition(kind="all")), SubsidyContext(), "HeatPump", _heat_pump())
        assert not ledger.records


class TestEnergySold:
    """`share_of_energy_sold_record` and `record_energy_sold`: what a per-kWh payment is paid on."""

    def test_the_share_is_a_simulation_output(self):
        """A piece of a split array is paid on its size share."""
        record = SubsidyInputRecords.share_of_energy_sold_record("PV", 0.6)
        assert (record.parameter, record.value, record.origin, record.unit) == ("PV.share_of_energy_sold", 0.6, ParameterOrigin.SIMULATION_OUTPUT, "1")

    def test_the_energy_is_the_feed_in_revenues_record(self):
        """The energy record is the one the feed-in revenue cites, so the two share one id."""
        ledger = ProvenanceLedger()
        revenue_id = ledger.record(SimulatedEnergyRecords.sold(EnergyCarrier.ELECTRICITY, 2500.0, 1.0))
        ids = SubsidyInputRecords.record_energy_sold(ledger, EnergyCarrier.ELECTRICITY, 2500.0, 1.0, "PV", 1.0)
        assert revenue_id in ids and len(ids) == 2

    def test_nothing_sold_rests_on_the_share_alone(self):
        """A carrier the installation sells nothing of has no energy record."""
        ledger = ProvenanceLedger()
        ids = SubsidyInputRecords.record_energy_sold(ledger, EnergyCarrier.ELECTRICITY, None, 1.0, "PV", 1.0)
        assert [ledger.get(record_id).parameter for record_id in ids] == ["PV.share_of_energy_sold"]


class TestSimulatedEnergyRecords:
    """`SimulatedEnergyRecords.bought` and `.sold`: the annualized energy, SIMULATION_OUTPUT."""

    def test_bought_and_sold_name_the_carrier_and_the_fraction(self):
        """The detail states the fraction the energy was annualized with."""
        bought = SimulatedEnergyRecords.bought(EnergyCarrier.NATURAL_GAS, 12000.0, 0.25)
        sold = SimulatedEnergyRecords.sold(EnergyCarrier.ELECTRICITY, 480.0, 0.25)
        assert (bought.parameter, bought.value, bought.origin) == ("simulation.NATURAL_GAS.energy_bought", 12000.0, ParameterOrigin.SIMULATION_OUTPUT)
        assert (sold.parameter, sold.detail) == ("simulation.ELECTRICITY.energy_sold", "annualized from simulated fraction 0.2500")


class TestEngineDefaultRegistration:
    """`EngineDefaults.default_value_record` and `.require_registered`."""

    def test_a_default_value_cites_the_default_table(self):
        """Rated judgement by a human, like every engine default."""
        record = EngineDefaults.default_value_record("subsidy_context.building.dwelling_units", 1.0, "1", "the default")
        assert record == ParameterProvenance(
            parameter="subsidy_context.building.dwelling_units",
            value=1.0,
            origin=ParameterOrigin.ENGINE_DEFAULT,
            source_ids=(EngineDefaults.SOURCE_ID,),
            detail="the default",
            unit="1",
            evidence_class=EngineDefaults.EVIDENCE_CLASS,
            author=EngineDefaults.AUTHOR,
        )

    def test_a_registry_without_the_default_table_is_refused(self):
        """The message names the missing id and the record citing it."""
        ledger = ProvenanceLedger()
        ledger.record(EngineDefaults.default_value_record("x.y", 1.0, "1", "d"))
        with pytest.raises(CostDataError, match=r"'src_expert_engine_defaults' \(cited by x\.y\)"):
            EngineDefaults.require_registered(ledger, {"src_other"}, "sources.json")

    def test_a_registry_holding_it_passes(self):
        """Only ENGINE_DEFAULT records are checked."""
        ledger = ProvenanceLedger()
        ledger.record(EngineDefaults.default_value_record("x.y", 1.0, "1", "d"))
        EngineDefaults.require_registered(ledger, {EngineDefaults.SOURCE_ID}, "sources.json")

    def test_the_evaluator_checks_its_database(self):
        """A database whose registry lacks the table fails the evaluation rather than cite an unresolvable id."""
        database = CostDatabase()
        kept = {source_id: entry for source_id, entry in database.sources.entries.items() if source_id != EngineDefaults.SOURCE_ID}
        database.sources = SourceRegistry(kept, database.sources.file_name)
        with pytest.raises(CostDataError, match="records engine defaults whose source is not in"):
            EconomicEvaluator(database, PARAMETERS).evaluate(make_inputs(), Views.BROWNFIELD)


class TestStatedOrigins:
    """`SubsidyContext.stated_origins`: checked at construction, covering the fields below, stored and read back."""

    def test_a_statement_covers_the_fields_below_it(self):
        """The existing heating's statement covers its carrier; another field is not covered."""
        context = SubsidyContext(stated_origins={"building.existing_heating": REQUEST})
        assert context.stated_origin("building.existing_heating.energy_carrier") is REQUEST
        assert context.stated_origin("building.construction_year") is None

    def test_a_mid_life_installation_year_does_not_inherit_request_origin(self):
        """An assumed mid-life installation year must not be mislabeled REQUEST via its parent."""
        asset = ExistingAsset(
            asset_class=ComponentType.GAS_HEATER,
            size=18.0,
            size_unit=Units.KILOWATT,
            installation_year=2016,
            installation_year_origin=InstallationYearOrigin.MID_LIFE_DEFAULT,
        )
        context = SubsidyContext(
            building=SubsidyBuildingContext(existing_heating=asset),
            stated_origins={"building.existing_heating": REQUEST},
        )
        assert context.stated_origin("building.existing_heating.installation_year") is None
        assert context.stated_origin("building.existing_heating.asset_class") is REQUEST

    @pytest.mark.parametrize("name", ["building.no_such_field", "package.installed_asset_classes", "building.residential_share"])
    def test_a_field_no_caller_states_is_refused(self, name):
        """An unknown field, the evaluator's own package root and a derived field."""
        with pytest.raises(ValueError, match="no answers a caller states"):
            SubsidyContext(stated_origins={name: REQUEST})

    def test_a_value_that_is_no_statement_is_refused(self):
        """A plain origin would carry no source text."""
        with pytest.raises(ValueError, match="StatedProvenance"):
            SubsidyContext(stated_origins={"applicant.actor": ParameterOrigin.REQUEST})  # type: ignore[dict-item]

    def test_the_statements_survive_economic_inputs_json(self):
        """A staged plan re-priced from the stored file keeps the origins."""
        context = SubsidyContext(stated_origins={"applicant.actor": REQUEST})
        assert subsidy_context_from_json(subsidy_context_to_json(context)).stated_origins == {"applicant.actor": REQUEST}
        assert subsidy_context_from_json({}).stated_origins == {}

    def test_the_bridge_states_the_technical_attributes_it_merges(self):
        """The context's statement reaches the facts of every subject whose attributes it merged."""
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("HeatPump", _heat_pump())])
        context = EconomicContext(technical_attributes_by_subject={"HeatPump": {"refrigerant": "R290"}}, stated_origins={"technical_attributes_by_subject": REQUEST})
        bridge._merge_context(inputs, context)  # pylint: disable=protected-access
        facts = inputs.cost_facts[0].facts
        assert facts.technical_attributes == {"scop": 4.2, "refrigerant": "R290"}
        assert facts.stated_provenance["technical_attributes"] is REQUEST

    def test_the_bridge_states_each_attribute_the_context_states_on_its_own(self):
        """A per-attribute origin reaches the facts under the attribute's own key, beside the statement for all."""
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("HeatPump", _heat_pump())])
        context = EconomicContext(
            technical_attributes_by_subject={"HeatPump": {"refrigerant": "R290"}}, technical_attribute_origins={"HeatPump": {"refrigerant": REQUEST}}
        )
        bridge._merge_context(inputs, context)  # pylint: disable=protected-access
        assert inputs.cost_facts[0].facts.stated_provenance == {"technical_attributes.refrigerant": REQUEST}

    def test_the_context_refuses_an_origin_of_an_attribute_it_does_not_publish(self):
        """An origin without its attribute is a typo the context names."""
        with pytest.raises(ValueError, match="HeatPump.scop"):
            EconomicContext(technical_attributes_by_subject={"HeatPump": {"refrigerant": "R290"}}, technical_attribute_origins={"HeatPump": {"scop": REQUEST}})

    def test_the_facts_accept_one_attributes_key_and_refuse_a_bare_prefix(self):
        """``technical_attributes.<name>`` is a field the facts may state; the prefix alone is not."""
        assert ComponentCostFacts.attribute_field("placement") == "technical_attributes.placement"
        replace(_heat_pump(), stated_provenance={"technical_attributes.placement": REQUEST})
        with pytest.raises(ValueError, match="technical_attributes."):
            replace(_heat_pump(), stated_provenance={"technical_attributes.": REQUEST})


class TestTheEntriesCiteTheirInputs:
    """End to end: the SUBSIDY entries of an award cite the answers and the energy it rests on."""

    def test_a_conditional_share_cites_the_answers_its_condition_reads(self, database):
        """The report fixture's applicant earns 35000 EUR/a; the condition reads it, the entry cites it."""
        scheme = make_scheme("INCOME", _leaf("applicant.taxable_household_income_in_euro", "<=", 40000.0))
        result = EconomicEvaluator(database, PARAMETERS, make_catalog([scheme])).evaluate(make_inputs(), Views.BROWNFIELD)
        assert "subsidy_context.applicant.taxable_household_income_in_euro" in _cited(result, CostCategory.SUBSIDY, "HeatPump")

    def test_a_per_kwh_payment_cites_the_energy_sold_and_the_share(self, database):
        """2500 kWh sold a year, the subject's share 1: both records stand behind every payment."""
        benefit = OperationalBenefit(rate_per_kwh=0.05, carrier=EnergyCarrier.ELECTRICITY, duration_years=5)
        scheme = make_scheme("PREMIUM", Condition(kind="all"), BenefitKind.OPERATIONAL, benefit, payout_kind=PayoutKind.OPERATIONAL)
        result = EconomicEvaluator(database, PARAMETERS, make_catalog([scheme])).evaluate(make_inputs(), Views.BROWNFIELD)
        cited = _cited(result, CostCategory.SUBSIDY, "HeatPump")
        assert {"simulation.ELECTRICITY.energy_sold", "HeatPump.share_of_energy_sold"} <= cited

    def test_a_soft_loan_wires_its_eligibility_answers_into_financing_flows(self, database):
        """A LOAN_TERMS scheme's eligibility answers are cited by the loan interest, principal, and repayment grant."""
        benefit = LoanTermsBenefit(interest_rate=0.01, term=15, repayment_grant_rate=0.05)
        scheme = make_scheme(
            "SOFT_LOAN",
            _leaf("applicant.taxable_household_income_in_euro", "<=", 90000.0),
            BenefitKind.SOFT_LOAN,
            benefit,
            payout_kind=PayoutKind.LOAN_TERMS,
        )
        perspective = Perspective(
            id="financed",
            installation_context=InstallationContext.BROWNFIELD,
            subsidy_mode=SubsidyMode.full(),
            financing=FinancingPlan(financed_share=0.8, subsidized_by_scheme_id="SOFT_LOAN"),
        )
        inputs = make_inputs()
        inputs.subsidy_context = SubsidyContext(applicant=ApplicantProfile(taxable_household_income_in_euro=35000.0))
        result = EconomicEvaluator(database, PARAMETERS, make_catalog([scheme])).evaluate(inputs, perspective)
        assert "subsidy_context.applicant.taxable_household_income_in_euro" in _cited(result, CostCategory.LOAN_INTEREST, "financing")
        assert "subsidy_context.applicant.taxable_household_income_in_euro" in _cited(result, CostCategory.LOAN_PRINCIPAL, "financing")
        assert "subsidy_context.applicant.taxable_household_income_in_euro" in _cited(result, CostCategory.SUBSIDY, "financing")

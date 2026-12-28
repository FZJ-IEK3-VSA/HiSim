"""The values the engine read without a ledger record are records now, and the entries computed from them cite them.

Before these records existed, the engine read a device row's VAT rate, energy-related cost share, anyway threshold and
scaling exponent, the service lives the staged plan and the RenoVisor translator look up, the age and size of a
register asset, the emission factor and CO2 price exposure behind a carbon-price entry, the tax and levy share the
macroeconomic view strips, the shares that split the carbon price and maintenance between tenant and landlord, and
the living area, cold rent and emission intensity that cap the levy and choose the CO2 tier, all without a trace in
`cost_provenance.json`. The tests check each record and the entries that cite it.
"""

from dataclasses import replace

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import AllocationContext, Co2CostSplitTier, DE2024Ruleset, OwnerOccupierRuleset, TenancyFact, get_ruleset, split_between_tenant_and_landlord
from hisim.economics.calculators.context_resolution import CostingInput, RegisterStatement, _anyway_rule_record_ids, resolve_device
from hisim.economics.calculators.energy import default_contract, year_one_co2_price_per_kwh
from hisim.economics.calculators.subsidy_application import award_provenance_ids
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister, InstallationYearOrigin
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.perspectives import Accounting, ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import LifecycleCostResult
from hisim.economics.service_life import LifeOrigin, ServiceLifeLookup
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.subsidies import BenefitKind, Condition, EligibleCostSpec, LumpSumBenefit, PayoutKind, ShareBenefit, SubsidyAward
from hisim.economics.timeline import Actor, CashFlowEntry, CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.test_economics_report_goldens import PARAMETERS, make_inputs
from tests.test_economics_subsidy_solver import make_catalog, make_scheme

pytestmark = pytest.mark.base


class Views:
    """The two perspectives the end-to-end tests evaluate: the owner's brownfield view and the landlord's."""

    BROWNFIELD = Perspective(id="brownfield", installation_context=InstallationContext.BROWNFIELD, subsidy_mode=SubsidyMode.full())
    LANDLORD = Perspective(
        id="landlord", installation_context=InstallationContext.BROWNFIELD, actor_scope=ActorScope.LANDLORD, subsidy_mode=SubsidyMode.full()
    )


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


def _cited(result: LifecycleCostResult, category: CostCategory, subject: str = "") -> set:
    """The parameter paths the entries of one category (and subject, if given) cite."""
    assert result.ledger is not None
    entries = [entry for entry in result.timeline.entries if entry.category is category and (not subject or entry.subject == subject)]
    assert entries, f"the result books no {category.value} {subject}"
    return {result.ledger.get(record_id).parameter for entry in entries for record_id in entry.provenance_ids}


def _heat_pump(**overrides) -> ComponentCostFacts:
    """A 10 kW heat pump priced from the German row, with the given overrides."""
    return ComponentCostFacts(asset_class=ComponentType.HEAT_PUMP, size=10.0, size_unit=Units.KILOWATT, **overrides)


def _windows() -> ComponentCostFacts:
    """20 m2 of windows priced from the German row, whose price grows in proportion to the size."""
    return ComponentCostFacts(asset_class=ComponentType.WINDOWS_TRIPLE_GLAZED, size=20.0, size_unit=Units.SQUARE_METER)


def _asset(**fields) -> ExistingAsset:
    """A registered 18 kW gas heater of 2009, with the given fields changed."""
    return replace(ExistingAsset(asset_class=ComponentType.GAS_HEATER, size=18.0, size_unit=Units.KILOWATT, installation_year=2009), **fields)


def _gas_inputs() -> EvaluationInputs:
    """The report fixture with a gas bill of 12 MWh, so a carrier with a CO2 price exposure is billed."""
    inputs = make_inputs()
    inputs.billing.append(BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=12000.0))
    return inputs


def _resolve(database: CostDatabase, facts: ComponentCostFacts, context=InstallationContext.GREENFIELD, register=None, parameters=PARAMETERS):
    """Resolve one subject named "Subject" at 2026 and return its costing and the ledger."""
    ledger = ProvenanceLedger()
    costing = resolve_device("Subject", facts, context, register, ledger, database, parameters, 2026, 2026)
    return costing, ledger


class TestEngineDefaultRecords:
    """`EngineDefaults.default_record`: the record of an assumption at the engine's own value."""

    @pytest.mark.parametrize(
        "parameter, value",
        [
            (EngineParameter.ROWLESS_VAT_RATE, 0.0),
            (EngineParameter.ROWLESS_ENERGY_RELATED_COST_SHARE, 1.0),
            (EngineParameter.TENANT_CO2_SHARE_WITHOUT_TIER, 1.0),
            (EngineParameter.FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE, 0.0),
            (EngineParameter.INTEREST_RATE, 0.03),
        ],
    )
    def test_the_record_cites_the_default_table_rated_judgement_by_a_human(self, parameter, value):
        """A constant missing from the table, or stated without its rating, would leave a value without a source."""
        record = EngineDefaults.default_record(parameter)
        assert (record.parameter, record.value, record.origin) == (parameter.parameter_path, value, ParameterOrigin.ENGINE_DEFAULT)
        assert record.source_ids == (EngineDefaults.SOURCE_ID,) and record.unit == EngineDefaults.UNITS[parameter]
        assert (record.evidence_class, record.author) == (EvidenceClass.JUDGEMENT, EvidenceAuthor.HUMAN)

    def test_a_default_parameter_records_the_same_record(self):
        """`record_for` at the default and `default_record` must intern to one id."""
        assert EngineDefaults.record_for(EconomicParameters(), EngineParameter.ANYWAY_THRESHOLD) == EngineDefaults.default_record(EngineParameter.ANYWAY_THRESHOLD)


class TestOverrideRecord:
    """`ParameterProvenance.of_override`: a value the cost facts state in place of the row."""

    def test_the_stated_source_is_the_source_text_and_the_detail(self):
        """The record names the subject and field and states the facts' source text, with no source id or rating."""
        record = ParameterProvenance.of_override("HeatPump", "lifetime_override_in_years", 18, "installer offer", "a")
        assert (record.parameter, record.value, record.origin) == ("HeatPump.lifetime_override_in_years", 18, ParameterOrigin.CONFIG_OVERRIDE)
        assert (record.source_ids, record.source_text, record.detail) == ((), "installer offer", "installer offer")
        assert (record.evidence_class, record.author) == (None, None)

    def test_an_override_without_a_source_says_so(self):
        """An override without a source must still state something, and must not pretend to have a source."""
        record = ParameterProvenance.of_override("HeatPump", "lifetime_override_in_years", 18.0, None, "a")
        assert record.source_text == ParameterProvenance.OVERRIDE_WITHOUT_SOURCE and record.detail is None


class TestServiceLifeOfAnAssetClass:
    """`ServiceLifeLookup.of_asset_class`: the lookup the translator dates undated assets with."""

    def test_a_row_states_the_life_and_is_recorded_with_a_ledger(self, database):
        """The row's life, origin COST_DATABASE; without a ledger nothing is recorded."""
        row = database.get_device_entry(ComponentType.GAS_HEATER, 2026, "DE")
        assert ServiceLifeLookup.of_asset_class(database, ComponentType.GAS_HEATER, 2026, "DE").provenance_ids == ()
        ledger = ProvenanceLedger()
        life = ServiceLifeLookup.of_asset_class(database, ComponentType.GAS_HEATER, 2026, "DE", ledger)
        assert (life.years, life.origin) == (row.service_life_in_years, LifeOrigin.COST_DATABASE)
        assert [ledger.get(record_id).parameter for record_id in life.provenance_ids] == ["devices_DE.GAS_HEATER@2026.service_life_in_years"]

    def test_a_country_without_a_row_takes_the_engines_fallback(self, database):
        """A class the country does not price gets the fallback life, cited as the engine default it is."""
        ledger = ProvenanceLedger()
        life = ServiceLifeLookup.of_asset_class(database, ComponentType.GAS_HEATER, 2026, "FR", ledger)
        assert (life.years, life.origin) == (EngineDefaults.FALLBACK_SERVICE_LIFE_IN_YEARS, LifeOrigin.ENGINE_FALLBACK)
        assert ledger.get(life.provenance_ids[0]) == EngineDefaults.default_record(EngineParameter.FALLBACK_SERVICE_LIFE)

    def test_a_class_priced_only_from_a_later_year_fails(self, database):
        """A gap in the data is not an unknown class: it must fail rather than take the fallback."""
        with pytest.raises(CostDataError):
            ServiceLifeLookup.of_asset_class(database, ComponentType.GAS_HEATER, 1990, "DE")


class TestServiceLifeOfASubject:
    """`ServiceLifeLookup.of_subject`: the chain the context resolution and the staged plan read a life by."""

    def test_an_override_wins_and_is_recorded_as_the_facts_override(self, database):
        """The stated life, origin REQUEST, recorded as the facts' override with its value unchanged."""
        ledger = ProvenanceLedger()
        life = ServiceLifeLookup.of_subject(database, "HP", _heat_pump(lifetime_override_in_years=18, override_source="offer"), 2026, "DE", ledger)
        assert (life.years, life.origin) == (18, LifeOrigin.REQUEST)
        assert [ledger.get(record_id) for record_id in life.provenance_ids] == [ParameterProvenance.of_override("HP", "lifetime_override_in_years", 18, "offer", "a")]

    def test_a_fallback_override_also_cites_the_engine_default(self, database):
        """A life the translator set to the engine's fallback is the engine's value, and says so."""
        ledger = ProvenanceLedger()
        facts = _heat_pump(lifetime_override_in_years=20.0, lifetime_is_engine_fallback=True, override_source="no row")
        life = ServiceLifeLookup.of_subject(database, "HP", facts, 2026, "DE", ledger)
        assert life.origin is LifeOrigin.ENGINE_FALLBACK
        assert ledger.get(life.provenance_ids[1]) == EngineDefaults.default_record(EngineParameter.FALLBACK_SERVICE_LIFE)

    def test_a_part_of_another_system_lives_that_class_life(self, database):
        """`lifetime_of_asset_class` reads and records the other class's row."""
        ledger = ProvenanceLedger()
        facts = replace(_heat_pump(), lifetime_of_asset_class=ComponentType.GAS_HEATER)
        life = ServiceLifeLookup.of_subject(database, "HP", facts, 2026, "DE", ledger)
        assert life.origin is LifeOrigin.COST_DATABASE
        assert ledger.get(life.provenance_ids[0]).parameter == "devices_DE.GAS_HEATER@2026.service_life_in_years"

    def test_no_override_and_no_row_fails(self, database):
        """A subject without a stated life and without a row cannot be given one."""
        with pytest.raises(CostDataError):
            ServiceLifeLookup.of_subject(database, "HP", _heat_pump(), 2026, "FR", ProvenanceLedger())


class TestRegisterStatement:
    """`RegisterStatement`: the age and size of a register asset as records."""

    @pytest.mark.parametrize(
        "origin, ledger_origin, detail_word",
        [
            (None, ParameterOrigin.CONFIG_OVERRIDE, "register states"),
            (InstallationYearOrigin.REQUEST, ParameterOrigin.REQUEST, "request states"),
            (InstallationYearOrigin.MID_LIFE_DEFAULT, ParameterOrigin.CONFIG_OVERRIDE, "mid-life"),
            (InstallationYearOrigin.CONSTRUCTION_YEAR_DEFAULT, ParameterOrigin.CONFIG_OVERRIDE, "construction year"),
        ],
    )
    def test_the_installation_year_says_where_it_came_from(self, origin, ledger_origin, detail_word):
        """A year the translator assumed must not read as one the request stated."""
        record = RegisterStatement.age_record(_asset(installation_year_origin=origin))
        assert (record.parameter, record.value, record.origin) == ("existing_assets.GAS_HEATER.installation_year", 2009.0, ledger_origin)
        assert record.source_text == RegisterStatement.SOURCE_TEXT and not record.source_ids and detail_word in (record.detail or "")

    def test_a_stated_age_is_recorded_instead_of_the_year(self):
        """A staged plan ages a subject an earlier stage bought by its stated age, which is what must be cited."""
        record = RegisterStatement.age_record(_asset(stated_age_in_years=3, installation_year_origin=InstallationYearOrigin.STAGE))
        assert (record.parameter, record.value, record.unit) == ("existing_assets.GAS_HEATER.stated_age_in_years", 3.0, "a")

    @pytest.mark.parametrize("replaced_by, said", [([], "at the plan's year 0"), ([ComponentType.HEAT_PUMP], "in the year it is replaced")])
    def test_a_stated_age_says_in_which_year_it_is_counted(self, replaced_by, said):
        """A kept part is that old at the start of the plan, a replaced one when it leaves."""
        record = RegisterStatement.age_record(_asset(stated_age_in_years=3, replaced_by_asset_classes=replaced_by))
        assert said in (record.detail or "")

    def test_the_size_is_recorded_in_the_register_unit(self):
        """The like-for-like price is the row's price at this size."""
        record = RegisterStatement.size_record(_asset())
        assert (record.parameter, record.value, record.unit, record.origin) == ("existing_assets.GAS_HEATER.size", 18.0, "kW", ParameterOrigin.CONFIG_OVERRIDE)

    def test_a_mid_life_year_also_cites_the_service_life_it_halves(self, database):
        """The year was derived from the class's life, so the life is part of its provenance."""
        ledger = ProvenanceLedger()
        ids = RegisterStatement.age_record_ids(_asset(installation_year_origin=InstallationYearOrigin.MID_LIFE_DEFAULT), database, "DE", 2026, ledger)
        assert [ledger.get(record_id).parameter for record_id in ids] == [
            "existing_assets.GAS_HEATER.installation_year",
            "devices_DE.GAS_HEATER@2026.service_life_in_years",
        ]

    def test_a_stated_year_cites_only_itself(self, database):
        """Only the mid-life default derives from a life."""
        ledger = ProvenanceLedger()
        assert len(RegisterStatement.age_record_ids(_asset(installation_year_origin=InstallationYearOrigin.REQUEST), database, "DE", 2026, ledger)) == 1


class TestAnywayRuleRecords:
    """`_anyway_rule_record_ids`: the share and the threshold that decide a replacement's credit."""

    def test_a_row_with_a_threshold_cites_both_of_its_fields(self, database):
        """Windows state their own five-year threshold."""
        ledger = ProvenanceLedger()
        entry = database.get_device_entry(ComponentType.WINDOWS_TRIPLE_GLAZED, 2026, "DE")
        ids = _anyway_rule_record_ids(entry, database, PARAMETERS, ledger)
        assert [ledger.get(record_id).parameter for record_id in ids] == [
            "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.energy_related_cost_share",
            "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.anyway_threshold_years_override",
        ]

    def test_a_row_without_a_threshold_cites_the_runs_threshold(self, database):
        """The heat pump row states none, so the engine's or the caller's threshold applies."""
        ledger = ProvenanceLedger()
        entry = database.get_device_entry(ComponentType.HEAT_PUMP, 2026, "DE")
        _share, threshold = _anyway_rule_record_ids(entry, database, replace(PARAMETERS, anyway_threshold_years=3.0), ledger)
        assert (ledger.get(threshold).parameter, ledger.get(threshold).origin) == ("parameters.anyway_threshold_years", ParameterOrigin.CONFIG_OVERRIDE)

    def test_a_subject_without_a_row_is_fully_energy_related_by_the_engine(self, database):
        """The share of a subject without a row is the engine's assumption, not the data's."""
        ledger = ProvenanceLedger()
        share, threshold = _anyway_rule_record_ids(None, database, PARAMETERS, ledger)
        assert ledger.get(share) == EngineDefaults.default_record(EngineParameter.ROWLESS_ENERGY_RELATED_COST_SHARE)
        assert ledger.get(threshold) == EngineDefaults.default_record(EngineParameter.ANYWAY_THRESHOLD)


class TestDeviceRowReads:
    """The context resolution records the VAT rate and the scaling exponent where it reads them."""

    def test_a_new_investment_records_the_rows_vat_rate(self, database):
        """The VAT rate a net-cost scheme strips comes from the row."""
        costing, ledger = _resolve(database, _heat_pump())
        assert [ledger.get(record_id).parameter for record_id in costing.ids_of(CostingInput.VAT_RATE)] == ["devices_DE.HEAT_PUMP@2026.vat_rate"]

    def test_a_subject_without_a_row_records_the_engines_vat_rate(self, database):
        """Without a row the VAT rate of 0 is the engine's assumption."""
        facts = _heat_pump(investment_cost_override_in_euro=UncertainValue.exact(9000.0), lifetime_override_in_years=18.0, override_source="offer")
        costing, ledger = _resolve(database, facts, parameters=replace(PARAMETERS, country="FR"))
        assert costing.vat_rate == 0.0
        assert ledger.get(costing.ids_of(CostingInput.VAT_RATE)[0]) == EngineDefaults.default_record(EngineParameter.ROWLESS_VAT_RATE)

    def test_a_kept_asset_records_no_vat_rate(self, database):
        """No subsidy funds a kept asset, so its VAT rate is not read."""
        register = ExistingAssetRegister(assets=[_asset(asset_class=ComponentType.HEAT_PUMP)])
        costing, _ledger = _resolve(database, _heat_pump(), InstallationContext.STATUS_QUO, register)
        assert not costing.ids_of(CostingInput.VAT_RATE)

    def test_a_scaling_exponent_is_cited_by_the_purchase(self, database):
        """A price that grows with the size to a power depends on that power."""
        scaled = database.with_overlays({"devices_DE.HEAT_PUMP@2026.scaling_exponent": 0.8}, "exponent")
        costing, ledger = _resolve(scaled, _heat_pump())
        assert "devices_DE.HEAT_PUMP@2026.scaling_exponent" in {ledger.get(record_id).parameter for record_id in costing.ids_of(CostingInput.PRICE)}

    def test_a_linear_price_records_no_exponent(self, database):
        """A row without an exponent is priced linearly and states no exponent to cite."""
        costing, ledger = _resolve(database, _windows())
        assert not any(ledger.get(record_id).parameter.endswith("scaling_exponent") for record_id in costing.ids_of(*CostingInput))

    def test_a_kept_asset_cites_its_age(self, database):
        """A kept asset's first replacement is dated by its age."""
        register = ExistingAssetRegister(assets=[_asset(asset_class=ComponentType.HEAT_PUMP, installation_year_origin=InstallationYearOrigin.REQUEST)])
        costing, ledger = _resolve(database, _heat_pump(), InstallationContext.STATUS_QUO, register)
        assert "existing_assets.HEAT_PUMP.installation_year" in {ledger.get(record_id).parameter for record_id in costing.ids_of(CostingInput.KEPT_ASSET_AGE)}


class TestTheAnywayCreditCitesWhatDecidedIt:
    """End to end on the report fixture: the windows replace windows of 1993 and earn a credit."""

    def test_the_credit_cites_share_threshold_age_and_size(self, database):
        """The credit exists because of the threshold and the age, and its basis is the row's price at the size."""
        result = EconomicEvaluator(database, PARAMETERS).evaluate(make_inputs(), Views.BROWNFIELD)
        assert {
            "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.energy_related_cost_share",
            "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.anyway_threshold_years_override",
            "existing_assets.WINDOWS_TRIPLE_GLAZED.installation_year",
            "existing_assets.WINDOWS_TRIPLE_GLAZED.size",
        } <= _cited(result, CostCategory.ANYWAY_COST_CREDIT, "Envelope.Windows")

    def test_a_replaced_assets_scaling_exponent_is_cited_by_its_credit(self, database):
        """A like-for-like price that scales with size to a power depends on that exponent."""
        scaled = database.with_overlays({"devices_DE.WINDOWS_TRIPLE_GLAZED@2026.scaling_exponent": 0.85}, "exponent")
        result = EconomicEvaluator(scaled, PARAMETERS).evaluate(make_inputs(), Views.BROWNFIELD)
        assert "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.scaling_exponent" in _cited(
            result, CostCategory.ANYWAY_COST_CREDIT, "Envelope.Windows"
        )


class TestSubsidyEntriesCiteTheirBasis:
    """`award_provenance_ids`: a share of an eligible cost cites the cost, and a net-cost scheme the VAT rate."""

    @staticmethod
    def _costing():
        """A costing with distinct ids for price (1), installation (2), removal (3), VAT rate (4), maintenance rate (6) and life (8)."""
        input_ids = {
            CostingInput.PRICE: (1,),
            CostingInput.INSTALLATION: (2,),
            CostingInput.REMOVAL: (3,),
            CostingInput.VAT_RATE: (4,),
            CostingInput.MAINTENANCE_RATE: (6,),
            CostingInput.SERVICE_LIFE: (8,),
        }
        return replace(_resolve(CostDatabase(), _heat_pump())[0], input_ids=input_ids)

    def test_a_lump_sum_cites_only_its_scheme(self):
        """An amount that is not computed on a cost depends on nothing but the scheme."""
        scheme = make_scheme("LUMP", Condition(kind="all"), BenefitKind.LUMP_SUM, LumpSumBenefit(amount=500.0))
        award = SubsidyAward(scheme_id="LUMP", payout_kind=PayoutKind.UPFRONT_GRANT)
        assert award_provenance_ids(9, award, scheme, self._costing()) == (9,)

    def test_the_inputs_join_the_scheme_and_the_cost(self):
        """The answers a condition read are cited by a lump sum and by a share alike."""
        lump = make_scheme("LUMP", Condition(kind="all"), BenefitKind.LUMP_SUM, LumpSumBenefit(amount=500.0))
        assert award_provenance_ids(9, SubsidyAward(scheme_id="LUMP", payout_kind=PayoutKind.UPFRONT_GRANT), lump, self._costing(), (7, 5)) == (5, 7, 9)
        share = make_scheme("SHARE", Condition(kind="all"))
        award = SubsidyAward(scheme_id="SHARE", payout_kind=PayoutKind.UPFRONT_GRANT, eligible_basis_in_euro=UncertainValue.exact(1000.0))
        assert award_provenance_ids(9, award, share, self._costing(), (5,)) == (1, 2, 3, 5, 9)

    def test_a_gross_share_cites_the_purchase_and_the_removal(self):
        """The default categories count the removal."""
        scheme = make_scheme("SHARE", Condition(kind="all"))
        award = SubsidyAward(scheme_id="SHARE", payout_kind=PayoutKind.UPFRONT_GRANT, eligible_basis_in_euro=UncertainValue.exact(1000.0))
        assert award_provenance_ids(9, award, scheme, self._costing()) == (1, 2, 3, 9)

    def test_a_net_share_of_the_investment_also_cites_the_vat_rate(self):
        """The VAT rate is stripped from the basis; the removal is not counted."""
        spec = EligibleCostSpec(categories=[CostCategory.INVESTMENT], basis="NET")
        scheme = make_scheme("NET", Condition(kind="all"), eligible_cost=spec)
        award = SubsidyAward(scheme_id="NET", payout_kind=PayoutKind.UPFRONT_GRANT, eligible_basis_in_euro=UncertainValue.exact(1000.0))
        assert award_provenance_ids(9, award, scheme, self._costing()) == (1, 2, 4, 9)

    def test_an_evaluated_net_grant_cites_the_heat_pumps_vat_rate(self, database):
        """End to end: a 30 % net-cost grant on the fixture's heat pump."""
        scheme = make_scheme("NET", Condition(kind="all"), benefit=ShareBenefit(rate=0.3), eligible_cost=EligibleCostSpec(basis="NET"))
        result = EconomicEvaluator(database, PARAMETERS, make_catalog([scheme])).evaluate(make_inputs(), Views.BROWNFIELD)
        assert {"devices_DE.HEAT_PUMP@2026.vat_rate", "HeatPump.investment_cost_override_in_euro"} <= _cited(result, CostCategory.SUBSIDY, "HeatPump")


class TestEnergyBillReads:
    """The carbon-price entries and the macroeconomic working price cite what they are computed from."""

    def test_a_carbon_price_entry_cites_the_emission_factor_and_the_exposure(self, database):
        """The carbon price is exposure times emission factor times the path point times the purchase."""
        result = EconomicEvaluator(database, PARAMETERS).evaluate(_gas_inputs(), Views.BROWNFIELD)
        cited = _cited(result, CostCategory.ENERGY_CO2_PRICE)
        assert {
            "energy_prices_DE.NATURAL_GAS@2026.emission_factor_in_kg_per_kwh",
            "energy_prices_DE.NATURAL_GAS@2026.co2_price_exposure",
            "simulation.NATURAL_GAS.energy_bought",
        } <= cited
        assert any(parameter.startswith("co2_price_paths.") for parameter in cited)

    def test_the_macroeconomic_working_price_cites_the_share_it_is_stripped_of(self, database):
        """The macroeconomic view removes taxes and levies by this share."""
        view = Perspective(id="macro", installation_context=InstallationContext.BROWNFIELD, accounting=Accounting.MACROECONOMIC)
        result = EconomicEvaluator(database, PARAMETERS).evaluate(_gas_inputs(), view)
        assert "energy_prices_DE.NATURAL_GAS@2026.tax_and_levy_share" in _cited(result, CostCategory.ENERGY_WORKING, "NATURAL_GAS")
        assert result.ledger is not None
        assert "energy_prices_DE.NATURAL_GAS@2026.co2_price_exposure" not in {record.parameter for record in result.ledger.records}

    def test_a_stated_all_in_price_cites_the_carbon_price_taken_off_it(self, database):
        """The billed working price is the stated price less exposure x emission factor x the year-1 path point."""
        stated = StatedEnergyPrice(working_price_in_euro_per_kwh=UncertainValue.exact(0.15))
        parameters = replace(PARAMETERS, energy_prices={EnergyCarrier.NATURAL_GAS: stated})
        result = EconomicEvaluator(database, parameters).evaluate(_gas_inputs(), Views.BROWNFIELD)
        cited = _cited(result, CostCategory.ENERGY_WORKING, "NATURAL_GAS")
        assert {"energy_prices_DE.NATURAL_GAS@2026.co2_price_exposure", "energy_prices_DE.NATURAL_GAS@2026.emission_factor_in_kg_per_kwh"} <= cited
        assert any(parameter.startswith("co2_price_paths.") and parameter.endswith("@2026") for parameter in cited)


class TestPriceRowReads:
    """`default_contract` and `year_one_co2_price_per_kwh` record each row value they read when given a ledger."""

    def test_the_default_contract_records_the_row_and_its_feed_in_row(self, database):
        """The German electricity contract copies the working price, the standing charge, and the feed-in rate and kind."""
        ledger = ProvenanceLedger()
        default_contract(EnergyCarrier.ELECTRICITY, 2026, database, "DE", ledger)
        parameters = {record.parameter.split("@", 1)[0] + "." + record.parameter.rsplit(".", 1)[1] for record in ledger.records}
        assert parameters == {
            "energy_prices_DE.ELECTRICITY.working_price_in_euro_per_kwh",
            "energy_prices_DE.ELECTRICITY.standing_charge_in_euro_per_year",
            "energy_prices_DE.ELECTRICITY_FEED_IN.working_price_in_euro_per_kwh",
            "energy_prices_DE.ELECTRICITY_FEED_IN.feed_in_kind",
        }

    def test_the_year_one_carbon_price_records_what_it_multiplies(self, database):
        """Gas: exposure, emission factor and the price basis year's path point."""
        ledger = ProvenanceLedger()
        entry = database.get_energy_price(EnergyCarrier.NATURAL_GAS, 2026, "DE")
        assert year_one_co2_price_per_kwh(entry, PARAMETERS, database, 2026, ledger) > 0
        parameters = {record.parameter for record in ledger.records}
        assert {"energy_prices_DE.NATURAL_GAS@2026.co2_price_exposure", "energy_prices_DE.NATURAL_GAS@2026.emission_factor_in_kg_per_kwh"} <= parameters
        assert any(parameter.startswith("co2_price_paths.") and parameter.endswith("@2026") for parameter in parameters)

    def test_without_carbon_pricing_nothing_is_read_or_recorded(self, database):
        """Scenario "none" prices no carbon, so the exposure is not asked."""
        ledger = ProvenanceLedger()
        entry = database.get_energy_price(EnergyCarrier.NATURAL_GAS, 2026, "DE")
        assert year_one_co2_price_per_kwh(entry, replace(PARAMETERS, co2_price_scenario="none"), database, 2026, ledger) == 0.0
        assert not ledger.records


class TestAllocationReads:
    """The tenant and landlord split and the levy caps cite the shares and facts they are computed from."""

    def test_a_tenancy_fact_cites_the_economic_context(self):
        """Each fact is the caller's statement, in its own unit."""
        record = TenancyFact.LIVING_AREA.record(70)
        assert (record.parameter, record.value, record.unit, record.origin) == ("economic_context.living_area_in_m2", 70.0, "m2", ParameterOrigin.CONFIG_OVERRIDE)
        assert {fact.unit for fact in TenancyFact} == {"kg/(m2*a)", "m2", "EUR/(m2*month)"}

    def test_a_split_entry_cites_its_share_once_tenant_first(self):
        """The docstring example; an id the entry already cites is not repeated."""
        entry = CashFlowEntry(year=1, amount_in_euro=UncertainValue.exact(100.0), category=CostCategory.ENERGY_CO2_PRICE, subject="NATURAL_GAS", provenance_ids=(3,))
        parts = split_between_tenant_and_landlord(entry, 0.7, (8, 3, 9))
        assert len(parts) == 2
        tenant, landlord = parts[0], parts[1]
        assert (tenant.payer, tenant.amount_in_euro.best_estimate, landlord.payer) == (Actor.TENANT, 70.0, Actor.LANDLORD)
        assert landlord.amount_in_euro.best_estimate == pytest.approx(30.0)
        assert tenant.provenance_ids == landlord.provenance_ids == (3, 8, 9)

    @pytest.mark.parametrize("share, payers", [(1.0, [Actor.TENANT]), (0.0, [Actor.LANDLORD])])
    def test_a_whole_share_leaves_one_entry(self, share, payers):
        """A zero part is not booked."""
        entry = CashFlowEntry(year=1, amount_in_euro=UncertainValue.exact(100.0), category=CostCategory.MAINTENANCE, subject="HP")
        assert [part.payer for part in split_between_tenant_and_landlord(entry, share, (1,))] == payers

    @pytest.mark.parametrize("emissions, share", [(5.0, 1.0), (34.0, 0.5), (60.0, 0.05)])
    def test_the_tier_is_chosen_by_the_intensity(self, emissions, share):
        """The shipped table: below 12 the tenant pays all, above the last bound 5 %."""
        tier = DE2024Ruleset.load().co2_tier_for(emissions)
        assert tier is not None and tier.tenant_share == share

    def test_no_intensity_or_no_table_is_no_tier(self):
        """Without either, the engine's share applies."""
        assert DE2024Ruleset.load().co2_tier_for(None) is None
        assert DE2024Ruleset(co2_tiers=[]).co2_tier_for(30.0) is None

    def test_the_shipped_tier_is_a_file_record_with_the_intensity(self):
        """The tier cites the file's block and names its bound; the intensity cites the economic context."""
        records = DE2024Ruleset.load().co2_split_records(25.0)
        assert len(records) == 2
        tier, intensity = records[0], records[1]
        assert (tier.parameter, tier.value, tier.origin) == ("allocation_DE_2024.co2_cost_split_tiers.tenant_share", 0.7, ParameterOrigin.DATABASE_ENTRY)
        assert "below 27" in (tier.detail or "") and tier.evidence_class is not None
        assert intensity == TenancyFact.BUILDING_EMISSIONS.record(25.0)

    def test_without_a_tier_the_share_is_the_engines(self):
        """An unknown intensity or an empty tier table puts the whole carbon price on the tenant without recording emissions."""
        expected = [EngineDefaults.default_record(EngineParameter.TENANT_CO2_SHARE_WITHOUT_TIER)]
        assert DE2024Ruleset.load().co2_split_records(None) == expected
        assert DE2024Ruleset(co2_tiers=[]).co2_split_records(25.0) == expected

    def test_the_maintenance_share_has_three_origins(self):
        """From the file, from the engine for a country without a file, and in memory for a ruleset built in Python."""
        assert DE2024Ruleset.load().maintenance_share_record().origin is ParameterOrigin.DATABASE_ENTRY
        fallback = get_ruleset(True, "IE")
        assert isinstance(fallback, DE2024Ruleset)
        assert fallback.maintenance_share_record() == EngineDefaults.default_record(EngineParameter.FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE)
        in_memory = DE2024Ruleset(co2_tiers=[Co2CostSplitTier(None, 0.4)]).maintenance_share_record()
        assert (in_memory.origin, in_memory.parameter) == (ParameterOrigin.IN_MEMORY_DEFINITION, "allocation_DE_2024.maintenance_apportionable_share")

    def test_the_levy_cites_area_and_rent_only_when_they_cap_it(self):
        """Without a living area the levy is uncapped and the rent is not read."""
        ruleset = DE2024Ruleset.load()
        capped = ruleset.with_recorded_inputs(AllocationContext(horizon_years=2, living_area_in_m2=70.0, current_cold_rent_in_euro_per_m2_month=6.0), ProvenanceLedger())
        uncapped = ruleset.with_recorded_inputs(AllocationContext(horizon_years=2, current_cold_rent_in_euro_per_m2_month=6.0), ProvenanceLedger())
        assert len(capped.levy_provenance_ids) == len(uncapped.levy_provenance_ids) + 2

    def test_an_owner_occupier_records_nothing(self):
        """An owner-occupier's allocation reads nothing but the timeline."""
        context = AllocationContext(horizon_years=2)
        ledger = ProvenanceLedger()
        assert OwnerOccupierRuleset().with_recorded_inputs(context, ledger) is context and len(ledger) == 0

    def test_an_evaluated_landlord_view_cites_shares_and_facts(self, database):
        """End to end with a gas bill: the split carbon price, the split maintenance and the capped levy."""
        inputs = _gas_inputs()
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, Views.LANDLORD)
        assert {
            "allocation_DE_2024.co2_cost_split_tiers.tenant_share",
            "economic_context.building_specific_emissions_in_kg_per_m2_a",
        } <= _cited(result, CostCategory.ENERGY_CO2_PRICE)
        assert "allocation_DE_2024.maintenance_apportionable_share" in _cited(result, CostCategory.MAINTENANCE)
        assert {"economic_context.living_area_in_m2", "economic_context.current_cold_rent_in_euro_per_m2_month"} <= _cited(
            result, CostCategory.MODERNIZATION_LEVY
        )


class TestStagedPlanServiceLives:
    """The staged plan's residual values and subject lives record the life they read."""

    def test_a_residual_value_cites_the_life_it_is_written_down_over(self, database):
        """The windows are priced from the row, so their residual cites the row's life."""
        stages = [Stage(inputs=make_inputs(), from_year=0, label="reference"), Stage(inputs=make_inputs(), from_year=3, label="package")]
        result = StagedEvaluator(database).evaluate(stages, PARAMETERS, Views.BROWNFIELD, None, plan_start_year=2027)
        residuals = [entry for entry in result.plan.timeline.entries if entry.category is CostCategory.RESIDUAL_VALUE and entry.subject == "Envelope.Windows"]
        assert residuals and result.ledger is not None
        cited = {result.ledger.get(record_id).parameter for entry in residuals for record_id in entry.provenance_ids}
        assert "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.service_life_in_years" in cited

    def test_every_subject_life_is_in_the_plans_ledger(self, database):
        """The lives the document publishes are recorded in the ledger it publishes beside them."""
        boiler = SubjectCostFacts("Boiler", _heat_pump(lifetime_override_in_years=17.0, override_source="offer"))
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[boiler])
        result = StagedEvaluator(database).evaluate([Stage(inputs=inputs, from_year=0, label="reference")], PARAMETERS, Views.BROWNFIELD, None)
        assert result.ledger is not None
        assert ParameterProvenance.of_override("Boiler", "lifetime_override_in_years", 17.0, "offer", "a") in result.ledger.records

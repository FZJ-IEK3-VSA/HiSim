"""The engine defaults, the escalation rates and the CO2 path points are ledger records that the entries cite.

Before these records existed, the horizon, the interest rate, the escalation rates, the CO2 damage cost, the anyway
threshold and the fallback service life entered every evaluation without a trace in `cost_provenance.json`, the
rate an entry was escalated with was nowhere on the entry, and a CO2 price entry did not say which point of the
price path it was priced at. The tests check the record of each such value, the origin it states (engine default,
configuration or data file) and that the entries built with it cite it.
"""

import json
import os
import shutil
from dataclasses import replace

import pytest

from hisim.economics.calculators.context_resolution import ContextResolutionConstants
from hisim.economics.calculators.energy import build_energy_flows, priced_contract
from hisim.economics.calculators.escalation import EscalationRecords, RecordedRate
from hisim.economics.calculators.year_zero_price_level import YearZeroPriceLevel
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import Co2PricePath
from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.evaluator import EconomicEvaluator
from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import LifecycleCostResult
from hisim.economics.tariffs import SupplyKind, TariffContract, TariffSupply
from hisim.economics.timeline import CashFlowEntry, CostCategory
from hisim.contracts.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType
from tests.test_economics_report_goldens import PARAMETERS, make_inputs

pytestmark = pytest.mark.base


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


def _gas_result(database: CostDatabase, parameters: EconomicParameters) -> LifecycleCostResult:
    """Evaluate the report fixture (a heat pump and windows replacing registered assets) with a gas bill added."""
    inputs = make_inputs()
    inputs.billing.append(BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=12000.0))
    perspective = Perspective(id="brownfield", installation_context=InstallationContext.BROWNFIELD, subsidy_mode=SubsidyMode.none())
    return EconomicEvaluator(database, parameters).evaluate(inputs, perspective)


def _parameter_of(result: LifecycleCostResult, record_id: int) -> str:
    """The parameter path of one ledger record of a result."""
    assert result.ledger is not None
    return result.ledger.get(record_id).parameter


class TestEngineDefaultRecords:
    """An assumption the caller left alone is an engine default; one the caller changed is a configuration."""

    def test_an_unset_assumption_is_an_engine_default_citing_the_default_table(self):
        """The record would cite no source, or carry no rating, if the exemption of engine defaults had survived."""
        record = EngineDefaults.record_for(EconomicParameters(), EngineParameter.INTEREST_RATE)
        assert record == ParameterProvenance(
            parameter="parameters.interest_rate",
            value=0.03,
            origin=ParameterOrigin.ENGINE_DEFAULT,
            source_ids=("src_expert_engine_defaults",),
            unit="1/a",
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.HUMAN,
        )

    def test_a_set_assumption_is_a_configuration_naming_the_default_it_replaces(self):
        """A caller's 5 % would be passed off as the engine's judgement if the origin were not told apart."""
        record = EngineDefaults.record_for(EconomicParameters(interest_rate=0.05), EngineParameter.INTEREST_RATE)
        assert record.origin is ParameterOrigin.CONFIG_OVERRIDE
        assert record.value == 0.05
        assert (record.source_ids, record.source_text) == ((), EngineDefaults.CONFIGURED_SOURCE_TEXT)
        assert record.detail == "replaces the engine default 0.03"
        assert record.evidence_class is None and record.author is None

    @pytest.mark.parametrize(
        ("parameter", "value", "unit"),
        [
            (EngineParameter.OBSERVATION_PERIOD, 20.0, "a"),
            (EngineParameter.GENERAL_PRICE_ESCALATION_RATE, 0.02, "1/a"),
            (EngineParameter.INVESTMENT_PRICE_ESCALATION_RATE, 0.02, "1/a"),
            (EngineParameter.FEED_IN_ESCALATION_RATE, 0.0, "1/a"),
            (EngineParameter.CO2_DAMAGE_COST, 250.0, "EUR/t"),
            (EngineParameter.ANYWAY_THRESHOLD, 2.0, "a"),
            (EngineParameter.FALLBACK_SERVICE_LIFE, 20.0, "a"),
        ],
    )
    def test_each_default_has_its_value_and_unit(self, parameter, value, unit):
        """A wrong unit or a value read from the wrong field would publish a wrong input."""
        record = EngineDefaults.record_for(EconomicParameters(), parameter)
        assert (record.value, record.unit, record.origin) == (value, unit, ParameterOrigin.ENGINE_DEFAULT)
        assert EngineDefaults.value_of(EconomicParameters(), parameter) == value

    def test_the_fallback_service_life_the_engine_applies_is_the_recorded_one(self):
        """The ledger would state one life while the calculator assumed another if the two constants drifted."""
        assert ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS == EngineDefaults.FALLBACK_SERVICE_LIFE_IN_YEARS

    def test_the_configured_record_states_the_callers_source(self):
        """A per-carrier rate the caller set would enter the ledger unsourced, which the ledger refuses."""
        record = EngineDefaults.configured_record("parameters.energy_price_escalation_rates.ELECTRICITY", 0.04, "1/a", None)
        assert record.origin is ParameterOrigin.CONFIG_OVERRIDE
        assert (record.source_ids, record.source_text) == ((), "set by the caller in EconomicParameters")
        assert ProvenanceLedger().record(record) == 0

    def test_every_evaluation_records_the_seven_defaults_once(self):
        """A second call would add duplicates, or an assumption would be missing from cost_provenance.json."""
        ledger = ProvenanceLedger()
        first = EngineDefaults.record_evaluation_defaults(ledger, EconomicParameters())
        second = EngineDefaults.record_evaluation_defaults(ledger, EconomicParameters())
        assert first == second
        assert len(ledger) == 7
        assert {record.parameter for record in ledger.records} == {parameter.parameter_path for parameter in EngineDefaults.EVALUATION_PARAMETERS}

    def test_an_engine_default_without_sources_is_refused(self):
        """An unsourced engine default would enter a calculation again if its exemption returned."""
        assert ParameterOrigin.ENGINE_DEFAULT.requires_sources
        assert ParameterOrigin.ENGINE_DEFAULT.requires_evidence
        with pytest.raises(ValueError, match="has no source ids"):
            ProvenanceLedger().record(ParameterProvenance(parameter="parameters.interest_rate", value=0.03, origin=ParameterOrigin.ENGINE_DEFAULT))

    def test_the_registry_holds_the_default_table(self, database):
        """Every engine default would cite a source the reports cannot resolve."""
        entry = database.sources.entries[EngineDefaults.SOURCE_ID]
        assert (entry.kind, entry.authorship.author) == ("EXPERT_ESTIMATE", EvidenceAuthor.HUMAN)


class TestDiscountingParameters:
    """The interest rate and the horizon behind a present value are listed beside its entries."""

    def test_the_records_are_found_in_order(self):
        """The report would list nothing, or the horizon before the rate, if the lookup missed the records."""
        ledger = ProvenanceLedger()
        EngineDefaults.record_evaluation_defaults(ledger, EconomicParameters(observation_period_in_years=30))
        records = EngineDefaults.discounting_records(ledger)
        assert [(record.parameter, record.value, record.origin) for record in records] == [
            ("parameters.interest_rate", 0.03, ParameterOrigin.ENGINE_DEFAULT),
            ("parameters.observation_period_in_years", 30.0, ParameterOrigin.CONFIG_OVERRIDE),
        ]

    def test_an_archived_ledger_has_none(self):
        """A ledger written before the defaults were recorded would fail to explain."""
        assert not EngineDefaults.discounting_records(ProvenanceLedger())

    def test_explain_fills_them(self, database):
        """`ProvenanceReport.discounting_parameters` stayed empty although every present value is discounted."""
        result = _gas_result(database, replace(PARAMETERS, interest_rate=0.05))
        report = result.explain("total_npv_in_euro")
        assert [(record.parameter, record.value) for record in report.discounting_parameters] == [
            ("parameters.interest_rate", 0.05),
            ("parameters.observation_period_in_years", 20.0),
        ]
        assert "discounting/aggregation parameters" in report.render_text()

    def test_explain_resolves_discounting_parameter_sources(self, database):
        """Explaining a category whose entries cite no engine defaults still resolves discounting sources."""
        result = _gas_result(database, replace(PARAMETERS, interest_rate=0.05))
        report = result.explain("npv_by_category[INVESTMENT]")
        resolved_ids = {source.source_id for source in report.sources}
        for parameter in report.discounting_parameters:
            assert set(parameter.source_ids) <= resolved_ids
        assert EngineDefaults.SOURCE_ID in resolved_ids
        assert any(parameter.source_text == EngineDefaults.CONFIGURED_SOURCE_TEXT for parameter in report.discounting_parameters)


class TestEscalationRecords:
    """The rate an entry escalates with is a record of the step of the fallback chain that produced it."""

    def test_a_rate_of_the_country_file_is_a_database_record(self, database):
        """The gas rate would be cited without the evidence of the escalation file it comes from."""
        ledger = ProvenanceLedger()
        rate = EscalationRecords(ledger, EconomicParameters(country="DE"), database).carrier(EnergyCarrier.NATURAL_GAS)
        record = ledger.get(rate.provenance_id)
        assert rate.rate == 0.03
        assert (record.parameter, record.data_file, record.unit) == ("escalation_defaults_DE.carriers.NATURAL_GAS", "escalation_defaults_DE.json#carriers", "1/a")
        assert record.origin is ParameterOrigin.DATABASE_ENTRY
        assert record.source_ids == database.get_escalation_defaults("DE").statement_for("carrier_rates").source_ids

    def test_the_country_default_record_copies_the_table_block(self, database):
        """The record of a defaults-file rate would carry the wrong class or author if it did not copy the block."""
        defaults = database.get_escalation_defaults("IE")
        record = EscalationRecords.country_default_record(defaults, "carrier_rates", "ELECTRICITY", 0.02)
        statement = defaults.statement_for("carrier_rates")
        assert record.parameter == "escalation_defaults_IE.carriers.ELECTRICITY"
        assert (record.evidence_class, record.author, record.source_ids) == (statement.evidence_class, statement.authorship.author, statement.source_ids)

    def test_a_configured_rate_is_a_configuration(self, database):
        """A caller's per-carrier rate would be cited as the escalation file's."""
        ledger = ProvenanceLedger()
        parameters = EconomicParameters(country="DE", energy_price_escalation_rates={EnergyCarrier.NATURAL_GAS: 0.05})
        rate = EscalationRecords(ledger, parameters, database).carrier(EnergyCarrier.NATURAL_GAS)
        record = ledger.get(rate.provenance_id)
        assert (rate.rate, record.parameter, record.origin) == (0.05, "parameters.energy_price_escalation_rates.NATURAL_GAS", ParameterOrigin.CONFIG_OVERRIDE)

    def test_a_country_without_a_file_falls_back_to_the_general_rate_record(self, database):
        """The fallback to the general rate would be hidden, or recorded as something other than the engine default it is."""
        ledger = ProvenanceLedger()
        parameters = EconomicParameters(country="XX")
        assert not database.get_escalation_defaults("XX").carrier_rates
        rates = EscalationRecords(ledger, parameters, database)
        carrier = rates.carrier(EnergyCarrier.ELECTRICITY)
        investment = rates.investment(ComponentType.HEAT_PUMP)
        assert carrier == RecordedRate(0.02, EngineDefaults.record(ledger, parameters, EngineParameter.GENERAL_PRICE_ESCALATION_RATE))
        assert investment == RecordedRate(0.02, EngineDefaults.record(ledger, parameters, EngineParameter.INVESTMENT_PRICE_ESCALATION_RATE))
        assert ledger.get(carrier.provenance_id).origin is ParameterOrigin.ENGINE_DEFAULT

    def test_the_feed_in_rate_follows_the_kind_of_feed_in(self, database):
        """A market-linked revenue would cite the configured feed-in rate it does not escalate with, or the reverse."""
        for country, expected in (("DE", "parameters.feed_in_escalation_rate"), ("IE", "escalation_defaults_IE.carriers.ELECTRICITY")):
            ledger = ProvenanceLedger()
            parameters = EconomicParameters(country=country)
            contract = priced_contract(EnergyCarrier.ELECTRICITY, 2026, database, parameters)
            rate = EscalationRecords(ledger, parameters, database).feed_in(contract)
            assert ledger.get(rate.provenance_id).parameter == expected

    def test_the_spread_and_grid_fee_rates_are_recorded_only_when_set(self, database):
        """An unset spread or grid-fee rate would be recorded as a configuration although the chain applied another rate."""
        ledger = ProvenanceLedger()
        unset = EscalationRecords(ledger, EconomicParameters(country="DE"), database)
        assert unset.spread(EnergyCarrier.ELECTRICITY) == unset.carrier(EnergyCarrier.ELECTRICITY)
        assert unset.grid_fee() == unset.general()
        configured = EscalationRecords(ledger, EconomicParameters(country="DE", spread_escalation_rate=0.01, grid_fee_escalation_rate=0.015), database)
        assert ledger.get(configured.spread(EnergyCarrier.ELECTRICITY).provenance_id).parameter == "parameters.spread_escalation_rate"
        assert ledger.get(configured.grid_fee().provenance_id).value == 0.015

    def test_every_escalated_entry_cites_its_rate(self, database):
        """An entry would carry an escalated amount with no record of the rate that escalated it."""
        result = _gas_result(database, PARAMETERS)
        expected = {
            CostCategory.MAINTENANCE: "parameters.general_price_escalation_rate",
            CostCategory.ENERGY_STANDING: "parameters.general_price_escalation_rate",
            CostCategory.REPLACEMENT: "parameters.investment_price_escalation_rate",
            CostCategory.RESIDUAL_VALUE: "parameters.investment_price_escalation_rate",
            CostCategory.ANYWAY_COST_CREDIT: "parameters.investment_price_escalation_rate",
        }
        seen = set()
        for entry in result.timeline.entries:
            parameters = {_parameter_of(result, record_id) for record_id in entry.provenance_ids}
            if entry.category in expected:
                assert expected[entry.category] in parameters, entry
                seen.add(entry.category)
            if entry.category is CostCategory.ENERGY_WORKING:
                assert f"escalation_defaults_DE.carriers.{entry.subject}" in parameters, entry
                seen.add(entry.category)
        assert seen == set(expected) | {CostCategory.ENERGY_WORKING}

    def test_flexibility_without_spread_rate_does_not_duplicate_carrier_rate(self, database):
        """When flexibility > 0 and spread_escalation_rate is unset, the carrier rate is cited once per entry."""
        contract = TariffContract(
            id="dynamic_test",
            carrier=EnergyCarrier.ELECTRICITY,
            country="DE",
            region=None,
            valid_from_year=2026,
            supply=TariffSupply(
                kind=SupplyKind.DYNAMIC,
                spot_series="test",
                markup_in_euro_per_kwh=UncertainValue.exact(0.02),
            ),
            standing_charge_in_euro_per_year=UncertainValue.exact(0.0),
            source_ids=("src_ai_estimates",),
        )
        billing = [
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY,
                energy_bought_in_kwh=1000.0,
                cost_integrated_in_euro=70.0,
                mean_spot_price_in_euro_per_kwh=0.08,
            )
        ]
        params = EconomicParameters(country="DE", price_basis_year=2026, observation_period_in_years=3)
        ledger = ProvenanceLedger()
        flows = build_energy_flows(
            billing=billing,
            tariff_contracts={EnergyCarrier.ELECTRICITY: contract},
            simulated_period_fraction=1.0,
            ledger=ledger,
            database=database,
            parameters=params,
            price_basis_year=2026,
            horizon=3,
            macro=False,
        )
        working_entries = [entry for entry in flows.entries if entry.category is CostCategory.ENERGY_WORKING]
        assert working_entries
        assert flows.raw_flexibility_value_by_carrier[EnergyCarrier.ELECTRICITY.value] > 0
        for entry in working_entries:
            assert len(entry.provenance_ids) == len(set(entry.provenance_ids))


class TestCo2PricePoints:
    """A CO2 price entry cites the path point it was priced at, and that point's segment states its own sources."""

    def test_the_point_at_a_year_is_the_last_one_before_it(self):
        """A wrong step would cite a point other than the one that priced the year."""
        path = Co2PricePath(country="DE", name="central", points=[(2026, 65.0), (2027, 85.0), (2030, 120.0)])
        assert path.point_at(2025) is None
        assert path.point_at(2029) == (2027, 85.0)
        assert path.point_at(2050) == (2030, 120.0)
        assert (path.price(2025), path.price(2029)) == (0.0, 85.0)

    def test_a_national_and_a_shared_point_cite_their_own_sources(self, database):
        """The EU corridor would be cited as the German statute, or the reverse."""
        path = database.get_co2_price_path("DE", "central")
        national = CostDatabase.co2_price_record(path, 2026)
        shared = CostDatabase.co2_price_record(path, 2031)
        assert (national.parameter, national.value, national.source_ids) == ("co2_price_paths.DE.central@2026", 65.0, ("src_nehs_ets2",))
        assert (shared.parameter, shared.value, shared.source_ids) == ("co2_price_paths.eu_shared.ets2_central@2030", 120.0, ("src_expert_eu_ets2_corridor",))
        assert (shared.unit, shared.data_file, shared.evidence_class, shared.author) == (
            "EUR/t",
            "co2_price_paths.json#eu_shared/ets2_central",
            EvidenceClass.JUDGEMENT,
            EvidenceAuthor.HUMAN,
        )

    def test_a_year_before_the_first_point_has_no_record(self, database):
        """A price of 0 before the path starts would be cited as if a point stated it."""
        with pytest.raises(CostDataError, match="no recorded point at or before 2000"):
            CostDatabase.co2_price_record(database.get_co2_price_path("DE", "central"), 2000)

    def test_the_shared_segment_is_registered_as_an_estimate(self, database):
        """The EU corridor would claim a published source although no source states it."""
        entry = database.sources.entries["src_expert_eu_ets2_corridor"]
        assert (entry.kind, entry.authorship.author) == ("EXPERT_ESTIMATE", EvidenceAuthor.HUMAN)

    def test_every_co2_price_entry_cites_its_point(self, database):
        """A CO2 price entry would cite the energy price only, not the carbon price it was computed with."""
        result = _gas_result(database, PARAMETERS)
        co2_entries = [entry for entry in result.timeline.entries if entry.category is CostCategory.ENERGY_CO2_PRICE]
        assert co2_entries
        path = database.get_co2_price_path("DE", "central")
        for entry in co2_entries:
            point_year = path.point_at(2026 + entry.year - 1)[0]
            cited = {_parameter_of(result, record_id) for record_id in entry.provenance_ids}
            assert any(parameter.endswith(f"@{point_year}") for parameter in cited), entry


class TestCo2PathLoader:
    """The loader reads one statement per EU segment and refuses a year two segments define."""

    @staticmethod
    def _clone_with(tmp_path, change) -> str:
        """Copy the shipped database and edit its CO2 path file."""
        directory = str(tmp_path / "cost_database")
        shutil.copytree(CostDatabase.DEFAULT_PATH, directory)
        path = os.path.join(directory, "co2_price_paths.json")
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        change(data)
        with open(path, "w", encoding="utf-8") as file:
            json.dump(data, file)
        return directory

    def test_a_segment_without_sources_is_refused(self, tmp_path):
        """An EU segment could enter a calculation unsourced."""
        directory = self._clone_with(tmp_path, lambda data: data["eu_shared"]["ets2_low"].pop("source_ids"))
        with pytest.raises(CostDataError, match="eu_shared/ets2_low has no source_ids"):
            CostDatabase(directory)

    def test_a_year_defined_by_a_path_and_its_segment_is_refused(self, tmp_path):
        """Two points of one year would leave it open which one, and which source, prices it."""
        directory = self._clone_with(tmp_path, lambda data: data["countries"]["DE"]["central"]["points"].update({"2030": 100}))
        with pytest.raises(CostDataError, match=r"the years \[2030\] are defined both"):
            CostDatabase(directory)


class TestYearZeroShift:
    """A staged plan's shift into year-0 money cites the rate and the path point it applies."""

    def test_a_shifted_purchase_cites_its_investment_rate(self, database):
        """A year-0 purchase scaled by the investment rate would not say so."""
        level = YearZeroPriceLevel(years=2, parameters=EconomicParameters(country="DE"), database=database, price_basis_year=2026, ledger=ProvenanceLedger())
        level.subject_rates["HeatPump"] = RecordedRate(rate=0.02, provenance_id=7)
        entry = CashFlowEntry(year=0, amount_in_euro=UncertainValue.exact(100.0), category=CostCategory.INVESTMENT, subject="HeatPump", provenance_ids=(1,))
        shifted = level.entry(entry)
        assert shifted.provenance_ids == (1, 7)
        assert shifted.amount_in_euro.best_estimate == pytest.approx(100.0 * 1.02**2)

    def test_a_shifted_co2_price_cites_the_point_it_is_read_at(self, database):
        """The CO2 price of 2028 would be cited as the 2026 point it replaced."""
        ledger = ProvenanceLedger()
        level = YearZeroPriceLevel(years=2, parameters=EconomicParameters(country="DE"), database=database, price_basis_year=2026, ledger=ledger)
        entry = CashFlowEntry(year=1, amount_in_euro=UncertainValue.exact(65.0), category=CostCategory.ENERGY_CO2_PRICE, subject="NATURAL_GAS", provenance_ids=(0,))
        shifted = level.entry(entry)
        assert shifted.amount_in_euro.best_estimate == pytest.approx(85.0)
        assert ledger.get(shifted.provenance_ids[-1]).parameter == "co2_price_paths.eu_shared.ets2_central@2027"

    def test_a_shifted_co2_price_replaces_stale_point_and_avoids_duplicate_in_step(self, database):
        """Shifting replaces the unshifted CO2 point id across step boundaries and does not duplicate it within a step."""
        ledger = ProvenanceLedger()
        price_id = ledger.record(
            ParameterProvenance(
                parameter="energy_prices_DE.NATURAL_GAS@2026.working_price_in_euro_per_kwh",
                value=0.1,
                origin=ParameterOrigin.CONFIG_OVERRIDE,
                source_text="test",
                unit="EUR/kWh",
            )
        )
        path = database.get_co2_price_path("DE", "central")
        assert path is not None
        old_2026 = database.provenance_for_co2_price(path, 2026, ledger)
        level_cross = YearZeroPriceLevel(years=2, parameters=EconomicParameters(country="DE"), database=database, price_basis_year=2026, ledger=ledger)
        entry_cross = CashFlowEntry(
            year=1,
            amount_in_euro=UncertainValue.exact(65.0),
            category=CostCategory.ENERGY_CO2_PRICE,
            subject="NATURAL_GAS",
            provenance_ids=(price_id, old_2026),
        )
        shifted_cross = level_cross.entry(entry_cross)
        assert [ledger.get(record_id).parameter for record_id in shifted_cross.provenance_ids] == [
            "energy_prices_DE.NATURAL_GAS@2026.working_price_in_euro_per_kwh",
            "co2_price_paths.eu_shared.ets2_central@2027",
        ]
        old_2030 = database.provenance_for_co2_price(path, 2030, ledger)
        level_same = YearZeroPriceLevel(years=1, parameters=EconomicParameters(country="DE"), database=database, price_basis_year=2030, ledger=ledger)
        entry_same = CashFlowEntry(
            year=1,
            amount_in_euro=UncertainValue.exact(120.0),
            category=CostCategory.ENERGY_CO2_PRICE,
            subject="NATURAL_GAS",
            provenance_ids=(price_id, old_2030),
        )
        shifted_same = level_same.entry(entry_same)
        assert shifted_same.provenance_ids == (price_id, old_2030)

    def test_a_negative_shift_before_first_co2_point_scales_to_zero_without_crashing(self, database):
        """De-escalating before a path's first recorded point yields 0 EUR with no stale CO2 point id."""
        ledger = ProvenanceLedger()
        path = database.get_co2_price_path("IE", "central")
        assert path is not None
        first_year, first_price = path.points[0]
        price_id = ledger.record(
            ParameterProvenance(
                parameter=f"energy_prices_IE.NATURAL_GAS@{first_year}.working_price_in_euro_per_kwh",
                value=0.1,
                origin=ParameterOrigin.CONFIG_OVERRIDE,
                source_text="test",
                unit="EUR/kWh",
            )
        )
        old_point = database.provenance_for_co2_price(path, first_year, ledger)
        level = YearZeroPriceLevel(years=-1, parameters=EconomicParameters(country="IE"), database=database, price_basis_year=first_year, ledger=ledger)
        entry = CashFlowEntry(
            year=1,
            amount_in_euro=UncertainValue.exact(first_price),
            category=CostCategory.ENERGY_CO2_PRICE,
            subject="NATURAL_GAS",
            provenance_ids=(price_id, old_point),
        )
        shifted = level.entry(entry)
        assert shifted.amount_in_euro.best_estimate == pytest.approx(0.0)
        assert shifted.provenance_ids == (price_id,)

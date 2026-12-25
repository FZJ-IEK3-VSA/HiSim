"""Each cash-flow entry cites the records of the inputs its amount is computed from, and no others (cost provenance spec D19).

A subject's costing keeps the ledger ids of each of its inputs apart (`DeviceCosting.input_ids`, keyed by
`CostingInput`), and every entry builder asks for the inputs of its own formula: the investment entry for the price
and the installation, a maintenance entry for the rate and the gross investment, a replacement for the gross
investment, the service life and the asset rate. Before, every entry of a subject cited all of the subject's records,
so the investment named the maintenance rate and the service life it does not depend on.

The calculator tests give every input its own id, so a citation list reads as the set of inputs; the evaluator tests
check the same on the report fixture by parameter name.
"""

from collections import defaultdict
from dataclasses import replace
from typing import Any, ClassVar, Dict, Set, Tuple

import pytest

from hisim.economics.calculators.context_resolution import CostingInput, DeviceCosting
from hisim.economics.calculators.escalation import RecordedRate
from hisim.economics.calculators.investment import build_investment_schedule
from hisim.economics.calculators.maintenance import build_maintenance_entries
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.economics.results import LifecycleCostResult
from hisim.economics.tariffs import FeedIn, FeedInKind
from hisim.economics.timeline import CostCategory
from hisim.economics.uncertainty import UncertainValue

from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES, make_inputs
from tests.test_economics_stated_provenance import _flat_contract
from tests.test_economics_unrecorded_reads import _gas_inputs, _heat_pump, _resolve

pytestmark = pytest.mark.base


class Ids:
    """The id each input of the hand-built costing is recorded under, and the id of the asset and general rates."""

    #: One id per input: 100 for the price, 101 for the installation, and so on in `CostingInput` order; none for the share
    #: of a purchase beside another one, which a purchase at its whole price does not have.
    OF_INPUT: Dict[CostingInput, Tuple[int, ...]] = {
        kind: (100 + index,) for index, kind in enumerate(CostingInput) if kind is not CostingInput.PURCHASE_SHARE
    }
    #: The asset rate (investment escalation) and the general rate.
    ASSET_RATE = 7
    GENERAL_RATE = 8

    @staticmethod
    def of(*inputs: CostingInput) -> Set[int]:
        """The ids of the given inputs, as a set."""
        return {Ids.OF_INPUT[kind][0] for kind in inputs}


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


def _costing(database: CostDatabase, **fields) -> DeviceCosting:
    """The German 10 kW heat pump with a planning, removal and fixed operation cost and one id per input."""
    costing: DeviceCosting = _resolve(database, _heat_pump())[0]
    defaults: Dict[str, Any] = {
        "input_ids": Ids.OF_INPUT,
        "planning_cost": UncertainValue.exact(500.0),
        "removal_cost_of_replaced": UncertainValue.exact(300.0),
        "fixed_operation_cost": UncertainValue.exact(40.0),
        "service_life_years": 18.0,
    }
    resolved: DeviceCosting = replace(costing, **{**defaults, **fields})
    return resolved


def _schedule(costing: DeviceCosting):
    """The subject's investment schedule over 20 years, with the asset rate recorded as `Ids.ASSET_RATE`."""
    return build_investment_schedule(costing, costing.gross_investment, RecordedRate(0.02, Ids.ASSET_RATE), 20, include_investment=True)


class TestTheCostingKeepsEachInputApart:
    """`DeviceCosting.ids_of` and the purchase groups it is read through."""

    def test_ids_of_is_the_sorted_union_of_the_named_inputs(self, database):
        """The ids of several inputs come back once each, ascending; an input without records adds none."""
        costing = _costing(database, input_ids={CostingInput.PRICE: (5, 2), CostingInput.INSTALLATION: (2, 3)})
        assert costing.ids_of(CostingInput.INSTALLATION, CostingInput.PRICE) == (2, 3, 5)
        assert not costing.ids_of(CostingInput.MAINTENANCE_RATE)

    def test_each_year_zero_category_cites_its_own_block(self, database):
        """Without a quote, the investment is the price and the installation; planning and removal are their own."""
        by_category = _costing(database).purchase_ids_by_category()
        assert set(by_category[CostCategory.INVESTMENT]) == Ids.of(CostingInput.PRICE, CostingInput.INSTALLATION)
        assert set(by_category[CostCategory.PLANNING]) == Ids.of(CostingInput.PLANNING)
        assert set(by_category[CostCategory.REMOVAL]) == Ids.of(CostingInput.REMOVAL)

    def test_a_quote_split_over_the_three_blocks_cites_the_quote_and_every_block_in_each(self, database):
        """Every share of a quote is the quote times the blocks' proportions, so each cites all of them."""
        by_category = _costing(database, purchase_override=UncertainValue.exact(20000.0)).purchase_ids_by_category()
        quoted = Ids.of(*DeviceCosting.QUOTED_PURCHASE_INPUTS)
        assert {category: set(ids) for category, ids in by_category.items()} == {category: quoted for category in by_category}

    def test_the_gross_investment_is_price_installation_and_planning(self, database):
        """The base of maintenance and of a replacement; the purchased gross is the same without a quote."""
        costing = _costing(database)
        assert set(costing.gross_investment_ids) == Ids.of(*DeviceCosting.GROSS_INVESTMENT_INPUTS)
        assert costing.purchased_gross_ids == costing.gross_investment_ids


class TestTheInvestmentScheduleCitesItsFormulas:
    """`build_investment_schedule`: the year-0 entries, the replacements and the residual value."""

    def test_the_investment_cites_neither_the_maintenance_rate_nor_the_service_life(self, database):
        """The two inputs the old citation list carried along on every entry of the subject."""
        investment = _schedule(_costing(database)).year_zero_entries[0]
        assert investment.category is CostCategory.INVESTMENT
        assert not set(investment.provenance_ids) & Ids.of(CostingInput.MAINTENANCE_RATE, CostingInput.SERVICE_LIFE)

    def test_each_year_zero_entry_cites_exactly_its_block(self, database):
        """Investment: price and installation; planning and removal: their own record."""
        cited = {entry.category: set(entry.provenance_ids) for entry in _schedule(_costing(database)).year_zero_entries}
        assert cited == {
            CostCategory.INVESTMENT: Ids.of(CostingInput.PRICE, CostingInput.INSTALLATION),
            CostCategory.PLANNING: Ids.of(CostingInput.PLANNING),
            CostCategory.REMOVAL: Ids.of(CostingInput.REMOVAL),
        }

    def test_a_zero_planning_cost_is_cited_by_the_investment(self, database):
        """It books no entry of its own, and a stated 0 is a value (spec D8)."""
        entries = _schedule(_costing(database, planning_cost=UncertainValue.exact(0.0))).year_zero_entries
        assert [entry.category for entry in entries] == [CostCategory.INVESTMENT, CostCategory.REMOVAL]
        assert set(entries[0].provenance_ids) == Ids.of(CostingInput.PRICE, CostingInput.INSTALLATION, CostingInput.PLANNING)

    def test_a_replacement_cites_the_gross_investment_its_dating_and_the_asset_rate(self, database):
        """The gross investment escalated to the year the service life (and a kept asset's age) puts it in."""
        schedule = _schedule(_costing(database))
        expected = Ids.of(*DeviceCosting.GROSS_INVESTMENT_INPUTS, *DeviceCosting.DATING_INPUTS) | {Ids.ASSET_RATE}
        assert [entry.year for entry in schedule.replacement_entries] == [18]
        assert set(schedule.replacement_entries[0].provenance_ids) == expected
        assert set(schedule.reserve_provenance_ids) == expected

    def test_the_residual_value_cites_what_it_writes_down(self, database):
        """The last installation's gross price, its dating and the asset rate; never the removal or the maintenance."""
        residual = _schedule(_costing(database)).residual_entry
        assert residual is not None
        assert set(residual.provenance_ids) == Ids.of(*DeviceCosting.GROSS_INVESTMENT_INPUTS, *DeviceCosting.DATING_INPUTS) | {Ids.ASSET_RATE}

    def test_a_quoted_purchase_written_down_cites_the_quote(self, database):
        """With no replacement in the horizon the residual writes down the quote, whose price includes the removal."""
        residual = _schedule(_costing(database, purchase_override=UncertainValue.exact(20000.0), service_life_years=25.0)).residual_entry
        assert residual is not None
        expected = Ids.of(*DeviceCosting.QUOTED_PURCHASE_INPUTS, *DeviceCosting.DATING_INPUTS) | {Ids.ASSET_RATE}
        assert set(residual.provenance_ids) == expected


class TestAPurchaseAtAShare:
    """`ComponentCostFacts.purchase_share`: what a quarter of the price changes in the schedule, and what it leaves whole."""

    SHARE: ClassVar[float] = 0.25
    SHARE_ID: ClassVar[int] = 99

    @pytest.fixture(name="costing")
    def fixture_costing(self, database) -> DeviceCosting:
        """The heat pump bought at a quarter of its price, renewed only after the horizon."""
        whole = _costing(database, service_life_years=25.0, input_ids={**Ids.OF_INPUT, CostingInput.PURCHASE_SHARE: (self.SHARE_ID,)})
        origin = {"purchase_share": StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text="a test")}
        facts = replace(whole.facts, purchase_share=self.SHARE, share_is_beside_subject="another", stated_provenance=origin)
        return replace(whole, facts=facts)

    def test_the_device_and_its_planning_cost_the_share_and_the_removal_is_whole(self, costing):
        """What is taken away is taken away once, whoever puts the scaffold up."""
        paid = {entry.category: entry.amount_in_euro.best_estimate for entry in _schedule(costing).year_zero_entries}
        assert paid == {
            CostCategory.INVESTMENT: pytest.approx(self.SHARE * (costing.device_cost + costing.installation_cost).best_estimate),
            CostCategory.PLANNING: pytest.approx(self.SHARE * 500.0),
            CostCategory.REMOVAL: pytest.approx(300.0),
        }

    def test_the_device_and_its_planning_cite_the_share_and_the_removal_does_not(self, costing):
        """An amount that was multiplied by the share cites it, or a reader cannot recompute the planning cost."""
        cited = {entry.category: set(entry.provenance_ids) for entry in _schedule(costing).year_zero_entries}
        assert cited == {
            CostCategory.INVESTMENT: Ids.of(CostingInput.PRICE, CostingInput.INSTALLATION) | {self.SHARE_ID},
            CostCategory.PLANNING: Ids.of(CostingInput.PLANNING) | {self.SHARE_ID},
            CostCategory.REMOVAL: Ids.of(CostingInput.REMOVAL),
        }

    def test_a_landlord_passes_on_what_was_paid(self, costing):
        """The base of the rent increase is the money spent, not the whole price of the heat pump."""
        base = sum(addend.best_estimate for addend in _schedule(costing).modernization_cost_addends)
        assert base == pytest.approx(self.SHARE * costing.gross_investment.best_estimate + 300.0)

    def test_the_residual_value_cites_the_share(self, costing):
        """It writes down the purchase as it was paid."""
        residual = _schedule(costing).residual_entry
        assert residual is not None
        assert residual.amount_in_euro.best_estimate == pytest.approx(-0.2 * self.SHARE * costing.gross_investment.best_estimate)
        expected = Ids.of(*DeviceCosting.GROSS_INVESTMENT_INPUTS, *DeviceCosting.DATING_INPUTS) | {Ids.ASSET_RATE, self.SHARE_ID}
        assert set(residual.provenance_ids) == expected


class TestTheRunningCostsCiteTheirFormulas:
    """`build_maintenance_entries`: a rate of the gross investment, and a flat fee."""

    def test_maintenance_cites_its_rate_the_gross_investment_and_the_general_rate(self, database):
        """Neither the fixed operation cost nor the service life enters ``rate * gross``."""
        entries = build_maintenance_entries(_costing(database), UncertainValue.exact(10000.0), RecordedRate(0.02, Ids.GENERAL_RATE), 2)
        maintenance = [set(entry.provenance_ids) for entry in entries if entry.category is CostCategory.MAINTENANCE]
        assert maintenance == [Ids.of(CostingInput.MAINTENANCE_RATE, *DeviceCosting.GROSS_INVESTMENT_INPUTS) | {Ids.GENERAL_RATE}] * 2

    def test_fixed_operation_cites_its_cost_and_the_general_rate(self, database):
        """A flat annual fee depends on nothing of the purchase."""
        entries = build_maintenance_entries(_costing(database), UncertainValue.exact(10000.0), RecordedRate(0.02, Ids.GENERAL_RATE), 2)
        fixed = [set(entry.provenance_ids) for entry in entries if entry.category is CostCategory.FIXED_OPERATION]
        assert fixed == [Ids.of(CostingInput.FIXED_OPERATION) | {Ids.GENERAL_RATE}] * 2


def _cited_by(result: LifecycleCostResult) -> Dict[Tuple[CostCategory, str], Set[str]]:
    """The parameter names each (category, subject) of a result cites, checked to be one list for every such entry."""
    assert result.ledger is not None
    cited: Dict[Tuple[CostCategory, str], Set[frozenset]] = defaultdict(set)
    for entry in result.timeline.entries:
        cited[(entry.category, entry.subject)].add(frozenset(result.ledger.get(record_id).parameter for record_id in entry.provenance_ids))
    return {key: set(next(iter(lists))) for key, lists in cited.items() if len(lists) == 1}


class TestTheEvaluatedEntriesCiteTheirFormulas:
    """End to end on the report fixture: a heat pump priced by a stated investment and windows priced from their row."""

    @pytest.fixture(name="cited", scope="class")
    def fixture_cited(self, database) -> Dict[Tuple[CostCategory, str], Set[str]]:
        """The citations of the brownfield view of the report fixture, with a gas bill beside the electricity."""
        return _cited_by(EconomicEvaluator(database, PARAMETERS).evaluate(_gas_inputs(), PERSPECTIVES[0]))

    def test_a_stated_investment_replaces_the_rows_price_and_the_size(self, cited):
        """The heat pump's override, size, installation, zero planning, and zero removal of the replaced boiler."""
        assert cited[(CostCategory.INVESTMENT, "HeatPump")] == {
            "HeatPump.investment_cost_override_in_euro",
            "HeatPump.size",
            "devices_DE.HEAT_PUMP@2026.fixed_installation_cost_in_euro",
            "devices_DE.HEAT_PUMP@2026.planning_cost_in_euro",
            "devices_DE.GAS_HEATER@2026.removal_cost_in_euro",
        }

    def test_a_row_priced_investment_cites_the_row_and_the_size(self, cited):
        """The windows' specific investment times their area, plus installation, zero planning, and zero removal."""
        row = "devices_DE.WINDOWS_TRIPLE_GLAZED@2026"
        assert cited[(CostCategory.INVESTMENT, "Envelope.Windows")] == {
            f"{row}.specific_investment",
            f"{row}.fixed_installation_cost_in_euro",
            f"{row}.planning_cost_in_euro",
            f"{row}.removal_cost_in_euro",
            "Envelope.Windows.size",
        }

    def test_an_energy_share_credit_cites_the_replaced_asset_not_the_purchase(self, cited):
        """The avoided gas heater's price, life and age, the share and the threshold, and the heat pump's rule."""
        assert cited[(CostCategory.ANYWAY_COST_CREDIT, "HeatPump")] == {
            "HeatPump.anyway_share",
            "parameters.investment_price_escalation_rate",
            "devices_DE.GAS_HEATER@2026.specific_investment",
            "devices_DE.GAS_HEATER@2026.service_life_in_years",
            "devices_DE.GAS_HEATER@2026.scaling_exponent",
            "existing_assets.GAS_HEATER.size",
            "existing_assets.GAS_HEATER.installation_year",
            "parameters.anyway_threshold_years",
            "devices_DE.HEAT_PUMP@2026.energy_related_cost_share",
        }

    def test_the_standing_charge_cites_its_price_and_the_general_rate(self, cited):
        """A fixed annual charge does not depend on the working price or on the energy bought."""
        assert cited[(CostCategory.ENERGY_STANDING, "NATURAL_GAS")] == {
            "energy_prices_DE.NATURAL_GAS@2026.standing_charge_in_euro_per_year",
            "parameters.general_price_escalation_rate",
        }

    def test_the_working_charge_cites_its_price_the_energy_and_the_carrier_rate(self, cited):
        """``price * energy``, escalated at the carrier's rate."""
        assert cited[(CostCategory.ENERGY_WORKING, "NATURAL_GAS")] == {
            "energy_prices_DE.NATURAL_GAS@2026.working_price_in_euro_per_kwh",
            "simulation.NATURAL_GAS.energy_bought",
            "escalation_defaults_DE.carriers.NATURAL_GAS",
        }

    def test_the_feed_in_revenue_cites_its_tariff_and_the_energy_sold(self, cited):
        """The default contract's feed-in remuneration times the energy sold."""
        assert cited[(CostCategory.FEED_IN_REVENUE, "ELECTRICITY_FEED_IN")] == {
            "energy_prices_DE.ELECTRICITY_FEED_IN@2026.working_price_in_euro_per_kwh",
            "energy_prices_DE.ELECTRICITY_FEED_IN@2026.feed_in_kind",
            "simulation.ELECTRICITY.energy_sold",
        }

    def test_the_co2_price_cites_the_emissions_and_not_the_working_price(self, database):
        """``energy * emission factor * exposure * CO2 price``, each year's path point its own."""
        result = EconomicEvaluator(database, PARAMETERS).evaluate(_gas_inputs(), PERSPECTIVES[0])
        assert result.ledger is not None
        entries = [entry for entry in result.timeline.entries if entry.category is CostCategory.ENERGY_CO2_PRICE]
        assert entries
        for entry in entries:
            cited = [result.ledger.get(record_id).parameter for record_id in entry.provenance_ids]
            assert cited[:3] == [
                "simulation.NATURAL_GAS.energy_bought",
                "energy_prices_DE.NATURAL_GAS@2026.emission_factor_in_kg_per_kwh",
                "energy_prices_DE.NATURAL_GAS@2026.co2_price_exposure",
            ]
            assert len(cited) == 4 and cited[3].startswith("co2_price_paths.")

    def test_no_entry_of_the_fixture_cites_a_record_its_kind_never_uses(self):
        """The two families of the old list: no purchase entry cites a running cost, no running cost the service life."""
        result = EconomicEvaluator(CostDatabase(), PARAMETERS).evaluate(make_inputs(), PERSPECTIVES[1])
        assert result.ledger is not None
        for entry in result.timeline.entries:
            cited = {result.ledger.get(record_id).parameter.rsplit(".", 1)[-1] for record_id in entry.provenance_ids}
            if entry.category in (CostCategory.INVESTMENT, CostCategory.PLANNING, CostCategory.REMOVAL, CostCategory.SUBSIDY):
                assert not cited & {"maintenance_rate_per_year", "fixed_operation_cost_in_euro_per_year", "service_life_in_years"}, entry
            if entry.category is CostCategory.MAINTENANCE:
                assert not cited & {"service_life_in_years", "lifetime_override_in_years", "fixed_operation_cost_in_euro_per_year"}, entry

    def test_an_explicit_contracts_feed_in_cites_its_rate_and_the_energy_sold(self, database):
        """Under an explicit contract the revenue is the contract's rate times the energy sold, not the energy bought."""
        inputs = make_inputs()
        feed_in = FeedIn(kind=FeedInKind.FIXED_TARIFF, rate_in_euro_per_kwh=UncertainValue.exact(0.08))
        inputs.tariff_contracts = {EnergyCarrier.ELECTRICITY: _flat_contract(feed_in=feed_in)}
        cited = _cited_by(EconomicEvaluator(database, PARAMETERS).evaluate(inputs, PERSPECTIVES[0]))
        feed_in_cited = [names for (category, _subject), names in cited.items() if category is CostCategory.FEED_IN_REVENUE]
        assert feed_in_cited == [
            {
                "tariffs.TEST_FLAT.feed_in.rate_in_euro_per_kwh",
                "tariffs.TEST_FLAT.feed_in.duration_in_years",
                "simulation.ELECTRICITY.energy_sold",
            }
        ]

"""Tests of the timeline calculators: their order, what they leave on the build record, and how a subject is prepared."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from itertools import groupby
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Mapping, Tuple

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import ModernizationLevyBasis, ModernizationLevySubjectBasis
from hisim.economics.calculators.timeline_calculators import TimelineBuildRecord, TimelineBuildResult, TimelineEvaluationContext, TimelinePipeline, resolve_subject
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister, QuotedPurchase, StageStart, SubjectCostFacts
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import Accounting, ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import ApplicantActor, ApplicantProfile, SubsidyBuildingContext, SubsidyCatalog, SubsidyContext
from hisim.economics.timeline import CashFlowEntry, CostCategory
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


@pytest.fixture(scope="module", name="database")
def fixture_database() -> CostDatabase:
    """Return the shipped cost database shared across tests in this module."""
    return CostDatabase()


@pytest.fixture(scope="module", name="catalog")
def fixture_catalog() -> SubsidyCatalog:
    """Return the shipped German subsidy catalog shared across tests in this module."""
    return SubsidyCatalog.load("DE")


def _parameters(horizon: int = 25) -> EconomicParameters:
    """Return pinned 2026 German economic parameters with a horizon long enough for replacements and rates that all differ."""
    return EconomicParameters(
        country="DE",
        price_basis_year=2026,
        observation_period_in_years=horizon,
        interest_rate=0.04,
        general_price_escalation_rate=0.01,
        investment_price_escalation_rate=0.03,
        investment_price_escalation_rates={ComponentType.HEAT_PUMP: 0.05},
        energy_price_escalation_rates={EnergyCarrier.ELECTRICITY: 0.06},
        spread_escalation_rate=0.06,
    )


def _rich_inputs() -> EvaluationInputs:
    """Return a two-subject brownfield extract with replaced assets, billing and subsidy context."""
    return EvaluationInputs(
        simulation_year=2026,
        simulated_period_fraction=1.0,
        cost_facts=[
            SubjectCostFacts(
                subject="HeatPump",
                facts=ComponentCostFacts(
                    asset_class=ComponentType.HEAT_PUMP,
                    size=10.0,
                    size_unit=Units.KILOWATT,
                    investment_cost_override_in_euro=UncertainValue(16000.0, 14000.0, 18000.0),
                    lifetime_override_in_years=18.0,
                    override_source="unit test fixture",
                    technical_attributes={"scop": 4.2, "refrigerant": "R290"},
                ),
            ),
            SubjectCostFacts(
                subject="Envelope.Windows",
                facts=ComponentCostFacts(
                    asset_class=ComponentType.WINDOWS_TRIPLE_GLAZED,
                    size=28.0,
                    size_unit=Units.SQUARE_METER,
                ),
            ),
        ],
        billing=[
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY,
                energy_bought_in_kwh=4500.0,
                energy_sold_in_kwh=1200.0,
            ),
        ],
        existing_assets=ExistingAssetRegister(
            assets=[
                ExistingAsset(
                    asset_class=ComponentType.GAS_HEATER,
                    size=18.0,
                    size_unit=Units.KILOWATT,
                    installation_year=2007,
                    replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
                ),
                ExistingAsset(
                    asset_class=ComponentType.WINDOWS_TRIPLE_GLAZED,
                    size=28.0,
                    size_unit=Units.SQUARE_METER,
                    installation_year=1993,
                    replaced_by_asset_classes=[ComponentType.WINDOWS_TRIPLE_GLAZED],
                ),
            ]
        ),
        subsidy_context=SubsidyContext(
            applicant=ApplicantProfile(
                actor=ApplicantActor.OWNER_OCCUPIER,
                taxable_household_income_in_euro=35000.0,
                main_residence=True,
            ),
            building=SubsidyBuildingContext(
                construction_year=1985,
                dwelling_units=1,
                residential_floor_area_in_m2=150.0,
                commercial_floor_area_in_m2=0.0,
            ),
        ),
        heated_floor_area_in_m2=160.0,
        living_area_in_m2=150.0,
        annual_heat_demand_in_kwh=15000.0,
    )


def _heat_pump_inputs() -> EvaluationInputs:
    """Return the extract without the windows: a heat pump of 16,000 euro in place of a boiler of 9,000 euro, 15 of 25 years old."""
    inputs = _rich_inputs()
    boiler = ExistingAsset(
        asset_class=ComponentType.GAS_HEATER,
        size=18.0,
        size_unit=Units.KILOWATT,
        installation_year=2011,
        replacement_cost_override_in_euro=UncertainValue.exact(9000.0),
        stated_service_life_in_years=25.0,
        replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
    )
    return replace(inputs, cost_facts=inputs.cost_facts[:1], existing_assets=ExistingAssetRegister(assets=[boiler]))


def _perspective(
    *,
    installation_context: InstallationContext = InstallationContext.BROWNFIELD,
    accounting: Accounting = Accounting.FINANCIAL,
    subsidy_mode: SubsidyMode = SubsidyMode.full(),
    financing: FinancingPlan | None = None,
) -> Perspective:
    """Build a test perspective with explicit installation context, accounting, subsidy mode and financing."""
    return Perspective(
        id="test_perspective",
        installation_context=installation_context,
        actor_scope=ActorScope.SYSTEM,
        subsidy_mode=subsidy_mode,
        financing=financing,
        accounting=accounting,
    )


def _context(database: CostDatabase, inputs: EvaluationInputs, **changes: Any) -> TimelineEvaluationContext:
    """Return a greenfield evaluation of the inputs without subsidies, whose year 0 is 2029 at the prices of 2026."""
    context = TimelineEvaluationContext(
        database=database,
        parameters=_parameters(),
        perspective=_perspective(installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.none()),
        price_basis_year=2026,
        ageing_reference_year=2029,
        cost_facts=inputs.cost_facts,
        existing_assets=None,
        billing=inputs.billing,
        tariff_contracts={},
        simulated_period_fraction=1.0,
        quoted_purchases=(),
        stage_start=StageStart(),
        book_anyway_credit=True,
        subsidy_run=None,
    )
    return replace(context, **changes)


def _entries(build: TimelineBuildResult, category: CostCategory) -> List[CashFlowEntry]:
    """Return the entries of one category in timeline order."""
    return [entry for entry in build.timeline.entries if entry.category is category]


class TestResolveSubject:
    """What is prepared before the first calculator of a subject runs."""

    def test_a_subject_has_its_schedule_and_is_known_to_the_price_level_and_the_levy(self, database: CostDatabase) -> None:
        """Three years at 5 % a year are 1.157625; the heat pump lives 18 years, so 25 years buy it once more."""
        inputs = _rich_inputs()
        context = _context(database, inputs)
        build = TimelineBuildRecord(context, ProvenanceLedger())

        heat_pump, windows = (resolve_subject(facts, None, context, build) for facts in inputs.cost_facts)

        assert [entry.year for entry in heat_pump.schedule.replacement_entries] == [18]
        assert heat_pump.gross_investment.best_estimate == pytest.approx(16000.0)
        assert build.level.purchase("HeatPump") == pytest.approx(1.157625)
        assert build.level.purchase("Envelope.Windows") == pytest.approx(1.092727)
        assert not windows.schedule.replacement_entries
        assert not build.timeline.entries
        assert [(part.subject, part.asset_class_name) for part in build.finish().basis.by_subject] == [
            ("HeatPump", "HEAT_PUMP"),
            ("Envelope.Windows", "WINDOWS_TRIPLE_GLAZED"),
        ]


class TestTheOrder:
    """The order the entries stand in and what a calculator reads from the ones before it."""

    #: The loan pays half of the purchases less the grants, and a tenth of it is not paid back.
    FINANCING: ClassVar[FinancingPlan] = FinancingPlan(financed_share=0.5, nominal_interest_rate=0.04, term_in_years=15, repayment_grant_share=0.1)

    def _build(self, database: CostDatabase, catalog: SubsidyCatalog) -> TimelineBuildResult:
        """Return a brownfield build with grants, a quote and a loan with a repayment grant."""
        return EconomicEvaluator(database, _parameters(), catalog).build_timeline(
            _rich_inputs(),
            _perspective(financing=self.FINANCING),
            ProvenanceLedger(),
            quoted_purchases=(QuotedPurchase(subject="EnergyAudit", amount_in_euro=UncertainValue.exact(800.0), source="quote"),),
        )

    def test_the_entries_stand_in_one_order(self, database: CostDatabase, catalog: SubsidyCatalog) -> None:
        """Sums add up in entry order, so every group and every year inside a group has its place."""
        build = self._build(database, catalog)
        groups = [
            (*key, [entry.year for entry in group])
            for key, group in groupby(build.timeline.entries, key=lambda entry: (entry.subject, entry.category.name))
        ]
        every_year = list(range(1, 26))
        electricity, feed_in = EnergyCarrier.ELECTRICITY.value, EnergyCarrier.ELECTRICITY_FEED_IN.value
        assert groups == [
            ("HeatPump", "INVESTMENT", [0]),
            ("HeatPump", "ANYWAY_COST_CREDIT", [1]),
            ("HeatPump", "REPLACEMENT", [18]),
            ("HeatPump", "RESIDUAL_VALUE", [25]),
            ("HeatPump", "MAINTENANCE", every_year),
            ("HeatPump", "SUBSIDY", [0, 0, 0]),
            ("Envelope.Windows", "INVESTMENT", [0]),
            ("Envelope.Windows", "ANYWAY_COST_CREDIT", [5]),
            ("Envelope.Windows", "RESIDUAL_VALUE", [25]),
            ("Envelope.Windows", "MAINTENANCE", every_year),
            ("Envelope.Windows", "SUBSIDY", [1, 2, 3]),
            ("EnergyAudit", "INVESTMENT", [0]),
            *(
                group
                for year in every_year
                for group in (
                    (electricity, "ENERGY_WORKING", [year]),
                    (electricity, "ENERGY_STANDING", [year]),
                    (feed_in, "FEED_IN_REVENUE", [year]),
                )
            ),
            ("financing", "LOAN_DISBURSEMENT", [0]),
            ("financing", "SUBSIDY", [0]),
            *(
                group
                for year in range(1, 16)
                for group in (("financing", "LOAN_INTEREST", [year]), ("financing", "LOAN_PRINCIPAL", [year]))
            ),
        ]

    def test_the_levy_basis_counts_the_repayment_grant_of_the_loan(self, database: CostDatabase, catalog: SubsidyCatalog) -> None:
        """The grant is the last support on the timeline and belongs to no single measure."""
        build = self._build(database, catalog)
        loan = -_entries(build, CostCategory.LOAN_DISBURSEMENT)[0].amount_in_euro.best_estimate
        by_subject = {part.subject: part for part in build.basis.by_subject}
        repayment_grant = by_subject["financing"]
        assert repayment_grant.asset_class_name is None
        assert repayment_grant.subsidies_received_in_euro.best_estimate == pytest.approx(0.1 * loan)
        assert build.basis.subsidies.best_estimate == pytest.approx(
            0.1 * loan + sum(by_subject[subject].subsidies_received_in_euro.best_estimate for subject in ("HeatPump", "Envelope.Windows"))
        )

    @pytest.mark.parametrize(
        ("category", "factor"),
        [
            (CostCategory.INVESTMENT, 1.05**3),
            (CostCategory.REPLACEMENT, 1.05**3),
            (CostCategory.RESIDUAL_VALUE, 1.05**3),
            (CostCategory.MAINTENANCE, 1.01**3),
            (CostCategory.ENERGY_STANDING, 1.01**3),
            (CostCategory.ENERGY_WORKING, 1.06**3),
            (CostCategory.LOAN_DISBURSEMENT, 1.05**3),
            (CostCategory.LOAN_INTEREST, 1.05**3),
        ],
    )
    def test_a_later_year_zero_moves_every_entry_at_its_own_rate(
        self, database: CostDatabase, category: CostCategory, factor: float
    ) -> None:
        """The loan is sized after the move: moved before it, it would keep the prices of the price basis year."""
        perspective = _perspective(
            installation_context=InstallationContext.GREENFIELD,
            subsidy_mode=SubsidyMode.none(),
            financing=FinancingPlan(financed_share=1.0, nominal_interest_rate=0.04, term_in_years=10),
        )
        at_prices_of_2026, at_prices_of_2029 = (
            _entries(
                EconomicEvaluator(database, _parameters(), plan_year_zero=year).build_timeline(
                    _heat_pump_inputs(), perspective, ProvenanceLedger()
                ),
                category,
            )
            for year in (2026, 2029)
        )
        assert at_prices_of_2026
        assert [entry.amount_in_euro.best_estimate for entry in at_prices_of_2029] == pytest.approx(
            [entry.amount_in_euro.best_estimate * factor for entry in at_prices_of_2026]
        )


class TestTheFigures:
    """What the calculators find out besides the order, worked out by hand."""

    def test_a_replaced_boiler_is_written_off_and_credited(self, database: CostDatabase) -> None:
        """9,000 euro with 10 of 25 years left are 3,600 euro sunk; the avoided boiler costs 9,000 euro * 1.03 ** 10 in year 10."""
        parameters = replace(_parameters(), anyway_threshold_years=12.0)
        build = EconomicEvaluator(database, parameters).build_timeline(_heat_pump_inputs(), _perspective(), ProvenanceLedger())
        assert build.sunk_cost.best_estimate == pytest.approx(3600.0)
        assert build.sunk_cost_provenance_ids_by_subject["HeatPump"]
        (credit,) = _entries(build, CostCategory.ANYWAY_COST_CREDIT)
        avoided = 9000.0 * 1.03**10
        assert (credit.year, credit.amount_in_euro.best_estimate) == (10, pytest.approx(-avoided))
        assert build.anyway_credits["HeatPump"].credit_in_euro == pytest.approx(avoided)
        assert build.basis.avoided_maintenance.best_estimate == pytest.approx(avoided)

    def test_a_credit_that_is_not_booked_still_lowers_the_levy_basis(self, database: CostDatabase) -> None:
        """A staged plan books no credit, but the law deducts the avoided maintenance."""
        parameters = replace(_parameters(), anyway_threshold_years=12.0)
        build = EconomicEvaluator(database, parameters, book_anyway_credit=False).build_timeline(
            _heat_pump_inputs(), _perspective(), ProvenanceLedger()
        )
        assert not _entries(build, CostCategory.ANYWAY_COST_CREDIT)
        assert not build.anyway_credits
        assert build.basis.avoided_maintenance.best_estimate == pytest.approx(9000.0 * 1.03**10)

    def test_a_quote_is_not_moved_into_the_money_of_year_zero(self, database: CostDatabase) -> None:
        """The heat pump is, at 5 % for three years; the levy basis values it at the 10 % higher prices of its stage as well."""
        audit = QuotedPurchase(subject="EnergyAudit", amount_in_euro=UncertainValue.exact(800.0), source="quote")
        stage_start = StageStart(3, {"HeatPump": 1.1})
        context = _context(database, _heat_pump_inputs(), quoted_purchases=(audit,), stage_start=stage_start)
        build = TimelinePipeline.run(context, ProvenanceLedger())
        heat_pump = 16000.0 * 1.05**3
        assert [entry.amount_in_euro.best_estimate for entry in _entries(build, CostCategory.INVESTMENT)] == pytest.approx([heat_pump, 800.0])
        assert [part.modernization_cost_in_euro.best_estimate for part in build.basis.by_subject] == pytest.approx([heat_pump * 1.1, 800.0])

    def test_the_operating_view_saves_for_the_replacement(self, database: CostDatabase, catalog: SubsidyCatalog) -> None:
        """The heat pump of year 18, discounted and spread over 25 years at 4 %, is the same amount every year."""
        build = EconomicEvaluator(database, _parameters(), catalog).build_timeline(
            replace(_heat_pump_inputs(), existing_assets=None),
            _perspective(installation_context=InstallationContext.OPERATING_ONLY, financing=FinancingPlan(financed_share=0.5)),
            ProvenanceLedger(),
        )
        yearly = 16000.0 * (1.05 / 1.04) ** 18 * 0.04 / (1.0 - 1.04**-25)
        reserve = _entries(build, CostCategory.REPLACEMENT_RESERVE)
        assert [entry.year for entry in reserve] == list(range(1, 26))
        assert [entry.amount_in_euro.best_estimate for entry in reserve] == pytest.approx([yearly] * 25)
        assert {entry.category for entry in build.timeline.entries} == {
            CostCategory.REPLACEMENT_RESERVE,
            CostCategory.MAINTENANCE,
            CostCategory.ENERGY_WORKING,
            CostCategory.ENERGY_STANDING,
            CostCategory.FEED_IN_REVENUE,
        }
        assert [(subject, year) for subject, year, _ in build.replacement_flows] == [("HeatPump", 18)]
        assert not build.decisions

    @pytest.mark.parametrize("euro_per_ton", [250.0, 700.0])
    def test_society_pays_the_co2_and_gets_no_subsidy(
        self, database: CostDatabase, catalog: SubsidyCatalog, euro_per_ton: float
    ) -> None:
        """4,500 kWh a year at the emission factor of electricity cost the damage of that mass in every year."""
        parameters = replace(_parameters(horizon=20), co2_damage_cost_in_euro_per_ton=euro_per_ton)
        build = EconomicEvaluator(database, parameters, catalog).build_timeline(
            _rich_inputs(), _perspective(accounting=Accounting.MACROECONOMIC), ProvenanceLedger()
        )
        price = database.get_energy_price(EnergyCarrier.ELECTRICITY, 2026, "DE")
        yearly = 4500.0 * price.emission_factor_in_kg_per_kwh * euro_per_ton / 1000.0
        damage = _entries(build, CostCategory.CO2_DAMAGE)
        assert yearly > 0.0
        assert [(entry.year, entry.amount_in_euro.best_estimate) for entry in damage] == [
            (year, pytest.approx(yearly)) for year in range(1, 21)
        ]
        assert not _entries(build, CostCategory.SUBSIDY)
        assert not build.decisions
        assert build.co2_result.total_co2_in_kg == pytest.approx(
            build.co2_result.embodied_co2_in_kg + 20 * 4500.0 * price.emission_factor_in_kg_per_kwh
        )


class TestTheLedger:
    """The numbers under which the entries cite their inputs."""

    #: Every input of the build below in the order it is read; the position is the id an entry cites.
    RECORDS: ClassVar[Tuple[str, ...]] = (
        "parameters.observation_period_in_years",
        "parameters.interest_rate",
        "parameters.general_price_escalation_rate",
        "parameters.investment_price_escalation_rate",
        "parameters.co2_damage_cost_in_euro_per_ton",
        "parameters.anyway_threshold_years",
        "parameters.fallback_service_life_in_years",
        "devices_DE.HEAT_PUMP@2026.fixed_installation_cost_in_euro",
        "devices_DE.HEAT_PUMP@2026.planning_cost_in_euro",
        "devices_DE.HEAT_PUMP@2026.maintenance_rate_per_year",
        "devices_DE.HEAT_PUMP@2026.fixed_operation_cost_in_euro_per_year",
        "devices_DE.HEAT_PUMP@2026.embodied_co2",
        "HeatPump.size",
        "HeatPump.investment_cost_override_in_euro",
        "HeatPump.lifetime_override_in_years",
        "devices_DE.GAS_HEATER@2026.removal_cost_in_euro",
        "devices_DE.HEAT_PUMP@2026.energy_related_cost_share",
        "devices_DE.HEAT_PUMP@2026.vat_rate",
        "parameters.investment_price_escalation_rates.HEAT_PUMP",
        "existing_assets.GAS_HEATER.stated_service_life_in_years",
        "existing_assets.GAS_HEATER.replacement_cost_override_in_euro",
        "existing_assets.GAS_HEATER.installation_year",
        "energy_prices_DE.ELECTRICITY@2026.working_price_in_euro_per_kwh",
        "energy_prices_DE.ELECTRICITY@2026.standing_charge_in_euro_per_year",
        "energy_prices_DE.ELECTRICITY_FEED_IN@2026.working_price_in_euro_per_kwh",
        "energy_prices_DE.ELECTRICITY_FEED_IN@2026.feed_in_kind",
        "simulation.ELECTRICITY.energy_bought",
        "simulation.ELECTRICITY.energy_sold",
        "parameters.energy_price_escalation_rates.ELECTRICITY",
        "energy_prices_DE.ELECTRICITY@2026.emission_factor_in_kg_per_kwh",
        "energy_prices_DE.ELECTRICITY@2026.co2_price_exposure",
        "parameters.feed_in_escalation_rate",
        "financing.financed_share",
        "financing.nominal_interest_rate",
        "financing.term_in_years",
        "financing.type",
        "financing.repayment_grant_share",
    )
    #: Category -> the ids its first entry cites.
    CITED: ClassVar[Mapping[str, Tuple[int, ...]]] = MappingProxyType(
        {
            "INVESTMENT": (7, 8, 12, 13, 15),
            "REPLACEMENT": (7, 8, 12, 13, 14, 18),
            "RESIDUAL_VALUE": (7, 8, 12, 13, 14, 18),
            "MAINTENANCE": (7, 8, 9, 12, 13, 2),
            "ENERGY_WORKING": (22, 26, 28),
            "ENERGY_STANDING": (23, 2),
            "FEED_IN_REVENUE": (24, 25, 27),
            "LOAN_DISBURSEMENT": (7, 8, 12, 13, 15, 32),
            "LOAN_INTEREST": (7, 8, 12, 13, 15, 32, 33, 34, 35),
            "LOAN_PRINCIPAL": (7, 8, 12, 13, 15, 32, 33, 34, 35),
        }
    )

    def test_the_ids_are_the_known_ones(self, database: CostDatabase) -> None:
        """Published results name their inputs by these ids, so another order of reading them changes every file."""
        ledger = ProvenanceLedger()
        perspective = _perspective(financing=FinancingPlan(financed_share=0.5, nominal_interest_rate=0.04, term_in_years=15))
        build = EconomicEvaluator(database, _parameters()).build_timeline(_heat_pump_inputs(), perspective, ledger)
        assert tuple(record.parameter for record in ledger.records) == self.RECORDS
        cited: Dict[str, Tuple[int, ...]] = {}
        for entry in build.timeline.entries:
            cited.setdefault(entry.category.name, entry.provenance_ids)
        assert cited == self.CITED


class TestTheResult:
    """What stands after the last calculator."""

    def test_one_context_gives_the_same_result_twice(self, database: CostDatabase) -> None:
        """What the first run learned, here that the heat pump has a stated price, must not reach the second."""
        inputs = _heat_pump_inputs()
        quote = QuotedPurchase(subject="HeatPump", amount_in_euro=UncertainValue.exact(500.0), source="quote")
        context = _context(database, inputs, quoted_purchases=(quote,))
        ledgers = ProvenanceLedger(), ProvenanceLedger()
        first, second = (TimelinePipeline.run(context, ledger) for ledger in ledgers)
        assert first.basis.modernization_cost.best_estimate == pytest.approx(16000.0 * 1.05**3 + 500.0)
        assert first == second
        assert ledgers[0].records == ledgers[1].records

    def test_a_finished_result_takes_nothing_more(self, database: CostDatabase) -> None:
        """Nobody can add an entry or a figure that the totals do not hold."""
        build = TimelinePipeline.run(_context(database, _heat_pump_inputs()), ProvenanceLedger())
        with pytest.raises(TypeError, match="do not change"):
            build.timeline.add(build.timeline.entries[0])
        changed: Any = build
        with pytest.raises(FrozenInstanceError):
            changed.sunk_cost = UncertainValue.ZERO
        with pytest.raises(FrozenInstanceError):
            changed.basis.modernization_cost = UncertainValue.ZERO
        with pytest.raises(TypeError):
            changed.anyway_credits["HeatPump"] = None

    def test_the_levy_basis_adds_up_to_its_parts(self) -> None:
        """Cost and credit are stated amount by amount, the support is read off the timeline."""
        credit = ModernizationLevySubjectBasis(
            subject="HeatPump", avoided_maintenance_in_euro=UncertainValue.exact(4000.0), avoided_maintenance_provenance_ids=(7,)
        )
        costs = [
            ModernizationLevySubjectBasis(subject=subject, asset_class_name=name, modernization_cost_in_euro=UncertainValue.exact(euro))
            for subject, name, euro in (("HeatPump", "HEAT_PUMP", 16000.0), ("Roof", "ROOF", 20000.0), ("HeatPump", None, 1000.0))
        ]
        entries = [
            CashFlowEntry(0, UncertainValue.exact(-5000.0), CostCategory.SUBSIDY, "HeatPump", provenance_ids=(3,)),
            CashFlowEntry(1, UncertainValue(-250.0, -300.0, -200.0), CostCategory.SUBSIDY, "financing", provenance_ids=(4,)),
            CashFlowEntry(1, UncertainValue.exact(80.0), CostCategory.MAINTENANCE, "HeatPump", provenance_ids=(5,)),
        ]
        basis = ModernizationLevyBasis.of_contributions([*costs, credit], entries)
        assert [
            (
                part.subject,
                part.asset_class_name,
                part.modernization_cost_in_euro.best_estimate,
                part.subsidies_received_in_euro.best_estimate,
                part.avoided_maintenance_in_euro.best_estimate,
            )
            for part in basis.by_subject
        ] == [("HeatPump", "HEAT_PUMP", 17000.0, 5000.0, 4000.0), ("Roof", "ROOF", 20000.0, 0.0, 0.0), ("financing", None, 0.0, 250.0, 0.0)]
        assert basis.modernization_cost == UncertainValue.exact(37000.0)
        assert basis.subsidies == UncertainValue(5250.0, 5200.0, 5300.0)
        assert basis.avoided_maintenance == UncertainValue.exact(4000.0)
        assert basis.provenance_ids == (3, 4, 7)


@pytest.mark.parametrize(
    ("installation_context", "accounting", "mode", "expected"),
    [
        (InstallationContext.BROWNFIELD, Accounting.FINANCIAL, SubsidyMode.full(), (True, False, True)),
        (InstallationContext.BROWNFIELD, Accounting.FINANCIAL, SubsidyMode.none(), (True, False, False)),
        (InstallationContext.GREENFIELD, Accounting.MACROECONOMIC, SubsidyMode.full(), (True, True, False)),
        (InstallationContext.OPERATING_ONLY, Accounting.FINANCIAL, SubsidyMode.full(), (False, False, False)),
    ],
)
def test_what_a_perspective_books(
    installation_context: InstallationContext, accounting: Accounting, mode: SubsidyMode, expected: Tuple[bool, bool, bool]
) -> None:
    """Investments, costs of society and subsidies follow from the context, the accounting and the subsidy mode."""
    perspective = _perspective(installation_context=installation_context, accounting=accounting, subsidy_mode=mode)
    assert (perspective.includes_investments, perspective.is_macroeconomic, perspective.books_subsidies) == expected

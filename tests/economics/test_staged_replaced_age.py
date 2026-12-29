"""A part that a later stage of a plan replaces is as old as it is in that year, renewals in between included.

The value written off and the replacement a rent increase deducts both follow from the age of the unit that leaves the
house: older than in year 0 if it is still the first one, younger if the plan has renewed it since.
"""

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.context_resolution import RegisterStatement
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase, DeviceEntry, EnergyPriceEntry
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister, InstallationYearOrigin, StageStart
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, Perspective
from hisim.economics.serialization import asset_from_json, asset_to_json
from hisim.economics.service_life import LifeOrigin, SubjectLife
from hisim.economics.staged import InvestmentOverride, Stage, StagedEvaluator, StagedResult
from hisim.economics.staged_standing_units import StandingUnits
from hisim.economics.timeline import Actor, CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.economics.ledger_completeness import LedgerCompleteness
from tests.economics.synthetic_stages import brownfield_perspective, engine_default_source, entry_signature, human_judgement_provenance

pytestmark = pytest.mark.base


class HeatingPlan:
    """A let German house whose old boiler or heat pump another heat pump replaces, at round prices and without interest effects.

    A boiler costs 6,000 EUR and lives 18 years, a heat pump costs 18,000 EUR and lives 20. Of district heating, at the price
    and life of a heat pump, 45 % would have been spent anyway. The plan starts in 2026.
    """

    YEAR_ZERO: ClassVar[int] = 2026
    HORIZON_IN_YEARS: ClassVar[int] = 20
    BOILER_LIFE_IN_YEARS: ClassVar[float] = 18.0
    HEAT_PUMP_LIFE_IN_YEARS: ClassVar[float] = 20.0
    BOILER_PRICE_IN_EURO: ClassVar[float] = 6000.0
    HEAT_PUMP_PRICE_IN_EURO: ClassVar[float] = 18000.0
    DISTRICT_HEATING_ENERGY_SHARE: ClassVar[float] = 0.55
    SIZE_IN_KW: ClassVar[float] = 10.0
    #: Large enough that no cap on the rent increase binds.
    LIVING_AREA_IN_M2: ClassVar[float] = 400.0
    LANDLORD: ClassVar[Perspective] = replace(brownfield_perspective(), id="landlord", actor_scope=ActorScope.LANDLORD)
    OLD: ClassVar[str] = "old_part"
    NEW: ClassVar[str] = "new_heat_pump"

    @classmethod
    def write_database(cls, directory: Path) -> CostDatabase:
        """Write a self-contained German cost database pricing the 6,000 EUR boiler and 18,000 EUR heat pump."""
        directory.mkdir(parents=True, exist_ok=True)
        sources = {
            "sources": [
                {
                    "id": "src_replaced_age_test",
                    "citation": "Synthetic replaced-asset ageing test data",
                    "publication_year": cls.YEAR_ZERO,
                    "retrieved": "2026-12-26",
                    "kind": "EXPERT_ESTIMATE",
                    "author": "human",
                    "notes": "Invented for tests/economics/test_staged_replaced_age.py.",
                },
                engine_default_source(),
            ]
        }
        prices = {
            "entries": [
                {
                    "carrier": "ELECTRICITY",
                    "year": cls.YEAR_ZERO,
                    "working_price_in_euro_per_kwh": 0.30,
                    "standing_charge_in_euro_per_year": 0.0,
                    "emission_factor_in_kg_per_kwh": 0.3,
                    "co2_price_exposure": 0.0,
                    "tax_and_levy_share": 0.0,
                    "quantity_unit": "kWh",
                    "notes": "Synthetic German electricity price.",
                },
            ]
        }
        for row in prices["entries"]:
            row["provenance"] = human_judgement_provenance(
                row, EnergyPriceEntry.provenance_keys_for(EnergyCarrier(row["carrier"])), "src_replaced_age_test"
            )
        devices = {
            "entries": [
                cls._device_row("GAS_HEATER", cls.BOILER_PRICE_IN_EURO / cls.SIZE_IN_KW, cls.BOILER_LIFE_IN_YEARS),
                cls._device_row("HEAT_PUMP", cls.HEAT_PUMP_PRICE_IN_EURO / cls.SIZE_IN_KW, cls.HEAT_PUMP_LIFE_IN_YEARS),
                cls._device_row(
                    "DISTRICT_HEATING", cls.HEAT_PUMP_PRICE_IN_EURO / cls.SIZE_IN_KW, cls.HEAT_PUMP_LIFE_IN_YEARS,
                    energy_related_cost_share=cls.DISTRICT_HEATING_ENERGY_SHARE,
                ),
            ]
        }
        (directory / "sources.json").write_text(json.dumps(sources), encoding="utf-8")
        (directory / "energy_prices_DE.json").write_text(json.dumps(prices), encoding="utf-8")
        (directory / "devices_DE.json").write_text(json.dumps(devices), encoding="utf-8")
        return CostDatabase(str(directory))

    @classmethod
    def _device_row(cls, component_type: str, specific_price_in_euro_per_kw: float, life_in_years: float, **fields: float) -> Dict[str, object]:
        """Return one synthetic device row valid from 2026 with zero installation, planning, removal and maintenance."""
        row: Dict[str, object] = {
            "component_type": component_type,
            "valid_from_year": cls.YEAR_ZERO,
            "specific_investment": {"value": specific_price_in_euro_per_kw, "per_unit": "kW"},
            "scaling_exponent": None,
            "fixed_installation_cost_in_euro": 0.0,
            "planning_cost_in_euro": 0.0,
            "removal_cost_in_euro": 0.0,
            "maintenance_rate_per_year": 0.0,
            "fixed_operation_cost_in_euro_per_year": 0.0,
            "service_life_in_years": life_in_years,
            "embodied_co2": {"value": 0.0, "per_unit": "kW"},
            "vat_rate": 0.0,
            "price_basis": "AS_LEGACY",
            "price_scope": "installed",
            "notes": f"Synthetic {component_type} row for replaced-asset ageing tests.",
            **fields,
        }
        row["provenance"] = human_judgement_provenance(row, DeviceEntry.provenance_keys(), "src_replaced_age_test")
        return row

    @classmethod
    def parameters(cls, **changes: Any) -> EconomicParameters:
        """Return zero-escalation German parameters starting in 2026 with a threshold of 2 years, with the given changes."""
        parameters = EconomicParameters(
            observation_period_in_years=cls.HORIZON_IN_YEARS,
            interest_rate=0.03,
            country="DE",
            price_basis_year=cls.YEAR_ZERO,
            co2_price_scenario="none",
            apply_subsidies=False,
            general_price_escalation_rate=0.0,
            investment_price_escalation_rate=0.0,
            anyway_threshold_years=2.0,
        )
        return replace(parameters, **changes)

    @classmethod
    def boiler(cls, installation_year: int, *replaced_by: ComponentType, subject: Optional[str] = None) -> ExistingAsset:
        """Return the inventory's entry of the house's boiler."""
        return ExistingAsset(
            asset_class=ComponentType.GAS_HEATER, size=cls.SIZE_IN_KW, size_unit=Units.KILOWATT,
            installation_year=installation_year, replaced_by_asset_classes=list(replaced_by), subject=subject,
        )

    @classmethod
    def part(cls, name: str, asset_class: ComponentType, **facts: Any) -> SubjectCostFacts:
        """Return one part of 10 kW at the database's price; `facts` may state a service life or that it is a one-off."""
        source = "synthetic replaced-age test" if "lifetime_override_in_years" in facts else None
        return SubjectCostFacts(name, ComponentCostFacts(asset_class=asset_class, size=cls.SIZE_IN_KW, size_unit=Units.KILOWATT, override_source=source, **facts))

    @classmethod
    def stage(cls, from_year: int, parts: Sequence[SubjectCostFacts], *inventory: ExistingAsset) -> Stage:
        """Return one stage with the given parts and the given inventory of the house."""
        inputs = EvaluationInputs(
            simulation_year=cls.YEAR_ZERO,
            simulated_period_fraction=1.0,
            cost_facts=list(parts),
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=0.0)],
            existing_assets=ExistingAssetRegister(assets=list(inventory)),
            living_area_in_m2=cls.LIVING_AREA_IN_M2,
        )
        return Stage(inputs=inputs, from_year=from_year, label=f"year {from_year}")

    @classmethod
    def boiler_stages(cls, installation_year: int, replaced_in_year: int, new: ComponentType = ComponentType.HEAT_PUMP, **facts: Any) -> List[Stage]:
        """Return the house with its boiler, which may state facts of its own, and the stage whose new device replaces it."""
        inventory = cls.boiler(installation_year, new)
        return [
            cls.stage(0, [cls.part(cls.OLD, ComponentType.GAS_HEATER, **facts)], inventory),
            cls.stage(replaced_in_year, [cls.part(cls.NEW, new)], inventory),
        ]

    @classmethod
    def evaluate(cls, database: CostDatabase, stages: Sequence[Stage], *quotes: InvestmentOverride, **changes: Any) -> StagedResult:
        """Price the plan for the landlord, with the given changes of the parameters; every figure must name its inputs."""
        result = StagedEvaluator(database).evaluate(
            stages, cls.parameters(**changes), cls.LANDLORD, plan_start_year=cls.YEAR_ZERO, investment_overrides=quotes
        )
        assert LedgerCompleteness.problems_of_result("plan", result) == []
        return result

    @classmethod
    def renewed_in_years(cls, result: StagedResult) -> List[int]:
        """Return the years the plan renews the old part in."""
        return [entry.year for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT and entry.subject == cls.OLD]

    @classmethod
    def written_off_inputs(cls, result: StagedResult) -> Dict[str, Any]:
        """Return field -> value of the register's records that the written-off value cites."""
        assert result.ledger is not None
        records = [result.ledger.get(record_id) for record_id in result.plan.sunk_cost_provenance_ids_by_subject[cls.NEW]]
        return {record.parameter.rsplit(".", 1)[1]: record.value for record in records if record.parameter.startswith("existing_assets.")}

    @staticmethod
    def rent_increases_by_year(result: StagedResult) -> Dict[int, float]:
        """Return year -> what the tenant pays more in that year, in euro."""
        return {
            entry.year: entry.amount_in_euro.best_estimate
            for entry in result.plan.timeline.entries
            if entry.category is CostCategory.MODERNIZATION_LEVY and entry.payer is Actor.TENANT
        }


@dataclass(frozen=True)
class OldPart:
    """An old part, the year a new heat pump replaces it in, and what is calculated by hand for it.

    `installed_in` is the calendar year of the house's boiler, or None for a heat pump the plan buys. `present` states
    the stages before the replacement: their start year and whether they have the part.
    """

    installed_in: Optional[int]
    replaced_in_year: int
    renewed_in_years: Tuple[int, ...]
    age_in_years: int
    written_off_in_euro: float
    facts: Mapping[str, Any]
    present: Tuple[Tuple[int, bool], ...] = ((0, True),)

    def stages(self) -> List[Stage]:
        """Return the plan."""
        asset_class = ComponentType.HEAT_PUMP if self.installed_in is None else ComponentType.GAS_HEATER
        inventory = [] if self.installed_in is None else [HeatingPlan.boiler(self.installed_in, ComponentType.HEAT_PUMP)]
        old = HeatingPlan.part(HeatingPlan.OLD, asset_class, **self.facts)
        stages = [HeatingPlan.stage(year, [old] if has_part else [], *inventory) for year, has_part in self.present]
        return [*stages, HeatingPlan.stage(self.replaced_in_year, [HeatingPlan.part(HeatingPlan.NEW, ComponentType.HEAT_PUMP)], *inventory)]


@pytest.fixture(name="database", scope="module")
def fixture_database(tmp_path_factory: pytest.TempPathFactory) -> CostDatabase:
    """Build the synthetic German database once for the module."""
    return HeatingPlan.write_database(tmp_path_factory.mktemp("replaced_age_de"))


class TestTheUnitThatLeaves:
    """The age, the renewals before it and the value written off belong to one and the same unit."""

    LIVES_5: ClassVar[Mapping[str, Any]] = {"lifetime_override_in_years": 5.0}
    BOUGHT_IN_YEAR_1: ClassVar[Tuple[Tuple[int, bool], ...]] = ((0, False), (1, True))

    @pytest.mark.parametrize(
        "old",
        [
            # The house's boiler: price 6,000 x years left / life.
            pytest.param(OldPart(2014, 4, (), 16, 6000.0 * 2 / 18, {}), id="before-the-first-renewal"),
            pytest.param(OldPart(2010, 2, (), 18, 0.0, {}), id="in-the-year-of-the-first-renewal"),
            pytest.param(OldPart(2010, 5, (2,), 3, 6000.0 * 15 / 18, {}), id="after-one-renewal"),
            pytest.param(OldPart(2016, 8, (1, 6), 2, 6000.0 * 3 / 5, LIVES_5), id="after-two-renewals-on-its-own-life"),
            pytest.param(OldPart(2016, 6, (1,), 5, 0.0, LIVES_5), id="in-the-year-of-the-second-renewal"),
            pytest.param(OldPart(2010, 5, (), 21, 6000.0 * 4 / 25, {"lifetime_override_in_years": 25.0}), id="own-life-longer-than-its-class"),
            pytest.param(OldPart(2022, 9, (2, 8), 1, 6000.0 * 4.6 / 5.6, {"lifetime_override_in_years": 5.6}), id="life-of-5.6-years-is-renewed-every-6"),
            pytest.param(OldPart(2000, 2, (1,), 1, 6000.0 * 17 / 18, {}), id="overdue-in-year-0-is-renewed-in-year-1"),
            pytest.param(OldPart(2028, 4, (), 2, 6000.0 * 16 / 18, {}), id="installed-after-the-start-of-the-plan"),
            pytest.param(OldPart(2010, 5, (), 21, 0.0, {"one_off": True}), id="one-off-is-never-renewed"),
            pytest.param(OldPart(2010, 5, (), 21, 0.0, {}, ((0, False),)), id="no-cost-subject-renews-it"),
            pytest.param(OldPart(2010, 5, (3,), 2, 6000.0 * 16 / 18, {}, BOUGHT_IN_YEAR_1), id="only-a-later-stage-lists-the-house's-own"),
            # A heat pump the plan bought: price 18,000 x years left / life.
            pytest.param(OldPart(None, 4, (), 3, 18000.0 * 17 / 20, {}, BOUGHT_IN_YEAR_1), id="planned-before-its-first-renewal"),
            pytest.param(OldPart(None, 9, (6,), 3, 18000.0 * 2 / 5, LIVES_5, BOUGHT_IN_YEAR_1), id="planned-after-one-renewal"),
            pytest.param(OldPart(None, 14, (), 13, 0.0, {**LIVES_5, "one_off": True}, BOUGHT_IN_YEAR_1), id="planned-one-off"),
            pytest.param(
                OldPart(None, 20, (19,), 1, 18000.0 * 17 / 18, {"lifetime_of_asset_class": ComponentType.GAS_HEATER}, BOUGHT_IN_YEAR_1),
                id="planned-on-the-life-of-another-class",
            ),
            # Kept from year 3 on it is renewed in the year round(1 + 2.5) = 4, not two years after its purchase.
            pytest.param(
                OldPart(None, 5, (4,), 1, 18000.0 * 1.5 / 2.5, {"lifetime_override_in_years": 2.5}, (*BOUGHT_IN_YEAR_1, (3, True))),
                id="planned-and-kept-by-a-stage-in-between",
            ),
            pytest.param(
                OldPart(None, 12, (6,), 2, 18000.0 * 3 / 5, LIVES_5, (*BOUGHT_IN_YEAR_1, (8, False), (10, True))), id="planned-removed-and-bought-again",
            ),
        ],
    )
    def test_age_and_written_off_value(self, database: CostDatabase, old: OldPart) -> None:
        """The renewals the plan pays for, the age the ledger states and the value written off are those calculated by hand."""
        result = HeatingPlan.evaluate(database, old.stages())

        assert tuple(HeatingPlan.renewed_in_years(result)) == old.renewed_in_years
        assert HeatingPlan.written_off_inputs(result)["stated_age_in_years"] == old.age_in_years
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(old.written_off_in_euro)

    @pytest.mark.parametrize("kept_comes_first", [True, False])
    def test_the_boiler_that_stays_is_not_the_one_that_leaves(self, database: CostDatabase, kept_comes_first: bool) -> None:
        """Two boilers of 2010 and a heat pump of year 8 for one of them.

        The one that leaves lives 18 years: renewed in year 2, 6 years old, 6,000 x 12 / 18 = 4,000 EUR. The one that stays
        lives 10 and is renewed in the years 1 and 11.
        """
        kept = HeatingPlan.part("kept", ComponentType.GAS_HEATER, lifetime_override_in_years=10.0)
        old, stays = HeatingPlan.part(HeatingPlan.OLD, ComponentType.GAS_HEATER), HeatingPlan.boiler(2010, subject="kept")
        result = HeatingPlan.evaluate(database, [
            HeatingPlan.stage(0, [kept, old] if kept_comes_first else [old, kept], stays, HeatingPlan.boiler(2010, subject=HeatingPlan.OLD)),
            HeatingPlan.stage(
                8, [kept, HeatingPlan.part(HeatingPlan.NEW, ComponentType.HEAT_PUMP)], stays, HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP, subject=HeatingPlan.NEW)
            ),
        ])
        assert HeatingPlan.renewed_in_years(result) == [2]
        assert HeatingPlan.written_off_inputs(result) == {"installation_year": 2010.0, "stated_age_in_years": 6.0, "size": 10.0}
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(4000.0)
        assert [entry.year for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT and entry.subject == "kept"] == [1, 11]

    def test_the_last_stage_that_has_the_part_states_its_life(self, database: CostDatabase) -> None:
        """From year 1 on the boiler of 2010 lives 25 years instead of its class's 18: in year 5 it has 4 of 25 left."""
        inventory = HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP)
        result = HeatingPlan.evaluate(database, [
            HeatingPlan.stage(0, [HeatingPlan.part(HeatingPlan.OLD, ComponentType.GAS_HEATER)], inventory),
            HeatingPlan.stage(1, [HeatingPlan.part(HeatingPlan.OLD, ComponentType.GAS_HEATER, lifetime_override_in_years=25.0)], inventory),
            HeatingPlan.stage(5, [HeatingPlan.part(HeatingPlan.NEW, ComponentType.HEAT_PUMP)], inventory),
        ])
        assert HeatingPlan.renewed_in_years(result) == []
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(6000.0 * 4 / 25)

    def test_two_boilers_that_leave_together_keep_their_own_ages(self, database: CostDatabase) -> None:
        """One lives 10 years, is 7 years old in year 8 and writes off 1,800 EUR; the other lives 18, is 6 and writes off 4,000."""
        parts = [HeatingPlan.part("short", ComponentType.GAS_HEATER, lifetime_override_in_years=10.0), HeatingPlan.part("long", ComponentType.GAS_HEATER)]
        result = HeatingPlan.evaluate(database, [
            HeatingPlan.stage(0, parts, HeatingPlan.boiler(2010, subject="short"), HeatingPlan.boiler(2010, subject="long")),
            HeatingPlan.stage(
                8, [HeatingPlan.part(name, ComponentType.HEAT_PUMP) for name in ("first", "second")],
                HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP, subject="first"), HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP, subject="second"),
            ),
        ])
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(1800.0 + 4000.0)

    def test_two_boilers_are_told_apart_by_their_year(self, database: CostDatabase) -> None:
        """The boiler of 2020 is renewed in the years 1 and 6 and is 2 of 5 years old in year 8; that of 2010 has other dates."""
        kept = HeatingPlan.part("kept", ComponentType.GAS_HEATER)
        old = HeatingPlan.part(HeatingPlan.OLD, ComponentType.GAS_HEATER, **self.LIVES_5)
        stays = HeatingPlan.boiler(2010, subject="kept")
        result = HeatingPlan.evaluate(database, [
            HeatingPlan.stage(0, [kept, old], stays, HeatingPlan.boiler(2020, subject=HeatingPlan.OLD)),
            HeatingPlan.stage(
                8, [kept, HeatingPlan.part(HeatingPlan.NEW, ComponentType.HEAT_PUMP)], stays, HeatingPlan.boiler(2020, ComponentType.HEAT_PUMP, subject=HeatingPlan.NEW)
            ),
        ])
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(6000.0 * 3 / 5)

    @pytest.mark.parametrize(
        "old, stated",
        [
            pytest.param(OldPart(2010, 5, (2,), 3, 5000.0, {}), {"installation_year": 2010.0, "stated_age_in_years": 3.0, "size": 10.0}, id="house"),
            pytest.param(
                OldPart(2010, 5, (), 21, 960.0, {"lifetime_override_in_years": 25.0}),
                {"installation_year": 2010.0, "stated_age_in_years": 21.0, "size": 10.0, "stated_service_life_in_years": 25.0}, id="house-on-its-own-life",
            ),
            pytest.param(
                OldPart(None, 9, (6,), 3, 7200.0, LIVES_5, BOUGHT_IN_YEAR_1),
                {"stated_age_in_years": 3.0, "size": 10.0, "stated_service_life_in_years": 5.0}, id="planned-on-its-own-life",
            ),
        ],
    )
    def test_the_written_off_value_names_what_it_is_computed_from(self, database: CostDatabase, old: OldPart, stated: Dict[str, float]) -> None:
        """The age when it is replaced, the year the house's part is from, and a life that is not its class's are inputs."""
        assert HeatingPlan.written_off_inputs(HeatingPlan.evaluate(database, old.stages())) == stated

    def test_the_life_of_another_class_cites_the_row_of_that_class(self, database: CostDatabase) -> None:
        """A heat pump that lives as long as a boiler is written down over the boiler's 18 years, which the boiler's row states."""
        facts = {"lifetime_of_asset_class": ComponentType.GAS_HEATER}
        result = HeatingPlan.evaluate(database, OldPart(None, 20, (19,), 1, 17000.0, facts, self.BOUGHT_IN_YEAR_1).stages())
        assert result.ledger is not None
        cited = {result.ledger.get(record_id).parameter for record_id in result.plan.sunk_cost_provenance_ids_by_subject[HeatingPlan.NEW]}
        assert {name for name in cited if "service_life" in name} == {"devices_DE.GAS_HEATER@2026.service_life_in_years"}


class TestTheRentIncrease:
    """A landlord may add 10 % of the heat pump's 18,000 EUR to the rent a year.

    If the old boiler was due anyway, 30 % of its avoided 6,000 EUR is deducted first: 10 % of 16,200 EUR.
    """

    @pytest.mark.parametrize(
        "installation_year, replaced_in_year, rent_increase_in_euro",
        [
            pytest.param(2014, 4, 1620.0, id="two-years-left-in-year-4"),
            pytest.param(2010, 5, 1800.0, id="renewed-in-year-2"),
        ],
    )
    def test_it_follows_the_age_in_the_year_of_the_replacement(
        self, database: CostDatabase, installation_year: int, replaced_in_year: int, rent_increase_in_euro: float
    ) -> None:
        """The boiler of 2014 is due within the threshold of 2 years; that of 2010 was renewed and is not."""
        result = HeatingPlan.evaluate(database, HeatingPlan.boiler_stages(installation_year, replaced_in_year))
        years = range(replaced_in_year + 1, HeatingPlan.HORIZON_IN_YEARS + 1)
        assert HeatingPlan.rent_increases_by_year(result) == {year: pytest.approx(rent_increase_in_euro) for year in years}

    @pytest.mark.parametrize(
        "rates, quoted",
        [
            pytest.param({"investment_price_escalation_rate": 0.05}, False, id="one-rate-for-everything"),
            pytest.param({"investment_price_escalation_rates": {ComponentType.GAS_HEATER: 0.05}}, False, id="only-the-boiler-gets-dearer"),
            pytest.param({"investment_price_escalation_rate": 0.05}, True, id="the-heat-pump-is-quoted"),
        ],
    )
    def test_the_avoided_renewal_is_priced_in_its_own_year(self, database: CostDatabase, rates: Dict[str, Any], quoted: bool) -> None:
        """Replaced in year 4 with 2 years left, the boiler was due in year 6: 6,000 x 1.05^6, whatever the heat pump costs."""
        quotes = [InvestmentOverride(stage=1, measure_id="heating_system", amount_in_euro=20000.0, source="installer", main_subject=HeatingPlan.NEW)]
        result = HeatingPlan.evaluate(database, HeatingPlan.boiler_stages(2014, 4), *(quotes if quoted else []), **rates)

        context = result.per_stage[1].allocation_context
        assert context is not None
        assert context.avoided_maintenance_in_euro.best_estimate == pytest.approx(6000.0 * 1.05**6)

    @pytest.mark.parametrize(
        "quoted, avoided_in_euro",
        [pytest.param(False, 18000.0 * 0.45 * 1.05**6, id="price-of-year-0"), pytest.param(True, 20000.0 * 0.45 * 1.05**2, id="quote-of-year-4")],
    )
    def test_the_avoided_share_of_the_measure_is_at_the_price_of_the_measure(self, database: CostDatabase, quoted: bool, avoided_in_euro: float) -> None:
        """45 % of district heating bought in year 4 would have been spent in year 6; a quote is at the prices of year 4."""
        quotes = [InvestmentOverride(stage=1, measure_id="heating_system", amount_in_euro=20000.0, source="installer", main_subject=HeatingPlan.NEW)]
        stages = HeatingPlan.boiler_stages(2014, 4, ComponentType.DISTRICT_HEATING)
        result = HeatingPlan.evaluate(database, stages, *(quotes if quoted else []), investment_price_escalation_rate=0.05)

        context = result.per_stage[1].allocation_context
        assert context is not None
        assert context.avoided_maintenance_in_euro.best_estimate == pytest.approx(avoided_in_euro)

    def test_its_record_names_the_year_of_the_plan_and_the_amount_that_is_deducted(self, database: CostDatabase) -> None:
        """Replaced in year 5 with 3 years left, the boiler of 2016 was due in year 8: 6,000 x 1.05^8 = 8,864.73 EUR."""
        result = HeatingPlan.evaluate(database, HeatingPlan.boiler_stages(2016, 5), investment_price_escalation_rate=0.05, anyway_threshold_years=3.0)

        context = result.per_stage[1].allocation_context
        assert context is not None and result.ledger is not None
        assert context.avoided_maintenance_in_euro.best_estimate == pytest.approx(8864.73, abs=0.005)
        (detail,) = [record.detail for record in result.ledger.records if record.parameter == f"{HeatingPlan.NEW}.anyway_share"]
        assert detail is not None and "due in year 8 at 8,864.73 EUR" in detail


def test_a_replacement_in_year_0_equals_the_plain_evaluation(database: CostDatabase) -> None:
    """The boiler of 2010 is 16 of 18 years old in year 0; the plan books, writes off and cites what one evaluation does."""
    stages = HeatingPlan.boiler_stages(2010, 0)
    result = HeatingPlan.evaluate(database, stages)
    plain = EconomicEvaluator(
        database, HeatingPlan.parameters(), plan_year_zero=HeatingPlan.YEAR_ZERO, book_anyway_credit=False
    ).evaluate(stages[1].inputs, HeatingPlan.LANDLORD)

    assert entry_signature(result.plan.timeline.entries) == entry_signature(plain.timeline.entries)
    assert result.plan.modernization_levy == plain.modernization_levy
    assert result.plan.sunk_cost_written_off_in_euro == plain.sunk_cost_written_off_in_euro
    assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(6000.0 * 2 / 18)
    assert HeatingPlan.written_off_inputs(result) == {"installation_year": 2010.0, "size": 10.0}


def test_a_plan_of_one_stage_states_in_the_register_the_life_that_two_stages_read_from_the_part(database: CostDatabase) -> None:
    """A boiler of 2010 that lives 25 years has 9 left in year 0: 6,000 x 9 / 25 = 2,160 EUR, however the plan states it."""
    two = HeatingPlan.boiler_stages(2010, 0, lifetime_override_in_years=25.0)
    stated = replace(HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP), stated_service_life_in_years=25.0)
    one = [HeatingPlan.stage(0, [HeatingPlan.part(HeatingPlan.NEW, ComponentType.HEAT_PUMP)], stated)]
    register_only = [HeatingPlan.stage(0, [HeatingPlan.part(HeatingPlan.OLD, ComponentType.GAS_HEATER)], stated), *one]

    results = [HeatingPlan.evaluate(database, stages) for stages in (two, one, register_only)]

    for result in results:
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(2160.0)
        assert HeatingPlan.written_off_inputs(result) == {"installation_year": 2010.0, "size": 10.0, "stated_service_life_in_years": 25.0}
        assert entry_signature(result.plan.timeline.entries) == entry_signature(results[0].plan.timeline.entries)


class TestTheRecords:
    """What the staged evaluator hands to the evaluation refuses what cannot be."""

    LIFE: ClassVar[SubjectLife] = SubjectLife(5.0, LifeOrigin.REQUEST, 2016, InstallationYearOrigin.REQUEST)

    def test_a_stage_starts_in_the_plan(self) -> None:
        """Year -1 lies before the plan, a stage of year 0 has no prices of a later year, and a price level is a price."""
        assert StageStart(4, {"HeatPump": 1.2}).price_level("HeatPump") == 1.2
        assert StageStart(4, {"HeatPump": 1.2}).price_level("quoted") == StageStart().price_level("HeatPump") == 1.0
        with pytest.raises(ValueError, match="counts from the start of the plan"):
            StageStart(-1)
        with pytest.raises(ValueError, match="stage of year 0"):
            StageStart(0, {"HeatPump": 1.2})
        assert StageStart(0, {"HeatPump": 1.0}).price_level("HeatPump") == 1.0
        for level in (0.0, -1.0, float("nan"), float("inf")):
            with pytest.raises(ValueError, match="price level must be finite"):
                StageStart(4, {"HeatPump": level})

    def test_the_price_levels_of_a_stage_do_not_change_with_the_callers(self) -> None:
        """The record keeps a copy, so what the caller does to its mapping afterwards changes nothing."""
        levels = {"HeatPump": 1.2}
        start = StageStart(4, levels)
        levels["HeatPump"] = 3.0
        assert start.price_level("HeatPump") == 1.2

    def test_a_replaced_asset_was_installed_and_lives(self) -> None:
        """A part of year 3 is -3 years old in year 0 while it is kept; nothing replaces a part that is not there yet."""
        assert replace(HeatingPlan.boiler(2029), stated_age_in_years=-3).stated_age_in_years == -3
        with pytest.raises(ValueError, match="cannot be -3 years old"):
            replace(HeatingPlan.boiler(2029, ComponentType.HEAT_PUMP), stated_age_in_years=-3)
        for life_in_years in (0.0, float("nan"), float("inf")):
            with pytest.raises(ValueError, match="stated_service_life_in_years"):
                replace(HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP), stated_service_life_in_years=life_in_years)
            with pytest.raises(ValueError, match="lifetime_override_in_years must be finite"):
                HeatingPlan.part("old", ComponentType.GAS_HEATER, lifetime_override_in_years=life_in_years)

    @pytest.mark.parametrize("life", [{"stated_service_life_in_years": 25.0}, {"lifetime_of_asset_class": ComponentType.HEAT_PUMP}])
    def test_the_register_states_no_life_for_an_asset_that_stays(self, life: Dict[str, Any]) -> None:
        """A kept boiler is renewed on the life of its cost facts, so a life in the register would change nothing."""
        with pytest.raises(ValueError, match="Nothing replaces the GasHeater"):
            replace(HeatingPlan.boiler(2010), **life)

    def test_the_inputs_file_keeps_the_age_the_life_and_the_number_of_units(self) -> None:
        """What a register entry states is the same after writing and reading; an older file has none of it."""
        plain = HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP)
        for entry in (
            replace(plain, stated_age_in_years=3, stated_service_life_in_years=25.0, count=2), replace(plain, lifetime_of_asset_class=ComponentType.HEAT_PUMP),
        ):
            assert asset_from_json(json.loads(json.dumps(asset_to_json(entry)))) == entry
        new_keys = ("stated_age_in_years", "stated_service_life_in_years", "lifetime_of_asset_class", "count")
        assert asset_from_json({key: value for key, value in asset_to_json(plain).items() if key not in new_keys}) == plain

    def test_the_record_of_a_stated_service_life(self) -> None:
        """25 years for a boiler are recorded under the register's name."""
        record = RegisterStatement.service_life_record(HeatingPlan.boiler(2010), 25.0)
        assert (record.parameter, record.value, record.unit) == ("existing_assets.GAS_HEATER.stated_service_life_in_years", 25.0, "a")

    def test_the_units_after_a_stage(self, database: CostDatabase) -> None:
        """A boiler renewed in year 2 is known until a stage of year 5 buys it anew; a part the plan bought is none of the house's."""
        result = HeatingPlan.evaluate(database, HeatingPlan.boiler_stages(2010, 5)).per_stage[0]
        installed = [0] * HeatingPlan.HORIZON_IN_YEARS + [0]
        house = replace(self.LIFE, installation_year=2010)

        first = StandingUnits().after_stage(result, 0, 0, {HeatingPlan.OLD: 1.0}, {HeatingPlan.OLD: house}, installed)
        assert (first.renewed_in_year, first.house_years) == ({HeatingPlan.OLD: 2}, {HeatingPlan.OLD: 2010})

        planned = replace(house, installation_year=2031, installation_year_origin=InstallationYearOrigin.STAGE)
        second = first.after_stage(result, 1, 5, {HeatingPlan.OLD: 1.0}, {HeatingPlan.OLD: planned}, installed)
        assert (second.renewed_in_year, second.house_years) == ({}, {})

    def test_a_part_of_the_house_is_known_by_its_year_and_then_by_its_size(self) -> None:
        """Of the parts that leave, the entry's own is of its class and year; of two such, the one of its size, else the first."""
        units = StandingUnits(house_years={"other": 2015, "small": 2016, "large": 2016})
        parts = [HeatingPlan.part(name, ComponentType.GAS_HEATER) for name in ("planned", "other", "small")]
        large = SubjectCostFacts("large", replace(parts[2].facts, size=20.0))
        boiler = HeatingPlan.boiler(2016)

        assert units.part_of(boiler, [*parts, large]) == parts[2]
        assert units.part_of(replace(boiler, size=20.0), [*parts, large]) == large
        assert units.part_of(replace(boiler, size=30.0), [*parts, large]) == parts[2]
        assert units.part_of(boiler, parts[:2]) is None
        assert units.part_of(boiler, [HeatingPlan.part("small", ComponentType.HEAT_PUMP)]) is None

    def test_the_entry_of_a_part_that_leaves(self) -> None:
        """Renewed in year 6 it is 2 years old in year 8; an entry without a cost subject is as old as its year says."""
        units, boiler = StandingUnits({"old": 6}), HeatingPlan.boiler(2016, ComponentType.HEAT_PUMP)
        old = HeatingPlan.part("old", ComponentType.GAS_HEATER, **TestTheUnitThatLeaves.LIVES_5)
        known, unknown = units.leaving(boiler, old, 8, 2026), units.leaving(boiler, None, 8, 2026)
        assert (known.stated_age_in_years, known.stated_service_life_in_years) == (2, 5.0)
        assert (unknown.stated_age_in_years, unknown.stated_service_life_in_years) == (18, None)

    @pytest.mark.parametrize(
        "facts, life",
        [
            pytest.param({}, (25.0, None), id="the-part-names-none"),
            pytest.param({"lifetime_override_in_years": 5.0}, (5.0, None), id="the-part-states-one"),
            pytest.param({"lifetime_of_asset_class": ComponentType.HEAT_PUMP}, (None, ComponentType.HEAT_PUMP), id="the-part-names-a-class"),
            pytest.param({"lifetime_override_in_years": 20.0, "lifetime_is_engine_fallback": True}, (25.0, None), id="the-engine-assumed-one"),
        ],
    )
    def test_the_life_of_the_part_wins_over_the_registers(self, facts: Dict[str, Any], life: Tuple[Optional[float], Optional[ComponentType]]) -> None:
        """The register states 25 years; that holds unless the cost facts of the part name a life of their own."""
        boiler = replace(HeatingPlan.boiler(2016, ComponentType.HEAT_PUMP), stated_service_life_in_years=25.0)
        leaves = StandingUnits().leaving(boiler, HeatingPlan.part("old", ComponentType.GAS_HEATER, **facts), 8, 2026)
        assert (leaves.stated_service_life_in_years, leaves.lifetime_of_asset_class) == life

    def test_a_class_without_a_row_is_written_down_over_the_fallback_it_was_renewed_on(self, database: CostDatabase) -> None:
        """The engine renews an oil heater without a row every 20 years: of 2010 and replaced in year 2 it has 2 of 20 left."""
        free = UncertainValue.exact(0.0)
        facts = ComponentCostFacts(
            asset_class=ComponentType.OIL_HEATER, size=10.0, size_unit=Units.KILOWATT, investment_cost_override_in_euro=UncertainValue.exact(5000.0),
            installation_cost_override_in_euro=free, maintenance_rate_override=free, fixed_operation_cost_override_in_euro_per_year=free,
            embodied_co2_override_in_kg=0.0, lifetime_override_in_years=20.0, lifetime_is_engine_fallback=True, override_source="synthetic replaced-age test",
        )
        oil_heater = replace(
            HeatingPlan.boiler(2010, ComponentType.HEAT_PUMP), asset_class=ComponentType.OIL_HEATER, replacement_cost_override_in_euro=UncertainValue.exact(5000.0),
            removal_cost_in_euro=free,
        )
        result = HeatingPlan.evaluate(database, [
            HeatingPlan.stage(0, [SubjectCostFacts(HeatingPlan.OLD, facts)], oil_heater),
            HeatingPlan.stage(2, [HeatingPlan.part(HeatingPlan.NEW, ComponentType.HEAT_PUMP)], oil_heater),
        ])
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(5000.0 * 2 / 20)

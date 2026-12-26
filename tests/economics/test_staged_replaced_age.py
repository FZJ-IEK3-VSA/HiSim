"""A staged plan replacing an old part in a later year uses the age of the part standing in the house then.

When a later stage replaces an existing asset, both its written-off book value (`sunk_cost_written_off_in_euro`) and
the German modernization levy (`modernization_levy`, via the avoided-maintenance anyway credit) depend on the age of
the unit actually standing in the house in the replacement year — older if the original is still there, younger if it
wore out and was renewed in between. Replacing in year 0 is unchanged.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import ClassVar, Dict, List, Optional, Sequence

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.calculators.context_resolution import replaced_asset_age_in_years
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import DeviceEntry, EnergyPriceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, Perspective
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.timeline import Actor, CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.economics.ledger_completeness import LedgerCompleteness
from tests.economics.synthetic_stages import (
    brownfield_perspective,
    engine_default_source,
    entry_signature,
    human_judgement_provenance,
)

pytestmark = pytest.mark.base


class BoilerReplacementPlan:
    """Builds and prices the 2026 German boiler-to-heat-pump plans with a 6,000 EUR / 18-year boiler and an 18,000 EUR heat pump."""

    YEAR_ZERO: ClassVar[int] = 2026
    HORIZON: ClassVar[int] = 20
    BOILER_LIFE_IN_YEARS: ClassVar[float] = 18.0
    BOILER_PRICE_IN_EURO: ClassVar[float] = 6000.0
    HEAT_PUMP_PRICE_IN_EURO: ClassVar[float] = 18000.0
    SIZE_IN_KW: ClassVar[float] = 10.0
    #: Large enough that neither the §559e heating cap (0.50 EUR/m2/mo -> 2,400 EUR/a) nor the §559 cap binds.
    LIVING_AREA_IN_M2: ClassVar[float] = 400.0
    LANDLORD: ClassVar[Perspective] = replace(brownfield_perspective(), id="landlord", actor_scope=ActorScope.LANDLORD)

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
                cls._device_row("HEAT_PUMP", cls.HEAT_PUMP_PRICE_IN_EURO / cls.SIZE_IN_KW, cls.BOILER_LIFE_IN_YEARS),
            ]
        }
        (directory / "sources.json").write_text(json.dumps(sources), encoding="utf-8")
        (directory / "energy_prices_DE.json").write_text(json.dumps(prices), encoding="utf-8")
        (directory / "devices_DE.json").write_text(json.dumps(devices), encoding="utf-8")
        return CostDatabase(str(directory))

    @classmethod
    def _device_row(cls, component_type: str, specific_price_in_euro_per_kw: float, life_in_years: float) -> Dict[str, object]:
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
        }
        row["provenance"] = human_judgement_provenance(row, DeviceEntry.provenance_keys(), "src_replaced_age_test")
        return row

    @classmethod
    def parameters(cls) -> EconomicParameters:
        """Return zero-escalation German parameters starting in 2026 with the default 2-year anyway threshold."""
        return EconomicParameters(
            observation_period_in_years=cls.HORIZON,
            interest_rate=0.03,
            country="DE",
            price_basis_year=cls.YEAR_ZERO,
            co2_price_scenario="none",
            apply_subsidies=False,
            general_price_escalation_rate=0.0,
            investment_price_escalation_rate=0.0,
            anyway_threshold_years=2.0,
        )

    @classmethod
    def stage(cls, from_year: int, parts: Sequence[SubjectCostFacts], boiler_installation_year: int) -> Stage:
        """Return one stage with the given parts and the house's existing gas boiler in the register."""
        boiler = ExistingAsset(
            asset_class=ComponentType.GAS_HEATER,
            size=cls.SIZE_IN_KW,
            size_unit=Units.KILOWATT,
            installation_year=boiler_installation_year,
            replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
        )
        inputs = EvaluationInputs(
            simulation_year=cls.YEAR_ZERO,
            simulated_period_fraction=1.0,
            cost_facts=list(parts),
            billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=0.0)],
            existing_assets=ExistingAssetRegister(assets=[boiler]),
            living_area_in_m2=cls.LIVING_AREA_IN_M2,
        )
        return Stage(inputs=inputs, from_year=from_year, label=f"year {from_year}")

    @classmethod
    def subject(cls, name: str, asset_class: ComponentType) -> SubjectCostFacts:
        """Return one database-priced subject of size 10 kW."""
        return SubjectCostFacts(name, ComponentCostFacts(asset_class=asset_class, size=cls.SIZE_IN_KW, size_unit=Units.KILOWATT))

    @classmethod
    def rent_increases_by_year(cls, result: StagedResult) -> Dict[int, float]:
        """Return year -> tenant's annual modernization levy in euro for all nonzero levy years."""
        return {
            entry.year: entry.amount_in_euro.best_estimate
            for entry in result.plan.timeline.entries
            if entry.category is CostCategory.MODERNIZATION_LEVY and entry.payer is Actor.TENANT
        }

    @classmethod
    def evaluate_plan(cls, database: CostDatabase, boiler_installation_year: int, replace_in_year: int) -> StagedResult:
        """Price stage 0 (kept gas boiler) followed by stage 1 (heat pump in `replace_in_year`)."""
        boiler = cls.subject("boiler", ComponentType.GAS_HEATER)
        heat_pump = cls.subject("heat_pump", ComponentType.HEAT_PUMP)
        stages = [
            cls.stage(0, [boiler], boiler_installation_year),
            cls.stage(replace_in_year, [heat_pump], boiler_installation_year),
        ]
        return StagedEvaluator(database).evaluate(stages, cls.parameters(), cls.LANDLORD, plan_start_year=cls.YEAR_ZERO)


@pytest.fixture(name="database", scope="module")
def fixture_database(tmp_path_factory: pytest.TempPathFactory) -> CostDatabase:
    """Build the synthetic German database once for the module."""
    return BoilerReplacementPlan.write_database(tmp_path_factory.mktemp("replaced_age_de"))


class TestStagedReplacedAssetAge:
    """Replacing an existing part in a later year ages it to that year, renewals in between included."""

    def test_example_1_older_boiler_replaced_in_year_4(self, database: CostDatabase) -> None:
        """A 2014 boiler (18 yr, 6,000 EUR) replaced in year 4 is 16 yr old (2 yr left): 666.67 EUR write-off, 1,620 EUR/a rent increase.

        Fails if the write-off or the German modernization levy uses the boiler's year-0 age of 12 years
        (which would give 2,000 EUR write-off and 1,800 EUR/a rent increase).
        """
        result = BoilerReplacementPlan.evaluate_plan(database, boiler_installation_year=2014, replace_in_year=4)

        # Exact fraction: 6,000 * 2 / 18 = 666.6667 EUR; exact linear arithmetic gives rel=1e-9.
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(6000.0 * 2.0 / 18.0, rel=1e-9)
        assert result.plan.modernization_levy is not None
        assert result.plan.modernization_levy.annual_amount_in_euro.best_estimate == pytest.approx(1620.0, rel=1e-9)
        rent = BoilerReplacementPlan.rent_increases_by_year(result)
        assert rent == {year: pytest.approx(1620.0, rel=1e-9) for year in range(5, BoilerReplacementPlan.HORIZON + 1)}
        # The boiler was not renewed before year 4 (first renewal would be year 6).
        boiler_replacements = [
            entry.year for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT and entry.subject == "boiler"
        ]
        assert boiler_replacements == []
        assert result.ledger is not None
        sunk_params = {
            result.ledger.get(record_id).parameter
            for record_id in result.plan.sunk_cost_provenance_ids_by_subject["heat_pump"]
        }
        assert "existing_assets.GAS_HEATER.installation_year" in sunk_params
        assert "existing_assets.GAS_HEATER.stated_age_in_years" not in sunk_params
        assert LedgerCompleteness.problems_of_result("example_1", result) == []

    def test_example_2_boiler_renewed_in_year_2_and_replaced_in_year_5(self, database: CostDatabase) -> None:
        """A 2010 boiler wears out and is renewed in year 2, then replaced in year 5 (age 3, 15 yr left): 5,000 EUR write-off, 1,800 EUR/a rent increase.

        Fails if the write-off or the German modernization levy uses the boiler's year-0 age of 16 years
        (which would give 666.67 EUR write-off and 1,620 EUR/a rent increase).
        """
        result = BoilerReplacementPlan.evaluate_plan(database, boiler_installation_year=2010, replace_in_year=5)

        boiler_replacements = [
            entry.year for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT and entry.subject == "boiler"
        ]
        assert boiler_replacements == [2]
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(6000.0 * 15.0 / 18.0, rel=1e-9)
        assert result.plan.modernization_levy is not None
        assert result.plan.modernization_levy.annual_amount_in_euro.best_estimate == pytest.approx(1800.0, rel=1e-9)
        rent = BoilerReplacementPlan.rent_increases_by_year(result)
        assert rent == {year: pytest.approx(1800.0, rel=1e-9) for year in range(6, BoilerReplacementPlan.HORIZON + 1)}
        assert LedgerCompleteness.problems_of_result("example_2", result) == []

    def test_boiler_replaced_in_exact_renewal_year_is_not_renewed_first(self, database: CostDatabase) -> None:
        """A 2010 boiler replaced in year 2 (when it wears out) has 0 years left: 0 EUR write-off and 1,620 EUR/a rent increase.

        Fails if a renewal due in the replacement year itself resets the replaced boiler's age to 0.
        """
        result = BoilerReplacementPlan.evaluate_plan(database, boiler_installation_year=2010, replace_in_year=2)

        boiler_replacements = [
            entry.year for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT and entry.subject == "boiler"
        ]
        assert boiler_replacements == []
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(0.0, abs=1e-9)
        assert result.plan.modernization_levy is not None
        assert result.plan.modernization_levy.annual_amount_in_euro.best_estimate == pytest.approx(1620.0, rel=1e-9)

    @pytest.mark.parametrize(
        "boiler_installation_year, expected_write_off_in_euro, expected_rent_increase_in_euro",
        [
            (2014, 6000.0 * 6.0 / 18.0, 1800.0),
            (2010, 6000.0 * 2.0 / 18.0, 1620.0),
        ],
    )
    def test_control_replacing_in_year_0_is_bit_for_bit_unchanged(
        self,
        database: CostDatabase,
        boiler_installation_year: int,
        expected_write_off_in_euro: float,
        expected_rent_increase_in_euro: float,
    ) -> None:
        """Replacing in year 0 matches the plain evaluation entry for entry and keeps the exact year-0 write-off and rent increase.

        Fails if year-0 replacement behaviour changed when adding replacement-year ageing.
        """
        result = BoilerReplacementPlan.evaluate_plan(database, boiler_installation_year=boiler_installation_year, replace_in_year=0)
        heat_pump = BoilerReplacementPlan.subject("heat_pump", ComponentType.HEAT_PUMP)
        stage_one = BoilerReplacementPlan.stage(0, [heat_pump], boiler_installation_year)
        plain = EconomicEvaluator(
            database, BoilerReplacementPlan.parameters(), plan_year_zero=BoilerReplacementPlan.YEAR_ZERO, book_anyway_credit=False
        ).evaluate(stage_one.inputs, BoilerReplacementPlan.LANDLORD)

        assert result.plan.sunk_cost_written_off_in_euro == plain.sunk_cost_written_off_in_euro
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(expected_write_off_in_euro, rel=1e-9)
        assert result.plan.modernization_levy == plain.modernization_levy
        assert result.plan.modernization_levy is not None
        assert result.plan.modernization_levy.annual_amount_in_euro.best_estimate == pytest.approx(expected_rent_increase_in_euro, rel=1e-9)
        assert entry_signature(result.plan.timeline.entries) == entry_signature(plain.timeline.entries)
        assert result.plan.total_npv_in_euro == plain.total_npv_in_euro
        assert LedgerCompleteness.problems_of_result("control_year_0", result) == []

    def test_planned_part_renewed_in_between_is_written_off_at_renewed_age(self, tmp_path: Path) -> None:
        """A heat pump bought in year 1 (life 10 yr, 10,000 EUR) is renewed in year 11 and replaced in year 14 (age 3, 7 yr left): 7,000 EUR write-off.

        Fails if a part bought by an earlier stage ignores its renewal in year 11 and is written off at 0 EUR (age 13).
        """
        database = BoilerReplacementPlan.write_database(tmp_path / "planned_renewal_de")
        # Override the heat pump row to a 10-year life and 1,000 EUR/kW (10,000 EUR at 10 kW).
        devices_path = tmp_path / "planned_renewal_de" / "devices_DE.json"
        devices = json.loads(devices_path.read_text(encoding="utf-8"))
        for entry in devices["entries"]:
            if entry["component_type"] == "HEAT_PUMP":
                entry["service_life_in_years"] = 10.0
                entry["specific_investment"]["value"] = 1000.0
        devices_path.write_text(json.dumps(devices), encoding="utf-8")
        database = CostDatabase(str(tmp_path / "planned_renewal_de"))

        old_hp = BoilerReplacementPlan.subject("old_hp", ComponentType.HEAT_PUMP)
        new_hp = BoilerReplacementPlan.subject("new_hp", ComponentType.HEAT_PUMP)
        empty_register = ExistingAssetRegister(assets=[])
        stages: List[Stage] = []
        for from_year, parts in ((0, []), (1, [old_hp]), (14, [new_hp])):
            inputs = EvaluationInputs(
                simulation_year=BoilerReplacementPlan.YEAR_ZERO,
                simulated_period_fraction=1.0,
                cost_facts=list(parts),
                billing=[BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=0.0)],
                existing_assets=empty_register,
                living_area_in_m2=BoilerReplacementPlan.LIVING_AREA_IN_M2,
            )
            stages.append(Stage(inputs=inputs, from_year=from_year, label=f"year {from_year}"))

        result = StagedEvaluator(database).evaluate(
            stages, BoilerReplacementPlan.parameters(), BoilerReplacementPlan.LANDLORD, plan_start_year=BoilerReplacementPlan.YEAR_ZERO
        )

        old_hp_replacements = [
            entry.year for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT and entry.subject == "old_hp"
        ]
        assert old_hp_replacements == [11]
        assert result.plan.sunk_cost_written_off_in_euro.best_estimate == pytest.approx(10000.0 * 7.0 / 10.0, rel=1e-9)
        # Years 2..14 pay 1,000 EUR/a from stage 1; year 15..20 add 1,000 EUR/a from stage 2 (no anyway credit since 7 yr left > 2 yr).
        rent = BoilerReplacementPlan.rent_increases_by_year(result)
        assert rent[14] == pytest.approx(1000.0, rel=1e-9)
        assert rent[15] == pytest.approx(2000.0, rel=1e-9)
        assert LedgerCompleteness.problems_of_result("planned_renewal", result) == []


class TestReplacedAssetAgeInYears:
    """Direct unit tests for `replaced_asset_age_in_years`, covering normal ageing, renewals, boundaries and invalid input."""

    @staticmethod
    def _asset(installation_year: int, stated_age_in_years: Optional[int] = None) -> ExistingAsset:
        """Return a minimal gas-boiler register entry for direct age checks."""
        return ExistingAsset(
            asset_class=ComponentType.GAS_HEATER,
            size=10.0,
            size_unit=Units.KILOWATT,
            installation_year=installation_year,
            stated_age_in_years=stated_age_in_years,
        )

    @pytest.mark.parametrize(
        "installation_year, life_in_years, replacement_year, expected_age_in_years",
        [
            # Year-0 control cases: unchanged from year-0 age (floored at 0).
            (2014, 18.0, 0, 12),
            (2010, 18.0, 0, 16),
            (2030, 18.0, 0, 0),
            # Example 1 (2014 boiler, life 18, plan starts 2026): not renewed before year 4 -> age 16; exact renewal year 6 -> age 18; year 7 -> renewed in 6 -> age 1.
            (2014, 18.0, 4, 16),
            (2014, 18.0, 6, 18),
            (2014, 18.0, 7, 1),
            # Example 2 (2010 boiler, life 18, plan starts 2026): replaced in year 2 (exact renewal year) -> age 18; year 5 -> renewed in year 2 -> age 3.
            (2010, 18.0, 2, 18),
            (2010, 18.0, 5, 3),
            # Already overdue at year 0 (2000 boiler, age 26): first renewal is year 1; replaced in year 1 -> age 27; replaced in year 2 -> renewed in 1 -> age 1.
            (2000, 18.0, 1, 27),
            (2000, 18.0, 2, 1),
            # Multiple renewals before replacement (2016 asset, life 5, age 10 -> renewed in years 1, 6, 11 -> age 3 in year 14).
            (2016, 5.0, 14, 3),
            # Asset installed after plan year 0 (2028) replaced in year 4 (2030): age 2.
            (2028, 18.0, 4, 2),
        ],
    )
    def test_house_inventory_asset_age_at_replacement(
        self,
        installation_year: int,
        life_in_years: float,
        replacement_year: int,
        expected_age_in_years: int,
    ) -> None:
        """House inventory assets age to the replacement year and reset after any renewal strictly before it.

        Fails if replacement-year ageing ignores elapsed years, skips renewals in between, or wrongly renews in the
        replacement year itself.
        """
        age = replaced_asset_age_in_years(
            self._asset(installation_year),
            ageing_reference_year=2026,
            service_life_years=life_in_years,
            replacement_year=replacement_year,
        )
        assert age == expected_age_in_years

    @pytest.mark.parametrize(
        "stated_age_in_years, life_in_years, expected_age_in_years",
        [
            (0, 10.0, 0),
            (5, 10.0, 5),
            (10, 10.0, 10),
            (11, 10.0, 1),
            (13, 10.0, 3),
            (20, 10.0, 10),
            (22, 10.0, 2),
        ],
    )
    def test_planned_part_age_resets_after_in_between_renewals(
        self,
        stated_age_in_years: int,
        life_in_years: float,
        expected_age_in_years: int,
    ) -> None:
        """A part bought by an earlier stage keeps its elapsed age until a renewal strictly before replacement resets it.

        Fails if `stated_age_in_years` is double-shifted by `replacement_year` or fails to reset after renewals.
        """
        age = replaced_asset_age_in_years(
            self._asset(2027, stated_age_in_years=stated_age_in_years),
            ageing_reference_year=2026,
            service_life_years=life_in_years,
            replacement_year=15,
        )
        assert age == expected_age_in_years

    def test_negative_replacement_year_is_refused(self) -> None:
        """A negative replacement year is rejected with ValueError instead of ageing backwards.

        Fails if negative replacement years are silently accepted.
        """
        with pytest.raises(ValueError, match="replacement_year must be >= 0"):
            replaced_asset_age_in_years(
                self._asset(2014),
                ageing_reference_year=2026,
                service_life_years=18.0,
                replacement_year=-1,
            )

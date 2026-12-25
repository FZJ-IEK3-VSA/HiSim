"""Tests for the parts the house has that an economics-only measure may renew (``economics_only_costs.py``).

The register entry of such a part takes its class and size from the inventory, the comparison without renovation pays its
like-for-like renewal, and the measure that replaces it pays the new part instead. The tests take measures off the
``not_implemented_yet.yaml`` list where the committed one still names them.
"""

import copy
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import ClassVar, Any, Dict, List, Mapping, Sequence, Tuple

import pytest

import hisim
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EvaluationInputs
from hisim.economics.input_labels import InputLabels, InputNames, SubjectNaming
from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged import Stage, StagedEvaluator, StagedResult
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.apply import apply
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import EconomicContextBuilder, EconomicContextResult
from hisim.renovisor.economics_only_costs import EconomicsOnlyCosts
from hisim.renovisor.request import Request
from hisim.renovisor.translate import Translator
from hisim.renovisor.whitelist import Whitelist

from tests.economics.synthetic_stages import SyntheticPlan, brownfield_perspective, state_inputs
from tests.renovisor.test_economics_only_costs import House, RowsFor, acting_on, built, request_with

pytestmark = pytest.mark.base


class TestTheReplacedPart:
    """The register entry of the part a measure replaces is the house's part, not a copy of the new one."""

    COOLING_2500_W: ClassVar = [{"outdoor_temperature_in_celsius": 35, "efficiency": 3.0, "capacity_in_watt": 2500}]
    COOLING_7000_W: ClassVar = [{"outdoor_temperature_in_celsius": 35, "efficiency": 3.0, "capacity_in_watt": 7000}]
    WIND_AND_HYDRO = RowsFor(ComponentType.WINDTURBINE, ComponentType.SMALL_HYDRO_TURBINE)

    def test_the_old_air_conditioner_keeps_its_own_power(self) -> None:
        """A 2.5 kW unit replaced by one of 7 kW was registered with 7 kW, so its renewal cost nearly three times too much."""
        _facts, assets, _result = built(
            request_with(
                {"id": "air_conditioners", "options": {"type_of_system": "split", "cooling_rating_points": self.COOLING_7000_W}},
                stage_zero={"air_conditioners": {"type_of_system": "split", "cooling_rating_points": self.COOLING_2500_W}},
            ),
            RowsFor(ComponentType.AIR_CONDITIONER_SPLIT),
        )

        assert [(asset.subject, asset.size, asset.size_unit) for asset in assets] == [("air_conditioners", 2.5, Units.KILOWATT)]

    def test_an_old_air_conditioner_of_unstated_type_and_power_is_like_the_new_one_and_the_report_says_so(self) -> None:
        """The inventory states only its year: 7 kW and split are assumptions, each an approximated line at its own option."""
        _facts, assets, result = built(
            request_with(
                {"id": "air_conditioners", "options": {"type_of_system": "split", "cooling_rating_points": self.COOLING_7000_W}},
                stage_zero={"air_conditioners": {"installation_year": 2015}},
            ),
            RowsFor(ComponentType.AIR_CONDITIONER_SPLIT),
        )
        inventory = "home_inventory.already_performed_measures.air_conditioners"
        lines = {path: (value, note) for path, value, note in result.approximations if path.startswith(inventory)}

        assert [(asset.size, asset.installation_year) for asset in assets] == [(7.0, 2015)]
        assert lines[f"{inventory}.cooling_rating_points"][0] == 7.0
        assert lines[f"{inventory}.type_of_system"][0] == "AIR_CONDITIONER_SPLIT"
        assert all("like the part that replaces it" in note for _value, note in lines.values())

    def test_a_stated_shading_area_is_the_old_shading_s_area(self) -> None:
        """8 m2 of old blinds stay 8 m2 when 12.5 m2 of new ones replace them."""
        _facts, assets, _result = built(
            request_with(
                {"id": "window_shading", "options": {"type_of_system": "inside_manual", "area_in_m2": 12.5}},
                stage_zero={"window_shading": {"type_of_system": "inside_manual", "area_in_m2": 8.0}},
            ),
            RowsFor(ComponentType.SHADING_INSIDE_MANUAL),
        )

        assert [(asset.size, asset.size_unit) for asset in assets] == [(8.0, Units.SQUARE_METER)]

    def test_a_wind_turbine_in_the_house_is_no_old_hydro_plant(self) -> None:
        """A 3 kW wind turbine was registered as a hydro plant the planned 5 kW one replaces; the hydro plant is new."""
        _facts, assets, result = built(
            request_with(
                {"id": "other_electricity_generation", "options": {"rated_power_hydro_in_watt": 5000}},
                stage_zero={"other_electricity_generation": {"rated_power_wind_in_watt": 3000}},
            ),
            self.WIND_AND_HYDRO,
        )
        kept = [asset for asset in assets if asset.subject == "existing_other_electricity_generation.wind"]

        assert result.replaces_subjects["other_electricity_generation.hydro"] == []
        assert [asset.asset_class for asset in assets if asset.subject == "other_electricity_generation.hydro"] == []
        assert [(asset.asset_class, asset.size, asset.size_unit) for asset in kept] == [(ComponentType.WINDTURBINE, 3.0, Units.KILOWATT)]

    def test_a_new_wind_turbine_replaces_the_house_s_smaller_one(self) -> None:
        """5 kW of wind for 3 kW: the register holds the 3 kW turbine, bound to the part that replaces it."""
        _facts, assets, result = built(
            request_with(
                {"id": "other_electricity_generation", "options": {"rated_power_wind_in_watt": 5000}},
                stage_zero={"other_electricity_generation": {"rated_power_wind_in_watt": 3000}},
            ),
            self.WIND_AND_HYDRO,
        )

        assert [(asset.subject, asset.size) for asset in assets] == [("other_electricity_generation.wind", 3.0)]
        assert result.replaces_subjects["other_electricity_generation.wind"] == ["existing_other_electricity_generation.wind"]


class TestTheKeptPart:
    """A part the house has and no measure renews is a subject with a register entry of its own."""

    def test_the_house_s_slate_roof_is_a_subject_without_any_measure(self) -> None:
        """An empty package paid nothing for the roof for ever; it now has a slate roof of 1990 that wears out."""
        request = request_with(stage_zero={"roof_covering": {"type_of_system": "slate", "installation_year": 1990}})
        facts, assets, result = built(request, RowsFor(ComponentType.ROOF_COVERING_SLATE), ["roof_covering"])
        kept = [asset for asset in assets if asset.subject == "existing_roof_covering"]

        assert facts["existing_roof_covering"].asset_class is ComponentType.ROOF_COVERING_SLATE
        assert not facts["existing_roof_covering"].price_is_unknown and facts["existing_roof_covering"].own_register_entry
        assert [(asset.asset_class, asset.installation_year, asset.replaced_by_asset_classes) for asset in kept] == [
            (ComponentType.ROOF_COVERING_SLATE, 1990, [])
        ]
        assert result.subjects["existing_roof_covering"] is None

    def test_a_renewed_part_is_not_kept_as_well(self) -> None:
        """With a new roof covering in the package the old one is no subject: it would be paid for beside the new one."""
        facts, _assets, result = built(request_with({"id": "roof_covering", "options": {"type_of_system": "slate"}}))

        assert "roof_covering" in facts and "existing_roof_covering" not in facts
        assert result.replaces_subjects["roof_covering"] == ["existing_roof_covering"]

    def test_only_the_parts_the_house_has_are_kept(self) -> None:
        """Every house has a facade finish, a roof covering, a consumer unit, lamps and appliances; the mockup states no other part."""
        facts, _assets, _result = built(request_with(), also_implemented=list(EconomicsOnlyCosts.COSTS))

        assert set(facts) == {
            "existing_facade_surface", "existing_roof_covering", "existing_consumer_unit", "existing_low_energy_lighting", "existing_white_appliances",
        }

    def test_windows_and_doors_may_be_renewed_at_a_plan_s_price_and_insulation_may_not(self) -> None:
        """A facade without insulation has none to renew, so the price of a new layer is no price of its renewal."""
        kept = EconomicsOnlyPlan.context(EconomicsOnlyPlan.request({}), Whitelist.load()).context.extra_cost_facts
        flags = {part.subject: part.facts.renewal_priced_by_successor for part in kept if part.subject.startswith("envelope_")}

        assert flags == {"envelope_facade": False, "envelope_roof": False, "envelope_floor": False, "envelope_window": True, "envelope_door": True}

    def test_a_kept_part_without_a_row_is_unpriced_and_names_the_row(self) -> None:
        """Its renewal costs an unknown amount, which the note must say instead of a silent zero."""
        facts, _assets, result = built(request_with(), RowsFor(), ["consumer_unit"])

        assert facts["existing_consumer_unit"].price_is_unknown and facts["existing_consumer_unit"].renewal_priced_by_successor
        assert "existing_consumer_unit" in result.unpriced_subjects
        assert "no row for CONSUMER_UNIT in IE" in result.subject_notes["existing_consumer_unit"]

    def test_the_type_the_inventory_leaves_out_is_an_approximated_line(self) -> None:
        """The mockup's ``roof_covering: {}`` is taken to be concrete tiles, stated at the inventory's own path."""
        _facts, _assets, result = built(request_with(), also_implemented=["roof_covering"])
        lines = {path: value for path, value, _note in result.approximations}

        assert lines["home_inventory.already_performed_measures.roof_covering.type_of_system"] == "ROOF_COVERING_CONCRETE_TILES"

    def test_an_unstated_shading_area_of_the_house_is_every_window_and_the_report_says_so(self) -> None:
        """Blinds without an area cover the 35.29 m2 of windows the Building simulates."""
        facts, _assets, result = built(request_with(stage_zero={"window_shading": {"type_of_system": "inside_manual"}}), also_implemented=["window_shading"])
        lines = {path: value for path, value, _note in result.approximations}

        assert facts["existing_window_shading"].size == pytest.approx(35.29, abs=0.01)
        assert lines["home_inventory.already_performed_measures.window_shading.area_in_m2"] == pytest.approx(35.29, abs=0.01)

    def test_the_house_s_appliances_are_renewed_at_their_irish_price(self) -> None:
        """With the committed list, the comparison pays for appliances that wear out, although the inventory says nothing of them."""
        result = EconomicsOnlyPlan.context(EconomicsOnlyPlan.request({}), Whitelist.load())
        facts = {item.subject: item.facts for item in result.context.extra_cost_facts}["existing_white_appliances"]
        register = result.context.existing_assets
        assert register is not None

        assert (facts.asset_class, facts.size, facts.price_is_unknown) == (ComponentType.WHITE_APPLIANCES, 1.0, False)
        assert [asset.asset_class for asset in register.assets if asset.subject == "existing_white_appliances"] == [ComponentType.WHITE_APPLIANCES]

    def test_a_listed_measure_keeps_no_part(self) -> None:
        """While the list names every measure, the comparison pays what it paid before: no subject, no entry, no line."""
        request = request_with(stage_zero={"roof_covering": {"type_of_system": "slate", "installation_year": 1990}})
        whitelist = acting_on()
        result = EconomicContextResult(context=EconomicsOnlyPlan.context(request, whitelist).context)
        costs = EconomicsOnlyCosts(request, apply(request, request.measures, whitelist), House.envelope(), House.FLOOR_AREA_IN_M2, whitelist=whitelist)

        assert costs.build(result) == ([], [])
        assert (result.subjects, result.approximations) == ({}, [])
        assert not EconomicsOnlyCosts.stated_leaves(request.document, whitelist)

    def test_the_inventory_options_read_are_reported_used(self) -> None:
        """An unlisted roof covering has its type and its year read; without the two lines the translation is refused."""
        document = request_with(stage_zero={"roof_covering": {"type_of_system": "slate", "installation_year": 1990}}).document
        leaves = EconomicsOnlyCosts.stated_leaves(document, acting_on("roof_covering"))

        assert [(path, value) for path, value, _note in leaves] == [
            ("home_inventory.already_performed_measures.roof_covering.type_of_system", "slate"),
            ("home_inventory.already_performed_measures.roof_covering.installation_year", 1990),
        ]

    def test_a_reader_sees_a_kept_part_by_the_name_of_its_asset_class(self) -> None:
        """An input of a subject no table can name fails the result document; the dot in the wind turbine's name must not cut it."""
        request = request_with(stage_zero={"roof_covering": {"type_of_system": "slate"}, "other_electricity_generation": {"rated_power_wind_in_watt": 3000}})
        facts, _assets, _result = built(request, also_implemented=["roof_covering", "other_electricity_generation"])
        naming = SubjectNaming(asset_classes={subject: item.asset_class for subject, item in facts.items()}, measure_ids={})
        names = InputNames.load()

        assert naming.name(names, "existing_roof_covering") == "slate roof covering"
        subject = InputLabels.subject_of("existing_other_electricity_generation.wind.size", naming.subjects())
        assert subject is not None and naming.name(names, subject) == "wind turbine"


class TestTheTranslation:
    """The whole translation of a request whose measures are implemented, and the lines its report carries."""

    FOUNDATION: ClassVar[Dict[str, Any]] = {
        "material": "xps_rigid_board", "thickness_in_mm": 80, "declared_thermal_conductivity_in_w_per_m_k": 0.035, "installation_year": 1995,
    }

    @staticmethod
    def report(request: Request, whitelist: Whitelist) -> Dict[str, Any]:
        """Return the mapping report of the request's translation under a list."""
        base_files = Path(hisim.__file__).resolve().parents[1] / "energy_systems"
        return Translator(base_files, whitelist).translate(request, apply(request, request.measures, whitelist)).report.to_json()

    @pytest.mark.parametrize("planned", [False, True])
    def test_only_the_year_of_an_existing_foundation_insulation_is_used(self, planned: bool) -> None:
        """The costs renew it by its year whether a new one replaces it or not; its layer is neither simulated nor priced by, and only its CO2 reads it."""
        package = [{"id": "external_foundation_insulation"}] if planned else []
        report = self.report(request_with(*package, stage_zero={"external_foundation_insulation": self.FOUNDATION}), Whitelist.load())
        inventory = "home_inventory.already_performed_measures.external_foundation_insulation"
        statuses = {line["path"]: line["status"] for line in report["fields"] if line["path"].startswith(inventory)}

        assert statuses == {
            f"{inventory}.installation_year": "used", f"{inventory}.material": "not_implemented_yet",
            f"{inventory}.thickness_in_mm": "not_implemented_yet", f"{inventory}.declared_thermal_conductivity_in_w_per_m_k": "not_implemented_yet",
        }

    def test_the_layer_of_a_planned_foundation_insulation_stays_listed_and_says_what_reads_it(self) -> None:
        """Neither the simulation nor the price reads material and thickness; the notes of the two, and only theirs, name the embodied CO2."""
        report = self.report(request_with({"id": "external_foundation_insulation", "options": self.FOUNDATION}), Whitelist.load())
        [measure] = [row for row in report["measures"] if row["id"] == "external_foundation_insulation"]

        assert measure["status"] == "approximated"
        assert {option["name"]: option["status"] for option in measure["options"]} == dict.fromkeys(self.FOUNDATION, "not_implemented_yet")
        assert {option["name"] for option in measure["options"] if "Only the embodied CO2 reads it" in option["note"]} == {"material", "thickness_in_mm"}

    def test_the_mapping_report_names_the_kept_roof_and_the_inventory_options_it_was_read_from(self) -> None:
        """A builder that asked another list than the translation did would keep no roof, or refuse the unread options."""
        request = request_with(stage_zero={"roof_covering": {"type_of_system": "slate", "installation_year": 1990}})
        report = self.report(request, acting_on("roof_covering"))
        inventory = "home_inventory.already_performed_measures.roof_covering"
        statuses = {line["path"]: (line["status"], line["value"]) for line in report["fields"]}

        assert statuses[f"{inventory}.type_of_system"] == ("used", "slate")
        assert statuses[f"{inventory}.installation_year"] == ("used", 1990)
        assert "existing_roof_covering" in report["subjects"] and report["subjects"]["existing_roof_covering"] is None


class TestOneClassForTwoParts:
    """Parts of one asset class are told apart by name."""

    BOTH = (
        {"id": "external_foundation_insulation"},
        {"id": "basement_external_insulation", "options": {"material": "xps_rigid_board", "thickness_in_mm": 100}},
    )

    def test_the_old_foundation_insulation_is_replaced_by_the_new_one_only(self) -> None:
        """Both new parts are GROUND_EXTERNAL_INSULATION, and the engine refused two register entries for one of them."""
        request = request_with(*self.BOTH, stage_zero={"external_foundation_insulation": {}})
        result = EconomicsOnlyPlan.context(request, acting_on("external_foundation_insulation"))
        investment = EconomicsOnlyPlan.evaluate(CostDatabase(), (0, result)).charged_subjects_by_stage[0]

        assert {"external_foundation_insulation", "basement_external_insulation"} <= set(investment)
        assert result.replaces_subjects["external_foundation_insulation"] == ["existing_external_foundation_insulation"]
        assert result.replaces_subjects["basement_external_insulation"] == ["envelope_floor"]

    def test_an_energy_management_system_is_bought_beside_the_battery_s_controller(self) -> None:
        """The controller of the house's battery has the same class, so the planned system counted as installed."""
        request = request_with({"id": "temperature_control_system", "options": {"type_of_system": "energy_management_system"}})
        result = EconomicsOnlyPlan.context(request, acting_on("temperature_control_system"))
        register = result.context.existing_assets
        assert register is not None
        controller = replace(register.assets[0], asset_class=ComponentType.ENERGY_MANAGEMENT_SYSTEM, replaced_by_asset_classes=[])
        register.assets.append(controller)

        assert EconomicsOnlyPlan.evaluate(CostDatabase(), (0, result)).charged_subjects_by_stage[0]["temperature_control_system"] == 1.0


class EconomicsOnlyPlan:
    """Translates requests into contexts and prices them as the stages of one plan."""

    ROOF_AREA_IN_M2 = 100.0
    BUILDING: ClassVar[Dict[str, Any]] = {**House.BUILDING, "roof_area_in_m2": ROOF_AREA_IN_M2}
    #: The invented price rows: slate at 100 EUR/m2, clay tiles at 80 EUR/m2, both with a life of 60 years.
    ROWS_IN_EURO_PER_M2: ClassVar = {"ROOF_COVERING_SLATE": 100.0, "ROOF_COVERING_CLAY_TILES": 80.0}
    LIFE_IN_YEARS = 60
    HORIZON_IN_YEARS = 30
    PURCHASES = (CostCategory.INVESTMENT, CostCategory.REPLACEMENT)

    @classmethod
    def request(cls, stage_zero: Mapping[str, Any], *measures: Mapping[str, Any]) -> Request:
        """Return the mockup's house with *stage_zero* added to its inventory and only *measures* in its package."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["home_inventory"]["already_performed_measures"].update(stage_zero)
        document["package"]["measures"] = copy.deepcopy(list(measures))
        return Request.parse(document)

    @classmethod
    def database(cls, directory: Path) -> CostDatabase:
        """Return the shipped database with the invented roof rows in place of Ireland's own."""
        target = directory / "cost_database"
        shutil.copytree(CostDatabase.DEFAULT_PATH, target)
        path = target / "devices_IE.json"
        devices = json.loads(path.read_text(encoding="utf-8"))
        template = next(row for row in devices["entries"] if row["component_type"] == "AIR_SEALING")
        devices["entries"] = [row for row in devices["entries"] if row["component_type"] not in cls.ROWS_IN_EURO_PER_M2]
        for component_type, price in cls.ROWS_IN_EURO_PER_M2.items():
            row = copy.deepcopy(template)
            row.update(component_type=component_type, service_life_in_years=cls.LIFE_IN_YEARS, maintenance_rate_per_year=0.0)
            row["specific_investment"] = {"value": price, "per_unit": "m2"}
            for name in ("specific_investment", "maintenance_rate_per_year"):
                row["provenance"][name].pop("band_basis", None)
            devices["entries"].append(row)
        path.write_text(json.dumps(devices), encoding="utf-8")
        return CostDatabase(str(target))

    @classmethod
    def context(cls, request: Request, whitelist: Whitelist) -> EconomicContextResult:
        """Return the economic context the translator writes for one stage's request."""
        applied = apply(request, request.measures, whitelist)
        return EconomicContextBuilder(
            request, applied, dict(cls.BUILDING), heating_reference_temperature_in_celsius=House.DESIGN_TEMPERATURE_IN_CELSIUS, whitelist=whitelist
        ).build()

    @classmethod
    def evaluate(cls, database: CostDatabase, *stages: Tuple[int, EconomicContextResult]) -> StagedResult:
        """Price the contexts as stages starting in the given years, without interest, escalation or subsidies."""
        plan: List[Stage] = []
        for from_year, result in stages:
            inputs: EvaluationInputs = replace(
                state_inputs([], SyntheticPlan.BASELINE_ELECTRICITY_IN_KWH),
                cost_facts=list(result.context.extra_cost_facts), existing_assets=result.context.existing_assets,
            )
            plan.append(Stage(inputs=inputs, from_year=from_year, label=f"year {from_year}"))
        parameters = EconomicParameters(
            country="IE", price_basis_year=2026, observation_period_in_years=cls.HORIZON_IN_YEARS, interest_rate=0.0,
            investment_price_escalation_rate=0.0, co2_price_scenario="none", apply_subsidies=False,
        )
        return StagedEvaluator(database).evaluate(plan, parameters, brownfield_perspective())

    @classmethod
    def purchases(cls, timeline_entries: Sequence[Any]) -> Dict[str, List[Tuple[int, float]]]:
        """Return subject -> ``(year, euro)`` of every purchase and renewal that costs something."""
        found: Dict[str, List[Tuple[int, float]]] = {}
        for entry in timeline_entries:
            if entry.category in cls.PURCHASES and entry.amount_in_euro.best_estimate:
                found.setdefault(entry.subject, []).append((entry.year, round(entry.amount_in_euro.best_estimate, 2)))
        return {subject: sorted(rows) for subject, rows in found.items()}


class TestThePlanAndTheComparison:
    """The comparison renews the old roof when it wears out; the plan buys the new roof and never renews the old one."""

    INVENTORY: ClassVar = {"roof_covering": {"type_of_system": "slate", "installation_year": 1990}}
    NEW_ROOF: ClassVar = {"id": "roof_covering", "options": {"type_of_system": "clay_tiles"}}

    @pytest.fixture(name="database")
    def fixture_database(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CostDatabase:
        """The database with the roof rows, which the translator reads too: it decides which parts have a price."""
        database = EconomicsOnlyPlan.database(tmp_path)
        monkeypatch.setattr(UnknownAge, "_database", database)
        return database

    def roof_plan(self, database: CostDatabase, *planned: Sequence[Mapping[str, Any]]) -> StagedResult:
        """Price a plan that does nothing in year 0 and carries out one of the given packages in year 4, the next in year 8."""
        whitelist = acting_on("roof_covering")
        requests = [EconomicsOnlyPlan.request(self.INVENTORY, *package) for package in ((), *planned)]
        years = [0, 4, 8]
        return EconomicsOnlyPlan.evaluate(
            database, *((year, EconomicsOnlyPlan.context(request, whitelist)) for year, request in zip(years, requests, strict=False))
        )

    def test_the_comparison_renews_the_old_roof_and_the_plan_buys_the_new_one(self, database: CostDatabase) -> None:
        """Slate of 1990 lasts to 2050, year 24: 10,000 EUR there without renovation, 8,000 EUR in year 4 with the plan.

        Before, the comparison paid nothing for its roof in any year. The plan must not pay the slate's renewal too.
        """
        result = self.roof_plan(database, (self.NEW_ROOF,))
        reference = EconomicsOnlyPlan.purchases(result.reference.timeline.entries)
        plan = EconomicsOnlyPlan.purchases(result.plan.timeline.entries)

        assert reference["existing_roof_covering"] == [(24, 10000.0)] and "roof_covering" not in reference
        assert plan["roof_covering"] == [(4, 8000.0)] and "existing_roof_covering" not in plan

    def test_a_plan_that_leaves_the_roof_alone_costs_what_the_comparison_does(self, database: CostDatabase) -> None:
        """A second stage without the measure keeps the slate's age: renewed in year 24 in both, no difference."""
        result = self.roof_plan(database, ())

        assert EconomicsOnlyPlan.purchases(result.plan.timeline.entries)["existing_roof_covering"] == [(24, 10000.0)]
        assert result.comparison.npv_delta_in_euro.best_estimate == pytest.approx(0.0)

    def test_a_later_stage_that_keeps_the_new_roof_buys_nothing(self, database: CostDatabase) -> None:
        """The inventory still names the slate in year 8, but the plan replaced it in year 4."""
        result = self.roof_plan(database, (self.NEW_ROOF,), (self.NEW_ROOF,))

        assert EconomicsOnlyPlan.purchases(result.plan.timeline.entries)["roof_covering"] == [(4, 8000.0)]
        assert result.per_stage[2].sunk_cost_written_off_in_euro.best_estimate == 0.0

    def test_the_old_roof_s_remaining_value_is_written_off_once(self, database: CostDatabase) -> None:
        """In year 0 the slate has used 36 of 60 years, the age the engine writes a replaced asset off at: 24/60 of 10,000 EUR."""
        result = self.roof_plan(database, (self.NEW_ROOF,))

        assert result.per_stage[1].sunk_cost_written_off_in_euro.best_estimate == pytest.approx(4000.0)

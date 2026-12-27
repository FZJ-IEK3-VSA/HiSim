"""The installation, planning, embodied CO2, removal and replaced-asset values a subject is priced from are ledger records.

Before these records existed, the engine read a device row's installation and planning cost, its embodied CO2, the
removal cost of the asset a subject replaces and that asset's price and service life without a trace in
`cost_provenance.json`: the entries built from them cited nothing that named them. The tests check the record of each
such value and that the entries, or for embodied CO2 the CO2 accounting, cite it.
"""

from dataclasses import replace

import pytest

from hisim.contracts.provenance import ParameterOrigin
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.context_resolution import ContextResolutionConstants, RegisterCostField, _replaced_asset_price_and_life, resolve_removal_cost
from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.facts import ExistingAsset
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.result_records import LifecycleCo2Result
from hisim.economics.results import LifecycleCostResult
from hisim.economics.serialization import asset_from_json, asset_to_json, result_from_json
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.timeline import CostCategory
from hisim.loadtypes import ComponentType, Units
from tests.test_economics_report_goldens import PARAMETERS, make_inputs

pytestmark = pytest.mark.base

BROWNFIELD = Perspective(id="brownfield", installation_context=InstallationContext.BROWNFIELD, subsidy_mode=SubsidyMode.none())


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


@pytest.fixture(name="result", scope="module")
def fixture_result(database: CostDatabase) -> LifecycleCostResult:
    """The report fixture (DE, 2026): a heat pump replacing a gas heater of 2007 and windows replacing windows of 1993."""
    return EconomicEvaluator(database, PARAMETERS).evaluate(make_inputs(), BROWNFIELD)


def _cited(result: LifecycleCostResult, subject: str, category: CostCategory) -> set:
    """The parameter paths every entry of one subject and category cites."""
    assert result.ledger is not None
    entries = [entry for entry in result.timeline.entries if entry.subject == subject and entry.category is category]
    assert entries, f"no {category.value} entry of {subject}"
    return {result.ledger.get(record_id).parameter for entry in entries for record_id in entry.provenance_ids}


def _gas_heater(
    installation_year: int = 2007, override=None, asset_class: ComponentType = ComponentType.GAS_HEATER, removal=None
) -> ExistingAsset:
    """A registered 18 kW gas heater replaced by a heat pump, optionally priced and its removal costed by the register."""
    return ExistingAsset(
        asset_class=asset_class,
        size=18.0,
        size_unit=Units.KILOWATT,
        installation_year=installation_year,
        replaced_by_asset_classes=[ComponentType.HEAT_PUMP],
        replacement_cost_override_in_euro=override,
        removal_cost_in_euro=removal,
    )


class TestInstallationAndPlanning:
    """The fixed installation and planning cost of a device row are recorded and cited like its price."""

    def test_a_database_priced_subject_cites_its_installation_and_planning_cost(self, result):
        """The windows read both blocks from `devices_DE.WINDOWS_TRIPLE_GLAZED@2026`; before, neither had a record."""
        cited = _cited(result, "Envelope.Windows", CostCategory.INVESTMENT)
        assert "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.fixed_installation_cost_in_euro" in cited
        assert "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.planning_cost_in_euro" in cited

    def test_the_stated_zero_is_recorded_as_a_value(self, result):
        """A stated 0 EUR is a value of the row, rated like any other (D8), not an absent one."""
        assert result.ledger is not None
        record = next(r for r in result.ledger.records if r.parameter.endswith("WINDOWS_TRIPLE_GLAZED@2026.planning_cost_in_euro"))
        assert record.value == UncertainValue.exact(0.0)
        assert record.unit == "EUR"
        assert record.origin is ParameterOrigin.DATABASE_ENTRY
        assert record.evidence_class is not None and record.author is not None

    def test_an_installation_override_replaces_the_row_record(self, database):
        """An override's own record stands for the installation; the row's value is not read and not recorded."""
        inputs = make_inputs()
        windows = inputs.cost_facts[1]
        inputs.cost_facts[1] = replace(
            windows,
            facts=replace(windows.facts, installation_cost_override_in_euro=UncertainValue.exact(800.0), override_source="installer quote"),
        )
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, BROWNFIELD)
        cited = _cited(result, "Envelope.Windows", CostCategory.INVESTMENT)
        assert "Envelope.Windows.installation_cost_override_in_euro" in cited
        assert not any(path.endswith(".fixed_installation_cost_in_euro") for path in cited)


class TestEmbodiedCo2:
    """The embodied CO2 a subject books is a record of the row's `embodied_co2`, cited by the CO2 accounting."""

    def test_the_row_value_is_recorded_under_its_file_key_with_its_unit(self, result):
        """Named `embodied_co2` as the row names it, in kg per unit of the row's size."""
        co2 = result.lifecycle_co2_result
        assert result.ledger is not None
        record_id, *other_ids = co2.embodied_provenance_ids_by_subject["Envelope.Windows"]
        record = result.ledger.get(record_id)
        # The mass counts every installation inside the horizon, so what dates them is cited beside the size.
        assert [result.ledger.get(other_id).parameter for other_id in other_ids] == [
            "Envelope.Windows.size",
            "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.service_life_in_years", "parameters.observation_period_in_years",
        ]
        assert record.parameter == "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.embodied_co2"
        assert record.unit == "kg/m2"
        assert record.value == pytest.approx(co2.embodied_basis_by_subject["Envelope.Windows"].factor_in_kg_per_unit)

    def test_the_money_entries_do_not_cite_it(self, result):
        """Embodied CO2 enters no euro amount, so an entry citing it would list a wrong input."""
        assert not any(path.endswith(".embodied_co2") for path in _cited(result, "Envelope.Windows", CostCategory.INVESTMENT))

    def test_an_overridden_price_leaves_the_mass_to_the_row(self, result):
        """The heat pump's price and life are overrides, its embodied CO2 is not: the row's record is cited."""
        assert result.ledger is not None
        record_id = result.lifecycle_co2_result.embodied_provenance_ids_by_subject["HeatPump"][0]
        assert result.ledger.get(record_id).parameter == "devices_DE.HEAT_PUMP@2026.embodied_co2"

    def test_a_stated_embodied_override_cites_its_record(self, database):
        """An `embodied_co2_override_in_kg`, the mass RenoVisor sets for an unpriced measure, is cited as an override."""
        inputs = make_inputs()
        windows = inputs.cost_facts[1]
        inputs.cost_facts[1] = replace(windows, facts=replace(windows.facts, embodied_co2_override_in_kg=0.0, override_source="unpriced"))
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, BROWNFIELD)
        assert result.ledger is not None
        record_id = result.lifecycle_co2_result.embodied_provenance_ids_by_subject["Envelope.Windows"][0]
        record = result.ledger.get(record_id)
        assert record.parameter == "Envelope.Windows.embodied_co2_override_in_kg"
        assert record.origin is ParameterOrigin.CONFIG_OVERRIDE

    def test_the_ids_survive_the_json_round_trip(self, result):
        """`lifecycle_costs.json` carries the ids, so an archived result still names the record."""
        raw = result.to_json()
        assert raw["lifecycle_co2"]["embodied_provenance_ids_by_subject"] == result.lifecycle_co2_result.embodied_provenance_ids_by_subject
        restored = result_from_json(raw, result.timeline, result.ledger)
        assert restored.lifecycle_co2_result.embodied_provenance_ids_by_subject == result.lifecycle_co2_result.embodied_provenance_ids_by_subject

    def test_a_file_written_before_the_ids_loads_without_them(self, result):
        """An archived `lifecycle_costs.json` has no such key and loads with an empty map."""
        raw = result.to_json()
        del raw["lifecycle_co2"]["embodied_provenance_ids_by_subject"]
        assert result_from_json(raw, result.timeline, None).lifecycle_co2_result.embodied_provenance_ids_by_subject == {}

    def test_an_empty_accounting_writes_an_empty_map(self):
        """The key is always written, so a reader need not tell a missing key from no subject."""
        assert LifecycleCo2Result().to_json()["embodied_provenance_ids_by_subject"] == {}

    def test_staged_evaluation_preserves_embodied_provenance_ids(self, database):
        """`StagedEvaluator._splice_co2` merges `embodied_provenance_ids_by_subject` onto the plan's CO2 result."""
        stages = [Stage(inputs=make_inputs(), from_year=0, label="stage 0")]
        staged = StagedEvaluator(database).evaluate(stages, PARAMETERS, BROWNFIELD)
        co2 = staged.plan.lifecycle_co2_result
        assert staged.ledger is not None
        assert "Envelope.Windows" in co2.embodied_provenance_ids_by_subject
        assert "HeatPump" in co2.embodied_provenance_ids_by_subject
        assert "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.embodied_co2" in {
            staged.ledger.get(record_id).parameter for record_id in co2.embodied_provenance_ids_by_subject["Envelope.Windows"]
        }


class TestRemovalCost:
    """The removal cost of a replaced asset is read from that asset's row and recorded."""

    def test_the_row_value_is_recorded(self, database):
        """The gas heater's row states 0 EUR; the record names that row, not the heat pump's."""
        ledger = ProvenanceLedger()
        removal, ids = resolve_removal_cost(_gas_heater(), database, "DE", 2026, ledger)
        assert removal == UncertainValue.exact(0.0)
        (record_id,) = ids
        record = ledger.get(record_id)
        assert record.parameter == "devices_DE.GAS_HEATER@2026.removal_cost_in_euro"
        assert record.unit == "EUR"
        assert record.evidence_class is not None

    def test_a_class_without_a_row_and_no_stated_removal_fails(self, database):
        """A removal cost of 0 would be invented (D6); the message names class, country and year and the two remedies."""
        with pytest.raises(CostDataError) as raised:
            resolve_removal_cost(_gas_heater(asset_class=ComponentType.WINDTURBINE), database, "DE", 2026, ProvenanceLedger())
        message = str(raised.value)
        assert "WINDTURBINE" in message and "in DE" in message and "2026" in message
        assert "Add a device row" in message and "removal_cost_in_euro on the register entry" in message

    def test_a_row_valid_only_later_fails_too(self, database):
        """The German envelope rows start in 2026, so at 2024 the window has no row to read the removal cost from."""
        asset = _gas_heater(asset_class=ComponentType.WINDOWS_TRIPLE_GLAZED)
        with pytest.raises(CostDataError, match="valid at price basis year 2024"):
            resolve_removal_cost(asset, database, "DE", 2024, ProvenanceLedger())

    def test_a_stated_removal_wins_and_is_recorded_as_the_registers(self, database):
        """The register's 300 EUR replaces the row's 0 EUR and cites the register."""
        ledger = ProvenanceLedger()
        removal, (record_id,) = resolve_removal_cost(_gas_heater(removal=300.0), database, "DE", 2026, ledger)
        assert removal == UncertainValue.exact(300.0)
        assert ledger.get(record_id) == RegisterCostField.REMOVAL_COST.record(_gas_heater(removal=300.0), UncertainValue.exact(300.0))
        assert len(ledger) == 1  # the row was not read

    def test_a_stated_zero_without_a_row_is_accepted(self, database):
        """A stated 0 is a value (D8): the asset without a row is removed for 0 EUR, citing the register."""
        ledger = ProvenanceLedger()
        removal, (record_id,) = resolve_removal_cost(
            _gas_heater(asset_class=ComponentType.WINDTURBINE, removal=0.0), database, "DE", 2026, ledger
        )
        assert removal == UncertainValue.exact(0.0)
        assert ledger.get(record_id).parameter == "existing_assets.WINDTURBINE.removal_cost_in_euro"

    def test_a_stated_removal_without_a_row_and_without_a_price_still_fails_at_the_sunk_cost(self, database):
        """The removal cost alone does not price the old asset: its sunk cost needs the like-for-like price."""
        inputs = make_inputs()
        assert inputs.existing_assets is not None
        inputs.existing_assets.assets[0] = _gas_heater(asset_class=ComponentType.WINDTURBINE, removal=0.0)
        with pytest.raises(CostDataError, match="replacement_cost_override_in_euro"):
            EconomicEvaluator(database, PARAMETERS).evaluate(inputs, BROWNFIELD)

    def test_a_stated_removal_cost_is_booked_and_cites_only_its_record(self, database):
        """With 500 EUR stated for the gas heater, the REMOVAL entry carries it and names the gas heater's row."""
        overlaid = database.with_overlays({"devices_DE.GAS_HEATER.removal_cost_in_euro": 500.0}, "removal")
        result = EconomicEvaluator(overlaid, PARAMETERS).evaluate(make_inputs(), BROWNFIELD)
        (removal,) = [entry for entry in result.timeline.entries if entry.category is CostCategory.REMOVAL]
        assert removal.amount_in_euro.best_estimate == pytest.approx(500.0)
        assert result.ledger is not None
        assert [result.ledger.get(record_id).parameter for record_id in removal.provenance_ids] == [
            "devices_DE.GAS_HEATER@2026.removal_cost_in_euro"
        ]
        assert "devices_DE.GAS_HEATER@2026.removal_cost_in_euro" not in _cited(result, "HeatPump", CostCategory.INVESTMENT)

    def test_a_zero_removal_cost_is_cited_on_investment_when_no_removal_entry_is_emitted(self, result):
        """Spec D8: when removal_cost_in_euro is 0 EUR (no REMOVAL entry), INVESTMENT cites the replaced asset's removal record."""
        assert not [entry for entry in result.timeline.entries if entry.category is CostCategory.REMOVAL]
        cited = _cited(result, "HeatPump", CostCategory.INVESTMENT)
        assert "devices_DE.GAS_HEATER@2026.removal_cost_in_euro" in cited

    @pytest.mark.parametrize("bad_removal", [-1.0, UncertainValue(0.0, -10.0, 50.0)])
    def test_negative_removal_cost_on_existing_asset_is_rejected(self, bad_removal):
        """A negative removal cost would skip REMOVAL while subtracting from modernization cost."""
        with pytest.raises(ValueError, match="removal_cost_in_euro must be >= 0"):
            _gas_heater(removal=bad_removal)


class TestRegisterCostField:
    """An amount the register states is recorded as the register's statement."""

    @pytest.mark.parametrize("field", list(RegisterCostField))
    def test_the_record_names_the_asset_and_field_and_cites_the_register(self, field):
        """One record per stated amount, keyed by the asset's class and the field, in euro."""
        record = field.record(_gas_heater(), UncertainValue.exact(120.0))
        assert record.parameter == f"existing_assets.GAS_HEATER.{field.value}"
        assert record.origin is ParameterOrigin.CONFIG_OVERRIDE
        assert (record.source_ids, record.source_text) == ((), f"existing-asset register ({field.value})")
        assert record.value == UncertainValue.exact(120.0) and record.unit == "EUR"

    def test_the_field_names_are_fields_of_the_register_entry(self):
        """The record is keyed by the field the register entry carries, so a rename cannot leave it stale."""
        assert {field.value for field in RegisterCostField} <= set(ExistingAsset.__dataclass_fields__)

    def test_a_stated_removal_survives_the_json_round_trip(self):
        """`economic_inputs.json` carries the stated removal cost; a file written before it loads without one."""
        raw = asset_to_json(_gas_heater(removal=UncertainValue(250.0, 200.0, 400.0)))
        assert asset_from_json(raw).removal_cost_in_euro == UncertainValue(250.0, 200.0, 400.0)
        del raw["removal_cost_in_euro"]
        assert asset_from_json(raw).removal_cost_in_euro is None


class TestReplacedAssetPriceAndLife:
    """The like-for-like price and the service life of a replaced asset are recorded where they are read."""

    def test_a_row_supplies_price_and_life(self, database):
        """Without a register price both come from the row and both are recorded, with the register's size the price is for."""
        ledger = ProvenanceLedger()
        price, life, ids = _replaced_asset_price_and_life(_gas_heater(), database, PARAMETERS, 2026, ledger)
        entry = database.get_device_entry(ComponentType.GAS_HEATER, 2026, "DE")
        assert price == entry.investment_for_size(18.0)
        assert life == entry.service_life_in_years
        assert [ledger.get(record_id).parameter for record_id in ids] == [
            "devices_DE.GAS_HEATER@2026.specific_investment",
            "devices_DE.GAS_HEATER@2026.service_life_in_years",
            "existing_assets.GAS_HEATER.size",
            "devices_DE.GAS_HEATER@2026.scaling_exponent",
        ]

    def test_a_register_price_is_a_configuration_and_the_life_still_the_rows(self, database):
        """The register's price replaces the row's price, which is then neither read nor recorded."""
        ledger = ProvenanceLedger()
        price, _life, ids = _replaced_asset_price_and_life(_gas_heater(override=UncertainValue.exact(4000.0)), database, PARAMETERS, 2026, ledger)
        assert price == UncertainValue.exact(4000.0)
        register, life_record = (ledger.get(record_id) for record_id in ids)
        assert register.parameter == "existing_assets.GAS_HEATER.replacement_cost_override_in_euro"
        assert register.origin is ParameterOrigin.CONFIG_OVERRIDE
        assert register.source_text == RegisterCostField.REPLACEMENT_PRICE.source_text
        assert register.unit == "EUR"
        assert life_record.parameter == "devices_DE.GAS_HEATER@2026.service_life_in_years"

    def test_without_a_row_the_fallback_life_cites_its_engine_default(self, database):
        """The 20 years an override-priced asset without a row is written down over cite the engine's default table."""
        ledger = ProvenanceLedger()
        asset = _gas_heater(override=UncertainValue.exact(9000.0), asset_class=ComponentType.WINDTURBINE)
        _price, life, ids = _replaced_asset_price_and_life(asset, database, PARAMETERS, 2026, ledger)
        assert life == ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS
        assert ledger.get(ids[1]) == EngineDefaults.record_for(PARAMETERS, EngineParameter.FALLBACK_SERVICE_LIFE)

    def test_without_a_row_and_without_a_price_it_fails(self, database):
        """Both the sunk cost and the anyway threshold would be invented."""
        with pytest.raises(CostDataError, match="replacement_cost_override_in_euro"):
            _replaced_asset_price_and_life(_gas_heater(asset_class=ComponentType.WINDTURBINE), database, PARAMETERS, 2026, ProvenanceLedger())

    def test_without_a_ledger_nothing_is_recorded(self, database):
        """The arithmetic-only callers pass no ledger and get the same values without ids."""
        price, life, ids = _replaced_asset_price_and_life(_gas_heater(), database, EconomicParameters(country="DE"), 2026, None)
        assert not ids
        assert price.best_estimate > 0 and life > 0

    def test_the_anyway_credit_cites_the_old_assets_price_and_life(self, result):
        """The gas heater of 2007 has 1 of 20 years left, so the heat pump earns a like-for-like credit."""
        cited = _cited(result, "HeatPump", CostCategory.ANYWAY_COST_CREDIT)
        assert "devices_DE.GAS_HEATER@2026.specific_investment" in cited
        assert "devices_DE.GAS_HEATER@2026.service_life_in_years" in cited


class TestResidualValue:
    """A residual value cites the price and the service life it writes down, and the rate it is escalated with."""

    def test_the_residual_cites_investment_life_and_rate(self, result):
        """The windows are written down from their row's price over their row's life."""
        cited = _cited(result, "Envelope.Windows", CostCategory.RESIDUAL_VALUE)
        assert "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.specific_investment" in cited
        assert "devices_DE.WINDOWS_TRIPLE_GLAZED@2026.service_life_in_years" in cited
        # DE states no rate for windows, so the chain falls back to the investment rate (step 3a).
        assert "parameters.investment_price_escalation_rate" in cited

    def test_an_overridden_life_is_cited_as_its_override(self, result):
        """The heat pump's 18 years are an override; the residual names that record."""
        cited = _cited(result, "HeatPump", CostCategory.RESIDUAL_VALUE)
        assert "HeatPump.lifetime_override_in_years" in cited
        assert "HeatPump.investment_cost_override_in_euro" in cited

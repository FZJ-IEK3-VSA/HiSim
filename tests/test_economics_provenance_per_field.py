"""Every field of a cost data row carries its own provenance block, and the ledger records the block with the value.

A provenance block states the evidence class, the author, the band basis, the sources and optionally the derivation
of one field of a device, energy price, escalation or allocation row, under the row's `provenance` key. The fields
that need a block are derived from the row's dataclass. These tests cover the derivation of that field list, the
parsing of the blocks and its refusals, the loaders' refusal of a row without a block or with a row-level statement,
and the record of a database value in the provenance ledger: its unit and evidence, written to `cost_provenance.json`
and read back, also from a ledger archived before records carried them.
"""

import dataclasses
import json
import os
import shutil
from typing import Any, ClassVar, Dict, Mapping

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass
from hisim.contracts.provenance import Derivation, ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import DE2024Ruleset
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.catalog_entries import DeviceEntry, EnergyPriceEntry, EscalationDefaults, ProvenancedEntry
from hisim.economics.database import CostDatabase
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.sources import EvidenceStatement, FieldEvidence
from hisim.economics.subsidies import SubsidyCatalog
from hisim.loadtypes import ComponentType

pytestmark = pytest.mark.base


def _block(**overrides: Any) -> Dict[str, Any]:
    """A complete provenance block of an exact value, with the given keys replaced or added."""
    block: Dict[str, Any] = {"evidence_class": "judgement", "author": "human", "source_ids": ["src_a"]}
    block.update(overrides)
    return block


def _clone(tmp_path) -> str:
    """A writable copy of the shipped cost database."""
    clone = tmp_path / "cost_database"
    shutil.copytree(CostDatabase.DEFAULT_PATH, clone)
    return str(clone)


def _rewrite_first_row(directory: str, file_name: str, change) -> None:
    """Let `change` edit the first row of a data file of `directory` in place."""
    path = os.path.join(directory, file_name)
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
    change(data["entries"][0] if "entries" in data else data)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file)


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database, loaded once."""
    return CostDatabase()


class TestFieldList:
    """The fields that need a block are derived from the row's dataclass."""

    def test_the_device_fields(self):
        """A device field missing here would enter calculations without a block; a row field here would need one in vain."""
        assert DeviceEntry.provenance_keys() == (
            "specific_investment",
            "scaling_exponent",
            "fixed_installation_cost_in_euro",
            "planning_cost_in_euro",
            "removal_cost_in_euro",
            "maintenance_rate_per_year",
            "fixed_operation_cost_in_euro_per_year",
            "service_life_in_years",
            "embodied_co2",
            "vat_rate",
            "energy_related_cost_share",
            "anyway_threshold_years_override",
        )

    def test_the_price_and_escalation_fields(self):
        """The unit qualifiers and the row keys carry no block; the escalation tables use the file's names."""
        assert EnergyPriceEntry.provenance_keys() == (
            "working_price_in_euro_per_kwh",
            "standing_charge_in_euro_per_year",
            "grid_exit_fee_in_euro",
            "emission_factor_in_kg_per_kwh",
            "co2_price_exposure",
            "tax_and_levy_share",
            "feed_in_kind",
        )
        assert EscalationDefaults.provenance_keys() == ("carriers", "asset_classes")

    def test_only_a_feed_in_row_needs_a_block_for_its_kind(self):
        """A gas row cannot state a feed-in kind, so a block for it would rate a value that does not exist."""
        assert "feed_in_kind" in EnergyPriceEntry.provenance_keys_for(EnergyCarrier.ELECTRICITY_FEED_IN)
        assert "feed_in_kind" not in EnergyPriceEntry.provenance_keys_for(EnergyCarrier.NATURAL_GAS)

    def test_a_new_dataclass_field_needs_a_block(self):
        """The list follows the dataclass, so a field added to a row type is not forgotten by the loader."""

        @dataclasses.dataclass
        class Row(ProvenancedEntry):
            """A row type with one row field and two value fields, one stored under another key."""

            ROW_FIELDS = frozenset({"name"})
            FILE_KEY_OF_FIELD: ClassVar = {"price_unit": "price"}

            name: str
            price: float
            price_unit: str
            provenance: Mapping[str, EvidenceStatement]

        assert Row.provenance_fields() == ("price", "price_unit")
        assert Row.provenance_keys() == ("price",)

    def test_a_row_type_that_is_not_a_dataclass_is_refused(self):
        """Without dataclass fields there is nothing to derive the list from."""
        with pytest.raises(TypeError, match="dataclass"):
            ProvenancedEntry.provenance_fields()

    @pytest.mark.parametrize("entry_type", [DeviceEntry, EnergyPriceEntry, EscalationDefaults])
    def test_every_provenance_field_declares_its_unit(self, entry_type):
        """A field without a unit would be recorded in the ledger without one, which the input list needs."""
        assert set(entry_type.FIELD_UNITS) == set(entry_type.provenance_fields())


class TestEntryProvenance:
    """What a loaded row answers about the provenance of its fields."""

    def test_the_unit_of_a_price_is_per_size_unit(self, database):
        """A heat pump price is per kW, a meter per device; the ledger must not lose that."""
        heat_pump = database.get_device_entry(ComponentType.HEAT_PUMP, 2026, "DE")
        assert heat_pump.unit_of("specific_investment") == "EUR/kW"
        assert heat_pump.unit_of("embodied_co2_value") == "kg/kW"
        assert heat_pump.unit_of("service_life_in_years") == "a"
        assert heat_pump.unit_of("per_unit") is None
        per_device = dataclasses.replace(heat_pump, per_unit=None, embodied_co2_per_unit=None)
        assert per_device.unit_of("specific_investment") == "EUR"
        assert per_device.unit_of("embodied_co2_value") == "kg"

    def test_a_field_without_a_unit_is_refused(self, database):
        """A typo in a recorded field name fails instead of writing a record without a unit."""
        with pytest.raises(CostDataError, match="declares no unit for 'service_life'"):
            database.get_device_entry(ComponentType.HEAT_PUMP, 2026, "DE").unit_of("service_life")

    def test_a_field_maps_to_its_files_block(self, database):
        """`embodied_co2_value` is covered by the file's `embodied_co2` block, with the sources stated there."""
        radiator = database.get_device_entry(ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR, 2024, "DE")
        assert radiator.statement_for("embodied_co2_value").source_ids == ("src_gergely_2025_hvac_embodied_carbon",)
        assert radiator.statement_for("service_life_in_years").source_ids == ("src_capex_23", "src_capex_36", "src_ibu_epd_kermi_steel_radiator_2023")

    def test_a_field_without_a_block_is_refused(self, database):
        """A gas row has no feed-in kind; asking for its provenance is a programming error that must not pass."""
        gas = database.get_energy_price(EnergyCarrier.NATURAL_GAS, 2024, "DE")
        with pytest.raises(CostDataError, match="no provenance block for 'feed_in_kind'"):
            gas.statement_for("feed_in_kind")

    def test_cited_source_ids_is_the_ordered_union(self, database):
        """The union keeps the order of first citation, so a row's sources list reads as before the split."""
        radiator = database.get_device_entry(ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR, 2024, "DE")
        assert radiator.cited_source_ids(["embodied_co2_value", "specific_investment"]) == (
            "src_gergely_2025_hvac_embodied_carbon",
            "src_capex_lt_radiator_hausjournal_2022",
            "src_capex_lt_radiator_homeandsmart_2026",
        )
        assert radiator.cited_source_ids()[:2] == ("src_capex_lt_radiator_hausjournal_2022", "src_capex_lt_radiator_homeandsmart_2026")
        assert len(set(radiator.cited_source_ids())) == len(radiator.cited_source_ids())


class TestFieldEvidence:
    """The provenance blocks of one row and their refusals."""

    def test_every_named_field_gets_its_statement(self):
        """Each field's block is parsed into its own statement, in the order of the field list."""
        evidence = FieldEvidence.from_row({"provenance": {"b": _block(author="ai"), "a": _block()}}, ["a", "b"], "row")
        assert list(evidence.fields) == ["a", "b"]
        assert evidence.statement_for("b").authorship.author == EvidenceAuthor.AI
        assert [location for location, _ in evidence.located_statements("row")] == ["row.provenance.a", "row.provenance.b"]

    def test_a_missing_block_is_refused(self):
        """No fallback: a field without its block fails, whatever the other blocks say."""
        with pytest.raises(CostDataError, match=r"provenance has no block for \['b'\]"):
            FieldEvidence.from_row({"provenance": {"a": _block()}}, ["a", "b"], "row")

    def test_a_block_for_an_unknown_field_is_refused(self):
        """A misspelt key would otherwise state the evidence of a field nobody reads."""
        with pytest.raises(CostDataError, match=r"provenance names \['service_life'\], which are not fields of this row"):
            FieldEvidence.from_row({"provenance": {"a": _block(), "service_life": _block()}}, ["a"], "row")

    @pytest.mark.parametrize("key", ["source_ids", "evidence_class", "author", "band_basis", "field_sources"])
    def test_a_row_level_statement_is_refused(self, key: str):
        """A half-migrated row keeps a second, row-wide answer; it must fail rather than be ignored."""
        with pytest.raises(CostDataError, match=f"'{key}'.* stand at row level"):
            FieldEvidence.from_row({key: ["src_a"], "provenance": {"a": _block()}}, ["a"], "row")

    @pytest.mark.parametrize("provenance", [None, ["a"]])
    def test_a_row_without_a_provenance_object_is_refused(self, provenance: Any):
        """A row without blocks has no evidence at all."""
        with pytest.raises(CostDataError, match="has no provenance object"):
            FieldEvidence.from_row({} if provenance is None else {"provenance": provenance}, ["a"], "row")

    def test_a_block_that_is_not_an_object_is_refused(self):
        """The id-list form of the retired `field_sources` states no class or author."""
        with pytest.raises(CostDataError, match="row.provenance.a must be an object"):
            FieldEvidence.block_statement(["src_a"], 1.0, "row.provenance.a")

    def test_an_unknown_key_in_a_block_is_refused(self):
        """A misspelt `band_basis` must not pass unread."""
        with pytest.raises(CostDataError, match=r"unknown keys \['band_bassis'\]"):
            FieldEvidence.block_statement(_block(band_bassis="judgement"), 1.0, "row.provenance.a")

    def test_a_band_needs_its_band_basis(self):
        """A band whose basis nobody states fails; with the basis it passes."""
        band = {"min": 1.0, "best_estimate": 2.0, "max": 3.0}
        with pytest.raises(CostDataError, match="the field is a band"):
            FieldEvidence.block_statement(_block(), band, "row.provenance.a")
        assert FieldEvidence.block_statement(_block(band_basis="source_range"), band, "row.provenance.a").band_basis == BandBasis.SOURCE_RANGE

    @pytest.mark.parametrize("value", [2.0, {"min": 2, "best_estimate": 2, "max": 2}, None])
    def test_a_band_basis_without_a_band_is_refused(self, value: Any):
        """An exact value, also an absent one left to the default, has no spread to rest on anything."""
        with pytest.raises(CostDataError, match="band_basis is stated, but the field holds no band"):
            FieldEvidence.block_statement(_block(band_basis="judgement"), value, "row.provenance.a")

    def test_a_derivation_is_carried_unread(self):
        """Until derivations are checked, the object passes through to the ledger as it stands in the file."""
        derivation = {"expression": "price_2015 * index_2026 / index_2015", "operands": {"price_2015": {"source": "src_a#x"}}}
        statement = FieldEvidence.block_statement(_block(evidence_class="derived", derivation=derivation), 1.0, "row.provenance.a")
        assert statement.derivation is not None and statement.derivation.to_json() == derivation

    def test_a_derivation_that_is_not_an_object_is_refused(self):
        """A bare expression string names no operands and no sources."""
        with pytest.raises(CostDataError, match="derivation must be an object"):
            EvidenceStatement.from_json(_block(derivation="a * b"), "row.provenance.a")


class TestLoadersRefuseRowsWithoutBlocks:
    """The loaders of the per-field files refuse a row whose blocks are incomplete or whose statement is still the row's."""

    def test_a_device_row_without_a_block(self, tmp_path):
        """A device field without a block fails the database load."""
        directory = _clone(tmp_path)
        _rewrite_first_row(directory, "devices_DE.json", lambda row: row["provenance"].pop("removal_cost_in_euro"))
        with pytest.raises(CostDataError, match=r"devices_DE.json:HEAT_PUMP@2024: provenance has no block for \['removal_cost_in_euro'\]"):
            CostDatabase(directory)

    def test_a_device_row_with_a_row_level_statement(self, tmp_path):
        """A row in the layout of the previous version is refused with no fallback to its row-level sources."""

        def restore_row_level(row: Dict[str, Any]) -> None:
            row.pop("provenance")
            row.update(source_ids=["src_capex_22"], evidence_class="judgement", author="human")

        directory = _clone(tmp_path)
        _rewrite_first_row(directory, "devices_DE.json", restore_row_level)
        with pytest.raises(CostDataError, match="stand at row level"):
            CostDatabase(directory)

    def test_a_block_for_a_misspelt_field(self, tmp_path):
        """A block keyed by a misspelt field name fails the load instead of being read by nobody."""
        directory = _clone(tmp_path)
        _rewrite_first_row(directory, "devices_DE.json", lambda row: row["provenance"].update(embodied_co2_value=_block(source_ids=["src_capex_22"])))
        with pytest.raises(CostDataError, match=r"provenance names \['embodied_co2_value'\]"):
            CostDatabase(directory)

    def test_a_feed_in_kind_block_on_a_purchase_price(self, tmp_path):
        """Only a feed-in row may rate a feed-in kind."""
        directory = _clone(tmp_path)
        _rewrite_first_row(directory, "energy_prices_AT.json", lambda row: row["provenance"].update(feed_in_kind=_block(source_ids=["src_expert_engine_defaults"])))
        with pytest.raises(CostDataError, match=r"provenance names \['feed_in_kind'\]"):
            CostDatabase(directory)

    def test_an_escalation_file_without_the_block_of_its_empty_table(self, tmp_path):
        """The empty asset-class table is a stated value (no class rate applies) and needs its block too."""
        directory = _clone(tmp_path)
        _rewrite_first_row(directory, "escalation_defaults_AT.json", lambda raw: raw["provenance"].pop("asset_classes"))
        with pytest.raises(CostDataError, match=r"escalation_defaults_AT.json: provenance has no block for \['asset_classes'\]"):
            CostDatabase(directory)

    def test_an_allocation_file_without_a_block(self, tmp_path):
        """Each allocation rule states its evidence."""
        directory = _clone(tmp_path)
        _rewrite_first_row(directory, "allocation_DE_2024.json", lambda raw: raw["provenance"].pop("co2_cost_split_tiers"))
        with pytest.raises(CostDataError, match=r"provenance has no block for \['co2_cost_split_tiers'\]"):
            DE2024Ruleset.load(directory)

    def test_no_shipped_per_field_row_states_sources_at_row_level(self):
        """After the split, a device, price, escalation or allocation row cites sources only in its blocks."""
        checked = 0
        for name in sorted(os.listdir(CostDatabase.DEFAULT_PATH)):
            if name.startswith(("devices_", "energy_prices_", "escalation_defaults_", "allocation_")):
                with open(os.path.join(CostDatabase.DEFAULT_PATH, name), encoding="utf-8") as file:
                    data = json.load(file)
                for row in data.get("entries", [data]):
                    assert not FieldEvidence.ROW_LEVEL_KEYS & set(row), f"{name}: row-level statement left"
                    assert row["provenance"]
                    checked += 1
        assert checked > 0


class TestEmbodiedCo2Unit:
    """The embodied CO2 of a device row is per the unit its price is per."""

    @pytest.mark.parametrize("unit", ["kW", "m2", None])
    def test_equal_units_pass(self, unit):
        """A heat pump per kW, an insulation per m2 and a meter per device each state their carbon per the same unit."""
        DeviceEntry.check_embodied_co2_per_unit(unit, unit, "row")

    @pytest.mark.parametrize(("price_unit", "carbon_unit"), [("m2", "kW"), ("kW", None), (None, "kW"), ("kW", "kilowatt")])
    def test_differing_units_are_refused(self, price_unit, carbon_unit):
        """A carbon per another unit than the price would be multiplied by the wrong size without a word."""
        with pytest.raises(CostDataError, match="embodied_co2.per_unit .* differs from specific_investment.per_unit"):
            DeviceEntry.check_embodied_co2_per_unit(price_unit, carbon_unit, "row")

    def test_the_loader_refuses_a_row_with_differing_units(self, tmp_path):
        """The check runs on every device row of a loaded file."""
        directory = _clone(tmp_path)
        _rewrite_first_row(directory, "devices_DE.json", lambda row: row["embodied_co2"].update(per_unit="m2"))
        with pytest.raises(CostDataError, match=r"devices_DE.json:HEAT_PUMP@2024: embodied_co2.per_unit 'm2' differs"):
            CostDatabase(directory)


class TestLedgerRecords:
    """A database value's record carries its unit and the provenance block of its field."""

    def test_a_device_record_carries_unit_and_evidence(self, database):
        """The input list of a published value needs unit, class, author and band basis of each input."""
        ledger = ProvenanceLedger()
        resolved = database.resolve_device_entry(ComponentType.HEAT_PUMP, 2026, "DE", ledger, ["specific_investment", "service_life_in_years"])
        price = ledger.get(resolved.provenance_id("specific_investment"))
        assert (price.unit, price.evidence_class, price.author, price.band_basis) == ("EUR/kW", EvidenceClass.JUDGEMENT, EvidenceAuthor.AI, BandBasis.JUDGEMENT)
        life = ledger.get(resolved.provenance_id("service_life_in_years"))
        assert (life.unit, life.band_basis, life.derivation) == ("a", None, None)

    def test_a_record_cites_its_fields_own_sources(self, database):
        """A field stated apart from the rest of its row keeps its own sources in the ledger."""
        entry = database.get_device_entry(ComponentType.HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR, 2024, "DE")
        record = CostDatabase.database_record(entry, "maintenance_rate_per_year", entry.maintenance_rate_per_year, None)
        assert record.source_ids == ("src_capex_23",)
        assert (record.unit, record.origin, record.parameter) == ("1/a", ParameterOrigin.DATABASE_ENTRY, f"{entry.entry_key}.maintenance_rate_per_year")

    def test_a_price_record_carries_unit_and_evidence(self, database):
        """The feed-in kind is categorical and has no unit; the working price is always per kWh in the ledger."""
        ledger = ProvenanceLedger()
        resolved = database.resolve_energy_price(EnergyCarrier.ELECTRICITY_FEED_IN, 2026, "IE", ledger, ["working_price_in_euro_per_kwh", "feed_in_kind"])
        rate = ledger.get(resolved.provenance_id("working_price_in_euro_per_kwh"))
        kind = ledger.get(resolved.provenance_id("feed_in_kind"))
        assert rate.unit == "EUR/kWh" and rate.evidence_class == EvidenceClass.JUDGEMENT
        assert kind.unit is None and kind.value == "MARKET_LINKED" and kind.author is not None

    def test_a_subsidy_record_carries_the_schemes_evidence(self):
        """A catalog scheme is a database entry too, recording unit for monetary amounts and reading evidence.source_ids."""
        catalog = SubsidyCatalog.load("DE")
        ledger = ProvenanceLedger()
        scheme = catalog.schemes[0]
        record = ledger.get(catalog.provenance_for_scheme(scheme, ledger, 0.3, unit="1"))
        assert record.origin == ParameterOrigin.DATABASE_ENTRY
        assert (record.evidence_class, record.author) == (EvidenceClass.JUDGEMENT, EvidenceAuthor.HUMAN)
        money_record = ledger.get(catalog.provenance_for_scheme(scheme, ledger, UncertainValue.exact(1000.0)))
        assert money_record.origin == ParameterOrigin.DATABASE_ENTRY
        assert money_record.unit == "EUR"
        assert (money_record.evidence_class, money_record.author) == (EvidenceClass.JUDGEMENT, EvidenceAuthor.HUMAN)
        kind_record = ledger.get(catalog.provenance_for_scheme(scheme, ledger, "TAX_CREDIT_SCHEDULE"))
        assert kind_record.unit is None
        desynced_scheme = dataclasses.replace(scheme, source_ids=())
        desynced_record = ledger.get(catalog.provenance_for_scheme(desynced_scheme, ledger, UncertainValue.exact(500.0)))
        assert scheme.evidence is not None
        assert desynced_record.source_ids == scheme.evidence.source_ids

    @pytest.mark.parametrize("missing", ["evidence_class", "author"])
    def test_a_database_record_without_evidence_is_refused(self, missing: str):
        """A data-file value cannot enter a calculation unrated."""
        record = ParameterProvenance(
            parameter="devices_DE.HEAT_PUMP@2024.specific_investment",
            value=1600.0,
            origin=ParameterOrigin.DATABASE_ENTRY,
            source_ids=("src_a",),
            evidence_class=None if missing == "evidence_class" else EvidenceClass.JUDGEMENT,
            author=None if missing == "author" else EvidenceAuthor.HUMAN,
        )
        with pytest.raises(ValueError, match="states no evidence class or no author"):
            ProvenanceLedger().record(record)

    def test_only_a_database_entry_and_an_engine_default_require_evidence(self):
        """Only database entries and engine defaults require evidence metadata; overrides and request values do not."""
        assert [origin for origin in ParameterOrigin if origin.requires_evidence] == [ParameterOrigin.DATABASE_ENTRY, ParameterOrigin.ENGINE_DEFAULT]


class TestLedgerFile:
    """`cost_provenance.json` writes the new keys and reads a ledger archived without them."""

    RECORD = ParameterProvenance(
        parameter="devices_DE.DOOR@2026.specific_investment",
        value=UncertainValue(minimum=1334.0, best_estimate=2668.0, maximum=4002.0),
        origin=ParameterOrigin.DATABASE_ENTRY,
        data_file="devices_DE.json#devices_DE.DOOR@2026",
        source_ids=("src_a",),
        unit="EUR/m2",
        evidence_class=EvidenceClass.DERIVED,
        author=EvidenceAuthor.HUMAN,
        band_basis=BandBasis.JUDGEMENT,
        derivation=Derivation.from_mapping({"expression": "a * b", "operands": {"a": {"source": "src_a#x"}}}),
    )

    def test_the_record_writes_sixteen_keys(self):
        """A key missing from the file would be lost to every reader of an archived result."""
        written = self.RECORD.to_json()
        assert list(written) == [
            "parameter", "value", "origin", "data_file", "source_ids", "detail", "unit", "evidence_class", "author", "band_basis", "derivation", "source_text",
            "request_pointer", "request_stage", "price_scope", "checked",
        ]
        assert (written["unit"], written["evidence_class"], written["author"], written["band_basis"]) == ("EUR/m2", "derived", "human", "judgement")
        assert written["derivation"] == {"expression": "a * b", "operands": {"a": {"source": "src_a#x"}}}

    def test_the_record_round_trips(self):
        """Reading back what was written gives an equal record, so stored ids keep pointing at equal records."""
        assert ParameterProvenance.from_json(json.loads(json.dumps(self.RECORD.to_json()))) == self.RECORD

    def test_an_unknown_class_in_a_stored_record_is_refused(self):
        """A misspelt class in a hand-edited file fails instead of loading as unrated."""
        with pytest.raises(ValueError, match="'measured'"):
            ParameterProvenance.from_json({**self.RECORD.to_json(), "evidence_class": "measured"})

    def test_a_ledger_archived_before_the_new_keys_reads_them_as_none(self):
        """Results stored before records carried unit and evidence still load and keep their ids and values."""
        path = os.path.join(os.path.dirname(__file__), "economics", "cost_provenance_before_evidence_keys.json")
        with open(path, encoding="utf-8") as file:
            stored = json.load(file)
        ledger = ProvenanceLedger.from_json(stored["BROWNFIELD_GROSS"])
        assert len(ledger) == 4
        price = ledger.get(0)
        assert price.parameter == "devices_DE.HEAT_PUMP@2026.specific_investment"
        assert price.value == UncertainValue(minimum=1100.0, best_estimate=1500.0, maximum=2100.0)
        assert price.source_ids == ("src_ai_estimates",)
        for record in ledger.records:
            assert (record.unit, record.evidence_class, record.author, record.band_basis, record.derivation) == (None, None, None, None, None)
        assert ledger.get(3).origin == ParameterOrigin.SIMULATION_OUTPUT

    def test_derivation_text_is_canonical(self):
        """Two files that order a derivation's keys differently give equal records, so interning does not split them."""
        assert Derivation.from_mapping({"b": 1, "a": 2}) == Derivation.from_mapping({"a": 2, "b": 1})
        assert Derivation.from_mapping({"b": 1, "a": 2}).to_json() == {"a": 2, "b": 1}

"""A ledger record carries what a device price covers and the person's check of a value an AI set; a source its author.

Step 4 of the cost provenance spec publishes every input of a cost value with its `price_scope` (what a device price of
the cost database covers) and, for a value an AI set and a person checked, the signed `checked` block, and every source
with the `author` who entered it into its registry. The data files state all three; until now the loader checked them
and the ledger dropped them. These tests hold that the ledger records them, refuses them where they do not belong and
writes them into `cost_provenance.json`.
"""

import dataclasses
from datetime import date

import pytest

from hisim.economics.database import CostDatabase
from hisim.contracts.evidence_vocabulary import EvidenceAuthor, HumanCheck, PriceScope
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.sources import Authorship
from hisim.loadtypes import ComponentType

pytestmark = pytest.mark.base


class Checks:
    """The check the tests sign."""

    CHECK = HumanCheck(checked_by="A. Person", checked_on=date(2027, 1, 15), what_was_checked="the price against the cited table")


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


def _heat_pump_record(database: CostDatabase, field_name: str) -> ParameterProvenance:
    """The record of one field of Ireland's heat pump row."""
    entry = database.get_device_entry(ComponentType.HEAT_PUMP, 2026, "IE")
    return CostDatabase.database_record(entry, field_name, getattr(entry, field_name), None)


class TestThePriceScope:
    """A device's specific investment states what it covers; nothing else does."""

    def test_the_specific_investment_carries_the_rows_scope(self, database):
        """The heat pump's price is recorded with the scope its row states."""
        entry = database.get_device_entry(ComponentType.HEAT_PUMP, 2026, "IE")
        assert entry.price_scope is not None
        assert _heat_pump_record(database, "specific_investment").price_scope is entry.price_scope

    def test_another_field_of_the_row_carries_none(self, database):
        """The service life is no price: no scope."""
        assert _heat_pump_record(database, "service_life_in_years").price_scope is None

    def test_every_shipped_device_row_states_a_scope(self, database):
        """The loader keeps the scope of every row it reads."""
        assert all(entry.price_scope in set(PriceScope) for entries in database.devices.values() for entry in entries)

    def test_the_ledger_refuses_a_scope_beside_another_origin(self):
        """A stated value is no device price of the database."""
        record = ParameterProvenance(
            parameter="HeatPump.investment_cost_override_in_euro", value=9000.0, origin=ParameterOrigin.CONFIG_OVERRIDE, unit="EUR",
            source_text="installer offer", price_scope=PriceScope.INSTALLED,
        )
        with pytest.raises(ValueError, match="price scope"):
            ProvenanceLedger().record(record)


class TestTheCheck:
    """A value an AI set and a person checked carries the check; no other value does."""

    def test_a_checked_database_value_carries_the_check_into_the_ledger(self, database):
        """The row's block rated ai_checked_by_human with a check gives a record the ledger accepts, check included."""
        entry = database.get_device_entry(ComponentType.HEAT_PUMP, 2026, "IE")
        statement = dataclasses.replace(
            entry.statement_for("specific_investment"), authorship=Authorship(EvidenceAuthor.AI_CHECKED_BY_HUMAN, Checks.CHECK)
        )
        checked_entry = dataclasses.replace(entry, provenance={**entry.provenance, "specific_investment": statement})
        record = CostDatabase.database_record(checked_entry, "specific_investment", entry.specific_investment, None)
        assert (record.author, record.checked) == (EvidenceAuthor.AI_CHECKED_BY_HUMAN, Checks.CHECK)
        ledger = ProvenanceLedger()
        assert ledger.get(ledger.record(record)).checked == Checks.CHECK

    def test_the_ledger_refuses_the_author_without_its_check(self, database):
        """ai_checked_by_human without the check names no person, so the record is refused."""
        record = dataclasses.replace(_heat_pump_record(database, "specific_investment"), author=EvidenceAuthor.AI_CHECKED_BY_HUMAN)
        with pytest.raises(ValueError, match="ai_checked_by_human"):
            ProvenanceLedger().record(record)

    def test_the_ledger_refuses_a_check_beside_another_author(self, database):
        """A check beside the author ai claims a check the author does not state."""
        record = dataclasses.replace(_heat_pump_record(database, "specific_investment"), checked=Checks.CHECK)
        with pytest.raises(ValueError, match="ai_checked_by_human"):
            ProvenanceLedger().record(record)


class TestTheFile:
    """`cost_provenance.json` writes both and reads them back."""

    def test_scope_and_check_are_written_last_and_read_back(self, database):
        """The last two keys; the record comes back equal."""
        record = dataclasses.replace(
            _heat_pump_record(database, "specific_investment"), author=EvidenceAuthor.AI_CHECKED_BY_HUMAN, checked=Checks.CHECK
        )
        written = record.to_json()
        assert list(written)[-2:] == ["price_scope", "checked"]
        assert written["checked"] == {"by": "A. Person", "on": "2027-01-15", "what": "the price against the cited table"}
        assert record.price_scope is not None and written["price_scope"] == record.price_scope.value
        assert ParameterProvenance.from_json(written) == record

    def test_an_archived_record_without_the_keys_reads_as_none(self, database):
        """A ledger written before they were recorded loads with neither."""
        written = _heat_pump_record(database, "specific_investment").to_json()
        del written["price_scope"], written["checked"]
        loaded = ParameterProvenance.from_json(written)
        assert (loaded.price_scope, loaded.checked) == (None, None)


class TestTheSourceAuthor:
    """A resolved source states who entered it into its registry."""

    def test_every_shipped_source_resolves_with_its_author(self, database):
        """The registry entry's author reaches the resolved source."""
        registry = database.sources
        resolved = {source_id: entry.to_resolved() for source_id, entry in registry.entries.items()}
        assert resolved
        for source_id, source in resolved.items():
            assert source.author is registry.entries[source_id].authorship.author, source_id

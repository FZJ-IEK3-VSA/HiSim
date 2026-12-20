"""The evidence statements of the cost and subsidy data files: vocabularies, parsing, loader rules, shipped data.

Every row of a data file that cites `source_ids` also states its evidence class and author, a band states what it
rests on, a device row states what its price covers, and every registry entry states its author. These tests call
the parsing functions directly, then check that each loader refuses a row that breaks a rule, and that every shipped
file carries the statements and loads.
"""

import json
import os
import shutil
from datetime import date
from typing import Any, Dict, List

import pytest

from hisim.economics.actors import DE2024Ruleset
from hisim.economics.catalog_entries import CostDataError
from hisim.economics.database import CostDatabase
from hisim.economics.sources import (
    Authorship,
    BandBasis,
    EvidenceAuthor,
    EvidenceClass,
    EvidenceStatement,
    HumanCheck,
    PriceScope,
    RowEvidence,
    SourceEntry,
    SourceRegistry,
)
from hisim.economics.subsidies import SubsidyCatalog
from hisim.economics.tariffs import TariffContract, load_tariff_contract

pytestmark = pytest.mark.base


def _statement(**overrides: Any) -> Dict[str, Any]:
    """A complete row-level statement, with the given keys replaced or added."""
    raw: Dict[str, Any] = {"source_ids": ["src_a"], "evidence_class": "judgement", "author": "human"}
    raw.update(overrides)
    return raw


def _check_block() -> Dict[str, str]:
    """A complete `checked` block."""
    return {"by": "A. Person", "on": "2027-01-15", "what": "the price against the cited table"}


def _source(source_id: str, kind: str) -> SourceEntry:
    """A registry entry of the given kind, entered by a person."""
    return SourceEntry(
        source_id=source_id,
        citation="c",
        url="https://example.invalid",
        publication_year=2026,
        retrieved="2026-12-20",
        kind=kind,
        authorship=Authorship(author=EvidenceAuthor.HUMAN, checked=None),
    )


def _clone(tmp_path, directory: str, name: str) -> str:
    """A writable copy of a shipped data directory."""
    clone = tmp_path / name
    shutil.copytree(directory, clone)
    return str(clone)


def _rewrite(path: str, change) -> None:
    """Load a JSON file, let `change` edit the parsed document in place, and write it back."""
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
    change(data)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file)


class TestVocabularies:
    """The four closed vocabularies spell their members as the data files do."""

    def test_the_members_and_their_spellings(self):
        """A renamed or missing member would make every shipped file fail to load or accept a misspelt value."""
        assert {member.value for member in EvidenceClass} == {"field_data", "published", "derived", "judgement"}
        assert {member.value for member in EvidenceAuthor} == {"human", "ai", "ai_checked_by_human"}
        assert {member.value for member in BandBasis} == {"source_statistic", "source_range", "judgement"}
        assert {member.value for member in PriceScope} == {"installed", "device_only"}

    def test_field_data_is_a_source_kind(self):
        """Without the kind, no registry entry could back a field-data value."""
        assert "FIELD_DATA" in SourceRegistry.SOURCE_KINDS

    def test_from_field_returns_the_member(self):
        """The parser must map the file's lowercase string to the member, not to its name."""
        assert EvidenceClass.from_field({"evidence_class": "derived"}, "evidence_class", "row") == EvidenceClass.DERIVED
        assert PriceScope.from_field({"price_scope": "device_only"}, "price_scope", "row") == PriceScope.DEVICE_ONLY

    @pytest.mark.parametrize("row", [{}, {"price_scope": None}])
    def test_from_field_refuses_a_missing_value(self, row: Dict[str, Any]):
        """A row without the field must fail with its location, not load unrated."""
        with pytest.raises(CostDataError, match=r"devices_XX.json:PV misses mandatory field 'price_scope'"):
            PriceScope.from_field(row, "price_scope", "devices_XX.json:PV")

    @pytest.mark.parametrize("value", ["INSTALLED", "installed_price", 1])
    def test_from_field_refuses_an_unknown_value(self, value: Any):
        """A misspelt or upper-case value is refused rather than mapped to a guess."""
        with pytest.raises(CostDataError, match="is not one of: installed, device_only"):
            PriceScope.from_field({"price_scope": value}, "price_scope", "row")


class TestHumanCheck:
    """The signed `checked` block of a value an AI set and a person checked."""

    def test_a_complete_block(self):
        """The three keys become the person, the date and the subject of the check."""
        check = HumanCheck.from_json(_check_block(), "row")
        assert check == HumanCheck(checked_by="A. Person", checked_on=date(2027, 1, 15), what_was_checked="the price against the cited table")

    @pytest.mark.parametrize("missing", ["by", "on", "what"])
    def test_a_missing_key_is_refused(self, missing: str):
        """A check without its signer, date or subject cannot be attributed."""
        block = _check_block()
        del block[missing]
        with pytest.raises(CostDataError, match=f"misses '{missing}'"):
            HumanCheck.from_json(block, "row")

    def test_an_empty_signer_is_refused(self):
        """A blank name is no signature."""
        with pytest.raises(CostDataError, match="misses 'by'"):
            HumanCheck.from_json({**_check_block(), "by": "  "}, "row")

    def test_a_date_that_is_not_iso_is_refused(self):
        """A date the check cannot be ordered by is refused."""
        with pytest.raises(CostDataError, match="not a YYYY-MM-DD date"):
            HumanCheck.from_json({**_check_block(), "on": "15.01.2027"}, "row")

    def test_a_block_that_is_not_an_object_is_refused(self):
        """A bare string ("checked by Noah") states neither date nor subject."""
        with pytest.raises(CostDataError, match="must be an object"):
            HumanCheck.from_json("checked by A. Person", "row")

    def test_an_unknown_key_is_refused(self):
        """A misspelt or extra key in the checked block fails rather than being silently ignored."""
        with pytest.raises(CostDataError, match=r"unknown key\(s\) in checked block: \['note'\]"):
            HumanCheck.from_json({**_check_block(), "note": "extra"}, "row")


class TestAuthorship:
    """`author` and the `checked` block belong together."""

    def test_a_human_author_has_no_check(self):
        """The plain case parses without a block."""
        assert Authorship.from_json({"author": "human"}, "row") == Authorship(author=EvidenceAuthor.HUMAN, checked=None)

    def test_ai_checked_by_human_without_a_block_is_refused(self):
        """The claim that a person checked an AI value must name the person; without it the load fails."""
        with pytest.raises(CostDataError, match="ai_checked_by_human needs a checked block"):
            Authorship.from_json({"author": "ai_checked_by_human"}, "row")

    def test_ai_checked_by_human_with_a_block_carries_it(self):
        """The parsed check travels with the author."""
        authorship = Authorship.from_json({"author": "ai_checked_by_human", "checked": _check_block()}, "row")
        assert authorship.author == EvidenceAuthor.AI_CHECKED_BY_HUMAN
        assert authorship.checked is not None and authorship.checked.checked_by == "A. Person"

    def test_a_block_beside_another_author_is_refused(self):
        """A check on a value rated plain `ai` contradicts its author."""
        with pytest.raises(CostDataError, match="belongs to author ai_checked_by_human only"):
            Authorship.from_json({"author": "ai", "checked": _check_block()}, "row")

    def test_a_missing_author_is_refused(self):
        """Who set a value is mandatory."""
        with pytest.raises(CostDataError, match="misses mandatory field 'author'"):
            Authorship.from_json({}, "row")


class TestEvidenceStatement:
    """One statement: sources, class, author and the optional band basis."""

    def test_a_complete_statement(self):
        """Every key is parsed into its typed field."""
        statement = EvidenceStatement.from_json(_statement(band_basis="source_range"), "row")
        assert statement.source_ids == ("src_a",)
        assert statement.evidence_class == EvidenceClass.JUDGEMENT
        assert statement.authorship.author == EvidenceAuthor.HUMAN
        assert statement.band_basis == BandBasis.SOURCE_RANGE

    def test_the_band_basis_is_optional_here(self):
        """Whether a statement needs a band basis depends on the values it covers, which `RowEvidence` decides."""
        assert EvidenceStatement.from_json(_statement(), "row").band_basis is None

    @pytest.mark.parametrize("source_ids", [None, []])
    def test_a_statement_without_sources_is_refused(self, source_ids):
        """An unsourced value stays inadmissible."""
        with pytest.raises(CostDataError, match="has no source_ids"):
            EvidenceStatement.from_json(_statement(source_ids=source_ids), "row")

    @pytest.mark.parametrize("source_ids", ["src_a", 123, [""], [123]])
    def test_non_list_or_invalid_source_ids_are_refused(self, source_ids: Any):
        """A bare string or non-list source_ids fails immediately as CostDataError instead of unpacking characters."""
        with pytest.raises(CostDataError, match="source_ids must be a list of non-empty strings"):
            EvidenceStatement.from_json(_statement(source_ids=source_ids), "row")

    def test_a_statement_without_class_is_refused(self):
        """The class is mandatory on every statement."""
        raw = _statement()
        del raw["evidence_class"]
        with pytest.raises(CostDataError, match="misses mandatory field 'evidence_class'"):
            EvidenceStatement.from_json(raw, "row")

    def test_an_unknown_band_basis_is_refused(self):
        """A misspelt basis is refused, not dropped."""
        with pytest.raises(CostDataError, match="band_basis 'guess'"):
            EvidenceStatement.from_json(_statement(band_basis="guess"), "row")

    def test_field_data_needs_a_field_data_source(self):
        """A value rated field data must cite the registry entry that holds the aggregate."""
        statement = EvidenceStatement.from_json(_statement(evidence_class="field_data"), "row")
        with pytest.raises(CostDataError, match="field_data needs a source of kind FIELD_DATA"):
            statement.check_sources([_source("src_a", "MARKET_SURVEY")], "row")
        statement.check_sources([_source("src_a", "MARKET_SURVEY"), _source("src_b", "FIELD_DATA")], "row")

    @pytest.mark.parametrize("kind", ["EXPERT_ESTIMATE", "MARKET_SURVEY", "STATUTE"])
    def test_judgement_needs_only_registered_sources(self, kind: str):
        """Every existing value is rated judgement while citing all kinds of source, so the kind is not checked."""
        EvidenceStatement.from_json(_statement(), "row").check_sources([_source("src_a", kind)], "row")


class TestBands:
    """Which fields of a row hold a band."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ({"min": 1, "best_estimate": 2, "max": 3}, True),
            ({"min": 2, "best_estimate": 2, "max": 2}, False),
            ({"value": {"min": 1, "best_estimate": 2, "max": 3}, "per_unit": "kW"}, True),
            ([{"price": {"min": 0.1, "best_estimate": 0.2, "max": 0.3}}], True),
            ({"min": 1, "max": 3}, False),
            (2.0, False),
            ("text", False),
        ],
    )
    def test_holds_band(self, value: Any, expected: bool):
        """A band nested in a device price or a list must be found; an exact band or a lone min/max is none."""
        assert RowEvidence.holds_band(value) is expected

    def test_banded_fields_skips_the_statement_keys(self):
        """Only value fields are searched, in row order."""
        row = {
            "maintenance_rate_per_year": {"min": 0.01, "best_estimate": 0.015, "max": 0.025},
            "service_life_in_years": 18,
            "specific_investment": {"value": {"min": 1100, "best_estimate": 1500, "max": 2100}, "per_unit": "kW"},
            "field_sources": {"x": {"min": 1, "best_estimate": 2, "max": 3}},
        }
        assert RowEvidence.banded_fields(row) == ["maintenance_rate_per_year", "specific_investment"]


class TestRowEvidence:
    """The statements of one row, and the band-basis rule."""

    BANDED_PRICE: Dict[str, Any] = {"value": {"min": 1100, "best_estimate": 1500, "max": 2100}, "per_unit": "kW"}

    def test_a_field_without_its_own_statement_takes_the_rows(self):
        """`field_sources` refines single fields; every other field is covered by the row."""
        evidence = RowEvidence.from_row(_statement(author="ai", field_sources={"service_life_in_years": _statement(source_ids=["src_b"])}), "row")
        assert evidence.statement_for("service_life_in_years").authorship.author == EvidenceAuthor.HUMAN
        assert evidence.statement_for("specific_investment") is evidence.row
        assert evidence.field_source_ids() == {"service_life_in_years": ("src_b",)}

    def test_the_old_list_form_of_field_sources_is_refused(self):
        """A field entry that is a bare id list carries no class or author and must be rewritten."""
        with pytest.raises(CostDataError, match=r"row.field_sources.specific_investment must be an object"):
            RowEvidence.from_row(_statement(field_sources={"specific_investment": ["src_a"]}), "row")

    def test_a_band_covered_by_the_row_needs_the_rows_band_basis(self):
        """A band whose basis nobody states fails the load."""
        with pytest.raises(CostDataError, match="specific_investment is a band .* so the row must state band_basis"):
            RowEvidence.from_row(_statement(specific_investment=self.BANDED_PRICE), "row")
        RowEvidence.from_row(_statement(specific_investment=self.BANDED_PRICE, band_basis="judgement"), "row")

    def test_a_band_covered_by_its_own_statement_needs_its_band_basis(self):
        """The basis must sit where the band's sources are stated, not on the row."""
        row = _statement(band_basis="judgement", specific_investment=self.BANDED_PRICE, field_sources={"specific_investment": _statement()})
        with pytest.raises(CostDataError, match="so field_sources.specific_investment must state band_basis"):
            RowEvidence.from_row(row, "row")

    def test_an_exact_value_needs_no_band_basis(self):
        """A degenerate band (min = max) has no spread to explain."""
        RowEvidence.from_row(_statement(specific_investment={"value": {"min": 5, "best_estimate": 5, "max": 5}}), "row")

    def test_a_field_statement_with_ai_checked_by_human_needs_its_block(self):
        """The check rule applies inside `field_sources` as on the row."""
        row = _statement(field_sources={"specific_investment": _statement(author="ai_checked_by_human")})
        with pytest.raises(CostDataError, match="ai_checked_by_human needs a checked block"):
            RowEvidence.from_row(row, "row")


class TestRegistry:
    """Registry entries carry their author; `resolve_evidence` checks every statement of a row."""

    ENTRY: Dict[str, Any] = {
        "id": "src_a",
        "citation": "c",
        "url": "https://example.invalid",
        "publication_year": 2026,
        "retrieved": "2026-12-20",
        "kind": "MARKET_SURVEY",
        "author": "human",
    }

    def _registry(self, tmp_path, entries: List[Dict[str, Any]]) -> SourceRegistry:
        """Write and load a registry of the given entries."""
        path = tmp_path / "sources.json"
        path.write_text(json.dumps({"sources": entries}), encoding="utf-8")
        return SourceRegistry.load(str(path))

    def test_an_entry_carries_its_author(self, tmp_path):
        """The registry records who entered each source."""
        registry = self._registry(tmp_path, [self.ENTRY, {**self.ENTRY, "id": "src_b", "kind": "FIELD_DATA", "author": "ai"}])
        assert registry.entries["src_b"].authorship.author == EvidenceAuthor.AI
        assert registry.entries["src_b"].kind == "FIELD_DATA"

    def test_an_entry_without_author_is_refused(self, tmp_path):
        """A registry entry nobody claims fails the load."""
        entry = dict(self.ENTRY)
        del entry["author"]
        with pytest.raises(CostDataError, match="misses mandatory field 'author'"):
            self._registry(tmp_path, [entry])

    def test_an_entry_checked_by_a_human_needs_its_block(self, tmp_path):
        """The check rule of values applies to registry entries too."""
        with pytest.raises(CostDataError, match="ai_checked_by_human needs a checked block"):
            self._registry(tmp_path, [{**self.ENTRY, "author": "ai_checked_by_human"}])

    def test_resolve_evidence_resolves_every_statement_once(self, tmp_path):
        """The sources of the row and of each field count as referenced, and each is returned once."""
        registry = self._registry(tmp_path, [self.ENTRY, {**self.ENTRY, "id": "src_b"}])
        evidence = RowEvidence.from_row(_statement(field_sources={"x": _statement(source_ids=["src_b", "src_a"])}), "row")
        resolved = registry.resolve_evidence(evidence, "row")
        assert [entry.source_id for entry in resolved] == ["src_a", "src_b"]
        assert registry.referenced_ids() == ["src_a", "src_b"]

    def test_an_unknown_id_in_a_field_statement_is_located(self, tmp_path):
        """The error names the field whose statement cites the unknown id."""
        registry = self._registry(tmp_path, [self.ENTRY])
        evidence = RowEvidence.from_row(_statement(field_sources={"x": _statement(source_ids=["src_missing"])}), "row")
        with pytest.raises(CostDataError, match=r"row.field_sources.x: unknown source id 'src_missing'"):
            registry.resolve_evidence(evidence, "row")

    def test_field_data_is_checked_against_the_registry_kinds(self, tmp_path):
        """A field-data value citing only a market survey fails when the row is resolved."""
        registry = self._registry(tmp_path, [self.ENTRY])
        evidence = RowEvidence.from_row(_statement(evidence_class="field_data"), "row")
        with pytest.raises(CostDataError, match="field_data needs a source of kind FIELD_DATA"):
            registry.resolve_evidence(evidence, "row")


class TestLoadersRefuseUnratedRows:
    """Each loader of a data file with `source_ids` refuses a row that breaks a rule."""

    def test_a_device_row_without_price_scope(self, tmp_path):
        """What a device price covers is mandatory on every device row."""
        directory = _clone(tmp_path, CostDatabase.DEFAULT_PATH, "cost_database")
        _rewrite(os.path.join(directory, "devices_AT.json"), lambda data: data["entries"][0].pop("price_scope"))
        with pytest.raises(CostDataError, match="misses mandatory field 'price_scope'"):
            CostDatabase(directory)

    def test_an_energy_price_row_without_author(self, tmp_path):
        """A price row nobody claims fails the cost database load."""
        directory = _clone(tmp_path, CostDatabase.DEFAULT_PATH, "cost_database")
        _rewrite(os.path.join(directory, "energy_prices_AT.json"), lambda data: data["entries"][0].pop("author"))
        with pytest.raises(CostDataError, match="energy_prices_AT.json.*misses mandatory field 'author'"):
            CostDatabase(directory)

    def test_a_device_row_claiming_a_check_without_the_block(self, tmp_path):
        """`ai_checked_by_human` without a signed block fails the load of a shipped-format file."""
        directory = _clone(tmp_path, CostDatabase.DEFAULT_PATH, "cost_database")
        _rewrite(os.path.join(directory, "devices_IE.json"), lambda data: data["entries"][0].update(author="ai_checked_by_human"))
        with pytest.raises(CostDataError, match="ai_checked_by_human needs a checked block"):
            CostDatabase(directory)

    def test_a_field_data_row_without_a_field_data_source(self, tmp_path):
        """Rating a row citing an AI estimate as field data fails the load."""
        directory = _clone(tmp_path, CostDatabase.DEFAULT_PATH, "cost_database")
        _rewrite(os.path.join(directory, "devices_IE.json"), lambda data: data["entries"][0].update(evidence_class="field_data"))
        with pytest.raises(CostDataError, match="field_data needs a source of kind FIELD_DATA"):
            CostDatabase(directory)

    def test_a_banded_row_without_band_basis(self, tmp_path):
        """A device band whose basis is not stated fails the load."""
        directory = _clone(tmp_path, CostDatabase.DEFAULT_PATH, "cost_database")
        _rewrite(os.path.join(directory, "devices_IE.json"), lambda data: data["entries"][0].pop("band_basis"))
        with pytest.raises(CostDataError, match="must state band_basis"):
            CostDatabase(directory)

    @pytest.mark.parametrize("file_name", ["co2_price_paths.json", "escalation_defaults_DE.json"])
    def test_the_co2_paths_and_escalation_files(self, tmp_path, file_name: str):
        """The CO2 paths and the escalation defaults state their class like every other row."""

        def drop_class(data: Dict[str, Any]) -> None:
            target = data["countries"]["DE"]["central"] if file_name == "co2_price_paths.json" else data
            target.pop("evidence_class")

        directory = _clone(tmp_path, CostDatabase.DEFAULT_PATH, "cost_database")
        _rewrite(os.path.join(directory, file_name), drop_class)
        with pytest.raises(CostDataError, match="misses mandatory field 'evidence_class'"):
            CostDatabase(directory)

    def test_the_allocation_file(self, tmp_path):
        """The landlord-tenant allocation rules state their class and author."""
        directory = _clone(tmp_path, CostDatabase.DEFAULT_PATH, "cost_database")
        _rewrite(os.path.join(directory, "allocation_DE_2024.json"), lambda data: data.pop("author"))
        with pytest.raises(CostDataError, match="misses mandatory field 'author'"):
            DE2024Ruleset.load(directory)

    def test_a_tariff_file(self, tmp_path):
        """A tariff contract file that states no class fails at the file boundary instead of loading unrated."""
        directory = _clone(tmp_path, TariffContract.DEFAULT_PATH, "tariffs")
        _rewrite(os.path.join(directory, "DE_DYNAMIC_SYNTHETIC_2024.json"), lambda data: data.pop("evidence_class"))
        with pytest.raises(CostDataError, match="misses mandatory field 'evidence_class'"):
            load_tariff_contract("DE_DYNAMIC_SYNTHETIC_2024", directory)

    def test_a_subsidy_scheme(self, tmp_path):
        """A subsidy scheme states its class and author like a cost row."""
        directory = _clone(tmp_path, SubsidyCatalog.DEFAULT_PATH, "subsidy_catalog")
        _rewrite(os.path.join(directory, "AT.json"), lambda data: data["schemes"][0].pop("author"))
        with pytest.raises(CostDataError, match="scheme .* misses mandatory field 'author'"):
            SubsidyCatalog.load("AT", directory)


class TestShippedFiles:
    """Every shipped data file carries the statements and loads."""

    @staticmethod
    def _rows_with_sources(node: Any) -> List[Dict[str, Any]]:
        """Every JSON object of a document that cites `source_ids`, outside `field_sources`."""
        rows: List[Dict[str, Any]] = []
        if isinstance(node, dict):
            if "source_ids" in node:
                rows.append(node)
            for key, value in node.items():
                if key != "field_sources":
                    rows.extend(TestShippedFiles._rows_with_sources(value))
        elif isinstance(node, list):
            for value in node:
                rows.extend(TestShippedFiles._rows_with_sources(value))
        return rows

    @staticmethod
    def _shipped_data_files() -> List[str]:
        """The shipped files that cite sources: every JSON file of both directories but the registries and questions."""
        files = []
        for directory in (CostDatabase.DEFAULT_PATH, TariffContract.DEFAULT_PATH, SubsidyCatalog.DEFAULT_PATH):
            for name in sorted(os.listdir(directory)):
                if name.endswith(".json") and name != "sources.json" and not name.startswith("questions_"):
                    files.append(os.path.join(directory, name))
        return files

    def test_every_row_that_cites_sources_states_its_evidence(self):
        """A row added without class or author, or a band without basis, fails here before any loader runs."""
        files_with_rows = 0
        for path in self._shipped_data_files():
            with open(path, encoding="utf-8") as file:
                rows = self._rows_with_sources(json.load(file))
            files_with_rows += bool(rows)
            for row in rows:
                RowEvidence.from_row(row, os.path.basename(path))
                if os.path.basename(path).startswith("devices_"):
                    PriceScope.from_field(row, "price_scope", os.path.basename(path))
        assert files_with_rows > 0

    def test_every_registry_entry_states_its_author(self):
        """Both registries load, and the July placeholder source is marked as an AI's."""
        cost_registry = SourceRegistry.load(os.path.join(CostDatabase.DEFAULT_PATH, "sources.json"))
        subsidy_registry = SourceRegistry.load(os.path.join(SubsidyCatalog.DEFAULT_PATH, "sources.json"))
        assert cost_registry.entries["src_ai_estimates"].authorship.author == EvidenceAuthor.AI
        assert all(entry.authorship.author == EvidenceAuthor.AI for source_id, entry in subsidy_registry.entries.items() if source_id.startswith("src_seai_"))

    def test_the_shipped_files_load(self):
        """The loaders accept every shipped file with its statements."""
        database = CostDatabase()
        assert database.devices and database.energy_prices
        DE2024Ruleset.load()
        load_tariff_contract("DE_DYNAMIC_SYNTHETIC_2024")
        for country in ("AT", "DE", "IE"):
            SubsidyCatalog.load(country)

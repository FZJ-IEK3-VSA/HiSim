"""The batch files of AI cost estimates, their loader, and the repository check that holds committed values to them.

The loader tests parse batch files directly and refuse each malformed one. The check tests copy the shipped cost
database, make the Irish PV row of 2026 cite the worked example batch of `estimate_batch_example/` (which restates the
shipped values, so no number changes), and break one rule per test. The last tests hold the legacy placeholders of
July 2026 to a ceiling that only goes down.
"""

import copy
import json
import os
import shutil
from typing import Any, Callable, Dict

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.database import CostDatabase
from hisim.economics.estimate_batches import AgentEstimate, BatchEstimate, CommittedEstimates, EstimateBatch
from hisim.economics.sources import SourceRegistry
from hisim.economics.validation import validate_all, validate_estimate_batches

pytestmark = pytest.mark.base


class Example:
    """The worked example batch and the registry entry that names it in a copied database."""

    #: The batch's name, its file name without ``.json``.
    BATCH_NAME = "2027-01-15_example_ie_pv"
    #: The batch file, a test fixture that is not shipped data.
    PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estimate_batch_example", f"{BATCH_NAME}.json")
    #: The registry id of the batch in the copied database.
    SOURCE_ID = "src_ai_2027_01_15_example_ie_pv"
    #: The row the example estimates: a row of its own that the copied `devices_IE.json` gains, so no shipped price is tied to a test.
    COMPONENT_TYPE = "PV"
    VALID_FROM_YEAR = 2027
    #: The fields of that row whose blocks cite the batch.
    FIELDS = ("specific_investment", "service_life_in_years")

    @classmethod
    def raw(cls) -> Dict[str, Any]:
        """The parsed batch file, a fresh copy per call."""
        with open(cls.PATH, encoding="utf-8") as file:
            raw: Dict[str, Any] = json.load(file)
        return raw


def _write_json(path: str, data: Any) -> None:
    """Write a JSON document."""
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file)


def _edit_json(path: str, change: Callable[[Any], None]) -> None:
    """Load a JSON file, let `change` edit the parsed document in place, and write it back."""
    with open(path, encoding="utf-8") as file:
        data = json.load(file)
    change(data)
    _write_json(path, data)


def _example_row(devices: Dict[str, Any]) -> Dict[str, Any]:
    """The row of a parsed `devices_IE.json` the example batch estimates."""
    row: Dict[str, Any] = next(
        entry for entry in devices["entries"] if entry["component_type"] == Example.COMPONENT_TYPE and entry["valid_from_year"] == Example.VALID_FROM_YEAR
    )
    return row


def _database_citing_the_example(tmp_path) -> str:
    """A copy of the shipped cost database with an Irish PV row for 2027 that cites the example batch for two fields.

    The copy gains the batch file under ``estimates/``, a registry entry naming it and the row: the shipped one of 2026
    with the two values the batch states. Its other fields cite the July placeholder, which needs no batch.
    """
    directory = str(tmp_path / "cost_database")
    # The contents only: Pants hands large files over read-only, and the copy is edited.
    shutil.copytree(CostDatabase.DEFAULT_PATH, directory, copy_function=shutil.copyfile)
    shutil.copy(Example.PATH, EstimateBatch.path_of(directory, Example.BATCH_NAME))
    entry = {
        "id": Example.SOURCE_ID,
        "citation": "AI estimate (test fixture, 2027-01-15): installed price and service life of PV in Ireland",
        "url": None,
        "publication_year": 2027,
        "retrieved": "2027-01-15",
        "kind": "EXPERT_ESTIMATE",
        "author": "ai",
        "notes": "Worked example of the tests; two blind estimates per value in the batch file.",
        "estimate_batch": Example.BATCH_NAME,
    }
    _edit_json(os.path.join(directory, "sources.json"), lambda registry: registry["sources"].append(entry))

    def add_the_row(devices: Dict[str, Any]) -> None:
        shipped = next(entry for entry in devices["entries"] if (entry["component_type"], entry["valid_from_year"]) == (Example.COMPONENT_TYPE, 2026))
        price, service_life = (estimate["value"] for estimate in Example.raw()["estimates"])
        row = {**copy.deepcopy(shipped), "valid_from_year": Example.VALID_FROM_YEAR, "service_life_in_years": service_life["best_estimate"]}
        row["specific_investment"]["value"] = price
        row["scaling_exponent"] = None  # the example prices one size, so the row is linear
        del row["specific_investment"]["at_size"]
        for field_name, statement in row["provenance"].items():
            statement["source_ids"] = [Example.SOURCE_ID if field_name in Example.FIELDS else "src_ai_estimates"]
        devices["entries"].append(row)

    _edit_json(os.path.join(directory, "devices_IE.json"), add_the_row)
    return directory


def _errors(directory: str):
    """The errors and warnings the estimate batch check reports on a database directory."""
    report = validate_estimate_batches(CostDatabase(directory))
    return report.errors, report.warnings


class TestEstimatesAgree:
    """The agreement rule: each best estimate inside the other's band."""

    def test_overlapping_bands_whose_best_estimates_lie_inside_each_other_agree(self):
        """A pair that should be committed is refused if the rule compares the wrong ends."""
        assert BatchEstimate.estimates_agree(UncertainValue(1600, 1300, 2000), UncertainValue(1500, 1200, 1900))

    def test_a_best_estimate_outside_the_other_band_disagrees(self):
        """Overlapping bands alone are not agreement: 1400 lies below the first band's minimum of 1500."""
        assert not BatchEstimate.estimates_agree(UncertainValue(1600, 1500, 1700), UncertainValue(1400, 1200, 1550))

    def test_the_rule_is_checked_in_both_directions(self):
        """The second best estimate inside the first band is not enough when the first lies outside the second."""
        assert not BatchEstimate.estimates_agree(UncertainValue(1000, 500, 2000), UncertainValue(1500, 1400, 1600))

    def test_the_band_ends_are_inside(self):
        """A best estimate on the other band's end agrees; a strict comparison would refuse it."""
        assert BatchEstimate.estimates_agree(UncertainValue(1000, 1000, 1200), UncertainValue(1200, 1000, 1200))

    def test_two_exact_estimates_agree_only_when_equal(self):
        """An estimate without a band is not widened to meet another one."""
        assert BatchEstimate.estimates_agree(UncertainValue.exact(20.0), UncertainValue.exact(20.0))
        assert not BatchEstimate.estimates_agree(UncertainValue.exact(20.0), UncertainValue.exact(22.0))


class TestBatchLoader:
    """`EstimateBatch.from_json` and `BatchEstimate.from_json` refuse every malformed batch file."""

    def test_the_example_loads(self):
        """The worked example is a valid batch: two estimates keyed by their parameter."""
        batch = EstimateBatch.load(Example.PATH)
        assert batch.name == Example.BATCH_NAME and batch.batch_date.isoformat() == "2027-01-15"
        assert set(batch.estimates) == {f"devices_IE.PV@2027.{field_name}" for field_name in Example.FIELDS}
        assert batch.estimates["devices_IE.PV@2027.specific_investment"].unit == "EUR/kW"
        assert batch.sources_read() == ("src_ai_estimates",)

    @pytest.mark.parametrize(
        "change, message",
        [
            (lambda raw: raw.pop("model"), "must be an object with exactly"),
            (lambda raw: raw.update(reviewer="x"), "must be an object with exactly"),
            (lambda raw: raw.update(batch="2027-01-15_other"), "must equal the file name"),
            (lambda raw: raw.update(date="2027-01-16"), "is not the date 2027-01-15"),
            (lambda raw: raw.update(brief=" "), "brief must be a non-empty text"),
            (lambda raw: raw.update(estimates=[]), "estimates must be a non-empty list"),
            (lambda raw: raw["estimates"].append(copy.deepcopy(raw["estimates"][0])), "two estimates name"),
            (lambda raw: raw["estimates"][0].pop("unit"), "must be an object with exactly"),
            (lambda raw: raw["estimates"][0].update(parameter=""), "parameter must be a non-empty text"),
            (lambda raw: raw["estimates"][0].update(value={"min": 1, "best_estimate": 2}), "must have 'min', 'best_estimate' and 'max'"),
            (lambda raw: raw["estimates"][0].update(value={"min": 3, "best_estimate": 2, "max": 4}), r"\.value"),
            (lambda raw: raw["estimates"][0].update(value={"min": None, "best_estimate": 2, "max": 4}), r"Cannot parse uncertainty value .*specific_investment\)\.value"),
            (lambda raw: raw["estimates"][0].update(sources_read="src_ai_estimates"), "must be a list of registry source ids"),
            (lambda raw: raw["estimates"][0].update(sources_read=["src_ai_estimates#p3"]), "cites excerpts"),
            (lambda raw: raw["estimates"][0].update(reasoning=""), "reasoning must be a non-empty text"),
            (lambda raw: raw["estimates"][0]["second_estimate"].pop("agrees"), "boolean agrees"),
            (lambda raw: raw["estimates"][0]["second_estimate"].update(agrees="yes"), "boolean agrees"),
            (lambda raw: raw["estimates"][0]["second_estimate"].pop("reasoning"), "must hold exactly"),
            (lambda raw: raw["estimates"][0]["second_estimate"].update(agrees=False), "agrees is False, but the bands say True"),
        ],
    )
    def test_a_malformed_batch_is_refused(self, change, message):
        """Each malformed key would otherwise pass into a batch no reviewer can rely on."""
        raw = Example.raw()
        change(raw)
        with pytest.raises(CostDataError, match=message):
            EstimateBatch.from_json(raw, Example.BATCH_NAME)

    def test_a_name_that_is_not_date_and_lowercase_name_is_refused(self):
        """A batch name must start with its date, so the directory sorts by date and the date is not stated twice apart."""
        raw = Example.raw()
        raw.update(batch="Example_IE_PV")
        with pytest.raises(CostDataError, match="<YYYY-MM-DD>_<lowercase_name>"):
            EstimateBatch.from_json(raw, "Example_IE_PV")

    def test_a_date_that_is_no_calendar_date_is_refused(self):
        """A name of the right shape with 30 February is not a date."""
        raw = Example.raw()
        raw.update(batch="2027-02-30_example", date="2027-02-30")
        with pytest.raises(CostDataError, match="is not a calendar date"):
            EstimateBatch.from_json(raw, "2027-02-30_example")

    def test_a_disagreeing_pair_is_refused_even_when_marked_as_disagreeing(self):
        """A disagreeing pair goes to a person and is never committed, however honestly it is flagged."""
        raw = Example.raw()
        second = raw["estimates"][0]["second_estimate"]
        second.update(value={"min": 1200, "best_estimate": 1250, "max": 1400}, agrees=False)
        with pytest.raises(CostDataError, match="disagree; a disagreeing pair goes to a person"):
            EstimateBatch.from_json(raw, Example.BATCH_NAME)

    def test_an_agent_estimate_without_an_object_is_refused(self):
        """A bare number in place of an estimate fails with its location, not with a KeyError."""
        with pytest.raises(CostDataError, match="must be an object"):
            AgentEstimate.from_json(900, "estimate")

    def test_a_banded_value_must_equal_the_whole_band(self):
        """A price whose maximum differs from the estimate's would pass if only the best estimate were compared."""
        estimate = EstimateBatch.load(Example.PATH).estimates["devices_IE.PV@2027.specific_investment"]
        assert estimate.states(UncertainValue(900, 750, 1150))
        assert not estimate.states(UncertainValue(900, 750, 1200))

    def test_a_number_must_equal_the_best_estimate(self):
        """A service life stored as one number is the estimate's best estimate, not one of its ends."""
        estimate = EstimateBatch.load(Example.PATH).estimates["devices_IE.PV@2027.service_life_in_years"]
        assert estimate.states(25.0)
        assert not estimate.states(20.0)


class TestCommittedValues:
    """`CommittedEstimates.entry_values` and `database_values` name every value as the ledger does."""

    def test_a_device_row_gives_one_record_per_number(self):
        """A record named differently from the ledger would make a batch parameter match nothing."""
        database = CostDatabase()
        row = next(entry for entry in database.devices["IE"] if entry.entry_key == "devices_IE.PV@2026")
        records, uncovered = CommittedEstimates.entry_values(row, row)
        by_parameter = {record.parameter: record for record in records}
        with open(os.path.join(CostDatabase.DEFAULT_PATH, "devices_IE.json"), encoding="utf-8") as file:
            shipped = next(entry for entry in json.load(file)["entries"] if (entry["component_type"], entry["valid_from_year"]) == ("PV", 2026))
        price = by_parameter["devices_IE.PV@2026.specific_investment"]
        assert price.unit == "EUR/kW" and price.value == UncertainValue(**{
            slot.replace("min", "minimum").replace("max", "maximum"): value for slot, value in shipped["specific_investment"]["value"].items()
        })
        assert by_parameter["devices_IE.PV@2026.service_life_in_years"].value == shipped["service_life_in_years"]
        assert by_parameter["devices_IE.PV@2026.embodied_co2"].unit == "kg/kW"
        assert by_parameter["devices_IE.PV@2026.scaling_exponent"].value == shipped["scaling_exponent"]
        assert "devices_IE.PV@2026.reference_size" not in by_parameter  # the size the price holds at qualifies the row, as its unit does
        assert [location for location, _ in uncovered] == ["devices_IE.PV@2026.anyway_threshold_years_override"]

    def test_a_feed_in_kind_block_covers_no_number(self):
        """A categorical field cannot equal an estimate, so its block is returned for the check to refuse a batch there."""
        database = CostDatabase()
        feed_in = next(entry for entry in database.energy_prices["IE"] if entry.carrier.value == "ELECTRICITY_FEED_IN")
        records, uncovered = CommittedEstimates.entry_values(feed_in, feed_in)
        assert [location for location, _ in uncovered] == [f"{feed_in.entry_key}.feed_in_kind"]
        assert f"{feed_in.entry_key}.working_price_in_euro_per_kwh" in {record.parameter for record in records}

    def test_the_database_values_cover_every_kind_of_value_once(self):
        """Escalation rates and CO2 points are AI estimates too; a shared EU point counted per country would double."""
        records, _ = CommittedEstimates.database_values(CostDatabase())
        parameters = [record.parameter for record in records]
        assert len(parameters) == len(set(parameters))
        assert "escalation_defaults_IE.carriers.ELECTRICITY" in parameters
        assert "energy_prices_IE.ELECTRICITY@2026.working_price_in_euro_per_kwh" in parameters
        assert any(parameter.startswith("co2_price_paths.eu_shared.ets2_central@") for parameter in parameters)
        assert any(parameter.startswith("co2_price_paths.IE.central@") for parameter in parameters)

    def test_an_empty_escalation_table_covers_no_number(self):
        """The empty per-class table of Ireland states no rate a batch could estimate."""
        _, uncovered = CommittedEstimates.database_values(CostDatabase())
        assert "escalation_defaults_IE.asset_classes" in [location for location, _ in uncovered]


class TestRepositoryCheck:
    """`validate_estimate_batches` holds every committed AI estimate to its batch file."""

    def test_the_shipped_database_passes(self):
        """The July placeholders cite the legacy entry and are let pass; nothing else is an AI estimate yet."""
        report = validate_estimate_batches(CostDatabase())
        assert report.errors == [] and report.warnings == []

    def test_values_equal_to_their_batch_pass(self, tmp_path):
        """The worked example: the PV row cites the batch, both fields equal its estimates, the whole validation is green."""
        directory = _database_citing_the_example(tmp_path)
        assert _errors(directory) == ([], [])
        assert validate_all(cost_database_path=directory).ok

    def test_a_value_that_differs_from_its_batch_fails(self, tmp_path):
        """An AI estimate edited after the batch was made would no longer be the estimate the batch records."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(os.path.join(directory, "devices_IE.json"), lambda devices: _example_row(devices)["specific_investment"]["value"].update(max=1200))
        errors, _ = _errors(directory)
        assert len(errors) == 1 and "devices_IE.PV@2027.specific_investment" in errors[0] and "differs from the estimate" in errors[0]

    def test_a_unit_that_differs_from_its_batch_fails(self, tmp_path):
        """A price per kWh compared with an estimate per kW would be the same number for a different thing."""
        directory = _database_citing_the_example(tmp_path)

        def per_kwh(raw: Dict[str, Any]) -> None:
            raw["estimates"][0]["unit"] = "EUR/kWh"

        _edit_json(EstimateBatch.path_of(directory, Example.BATCH_NAME), per_kwh)
        errors, _ = _errors(directory)
        assert len(errors) == 1 and "differs from the estimate" in errors[0]

    def test_a_value_the_batch_does_not_estimate_fails(self, tmp_path):
        """Citing a batch for a field it never estimated would borrow its record for a number nobody estimated."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(
            os.path.join(directory, "devices_IE.json"),
            lambda devices: _example_row(devices)["provenance"]["vat_rate"].update(source_ids=[Example.SOURCE_ID]),
        )
        errors, _ = _errors(directory)
        assert errors == [f"devices_IE.PV@2027.vat_rate cites estimate batch {Example.BATCH_NAME}, which states no estimate of it."]

    def test_a_missing_batch_file_fails(self, tmp_path):
        """A registry entry naming a batch nobody committed leaves the estimate without its record."""
        directory = _database_citing_the_example(tmp_path)
        os.remove(EstimateBatch.path_of(directory, Example.BATCH_NAME))
        errors, _ = _errors(directory)
        assert len(errors) == 1 and "does not exist" in errors[0]

    def test_a_disagreeing_batch_fails(self, tmp_path):
        """A batch with a disagreeing pair must not be committed, whether or not a value cites it."""
        directory = _database_citing_the_example(tmp_path)

        def disagree(raw: Dict[str, Any]) -> None:
            raw["estimates"][0]["second_estimate"].update(value={"min": 1300, "best_estimate": 1400, "max": 1600}, agrees=False)

        _edit_json(EstimateBatch.path_of(directory, Example.BATCH_NAME), disagree)
        errors, _ = _errors(directory)
        assert len(errors) == 1 and "the two estimates disagree" in errors[0]

    def test_an_ai_estimate_without_a_batch_fails(self, tmp_path):
        """A new AI judgement citing only a human source would slip past a check that keys on the batch entry alone."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(
            os.path.join(directory, "devices_IE.json"),
            lambda devices: _example_row(devices)["provenance"]["vat_rate"].update(source_ids=["src_iwu_2015_hinz_component_costs"]),
        )
        errors, _ = _errors(directory)
        assert errors == ["devices_IE.PV@2027.vat_rate is an AI estimate that cites no estimate batch; an AI estimate is committed only with its batch file."]

    def test_a_value_citing_a_batch_must_be_an_ai_judgement(self, tmp_path):
        """A batch estimate rated published or set by a person would claim evidence the batch does not hold."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(
            os.path.join(directory, "devices_IE.json"),
            lambda devices: _example_row(devices)["provenance"]["service_life_in_years"].update(author="human"),
        )
        errors, _ = _errors(directory)
        assert len(errors) == 1 and "it must be one AI judgement from one batch" in errors[0]

    def test_a_new_ai_estimate_entry_without_a_batch_fails(self, tmp_path):
        """Only the legacy entry may be an AI estimate without a batch file; a second one would reopen the loophole."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(os.path.join(directory, "sources.json"), lambda registry: registry["sources"][-1].pop("estimate_batch"))
        errors, _ = _errors(directory)
        assert any(f"Source {Example.SOURCE_ID!r} is an AI estimate without estimate_batch" in error for error in errors)

    def test_a_block_without_a_number_must_not_cite_a_batch(self, tmp_path):
        """A null scaling exponent cannot equal an estimate, so a batch citation there would never be checked."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(
            os.path.join(directory, "devices_IE.json"),
            lambda devices: _example_row(devices)["provenance"]["scaling_exponent"].update(source_ids=[Example.SOURCE_ID]),
        )
        errors, _ = _errors(directory)
        assert errors == ["devices_IE.PV@2027.scaling_exponent cites an estimate batch but states no number a batch could estimate."]

    def test_an_unregistered_source_read_fails(self, tmp_path):
        """A reviewer must be able to open what an agent read, so every source read is a registry entry."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(EstimateBatch.path_of(directory, Example.BATCH_NAME), lambda raw: raw["estimates"][1].update(sources_read=["src_unknown"]))
        errors, _ = _errors(directory)
        assert len(errors) == 1 and "unknown source id 'src_unknown'" in errors[0]

    def test_an_unnamed_batch_file_and_an_unused_estimate_are_warnings(self, tmp_path):
        """A batch no entry names and an estimate no value uses are left behind by a replaced value, not a wrong one."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(
            os.path.join(directory, "devices_IE.json"),
            lambda devices: _example_row(devices)["provenance"]["service_life_in_years"].update(source_ids=["src_ai_estimates"]),
        )
        raw = Example.raw()
        raw["batch"] = raw["date"] + "_unnamed"
        _write_json(EstimateBatch.path_of(directory, raw["batch"]), raw)
        errors, warnings = _errors(directory)
        assert errors == []
        assert warnings == [
            "Estimate batch 2027-01-15_unnamed is named by no registry entry (estimate_batch).",
            f"Estimate batch {Example.BATCH_NAME} states estimates no committed value uses: ['devices_IE.PV@2027.service_life_in_years'].",
        ]

    def test_only_an_ai_estimate_entry_may_name_a_batch(self, tmp_path):
        """A human or literature entry naming a batch would make a person's value look like a recorded AI estimate."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(os.path.join(directory, "sources.json"), lambda registry: registry["sources"][-1].update(author="human"))
        with pytest.raises(CostDataError, match="only an EXPERT_ESTIMATE entry of author ai may name"):
            SourceRegistry.load(os.path.join(directory, "sources.json"))

    @pytest.mark.parametrize("bad_batch", ["../devices_DE", 123, "", "not_a_date_slug"])
    def test_a_path_traversal_or_non_string_estimate_batch_is_refused(self, tmp_path, bad_batch):
        """Path traversal or a non-string estimate_batch is refused when loading sources.json."""
        directory = _database_citing_the_example(tmp_path)
        _edit_json(os.path.join(directory, "sources.json"), lambda registry: registry["sources"][-1].update(estimate_batch=bad_batch))
        with pytest.raises(CostDataError, match="invalid estimate_batch"):
            SourceRegistry.load(os.path.join(directory, "sources.json"))


class TestLegacyPlaceholders:
    """The July 2026 placeholders are the one AI estimate without a batch, and their number only goes down."""

    #: The legacy entries when the check was introduced; the set may lose members, never gain one.
    LEGACY_SOURCE_IDS_AT_INTRODUCTION = frozenset({"src_ai_estimates"})
    #: The committed values citing a legacy entry. A data pull request that replaces placeholders lowers it to the new
    #: count; it is never raised.
    LEGACY_VALUE_CEILING = 46

    def test_the_legacy_list_only_shrinks(self):
        """A new entry on the list would let a new AI estimate in without its batch file."""
        assert CommittedEstimates.LEGACY_SOURCE_IDS <= self.LEGACY_SOURCE_IDS_AT_INTRODUCTION

    def test_the_number_of_values_on_legacy_entries_only_shrinks(self):
        """A new row citing the July placeholder would pass the check; the ceiling catches it, and a replacement lowers it."""
        records, _ = CommittedEstimates.database_values(CostDatabase())
        count = sum(1 for record in records if CommittedEstimates.LEGACY_SOURCE_IDS & set(record.source_ids))
        assert count <= self.LEGACY_VALUE_CEILING, f"{count} values cite a legacy AI estimate, more than the ceiling of {self.LEGACY_VALUE_CEILING}."
        assert count == self.LEGACY_VALUE_CEILING, f"Placeholders were replaced: lower LEGACY_VALUE_CEILING to {count}."

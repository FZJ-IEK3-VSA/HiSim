"""Tests of the inventory: the one list of every check HiSim applies to a setup, in step with the registry."""

import re
from pathlib import Path
from typing import ClassVar, List, Tuple

import pytest

from hisim.energy_system.rules import ALL_RULES
from hisim.setup_rules.document_records import DocumentRecords
from hisim.setup_rules.gate_records import GateRecords
from hisim.setup_rules.inventory import Inventory
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import RuleCodes, RuleStage
from hisim.setup_rules.rule_record import RuleNature, RuleRecord
from hisim.setup_rules.system_records import SystemRecords

pytestmark = pytest.mark.base


class RecordPlaces:
    """Reads the place a record names in ``lives``."""

    #: Where a moved check lives: a module of either rules package.
    PACKAGE_PATHS: ClassVar[Tuple[str, ...]] = ("hisim/setup_rules/", "hisim/energy_system/rules/")
    #: A Python file written with its path from the repository's root, and what it names there: ``hisim/a.py:Class.method``.
    SOURCE: ClassVar[re.Pattern[str]] = re.compile(r"\b((?:hisim|scripts|tests)/[\w/]+\.py)(?::([\w.]*\w))?")

    @classmethod
    def in_package(cls, record: RuleRecord) -> bool:
        """Return whether the check already lives in a rules package, as a rule the catalogues collect."""
        return record.lives.startswith(cls.PACKAGE_PATHS)

    @classmethod
    def missing(cls, lives: str) -> List[str]:
        """Return the places of ``lives`` that do not exist: a file that is gone, or a name its file does not define."""
        root = Path(__file__).resolve().parents[2]
        missing = []
        for path, name in cls.SOURCE.findall(lives):
            source = root / path
            defined = rf"^\s*(?:(?:async )?def |class )?{name.rpartition('.')[2]}\b"
            if not source.is_file() or not re.search(defined, source.read_text(encoding="utf-8"), re.MULTILINE):
                missing.append(f"{path}:{name}")
        return missing


def test_every_rule_of_the_registry_is_in_the_inventory_and_every_record_in_the_package_is_a_rule() -> None:
    """Catches a moved rule without its record, or a record that says a check moved while the registry lacks it."""
    registry = SetupRuleRegistry.from_catalogue(ALL_RULES)
    rule_ids = {f"{RuleCodes.family_of(rule.__module__)}.{rule.NAME.replace('-', '_')}": rule for rule in registry.rules}
    in_package = {record.rule_id: record for record in Inventory.RECORDS if RecordPlaces.in_package(record)}

    assert set(rule_ids) == set(in_package)
    for rule_id, rule in rule_ids.items():
        record = in_package[rule_id]
        assert rule.CODE in record.codes and record.stage == rule.STAGE and record.target == RuleCodes.family_of(rule.__module__), rule_id
        assert record.lives == f"{rule.__module__.replace('.', '/')}.py:{rule.__name__}", rule_id


def test_every_record_names_a_nature_a_time_and_a_place() -> None:
    """Catches a record a reader cannot place: no nature, no time it runs, no place it lives."""
    for record in Inventory.RECORDS:
        assert isinstance(record.nature, RuleNature), record.rule_id
        assert record.when and record.lives and record.checks, record.rule_id
        assert not RecordPlaces.missing(record.lives), record.rule_id


def test_a_place_that_does_not_exist_is_found() -> None:
    """Catches the search for the places accepting everything: a file that is gone, or a name its file lacks."""
    assert not RecordPlaces.missing("hisim/setup_rules/rule_record.py:RuleRecord.moves; hisim/setup_rules/inventory.py")
    assert RecordPlaces.missing("hisim/setup_rules/gone.py:Rule") == ["hisim/setup_rules/gone.py:Rule"]
    assert RecordPlaces.missing("hisim/setup_rules/rule_record.py:RuleRecord.gone") == ["hisim/setup_rules/rule_record.py:RuleRecord.gone"]


def test_each_family_stands_in_one_file_and_the_families_keep_their_order() -> None:
    """Catches a record in the wrong file, a misspelt family and a changed order of the three files."""
    families_by_file = [
        list(dict.fromkeys(record.rule_id.partition(".")[0] for record in records))
        for records in (DocumentRecords.RECORDS, SystemRecords.RECORDS, GateRecords.RECORDS)
    ]

    assert families_by_file == [
        ["reader", "document", "bindings", "sizing", "wiring", "assemblies"],
        ["components", "energy_ports", "fluid_loops", "results", "meters", "costs", "run", "house"],
        ["gate"],
    ]
    assert Inventory.RECORDS == (*DocumentRecords.RECORDS, *SystemRecords.RECORDS, *GateRecords.RECORDS)


def test_the_ids_are_unique_and_the_moving_records_name_a_family_and_a_stage() -> None:
    """Catches two records under one id, an id of the wrong form, or a check that moves to another family than its id's or to no stage."""
    ids = [record.rule_id for record in Inventory.RECORDS]
    assert len(set(ids)) == len(ids)
    for record in Inventory.RECORDS:
        assert re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", record.rule_id), record.rule_id
        if record.moves:
            assert record.target == record.rule_id.partition(".")[0], record.rule_id
            assert record.target in RuleCodes.PREFIX_BY_FAMILY and isinstance(record.stage, RuleStage), record.rule_id
            assert all(RuleCodes.CODE_PATTERN.match(code) for code in record.codes), record.rule_id
        else:
            assert record.stage is None and not RecordPlaces.in_package(record), record.rule_id


def test_a_record_is_found_by_its_id() -> None:
    """Catches ``show`` and ``list`` missing the nature of a rule whose record exists."""
    record = Inventory.record("energy_ports.room_heat_needs_receiver")

    assert record is not None and record.nature == RuleNature.DOMAIN and record.target == "energy_ports"
    assert Inventory.record("energy_ports.no_such_rule") is None

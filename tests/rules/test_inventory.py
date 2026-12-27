"""Tests of the inventory: the one list of every check HiSim applies to a setup, in step with the registry."""

import pytest

from hisim.energy_system.rules import ALL_RULES
from hisim.setup_rules.inventory import Inventory
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import RuleCodes, RuleStage
from hisim.setup_rules.rule_record import RuleNature

pytestmark = pytest.mark.base


def test_every_rule_of_the_registry_is_in_the_inventory_and_every_record_in_the_package_is_a_rule() -> None:
    """Catches a moved rule without its record, or a record that says a check moved while the registry lacks it."""
    registry = SetupRuleRegistry.from_catalogue(ALL_RULES)
    rule_ids = {f"{RuleCodes.family_of(rule.__module__)}.{rule.NAME.replace('-', '_')}": rule for rule in registry.rules}
    in_package = {record.rule_id: record for record in Inventory.RECORDS if record.in_package}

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


def test_the_ids_are_unique_and_the_moving_records_name_a_family_and_a_stage() -> None:
    """Catches two records under one id, or a check that moves to no family or to no stage."""
    ids = [record.rule_id for record in Inventory.RECORDS]
    assert len(set(ids)) == len(ids)
    for record in Inventory.RECORDS:
        if record.moves:
            assert record.target in RuleCodes.PREFIX_BY_FAMILY and isinstance(record.stage, RuleStage), record.rule_id
            assert all(RuleCodes.CODE_PATTERN.match(code) for code in record.codes), record.rule_id
        else:
            assert record.stage is None and not record.in_package, record.rule_id


def test_the_inventory_holds_every_row_of_its_design_record() -> None:
    """Catches records lost or duplicated when a family pull request edits the list: 189 checks, 117 of which move.

    The design record listed 199 and 128. PR 5 split the cost declarations into two rules with two errors
    (``components.cost_relevance_declared`` and ``components.priced_has_cost_facts``), kept five checks of the
    component API at the call that would leave a broken component, and retired ``components.has_outputs``, which
    never fired. PR 7 split the two records of two codes each into one rule per code
    (``document.configuration_stated``, ``document.sizing_source_names_its_fact``) and kept the ten checks the reader
    makes while it builds the model in the reader. PR 8 kept ``sizing.sizing_source_enabled`` (``EF-42``) with the
    expansion of groups and imports. PR 9 merged the record of the unit problems of the library check
    (``assemblies.parameter_unit``, ``EF-78`` and ``EF-79``) into the library check's (``assemblies.library_valid``),
    whose fault lists them as it always did. The heating-only check of the fluid loops came as a new rule after the
    run (``results.heating_only_loop_never_cools``, ``AR-11``, bead hisim-false-cooling-edge-7130), followed by the
    per-member mass and energy conservation checks (``results.fluid_loop_mass_conserved``, ``AR-12``, and
    ``results.fluid_loop_energy_conserved``, ``AR-13``, bead hisim-fluid-loop-post-run-check-vnw7). The four checks of
    the grouped files (``EF-R6``, ``EF-R7``, ``EF-R9`` and ``EF-R10``) went with the tool that made those files,
    and ``gate.parity`` with the scripts that compared a Python setup with its recorded file.
    ``gate.twin_freshness`` and the ten ``recorder`` checks went with the recorder of Python setups, ``run.building_sizer_kpi_json`` with
    the file it checked, and ``run.scenario_kpis_read_bui1`` with ``PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION`` and
    ``PostProcessor.write_kpis_in_dict``. ``components.dynamic_feed_fits_channel`` came with the check of the feeds a
    Python setup wires, and ``house.opening_windows_need_window_controller`` with the window controller.
    """
    assert len(Inventory.RECORDS) == 189
    assert sum(record.moves for record in Inventory.RECORDS) == 117


def test_a_record_is_found_by_its_id() -> None:
    """Catches ``show`` and ``list`` missing the nature of a rule whose record exists."""
    record = Inventory.record("energy_ports.room_heat_needs_receiver")

    assert record is not None and record.nature == RuleNature.DOMAIN and record.target == "energy_ports"
    assert Inventory.record("energy_ports.no_such_rule") is None

"""The checks of the inventory that run in the CI only: the gates of the tests, of the assemblies and of the code itself."""

from __future__ import annotations

from typing import ClassVar, Tuple

from hisim.setup_rules.rule_record import RuleNature, RuleRecord


class GateRecords:
    """Every check that runs in the CI and not in a run, those of the code itself included, the last part of ``Inventory.RECORDS``."""

    RECORDS: ClassVar[Tuple[RuleRecord, ...]] = (
        RuleRecord(
            rule_id="gate.golden_check", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every (setup, parameters) pair reproduces its KPI leaves in Python, twin and composed mode",
            lives=(
                "scripts/golden_check.py, golden_kpis.py, golden_config.json; .github/workflows/golden-check.yml, golden-year.yml; tests/test_golden_matrix.py (every"
                " setup is in the config)"
            ),
            note="every kind (D8)",
        ),
        RuleRecord(
            rule_id="gate.schema", nature=RuleNature.GATE, when="CI", enforcement="E", checks="the committed schema equals a fresh export; every twin validates",
            lives="tests/test_energy_system_schema.py", note="every kind",
        ),
        RuleRecord(
            rule_id="gate.port_coverage", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every component class declares ports or is exempt with a reason stated on its own body; an exempt class declares nothing",
            lives="tests/test_energy_port_coverage.py, tests/component_sweep.py (sizes every preset against ComponentSweep.REFERENCE_HOUSE, a single-family archetype)",
            note="L; the reference house is R-shaped (a commercial sweep when a commercial archetype exists)",
        ),
        RuleRecord(
            rule_id="gate.flag_agreement", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="an electricity postprocessing flag agrees with its energy port; the one-sided list only shrinks", lives="tests/test_energy_port_flag_agreement.py",
            note="L",
        ),
        RuleRecord(
            rule_id="gate.kind_base", nature=RuleNature.GATE, when="CI", enforcement="E", checks="every component class has one kind; the evaluation order",
            lives="tests/test_component_kinds.py", note="L",
        ),
        RuleRecord(
            rule_id="gate.cost_declarations", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every class declares cost_relevance; adapter keys resolve; AUTO_SUBSTITUTES are the single-family archetype",
            lives="tests/test_economics_adapter_contract.py, test_economics_declaration_gate.py; tests/renovisor/test_twin_cost_declarations.py",
            note="L; substitutes R-shaped",
        ),
        RuleRecord(
            rule_id="gate.no_per_step_finite_checks", nature=RuleNature.GATE, when="CI", enforcement="E", checks="no isfinite in hot paths",
            lives="tests/test_no_per_step_finite_checks.py", note="L",
        ),
        RuleRecord(
            rule_id="gate.explicit_state_controllers", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="no hidden state; the committed state reproduces the outputs", lives="tests/test_explicit_state_controllers.py", note="L",
        ),
        RuleRecord(
            rule_id="gate.fluid_loop_fleet", nature=RuleNature.GATE, when="CI", enforcement="E", checks="every recorded file builds and gets its loop ids",
            lives="tests/test_fluid_loops.py", note="L",
        ),
        RuleRecord(
            rule_id="gate.dhw_and_buffer_twins", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every file with a tank closes it; both loop ends agree; the forced-step share is bounded",
            lives="tests/test_dhw_chain_twins.py, test_space_heating_buffer_twins.py, test_part_load_twins.py", note="B (files with a tank)",
        ),
        RuleRecord(
            rule_id="gate.sizing_scalability", nature=RuleNature.GATE, when="CI", enforcement="E", checks="components scale ×5 with the floor area",
            lives="tests/test_sizing_energy_systems.py", note="R",
        ),
        RuleRecord(
            rule_id="gate.assembly_library", nature=RuleNature.GATE, when="CI", enforcement="E", checks="EF-75 on every library file",
            lives="tests/assemblies/test_assembly_library.py", note="L",
        ),
        RuleRecord(
            rule_id="gate.assembly_contracts_run_balance_finite_bounds", nature=RuleNature.GATE, when="CI", enforcement="E", checks="per sample",
            lives="tests/assemblies/test_library_contracts.py; tests/assemblies/checks.py", note="L",
        ),
        RuleRecord(
            rule_id="gate.assembly_contract_heat_delivered", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="no HEATING input left unconnected when a default connection serves it", lives="checks.py:HeatDelivery.lost, check_heat_delivered", note="B",
        ),
        RuleRecord(
            rule_id="gate.assembly_contract_room_heated", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every heated building's day-mean air within 1 K (Building.UNDERHEATING_TOLERANCE_IN_KELVIN) of its set point", lives="checks.py:check_room_heated",
            note="B (a heated building)",
        ),
        RuleRecord(
            rule_id="gate.isolation_harness", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every carrier moved through a metered port gets a meter partner; a port with no partner refuses the build",
            lives="tests/assemblies/isolation.py, partners.py", note="the isolation system is demo",
        ),
        RuleRecord(
            rule_id="gate.composed_twin_gates", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every composed file runs one day, and builds without its battery and energy manager",
            lives="tests/assemblies/test_twin_gates.py, test_composed_twins.py, test_metered_directly_gates.py", note="every kind",
        ),
        RuleRecord(
            rule_id="gate.layering_lints", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="nothing outside hisim/renovisor imports it; subcomponents import only the kernel; a component imports no file format",
            lives="tests/test_renovisor_import_lint.py, test_subcomponent_import_lint.py, test_energy_system_layering.py",
            note="L; the rules package joins the layering test (imports no component)",
        ),
        RuleRecord(
            rule_id="gate.semgrep", nature=RuleNature.GATE, when="CI", enforcement="E", checks="no file write outside the allowlist; no print",
            lives=".semgrep/file_writes.yml, no_print.yml; quality.yml", note="L",
        ),
        RuleRecord(
            rule_id="gate.stray_files", nature=RuleNature.GATE, when="CI", enforcement="E", checks="a test dirties nothing outside its result directory",
            lives="tests/conftest.py:guard_against_stray_files", note="L",
        ),
        RuleRecord(
            rule_id="gate.renovisor_path_verification", nature=RuleNature.GATE, when="CI", enforcement="E",
            checks="every probe path translates and diffs against its base", lives="python -m hisim.renovisor verify; tests.yml job pytest (renovisor-probes)",
            note="R (RenoVisor)",
        ),
    )

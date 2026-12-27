"""Tests for ``hisim component-record write`` and ``hisim component-record check``.

Verifies single-source component introspection (:mod:`hisim.component_declarations`), Markdown block
rendering, byte-preserving in-place updates, staleness detection with unified diffs, CLI round-trips,
and the committed repository record ``hisim/components/RECORD_Battery.md``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Optional

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.cli import ExitCodes, main
from hisim.component import ComponentInput, ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.component_declarations import ProbeDefaults, StateKind, declaration_of
from hisim.component_record import (
    BlockMarkers,
    ComponentRecordError,
    check_record,
    check_repository,
    render_blocks,
    update_record_text,
    write_record,
)
from hisim.components.advanced_battery_bslib import Battery, BatteryConfig
from hisim.components.controller_l1_battery import BatteryController
from hisim.components.electricity_meter import ElectricityMeter
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerController
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset, resolve_config
from hisim.loadtypes import LoadTypes, Units
from hisim.simulationparameters import SimulationParameters
from scripts.check_criteria import CriteriaCheck

pytestmark = pytest.mark.base

REPO_ROOT: Path = Path(__file__).resolve().parent.parent


@dataclass
class _LooseStateConfig(ConfigBase):
    """Minimal configuration for synthetic state-handling tests."""

    MAIN_CLASS = "tests.test_component_record._LooseStateComponent"
    component_id: ComponentID
    gain: float = 1.0

    @preset
    @classmethod
    def preset_default(cls, name: str) -> "_LooseStateConfig":
        """Default preset for synthetic state tests."""
        return cls(component_id=ComponentID(name=name))


class _LooseStateComponent(PhysicsComponent):
    """Stateful component whose state lives in loose attributes rather than a declared record."""

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: _LooseStateConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Initialise one input, one output and a plain integer counter attribute."""
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config or DisplayConfig(),
        )
        self.counter: int = 0
        self.in_ch: ComponentInput = self.add_input(self.component_name, "SignalIn", LoadTypes.ANY, Units.ANY, False)
        self.out_ch: ComponentOutput = self.add_output(
            self.component_name, "SignalOut", LoadTypes.ANY, Units.ANY, output_description="Test signal output."
        )

    def i_prepare_simulation(self) -> None:
        """No preparation needed."""

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """No-op step."""

    def i_save_state(self) -> None:
        """No-op save."""

    def i_restore_state(self) -> None:
        """No-op restore."""


@dataclass(frozen=True)
class _DeclaredRecordState:
    """Explicit class-level state record for testing ``STATE_RECORD`` introspection."""

    stored_energy_in_kwh: float
    cycles: int


class _DeclaredStateComponent(_LooseStateComponent):
    """Component declaring its state record explicitly through ``STATE_RECORD``."""

    STATE_RECORD: ClassVar[type] = _DeclaredRecordState


@dataclass
class _MultiPresetFlagConfig(ConfigBase):
    """Synthetic multi-preset config with one preset-differentiating mode and one guarded boolean flag."""

    MAIN_CLASS = "tests.test_component_record._MultiPresetFlagComponent"
    component_id: ComponentID
    mode: str = "basic"
    enable_aux: bool = False

    @preset
    @classmethod
    def preset_basic(cls, name: str) -> "_MultiPresetFlagConfig":
        """Canonical preset without the extended-mode port."""
        return cls(component_id=ComponentID(name=name), mode="basic")

    @preset
    @classmethod
    def preset_extended(cls, name: str) -> "_MultiPresetFlagConfig":
        """Second preset adding a preset-only port while keeping ``enable_aux`` false."""
        return cls(component_id=ComponentID(name=name), mode="extended")


class _MultiPresetFlagComponent(PhysicsComponent):
    """Synthetic component combining a preset-only port with a boolean-flag-guarded port."""

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: _MultiPresetFlagConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Register base, preset-only and boolean-flag-guarded ports."""
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config or DisplayConfig(),
        )
        self.mode = config.mode
        self.enable_aux = config.enable_aux
        self.add_input(self.component_name, "BaseIn", LoadTypes.ANY, Units.ANY, True)
        self.add_output(self.component_name, "BaseOut", LoadTypes.ANY, Units.ANY, output_description="Base output.")
        if self.mode == "extended":
            self.add_input(self.component_name, "ExtendedOnlyIn", LoadTypes.ANY, Units.ANY, False)
            self.add_output(
                self.component_name, "ExtendedOnlyOut", LoadTypes.ANY, Units.ANY, output_description="Extended-only output."
            )
        if self.enable_aux:
            self.add_input(self.component_name, "AuxIn", LoadTypes.ANY, Units.ANY, False)
            self.add_output(self.component_name, "AuxOut", LoadTypes.ANY, Units.ANY, output_description="Auxiliary output.")

    def i_prepare_simulation(self) -> None:
        """No preparation needed."""

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """No-op step."""

    def i_save_state(self) -> None:
        """No-op save."""

    def i_restore_state(self) -> None:
        """No-op restore."""


class TestRepositoryRecords:
    """The real repository's committed component records pass both generated-table and criteria checks."""

    def test_all_committed_records_are_up_to_date(self) -> None:
        """CI and base tests both fail if any committed RECORD_*.md drifts from its class."""
        checked, issues = check_repository(REPO_ROOT)
        assert checked >= 1
        assert not issues, "\n\n".join(issue.render(REPO_ROOT) for issue in issues)

    def test_committed_battery_record_exists_and_passes_criteria_check(self) -> None:
        """``hisim/components/RECORD_Battery.md`` exists as a valid draft passing both checkers."""
        battery_record = REPO_ROOT / "hisim" / "components" / "RECORD_Battery.md"
        assert battery_record.is_file()
        assert not check_record(battery_record)
        assert not CriteriaCheck.check(REPO_ROOT)

    def test_cli_check_passes_on_repository(self, capsys: pytest.CaptureFixture[str]) -> None:
        """``hisim component-record check`` exits 0 on the clean repository."""
        code = main(["component-record", "check", "--root", str(REPO_ROOT)])
        out = capsys.readouterr().out
        assert code == ExitCodes.OK
        assert "up to date" in out

    def test_records_are_not_packaged_by_setup_py(self) -> None:
        """Per the component-record template rule, ``RECORD_*.md`` files are not included in ``package_data``."""
        tree = ast.parse((REPO_ROOT / "setup.py").read_text(encoding="utf-8"))
        call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "setup")
        patterns = ast.literal_eval(next(kw.value for kw in call.keywords if kw.arg == "package_data"))["hisim"]
        assert not any("RECORD_" in pattern or pattern.startswith("components/") for pattern in patterns)

    def test_write_refuses_to_run_inside_a_calculation_scope(self, tmp_path: Path) -> None:
        """Writing component records is a developer tool and must never run inside a simulation scope."""
        with CalculationScope.open("test-record-guard", run_directory=tmp_path):
            with pytest.raises(ComponentRecordError, match="CalculationScope"):
                write_record(Battery, output_path=tmp_path / "RECORD_Battery.md")


class TestDeclarationAndRendering:
    """Single-source introspection handles Battery, stateless, explicit-state, loose-state, conditional and dynamic components."""

    def test_battery_blocks_match_single_source_declaration(self) -> None:
        """Battery's rendered interface, configuration and state match ``declaration_of``."""
        declaration, blocks = render_blocks(Battery)

        # Single-source parity with explicit resolved config probe
        probe_config = BatteryConfig.preset_sized_to_pv("probe")
        resolved = resolve_config(probe_config, ProbeDefaults.sizing_context_for(probe_config))
        single_decl = declaration_of(Battery, config=resolved)
        assert [item.field_name for item in declaration.inputs] == [item.field_name for item in single_decl.inputs]
        assert [item.field_name for item in declaration.outputs] == [item.field_name for item in single_decl.outputs]
        assert [item.energy_ports for item in declaration.outputs] == [item.energy_ports for item in single_decl.outputs]

        # Interface assertions
        assert "| `LoadingPowerInput` | LoadTypes.ELECTRICITY, Units.WATT | yes | `BatteryController.LoadingPowerSetpointInWatt` |" in blocks.interface
        assert "| `ChargingPower` | LoadTypes.ELECTRICITY, Units.WATT | CONSUMPTION, ELECTRICITY |" in blocks.interface
        assert "| `DischargingPower` | LoadTypes.ELECTRICITY, Units.WATT | PRODUCTION, ELECTRICITY, negated |" in blocks.interface
        assert "| `StoredEnergyIncreaseInWattHour` | LoadTypes.ELECTRICITY, Units.WATT_HOUR | STORED_CHANGE, ELECTRICITY |" in blocks.interface
        assert "| `HeatToHeatedZoneInWatt` | LoadTypes.HEATING, Units.WATT | PRODUCTION, ROOM_HEAT |" in blocks.interface
        assert "| `HeatLossInWatt` | LoadTypes.HEATING, Units.WATT | LOSS, ELECTRICITY |" in blocks.interface

        # Configuration assertions
        assert "| `custom_pv_inverter_power_generic_in_watt` | `Sizable[float]`, Units.WATT | `AUTO` |" in blocks.configuration
        assert "| `custom_battery_capacity_generic_in_kilowatt_hour` | `Sizable[float]`, Units.KWH | `AUTO` |" in blocks.configuration
        assert "`sized_to_pv` (canonical)" in blocks.configuration

        # State assertions (BatteryState frozen dataclass)
        assert declaration.state.kind is StateKind.DECLARED
        assert "State record: `BatteryState`" in blocks.state
        assert "| `state_of_charge` | `float` | - |" in blocks.state
        assert "| `recharging_is_blocked` | `bool` | - |" in blocks.state

    def test_stateless_explicit_declared_and_loose_state_components(self) -> None:
        """Each state declaration pattern produces its specified generated block."""
        _, stateless_blocks = render_blocks(BatteryController)
        assert stateless_blocks.state == "Stateless."

        explicit_decl, explicit_blocks = render_blocks(GenericBoilerController)
        assert explicit_decl.state.kind is StateKind.DECLARED
        assert "State record: `GenericBoilerControllerState`" in explicit_blocks.state
        assert "| `temperature_delta_in_kelvin` | `float` | K |" in explicit_blocks.state
        assert "| `target_temperature_sh_in_celsius` | `float` | °C |" in explicit_blocks.state

        declared_decl, declared_blocks = render_blocks(_DeclaredStateComponent)
        assert declared_decl.state.kind is StateKind.DECLARED
        assert "State record: `_DeclaredRecordState`" in declared_blocks.state
        assert "| `stored_energy_in_kwh` | `float` | kWh |" in declared_blocks.state

        loose_decl, loose_blocks = render_blocks(_LooseStateComponent)
        assert loose_decl.state.kind is StateKind.UNDECLARED
        assert loose_blocks.state == BlockMarkers.UNDECLARED_STATE_TEXT

    def test_configuration_dependent_heat_pump_dhw_ports_carry_their_condition(self) -> None:
        """Toggling guarded boolean flags captures DHW ports with ``with_domestic_hot_water_preparation=True``."""
        declaration, blocks = render_blocks(MoreAdvancedHeatPumpHPLib)
        dhw_inputs = {item.field_name: item for item in declaration.inputs if item.condition is not None}
        dhw_outputs = {item.field_name: item for item in declaration.outputs if item.condition is not None}

        assert "OnOffSwitchDHW" in dhw_inputs
        assert dhw_inputs["OnOffSwitchDHW"].condition == "with_domestic_hot_water_preparation=True"
        assert "RequestedPartLoadRatioDhw" in dhw_inputs
        assert "ThermalOutputPowerDHW" in dhw_outputs
        assert dhw_outputs["ThermalOutputPowerDHW"].condition == "with_domestic_hot_water_preparation=True"
        assert "| Input | Load type, unit | Mandatory | Default source | Condition |" in blocks.interface
        assert "`with_domestic_hot_water_preparation=True`" in blocks.interface

    def test_dynamic_component_lists_channels_and_runtime_wiring_note(self) -> None:
        """Dynamic components render their declared channels and state that dynamic ports are resolved at wiring."""
        declaration, blocks = render_blocks(ElectricityMeter)
        assert declaration.is_dynamic
        assert "### Dynamic channels" in blocks.interface
        assert "`production`" in blocks.interface
        assert "`consumption_uncontrolled`" in blocks.interface
        assert "Dynamic ports are resolved at wiring." in blocks.interface
        # AST fallback also discovers district-only outputs
        assert "`SurplusUnusedFromBuildingEMSOutput`" in blocks.interface

    def test_preset_carrier_variations_appear_deterministically(self) -> None:
        """Multi-preset components such as GenericBoiler report every preset carrier deterministically."""
        _, first = render_blocks(GenericBoiler)
        _, second = render_blocks(GenericBoiler)
        assert first == second
        assert "LoadTypes.GAS / LoadTypes.OIL / LoadTypes.PELLETS / LoadTypes.WOOD_CHIPS / LoadTypes.GREEN_HYDROGEN" in first.interface
        assert "CONSUMPTION, NATURAL_GAS / CONSUMPTION, HEATING_OIL / CONSUMPTION, PELLETS / CONSUMPTION, WOOD_CHIPS / CONSUMPTION, HYDROGEN" in first.interface

    def test_output_is_deterministic_across_runs(self) -> None:
        """Two runs for the same class produce byte-identical generated blocks."""
        _, first_battery = render_blocks(Battery)
        _, second_battery = render_blocks(Battery)
        assert first_battery == second_battery

        _, first_hp = render_blocks(MoreAdvancedHeatPumpHPLib)
        _, second_hp = render_blocks(MoreAdvancedHeatPumpHPLib)
        assert first_hp == second_hp

    def test_preset_only_ports_keep_preset_condition_when_boolean_flag_is_toggled(self) -> None:
        """Toggling a boolean flag on the primary preset must not mislabel a non-primary preset's port."""
        declaration = declaration_of(_MultiPresetFlagComponent)
        inputs_by_name = {item.field_name: item for item in declaration.inputs}
        outputs_by_name = {item.field_name: item for item in declaration.outputs}

        assert inputs_by_name["BaseIn"].condition is None
        assert outputs_by_name["BaseOut"].condition is None
        assert inputs_by_name["ExtendedOnlyIn"].condition == "preset: extended"
        assert outputs_by_name["ExtendedOnlyOut"].condition == "preset: extended"
        assert inputs_by_name["AuxIn"].condition == "enable_aux=True"
        assert outputs_by_name["AuxOut"].condition == "enable_aux=True"


class TestWriteUpdateAndCheck:
    """Creating skeletons, preserving hand-written prose byte-for-byte, and catching every staleness/marker fault."""

    def test_write_creates_a_valid_draft_skeleton_passing_both_checkers(self, tmp_path: Path) -> None:
        """A freshly created record passes both ``check_record`` and ``scripts/check_criteria.py``."""
        record_path = tmp_path / "hisim" / "components" / "RECORD_Battery.md"
        written = write_record(Battery, output_path=record_path)

        assert written == record_path.resolve()
        assert not check_record(record_path)
        assert not CriteriaCheck.check(tmp_path)

    def test_write_preserves_every_byte_outside_generated_markers(self, tmp_path: Path) -> None:
        """Updating an existing record touches ONLY the text between the three generated block markers."""
        record_path = tmp_path / "RECORD_Battery.md"
        prose_header = (
            "# Component record: Battery\n\n"
            "Status: draft. Component key: `battery`.\n"
            "Class: `hisim.components.advanced_battery_bslib.Battery`. Kind: physics.\n"
            "Custom note with Unicode — °C, α, β — and trailing spaces!  \n\n"
            "## 2. Interface\n\n"
            f"{BlockMarkers.start('interface')}\nstale interface content\n{BlockMarkers.END}\n\n"
            "Hand-written interface prose that must stay identical byte-for-byte.\n\n"
            "## 3. Configuration\n\n"
            f"{BlockMarkers.start('configuration')}\nstale config content\n{BlockMarkers.END}\n\n"
            "Hand-written configuration prose.\n\n"
            "## 4. State\n\n"
            f"{BlockMarkers.start('state')}\nstale state content\n{BlockMarkers.END}\n\n"
            "## 5. Behaviour\n\nExact prose footer without trailing newline."
        )
        record_path.write_text(prose_header, encoding="utf-8", newline="\n")

        write_record(Battery, output_path=record_path)
        updated = record_path.read_text(encoding="utf-8")

        # Verify all prose segments outside the three generated markers are byte-identical
        def strip_generated(text: str) -> str:
            result = text
            for name in BlockMarkers.NAMES:
                start_marker = BlockMarkers.start(name)
                s_idx = result.index(start_marker) + len(start_marker)
                e_idx = result.index(BlockMarkers.END, s_idx)
                result = result[:s_idx] + "<BLOCK>" + result[e_idx:]
            return result

        assert strip_generated(updated) == strip_generated(prose_header)
        assert not check_record(record_path)

    @pytest.mark.parametrize(
        ("block_name", "old_fragment", "new_fragment"),
        [
            ("interface", "| `LoadingPowerInput` | LoadTypes.ELECTRICITY, Units.WATT | yes |", "| `LoadingPowerInput` | LoadTypes.ELECTRICITY, Units.WATT | no |"),
            ("configuration", "| `source_weight` | `int` | `1` | no |", "| `source_weight` | `int` | `99` | no |"),
            ("state", "| `state_of_charge` | `float` | - |", "| `state_of_charge` | `int` | - |"),
        ],
    )
    def test_check_fails_when_any_generated_cell_is_mutated(
        self,
        tmp_path: Path,
        block_name: str,
        old_fragment: str,
        new_fragment: str,
    ) -> None:
        """Mutating a single cell in interface, configuration or state fails ``check_record`` with diff and fix command."""
        record_path = tmp_path / "RECORD_Battery.md"
        write_record(Battery, output_path=record_path)
        mutated = record_path.read_text(encoding="utf-8").replace(old_fragment, new_fragment, 1)
        assert old_fragment != new_fragment
        record_path.write_text(mutated, encoding="utf-8", newline="\n")

        issues = check_record(record_path)
        assert len(issues) == 1
        assert f"generated '{block_name}' block is out of date" in issues[0].message
        assert "hisim component-record write hisim.components.advanced_battery_bslib.Battery" in issues[0].message
        assert "---" in issues[0].diff and "+++" in issues[0].diff

    def test_check_fails_on_missing_marker_unimportable_class_or_missing_header(self, tmp_path: Path) -> None:
        """Missing markers, missing Class header, or unimportable classes are reported clearly."""
        record_path = tmp_path / "RECORD_Battery.md"
        write_record(Battery, output_path=record_path)

        # Missing state marker
        broken_markers = record_path.read_text(encoding="utf-8").replace(BlockMarkers.start("state"), "<!-- removed -->")
        record_path.write_text(broken_markers, encoding="utf-8")
        marker_issues = check_record(record_path)
        assert any("block 'state'" in issue.message and "missing opening marker" in issue.message for issue in marker_issues)

        # Unimportable class in header
        bad_class = tmp_path / "RECORD_Missing.md"
        bad_class.write_text(
            "# Component record: Missing\n\nClass: `hisim.components.does_not_exist.Missing`. Kind: physics.\n",
            encoding="utf-8",
        )
        import_issues = check_record(bad_class)
        assert len(import_issues) == 1
        assert "cannot load class" in import_issues[0].message

        # Missing Class header
        no_header = tmp_path / "RECORD_NoHeader.md"
        no_header.write_text("# Component record: NoHeader\n\n## 1. Purpose\n", encoding="utf-8")
        header_issues = check_record(no_header)
        assert len(header_issues) == 1
        assert "missing 'Class:" in header_issues[0].message

        # Duplicate marker error on update_record_text
        _, blocks = render_blocks(Battery)
        dup_text = f"{BlockMarkers.start('interface')}\n{BlockMarkers.END}\n{BlockMarkers.start('interface')}\n{BlockMarkers.END}\n"
        with pytest.raises(ComponentRecordError, match="duplicate opening marker"):
            update_record_text(dup_text, blocks)

    def test_cli_write_and_check_round_trip(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """CLI ``write`` and ``check`` round-trip cleanly and exit 1/2 on drift or bad arguments."""
        record_path = tmp_path / "hisim" / "components" / "RECORD_Battery.md"

        assert main(["component-record", "write", "hisim.components.advanced_battery_bslib.Battery", "--out", str(record_path)]) == ExitCodes.OK
        assert str(record_path) in capsys.readouterr().out

        assert main(["component-record", "check", str(record_path)]) == ExitCodes.OK
        assert "1 component record(s) up to date" in capsys.readouterr().out

        assert main(["component-record", "check", "--root", str(tmp_path)]) == ExitCodes.OK
        capsys.readouterr()

        # Dotted class path target against committed repository record
        assert main(["component-record", "check", "hisim.components.advanced_battery_bslib.Battery"]) == ExitCodes.OK
        capsys.readouterr()

        # Mutate one cell and verify exit 1
        original_text = record_path.read_text(encoding="utf-8")
        mutated_text = original_text.replace("`'SG1'`", "`'BROKEN'`", 1)
        assert mutated_text != original_text
        record_path.write_text(mutated_text, encoding="utf-8", newline="\n")
        assert main(["component-record", "check", str(record_path)]) == ExitCodes.FILE_REJECTED
        stderr = capsys.readouterr().err
        assert "generated 'configuration' block is out of date" in stderr

        # Bad class path -> usage error (exit 2)
        assert main(["component-record", "write", "hisim.components.nowhere.Nothing"]) == ExitCodes.USAGE
        assert "cannot be imported" in capsys.readouterr().err

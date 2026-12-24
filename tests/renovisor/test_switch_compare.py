"""Unit tests of the temporary assembly-switch comparison harness ``scripts/renovisor_switch_compare.py``."""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from typing import Any, ClassVar, Tuple

import pytest

from hisim.energy_system.assemblies.twins import COMPOSED_TWINS, ComposedTwin
from hisim.renovisor.capabilities import Probe, ProbeKind, ProbeSet
from hisim.renovisor.verify.leaves import ABSENT
from scripts import renovisor_switch_compare as switch_compare

pytestmark = pytest.mark.base


class SwitchCase:
    """What the tests translate and rename."""

    #: The two-probe fixed subset used by the capability cache tests, kept small so the baseline dump stays fast.
    FIXED_PROBES: ClassVar[Tuple[Probe, ...]] = (
        Probe(
            name="field:building_config.general.construction_year=1990",
            kind=ProbeKind.FIELD,
            inventory={"building_config.general.construction_year": 1990},
            subject="home_inventory.building_config.general.construction_year",
            value=1990,
        ),
        Probe(
            name="field:building_config.general.tabula_building_type=TH",
            kind=ProbeKind.FIELD,
            inventory={"building_config.general.tabula_building_type": "TH"},
            subject="home_inventory.building_config.general.tabula_building_type",
            value="TH",
        ),
    )

    #: The household whose assembly addresses the tests rename to the twin's names.
    HEAT_PUMP_TWIN: ClassVar[ComposedTwin] = COMPOSED_TWINS["household_heatpump_building_sizer"]


@dataclasses.dataclass
class _FakeConfig:
    """A tiny config dataclass carrying component references, a port-name part and an absolute path."""

    component_id: str
    source_path: str
    priority: str


class TestRenameHelpers:
    """The rename table is applied to component configs, report targets and report subjects alike."""

    def test_base_file_names_reduce_to_the_composed_twins_stem(self) -> None:
        """Both sides of a family must select one rename map, while an unknown stem fails loudly."""
        assert switch_compare.twin_stem_of("household_heatpump_building_sizer.grouped.energy_system.yaml") == (
            "household_heatpump_building_sizer"
        )
        assert switch_compare.twin_stem_of("household_heatpump_building_sizer.composed.energy_system.yaml") == (
            "household_heatpump_building_sizer"
        )
        assert switch_compare.twin_stem_of("household_heatpump_building_sizer.energy_system.yaml") == (
            "household_heatpump_building_sizer"
        )
        assert switch_compare.rename_map_for("household_heatpump_building_sizer.composed.energy_system.yaml") == (
            SwitchCase.HEAT_PUMP_TWIN.rename
        )
        with pytest.raises(KeyError, match="no_such_household"):
            switch_compare.twin_stem_of("no_such_household.composed.energy_system.yaml")

    def test_component_names_and_config_strings_are_renamed_with_port_parts_and_repo_root(self) -> None:
        """Leaving an address in component_id, a port part or an absolute checkout path would make every probe differ."""
        mapping = SwitchCase.HEAT_PUMP_TWIN.rename
        config = _FakeConfig(
            component_id="heating-HeatPump",
            source_path=f"{switch_compare.SwitchSnapshot.REPO_ROOT}/hisim/inputs/weather.csv",
            priority="Priority for ElectricalInputPowerSHFromheating_HeatPump",
        )

        value = switch_compare._jsonable(config, mapping)  # pylint: disable=protected-access

        assert value["component_id"] == "MoreAdvancedHeatPumpHPLib"
        assert value["source_path"] == "<repo>/hisim/inputs/weather.csv"
        assert value["priority"] == "Priority for ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib"
        assert switch_compare.rename_target("heating-HeatPump.config.power_in_watt", mapping) == (
            "MoreAdvancedHeatPumpHPLib.config.power_in_watt"
        )
        assert switch_compare.rename_target("Building.config.facade_u_value_in_watt_per_m2_per_kelvin", mapping) == (
            "Building.config.facade_u_value_in_watt_per_m2_per_kelvin"
        )
        assert switch_compare.rename_target("the economic context the lifecycle engine evaluates", mapping) == (
            "the economic context the lifecycle engine evaluates"
        )

    def test_a_mapping_report_has_targets_and_subjects_renamed_without_mutating_the_input(self) -> None:
        """Missing a field target, measure target, subject list or replaces map would leave address deltas unexplained."""
        report: dict[str, Any] = {
            "translator": {
                "version": "6.0.0",
                "commit": "branch-commit",
                "hisim_commit": "branch-hisim",
                "request_schema_version": 2,
            },
            "base_file": "household_heatpump_building_sizer.composed.energy_system.yaml",
            "energy_system_file": "renovisor_hash.energy_system.yaml",
            "fields": [
                {"path": "house.heating.power", "status": "used", "target": "heating-HeatPump.config.power_in_watt"},
                {"path": "house.building.facade", "status": "used", "target": "Building.config.facade_u_value"},
            ],
            "measures": [
                {"id": "heating_system", "targets": ["heating-HeatPump.config.power_in_watt", "groups.foo.enabled"]}
            ],
            "subjects": {"heating-HeatPump": "heating_system", "envelope_facade": None},
            "unpriced_subjects": ["dhw-DHWStorage"],
            "costless_subjects": ["heating-HeatPump"],
            "subject_notes": {"heating-HeatPump": "note", "envelope_facade": "kept"},
            "replaces_subjects": {"heating-HeatPump": ["battery-battery-Battery", "envelope_facade"]},
        }
        original = copy.deepcopy(report)

        renamed = switch_compare.rename_report(report, SwitchCase.HEAT_PUMP_TWIN.rename)

        assert report == original
        assert renamed["base_file"] == "household_heatpump_building_sizer"
        assert "version" not in renamed["translator"] and "commit" not in renamed["translator"]
        assert "hisim_commit" not in renamed["translator"]
        assert renamed["translator"]["request_schema_version"] == 2
        assert [row["target"] for row in renamed["fields"]] == [
            "MoreAdvancedHeatPumpHPLib.config.power_in_watt",
            "Building.config.facade_u_value",
        ]
        assert renamed["measures"][0]["targets"] == [
            "MoreAdvancedHeatPumpHPLib.config.power_in_watt",
            "groups.foo.enabled",
        ]
        assert renamed["subjects"] == {"MoreAdvancedHeatPumpHPLib": "heating_system", "envelope_facade": None}
        assert renamed["unpriced_subjects"] == ["DHWStorage"]
        assert renamed["costless_subjects"] == ["MoreAdvancedHeatPumpHPLib"]
        assert renamed["subject_notes"] == {"MoreAdvancedHeatPumpHPLib": "note", "envelope_facade": "kept"}
        assert renamed["replaces_subjects"] == {
            "MoreAdvancedHeatPumpHPLib": ["Battery", "envelope_facade"]
        }

    def test_composed_report_targets_and_notes_rename_to_the_twin_report(self) -> None:
        """A compositor's base-file target and its note's component references must match the twin's report."""
        twin_target = "household_heatpump_building_sizer.grouped.energy_system.yaml"
        composed_target = "household_heatpump_building_sizer.composed.energy_system.yaml"
        twin_note = (
            "the supply the RADIATOR emitters need; MoreAdvancedHeatPumpHPLib.config.flow_temperature_in_celsius "
            "is written as max(T_dd, 52 °C)"
        )
        composed_note = twin_note.replace("MoreAdvancedHeatPumpHPLib", "heating-HeatPump")
        shared: dict[str, Any] = {
            "translator": {"version": "6.0.0", "commit": "abc", "hisim_commit": "def", "request_schema_version": 2},
            "energy_system_file": "renovisor_hash.energy_system.yaml",
            "measures": [
                {
                    "id": "heating_system",
                    "targets": ["heating-HeatPump.config.flow_temperature_in_celsius"],
                    "note": "component heating-HeatPump",
                    "options": [{"name": "type_of_system", "status": "used", "note": "heating-HeatPump is kept"}],
                }
            ],
            "subjects": {"heating-HeatPump": "heating_system"},
            "unpriced_subjects": [],
            "costless_subjects": [],
            "subject_notes": {"heating-HeatPump": "the heating-HeatPump component"},
            "replaces_subjects": {},
            "fields": [
                {"path": "house.heating.type", "status": "used", "target": "heating-HeatPump.type", "note": composed_note},
                {"path": "house.heating.distribution", "status": "used", "target": composed_target},
            ],
        }
        twin: dict[str, Any] = copy.deepcopy(shared)
        twin["base_file"] = twin_target
        twin["measures"][0]["targets"] = ["MoreAdvancedHeatPumpHPLib.config.flow_temperature_in_celsius"]
        twin["measures"][0]["note"] = "component MoreAdvancedHeatPumpHPLib"
        twin["measures"][0]["options"][0]["note"] = "MoreAdvancedHeatPumpHPLib is kept"
        twin["subjects"] = {"MoreAdvancedHeatPumpHPLib": "heating_system"}
        twin["subject_notes"] = {"MoreAdvancedHeatPumpHPLib": "the MoreAdvancedHeatPumpHPLib component"}
        twin["fields"] = [
            {"path": "house.heating.type", "status": "used", "target": "MoreAdvancedHeatPumpHPLib.type", "note": twin_note},
            {"path": "house.heating.distribution", "status": "used", "target": twin_target},
        ]
        composed = copy.deepcopy(shared)
        composed["base_file"] = composed_target

        renamed_twin = switch_compare.rename_report(twin, SwitchCase.HEAT_PUMP_TWIN.rename)
        renamed_composed = switch_compare.rename_report(composed, SwitchCase.HEAT_PUMP_TWIN.rename)

        assert renamed_composed == renamed_twin
        assert renamed_composed["fields"][1]["target"] == "household_heatpump_building_sizer"
        assert "heating-HeatPump" not in renamed_composed["fields"][0]["note"]
        assert "MoreAdvancedHeatPumpHPLib.config.flow_temperature_in_celsius" in renamed_composed["fields"][0]["note"]
        assert renamed_composed["measures"][0]["options"][0]["note"] == "MoreAdvancedHeatPumpHPLib is kept"
        assert renamed_composed["subject_notes"] == {"MoreAdvancedHeatPumpHPLib": "the MoreAdvancedHeatPumpHPLib component"}

    def test_capability_document_loses_hisim_targets_nested_and_build_stamps(self) -> None:
        """A remaining hisim_targets key or commit stamp would differ at the switch without being a behavior change."""
        body = {
            "engine": "hisim",
            "engine_version": "hisim-abc",
            "translator": {"version": "6.0.0", "commit": "abc", "hisim_commit": "def", "request_schema_version": 2},
            "measures": [
                {
                    "measure_id": "heating_system",
                    "hisim_targets": ["heating-HeatPump.config.power_in_watt"],
                    "options": [{"name": "x", "hisim_targets": ["y"]}],
                }
            ],
        }
        original = copy.deepcopy(body)

        stripped = switch_compare.without_hisim_targets(body)
        comparable = switch_compare.comparable_capability(body)

        assert body == original
        assert "hisim_targets" not in json.dumps(stripped)
        assert stripped["measures"][0]["options"] == [{"name": "x"}]
        assert "engine_version" not in comparable
        assert comparable["translator"] == {"request_schema_version": 2}
        assert comparable["measures"][0]["measure_id"] == "heating_system"


class TestDiffHelpers:
    """Flattening keys lists by their identity, and expected patterns separate known from unknown differences."""

    def test_flatten_keys_a_list_by_its_path_and_diff_reports_only_changed_leaves(self) -> None:
        """Treating a report's fields list as one leaf or by index would hide a changed field or renumber all later ones."""
        before = {
            "probes": {
                "p": {
                    "mapping_report": {
                        "fields": [
                            {"path": "a", "status": "used", "value": 1},
                            {"path": "b", "status": "used", "value": 2},
                        ],
                        "subjects": {"heating-HeatPump": "heating_system"},
                    }
                }
            }
        }
        after = copy.deepcopy(before)
        after["probes"]["p"]["mapping_report"]["fields"] = [
            {"path": "new", "status": "used", "value": 0},
            {"path": "a", "status": "used", "value": 1},
            {"path": "b", "status": "used", "value": 3},
        ]

        changes = switch_compare.diff_snapshots(before, after)

        assert [change.path for change in changes] == [
            "probes.p.mapping_report.fields[path=b].value",
            "probes.p.mapping_report.fields[path=new].status",
            "probes.p.mapping_report.fields[path=new].value",
        ]
        assert [(change.before, change.after) for change in changes] == [
            (2, 3),
            (ABSENT, "used"),
            (ABSENT, 0),
        ]

    def test_expected_patterns_classify_differences_and_the_table_is_empty_for_the_baseline(self) -> None:
        """A non-empty expected table before the switch would silently absorb a regression, and a pattern must actually match."""
        assert not dict(switch_compare.SwitchSnapshot.EXPECTED_DIFFERENCES)
        before = {"probes": {"p": {"cells": {"req": "as_expected"}}}}
        after = {"probes": {"p": {"cells": {"req": "failed"}}}}
        changes = switch_compare.diff_snapshots(before, after)

        assert len(changes) == 1
        assert switch_compare.expected_reason(changes[0].path, {}) is None
        assert switch_compare.expected_reason(
            changes[0].path, {"probes.p.cells.*": "intentional cell change"}
        ) == "intentional cell change"
        expected, unexpected = switch_compare.split_differences(
            changes, {"probes.p.cells.*": "intentional cell change"}
        )
        assert len(expected) == 1 and not unexpected
        _, still_unexpected = switch_compare.split_differences(changes, {"other.*": "does not match"})
        assert len(still_unexpected) == 1
        bracket_path = "probes.p.mapping_report.fields[path=house.heating.power].target"
        assert switch_compare.expected_reason(bracket_path, {bracket_path: "renamed"}) == "renamed"
        assert switch_compare.expected_reason(
            bracket_path.replace("[", "X").replace("]", "Y"), {bracket_path: "renamed"}
        ) is None
        report = switch_compare.compare_snapshots(before, after)
        assert not report["expected"] and len(report["unexpected"]) == 1
        assert not switch_compare.compare_snapshots(before, before)["differences"]


class TestBaselineSnapshot:
    """One real translation pass dumps every section and compares empty against itself."""

    @pytest.fixture(scope="module", name="baseline_snapshot")
    def fixture_baseline_snapshot(self) -> dict[str, Any]:
        """Capture the fixed two-probe subset once."""
        return switch_compare.capture_snapshot(SwitchCase.FIXED_PROBES)

    def test_the_snapshot_carries_probes_bases_cells_mapping_and_capability(
        self, baseline_snapshot: dict[str, Any]
    ) -> None:
        """A missing section would let the proof silently skip components, report renames, cells or capability."""
        probe_name = SwitchCase.FIXED_PROBES[0].name
        row = baseline_snapshot["probes"][probe_name]
        assert baseline_snapshot["version"] == switch_compare.SwitchSnapshot.VERSION
        assert set(baseline_snapshot) == {"version", "probes", "bases", "capability"}
        assert row["outcome"] == "translated"
        assert row["base_file"] == "household_gas_building_sizer"
        gas_members = COMPOSED_TWINS["household_gas_building_sizer"].rename
        assert not any(member in row["components"] for member in gas_members)
        assert "CondensingGasBoiler" in row["components"]
        assert row["components"]["CondensingGasBoiler"]["class"] == "GenericBoiler"
        assert row["components"]["CondensingGasBoiler"]["config"]["component_id"]["name"] == "CondensingGasBoiler"
        assert row["components"]["CondensingGasBoiler"]["config"]["boiler_type"] == "CONVENTIONAL"
        assert row["components"]["Building"]["class"] == "Building"
        assert row["components"]["Building"]["config"]["facade_u_value_in_watt_per_m2_per_kelvin"] > 0
        assert str(switch_compare.SwitchSnapshot.REPO_ROOT) not in json.dumps(row["components"])
        assert row["cells"] == {"req": "as_expected", "map": "as_expected", "sys": "as_expected"}
        assert row["mapping_report"]["fields"]
        assert set(baseline_snapshot["bases"]) == {"anchor"}
        base = baseline_snapshot["bases"]["anchor"]
        assert base["outcome"] == "translated"
        assert base["base_file"] == "household_gas_building_sizer"
        assert base["components"]["Building"]["class"] == "Building"
        assert base["mapping_report"]["fields"]
        assert "cells" not in base
        assert "hisim_targets" not in json.dumps(baseline_snapshot["capability"])
        assert "version" not in baseline_snapshot["capability"]["translator"]

    def test_capturing_the_same_probes_twice_is_identical(self, baseline_snapshot: dict[str, Any]) -> None:
        """A snapshot must be deterministic, so two captures of the same probes have no diff at all."""
        second = switch_compare.capture_snapshot(SwitchCase.FIXED_PROBES)

        assert not switch_compare.diff_snapshots(baseline_snapshot, second)
        assert json.dumps(second, sort_keys=True) == json.dumps(baseline_snapshot, sort_keys=True)

    def test_a_refused_probe_subset_is_dumped_without_full_run_assertions(self) -> None:
        """A valid subset with no field entries must still snapshot its refusal instead of crashing."""
        refused = next(probe for probe in ProbeSet.build() if probe.name == "field:location.country_code=ES")

        snapshot = switch_compare.capture_snapshot([refused])

        assert set(snapshot["probes"]) == {refused.name}
        row = snapshot["probes"][refused.name]
        assert row["outcome"] == "refused"
        assert row["refusal"]["by"] == "semantic_check"
        assert [problem["code"] for problem in row["refusal"]["problems"]] == ["location.country.unsupported"]
        # The Spanish probe states a region, so its base is a request of its own and not the anchor.
        assert [(name.partition(":")[0], base["outcome"]) for name, base in snapshot["bases"].items()] == [("base", "translated")]
        assert "hisim_targets" not in json.dumps(snapshot["capability"])

    def test_baseline_compare_is_empty_and_cli_dump_compare_roundtrips(
        self, baseline_snapshot: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The baseline is one side against itself: zero differences, exit 0, and a real delta exits 1."""
        assert not switch_compare.compare_snapshots(baseline_snapshot, baseline_snapshot)["differences"]
        monkeypatch.setattr(
            switch_compare,
            "capture_snapshot",
            lambda probes, base_files_directory: baseline_snapshot,
        )
        dumped = tmp_path / "baseline.json"
        assert switch_compare.main(["dump", "--out", str(dumped)]) == 0
        assert json.loads(dumped.read_text(encoding="utf-8")) == baseline_snapshot
        assert switch_compare.main(["compare", str(dumped), str(dumped)]) == 0
        changed = copy.deepcopy(baseline_snapshot)
        probe_name = SwitchCase.FIXED_PROBES[0].name
        changed["probes"][probe_name]["cells"]["req"] = "failed"
        changed_path = tmp_path / "changed.json"
        changed_path.write_text(json.dumps(changed), encoding="utf-8")
        assert switch_compare.main(["compare", str(dumped), str(changed_path)]) == 1

    def test_cli_dump_forwards_probes_and_base_files_and_compare_writes_out(
        self, baseline_snapshot: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The CLI must pass its selectors and directory through, and ``compare --out`` must write the report."""
        calls: list[tuple[Any, Any]] = []

        def record_capture(probes: Any = None, base_files_directory: Any = None) -> dict[str, Any]:
            names = None if probes is None else [probe.name for probe in probes]
            calls.append((names, base_files_directory))
            return baseline_snapshot

        monkeypatch.setattr(switch_compare, "capture_snapshot", record_capture)
        selected = ProbeSet.build()[:2]
        selected_names = [probe.name for probe in selected]
        dumped = tmp_path / "subset.json"
        base_files = tmp_path / "energy_systems"
        assert switch_compare.main(
            [
                "dump",
                "--out",
                str(dumped),
                "--base-files",
                str(base_files),
                "--probes",
                *selected_names,
            ]
        ) == 0

        assert calls == [(selected_names, base_files)]
        assert json.loads(dumped.read_text(encoding="utf-8")) == baseline_snapshot

        changed = copy.deepcopy(baseline_snapshot)
        changed["probes"][SwitchCase.FIXED_PROBES[0].name]["cells"]["req"] = "failed"
        changed_path = tmp_path / "changed.json"
        changed_path.write_text(json.dumps(changed), encoding="utf-8")
        report_path = tmp_path / "diff.json"

        assert switch_compare.main(["compare", str(dumped), str(changed_path), "--out", str(report_path)]) == 1

        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["expected"] == []
        assert [row["path"] for row in report["unexpected"]] == [
            f"probes.{SwitchCase.FIXED_PROBES[0].name}.cells.req"
        ]

        empty_report_path = tmp_path / "empty.json"
        assert switch_compare.main(["compare", str(dumped), str(dumped), "--out", str(empty_report_path)]) == 0
        assert json.loads(empty_report_path.read_text(encoding="utf-8")) == {
            "differences": [],
            "expected": [],
            "unexpected": [],
        }

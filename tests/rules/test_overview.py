"""Tests of the ``hisim setup-rules`` commands: the generated overview and the check of one file.

The overview is printed from the registry it is handed, so the tests hand it sample rules and compare the output
with what those rules declare, not with a committed page. The command line itself is driven through ``main`` on the
registry of the package.
"""

import io
import json
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar

import pytest
from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.cli import build_parser, main
from hisim.cli_exit import ExitCodes
from hisim.cli_setup_rules import SetupRuleCommands
from hisim.component import PhysicsComponent, SingleTimeStepValues
from hisim.component_system import BuiltSystem
from hisim.config import ComponentID, ConfigBase, preset
from hisim.contracts.setup_kind import SetupKind
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.executor import run_energy_system
from hisim.energy_system.rules import ALL_RULES
from hisim.energy_system.rules.subjects import LoadedDocument
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import SetupRuleViolation
from hisim.simulationparameters import SimulationParameters
from tests.assemblies.helpers import EMPTY_CONTRACT, Library, Mocks
from tests.assemblies.mock_components import MockComponent
from tests.rules.sample_rules import Finding, SampleRules

pytestmark = pytest.mark.base


class Overview:
    """Sample rules with waivers and requirements, and a way to run one command on them."""

    #: The reason the sample energy-port rule gives for each kind it waives.
    WAIVERS = MappingProxyType({SetupKind.DEMO: "a demo may run an occupancy without a building", SetupKind.PLANT: "a plant has no heated zone"})

    @classmethod
    def registry(cls) -> SetupRuleRegistry:
        """Return a registry of three sample rules: one waived for two kinds, one that requires it, one that only logs."""
        return SetupRuleRegistry(
            [
                SampleRules.rule("EP-06", "room-heat-needs-receiver", waived_for=cls.WAIVERS, requires=frozenset({"EP-05"})),
                SampleRules.rule("EP-05", "input-port-pairs"),
                SampleRules.rule("EF-34", "unconsumed-source", subject=LoadedDocument, enforced=False),
            ]
        )

    @classmethod
    def run(cls, words: list, registry: SetupRuleRegistry) -> tuple:
        """Run one ``setup-rules`` command on a registry and return its exit code, output and error output."""
        arguments = build_parser().parse_args(["setup-rules"] + words)
        out, error = io.StringIO(), io.StringIO()
        commands = SetupRuleCommands(registry)
        verb = {"list": commands.list, "waivers": commands.waivers, "show": commands.show, "check": commands.check}[arguments.verb]
        return verb(arguments, out, error), out.getvalue(), error.getvalue()


@dataclass_json
@dataclass
class PreparedProbeConfig(ConfigBase):
    """Configuration of the probe whose input becomes mandatory only when the calculation is prepared."""

    MAIN_CLASS: ClassVar[str] = f"{__name__}.PreparedProbe"

    component_id: ComponentID

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "PreparedProbeConfig":
        """Build the probe under this name."""
        return cls(component_id=ComponentID(name=name))


class PreparedProbe(MockComponent, PhysicsComponent):
    """A physics probe that marks its input mandatory in ``prepare_calculation``, as a boiler controller does."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: PreparedProbeConfig) -> None:
        """Build the probe with one optional input and one output."""
        super().__init__(my_simulation_parameters, config)
        self.input_port("Unfed", lt.LoadTypes.ANY, lt.Units.ANY, mandatory=False)
        self.output_port("Value", lt.LoadTypes.ANY, lt.Units.ANY)

    def i_prepare_simulation(self) -> None:
        """Make the input mandatory once the wiring is known, before the first step."""
        self.ports_in["Unfed"].is_mandatory = True

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Publish a constant value."""
        self.set(stsv, "Value", 1.0)


def test_list_prints_every_rule_once_in_code_order_with_its_declarations_and_waivers() -> None:
    """Catches an overview that drops a rule, a waiver or its reason, or disagrees with what the rule declares."""
    code, out, _ = Overview.run(["list"], Overview.registry())

    assert code == ExitCodes.OK
    assert out.splitlines() == [
        "EF-34 unconsumed-source  family=tests.rules.sample_rules stage=load nature=? enforced=no (logged) requires=-",
        "EP-05 input-port-pairs  family=tests.rules.sample_rules stage=build nature=? enforced=yes requires=-",
        "EP-06 room-heat-needs-receiver  family=tests.rules.sample_rules stage=build nature=? enforced=yes requires=EP-05",
        "    waived for demo: a demo may run an occupancy without a building",
        "    waived for plant: a plant has no heated zone",
    ]


def test_waivers_groups_every_waiver_by_kind() -> None:
    """Catches a waiver listed under the wrong kind, or a kind left out of the overview."""
    _, out, _ = Overview.run(["waivers"], Overview.registry())
    _, demo_only, _ = Overview.run(["waivers", "--kind", "demo"], Overview.registry())

    assert out.splitlines() == [
        "demo: 1 rule waived",
        "    EP-06 room-heat-needs-receiver: a demo may run an occupancy without a building",
        "residential: 0 rules waived",
        "commercial: 0 rules waived",
        "plant: 1 rule waived",
        "    EP-06 room-heat-needs-receiver: a plant has no heated zone",
    ]
    assert demo_only.splitlines() == out.splitlines()[:2]


def test_show_prints_the_same_rule_by_code_and_by_name_with_its_docstring() -> None:
    """Catches ``show`` resolving a name to another rule, or leaving out the fix every refusal points to."""
    _, by_code, _ = Overview.run(["show", "EP-06"], Overview.registry())
    _, by_name, _ = Overview.run(["show", "room-heat-needs-receiver"], Overview.registry())
    code, _, error = Overview.run(["show", "EP-99"], Overview.registry())

    assert by_code == by_name
    assert by_code.startswith("EP-06 room-heat-needs-receiver")
    assert "waived for plant: a plant has no heated zone" in by_code
    assert "How to fix: change the test." in by_code
    assert code == ExitCodes.USAGE and "no setup rule has the code or name 'EP-99'" in error


def test_check_prints_both_faults_as_text_and_as_json_and_exits_non_zero(tmp_path: Path) -> None:
    """Catches a check that reports only the first fault, loses the JSON fields, or exits zero on a refused file."""
    fixture = tmp_path / "two_faults.energy_system.yaml"
    fixture.write_text(
        "schema_version: 6\nname: two faults\nsetup_kind: demo\ncomponents:\n"
        "  weather:\n    class: hisim.components.weather.Weather\n    preset: aachen\n",
        encoding="utf-8",
    )
    registry = SetupRuleRegistry(
        [
            SampleRules.rule("EF-05", "first-file-rule", subject=LoadedDocument, findings=[Finding("first", key_path=("components", "weather"))]),
            SampleRules.rule("EF-06", "second-file-rule", subject=LoadedDocument, findings=[Finding("second", component="weather")]),
            SampleRules.rule("EP-01", "never-reached", subject=BuiltSystem, findings=[Finding("built")]),
        ]
    )

    code, text, _ = Overview.run(["check", str(fixture)], registry)
    json_code, printed, _ = Overview.run(["check", str(fixture), "--format", "json"], registry)

    assert code == json_code == ExitCodes.FILE_REJECTED
    assert text.splitlines() == [
        "load rules on the LoadedDocument (demo): 2 faults",
        "  - EF-05 first-file-rule [key_path=components.weather]: first; see: hisim setup-rules show EF-05",
        "  - EF-06 second-file-rule [component=weather]: second; see: hisim setup-rules show EF-06",
    ]
    report = json.loads(printed)
    assert report["kind"] == "demo" and len(report["stages"]) == 1
    assert [fault["code"] for fault in report["stages"][0]["faults"]] == ["EF-05", "EF-06"]
    assert report["stages"][0]["faults"][0]["key_path"] == ["components", "weather"]
    assert report["stages"][0]["faults"][1]["component"] == "weather"


def test_check_builds_a_clean_file_and_runs_every_build_subject() -> None:
    """Catches a check that stops after the load rules, or fails a file every run accepts."""
    twin = Path(__file__).resolve().parents[2] / "energy_systems" / "simple_system_setup_one.energy_system.yaml"

    code, out, _ = Overview.run(["check", str(twin)], SetupRuleRegistry([]))

    assert code == ExitCodes.OK
    assert out.splitlines() == [
        "load rules on the LoadedDocument (demo): no fault",
        "build rules on the BoundDocument (demo): no fault",
        "build rules on the ConfiguredDocument (demo): no fault",
        "build rules on the BuiltDocument (demo): no fault",
        "build rules on the AddedSystem (demo): no fault",
        "build rules on the BuiltSystem (demo): no fault",
    ]


def test_check_and_a_run_report_the_same_fault_after_preparing_the_calculation(tmp_path: Path) -> None:
    """Catches a check that runs the built-system rules before ``prepare_calculation``, as a run does not."""
    fixture = tmp_path / "prepared.energy_system.yaml"
    fixture.write_text(
        "schema_version: 6\nname: prepared probe\nsetup_kind: demo\ncomponents:\n"
        f"  Probe:\n    class: {__name__}.PreparedProbe\n    preset: standard\n",
        encoding="utf-8",
    )

    code, printed, _ = Overview.run(["check", str(fixture), "--format", "json"], SetupRuleRegistry.from_catalogue(ALL_RULES))
    report = json.loads(printed)
    run_parameters = Path(__file__).resolve().parents[2] / "simulation_parameters" / "one_day_15min_export.simulation.yaml"
    with pytest.raises(SetupRuleViolation) as refusal:
        run_energy_system(fixture, run_parameters, result_directory=str(tmp_path / "results"))

    assert code == ExitCodes.FILE_REJECTED
    assert report["stages"][-1]["subject"] == "BuiltSystem"
    assert report["stages"][-1]["faults"] == [fault.to_dict() for fault in refusal.value.faults]
    assert [fault["code"] for fault in report["stages"][-1]["faults"]] == ["CB-06"]


def test_check_and_a_run_report_the_same_import_fault_with_its_file_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a check that passes no source line index, so its import fault lacks the file line a run prints."""
    library = Library(tmp_path)
    library.add(
        "test/self_output",
        f"""\
        schema_version: 6
        kind: assembly
        name: test/self_output
        components:
          Heater:
            class: {Mocks.CLASSES}.MockHeater
            preset: standard
            inputs:
              - {{input: Signal, from: Heater.NoSuchOutput}}
        {EMPTY_CONTRACT}""",
    )
    monkeypatch.setenv(AssemblyResolver.ENVIRONMENT_VARIABLE, str(library.directory))
    fixture = tmp_path / "imported_fault.energy_system.yaml"
    fixture.write_text(
        "schema_version: 6\nname: imported fault\nsetup_kind: demo\ncomponents:\n"
        "  Weather:\n    class: tests.assemblies.mock_components.MockWeather\n    preset: standard\n"
        "imports:\n  bad:\n    assembly: test/self_output\n",
        encoding="utf-8",
    )

    code, printed, _ = Overview.run(["check", str(fixture), "--format", "json"], SetupRuleRegistry.from_catalogue(ALL_RULES))
    report = json.loads(printed)
    run_parameters = Path(__file__).resolve().parents[2] / "simulation_parameters" / "one_day_15min_export.simulation.yaml"
    with pytest.raises(SetupRuleViolation) as refusal:
        run_energy_system(fixture, run_parameters, result_directory=str(tmp_path / "results"))

    fault = report["stages"][-1]["faults"][0]
    assert code == ExitCodes.FILE_REJECTED
    assert fault == refusal.value.faults[0].to_dict()
    assert "imported_fault.energy_system.yaml:9 → test/self_output.assembly.yaml:5" in fault["message"]


def test_check_and_a_run_report_the_same_metadata_fault_on_a_plain_file(tmp_path: Path) -> None:
    """Catches a check whose load stage diverges from a plain run on a file carrying a ``metadata:`` block (EF-09)."""
    fixture = tmp_path / "with_metadata.energy_system.yaml"
    fixture.write_text(
        "schema_version: 6\nname: recorded file\nsetup_kind: demo\n"
        "metadata:\n  hisim_version: 0.0.0\n  git_commit: abcdef123\n"
        "  source_energy_system: example.yaml\n  source_simulation_parameters: params.yaml\n"
        "components:\n  Weather:\n    class: tests.assemblies.mock_components.MockWeather\n    preset: standard\n",
        encoding="utf-8",
    )

    code, printed, _ = Overview.run(["check", str(fixture), "--format", "json"], SetupRuleRegistry.from_catalogue(ALL_RULES))
    report = json.loads(printed)
    run_parameters = Path(__file__).resolve().parents[2] / "simulation_parameters" / "one_day_15min_export.simulation.yaml"
    with pytest.raises(SetupRuleViolation) as refusal:
        run_energy_system(fixture, run_parameters, result_directory=str(tmp_path / "results"))

    assert code == ExitCodes.FILE_REJECTED
    assert report["stages"][0]["faults"] == [fault.to_dict() for fault in refusal.value.faults]
    assert [fault["code"] for fault in report["stages"][0]["faults"]] == ["EF-09"]


def test_check_and_a_run_refuse_an_invalid_entry_in_a_disabled_group(tmp_path: Path) -> None:
    """Catches ``hisim setup-rules check`` skipping declared LOAD rules before group expansion."""
    fixture = tmp_path / "disabled_fault.energy_system.yaml"
    fixture.write_text(
        "schema_version: 6\nname: disabled fault\nsetup_kind: demo\n"
        "components:\n"
        "  weather:\n"
        "    class: tests.assemblies.mock_components.MockWeather\n"
        "    preset: standard\n"
        "groups:\n"
        "  optional_pv:\n"
        "    enabled: false\n"
        "    components:\n"
        "      pv:\n"
        "        class: tests.assemblies.mock_components.MockWeather\n"
        "        preset: standard\n"
        "        constructor:\n"
        "          get_default: {}\n",
        encoding="utf-8",
    )

    load_code, load_out, _ = Overview.run(
        ["check", str(fixture), "--stage", "load", "--format", "json"], SetupRuleRegistry.from_catalogue(ALL_RULES)
    )
    build_code, build_out, _ = Overview.run(
        ["check", str(fixture), "--format", "json"], SetupRuleRegistry.from_catalogue(ALL_RULES)
    )
    load_report = json.loads(load_out)
    build_report = json.loads(build_out)

    assert load_code == ExitCodes.FILE_REJECTED
    assert build_code == ExitCodes.FILE_REJECTED
    assert len(load_report["stages"]) == 1
    assert len(build_report["stages"]) == 1
    assert [fault["code"] for fault in load_report["stages"][0]["faults"]] == ["EF-11"]
    assert build_report["stages"][0]["faults"] == load_report["stages"][0]["faults"]


def test_the_command_line_answers_from_the_package_registry(capsys: pytest.CaptureFixture[str]) -> None:
    """Catches the noun or a verb missing from the command line, or a list that leaves out the rules of one of the two packages."""
    assert main(["setup-rules", "list"]) == ExitCodes.OK
    listed = capsys.readouterr().out
    assert main(["setup-rules", "waivers", "--kind", "plant"]) == ExitCodes.OK

    assert [line.split()[0] for line in listed.splitlines() if not line.startswith(" ")] == [rule.CODE for rule in ALL_RULES.rules]
    assert "plant: " in capsys.readouterr().out

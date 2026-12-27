"""Tests of the generated tables of the component records and of ``hisim component-record write`` and ``check``."""

from __future__ import annotations

import collections
import dataclasses
import enum
import re
from pathlib import Path
from typing import ClassVar, Dict, Iterator, List, NamedTuple, Set, Type

import pytest

from hisim.cli import main
from hisim.cli_exit import ExitCodes
from hisim.component import Component, ComponentInput, PhysicsComponent
from hisim.component_record import ComponentProbes, ComponentRecord, ComponentRecordError, ConfigurationTable, InterfaceTables, Markdown, StateTable
from hisim.components.advanced_battery_bslib import Battery, BatteryConfig
from hisim.components.controller_l1_battery import BatteryController
from hisim.components.electricity_meter import ElectricityMeter
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.simple_water_storage import SimpleWaterStorage
from hisim.components.sumbuilder import SumBuilderForTwoInputs
from hisim.components.weather import Weather
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.config.introspection import describe_config
from hisim.loadtypes import LoadTypes, Units
from hisim.simulationparameters import SimulationParameters
from scripts.check_criteria import CriteriaCheck
from tests.component_sweep import ComponentSweep

pytestmark = pytest.mark.base


class Mode(enum.Enum):
    """What decides about the port ``ModeOnly`` of :class:`ConditionalComponent`."""

    PLAIN = "plain"
    RICH = "rich"


@dataclasses.dataclass
class ConditionalConfig(ConfigBase):
    """The settings of :class:`ConditionalComponent`; a pump needs a pump power."""

    MAIN_CLASS = "tests.test_component_record.ConditionalComponent"
    component_id: ComponentID
    mode: Mode = Mode.PLAIN
    layers: int = 1
    has_pump: bool = False
    pump_power_in_watt: float = 0.0

    def __post_init__(self) -> None:
        """Refuse a pump without power."""
        if self.has_pump and not self.pump_power_in_watt:
            raise ValueError("a pump needs a power")

    @preset
    @classmethod
    def preset_plain(cls, name: str) -> ConditionalConfig:
        """Return the default values."""
        return cls(component_id=ComponentID(name))


class InnerState(NamedTuple):
    """A state record inside another."""

    is_on: bool


@dataclasses.dataclass
class OuterState:
    """The state record of :class:`ConditionalComponent`."""

    temperature_in_celsius: float
    inner: InnerState


class ConditionalComponent(PhysicsComponent):
    """Declares one port always, one by mode, one per layer and one with a pump."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: ConditionalConfig) -> None:
        """Declare the ports."""
        super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
        self.state = OuterState(20.0, InnerState(False))
        self.add_input(self.component_name, "Always", LoadTypes.ANY, Units.ANY, config.mode is Mode.RICH)
        names = [f"Layer{number}" for number in range(1, config.layers + 1)]
        names += ["ModeOnly"] if config.mode is Mode.RICH else []
        names += ["PumpOnly"] if config.has_pump else []
        for name in names:
            self.add_output(self.component_name, name, LoadTypes.ANY, Units.ANY, output_description=name)


class Tables:
    """Reads the port rows of an interface block."""

    #: The classes that need data no neutral value stands for: a charging station, a file, a tariff; and an abstract class.
    NOT_BUILT: ClassVar[Set[str]] = {"L1Controller", "CSVLoader", "TariffProvider", "SimpleWaterStorage"}
    #: The two settings the heat distribution accepts only together.
    FURTHER: ClassVar[Dict[Type[Component], List[str]]] = {
        HeatDistribution: ["{position_hot_water_storage_in_system: SERIES, pumps_the_distribution_loop: false}"],
    }

    @staticmethod
    def rows(block: str, section: str) -> Dict[str, str]:
        """Return the rows of the section ``Inputs`` or ``Outputs`` by port name."""
        lines = block.partition(f"### {section}\n")[2].partition("###")[0].splitlines()
        return {line.split("`")[1]: line for line in lines if line.startswith("| `")}

    @classmethod
    def interface(cls, component_class: Type[Component], *further: str) -> str:
        """Return the interface block of a class."""
        return ComponentRecord.blocks(component_class, further)["interface"]


@pytest.fixture(name="record_path")
def fixture_record_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Yield the path the battery's record gets in an otherwise empty repository."""
    (tmp_path / "hisim").mkdir()
    path = tmp_path / "hisim" / "RECORD_Battery.md"
    monkeypatch.setattr(ComponentRecord, "REPOSITORY", tmp_path)
    monkeypatch.setattr(ComponentRecord, "path_of", staticmethod(lambda _: path))
    yield path


def test_every_port_of_every_built_component_is_in_its_table() -> None:
    """A port a component of the package has under any configuration it ships stands in the table as it is declared."""
    components: Dict[Type[Component], List[Component]] = collections.defaultdict(list)
    for built in ComponentSweep.built_components(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)):
        components[built.component_class].append(built.component)
    faults = []
    for component_class in ComponentSweep.component_classes():
        try:
            block = Tables.interface(component_class, *Tables.FURTHER.get(component_class, []))
        except ComponentRecordError:
            assert component_class.__name__ in Tables.NOT_BUILT
            continue
        for component in components[component_class]:
            for section, channels in (("Inputs", component.inputs), ("Outputs", component.outputs)):
                rows = Tables.rows(block, section)
                for channel in channels:
                    row = rows.get(channel.field_name, "")
                    load_type = channel.loadtype if isinstance(channel, ComponentInput) else channel.load_type
                    expected = [InterfaceTables.energy(channel) or "none"]
                    expected += [] if "as `" in row else [f"LoadTypes.{load_type.name}", f"Units.{channel.unit.name}"]
                    faults += [f"{component_class.__name__}.{channel.field_name}: {text}" for text in expected if text not in row]
    assert not faults


def test_a_port_is_listed_with_the_setting_it_depends_on() -> None:
    """An enumeration and a whole number each explain the ports they add, and a cell that changes names its reason."""
    block = Tables.interface(ConditionalComponent)
    inputs, outputs = Tables.rows(block, "Inputs"), Tables.rows(block, "Outputs")
    assert "yes (`mode` = RICH)" in inputs["Always"] and "no (`mode` = PLAIN)" in inputs["Always"]
    assert outputs["ModeOnly"].endswith("| `mode` = RICH |")
    assert outputs["Layer1"].endswith("|  |")
    assert outputs["Layer8"].endswith("| `layers` = 8, 9 |")


def test_a_refused_value_is_named_and_a_further_configuration_shows_what_it_adds() -> None:
    """The pump's port needs two settings at once: the block says the flag was refused, or lists the port if both are given."""
    alone = Tables.interface(ConditionalComponent)
    assert "PumpOnly" not in alone and "`has_pump` = True." in alone
    together = Tables.interface(ConditionalComponent, "{has_pump: true, pump_power_in_watt: 50.0}")
    assert Tables.rows(together, "Outputs")["PumpOnly"].endswith("| `has_pump` = True |")
    assert "refuses" not in together


@pytest.mark.parametrize("written", ["{has_a_pump: true}", "{mode: LOUD}", "has_pump"])
def test_a_further_configuration_that_does_not_fit_the_class_is_refused(written: str) -> None:
    """An unknown field, an unknown value and a text that is no mapping are refused."""
    with pytest.raises(ComponentRecordError):
        ComponentProbes(ConditionalComponent, [written])


def test_the_brine_ports_of_the_heat_pump_come_from_a_further_configuration() -> None:
    """A brine heat pump needs four settings at once, given by their names in the file format."""
    further = (
        "{group_id: 2, fluid_primary_side: brine, specific_heat_capacity_of_primary_fluid: 3800.0, "
        "electrical_input_power_brine_pump_in_watt: 100.0}"
    )
    rows = Tables.rows(Tables.interface(MoreAdvancedHeatPumpHPLib, further), "Outputs")
    assert "`group_id` = 2, 5" in rows["BrineTemperaturePrimaryIn"]
    assert "`with_domestic_hot_water_preparation` = True" in rows["ThermalOutputPowerDHW"]


def test_a_class_without_configuration_is_refused() -> None:
    """The abstract storage names no configuration class."""
    with pytest.raises(ComponentRecordError, match="names no configuration class"):
        ComponentProbes(SimpleWaterStorage)


def test_a_carrier_taken_from_a_setting_is_named_once() -> None:
    """A port that takes its load type from a setting names the setting instead of every load type."""
    assert "| as `loadtype`, as `unit` |" in Tables.interface(SumBuilderForTwoInputs)


def test_loops_exchange_and_channels_have_their_sections() -> None:
    """The boiler's hot-water loop, the meter's exchange with the grid and its channels are listed."""
    assert re.search(r"### Fluid loops\n[^#]*\| `dhw` \|", Tables.interface(GenericBoiler))
    meter = Tables.interface(ElectricityMeter)
    assert "### Metered exchange" in meter and "### Dynamic channels" in meter


def test_every_sizing_fact_gets_a_value() -> None:
    """The neutral facts cover the whole sizing context, so a new fact needs no entry in the generator."""
    context = ComponentProbes.sizing_context(BatteryConfig, LoadTypes.GAS)
    assert all(getattr(context, field.name) is not None for field in dataclasses.fields(context))
    assert isinstance(context.pv_peak_power_in_watt, tuple)


def test_the_single_changes_of_a_configuration() -> None:
    """A flag is turned over, an enumeration takes its other members, a number its other values; a power stays."""
    changes = list(ComponentProbes.changes(ConditionalConfig.preset_plain("Probe")))
    assert ("mode", Mode.RICH) in changes and ("has_pump", True) in changes and ("layers", 9) in changes
    assert ("mode", Mode.PLAIN) not in changes and ("layers", 1) not in changes
    assert "pump_power_in_watt" not in dict(changes)


def test_the_presets_are_described_by_what_they_change() -> None:
    """A preset names the fields it sets; one that sets none says so."""
    presets = {found.name: ConfigurationTable.preset(found) for found in describe_config(GenericBoilerConfig).presets}
    assert any("sets `energy_carrier` = `OIL`" in text for text in presets.values())
    plain = describe_config(ConditionalConfig).presets[0]
    assert ConfigurationTable.preset(plain) == "`plain` (canonical): the defaults of the table."


def test_a_path_in_a_table_does_not_name_the_machine() -> None:
    """A preset that names a file of the package shows it relative to the repository."""
    block = ComponentRecord.blocks(Weather)["configuration"]
    assert "`'hisim/inputs/weather" in block and str(ComponentRecord.REPOSITORY) not in block


def test_the_fields_of_a_nested_state_record_are_listed() -> None:
    """A record inside the state record is followed by its own fields; a type that is no record has none."""
    assert list(StateTable.fields(OuterState)) == [
        ("temperature_in_celsius", "float"),
        ("inner", "InnerState"),
        ("inner.is_on", "bool"),
    ]
    assert not list(StateTable.fields(int))


def test_the_state_block_of_a_record_and_of_loose_attributes() -> None:
    """A state record is listed field by field; a component without one says that it is not declared."""
    assert "| `state_of_charge` | `float` |" in ComponentRecord.blocks(Battery)["state"]
    assert ComponentRecord.blocks(SumBuilderForTwoInputs)["state"] == StateTable.NOT_DECLARED
    assert ComponentRecord.blocks(BatteryController)["state"] == "Stateless."


def test_a_markdown_cell_escapes_the_column_mark() -> None:
    """A vertical bar in a cell does not open a column."""
    assert Markdown.table(["A"], [["x | y"]]).splitlines()[-1] == "| x \\| y |"


def test_the_skeleton_is_a_draft_the_criteria_check_accepts(record_path: Path, tmp_path: Path) -> None:
    """A record created from the template names its class and its key, and has nothing the criteria check refuses."""
    ComponentRecord.write(Battery, record_path)
    text = record_path.read_text(encoding="utf-8")
    assert text.startswith("# Component record: Battery\n\nStatus: draft. Component key: `battery`")
    assert ComponentRecord.class_path_in(text) == "hisim.components.advanced_battery_bslib.Battery"
    assert not CriteriaCheck.check(tmp_path)


def test_writing_changes_nothing_outside_the_blocks(record_path: Path) -> None:
    """Text written by hand around the blocks stays, also with odd blanks and other scripts, and a second write changes nothing."""
    ComponentRecord.write(Battery, record_path)
    written = record_path.read_text(encoding="utf-8").replace("## 5. Behaviour", "Trailing blanks  \n\u00e4\u00f6\u00fc \u00b0C\n## 5. Behaviour")
    record_path.write_text(written.replace("| `StateOfCharge` |", "| `Stale` |"), encoding="utf-8")
    ComponentRecord.write(Battery, record_path)
    assert record_path.read_text(encoding="utf-8") == written


@pytest.mark.parametrize("fault", ["missing", "doubled", "open"])
def test_a_block_without_its_two_markers_is_refused(fault: str) -> None:
    """A block whose opening marker is missing or doubled, or which is not closed, is refused."""
    opening = "<!-- generated: state (hisim component-record write) -->"
    text = ComponentRecord.skeleton(Battery)
    before, _, after = text.partition(opening)
    broken = {
        "missing": before + after,
        "doubled": text + opening + ComponentRecord.CLOSING,
        "open": before + opening + after.replace(ComponentRecord.CLOSING, ""),
    }[fault]
    with pytest.raises(ComponentRecordError, match="'state'"):
        ComponentRecord.updated(broken, Battery)


def test_the_command_writes_and_checks(record_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A fresh record passes; an edited cell fails with the difference and the command that repairs it."""
    class_path = "hisim.components.advanced_battery_bslib.Battery"
    assert main(["component-record", "write", class_path]) == ExitCodes.OK
    assert main(["component-record", "check"]) == ExitCodes.OK
    fresh = record_path.read_text(encoding="utf-8")
    record_path.write_text(fresh.replace("| `StateOfCharge` |", "| `Stale` |"), encoding="utf-8")
    capsys.readouterr()
    assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
    printed = capsys.readouterr().err
    assert "-| `Stale` |" in printed and "+| `StateOfCharge` |" in printed
    assert f"hisim component-record write {class_path}" in printed


@pytest.mark.parametrize("header", ["", "Class: `hisim.components.no_such_module.Battery`."])
def test_a_record_that_names_no_class_fails_the_check(record_path: Path, header: str, capsys: pytest.CaptureFixture[str]) -> None:
    """A record whose class line is missing or names a class that cannot be imported fails, with its path."""
    record_path.write_text(f"# Component record: Battery\n\n{header}\n", encoding="utf-8")
    assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
    assert str(record_path) in capsys.readouterr().err


def test_a_record_in_the_wrong_place_fails_the_check(record_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A record belongs beside the module of its class under the name of the class."""
    ComponentRecord.write(Battery, record_path.with_name("RECORD_Copy.md"))
    assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
    assert "belongs in" in capsys.readouterr().err


def test_a_class_path_that_names_nothing_is_a_usage_error(record_path: Path) -> None:
    """``write`` creates no file for a class that does not exist."""
    assert main(["component-record", "write", "hisim.components.advanced_battery_bslib.NoSuchClass"]) == ExitCodes.USAGE
    assert not record_path.exists()


def test_the_record_stands_beside_the_module() -> None:
    """The path follows from the module that defines the class, also in a package of several modules."""
    folder = ComponentRecord.REPOSITORY / "hisim" / "components" / "more_advanced_heat_pump"
    assert ComponentRecord.path_of(MoreAdvancedHeatPumpHPLib) == folder / "RECORD_MoreAdvancedHeatPumpHPLib.md"


def test_the_committed_records_are_current() -> None:
    """The tables of every record in the repository are what its class gives now."""
    assert main(["component-record", "check"]) == ExitCodes.OK

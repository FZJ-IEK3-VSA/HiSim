"""Tests of the generated tables of the component records and of ``hisim component-record write`` and ``check``."""

from __future__ import annotations

import collections
import dataclasses
import enum
import importlib
import sys
from pathlib import Path
from typing import Any, ClassVar, Dict, Iterator, List, Mapping, NamedTuple, Optional, Tuple, Type, Union

import pytest

from hisim.cli import ClassLookup, main
from hisim.cli_exit import ExitCodes
from hisim.component import Component, ComponentInput, ComponentOutput, PhysicsComponent
from hisim.component_record import ComponentProbes, ComponentRecord, ComponentRecordError, ConfigurationTable, Markdown, StateTable
from hisim.components.advanced_battery_bslib import Battery, BatteryConfig
from hisim.components.air_conditioner import AirConditioner
from hisim.components.car_driving import CarDriving
from hisim.components.controller_l1_battery import BatteryController
from hisim.components.controller_l2_ptx_energy_management_system import PTXController
from hisim.components.csvloader import CSVLoader
from hisim.components.electricity_meter import ElectricityMeter
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig, GenericBoilerController
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.random_numbers import RandomNumbers
from hisim.components.simple_water_storage import SimpleWaterStorage
from hisim.components.sumbuilder import SumBuilderForTwoInputs
from hisim.components.weather import Weather
from hisim.config import AddressStep, ComponentID, ConfigBase, DisplayConfig, Sizable, Size, preset
from hisim.config.channels import DispatchRule, DynamicConnectionChannel
from hisim.config.introspection import describe_config
from hisim.config.laws import Many, Sum
from hisim.config.sizing import sized_field
from hisim.dynamic_component import DynamicComponent
from hisim.energy_system.executor import build_energy_system
from hisim.loadtypes import DistrictNames, InandOutputType, InstallationLocation, LoadTypes, Units
from hisim.simulationparameters import SimulationParameters
from scripts.check_criteria import CriteriaCheck
from scripts.ci_changes import GateSelection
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
    elapsed_time_in_seconds: float = 0.0


@dataclasses.dataclass
class OuterState:
    """The state record of :class:`ConditionalComponent`."""

    temperature_in_celsius: float
    inner: InnerState


@dataclasses.dataclass
class OptionalUnionState:
    """A state record holding an optional nested record and a tagged union."""

    optional_inner: Optional[InnerState]
    tagged: Union[Mode, InnerState]


@dataclasses.dataclass
class RecursiveState:
    """A self-referential state record used to test cycle protection."""

    parent: Optional[RecursiveState]


class ConditionalComponent(PhysicsComponent):
    """Declares one port always, one by mode, one per layer, one with a pump and one only with both."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: ConditionalConfig) -> None:
        """Declare the ports."""
        super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
        self.state = OuterState(20.0, InnerState(False))
        self.add_input(self.component_name, "Always", LoadTypes.ANY, Units.ANY, config.mode is Mode.RICH)
        names = [f"Layer{number}" for number in range(1, config.layers + 1)]
        names += ["ModeOnly"] if config.mode is Mode.RICH else []
        names += ["PumpOnly"] if config.has_pump else []
        names += ["RichPumpOnly"] if config.has_pump and config.mode is Mode.RICH else []
        for name in names:
            self.add_output(self.component_name, name, LoadTypes.ANY, Units.ANY, output_description=name)


@dataclasses.dataclass
class NoPresetConfig(ConfigBase):
    """A configuration without presets that requires explicit values to pass validation."""

    MAIN_CLASS = "tests.test_component_record.NoPresetComponent"
    component_id: ComponentID
    required_tag: str
    count: int

    def __post_init__(self) -> None:
        """Refuse the neutral placeholder tag so only an explicit further configuration builds."""
        if self.required_tag == ComponentProbes.INSTANCE_NAME:
            raise ValueError("required_tag must be named explicitly")


class NoPresetComponent(PhysicsComponent):
    """A component whose configuration ships no preset."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: NoPresetConfig) -> None:
        """Declare one output."""
        super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
        self.add_output(self.component_name, "Signal", LoadTypes.ANY, Units.ANY, output_description="Signal")


@dataclasses.dataclass
class BrokenChangeConfig(ConfigBase):
    """A configuration for testing that unexpected constructor bugs propagate rather than count as refusals."""

    MAIN_CLASS = "tests.test_component_record.BrokenChangeComponent"
    component_id: ComponentID
    trigger_bug: bool = False

    @preset
    @classmethod
    def preset_default(cls, name: str) -> BrokenChangeConfig:
        """Return the default configuration."""
        return cls(component_id=ComponentID(name))


class BrokenChangeComponent(PhysicsComponent):
    """Raises an unexpected AttributeError when ``trigger_bug`` is enabled."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: BrokenChangeConfig) -> None:
        """Fail with an unexpected AttributeError on the changed setting."""
        super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
        if config.trigger_bug:
            raise AttributeError("unexpected internal bug")


@dataclasses.dataclass
class VaryingStateConfig(ConfigBase):
    """A configuration whose component swaps its state record type by flag."""

    MAIN_CLASS = "tests.test_component_record.VaryingStateComponent"
    component_id: ComponentID
    use_outer: bool = False

    @preset
    @classmethod
    def preset_default(cls, name: str) -> VaryingStateConfig:
        """Return the default configuration."""
        return cls(component_id=ComponentID(name))


class VaryingStateComponent(PhysicsComponent):
    """Declares a different state record class depending on ``use_outer``."""

    def __init__(self, my_simulation_parameters: SimulationParameters, config: VaryingStateConfig) -> None:
        """Attach one of two different state records."""
        super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
        self.state: Any = OuterState(20.0, InnerState(False)) if config.use_outer else InnerState(True)


@dataclasses.dataclass
class SharedManyConfig(ConfigBase):
    """A configuration with two sizable fields reading the same ``Many`` sizing fact."""

    MAIN_CLASS = "tests.test_component_record.ConditionalComponent"
    component_id: ComponentID
    first_power_in_watt: Sizable[float] = sized_field(rule=Sum(Many(Size.PV_PEAK_POWER_IN_WATT)), unit=Units.WATT)
    second_power_in_watt: Sizable[float] = sized_field(rule=Sum(Many(Size.PV_PEAK_POWER_IN_WATT)), unit=Units.WATT)

    @preset
    @classmethod
    def preset_pinned(cls, name: str) -> SharedManyConfig:
        """Return a preset that pins one field and leaves the other sized."""
        return cls(component_id=ComponentID(name), first_power_in_watt=5000.0)


@dataclasses.dataclass
class EdgeFieldsConfig(ConfigBase):
    """A configuration exercising optional, container and ``init=False`` fields."""

    MAIN_CLASS = "tests.test_component_record.ConditionalComponent"
    component_id: ComponentID
    parent: Optional[ComponentID] = None
    optional_flag: Optional[bool] = None
    flags: List[bool] = dataclasses.field(default_factory=list)
    computed_flag: bool = dataclasses.field(default=False, init=False)


@dataclasses.dataclass
class FlagToggleConfig(ConfigBase):
    """A minimal one-flag preset configuration shared by synthetic probe-edge components."""

    MAIN_CLASS = "tests.test_component_record.ConditionalComponent"
    component_id: ComponentID
    enabled: bool = False

    @preset
    @classmethod
    def preset_default(cls, name: str) -> FlagToggleConfig:
        """Return the default configuration."""
        return cls(component_id=ComponentID(name))


class Tables:
    """Reads the port rows of an interface block."""

    #: The three classes that cannot be probed without an external object or config class, and their expected reason.
    NOT_BUILT: ClassVar[Mapping[str, str]] = {
        "L1Controller": "ships no presets and requires field(s)",
        "TariffProvider": "ships no presets and requires field(s)",
        "SimpleWaterStorage": "names no configuration class",
    }
    #: Configurations that need several fields at once, required fields on preset-less classes, or a shipped input file.
    FURTHER: ClassVar[Dict[Type[Component], List[str]]] = {
        CarDriving: ["{car_name: SweepCar}"],
        HeatDistribution: ["{position_hot_water_storage_in_system: SERIES, pumps_the_distribution_loop: false}"],
        PTXController: ["{nom_load: 100.0, min_load: 10.0, max_load: 100.0, standby_load: 5.0, operation_mode: NOMINAL_LOAD}"],
        RandomNumbers: ["{minimum: 0.0, maximum: 1.0, seed: 1}"],
        CSVLoader: [
            "{csv_filename: wind_generated_power_1_min.csv, column: 1, loadtype: ELECTRICITY, "
            "unit: KILOWATT, column_name: generated_power, time_column: 0}"
        ],
    }

    @staticmethod
    def rows(block: str, section: str) -> Dict[str, str]:
        """Return the rows of the section ``Inputs`` or ``Outputs`` by port name."""
        lines = block.partition(f"### {section}\n")[2].partition("###")[0].splitlines()
        return {line.split("`")[1]: line for line in lines if line.startswith("| `")}

    @staticmethod
    def cells(row: str) -> List[str]:
        """Split one Markdown table row into its stripped cell texts."""
        return [cell.strip() for cell in row.strip().strip("|").split("|")]

    @staticmethod
    def expected_energy(channel: Union[ComponentInput, ComponentOutput]) -> str:
        """Independently compute the expected energy-port or fluid-loop text for ``channel``."""
        if channel.fluid_loop is not None:
            return f"loop `{channel.fluid_loop.loop.name}`, {channel.fluid_loop.quantity.name}"
        if channel.energy_port is None:
            return "none"
        port = channel.energy_port
        parts = [port.role.name, port.carrier.name]
        if port.environment is not None:
            parts.append(f"environment={port.environment.name}")
        if port.negated:
            parts.append("negated")
        if port.cooling_only:
            parts.append("cooling_only")
        if port.cooling_share_output is not None:
            parts.append(f"cooling_share_output={port.cooling_share_output}")
        return ", ".join(parts)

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
    """Every built component's ports match its table in load type, unit, mandatory flag, default source and energy port."""
    components: Dict[Type[Component], List[Component]] = collections.defaultdict(list)
    for built in ComponentSweep.built_components(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)):
        components[built.component_class].append(built.component)
    faults: List[str] = []
    built_classes = 0
    for component_class in ComponentSweep.component_classes():
        try:
            block = Tables.interface(component_class, *Tables.FURTHER.get(component_class, []))
        except ComponentRecordError as error:
            expected_reason = Tables.NOT_BUILT.get(component_class.__name__)
            assert expected_reason is not None, f"Unexpected failure for {component_class.__name__}: {error}"
            assert expected_reason in str(error), f"{component_class.__name__}: {error}"
            continue
        built_classes += 1
        class_components = components[component_class]
        for section, getter in (("Inputs", lambda comp: comp.inputs), ("Outputs", lambda comp: comp.outputs)):
            rows = Tables.rows(block, section)
            seen_in_all = set.intersection(*({ch.field_name for ch in getter(comp)} for comp in class_components)) if class_components else set()
            for component in class_components:
                default_sources: Dict[str, List[str]] = collections.defaultdict(list)
                for conns in component.default_connections.values():
                    for conn in conns:
                        default_sources[conn.target_input_name].append(f"`{conn.source_class_name}.{conn.source_output_name}`")
                for channel in getter(component):
                    row = rows.get(channel.field_name, "")
                    if not row:
                        faults.append(f"{component_class.__name__}.{channel.field_name}: missing row")
                        continue
                    cells = Tables.cells(row)
                    load_type = channel.loadtype if isinstance(channel, ComponentInput) else channel.load_type
                    if "as `" not in cells[1]:
                        for token in (f"LoadTypes.{load_type.name}", f"Units.{channel.unit.name}"):
                            if token not in cells[1]:
                                faults.append(f"{component_class.__name__}.{channel.field_name}: {token} not in {cells[1]}")
                    if isinstance(channel, ComponentInput):
                        mandatory_token = "yes" if channel.is_mandatory else "no"
                        if mandatory_token not in cells[2]:
                            faults.append(f"{component_class.__name__}.{channel.field_name}: mandatory {mandatory_token} not in {cells[2]}")
                        expected_source = ", ".join(sorted(set(default_sources.get(channel.field_name, [])))) or "none"
                        if expected_source not in cells[3]:
                            faults.append(f"{component_class.__name__}.{channel.field_name}: source {expected_source} not in {cells[3]}")
                        energy_cell = cells[4]
                    else:
                        energy_cell = cells[2]
                    expected_energy = Tables.expected_energy(channel)
                    if expected_energy not in energy_cell:
                        faults.append(f"{component_class.__name__}.{channel.field_name}: energy {expected_energy} not in {energy_cell}")
                    if channel.field_name not in seen_in_all and not cells[-1]:
                        faults.append(f"{component_class.__name__}.{channel.field_name}: conditional port has empty Only with")
    assert built_classes == len(ComponentSweep.component_classes()) - len(Tables.NOT_BUILT)
    assert not faults


def test_a_port_is_listed_with_the_setting_it_depends_on() -> None:
    """An enumeration, whole number and multi-setting combination each explain the ports they add."""
    block = Tables.interface(ConditionalComponent)
    inputs, outputs = Tables.rows(block, "Inputs"), Tables.rows(block, "Outputs")
    assert "yes (`mode` = RICH)" in inputs["Always"] and "no (`mode` = PLAIN)" in inputs["Always"]
    assert outputs["ModeOnly"].endswith("| `mode` = RICH |")
    assert outputs["Layer1"].endswith("|  |")
    assert outputs["Layer8"].endswith("| `layers` = 8, 9 |")


def test_a_refused_value_is_named_and_a_further_configuration_shows_what_it_adds() -> None:
    """The pump's port needs two settings at once; a port needing both mode and pump falls back to setting pairs."""
    alone = Tables.interface(ConditionalComponent)
    assert "PumpOnly" not in alone and "`has_pump` = True." in alone
    together = Tables.interface(ConditionalComponent, "{has_pump: true, pump_power_in_watt: 50.0}")
    outputs = Tables.rows(together, "Outputs")
    assert outputs["PumpOnly"].endswith("| `has_pump` = True |")
    assert "`mode` = RICH" in outputs["RichPumpOnly"] and "`has_pump` = True" in outputs["RichPumpOnly"]
    assert "refuses" not in together


@pytest.mark.parametrize(
    "written, pattern",
    [
        ("{has_a_pump: true}", "is no mapping of fields"),
        ("{mode: LOUD}", "LOUD"),
        ("has_pump", "is no mapping of fields"),
        ("{has_pump: true", "not valid YAML"),
        ("{has_pump: true}", "a pump needs a power"),
    ],
)
def test_a_further_configuration_that_does_not_fit_the_class_is_refused(written: str, pattern: str) -> None:
    """Malformed YAML, unknown fields, invalid values, non-mappings and config refusals raise ComponentRecordError."""
    with pytest.raises(ComponentRecordError, match=pattern):
        ComponentProbes(ConditionalComponent, [written])


def test_a_no_preset_component_builds_with_further_configuration_and_fails_without() -> None:
    """A class without presets refuses missing required fields and builds when ``Also built with:`` supplies them."""
    with pytest.raises(ComponentRecordError, match="ships no presets and requires field\\(s\\) 'required_tag', 'count'.*--also-built-with"):
        ComponentProbes(NoPresetComponent)
    with pytest.raises(ComponentRecordError, match="omits required field\\(s\\) 'count'"):
        ComponentProbes(NoPresetComponent, ["{required_tag: explicit}"])
    probes = ComponentProbes(NoPresetComponent, ["{required_tag: explicit, count: 3}"])
    assert "Signal" in probes.probes[0].interface.outputs


def test_unexpected_constructor_and_extractor_bugs_propagate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unexpected constructor bugs and internal extractor errors propagate instead of counting as refusals."""
    with pytest.raises(AttributeError, match="unexpected internal bug"):
        ComponentProbes(BrokenChangeComponent)

    def broken_extract(_component: Component) -> Any:
        raise KeyError("internal extractor bug")

    monkeypatch.setattr(ComponentProbes, "_extract", staticmethod(broken_extract))
    with pytest.raises(KeyError, match="internal extractor bug"):
        ComponentProbes(ConditionalComponent)


def test_different_state_records_across_probes_raise_error() -> None:
    """A component whose state record type varies with configuration fails loudly."""
    with pytest.raises(ComponentRecordError, match="different state records"):
        ComponentProbes(VaryingStateComponent)


def test_probe_settings_are_immutable_hashable_and_identical_configs_are_deduplicated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Probes and their tuple/declarations are immutable and hashable, and duplicate configs build only once."""
    successful_60s_builds = 0
    original_build = ComponentProbes._build  # pylint: disable=protected-access

    def counting_build(*args: Any, **kwargs: Any) -> Component:
        nonlocal successful_60s_builds
        component = original_build(*args, **kwargs)
        seconds = kwargs.get("seconds_per_timestep", args[3] if len(args) > 3 else 60)
        if seconds == ComponentProbes.REFERENCE_SECONDS_PER_TIMESTEP:
            successful_60s_builds += 1
        return component

    monkeypatch.setattr(ComponentProbes, "_build", staticmethod(counting_build))
    probes = ComponentProbes(GenericBoiler)
    assert successful_60s_builds < len(probes.probes)
    assert isinstance(probes.probes, tuple)
    assert len({probes.probes[0], probes.probes[0]}) == 1
    with pytest.raises(TypeError):
        probes.probes[0].settings["preset"] = "mutated"  # type: ignore[index]
    first_input = next(iter(probes.probes[0].interface.inputs.values()))
    with pytest.raises(AttributeError):
        first_input.is_mandatory = not first_input.is_mandatory  # type: ignore[misc]


def test_part_load_mandatory_inputs_report_step_length_condition() -> None:
    """Inputs whose mandatory flag depends on ``runs_part_load()`` report both 60 s and 900 s."""
    rows = Tables.rows(Tables.interface(MoreAdvancedHeatPumpHPLib), "Inputs")
    dhw_start = rows["DHWStorageTemperatureAtStartOfStepInCelsius"]
    assert "no (`step_length` = 60 s)" in dhw_start and "yes (`step_length` = 900 s)" in dhw_start


def test_the_brine_ports_come_from_also_built_with_in_section_two_only() -> None:
    """``Also built with:`` in section 2 drives ``updated()``, tolerates trailing spaces and ignores other sections."""
    further = (
        "{group_id: 2, fluid_primary_side: brine, specific_heat_capacity_of_primary_fluid: 3800.0, "
        "electrical_input_power_brine_pump_in_watt: 100.0}"
    )
    skeleton = ComponentRecord.skeleton(MoreAdvancedHeatPumpHPLib)
    with_section_two = skeleton.replace(
        "Meaning and sign of each port",
        f"Also built with: `{further}`   \n\nMeaning and sign of each port",
    )
    updated = ComponentRecord.updated(with_section_two, MoreAdvancedHeatPumpHPLib)
    rows = Tables.rows(updated, "Outputs")
    assert "`group_id` = 2, 5" in rows["BrineTemperaturePrimaryIn"]
    assert "`with_domestic_hot_water_preparation` = True" in rows["ThermalOutputPowerDHW"]

    # An identical line quoted inside section 9 must not act as a live configuration directive.
    with_section_nine = skeleton.replace("## 9. Notes for a reimplementation\n", f"## 9. Notes for a reimplementation\n\nAlso built with: `{further}`\n")
    updated_nine = ComponentRecord.updated(with_section_nine, MoreAdvancedHeatPumpHPLib)
    assert "BrineTemperaturePrimaryIn" not in updated_nine

    # A malformed directive line in section 2 fails loudly instead of being silently ignored.
    malformed = skeleton.replace("Meaning and sign of each port", "Also built with: `{group_id: 2}` and `{group_id: 5}`\n\nMeaning and sign of each port")
    with pytest.raises(ComponentRecordError, match="malformed 'Also built with:'"):
        ComponentRecord.updated(malformed, MoreAdvancedHeatPumpHPLib)


def test_a_class_without_configuration_is_refused() -> None:
    """The abstract storage names no configuration class."""
    with pytest.raises(ComponentRecordError, match="names no configuration class"):
        ComponentProbes(SimpleWaterStorage)


def test_neutral_value_respects_int_and_rejects_containers_and_unsupported_types() -> None:
    """Integer fields get ``int`` neutral values while generic containers and unknown types raise ``ComponentRecordError``."""
    assert type(ComponentProbes._neutral_value(Optional[int], "year")) is int  # pylint: disable=protected-access
    for unsupported in (object, List[str], Tuple[float, ...], Dict[str, float]):
        with pytest.raises(ComponentRecordError, match="has no neutral value"):
            ComponentProbes._neutral_value(unsupported, "custom")  # pylint: disable=protected-access


def test_config_key_and_text_preserve_full_component_id() -> None:
    """Two configurations whose ``ComponentID`` differs only in ``unit`` or ``path`` keep distinct keys and labels."""
    base = ConditionalConfig(component_id=ComponentID("Probe", unit="Flat1"))
    other_unit = ConditionalConfig(component_id=ComponentID("Probe", unit="Flat2"))
    other_path = ConditionalConfig(component_id=ComponentID("Probe", unit="Flat1", path=(AddressStep("pv", "east"),)))
    assert ComponentProbes._config_key(base) != ComponentProbes._config_key(other_unit)  # pylint: disable=protected-access
    assert ComponentProbes._config_key(base) != ComponentProbes._config_key(other_path)  # pylint: disable=protected-access
    assert ComponentProbes._text(base.component_id) != ComponentProbes._text(other_unit.component_id)  # pylint: disable=protected-access
    assert "path pv-east" in ComponentProbes._text(other_path.component_id)  # pylint: disable=protected-access


def test_a_carrier_taken_from_a_setting_is_named_once() -> None:
    """A port that takes its load type from a setting names the setting instead of every load type."""
    assert "| as `loadtype`, as `unit` |" in Tables.interface(SumBuilderForTwoInputs)


def test_battery_default_source_and_energy_ports_match_concrete_literals() -> None:
    """Concrete default-source and energy-port cells on Battery match independent expectations."""
    block = Tables.interface(Battery)
    inputs, outputs = Tables.rows(block, "Inputs"), Tables.rows(block, "Outputs")
    assert "`BatteryController.LoadingPowerSetpointInWatt`" in inputs["LoadingPowerInput"]
    assert "| CONSUMPTION, ELECTRICITY |" in outputs["ChargingPower"]
    assert "| PRODUCTION, ELECTRICITY, negated |" in outputs["DischargingPower"]
    assert "| STORED_CHANGE, ELECTRICITY |" in outputs["StoredEnergyIncreaseInWattHour"]


def test_loops_exchange_and_channels_list_concrete_rows() -> None:
    """Fluid-loop attributes, metered exchanges, dynamic channels and cooling energy ports are rendered completely."""
    boiler = Tables.interface(GenericBoiler)
    assert "| `dhw` | DOMESTIC_HOT_WATER_HEAT | WATER | yes | no | yes |" in boiler
    meter = Tables.interface(ElectricityMeter)
    assert "| `ELECTRICITY` | ElectricityFromGridInWatt | ElectricityToGridInWatt | none |" in meter
    assert "| `production` | LoadTypes.ELECTRICITY, Units.WATT | `ELECTRICITY_PRODUCTION` | forbidden |" in meter
    assert "`component_id` = building District" in Tables.rows(meter, "Outputs")["SurplusUnusedFromBuildingEMSOutput"]
    ac_outputs = Tables.rows(Tables.interface(AirConditioner), "Outputs")
    assert "| CONSUMPTION, ELECTRICITY, cooling_share_output=ElectricalPowerConsumptionForCoolingInWatt |" in ac_outputs["ElectricalPowerConsumption"]


def test_every_sizing_fact_gets_a_value_and_shared_many_facts_wrap_once() -> None:
    """The neutral facts cover the whole sizing context, with ``int`` years and single-wrapped ``Many`` facts."""
    context = ComponentProbes.sizing_context(BatteryConfig, LoadTypes.GAS)
    assert all(getattr(context, field.name) is not None for field in dataclasses.fields(context))
    assert type(context.simulation_year) is int
    assert isinstance(context.pv_peak_power_in_watt, tuple)
    shared = ComponentProbes.sizing_context(SharedManyConfig, LoadTypes.ELECTRICITY)
    assert shared.pv_peak_power_in_watt == (ComponentProbes.NEUTRAL_NUMBER,)


def test_the_single_changes_of_a_configuration() -> None:
    """Bool, enum, int 1..9, Optional/Sizable wrappers and ComponentID vary; containers, floats and init=False do not."""
    config = ConditionalConfig.preset_plain("Probe")
    changes = list(ComponentProbes.changes(config))
    assert ("mode", Mode.RICH) in changes and ("has_pump", True) in changes and ("layers", 9) in changes
    assert ("component_id", dataclasses.replace(config.component_id, building=DistrictNames.DISTRICT.value)) in changes
    assert ("mode", Mode.PLAIN) not in changes and ("layers", 1) not in changes
    assert "pump_power_in_watt" not in dict(changes)

    battery_changes = list(ComponentProbes.changes(BatteryConfig.preset_sized_to_pv("Probe")))
    assert ("installation_location", InstallationLocation.UNHEATED_SPACE) in battery_changes

    edge_changes = list(ComponentProbes.changes(EdgeFieldsConfig(component_id=ComponentID("Probe"))))
    assert ("optional_flag", True) in edge_changes
    assert ("parent", ComponentID("Probe", building=DistrictNames.DISTRICT.value)) in edge_changes
    assert all(name not in ("flags", "computed_flag") for name, _ in edge_changes)


def test_configuration_table_rows_and_presets() -> None:
    """Configuration rows carry type, unit, default and sizing law; presets render sets, fixes, sizes and plain defaults."""
    battery_config = ComponentRecord.blocks(Battery)["configuration"]
    assert "| `source_weight` | `int` | `1` | no |" in battery_config
    assert "| `custom_battery_capacity_generic_in_kilowatt_hour` | `Sizable[float]`, Units.KWH | `AUTO` |" in battery_config

    boiler_presets = {found.name: ConfigurationTable.preset(found) for found in describe_config(GenericBoilerConfig).presets}
    assert any("sets `energy_carrier` = `OIL`" in text for text in boiler_presets.values())
    assert 'sizes `minimal_thermal_power_in_watt` by `0.08333333333333333 * Self("maximal_thermal_power_in_watt")`' in boiler_presets["pellets"]
    plain_text = ConfigurationTable.preset(describe_config(ConditionalConfig).presets[0])
    assert "`plain`" in plain_text and "(canonical)" in plain_text
    assert not any(word in plain_text for word in ("sets ", "fixes ", "sizes "))
    pinned_text = ConfigurationTable.preset(describe_config(SharedManyConfig).presets[0])
    assert "fixes `first_power_in_watt`" in pinned_text


def test_a_path_in_a_table_does_not_name_the_machine() -> None:
    """A preset that names a file of the package shows it relative to the repository."""
    block = ComponentRecord.blocks(Weather)["configuration"]
    assert "`'hisim/inputs/weather" in block and str(ComponentRecord.REPOSITORY) not in block


def test_the_fields_of_nested_union_and_recursive_state_records() -> None:
    """Nested records inside plain fields, Optional and Union are expanded; self-references terminate."""
    assert list(StateTable.fields(OuterState)) == [
        ("temperature_in_celsius", "float"),
        ("inner", "InnerState"),
        ("inner.is_on", "bool"),
        ("inner.elapsed_time_in_seconds", "float"),
    ]
    union_fields = dict(StateTable.fields(OptionalUnionState))
    assert "optional_inner.is_on" in union_fields and "tagged.elapsed_time_in_seconds" in union_fields
    assert list(StateTable.fields(RecursiveState)) == [("parent", "Optional[RecursiveState]")]
    assert not list(StateTable.fields(int))
    assert StateTable.unit_of("temperature_in_celsius") == "Units.CELSIUS"
    assert StateTable.unit_of("inner.elapsed_time_in_seconds") == "Units.SECONDS"
    assert StateTable.unit_of("seconds_since_change") == "Units.SECONDS"
    assert StateTable.unit_of("seconds_in_state") == "Units.SECONDS"
    assert StateTable.unit_of("delta_t_primary_side") == "Units.KELVIN"
    assert StateTable.unit_of("delta_t_secondary_side") == "Units.KELVIN"
    assert StateTable.unit_of("compressor_starts_in_step") == "none"
    suffix_lengths = [len(suffix) for suffix, _ in StateTable.UNITS_BY_SUFFIX]
    assert suffix_lengths == sorted(suffix_lengths, reverse=True)
    untyped_state = collections.namedtuple("untyped_state", ["a", "b"])
    assert not list(StateTable.fields(untyped_state))


def test_the_state_block_covers_plain_explicit_stateless_and_undeclared() -> None:
    """State tables include units; ExplicitStateController omits the loose-state note and expands union records."""
    battery_state = ComponentRecord.blocks(Battery)["state"]
    assert "| `state_of_charge` | `float` | none |" in battery_state
    assert "What the component keeps beside this record is not listed." in battery_state

    boiler_controller_state = ComponentRecord.blocks(GenericBoilerController)["state"]
    assert "State record:" in boiler_controller_state
    assert "What the component keeps beside this record is not listed." not in boiler_controller_state

    ptx_state = ComponentRecord.blocks(PTXController, Tables.FURTHER[PTXController])["state"]
    assert "| `machine_state.elapsed_standby_time_in_seconds` | `float` | Units.SECONDS |" in ptx_state

    assert ComponentRecord.blocks(SumBuilderForTwoInputs)["state"] == "The state is not declared as a record: see the text below."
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


def test_missing_template_raises_component_record_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing template raises ``ComponentRecordError`` instead of ``FileNotFoundError``."""
    monkeypatch.setattr(ComponentRecord, "TEMPLATE", tmp_path / "missing_template.md")
    with pytest.raises(ComponentRecordError, match="was not found"):
        ComponentRecord.skeleton(Battery)


def test_writing_repairs_blocks_is_idempotent_and_preserves_crlf(record_path: Path) -> None:
    """Rewriting repairs a stale generated cell, leaves surrounding hand-written text intact, is idempotent and keeps CRLF."""
    ComponentRecord.write(Battery, record_path)
    written = record_path.read_text(encoding="utf-8").replace("## 5. Behaviour", "Trailing blanks  \n\u00e4\u00f6\u00fc \u00b0C\n## 5. Behaviour")
    record_path.write_text(written.replace("| `StateOfCharge` |", "| `Stale` |"), encoding="utf-8")
    ComponentRecord.write(Battery, record_path)
    assert record_path.read_text(encoding="utf-8") == written
    ComponentRecord.write(Battery, record_path)
    assert record_path.read_text(encoding="utf-8") == written

    crlf_written = written.replace("\n", "\r\n")
    record_path.write_bytes(crlf_written.encode("utf-8"))
    ComponentRecord.write(Battery, record_path)
    assert record_path.read_bytes() == crlf_written.encode("utf-8")


@pytest.mark.parametrize(
    "fault, pattern",
    [
        ("missing", "needs exactly one"),
        ("doubled_opening", "needs exactly one"),
        ("open", "expected exactly 3 .* found 2"),
        ("doubled_closing", "expected exactly 3 .* found 4"),
    ],
)
def test_a_block_without_its_two_markers_is_refused(fault: str, pattern: str) -> None:
    """Missing, doubled opening, unclosed or extra closing markers each trigger their distinct guard."""
    opening = "<!-- generated: state (hisim component-record write) -->"
    text = ComponentRecord.skeleton(Battery)
    before, _, after = text.partition(opening)
    broken = {
        "missing": before + after,
        "doubled_opening": before + opening + "\n" + opening + after,
        "open": before + opening + after.replace(ComponentRecord.CLOSING, ""),
        "doubled_closing": text + "\n" + ComponentRecord.CLOSING + "\n",
    }[fault]
    with pytest.raises(ComponentRecordError, match=pattern):
        ComponentRecord.updated(broken, Battery)


def test_the_command_writes_and_checks_with_real_path_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """End-to-end CLI write, check-all, check-one and wrong-place detection with unmocked ``ComponentRecord.path_of``."""
    pkg = tmp_path / "hisim" / "_tmp_record_pkg"
    pkg.mkdir(parents=True)
    (tmp_path / "hisim" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    module_file = pkg / "sample_comp.py"
    module_file.write_text(
        "from __future__ import annotations\n"
        "import dataclasses\n"
        "from hisim.component import PhysicsComponent\n"
        "from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset\n"
        "from hisim.loadtypes import LoadTypes, Units\n"
        "from hisim.simulationparameters import SimulationParameters\n"
        "@dataclasses.dataclass\n"
        "class SampleConfig(ConfigBase):\n"
        "    MAIN_CLASS = '_tmp_sample_mod.SampleComponent'\n"
        "    component_id: ComponentID\n"
        "    @preset\n"
        "    @classmethod\n"
        "    def preset_default(cls, name: str) -> SampleConfig:\n"
        "        return cls(component_id=ComponentID(name))\n"
        "class SampleComponent(PhysicsComponent):\n"
        "    def __init__(self, my_simulation_parameters: SimulationParameters, config: SampleConfig) -> None:\n"
        "        super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())\n"
        "        self.add_output(self.component_name, 'Out', LoadTypes.ANY, Units.ANY, output_description='Out')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(pkg))
    monkeypatch.setattr(ComponentRecord, "REPOSITORY", tmp_path)
    try:
        importlib.invalidate_caches()
        mod = importlib.import_module("sample_comp")
        class_path = f"{mod.__name__}.SampleComponent"
        expected_record = pkg / "RECORD_SampleComponent.md"

        assert main(["component-record", "write", class_path]) == ExitCodes.OK
        assert expected_record.is_file()
        assert main(["component-record", "check"]) == ExitCodes.OK
        assert main(["component-record", "check", class_path]) == ExitCodes.OK

        fresh = expected_record.read_text(encoding="utf-8")
        expected_record.write_text(fresh.replace("| `Out` |", "| `Stale` |"), encoding="utf-8")
        capsys.readouterr()
        assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
        assert "block 'interface' differs" in capsys.readouterr().err
        assert main(["component-record", "check", class_path]) == ExitCodes.FILE_REJECTED
        printed = capsys.readouterr().err
        assert "block 'interface' differs" in printed
        assert "-| `Stale` |" in printed and "+| `Out` |" in printed
        assert f"hisim component-record write {class_path}" in printed

        # Stale configuration and state blocks are each detected too.
        expected_record.write_text(fresh.replace("| `component_id` |", "| `wrong_field` |"), encoding="utf-8")
        capsys.readouterr()
        assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
        assert "block 'configuration' differs" in capsys.readouterr().err

        expected_record.write_text(fresh.replace("The state is not declared as a record", "Stale state text"), encoding="utf-8")
        capsys.readouterr()
        assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
        assert "block 'state' differs" in capsys.readouterr().err

        # Wrong-place detection without mocking path_of
        expected_record.write_text(fresh, encoding="utf-8")
        misplaced = pkg / "RECORD_WrongName.md"
        misplaced.write_text(fresh, encoding="utf-8")
        capsys.readouterr()
        assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
        assert "belongs in" in capsys.readouterr().err
    finally:
        sys.modules.pop("sample_comp", None)


def test_write_with_also_built_with_creates_no_preset_record_and_refuses_existing(record_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``--also-built-with`` writes section 2 when creating a new record and is refused on an existing record."""
    class_path = "tests.test_component_record.NoPresetComponent"
    assert main(["component-record", "write", class_path, "--also-built-with", "{required_tag: ok, count: 2}"]) == ExitCodes.OK
    text = record_path.read_text(encoding="utf-8")
    assert "Also built with: `{required_tag: ok, count: 2}`" in text
    assert main(["component-record", "check"]) == ExitCodes.OK

    capsys.readouterr()
    assert main(["component-record", "write", class_path, "--also-built-with", "{required_tag: extra, count: 3}"]) == ExitCodes.FILE_REJECTED
    assert str(record_path) in capsys.readouterr().err
    assert record_path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("header", ["", "Class: `hisim.components.no_such_module.Battery`."])
def test_a_record_that_names_no_class_fails_the_check(record_path: Path, header: str, capsys: pytest.CaptureFixture[str]) -> None:
    """A record whose class line is missing or names a class that cannot be imported fails, with its path."""
    record_path.write_text(f"# Component record: Battery\n\n{header}\n", encoding="utf-8")
    assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
    assert str(record_path) in capsys.readouterr().err


def test_check_continues_past_non_utf8_and_bad_yaml_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """One corrupt or non-UTF-8 record is reported with its path without aborting remaining records."""
    hisim_dir = tmp_path / "hisim"
    hisim_dir.mkdir()
    bad_utf8 = hisim_dir / "RECORD_BadUtf8.md"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    bad_yaml = hisim_dir / "RECORD_Battery.md"
    monkeypatch.setattr(ComponentRecord, "REPOSITORY", tmp_path)
    monkeypatch.setattr(ComponentRecord, "path_of", staticmethod(lambda _: bad_yaml))
    skeleton = ComponentRecord.skeleton(Battery).replace(
        "Meaning and sign of each port",
        "Also built with: `{bad`\n\nMeaning and sign of each port",
    )
    bad_yaml.write_text(skeleton, encoding="utf-8")
    assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
    err = capsys.readouterr().err
    assert str(bad_utf8) in err and str(bad_yaml) in err


@pytest.mark.parametrize(
    "class_path",
    [
        "hisim.components.advanced_battery_bslib.NoSuchClass",
        "builtins.int",
        "hisim.components.advanced_battery_bslib.BatteryConfig",
    ],
)
def test_invalid_or_non_component_class_is_a_usage_error(record_path: Path, class_path: str) -> None:
    """``write`` and ``check <class>`` reject nonexistent, built-in and non-Component classes cleanly."""
    assert main(["component-record", "write", class_path]) == ExitCodes.USAGE
    assert main(["component-record", "check", class_path]) == ExitCodes.USAGE
    assert not record_path.exists()


def test_path_of_raises_component_record_error_for_builtin() -> None:
    """``ComponentRecord.path_of`` converts ``inspect.getfile`` failures into ``ComponentRecordError``."""
    with pytest.raises(ComponentRecordError, match="has no source file"):
        ComponentRecord.path_of(int)  # type: ignore[arg-type]


def test_the_record_stands_beside_the_module() -> None:
    """The path follows from the module that defines the class, also in a package of several modules."""
    folder = ComponentRecord.REPOSITORY / "hisim" / "components" / "more_advanced_heat_pump"
    assert ComponentRecord.path_of(MoreAdvancedHeatPumpHPLib) == folder / "RECORD_MoreAdvancedHeatPumpHPLib.md"


def test_the_committed_records_are_current() -> None:
    """The committed records are non-empty, match CriteriaCheck discovery and ci_changes template path, and are current."""
    paths = ComponentRecord.record_paths()
    assert ComponentRecord.REPOSITORY / "hisim" / "components" / "RECORD_Battery.md" in paths
    criteria_paths = [record.path for record in CriteriaCheck._load_records(ComponentRecord.REPOSITORY, [])]  # pylint: disable=protected-access
    assert paths == criteria_paths
    assert GateSelection.COMPONENT_RECORD_TEMPLATE == ComponentRecord.TEMPLATE.relative_to(ComponentRecord.REPOSITORY).as_posix()
    assert main(["component-record", "check"]) == ExitCodes.OK


def test_part_load_checks_every_built_config_and_reports_refused_900s() -> None:
    """A 900 s-only port on a non-first same-signature config is found, and an all-900s-refusal is reported."""
    class SlowStepComponent(PhysicsComponent):
        def __init__(self, my_simulation_parameters: SimulationParameters, config: FlagToggleConfig) -> None:
            super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
            self.add_output(self.component_name, "Base", LoadTypes.ANY, Units.ANY, output_description="Base")
            if config.enabled and my_simulation_parameters.seconds_per_timestep == 900:
                self.add_output(self.component_name, "SlowOnly", LoadTypes.ANY, Units.ANY, output_description="SlowOnly")

    slow_rows = Tables.rows(Tables.interface(SlowStepComponent), "Outputs")
    assert "SlowOnly" in slow_rows and "`step_length` = 900 s" in slow_rows["SlowOnly"]

    class FineOnlyComponent(PhysicsComponent):
        def __init__(self, my_simulation_parameters: SimulationParameters, config: FlagToggleConfig) -> None:
            super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
            if my_simulation_parameters.seconds_per_timestep == 900:
                raise ValueError("900 s is refused")
            self.add_output(self.component_name, "Base", LoadTypes.ANY, Units.ANY, output_description="Base")

    fine_probes = ComponentProbes(FineOnlyComponent)
    assert fine_probes.refused[ComponentProbes.STEP_LENGTH] == ("900 s",)
    assert "`step_length` = 900 s." in Tables.interface(FineOnlyComponent)


def test_dynamic_channels_variation_across_probes_raises_error() -> None:
    """A DynamicComponent whose CHANNELS differ between configurations raises ComponentRecordError."""
    ch_a = DynamicConnectionChannel("a", frozenset({InandOutputType.ELECTRICITY_PRODUCTION}), LoadTypes.ELECTRICITY, Units.WATT, DispatchRule.FORBIDDEN)
    ch_b = DynamicConnectionChannel("b", frozenset({InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED}), LoadTypes.ELECTRICITY, Units.WATT, DispatchRule.FORBIDDEN)

    class VaryingDynComponent(DynamicComponent):
        CHANNELS: Tuple[DynamicConnectionChannel, ...] = (ch_a,)

        def __init__(self, my_simulation_parameters: SimulationParameters, config: FlagToggleConfig) -> None:
            super().__init__([], [], config.component_id.key, my_simulation_parameters, config, DisplayConfig())
            self.CHANNELS = (ch_a, ch_b) if config.enabled else (ch_a,)  # pylint: disable=invalid-name

    with pytest.raises(ComponentRecordError, match="different dynamic channels"):
        ComponentProbes(VaryingDynComponent)


def test_single_setting_file_not_found_raises_component_record_error() -> None:
    """A missing data file triggered by a single-setting probe raises ComponentRecordError rather than raw OSError."""
    class FnfComponent(PhysicsComponent):
        def __init__(self, my_simulation_parameters: SimulationParameters, config: FlagToggleConfig) -> None:
            super().__init__(config.component_id.key, my_simulation_parameters, config, DisplayConfig())
            if config.enabled:
                raise FileNotFoundError("missing_probe_asset.csv")

    with pytest.raises(ComponentRecordError, match="failed to load a file"):
        ComponentProbes(FnfComponent)


def test_write_checks_header_class_preserves_on_error_and_cli_reports_rejection(
    record_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Write rejects mismatched Class headers and leaves files intact on error; CLI write returns FILE_REJECTED."""
    ComponentRecord.write(GenericBoiler, record_path)
    original = record_path.read_text(encoding="utf-8")
    with pytest.raises(ComponentRecordError, match="names 'hisim.components.generic_boiler.GenericBoiler'"):
        ComponentRecord.write(Battery, record_path)
    assert record_path.read_text(encoding="utf-8") == original

    capsys.readouterr()
    assert main(["component-record", "write", "hisim.components.advanced_battery_bslib.Battery"]) == ExitCodes.FILE_REJECTED
    assert str(record_path) in capsys.readouterr().err
    assert record_path.read_text(encoding="utf-8") == original


def test_header_class_path_ignores_body_and_section_two_allows_extra_spaces() -> None:
    """``class_path_in`` inspects only the header, and section 2 matches ``check_criteria`` spacing."""
    body_only = "# Component record: Battery\n\n## 5. Behaviour\n\nClass: `hisim.components.advanced_battery_bslib.Battery`\n"
    with pytest.raises(ComponentRecordError, match="its header has no line"):
        ComponentRecord.class_path_in(body_only)

    skeleton = ComponentRecord.skeleton(ConditionalComponent).replace("## 2. Interface", "##  2. Interface").replace(
        "Meaning and sign of each port",
        "Also built with: `{has_pump: true, pump_power_in_watt: 50.0}`\n\nMeaning and sign of each port",
    )
    updated = ComponentRecord.updated(skeleton, ConditionalComponent)
    assert "PumpOnly" in Tables.rows(updated, "Outputs")


def test_check_rejects_empty_missing_root_empty_error_and_import_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Check rejects missing/empty record trees, empty-message exceptions, import RuntimeErrors, and continues past bugs."""
    monkeypatch.setattr(ComponentRecord, "REPOSITORY", tmp_path)
    assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
    assert "does not exist" in capsys.readouterr().err

    hisim_dir = tmp_path / "hisim"
    hisim_dir.mkdir()
    assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
    assert "no component records found" in capsys.readouterr().err

    bad_import_mod = tmp_path / "_tmp_bad_import_mod.py"
    bad_import_mod.write_text("raise RuntimeError('native lib failed')\n", encoding="utf-8")
    empty_err_mod = tmp_path / "_tmp_empty_err_mod.py"
    empty_err_mod.write_text("raise ValueError()\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        with pytest.raises(ValueError, match="native lib failed"):
            ClassLookup.imported("_tmp_bad_import_mod.Fake")
        (hisim_dir / "RECORD_BadImport.md").write_text("# R\n\nClass: `_tmp_bad_import_mod.Fake`\n", encoding="utf-8")
        (hisim_dir / "RECORD_EmptyErr.md").write_text("# R\n\nClass: `_tmp_empty_err_mod.Fake`\n", encoding="utf-8")
        (hisim_dir / "RECORD_BrokenBug.md").write_text(
            ComponentRecord.skeleton(BrokenChangeComponent), encoding="utf-8"
        )
        monkeypatch.setattr(ComponentRecord, "path_of", staticmethod(lambda _cls: hisim_dir / "RECORD_BrokenBug.md"))
        capsys.readouterr()
        assert main(["component-record", "check"]) == ExitCodes.FILE_REJECTED
        captured = capsys.readouterr()
        assert "RECORD_BadImport.md" in captured.err and "RECORD_EmptyErr.md" in captured.err and "RECORD_BrokenBug.md" in captured.err
        assert "unexpected internal bug" in captured.err
        assert "3 component record(s), 3 with faults." in captured.out
    finally:
        sys.modules.pop("_tmp_bad_import_mod", None)
        sys.modules.pop("_tmp_empty_err_mod", None)


def test_recorded_energy_system_components_match_their_generated_tables(tmp_path: Path) -> None:
    """Every component constructed by a recorded energy-system file has all static ports in its generated table."""
    system_path = ComponentRecord.REPOSITORY / "energy_systems" / "gas_boiler_household.energy_system.yaml"
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    params.result_directory = str(tmp_path)
    params.cache_directories = [str(tmp_path / "cache")]
    built = build_energy_system(system_path, params)
    blocks_by_class: Dict[Type[Component], str] = {}
    for wrapped in built.simulator.wrapped_components:
        component = wrapped.my_component
        cls = type(component)
        if cls not in blocks_by_class:
            blocks_by_class[cls] = Tables.interface(cls, *Tables.FURTHER.get(cls, []))
        block = blocks_by_class[cls]
        dynamic_names = {ch.field_name for ch in getattr(component, "dynamic_inputs", ())}
        input_rows = Tables.rows(block, "Inputs")
        output_rows = Tables.rows(block, "Outputs")
        for in_ch in component.inputs:
            if in_ch.field_name in dynamic_names or (isinstance(component, DynamicComponent) and in_ch.field_name not in input_rows):
                continue
            assert in_ch.field_name in input_rows, f"{cls.__name__}.{in_ch.field_name} missing from table"
        for out_ch in component.outputs:
            assert out_ch.field_name in output_rows, f"{cls.__name__}.{out_ch.field_name} missing from table"

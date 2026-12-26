"""Tests for the recorder: a Python setup in, an energy-system file out, and the file works.

The recorder is the only part of this format that runs backwards — everything else reads a file and
builds a system, and this reads a system and writes the file. That makes its failure mode a quiet
one: a file that looks plausible, loads, and describes something slightly different from the setup
it came from. So the tests here are almost all comparisons against the run itself rather than
against an expected text, and the three committed fixtures are compared against a fresh recording
rather than against a copy of themselves.

Three setups are recorded, chosen for the three shapes an input item can take: ``basic_household``
for bare defaults and explicit wires, ``dynamic_components`` for aggregator feeds carrying a control
back-channel, and ``automatic_default_connections`` for a system wired entirely by the simulator's
own automatic pass. Recording each of them runs its constructors — weather, load profiles — so it
happens once for the whole module and every test after that is an assertion on plain data.

Each test states the failure mode it catches.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Tuple

import pytest
import yaml
from dataclasses_json import dataclass_json

from hisim.cli import ExitCodes, main
from hisim.config import (
    ComponentID, ConfigBase, FactContribution, Many, Self, Sizable, Size,
    SizingContext, SizingRecordEntry, Sum, preset, preset_provenance, sized_field,
)
from hisim.energy_system.errors import EnergySystemRecordingError
from hisim.energy_system.path_resolver import PathResolver
from hisim.energy_system.record import ConfigBlockWriter, assert_no_sentinels
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system, write_records
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from hisim.energy_system.metadata import RunMetadata
from hisim.energy_system.model import AggregatorFeed, DefaultInputs, ExplicitWire
from hisim.energy_system.parity import ResolvedWire, WiringSnapshot
from hisim.energy_system.recording import (
    EntryConfigWriter, FactProviders, InputItemWriter, ObservedComponent, ObservedDispatch,
    ObservedFeed, ParameterFileLibrary, ParameterFileWriter, PortablePathGuard,
    RecordedSystem, RecordingResult, SizedFieldDecision, build, observe, record_setup,
)
from hisim.energy_system.recording.parameters import ParameterNormalisation
from hisim.energy_system.recording.session import RecordedFileWriter, RecordingSession
from hisim.energy_system.resolution import ResolvedDynamicConnection
from hisim.simulationparameters import SimulationParameters
from hisim.setup_rules.kinds import SetupKind
from hisim.setup_rules.rule import SetupRuleViolation


class Fixtures:
    """The setups these tests record, the parameters they run under, and where the twins live.

    The three setups are the smallest set covering the three input shapes; recording more would cost
    minutes and prove nothing this module does not already assert. The parameters are the shipped
    one-day file rather than a private copy, so that the committed twins and the command line
    documented in the README are produced by the same pair of inputs.
    """

    #: The repository root, from which every other path here is derived.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: Where the energy-system files live.
    ENERGY_SYSTEMS: ClassVar[Path] = ROOT / "energy_systems"

    #: Where the shared simulation-parameters files live.
    ROOT_PARAMETERS: ClassVar[Path] = ROOT / "simulation_parameters"

    #: One January day at a quarter-hour resolution, the pair every recording is run with.
    PARAMETERS: ClassVar[Path] = ROOT_PARAMETERS / "one_day_15min_export.simulation.yaml"

    #: The three synthetic setups recorded for this module, covering bare defaults + explicit wires,
    #: aggregator feeds with a control back-channel, and automatic default connections.
    RECORDED: ClassVar[Tuple[str, ...]] = (
        "basic_household",
        "dynamic_components",
        "automatic_default_connections",
    )

    #: The one energy system that is already a file, used where a wired simulator is needed and its
    #: provenance is beside the point.
    MOCKUP: ClassVar[Path] = ENERGY_SYSTEMS / "gas_boiler_household.energy_system.yaml"

    #: Synthetic Python setups generated in temporary directories so recorder tests stay self-contained.
    SETUP_SOURCES: ClassVar[Dict[str, str]] = {
        "basic_household": (
            '"""Synthetic household setup with presets, an unstamped component, defaults, and explicit wires."""\n'
            "from hisim.components.building import Building, BuildingConfig\n"
            "from hisim.components.generic_pv_system import PVSystem, PVSystemConfig\n"
            "from hisim.components.heating_curve import HeatingCurveController, HeatingCurveControllerConfig\n"
            "from hisim.components.random_numbers import RandomNumbers, RandomNumbersConfig\n"
            "from hisim.components.room_thermostat import RoomThermostat, RoomThermostatConfig\n"
            "from hisim.components.sumbuilder import SumBuilderConfig, SumBuilderForTwoInputs\n"
            "from hisim.components.weather import Weather, WeatherConfig\n"
            "from hisim.config import ComponentID, SizingContext, concrete\nfrom hisim.setup_rules.kinds import SetupKind\n\n"
            "def setup_function(my_sim, my_simulation_parameters=None):\n"
            "    my_sim.declare_setup_kind(SetupKind.DEMO)\n"
            "    my_sim.set_simulation_parameters(my_simulation_parameters)\n"
            "    w_cfg = WeatherConfig.preset_aachen('Weather')\n"
            "    weather = Weather(my_simulation_parameters=my_simulation_parameters, config=w_cfg)\n"
            "    t_cfg = RoomThermostatConfig.preset_reference_band('RoomThermostat')\n"
            "    thermostat = RoomThermostat(my_simulation_parameters=my_simulation_parameters, config=t_cfg)\n"
            "    href = concrete(w_cfg.heating_reference_temperature_in_celsius)\n"
            "    b_cfg = BuildingConfig.preset_german_single_family_home('Building').resolve(SizingContext(heating_reference_temperature_in_celsius=href))\n"
            "    building = Building(my_simulation_parameters=my_simulation_parameters, config=b_cfg)\n"
            "    c_cfg = HeatingCurveControllerConfig.preset_direct_room_heating('HeatingCurveController').resolve(SizingContext(\n"
            "        heating_reference_temperature_in_celsius=href, set_heating_temperature_in_celsius=t_cfg.set_heating_temperature_in_celsius,\n"
            "        heating_load_in_watt=building.my_building_information.max_thermal_building_demand_in_watt))\n"
            "    curve = HeatingCurveController(my_simulation_parameters=my_simulation_parameters, config=c_cfg)\n"
            "    curve.connect_only_predefined_connections(weather, thermostat)\n"
            "    building.connect_only_predefined_connections(weather, thermostat, curve)\n"
            "    pv_cfg = PVSystemConfig.preset_rooftop('PVSystem')\n"
            "    pv_cfg.power_in_watt = 5000.0\n"
            "    pv_cfg = pv_cfg.resolve(SizingContext(technical_room_location=concrete(b_cfg.technical_room_location)))\n"
            "    pv = PVSystem(my_simulation_parameters=my_simulation_parameters, config=pv_cfg)\n"
            "    pv.connect_only_predefined_connections(weather)\n"
            "    r1 = RandomNumbers(config=RandomNumbersConfig(ComponentID(name='RandomNumbers1'), minimum=10.0, maximum=20.0, seed=1), "
            "my_simulation_parameters=my_simulation_parameters)\n"
            "    r2 = RandomNumbers(config=RandomNumbersConfig(ComponentID(name='RandomNumbers2'), minimum=100.0, maximum=200.0, seed=2), "
            "my_simulation_parameters=my_simulation_parameters)\n"
            "    adder = SumBuilderForTwoInputs(config=SumBuilderConfig.preset_standard('Sum'), my_simulation_parameters=my_simulation_parameters)\n"
            "    adder.connect_input(adder.SumInput1, r1.component_name, r1.RandomOutput)\n"
            "    adder.connect_input(adder.SumInput2, r2.component_name, r2.RandomOutput)\n"
            "    for comp in (weather, thermostat, building, curve, pv, r1, r2, adder): my_sim.add_component(comp)\n"
        ),
        "dynamic_components": (
            '"""Synthetic dynamic setup with aggregator feeds and a battery control back-channel."""\n'
            "from hisim import loadtypes as lt; iot = lt.InandOutputType\nfrom hisim.components.advanced_battery_bslib import Battery, BatteryConfig\n"
            "from hisim.components.controller_l1_battery import BatteryController, BatteryControllerConfig\n"
            "from hisim.components.controller_l2_energy_management_system import EMSConfig, L2GenericEnergyManagementSystem\n"
            "from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig\n"
            "from hisim.config import SizingContext\nfrom hisim.setup_rules.kinds import SetupKind\n\n"
            "def setup_function(my_sim, my_simulation_parameters=None):\n"
            "    my_sim.declare_setup_kind(SetupKind.DEMO); my_sim.set_simulation_parameters(my_simulation_parameters); sp = my_simulation_parameters\n"
            "    ctrl = BatteryController(my_simulation_parameters=sp, config=BatteryControllerConfig.preset_pass_through('BatteryController1'))\n"
            "    b_cfg = BatteryConfig.preset_sized_to_pv('Battery1'); b_cfg.custom_pv_inverter_power_generic_in_watt = 5.0\n"
            "    b_cfg.custom_battery_capacity_generic_in_kilowatt_hour = 10.0; b_cfg.installation_location = lt.InstallationLocation.OUTDOORS\n"
            "    bat = Battery(my_simulation_parameters=sp, config=b_cfg.resolve(SizingContext())); bat.connect_only_predefined_connections(ctrl)\n"
            "    ems = L2GenericEnergyManagementSystem(my_simulation_parameters=sp, config=EMSConfig.preset_optimize_own_consumption('L2EMSElectricityController'))\n"
            "    for out, tag, wt in ((bat.AcBatteryPowerUsed, iot.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED, 1),\n"
            "        (bat.MaximumChargingPowerInWatt, iot.MAXIMUM_CHARGING_POWER, 999), (bat.MinimumChargingPowerInWatt, iot.MINIMUM_CHARGING_POWER, 999)):\n"
            "        ems.add_component_input_and_connect(source_object_name=bat.component_name, source_component_output=out,\n"
            "            source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT, source_tags=[lt.ComponentType.BATTERY, tag], source_weight=wt)\n"
            "    offer = ems.add_component_output(source_output_name='ElectricityOfferFromEMSInWatt', source_tags=[lt.ComponentType.BATTERY, iot.ELECTRICITY_TARGET],\n"
            "        source_weight=1, source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT, output_description='Offer for Battery1')\n"
            "    ctrl.connect_dynamic_input(ctrl.ElectricityOfferFromEMSInWatt, offer)\n"
            "    meter = ElectricityMeter(my_simulation_parameters=sp, config=ElectricityMeterConfig.preset_standard('ElectricityMeter'))\n"
            "    for comp in (ctrl, bat, ems): my_sim.add_component(comp)\n    my_sim.add_component(meter, connect_automatically=True)\n"
        ),
        "automatic_default_connections": (
            '"""Synthetic setup wired by automatic default connections."""\n'
            "from hisim import loadtypes as lt\nfrom hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig\n"
            "from hisim.components.generic_pv_system import PVSystem, PVSystemConfig\nfrom hisim.components.weather import Weather, WeatherConfig\n"
            "from hisim.config import SizingContext\nfrom hisim.setup_rules.kinds import SetupKind\n\n"
            "def setup_function(my_sim, my_simulation_parameters=None):\n"
            "    my_sim.declare_setup_kind(SetupKind.DEMO); my_sim.set_simulation_parameters(my_simulation_parameters)\n"
            "    weather = Weather(my_simulation_parameters=my_simulation_parameters, config=WeatherConfig.preset_aachen('Weather'))\n"
            "    pv_cfg = PVSystemConfig.preset_rooftop('PVSystem'); pv_cfg.power_in_watt = 5000.0; pv_cfg.installation_location = lt.InstallationLocation.OUTDOORS\n"
            "    pv = PVSystem(my_simulation_parameters=my_simulation_parameters, config=pv_cfg.resolve(SizingContext()))\n"
            "    meter = ElectricityMeter(my_simulation_parameters=my_simulation_parameters, config=ElectricityMeterConfig.preset_standard('ElectricityMeter'))\n"
            "    my_sim.add_component(weather); my_sim.add_component(pv, connect_automatically=True); my_sim.add_component(meter, connect_automatically=True)\n"
        ),
    }

    @classmethod
    def parameters(cls, result_directory: Path) -> SimulationParameters:
        """Reads the shipped parameters and points them at a directory the test owns.

        Args:
            result_directory: The test's temporary directory.

        Returns:
            The parameters of the run.
        """
        parameters = SimulationParametersReader.read(cls.PARAMETERS)
        parameters.result_directory = str(result_directory)
        return parameters

    @classmethod
    def write_setups(cls, directory: Path) -> Dict[str, Path]:
        """Writes the synthetic Python setup modules into ``directory``.

        Args:
            directory: Target directory for the generated setup files.

        Returns:
            Mapping from setup stem to its generated ``.py`` path.
        """
        paths: Dict[str, Path] = {}
        for stem in cls.RECORDED:
            path = directory / f"{stem}.py"
            path.write_text(cls.SETUP_SOURCES[stem], encoding="utf-8")
            paths[stem] = path
        return paths


class Synthetic:
    """Hand-written observations, for the judgements that must not need a whole simulation to check.

    Two of the recorder's rules are decisions about data rather than translations of it: whether a
    set of wires may be written as a bare item, and whether a name can be written at all. Both are
    reachable from a three-line observation, and checking them there is what makes the tests state
    the rule instead of hoping a fleet-sized recording happens to contain an instance of it.
    """

    #: Name of the consuming component in every synthetic observation.
    TARGET: ClassVar[str] = "Consumer"

    #: Name of the producing component in every synthetic observation.
    SOURCE: ClassVar[str] = "Producer"

    #: The class the consumer declares its defaults for, matching the producer's own class name.
    SOURCE_CLASS: ClassVar[str] = "Producer"

    #: Name of the aggregator in the observations that exercise the back-channel pairing.
    AGGREGATOR: ClassVar[str] = "Aggregator"

    #: The input port the aggregator grew for its one participant.
    GROWN_PORT: ClassVar[str] = "GrownInput"

    #: The producer output that feeds that port.
    MEASURED_OUTPUT: ClassVar[str] = "Power"

    @classmethod
    def config(cls, name: str) -> ConfigBase:
        """Builds the smallest configuration a component entry can carry.

        Args:
            name: The component's name, which is its whole identity here.

        Returns:
            A bare configuration object.
        """
        return ConfigBase(component_id=ComponentID(name=name))

    @classmethod
    def system(cls, wires: Tuple[Tuple[str, str], ...], declared: Tuple[Tuple[str, str], ...]) -> RecordedSystem:
        """Builds an observation of one producer feeding one consumer.

        Args:
            wires: The ``(target input, source output)`` pairs actually connected.
            declared: The pairs the consumer declares as its defaults for the producer's class.

        Returns:
            The observation.
        """
        producer = ObservedComponent(
            name=cls.SOURCE, class_path="tests.Producer", class_name=cls.SOURCE_CLASS,
            config=cls.config(cls.SOURCE), connect_automatically=False, default_connections={},
        )
        consumer = ObservedComponent(
            name=cls.TARGET, class_path="tests.Consumer", class_name="Consumer",
            config=cls.config(cls.TARGET), connect_automatically=True, default_connections={cls.SOURCE_CLASS: declared},
        )
        snapshot = WiringSnapshot(
            components=(cls.SOURCE, cls.TARGET),
            wires=tuple(sorted(ResolvedWire(cls.TARGET, ti, cls.SOURCE, so) for ti, so in wires)),
            unconnected_inputs=(),
        )
        return RecordedSystem(
            setup="tests/synthetic.py", components=(producer, consumer), wiring=snapshot,
            simulation_parameters=SimulationParameters.one_day_only(2021, 900), setup_kind=SetupKind.DEMO,
        )

    @classmethod
    def aggregator(
        cls,
        feed_weight: int,
        dispatch_weights: Tuple[int, ...],
        transfer_defaults: Tuple[str, ...] = (),
    ) -> RecordedSystem:
        """Builds an observation of one producer feeding an aggregator that grew a port for it.

        The aggregator carries one feed and as many unread control outputs as ``dispatch_weights``
        names, which is the shape the back-channel pairing has to decide: none of them names a
        consumer, so the pairing falls back to the participant's class and the feed's weight.

        Args:
            feed_weight: The weight of the aggregator's feed from the producer.
            dispatch_weights: One weight per control output the aggregator grew, all of them
                created for the producer's class and read by nobody.
            transfer_defaults: The producer's outputs the aggregator reads by its own declaration as a physics
                component taking energy in (``ObservedComponent.transfer_defaults``); empty for one that observes.

        Returns:
            The observation, with the aggregator second so that it is the component asked.
        """
        producer = ObservedComponent(
            name=cls.SOURCE, class_path="tests.Producer", class_name=cls.SOURCE_CLASS,
            config=cls.config(cls.SOURCE), connect_automatically=False, default_connections={},
        )
        aggregator = ObservedComponent(
            name=cls.AGGREGATOR, class_path="tests.Aggregator", class_name="Aggregator",
            config=cls.config(cls.AGGREGATOR), connect_automatically=False, default_connections={},
            feeds=(ObservedFeed(port_label=cls.GROWN_PORT, source_output=cls.MEASURED_OUTPUT, tags=(), weight=feed_weight),),
            dispatches=tuple(
                ObservedDispatch(
                    port_label=f"Dispatch{index}", weight=weight, source_component_class=cls.SOURCE_CLASS, consumer=None, target_input=None
                )
                for index, weight in enumerate(dispatch_weights, start=1)
            ),
            transfer_defaults={cls.SOURCE: transfer_defaults} if transfer_defaults else {},
        )
        snapshot = WiringSnapshot(
            components=(cls.SOURCE, cls.AGGREGATOR),
            wires=(ResolvedWire(cls.AGGREGATOR, cls.GROWN_PORT, cls.SOURCE, cls.MEASURED_OUTPUT),),
            unconnected_inputs=(),
        )
        return RecordedSystem(
            setup="tests/synthetic.py", components=(producer, aggregator), wiring=snapshot,
            simulation_parameters=SimulationParameters.one_day_only(2021, 900), setup_kind=SetupKind.DEMO,
        )

    @classmethod
    def two_participants_on_one_weight(cls) -> RecordedSystem:
        """Builds an aggregator with two participants of different classes on one weight, only one of them steered.

        The heat pump reads the control output grown for it; the electric heater's output is read by nobody. The
        aggregator allows both at weight 2 because their component types differ, as its own default weights do.

        Returns:
            The observation, with the aggregator last.
        """
        participants = (("HeatPump", "GrownFromHeatPump"), ("ElectricHeater", "GrownFromElectricHeater"))
        producers = tuple(
            ObservedComponent(
                name=name, class_path=f"tests.{name}", class_name=name,
                config=cls.config(name), connect_automatically=False, default_connections={},
            )
            for name, _port in participants
        )
        aggregator = ObservedComponent(
            name=cls.AGGREGATOR, class_path="tests.Aggregator", class_name="Aggregator",
            config=cls.config(cls.AGGREGATOR), connect_automatically=False, default_connections={},
            feeds=tuple(ObservedFeed(port_label=port, source_output=cls.MEASURED_OUTPUT, tags=(), weight=2) for _name, port in participants),
            dispatches=(
                ObservedDispatch(port_label="DispatchToHeatPump_Target", weight=2, source_component_class=None, consumer="HeatPump", target_input="Target"),
                ObservedDispatch(port_label="DispatchToElectricHeater", weight=2, source_component_class=None, consumer=None, target_input=None),
            ),
        )
        wires = [ResolvedWire(cls.AGGREGATOR, port, name, cls.MEASURED_OUTPUT) for name, port in participants]
        wires.append(ResolvedWire("HeatPump", "Target", cls.AGGREGATOR, "DispatchToHeatPump_Target"))
        snapshot = WiringSnapshot(components=("HeatPump", "ElectricHeater", cls.AGGREGATOR), wires=tuple(sorted(wires)), unconnected_inputs=())
        return RecordedSystem(
            setup="tests/synthetic.py", components=(*producers, aggregator), wiring=snapshot,
            simulation_parameters=SimulationParameters.one_day_only(2021, 900), setup_kind=SetupKind.DEMO,
        )

    @classmethod
    def items(cls, wires: Tuple[Tuple[str, str], ...], declared: Tuple[Tuple[str, str], ...]) -> Tuple[Any, ...]:
        """Builds the consumer's input items for one synthetic observation.

        Args:
            wires: The pairs actually connected.
            declared: The pairs the consumer declares as its defaults.

        Returns:
            The consumer's input items.
        """
        system = cls.system(wires, declared)
        return InputItemWriter(system).items(system.components[1])


def fingerprint(simulator: Any) -> List[Any]:
    """Renders everything about a wired simulator that an observation could possibly disturb.

    Component order, every configuration's own dump, every port's name and the source it resolved
    to, and an aggregator's grown-port bookkeeping: if reading a simulator changed any of it, the
    run afterwards would produce different numbers than the run without the reading, and the
    recorder would be measuring its own footprint.

    Args:
        simulator: The wired simulator.

    Returns:
        A plain, comparable rendering of its whole state.
    """
    rendered: List[Any] = []
    for wrapper in simulator.wrapped_components:
        component = wrapper.my_component
        rendered.append(
            (
                component.component_name,
                sorted(component.config.to_dict().items(), key=repr),
                [(port.field_name, port.src_object_name, port.src_field_name) for port in component.inputs],
                [port.field_name for port in component.outputs],
                [dataclasses.astuple(entry) for entry in getattr(component, "my_component_inputs", [])],
                [dataclasses.astuple(entry) for entry in getattr(component, "my_component_outputs", [])],
                wrapper.connect_automatically,
            )
        )
    return rendered


@pytest.fixture(name="synthetic_setups", scope="module")
def synthetic_setups_fixture(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Path]:
    """Writes the three synthetic setup modules once for the whole module.

    Args:
        tmp_path_factory: pytest's per-module temporary directory factory.

    Returns:
        Paths of the generated setup files, keyed by setup stem.
    """
    return Fixtures.write_setups(tmp_path_factory.mktemp("setups"))


@pytest.fixture(name="recordings", scope="module")
def recordings_fixture(
    tmp_path_factory: pytest.TempPathFactory, synthetic_setups: Dict[str, Path]
) -> Dict[str, RecordingResult]:
    """Records the three synthetic setups once for the whole module.

    Args:
        tmp_path_factory: pytest's per-module temporary directory factory.
        synthetic_setups: The generated synthetic Python setup paths.

    Returns:
        The recordings, keyed by setup stem.
    """
    directory = tmp_path_factory.mktemp("recorded")
    return {
        setup: record_setup(synthetic_setups[setup], Fixtures.parameters(directory / "results" / setup), directory)
        for setup in Fixtures.RECORDED
    }


@pytest.mark.base
def test_observing_a_wired_system_changes_nothing_about_it(tmp_path: Path) -> None:
    """Catches the observation writing to the very objects it is supposed to only read.

    The recorder is normally used on a simulator that is about to run, so an observation that
    sorted a list in place, appended a port or replaced a configuration would change the numbers the
    run produces — and the recording would then describe a system nobody else ever sees.
    """
    built = build_energy_system(Fixtures.MOCKUP, Fixtures.parameters(tmp_path / "results"))
    before = fingerprint(built.simulator)

    recorded = observe(built.simulator, setup="tests")

    assert fingerprint(built.simulator) == before
    assert recorded.wiring == WiringSnapshot.from_simulator(built.simulator)
    assert isinstance(recorded.components, tuple)


@pytest.mark.base
@pytest.mark.parametrize("setup", Fixtures.RECORDED)
def test_the_recorded_components_are_the_ones_the_setup_built(
    setup: str, recordings: Dict[str, RecordingResult]
) -> None:
    """Catches a component being dropped, renamed, reordered or invented on the way into the file.

    The entry's key is the component's whole identity in this format — the string every input item,
    every reference and every result column uses — so a key that is not the runtime name verbatim
    would silently rewire the system rather than describe it.
    """
    result = recordings[setup]

    assert list(result.model.components) == list(result.observed.wiring.components)
    assert not result.model.groups
    for name, observed in zip(result.model.components, result.observed.components):
        assert name == observed.name
        assert observed.config.component_id.building is None
        assert observed.config.component_id.unit is None
        assert result.model.components[name].class_path == observed.class_path


@pytest.mark.base
@pytest.mark.parametrize("setup", Fixtures.RECORDED)
def test_a_recording_states_values_and_claims_nothing_else(
    setup: str, recordings: Dict[str, RecordingResult]
) -> None:
    """Catches a recording growing an intent it cannot have observed.

    A sentinel would be a value that escaped a configuration unresolved; a sizing source would claim
    a provenance no observation can see; a group or a variant would claim that some parts of the
    household belong together, which is a person's judgement. All are absent by construction, and
    this is where that construction is checked rather than assumed.

    A field a law computed and this system can compute again is not a sentinel in the file either
    (A-P3.1, revised in review of #745): the recorder writes no line for it at all and the preset it
    came from carries the ``AUTO``, so the blanket refusal that guarded the twins before that
    decision still guards them unchanged.
    """
    result = recordings[setup]

    assert_no_sentinels(result.model)
    assert result.model.groups == {}
    assert "variants" not in result.text
    for name, entry in result.model.all_components().items():
        assert entry.sizing_sources == {}, name
        assert entry.constructor is None, name
        assert entry.preset is not None or entry.config, name


@pytest.mark.base
def test_a_preset_appears_as_a_preset_and_an_unconverted_class_as_a_full_block(
    recordings: Dict[str, RecordingResult],
) -> None:
    """Catches the two configuration branches collapsing into one.

    A class carrying preset provenance must be written as that preset plus what the setup changed,
    because that is the whole point of converting it; a class carrying none must be written out in
    full, because guessing which preset a value set came from would be an inference. A recording
    that wrote every class out in full would keep passing every other test in this module.
    """
    result = recordings["basic_household"]
    entries = result.model.all_components()
    stamped = {observed.name for observed in result.observed.components if preset_provenance(observed.config)}

    assert stamped, "the fixture no longer contains a converted class, so this test proves nothing"
    assert set(entries) - stamped, "the fixture no longer contains an unconverted class"
    for name, entry in entries.items():
        assert (entry.preset is not None) == (name in stamped), name
        if name not in stamped:
            assert entry.config, name


@pytest.mark.base
def test_a_preset_the_setup_did_not_touch_is_written_as_the_preset_plus_what_it_left_open(
    recordings: Dict[str, RecordingResult],
) -> None:
    """Catches the sparse diff degenerating into a full dump under a preset name.

    An entry whose configuration is the preset verbatim is complete with the preset alone, and
    writing the block anyway would make every future preset change invisible in the diff — which is
    exactly what the per-batch re-recording of the conversion work is supposed to show. The fields the
    preset leaves open are sized the same way when the file is built, so none of them is written. A key
    appearing here means the diff started dumping.
    """
    entry = recordings["basic_household"].model.all_components()["Building"]

    assert entry.preset == "german_single_family_home"
    assert not entry.config


@pytest.mark.base
def test_a_bare_item_is_written_only_where_the_wires_are_the_declared_defaults() -> None:
    """Catches the bare item being written from the automatic-connection flag instead of the wires.

    A setup may ask the simulator for a component's defaults and then add a wire on top. Writing the
    bare item because the flag was set would drop that wire on the next run, and the file would
    still load, still build and describe a different system.
    """
    declared = (("First", "Out1"), ("Second", "Out2"))

    exact = Synthetic.items(declared, declared)
    reduced = Synthetic.items((("First", "Out1"),), declared)
    extended = Synthetic.items(declared + (("Third", "Out3"),), declared)

    assert exact == (DefaultInputs(source=Synthetic.SOURCE),)
    assert reduced == (ExplicitWire(source=Synthetic.SOURCE, input="First", output="Out1"),)
    assert all(isinstance(item, ExplicitWire) for item in extended)
    assert len(extended) == 3


@pytest.mark.base
def test_an_aggregator_feed_carries_its_tags_weight_kind_and_back_channel(
    recordings: Dict[str, RecordingResult], tmp_path: Path
) -> None:
    """Catches a feed losing what the aggregator ranks it by, or its control signal.

    A feed is the one item whose meaning is entirely in its qualifiers: the tags choose the channel,
    the weight the rank, the component type the participant's kind and the dispatch block the
    back-channel. The derived port names must not be written — they are the format's own — so the
    check that they are right is that building the file creates exactly them.
    """
    result = recordings["dynamic_components"]
    feeds = result.model.all_components()["L2EMSElectricityController"].inputs
    battery = next(item for item in feeds if item.source == "Battery1")

    assert isinstance(battery, AggregatorFeed)
    assert battery.output == "AcBatteryPowerUsed"
    assert battery.component_type == "BATTERY"
    assert battery.tags == ("ELECTRICITY_CONSUMPTION_EMS_CONTROLLED",)
    assert battery.weight == 1
    assert battery.dispatch is not None
    assert battery.dispatch.target_input == "ElectricityOfferFromEMSInWatt"
    assert battery.dispatch.target_component == "BatteryController1"

    built = build_energy_system(result.path, Fixtures.parameters(tmp_path / "results"))
    aggregator = next(
        wrapper.my_component
        for wrapper in built.simulator.wrapped_components
        if wrapper.my_component.component_name == "L2EMSElectricityController"
    )
    ports = {port.field_name for port in aggregator.inputs} | {port.field_name for port in aggregator.outputs}
    expected_input = ResolvedDynamicConnection.AGGREGATOR_INPUT_TEMPLATE.format(
        source_output=battery.output, source_name=battery.source
    )
    expected_output = ResolvedDynamicConnection.DISPATCH_OUTPUT_TEMPLATE.format(
        source_name=battery.source, target_input=battery.dispatch.target_input
    )
    assert {expected_input, expected_output} <= ports


@pytest.mark.base
@pytest.mark.parametrize("setup", Fixtures.RECORDED)
def test_a_recorded_file_is_written_in_the_one_canonical_style(
    setup: str, recordings: Dict[str, RecordingResult]
) -> None:
    """Catches the recorder writing a file the format's own writer would write differently.

    The rule of this format is that re-emitting a file reproduces it, and a generated file has no
    excuse for being the exception. It holds of the body, up to the trailing comments a twin's
    pinned lines carry: those are a rendering of the sizing record and nothing reads them back, so a
    line reproduces when it equals the canonical one or is the canonical one with a comment
    appended.
    """
    result = recordings[setup]
    header, body = RecordedFileWriter.split(result.text)
    canonical = dump_energy_system(load_energy_system(result.path))

    assert header.count("\n") == 2
    assert len(body.splitlines()) == len(canonical.splitlines())
    for written, expected in zip(body.splitlines(), canonical.splitlines()):
        assert written == expected or written.startswith(f"{expected} #"), written


@pytest.mark.base
@pytest.mark.parametrize("setup", Fixtures.RECORDED)
def test_the_committed_twin_is_what_recording_produces_today(
    setup: str, recordings: Dict[str, RecordingResult], synthetic_setups: Dict[str, Path], tmp_path: Path
) -> None:
    """Catches a twin drifting away from what fresh recording produces.

    Compares the module-level recording against a fresh baseline recording in an independent
    directory: the comparison is of canonical body bytes and wiring, so hash-order drift,
    format-string float drift, or timestamp leakage fails it immediately.
    """
    baseline = record_setup(synthetic_setups[setup], Fixtures.parameters(tmp_path / "results"), tmp_path / "baseline")
    _, body = RecordedFileWriter.split(recordings[setup].text)
    _, expected = RecordedFileWriter.split(baseline.text)

    assert body == expected
    assert recordings[setup].observed.wiring == baseline.observed.wiring


@pytest.mark.base
def test_recording_the_same_setup_twice_produces_the_same_bytes(
    synthetic_setups: Dict[str, Path], tmp_path: Path
) -> None:
    """Catches non-determinism that a single recording cannot show.

    Set iteration, dictionary order under a different hash seed and a float rendered through a
    format string all produce a stable file within one process and an unstable one across two. The
    freshness job compares across machines, so the cheapest approximation of it is two recordings.
    """
    setup = synthetic_setups["dynamic_components"]
    first = record_setup(setup, Fixtures.parameters(tmp_path / "one" / "results"), tmp_path / "one")
    second = record_setup(setup, Fixtures.parameters(tmp_path / "two" / "results"), tmp_path / "two")

    assert RecordedFileWriter.split(first.text)[1] == RecordedFileWriter.split(second.text)[1]
    for value in first.model.all_components()["Battery1"].config.values():
        if isinstance(value, float):
            assert float(repr(value)) == value


@pytest.mark.base
def test_the_realized_record_of_a_recording_re_executes_unchanged(
    recordings: Dict[str, RecordingResult], tmp_path: Path
) -> None:
    """Catches a recorded file that builds but does not reproduce itself.

    Building a file proves it is legal; re-executing its own realized record proves it decides
    nothing on the second run. A recording that left one field for the sizing kernel would pass
    every other test here and quietly produce a different number a year later.

    The production ``EF-61`` check inside ``write_records`` already compares the re-run against
    the record it was handed, but a test that relies on it alone asserts nothing of its own and
    would keep passing if that check were weakened or skipped. So the two written records are
    compared here as well, on the part that decides reproduction: the component entries, with
    every value the second run realized. The two ``source_`` metadata keys are excluded, because
    the second run legitimately started from a different file than the first.
    """
    built = build_energy_system(recordings["basic_household"].path, Fixtures.parameters(tmp_path / "results"))
    record_path, _, _, _ = write_records(built, str(tmp_path / "record"))

    rerun = build_energy_system(Path(record_path), Fixtures.parameters(tmp_path / "again"), rerun=True)
    rerun_path, _, _, _ = write_records(rerun, str(tmp_path / "record-again"))

    first = load_energy_system(Path(record_path))
    second = load_energy_system(Path(rerun_path))
    assert second.all_components() == first.all_components()
    assert RunMetadata.without_sources(second.metadata) == RunMetadata.without_sources(first.metadata)


@pytest.mark.base
def test_a_port_name_that_cannot_be_referenced_is_refused_rather_than_written() -> None:
    """Catches an unwritable name being sanitized into something the runtime does not answer to.

    An input item names the producing port as the dotted half of a reference, and the format's
    reference grammar accepts identifiers only. Rewriting such a name inside the recorder would make
    the file's ports and the run's result columns disagree, which is precisely what the migration's
    parity comparison exists to detect.
    """
    with pytest.raises(EnergySystemRecordingError) as failure:
        Synthetic.items((("Target", "Random Numbers"),), ())

    assert failure.value.error_id.value == "EF-R1"
    assert "Random Numbers" in str(failure.value)


@pytest.mark.base
def test_a_component_carrying_a_building_identity_is_refused() -> None:
    """Catches a district system being recorded into a file that cannot express it.

    An entry's key is rebuilt into a plain ``ComponentID`` with no building and no unit, so a
    component that had one would come back a different component — and the electricity meter
    branches on exactly that field. Refusing is what turns a silent behaviour change into a stop.
    """
    system = Synthetic.system((), ())
    qualified = dataclasses.replace(
        system.components[0], config=ConfigBase(component_id=ComponentID(name="Meter", building="BUI2"))
    )
    system = dataclasses.replace(system, components=(qualified,) + system.components[1:])

    with pytest.raises(EnergySystemRecordingError) as failure:
        build(system, "synthetic")

    assert failure.value.error_id.value == "EF-R2"
    assert "BUI2" in str(failure.value)


@pytest.mark.base
def test_two_control_outputs_the_weight_cannot_tell_apart_are_refused_rather_than_guessed() -> None:
    """Catches an arbitrary pairing wiring one participant's control signal to another.

    An aggregator that grew two control outputs for one participant class names neither of their
    consumers when nobody reads them, so the feed's weight is the only thing left to tell them
    apart. Where it does not, writing whichever came first would produce a twin that loads, builds
    and controls the wrong device, and writing no back-channel at all would turn a controlled
    participant into a measured one. Both are silent, so the recording stops instead.
    """
    system = Synthetic.aggregator(feed_weight=1, dispatch_weights=(1, 1))

    with pytest.raises(EnergySystemRecordingError) as failure:
        InputItemWriter(system)

    assert failure.value.error_id.value == "EF-R11"
    assert Synthetic.AGGREGATOR in str(failure.value)
    assert Synthetic.SOURCE in str(failure.value)


@pytest.mark.base
def test_a_feed_with_no_control_output_at_all_is_recorded_as_a_measured_participant() -> None:
    """Catches the ambiguity refusal swallowing the participant an aggregator only measures.

    Nothing to pair is not the same as too much to pair: an aggregator that publishes no control
    output for a participant really does only measure it, whatever the feed's weight says, and the
    format spells that as a feed without a dispatch block. Refusing it would make every such system
    unrecordable.
    """
    system = Synthetic.aggregator(feed_weight=1, dispatch_weights=())

    items = InputItemWriter(system).items(system.components[1])

    assert len(items) == 1
    feed = items[0]
    assert isinstance(feed, AggregatorFeed)
    assert feed.source == Synthetic.SOURCE
    assert feed.weight == 1
    assert feed.dispatch is None


@pytest.mark.base
def test_two_participants_on_one_weight_each_keep_their_own_control_output() -> None:
    """Catches a feed paired with another participant's control output because the two share a weight.

    The heat pump reads its own output, so that output is the heat pump's; the electric heater's feed at the same
    weight must pair with its own unread output, not take the heat pump's. Pairing by weight first would write the
    heater a back-channel into the heat pump's input, a twin that controls the wrong device or does not reload.
    """
    system = Synthetic.two_participants_on_one_weight()
    writer = InputItemWriter(system)

    feeds = {item.source: item for item in writer.items(system.components[-1]) if isinstance(item, AggregatorFeed)}

    assert feeds["HeatPump"].dispatch is not None
    assert feeds["HeatPump"].dispatch.target_input == "Target"
    assert feeds["HeatPump"].dispatch.target_component is None
    assert feeds["ElectricHeater"].dispatch is not None
    assert feeds["ElectricHeater"].dispatch.target_input is None


@pytest.mark.base
def test_a_physics_component_s_feed_of_its_declared_transfer_is_written_as_a_bare_item() -> None:
    """A building's feed of a tank's heat into its heated zone is one bare item naming the tank (D-h).

    The building grows the input by its own declaration, from the port the tank's output declares, and a file's bare
    item expands to the same feed; so every twin lists each tank under the building, whatever the house. Catches the
    feed transcribed in full, which a reader cannot tell from a hand-made wire.
    """
    system = Synthetic.aggregator(feed_weight=999, dispatch_weights=(), transfer_defaults=(Synthetic.MEASURED_OUTPUT,))

    assert InputItemWriter(system).items(system.components[1]) == (DefaultInputs(source=Synthetic.SOURCE),)


@pytest.mark.base
@pytest.mark.parametrize(
    ("feed_weight", "transfer_defaults"),
    [(1, ("Power",)), (999, ("Power", "Heat")), (999, ("Heat",))],
    ids=["ranked", "one output of two", "another output"],
)
def test_a_feed_that_is_not_exactly_the_declared_transfer_is_written_in_full(
    feed_weight: int, transfer_defaults: Tuple[str, ...]
) -> None:
    """A ranked feed, or feeds that read more, less or other outputs than declared, stay transcribed.

    Catches a bare item that would expand on the next run to other wires than the ones recorded.
    """
    system = Synthetic.aggregator(feed_weight=feed_weight, dispatch_weights=(), transfer_defaults=transfer_defaults)

    (item,) = InputItemWriter(system).items(system.components[1])
    assert isinstance(item, AggregatorFeed)


@pytest.mark.base
def test_an_absolute_path_under_a_path_named_key_is_refused_naming_the_setup_and_component() -> None:
    """Catches the recorder writing a file that resolves on the machine that produced it alone.

    Symbolisation turns every path below a registered root into its ``${var}`` spelling, so a value
    still absolute afterwards lies below no root and would make the twin unusable everywhere else.
    The guard runs the structural validator's own scan, so this also catches the two coming to
    disagree about which keys name a location; what it adds is the setup and the component, which
    a person re-recording a fleet needs and a load-time failure cannot give.
    """
    with pytest.raises(EnergySystemRecordingError) as failure:
        PortablePathGuard.check(
            {"nested": {"cache_directory": "/scratch/somewhere"}}, "Battery", "tests/synthetic.py"
        )

    assert failure.value.error_id.value == "EF-R3"
    assert "tests/synthetic.py" in str(failure.value)
    assert "Battery" in str(failure.value)
    assert "/scratch/somewhere" in str(failure.value)


@pytest.mark.base
def test_a_recording_refuses_to_overwrite_a_file_it_did_not_write(tmp_path: Path) -> None:
    """Catches a hand-authored energy system being destroyed by a recording that shares its stem.

    Re-recording a twin over its predecessor has to keep working, because that is how the fleet is
    refreshed, and the recorder's own header line is what tells the two cases apart. A file without
    it is somebody's own system, and it cannot be brought back by re-recording anything.
    """
    session = RecordingSession(tmp_path / "basic_household.py", tmp_path)
    session.path.parent.mkdir(parents=True, exist_ok=True)
    session.path.write_text("# a system somebody wrote\nschema_version: 1\n", encoding="utf-8")

    with pytest.raises(EnergySystemRecordingError) as failure:
        session.refuse_to_overwrite_a_hand_authored_file()

    assert failure.value.error_id.value == "EF-R12"
    assert str(session.path) in str(failure.value)

    session.path.write_text(
        RecordedFileWriter.header("basic_household.py", "p.simulation.yaml", tmp_path),
        encoding="utf-8",
    )
    session.refuse_to_overwrite_a_hand_authored_file()


@pytest.mark.base
def test_a_system_the_build_rules_refuse_is_never_recorded(tmp_path: Path) -> None:
    """Catches the recorder writing a twin of a system that a run refuses before its first step.

    The setup connects an input of load type electricity to an output of load type heating; the connection itself
    judges nothing, so the recorder runs the build rules a run runs (``CB-04`` here) and writes no file.
    """
    setup = tmp_path / "broken_connection.py"
    setup.write_text(
        "from hisim import loadtypes as lt\n"
        "from hisim.setup_rules.kinds import SetupKind\n"
        "from tests.test_component_kinds import DeviceProbe, KindProbe\n\n\n"
        "def setup_function(my_sim, my_simulation_parameters=None):\n"
        "    my_sim.declare_setup_kind(SetupKind.DEMO)\n"
        "    my_sim.set_simulation_parameters(my_simulation_parameters)\n"
        "    source = DeviceProbe(my_simulation_parameters, 'Source', [])\n"
        "    source.value_output.load_type = lt.LoadTypes.HEATING\n"
        "    reader = DeviceProbe(my_simulation_parameters, 'Reader', [])\n"
        "    reader.add_input(reader.component_name, 'In', lt.LoadTypes.ELECTRICITY, lt.Units.ANY, True)\n"
        "    reader.connect_input('In', 'Source', KindProbe.Value)\n"
        "    my_sim.add_component(source)\n"
        "    my_sim.add_component(reader)\n",
        encoding="utf-8",
    )
    session = RecordingSession(setup, tmp_path / "out")

    with pytest.raises(SetupRuleViolation) as refusal:
        session.record(Fixtures.parameters(tmp_path / "results"))

    assert [fault.code for fault in refusal.value.faults] == ["CB-04"]
    assert not session.path.exists()


@pytest.mark.base
def test_a_written_parameter_file_reads_its_country_back_as_the_string_it_was(tmp_path: Path) -> None:
    """Catches a string scalar being written bare and coming back as a different type.

    YAML resolves an unquoted scalar by its spelling, so a country of ``none`` comes back as
    ``None`` and one of ``2022`` as an integer. The recorder compares a run's normalised parameters
    against those of every file beside it to decide whether it may share one, and a file that does
    not read back as what was written would never match itself: every recording would write another
    copy of the same parameters.
    """
    for country in ("none", "DE"):
        parameters = SimulationParameters.one_day_only(2021, 900)
        parameters.country = country
        normalised = ParameterNormalisation.normalise(parameters)
        path = tmp_path / f"{country}.simulation.yaml"
        path.write_text(ParameterFileWriter.text(normalised), encoding="utf-8")

        assert yaml.safe_load(path.read_text(encoding="utf-8"))["country"] == country
        assert ParameterFileLibrary.read(path) == normalised


@pytest.mark.base
def test_the_command_line_records_a_setup_and_defaults_to_the_shipped_directory(
    synthetic_setups: Dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Catches the verb being unreachable, or writing its twins somewhere nobody looks for them.

    The recorder is only useful as a command, and the default output directory is part of the
    contract: a twin belongs beside the exemplar and the shared parameter files, because that is
    where every consumer of this format — the freshness job, the golden runs, a person — looks.
    """
    code = main(
        ["energy-system", "record", str(synthetic_setups["dynamic_components"]), str(Fixtures.PARAMETERS), "--out", str(tmp_path)]
    )

    written = tmp_path / f"dynamic_components{RecordedFileWriter.SUFFIX}"
    assert code == ExitCodes.OK
    assert written.exists()
    assert str(written) in capsys.readouterr().out
    assert RecordingSession.default_output_directory(Fixtures.ROOT / "any.py") == Fixtures.ENERGY_SYSTEMS


@dataclass_json
@dataclass
class _RoofConfig(ConfigBase):
    """A fixture provider: it declares the roof area the array beside it is sized from.

    It exists so that the recorder's provider lookup has something to find. The number itself is
    beside the point; what the tests turn on is whether this component is in the recorded system
    or not, which is exactly the question A-P3.1 makes the ``AUTO`` decision depend on.
    """

    component_id: ComponentID
    roof_area_in_m2: float = 100.0

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_energy_system_recording._RoofConfig"


_RoofConfig.SIZING_CONTRIBUTIONS = (
    FactContribution(
        facts=("roof_area_in_m2",),
        compute=lambda config, ctx: {"roof_area_in_m2": config.roof_area_in_m2},
    ),
)


@dataclass_json
@dataclass
class _ArrayConfig(ConfigBase):
    """A fixture consumer with a preset, one plain field and one field a law computes.

    The three shapes the recorder has to tell apart all live on this one class: the preset's own
    value for ``label``, the law's value for ``power_in_watt``, and whatever a setup assigns on top
    of either.
    """

    component_id: ComponentID
    label: str = "array"
    power_in_watt: Sizable[float] = sized_field(rule=2.0 * Size.ROOF_AREA_IN_M2)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_energy_system_recording._ArrayConfig"

    @preset
    @classmethod
    def preset_rooftop(cls, name: str) -> "_ArrayConfig":
        """The array as the fixture's preset builds it, with its power left to the law.

        Args:
            name: The instance name, which becomes the configuration's identity.

        Returns:
            The unresolved configuration.
        """
        return cls(component_id=ComponentID(name=name))


@dataclass_json
@dataclass
class _BoilerConfig(ConfigBase):
    """A fixture consumer whose preset overrides the class law on one of its two sized fields.

    This is the pellet boiler in miniature: the class sizes the minimum at a flat zero, and the
    ``pellets`` preset replaces that rule with a twelfth of the sibling maximum. It exists so that
    the recorder's judgement about a preset-owned law can be tested without the real boiler's
    fifteen other fields.
    """

    component_id: ComponentID
    maximal_thermal_power_in_watt: Sizable[float] = sized_field(rule=10.0 * Size.ROOF_AREA_IN_M2)
    minimal_thermal_power_in_watt: Sizable[float] = sized_field(rule=0.0)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_energy_system_recording._BoilerConfig"

    @preset
    @classmethod
    def preset_pellets(cls, name: str) -> "_BoilerConfig":
        """The boiler with the preset's own modulation law on its minimal power.

        Args:
            name: The instance name, which becomes the configuration's identity.

        Returns:
            The unresolved configuration, whose minimal power holds a law object rather than a
            number.
        """
        return cls(
            component_id=ComponentID(name=name),
            minimal_thermal_power_in_watt=Self("maximal_thermal_power_in_watt") * (1 / 12),
        )


@dataclass_json
@dataclass
class _BankConfig(ConfigBase):
    """A fixture consumer whose one sized field sums a fact over every provider, as the battery does.

    The battery's capacity is ``Sum(Many(Size.PV_PEAK_POWER_IN_WATT))`` over every array beside it; this is that
    law in miniature, summing the roof area of every roof, so the recorder's judgement about a many read can be
    tested against the fixture's two roofs.
    """

    component_id: ComponentID
    capacity: Sizable[float] = sized_field(rule=Sum(Many(Size.ROOF_AREA_IN_M2)))

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_energy_system_recording._BankConfig"

    @preset
    @classmethod
    def preset_summed(cls, name: str) -> "_BankConfig":
        """The bank as the fixture's preset builds it, with its capacity left to the summing law.

        Args:
            name: The instance name, which becomes the configuration's identity.

        Returns:
            The unresolved configuration.
        """
        return cls(component_id=ComponentID(name=name))


class Sized:
    """The smallest recorded system in which one field is computed from another component's fact.

    Every test of the ``AUTO`` decision needs the same three things — a resolved consumer, a set of
    components that either does or does not declare the fact its law read, and the writer that puts
    the two together — and building them per test would hide the one line each test is about.
    """

    #: Name of the component whose configuration is written.
    ARRAY: ClassVar[str] = "Array"

    #: Name of the component declaring the fact the array's law reads.
    ROOF: ClassVar[str] = "Roof"

    #: Name of the component whose preset sizes one field with a law of its own.
    BOILER: ClassVar[str] = "Boiler"

    #: The roof area the fixture sizes against, and the law's factor over it.
    AREA: ClassVar[float] = 100.0

    #: What the law therefore produces, stated here so a test can name it without recomputing it.
    POWER: ClassVar[float] = 200.0

    @classmethod
    def array(cls) -> Any:
        """Builds the array's configuration through its preset and resolves it.

        Returns:
            The resolved configuration, carrying its preset stamp and its sizing record.
        """
        return _ArrayConfig.preset_rooftop(cls.ARRAY).resolve(SizingContext(roof_area_in_m2=cls.AREA))

    @classmethod
    def observed(cls, name: str, config: Any) -> ObservedComponent:
        """Wraps one configuration as the observation the recorder reads.

        Args:
            name: The component's runtime name.
            config: Its configuration.

        Returns:
            The observed component.
        """
        return ObservedComponent(
            name=name,
            class_path=f"tests.{name}",
            class_name=name,
            config=config,
            connect_automatically=False,
            default_connections={},
        )

    @classmethod
    def writer(cls, *components: ObservedComponent) -> Any:
        """Builds the entry writer over a recorded system consisting of the given components.

        Args:
            components: The observed components of the system, in registration order.

        Returns:
            The writer, carrying the provider lookup those components produce.
        """
        return EntryConfigWriter(
            ConfigBlockWriter(PathResolver.default()), FactProviders.of(components)
        )

    @classmethod
    def written(cls, config: Any, *others: ObservedComponent) -> Any:
        """Writes the array's entry in a system that also holds the given other components.

        Args:
            config: The array's configuration.
            others: The rest of the system, which is what decides whether the fact has a provider.

        Returns:
            The entry configuration: the members written and the decisions behind them.
        """
        array = cls.observed(cls.ARRAY, config)
        writer = cls.writer(array, *others)
        return writer.fields(cls.ARRAY, config, "tests/synthetic.py")


@pytest.mark.base
def test_a_computed_field_whose_facts_have_a_provider_is_left_to_the_preset() -> None:
    """Catches the recorder writing down a value its own preset would produce again.

    A twin that states 200.0 reproduces one roof and can be reused for no other, which is what
    A-P3.1 changed; and a twin that states ``AUTO`` there restates what ``preset: rooftop`` already
    means, which is what its revision dropped. With the fact's provider in the system the field gets
    no line: the preset's own sentinel answers it and the file computes a different number for a
    different building. The decision survives all the same, because the session still holds the
    written file to the value the run produced.
    """
    written = Sized.written(Sized.array(), Sized.observed(Sized.ROOF, _RoofConfig(ComponentID(name=Sized.ROOF))))

    assert "power_in_watt" not in written.members.get(EntryConfigWriter.CONFIG_KEY, {})
    decision = written.decisions[0]
    assert decision.auto
    assert decision.comment() is None
    assert decision.value == Sized.POWER
    assert decision.sources == (f"{Sized.ROOF}.roof_area_in_m2",)


@pytest.mark.base
def test_a_field_left_to_the_preset_leaves_the_entry_with_nothing_but_its_preset() -> None:
    """Catches an empty ``config`` block surviving into the file once its one line is dropped.

    The array deviates from its preset in exactly one field and that field is now omitted, so the
    entry has nothing left to say but which preset it came from. A ``config: {}`` written beside it
    would be the same noise the revision of A-P3.1 removed, one level up.
    """
    written = Sized.written(Sized.array(), Sized.observed(Sized.ROOF, _RoofConfig(ComponentID(name=Sized.ROOF))))

    assert written.members == {EntryConfigWriter.PRESET_KEY: "rooftop"}


@pytest.mark.base
def test_a_field_the_preset_sized_with_its_own_law_is_left_out_and_keeps_that_law() -> None:
    """Catches the recorder pinning a number that omission would have reproduced anyway.

    While the recorder wrote an explicit ``AUTO`` this field had to stay concrete, because the bare
    word replaces whatever the preset put in the field with the *class* law — a twelfth of the
    maximum would have become the class default of zero. Omission does the opposite: the preset
    builds the field holding its own ``SizingLaw`` and the resolver evaluates that object, so the
    line is not only unnecessary but the one thing that could lose the preset's rule. Both halves
    are asserted here — the recorder leaves no line, and rebuilding the preset the way the executor
    does reproduces the run's number rather than the class law's zero.
    """
    context = SizingContext(roof_area_in_m2=Sized.AREA)
    resolved = _BoilerConfig.preset_pellets(Sized.BOILER).resolve(context)
    boiler = Sized.observed(Sized.BOILER, resolved)
    roof = Sized.observed(Sized.ROOF, _RoofConfig(ComponentID(name=Sized.ROOF)))

    written = Sized.writer(boiler, roof).fields(Sized.BOILER, resolved, "tests/synthetic.py")

    assert written.members == {EntryConfigWriter.PRESET_KEY: "pellets"}
    minimal = next(d for d in written.decisions if d.field == "minimal_thermal_power_in_watt")
    assert minimal.auto
    assert minimal.comment() is None
    assert minimal.value == Sized.AREA * 10.0 / 12
    rebuilt = _BoilerConfig.preset_pellets(Sized.BOILER).resolve(context)
    assert rebuilt.minimal_thermal_power_in_watt == minimal.value


@pytest.mark.base
def test_a_computed_field_whose_fact_nobody_provides_stays_a_number_and_says_why() -> None:
    """Catches a twin writing ``AUTO`` for a value the file could not possibly compute again.

    While a provider class is unconverted its fact has nobody to answer it, so leaving the field to
    the preset's sentinel would make the file refuse to load rather than make it reusable. The
    number stays, and the comment names the missing fact so that the line is visibly waiting for a
    conversion rather than silently pinned for ever — a pinned line is the one kind of annotated
    line a twin still writes.
    """
    written = Sized.written(Sized.array())

    assert written.members[EntryConfigWriter.CONFIG_KEY]["power_in_watt"] == Sized.POWER
    assert written.decisions[0].comment() == "pinned: no provider of roof_area_in_m2 in this system yet"
    assert not written.decisions[0].auto


@pytest.mark.base
def test_a_field_the_setup_assigned_after_resolving_stays_a_plain_override() -> None:
    """Catches an authored value being handed back to a law that would overwrite it.

    A field can be in the sizing record and still not be the law's: a setup that assigns it after
    resolving has decided the value itself. Writing ``AUTO`` there would silently replace the
    author's number with the law's on the next run, which is the one way this decision could change
    what a twin means.
    """
    config = Sized.array()
    config.power_in_watt = 999.0

    written = Sized.written(config, Sized.observed(Sized.ROOF, _RoofConfig(ComponentID(name=Sized.ROOF))))

    assert written.members[EntryConfigWriter.CONFIG_KEY]["power_in_watt"] == 999.0
    assert written.decisions == ()


@pytest.mark.base
def test_an_unstamped_configuration_is_written_out_in_full_with_no_sizing_decision() -> None:
    """Catches the sizing decision leaking into the branch that has no preset to deviate from.

    A class with no preset is written as a complete literal block, and nothing about it is decided:
    the entry names no preset an omitted field could fall back on, so a missing line in it would be
    a value the file cannot rebuild. Unconverted classes therefore stay exactly as they were.
    """
    roof = _RoofConfig(ComponentID(name=Sized.ROOF))
    written = Sized.writer(Sized.observed(Sized.ROOF, roof)).fields(Sized.ROOF, roof, "tests/synthetic.py")

    assert EntryConfigWriter.PRESET_KEY not in written.members
    assert written.members[EntryConfigWriter.CONFIG_KEY]["roof_area_in_m2"] == Sized.AREA
    assert written.decisions == ()


@pytest.mark.base
def test_a_recorded_auto_field_that_resolves_to_another_number_fails_the_recording(tmp_path: Path) -> None:
    """Catches the twin's central claim being made without being checked.

    Leaving a field to its preset asserts that the laws and the declared contributions reproduce the
    context the setup built by hand. When they do not — a fact bound to a provider that says
    something else, an archetype value that never reached the contributing component — the file
    quietly simulates a different system. Pinning the number instead would make the two agree by refusing to compare
    them, so the recording fails and names both.
    """
    config = Sized.array()
    decision = SizedFieldDecision(Sized.ARRAY, "power_in_watt", "2.0 * Size.ROOF_AREA_IN_M2", 4321.0)
    session = RecordingSession(tmp_path / "basic_household.py", tmp_path)

    with pytest.raises(EnergySystemRecordingError) as failure:
        session.check_resizing(Rebuilt([(Sized.ARRAY, config)]), (decision,))

    assert failure.value.error_id.value == "EF-R13"
    message = str(failure.value)
    assert "Array.power_in_watt" in message
    assert "4321.0" in message and str(Sized.POWER) in message
    assert "2.0 * Size.ROOF_AREA_IN_M2" in message


@pytest.mark.base
def test_a_check_against_a_component_the_file_does_not_hold_fails_instead_of_passing() -> None:
    """Catches the resizing check comparing a run's value against a component that is not there.

    The lookup used to fall back to ``None``, which is a value an optional sized field really can
    hold: a decision whose law computed nothing then agreed with a system that contained neither
    the component nor the field, and the twin's central claim was never tested for exactly the
    fields whose value was hardest to reproduce. It is its own refusal now, and a separate code,
    because the finding is not "the laws compute another number" but "the file is not what the
    recorder thought it wrote".
    """
    decision = SizedFieldDecision(Sized.ARRAY, "power_in_watt", "2.0 * Size.ROOF_AREA_IN_M2", None)
    session = RecordingSession(Fixtures.ROOT / "basic_household.py", Fixtures.ENERGY_SYSTEMS)

    with pytest.raises(EnergySystemRecordingError) as failure:
        session.check_resizing(Rebuilt([("Roof", _RoofConfig(ComponentID(name="Roof")))]), (decision,))

    assert failure.value.error_id.value == "EF-R14"
    assert Sized.ARRAY in str(failure.value)


@pytest.mark.base
def test_a_check_against_a_field_the_rebuilt_class_does_not_have_fails_instead_of_passing() -> None:
    """Catches the same fall-back one level in: the component is there, the field is not.

    ``getattr(config, field, None)`` made a renamed or deleted field indistinguishable from a field
    holding ``None``, and reported "resolves it to None" for every other value, which points a
    reader at the law rather than at the missing field. The absence is now named as such.
    """
    decision = SizedFieldDecision(Sized.ARRAY, "gone_in_watt", "2.0 * Size.ROOF_AREA_IN_M2", None)
    session = RecordingSession(Fixtures.ROOT / "basic_household.py", Fixtures.ENERGY_SYSTEMS)

    with pytest.raises(EnergySystemRecordingError) as failure:
        session.check_resizing(Rebuilt([(Sized.ARRAY, Sized.array())]), (decision,))

    assert failure.value.error_id.value == "EF-R14"
    assert "gone_in_watt" in str(failure.value)


@pytest.mark.base
def test_a_fact_two_recorded_components_declare_keeps_the_number_and_names_both() -> None:
    """Catches a twin becoming ambiguous in the name of becoming reusable.

    Leaving the field out binds it to whichever component answers the fact, and with two of them
    declaring it a file that says nothing has said nothing about which. A twin writes no
    ``sizing_sources`` block, so it cannot say; the number therefore stays, and the comment names
    both providers so a reader can see why the line has not gone the way its neighbours did.
    """
    roofs = [
        Sized.observed(name, _RoofConfig(ComponentID(name=name))) for name in (Sized.ROOF, "OtherRoof")
    ]

    written = Sized.written(Sized.array(), *roofs)

    assert written.members[EntryConfigWriter.CONFIG_KEY]["power_in_watt"] == Sized.POWER
    assert written.decisions[0].comment() == (
        f"pinned: roof_area_in_m2 is declared by {Sized.ROOF}, OtherRoof, "
        "and a twin writes no sizing_sources"
    )


@pytest.mark.base
def test_a_field_summed_over_every_provider_is_left_to_the_preset_beside_two_providers() -> None:
    """Catches a battery beside two arrays pinned to its number, so editing an array no longer resizes it.

    One provider of a fact read once makes a file that names nobody ambiguous; a law that sums every provider
    (``Sum(Many(...))``) is not, because the file sums every provider it holds. A setup that summed both roofs is
    therefore recorded as its preset alone, and the decision names both roofs as its sources.
    """
    names = (Sized.ROOF, "OtherRoof")
    roofs = [Sized.observed(name, _RoofConfig(ComponentID(name=name))) for name in names]
    bank = _BankConfig.preset_summed("Bank").resolve(SizingContext(roof_area_in_m2=(100.0, 50.0)))

    written = Sized.writer(Sized.observed("Bank", bank), *roofs).fields("Bank", bank, "tests/synthetic.py")

    assert written.members == {EntryConfigWriter.PRESET_KEY: "summed"}
    (decision,) = written.decisions
    assert decision.auto
    assert decision.value == 150.0
    assert decision.sources == tuple(f"{name}.roof_area_in_m2" for name in names)


@pytest.mark.base
def test_a_field_summed_over_some_of_the_providers_keeps_the_number_and_says_how_many() -> None:
    """Catches a battery sized to one of two arrays recorded as sized to both.

    A file without ``sizing_sources`` sums every provider, so a setup that summed fewer than the system holds
    cannot be left to the preset: the re-run would size a different battery. The number stays, and the comment
    says how many values were summed and who declares the fact.
    """
    roofs = [Sized.observed(name, _RoofConfig(ComponentID(name=name))) for name in (Sized.ROOF, "OtherRoof")]
    bank = _BankConfig.preset_summed("Bank").resolve(SizingContext(roof_area_in_m2=(100.0,)))

    written = Sized.writer(Sized.observed("Bank", bank), *roofs).fields("Bank", bank, "tests/synthetic.py")

    assert written.members[EntryConfigWriter.CONFIG_KEY]["capacity"] == 100.0
    assert written.decisions[0].comment() == (
        f"pinned: roof_area_in_m2: the law summed 1 value(s), 2 components declare it ({Sized.ROOF}, OtherRoof), "
        "and a twin writes no sizing_sources"
    )


@pytest.mark.base
def test_the_values_a_many_read_summed_are_counted_in_both_forms_of_the_sizing_record() -> None:
    """Catches a count that misses the fact engine's per-provider inputs, so a battery beside two arrays is pinned.

    A configuration the fact engine resolved records one ``("<provider>.<fact>", value)`` input per provider; one a
    setup resolved against a hand-built context records one ``(fact, (value, ...))`` input. Both count the values
    summed; a sibling field (``self.<field>``) and another fact count nothing.
    """
    fact = "pv_peak_power_in_watt"
    bound = SizingRecordEntry(
        field="capacity",
        law="Sum(Many(Size.PV_PEAK_POWER_IN_WATT))",
        facts_read=(fact,),
        value=6.0,
        inputs=(
            (f"PVSouth.{fact}", 4000.0),
            (f"PVWest.{fact}", 2000.0),
            (f"self.{fact}", 1.0),
            ("Building.roof_area_in_m2", 100.0),
        ),
    )
    hand_built = dataclasses.replace(bound, inputs=((fact, (4000.0, 2000.0)),))

    assert EntryConfigWriter.values_read(bound, fact) == 2
    assert EntryConfigWriter.values_read(hand_built, fact) == 2


@pytest.mark.base
def test_a_recording_that_fails_its_own_check_leaves_nothing_at_the_twins_path(
    recordings: Dict[str, RecordingResult], synthetic_setups: Dict[str, Path], tmp_path: Path
) -> None:
    """Catches a refused recording leaving a loadable, wrong twin behind for the next reader.

    The file used to be written first and verified second, so an EF-R13 refusal — the one that says
    the laws do not reproduce the setup's context — left the very file it had just refused sitting
    at the path everything else trusts, where the next freshness check would compare against it. The
    text is verified from a staging file beside the target now, and only a verification that passed
    renames it into place, so a failure leaves the directory exactly as it found it.
    """
    recorded = recordings["basic_household"]
    session = RecordingSession(synthetic_setups["basic_household"], tmp_path)
    wrong = SizedFieldDecision("Weather", "location", "Size.LOCATION", "Nowhere")

    with pytest.raises(EnergySystemRecordingError) as failure:
        session.write(recorded.text, str(tmp_path), recorded.parameters.path, (wrong,))

    assert failure.value.error_id.value == "EF-R13"
    assert not session.path.exists()
    assert not list(tmp_path.glob("*.yaml"))


@dataclass
class Configured:
    """The resolved configurations of a rebuilt system, as the executor hands them over.

    It carries the same raising lookup the real ``ConfiguredSystem`` does, because the check under
    test depends on that behaviour: a component the file does not hold has to raise rather than
    answer ``None``.
    """

    configs: List[Tuple[str, Any]]

    def config_of(self, name: str) -> Any:
        """Returns one component's configuration, as ``ConfiguredSystem.config_of`` does.

        Args:
            name: The component's name.

        Returns:
            Its configuration.

        Raises:
            KeyError: When no component of that name was built.
        """
        for component_name, config in self.configs:
            if component_name == name:
                return config
        raise KeyError(name)


@dataclass
class Rebuilt:
    """The one thing the resizing check reads off a build: its resolved configurations.

    A stand-in rather than a real build, because the check is about comparing two numbers and
    building a whole energy system to produce the second one would test the executor instead. The
    real path is exercised by every recording in this module, all of which run the check.
    """

    def __init__(self, configs: List[Tuple[str, Any]]) -> None:
        """Stores the configurations under the attribute the check reads.

        Args:
            configs: The ``(name, configuration)`` pairs of the rebuilt system.
        """
        self.configured = Configured(configs)

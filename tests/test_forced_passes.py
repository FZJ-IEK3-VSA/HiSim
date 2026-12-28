"""A forced pass keeps the decision of a step, and the physics still calculates and keeps the state of the step.

The simulator restores every component before each pass. From the 13th pass on it forces the step: a controller holds the
decision of the last unforced pass, and a device calculates as before. A component that returned early in a forced pass
kept its outputs, but its state was the one from before the step: an electrolyzer published hydrogen that its total
never counted, and a controller's start-up countdown stood still.

Checked here for the hydrogen devices, the direct electric heater, the four hydrogen controllers and the example controller:

* a device gives the same outputs and keeps the same state in a forced pass as in an unforced one with the same inputs;
* a controller publishes and keeps in a forced pass, whatever the inputs, what the last unforced pass decided;
* in a loop that never settles, run by the real simulator, every device total grows by what the step published.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, NamedTuple, Tuple

import pytest
from dataclasses_json import dataclass_json
from scipy.interpolate import interp1d

from hisim import component as cp, loadtypes as lt
from hisim.components.controller_l1_electrolyzer_h2 import ElectrolyzerController, ElectrolyzerControllerConfig
from hisim.components.controller_l1_example_controller import SimpleController, SimpleControllerConfig
from hisim.components.controller_l1_fuel_cell import FuelCellController, FuelCellControllerConfig
from hisim.components.controller_l2_ptx_energy_management_system import PTXController, PTXControllerConfig, PtxOperationMode
from hisim.components.controller_l2_xtp_fuel_cell_ems import XTPController, XTPControllerConfig, XtpOperationMode
from hisim.components.generic_electric_heating import ElectricHeating, ElectricHeatingConfig
from hisim.components.generic_electrolyzer_h2 import Electrolyzer, ElectrolyzerConfig
from hisim.components.generic_fuel_cell import FuelCell, FuelCellConfig
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.contracts.energy_ports import FluidLoop
from hisim.contracts.setup_kind import SetupKind
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from hisim.subcomponents.pumps import ControllerLiftPump
from tests.part_load_rigs import AllInputsRig

pytestmark = pytest.mark.base

Inputs = Dict[str, float]


class Build:
    """Builds the components under test at 60 s; the hydrogen machines are small enough to ramp over several steps."""

    PARAMETERS: ClassVar[SimulationParameters] = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)

    @classmethod
    def electrolyzer(cls) -> Electrolyzer:
        """Return the 987 kW electrolyzer of the recorded system, slowed down to 59 kW of ramp per step."""
        config = ElectrolyzerConfig(
            component_id=ComponentID(name="Electrolyzer"), electrolyzer_type="PEM", nom_load=987.0, max_load=1028.225,
            nom_h2_flow_rate=18.875, faraday_eff=0.999, i_cell_nom=2.0, ramp_up_rate=0.001, ramp_down_rate=0.001,
        )
        return Electrolyzer(my_simulation_parameters=cls.PARAMETERS, config=config)

    @classmethod
    def fuel_cell(cls) -> FuelCell:
        """Return a 10.3 kW fuel cell that ramps by 0.6 kW per step."""
        config = FuelCellConfig(
            component_id=ComponentID(name="FuelCell"), type="PEM", nom_output_in_kilowatt=10.3, max_output_in_kilowatt=8.81,
            min_output_in_kilowatt=0.0, nom_h2_flow_rate_in_m3_per_h=0.647, faraday_eff=0.98, i_cell_nom_in_ampere_per_cm2=0.7,
            ramp_up_rate_in_percent_per_s=0.001, ramp_down_rate_in_percent_per_s=0.001,
        )
        return FuelCell(my_simulation_parameters=cls.PARAMETERS, config=config)

    @classmethod
    def electric_heater(cls) -> ElectricHeating:
        """Return a 10 kW direct electric heater for the rooms."""
        config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
        config.with_domestic_hot_water_preparation = False
        config.maximum_electric_power_w = 10000.0
        return ElectricHeating(my_simulation_parameters=cls.PARAMETERS, config=config, my_display_config=DisplayConfig())

    @classmethod
    def electrolyzer_controller(cls) -> ElectrolyzerController:
        """Return the controller of the electrolyzer, with a cold start of two steps to the lowest load."""
        config = ElectrolyzerControllerConfig(
            component_id=ComponentID(name="ElectrolyzerController"), nom_load=987.0, min_load=205.462, max_load=1028.225,
            standby_load=41.225, warm_start_time=30.0, cold_start_time=576.0,
        )
        return ElectrolyzerController(my_simulation_parameters=cls.PARAMETERS, config=config)

    @classmethod
    def fuel_cell_controller(cls) -> FuelCellController:
        """Return the controller of the fuel cell, with a cold start of two steps to the lowest output."""
        config = FuelCellControllerConfig(
            component_id=ComponentID(name="FuelCellController"), nom_output=10.0, min_output=2.0, max_output=8.8,
            standby_load=1.0, warm_start_time=300.0, cold_start_time=600.0,
        )
        return FuelCellController(my_simulation_parameters=cls.PARAMETERS, config=config)

    @classmethod
    def ptx_controller(cls) -> PTXController:
        """Return the PtX controller in the mode that counts the standby time."""
        config = PTXControllerConfig(
            component_id=ComponentID(name="PTXController"), nom_load=987.0, min_load=205.462, max_load=1028.225,
            standby_load=41.225, operation_mode=PtxOperationMode.STANDBY_AND_OFF_LOAD,
        )
        return PTXController(my_simulation_parameters=cls.PARAMETERS, config=config)

    @classmethod
    def xtp_controller(cls) -> XTPController:
        """Return the XtP controller in the mode that counts the standby time."""
        config = XTPControllerConfig(
            component_id=ComponentID(name="XTPController"), operation_mode=XtpOperationMode.STANDBY_AND_OFF_LOAD
        )
        return XTPController(my_simulation_parameters=cls.PARAMETERS, config=config)

    @classmethod
    def example_controller(cls) -> SimpleController:
        """Return the example controller, which switches a heater at two fill levels."""
        return SimpleController(cls.PARAMETERS, SimpleControllerConfig.preset_standard("SimpleController"))


class Case(NamedTuple):
    """One component, the inputs of the steps before, and two different inputs of the step under test."""

    build: Callable[[], Any]
    before: List[Inputs]
    inputs: Inputs
    other_inputs: Inputs


class Passes:
    """Runs single passes of a component on fake inputs, in the simulator's order: save, then restore and calculate."""

    #: Types of the attributes that can hold a state: numbers, and the NamedTuples of the controllers.
    STATE_TYPES: ClassVar[Tuple[type, ...]] = (int, float, tuple)
    #: Types of the attributes that are fixed for the run: names, wiring, settings, the curves and the pump of the devices.
    FIXED_TYPES: ClassVar[Tuple[type, ...]] = (
        str, type(None), cp.ComponentInput, cp.ComponentOutput, FluidLoop, ConfigBase, DisplayConfig, SimulationParameters, interp1d,
        ControllerLiftPump,
    )
    #: What every output holds before a pass, so that an output the pass does not write shows.
    NOT_WRITTEN: ClassVar[float] = -987654.0

    @classmethod
    def outcome(cls, case: Case, passes: List[Tuple[Inputs, bool]]) -> Tuple[Inputs, Dict[str, Any], Dict[str, Any]]:
        """Run the steps before and then one step with the given passes.

        Args:
            case: The component and its steps before.
            passes: The inputs of each pass of the step and whether it is forced.

        Returns:
            The outputs after the last pass, the state saved before the step and the state saved after it.
        """
        component = case.build()
        component.i_prepare_simulation()
        stsv, fakes = AllInputsRig.build(component)
        for timestep, inputs in enumerate(case.before):
            component.i_save_state()
            component.i_restore_state()
            AllInputsRig.step(component, stsv, fakes, inputs, timestep=timestep)
        component.i_save_state()
        before = cls.saved_state(component)
        outputs: Inputs = {}
        for inputs, forced in passes:
            component.i_restore_state()
            for output in component.outputs:
                stsv.values[output.global_index] = cls.NOT_WRITTEN
            outputs = AllInputsRig.step(component, stsv, fakes, inputs, timestep=len(case.before), force_convergence=forced)
        component.i_save_state()
        return outputs, before, cls.saved_state(component)

    @classmethod
    def saved_state(cls, component: Any) -> Dict[str, Any]:
        """Return every attribute of the component that can hold a state, by name.

        An attribute that is neither of :attr:`STATE_TYPES` nor of :attr:`FIXED_TYPES`, nor a list or dictionary of the
        latter, fails the test, so that no state is left out unseen.
        """
        state: Dict[str, Any] = {}
        for name, value in vars(component).items():
            if name == "default_connections":  # the declared wiring
                continue
            if isinstance(value, cls.STATE_TYPES):
                state[name] = value
                continue
            items = value if isinstance(value, list) else list(value.values()) if isinstance(value, dict) else [value]
            assert all(isinstance(item, cls.FIXED_TYPES) for item in items), f"is {name} of {type(component).__name__} a state?"
        return state


DEVICES: Dict[str, Case] = {
    "Electrolyzer": Case(
        build=Build.electrolyzer,
        before=[{"LoadInput": 205.462, "InputState": 1.0}] * 5,
        inputs={"LoadInput": 700.0, "InputState": 1.0},
        other_inputs={"LoadInput": 230.0, "InputState": 1.0},
    ),
    "FuelCell": Case(
        build=Build.fuel_cell,
        before=[{"DemandProfile": 3.0, "ControlSignal": 1.0}] * 5,
        inputs={"DemandProfile": 7.6, "ControlSignal": 1.0},
        other_inputs={"DemandProfile": 3.2, "ControlSignal": 1.0},
    ),
    "ElectricHeating": Case(
        build=Build.electric_heater,
        before=[],
        inputs={"HeatingMode": 1.0, "TheoreticalHeatingDemand": 3000.0, "TheoreticalHeatingEnergyDemand": 50.0},
        other_inputs={"HeatingMode": 1.0, "TheoreticalHeatingDemand": 6000.0, "TheoreticalHeatingEnergyDemand": 100.0},
    ),
}

CONTROLLERS: Dict[str, Case] = {
    "ElectrolyzerController": Case(  # running, then switched off, which counts a cycle and curtails the offer
        build=Build.electrolyzer_controller,
        before=[{"ProvidedLoadInWatt": 800_000.0}] * 5,
        inputs={"ProvidedLoadInWatt": 20_000.0},
        other_inputs={"ProvidedLoadInWatt": 900_000.0},
    ),
    "ElectrolyzerController starting": Case(  # one step of the start-up countdown
        build=Build.electrolyzer_controller,
        before=[{"ProvidedLoadInWatt": 800_000.0}],
        inputs={"ProvidedLoadInWatt": 800_000.0},
        other_inputs={"ProvidedLoadInWatt": 0.0},
    ),
    "FuelCellController": Case(
        build=Build.fuel_cell_controller,
        before=[{"DemandProfile": 8.0}] * 5,
        inputs={"DemandProfile": 0.5},
        other_inputs={"DemandProfile": 6.0},
    ),
    "FuelCellController starting": Case(
        build=Build.fuel_cell_controller,
        before=[{"DemandProfile": 8.0}],
        inputs={"DemandProfile": 8.0},
        other_inputs={"DemandProfile": 0.0},
    ),
    "PTXController": Case(  # the standby time and the energy from the battery go on
        build=Build.ptx_controller,
        before=[{"RESLoad": 500.0}, {"RESLoad": 10.0}],
        inputs={"RESLoad": 20.0},
        other_inputs={"RESLoad": 600.0},
    ),
    "XTPController": Case(
        build=Build.xtp_controller,
        before=[{"DemandLoad": 5000.0}, {"DemandLoad": 500.0}],
        inputs={"DemandLoad": 400.0},
        other_inputs={"DemandLoad": 6000.0},
    ),
    "SimpleController": Case(  # the heater runs, then the full storage switches it off
        build=Build.example_controller,
        before=[{"FillLevelPercent": 0.2}],
        inputs={"FillLevelPercent": 1.0},
        other_inputs={"FillLevelPercent": 0.5},
    ),
}


@pytest.mark.parametrize("name", DEVICES)
def test_a_device_calculates_in_a_forced_pass(name: str) -> None:
    """Catches a device whose forced pass holds old outputs or leaves the state of the step before."""
    case = DEVICES[name]
    for inputs in (case.inputs, case.other_inputs):
        expected = Passes.outcome(case, [(inputs, False)])

        assert Passes.outcome(case, [(case.inputs, False), (inputs, True)]) == expected
        if case.before:
            assert expected[2] != expected[1], "the step must change the state, or the test shows nothing"


@pytest.mark.parametrize("name", ["Electrolyzer", "FuelCell"])
def test_no_pass_reads_a_file(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a pass that opens and parses the curve data again, which would dominate the time of the whole component."""
    case = DEVICES[name]
    component = case.build()
    component.i_prepare_simulation()
    stsv, fakes = AllInputsRig.build(component)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a pass opened a file")

    monkeypatch.setattr(Path, "open", refuse)
    assert max(AllInputsRig.step(component, stsv, fakes, case.inputs).values()) > 0.0


@pytest.mark.parametrize("name", CONTROLLERS)
def test_a_controller_holds_its_last_free_decision_and_the_state_with_it(name: str) -> None:
    """Catches a forced pass that decides anew, and one after which the step ends in the state it began with."""
    case = CONTROLLERS[name]
    decided = Passes.outcome(case, [(case.other_inputs, False), (case.inputs, False)])

    assert decided[2] != decided[1], "the step must change the state, or the test shows nothing"
    assert decided[2] != Passes.outcome(case, [(case.other_inputs, False)])[2], "the two inputs must be decided differently"
    for forced_inputs in (case.inputs, case.other_inputs):
        passes = [(case.other_inputs, False), (case.inputs, False), (forced_inputs, True), (forced_inputs, True)]
        assert Passes.outcome(case, passes) == decided


@pytest.mark.parametrize("name", CONTROLLERS)
def test_a_controller_publishes_the_command_of_its_initial_state(name: str) -> None:
    """Catches a first state whose phase and command disagree: standby must ask for the standby load from the start on."""
    controller = CONTROLLERS[name].build()
    stsv, fakes = AllInputsRig.build(controller)

    published = AllInputsRig.step(controller, stsv, fakes, {}, force_convergence=True)

    if isinstance(controller, PTXController):
        assert (published["PowerToSystem"], published["PowerToBattery"]) == (41.225, -41.225)
    elif isinstance(controller, XTPController):
        assert (published["DemandToSystem"], published["PowerFromThird"]) == (1.0, -1000.0)
    else:
        assert max(published.values()) == 0.0


@dataclass_json
@dataclass
class SwingingOfferConfig(ConfigBase):
    """The offer while the device draws or gives little, the offer while it draws or gives much, and the limit between."""

    MAIN_CLASS = "tests.test_forced_passes.SwingingOffer"

    component_id: ComponentID
    offer_at_little_use: float
    offer_at_much_use: float
    limit_of_use_in_watt: float


class SwingingOffer(cp.PhysicsComponent):
    """Withdraws its offer as soon as the device uses it, so the loop through the controller never settles."""

    MODELS_NO_DEVICE: ClassVar[bool] = True
    #: The power the device draws or gives, in W.
    Use: ClassVar[str] = "Use"
    #: The power offered to, or demanded from, the device, in the unit its controller reads.
    Offer: ClassVar[str] = "Offer"

    def __init__(self, my_simulation_parameters: SimulationParameters, config: SwingingOfferConfig) -> None:
        """Declare the input and the output.

        Args:
            my_simulation_parameters: Simulation parameters of the run.
            config: The two offers and the limit.
        """
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.settings = config
        self.use_input: cp.ComponentInput = self.add_input(
            self.component_name, self.Use, lt.LoadTypes.ANY, lt.Units.ANY, mandatory=True
        )
        self.offer_output: cp.ComponentOutput = self.add_output(
            self.component_name, self.Offer, lt.LoadTypes.ANY, lt.Units.ANY, output_description="The offer."
        )

    def i_save_state(self) -> None:
        """Save nothing."""

    def i_restore_state(self) -> None:
        """Restore nothing."""

    def i_prepare_simulation(self) -> None:
        """Prepare nothing."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Check nothing."""

    def write_to_report(self) -> List[str]:
        """Return no report lines."""
        return []

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Offer little when much is used, and much when little is used."""
        much = stsv.get_input_value(self.use_input) > self.settings.limit_of_use_in_watt
        stsv.set_output_value(self.offer_output, self.settings.offer_at_much_use if much else self.settings.offer_at_little_use)


class Loop(NamedTuple):
    """A controller, its device, the field names between them, and the powers of the offer that keeps them from settling."""

    controller: Callable[[], Any]
    device: Callable[[], Any]
    commands: Dict[str, str]
    offer_input: str
    use_output: str
    hydrogen_total_output: str
    offer_at_little_use: float
    limit_of_use_in_watt: float


LOOPS: Dict[str, Loop] = {
    "Electrolyzer": Loop(
        controller=Build.electrolyzer_controller,
        device=Build.electrolyzer,
        commands={"LoadInput": "DistributedLoad", "InputState": "CurrentMode"},
        offer_input="ProvidedLoadInWatt",
        use_output=Electrolyzer.CurrentLoad,
        hydrogen_total_output=Electrolyzer.TotalHydrogenProduced,
        offer_at_little_use=800_000.0,
        limit_of_use_in_watt=600_000.0,
    ),
    "FuelCell": Loop(
        controller=Build.fuel_cell_controller,
        device=Build.fuel_cell,
        commands={"DemandProfile": "PowerTarget", "ControlSignal": "CurrentMode"},
        offer_input="DemandProfile",
        use_output=FuelCell.PowerOutput,
        hydrogen_total_output=FuelCell.TotalHydrogenConsumed,
        offer_at_little_use=8.0,
        limit_of_use_in_watt=6_000.0,
    ),
}


@pytest.mark.parametrize("share_left", [0.0, 0.5], ids=["switched off", "running at half the offer"])
@pytest.mark.parametrize("name", LOOPS)
def test_forced_steps_of_the_simulator_converge_and_book_what_they_publish(name: str, share_left: float, tmp_path: Path) -> None:
    """Catches a forced step whose hydrogen is missing in the total, whose cycle is not counted, or that does not end.

    The offer falls to ``share_left`` of itself once the device follows it, and returns once the device draws less. The
    controller therefore decides differently in every unforced pass, and the simulator forces the step. With nothing left
    of the offer the step ends switched off, with half of it left the step ends running.
    """
    loop = LOOPS[name]
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.result_directory = str(tmp_path / "results")
    simulator = Simulator(module_directory=str(tmp_path), module_filename="loop", my_simulation_parameters=parameters)
    simulator.declare_setup_kind(SetupKind.DEMO)
    simulator.set_simulation_parameters(parameters)
    controller, device = loop.controller(), loop.device()
    offer = SwingingOffer(
        parameters,
        SwingingOfferConfig(
            component_id=ComponentID(name="Offer"),
            offer_at_little_use=loop.offer_at_little_use,
            offer_at_much_use=share_left * loop.offer_at_little_use,
            limit_of_use_in_watt=loop.limit_of_use_in_watt,
        ),
    )
    controller.connect_input(loop.offer_input, offer.component_name, SwingingOffer.Offer)
    for device_input, command in loop.commands.items():
        device.connect_input(device_input, controller.component_name, command)
    offer.connect_input(SwingingOffer.Use, device.component_name, loop.use_output)
    for component in (controller, device, offer):
        simulator.add_component(component)
    simulator.prepare_calculation()
    simulator.connect_all_components()
    index = {(output.component_name, output.field_name): output.global_index for output in simulator.all_outputs}
    flow_index = index[(device.component_name, "CurrentHydrogenFlowRate")]
    total_index = index[(device.component_name, loop.hydrogen_total_output)]
    off_count_index = index[(controller.component_name, "OffCount")]

    values = cp.SingleTimeStepValues(len(simulator.all_outputs))
    forced_flows_in_kilogram_per_second: List[float] = []
    for timestep in range(60):
        before = values
        values, _, forced = simulator.process_one_timestep(timestep, before)
        booked_in_kilogram = values.values[total_index] - before.values[total_index]
        assert booked_in_kilogram == pytest.approx(values.values[flow_index] * 60.0, abs=1e-12), timestep
        if forced:
            forced_flows_in_kilogram_per_second.append(values.values[flow_index])
    assert len(forced_flows_in_kilogram_per_second) >= 3
    if share_left:
        assert min(forced_flows_in_kilogram_per_second) > 0.0
        assert values.values[off_count_index] == 0.0
    else:
        assert max(forced_flows_in_kilogram_per_second) == 0.0
        assert values.values[off_count_index] == len(forced_flows_in_kilogram_per_second)

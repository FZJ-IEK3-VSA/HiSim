"""The heat distribution system's own pump stands while its controller's valve is shut.

Where the heat distribution system pumps its design flow itself (a buffer in front of it, or a boiler or district-heating
substation without a pump), it used to go on pumping with the valve shut and returned its inlet cooled by a hundredth
of the difference to the room. The buffer then booked heat into a circuit that delivered none to the building. With
the valve shut the circuit now moves no water and returns its standing pipe water.
"""

from dataclasses import dataclass
from typing import ClassVar, Dict, List, Mapping, Optional, Tuple, Type

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.component_system import BuiltSystem
from hisim.component_wrapper import ComponentWrapper
from hisim.components import heat_distribution_system
from hisim.components.heat_distribution_system import HeatDistribution, HeatDistributionConfig
from hisim.config import ComponentID
from hisim.contracts.energy_ports import EnergyPort, LoopQuantity
from hisim.contracts.setup_kind import SetupKind
from hisim.fluid_loops import LoopConnectedByHalfError, NoHeatGeneratorConnectedError
from hisim.hydronics import Water
from hisim.loadtypes import HeatDistributionSystemType
from hisim.setup_rules.fluid_loops import FarEndTagged, FluidLoopWiringError, LoopCloses, LoopTaggedWhole
from hisim.setup_rules.results import HeatingOnlyLoopNeverCools
from hisim.setup_rules.rule import RuleStage
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.emitters import EmitterDesign
from tests import functions_for_testing as fft
from tests.part_load_rigs import AllInputsRig
from tests.rules.test_results import LoopConservationRig


@dataclass(frozen=True)
class HdsStep:
    """The outputs one heat-distribution step published, by field name."""

    #: Every output of the step, by its field name; read-only.
    outputs: Mapping[str, float]


class HdsRig:
    """A heat distribution system on fake inputs, simulated for single steps.

    The rig wires every input of :class:`HeatDistribution` (all six, including ``WaterMassFlowInput``, which stays at
    0.0) to fake outputs through :class:`tests.part_load_rigs.AllInputsRig`, sets the five inputs a circuit that pumps
    its own design flow reads (the controller's valve state, valve opening and fraction of the step, the supply
    temperature and the indoor temperature) on each call, and runs ``i_simulate`` once per call. It serves both such
    circuits: behind a buffer and on a district-heating substation or boiler without a pump.
    """

    #: The design flow of the rig's circuit, in kg/s.
    DESIGN_MASS_FLOW_IN_KG_PER_SECOND: ClassVar[float] = 0.27

    #: The floor area the rig's circuit heats, in m².
    FLOOR_AREA_IN_M2: ClassVar[float] = 121.2

    #: The rating of the rig's floor heating, in W: the heat its design flow carries at the design spread of 7 K.
    EMITTER_DESIGN_LOAD_IN_WATT: ClassVar[float] = 0.27 * 4180.0 * 7.0

    def __init__(
        self,
        seconds_per_timestep: int = 900,
        *,
        cooling_enabled: bool = False,
        heating_system: HeatDistributionSystemType = HeatDistributionSystemType.FLOORHEATING,
        design_supply_and_return_in_celsius: Tuple[float, float] = (35.0, 28.0),
    ) -> None:
        """Build the heat distribution system and its fake sources.

        Args:
            seconds_per_timestep: The step length, in s.
            cooling_enabled: Whether the circuit may cool; off, as in every preset, unless a test cools.
            heating_system: The emitter type; floor heating unless a test names another.
            design_supply_and_return_in_celsius: The emitters' design supply and return, in °C; floor heating's
                35/28 unless a test names another.
        """
        config = heat_distribution_system.HeatDistributionConfig(
            component_id=ComponentID(name="HeatDistributionSystem"),
            water_mass_flow_rate_in_kg_per_second=self.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
            absolute_conditioned_floor_area_in_m2=self.FLOOR_AREA_IN_M2,
            emitter_design_load_in_watt=self.EMITTER_DESIGN_LOAD_IN_WATT,
            heating_system=heating_system,
            emitter_design_supply_temperature_in_celsius=design_supply_and_return_in_celsius[0],
            emitter_design_return_temperature_in_celsius=design_supply_and_return_in_celsius[1],
            cooling_enabled=cooling_enabled,
        )
        self.hds = HeatDistribution(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep)
        )
        self.stsv, self.fakes = AllInputsRig.build(self.hds)

    def step(
        self,
        *,
        valve_state: float,
        supply_in_celsius: float,
        room_in_celsius: float,
        valve_opening: float = 1.0,
        part_load_ratio: float = 1.0,
    ) -> HdsStep:
        """Run one step from the saved state and save it, as the simulator does at the end of a converged step.

        Args:
            valve_state: The controller's valve state: 1 heating, -1 cooling, 0 shut.
            supply_in_celsius: The supply temperature the circuit receives, in °C.
            room_in_celsius: The indoor air temperature, in °C.
            valve_opening: The controller's continuous valve opening in ``[0, 1]``, 1 by default.
            part_load_ratio: The fraction of the step the controller commands, 1 by default.

        Returns:
            The published outputs.
        """
        values = {
            HeatDistribution.State: valve_state,
            HeatDistribution.ValveOpening: valve_opening,
            HeatDistribution.WaterTemperatureInput: supply_in_celsius,
            HeatDistribution.ResidenceTemperatureIndoorAir: room_in_celsius,
            HeatDistribution.RequestedPartLoadRatio: part_load_ratio,
        }
        self.hds.i_restore_state()
        outputs = AllInputsRig.step(self.hds, self.stsv, self.fakes, values)
        self.hds.i_save_state()
        return HdsStep(outputs=outputs)


@pytest.mark.base
@pytest.mark.parametrize(("valve_state", "valve_opening"), [(0, 0.0), (0, 1.0), (1, 0.0)], ids=["shut", "shut-but-open", "opening-of-zero"])
def test_a_shut_valve_stops_the_pump_and_takes_nothing_from_the_supply(valve_state: float, valve_opening: float) -> None:
    """With the valve shut no water moves: the circuit takes nothing from the supply, and its standing pipe water cools towards the room.

    The pipe water starts at 21 °C in a room of 20 °C and its distance to the room falls by exp(-900 s / 1686.2 s) a step:
    20.5864 °C after the first, a mean of 20.4544 °C and 889,207 J/K * 0.24253 K / 900 s = 239.63 W in the second.
    """
    rig = HdsRig()
    for _ in range(2):
        step = rig.step(valve_state=valve_state, supply_in_celsius=35.0, room_in_celsius=20.0, valve_opening=valve_opening)
    assert step.outputs[HeatDistribution.WaterMassFlowHDS] == 0.0
    assert step.outputs[HeatDistribution.WaterTemperatureInlet] == 35.0
    delivered_wh = step.outputs[HeatDistribution.ThermalPowerDelivered] * 900.0 / 3600.0
    stored_wh = step.outputs[HeatDistribution.ThermalEnergyIncreaseInPipeWater]
    assert step.outputs[HeatDistribution.ThermalPowerDelivered] == pytest.approx(239.63, rel=1e-4)
    assert stored_wh == pytest.approx(-delivered_wh, rel=1e-12, abs=1e-9)
    assert step.outputs[HeatDistribution.WaterTemperatureOutput] == pytest.approx(20.4544, abs=1e-4)


@pytest.mark.base
@pytest.mark.parametrize(
    ("valve_state", "supply_in_celsius", "room_in_celsius", "expected_delivered_in_watt"),
    [
        # 35 °C supply into a 20 °C room at 0.27 kg/s is the rig's exact 35/28 °C design point: 0.27 * 4180 * 7 = 7900.2 W.
        (1, 35.0, 20.0, 7900.2),
        # Hand-derived EN 442-2 cooling value (K = 557.5048 W/K^1.1, n = 1.1, 10 K excess at 0.27 kg/s): -5118.6266 W.
        (-1, 16.0, 26.0, -5118.6266),
    ],
    ids=["heating", "cooling"],
)
def test_an_open_valve_pumps_the_design_flow(
    valve_state: float,
    supply_in_celsius: float,
    room_in_celsius: float,
    expected_delivered_in_watt: float,
) -> None:
    """With the valve open, for heating or cooling, the circuit pumps its design flow and delivers the EN 442 heat.

    The delivered heat is this step's. For cooling it is negative: heat taken out of a room at 26 °C
    by water supplied at 16 °C.
    """
    rig = HdsRig(cooling_enabled=True)
    step = rig.step(valve_state=valve_state, supply_in_celsius=supply_in_celsius, room_in_celsius=room_in_celsius)
    assert step.outputs[HeatDistribution.WaterMassFlowHDS] == HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert step.outputs[HeatDistribution.ThermalPowerDelivered] == pytest.approx(expected_delivered_in_watt, rel=1e-6)


@pytest.mark.base
def test_a_circuit_that_pumps_its_own_design_flow_refuses_a_design_flow_of_zero() -> None:
    """A design flow of 0 kg/s, for example a tiny one rounded to two decimals, is refused when the system is built.

    Such a circuit would move no water at any valve state, so the run would deliver no heat to the building without a
    word.
    """
    config = heat_distribution_system.HeatDistributionConfig(
        component_id=ComponentID(name="HeatDistributionSystem"),
        water_mass_flow_rate_in_kg_per_second=0.0,
        absolute_conditioned_floor_area_in_m2=HdsRig.FLOOR_AREA_IN_M2,
        emitter_design_load_in_watt=HdsRig.EMITTER_DESIGN_LOAD_IN_WATT,
        heating_system=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        cooling_enabled=False,
    )
    with pytest.raises(ValueError, match="water_mass_flow_rate_in_kg_per_second is 0.0 kg/s"):
        HeatDistribution(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900))


@pytest.mark.base
@pytest.mark.parametrize("pumps", [True, False])
@pytest.mark.parametrize(
    ("connections", "error", "message"),
    [
        ([], NoHeatGeneratorConnectedError, "is connected to no heat generator. Connect WaterTemperatureInput and WaterMassFlowInput"),
        ([("WaterTemperatureInput", "Boiler")], LoopConnectedByHalfError, "WaterMassFlowInput is not connected"),
        ([("WaterMassFlowInput", "Boiler")], LoopConnectedByHalfError, "WaterTemperatureInput is not connected"),
        (
            [("WaterTemperatureInput", "Buffer"), ("WaterMassFlowInput", "Boiler")],
            NoHeatGeneratorConnectedError,
            "two different sources: WaterTemperatureInput from 'Buffer' and WaterMassFlowInput from 'Boiler'",
        ),
        ([("WaterTemperatureInput", "Boiler"), ("WaterMassFlowInput", "Boiler")], None, ""),
    ],
)
def test_a_circuit_without_a_whole_connection_to_its_heat_generator_is_refused(
    pumps: bool, connections: List[Tuple[str, str]], error: Optional[Type[ValueError]], message: str
) -> None:
    """Catches a circuit that runs on water of 0 °C because nobody, half a generator, or two different sources are connected.

    Both inputs are always there and optional, whoever pumps; the circuit asks for both from one source when prepared,
    and the positive case resolves both inputs through ``ComponentWrapper`` against real source outputs.
    """
    config = HeatDistributionConfig(
        component_id=ComponentID(name="HeatDistributionSystem"),
        water_mass_flow_rate_in_kg_per_second=HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
        absolute_conditioned_floor_area_in_m2=HdsRig.FLOOR_AREA_IN_M2,
        emitter_design_load_in_watt=HdsRig.EMITTER_DESIGN_LOAD_IN_WATT,
        heating_system=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        cooling_enabled=False,
        pumps_the_distribution_loop=pumps,
    )
    hds = HeatDistribution(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900))
    inputs: Dict[str, cp.ComponentInput] = {channel.field_name: channel for channel in hds.inputs}
    for name in ("WaterTemperatureInput", "WaterMassFlowInput"):
        assert not inputs[name].is_mandatory
    outputs: List[cp.ComponentOutput] = []
    for name, source_name in connections:
        channel = inputs[name]
        outputs.append(cp.ComponentOutput(source_name, name, channel.loadtype, channel.unit, component_id=ComponentID(source_name)))
        hds.connect_input(name, source_name, name)
    wrapper = ComponentWrapper(hds, is_cachable=False, connect_automatically=False)
    if error is None:
        wrapper.prepare_calculation()
        wrapper.connect_inputs(outputs)
        for name in ("WaterTemperatureInput", "WaterMassFlowInput"):
            assert inputs[name].source_output is not None
    else:
        with pytest.raises(error, match=message):
            wrapper.prepare_calculation()


@pytest.mark.base
def test_a_circuit_wired_to_an_unknown_generator_output_is_refused_at_build() -> None:
    """Catches a misspelled or missing generator source passing preparation and silently running on zero water.

    Preparation runs before the simulator resolves outputs, so a typo passes ``i_prepare_simulation``; the fluid-loop
    build rules (``FL-02``, ``FL-04``) then refuse the unresolved flow wire before step 0.
    """
    hds = HdsRig().hds
    hds.connect_input(HeatDistribution.WaterTemperatureInput, "GhostBoiler", "MissingTemperature")
    hds.connect_input(HeatDistribution.WaterMassFlowInput, "GhostBoiler", "MissingFlow")
    wrapper = ComponentWrapper(hds, is_cachable=False, connect_automatically=False)
    wrapper.prepare_calculation()
    wrapper.connect_inputs([])
    with pytest.raises(FluidLoopWiringError, match="GhostBoiler.MissingFlow"):
        fft.ComponentRules.registry([LoopTaggedWhole, FarEndTagged, LoopCloses]).run(
            RuleStage.BUILD, BuiltSystem(components=(hds,), outputs=tuple(hds.outputs)), SetupKind.RESIDENTIAL
        )


@pytest.mark.base
def test_buffer_default_connections_are_offered_also_without_a_buffer() -> None:
    """Catches reintroducing an ``is_behind_buffer`` guard on the buffer default connections."""
    hds = HdsRig().hds
    for storage_class in ("SimpleHotWaterStorage", "StratifiedHotWaterStorage"):
        assert storage_class in hds.default_connections
        targets = {connection.target_input_name for connection in hds.default_connections[storage_class]}
        assert targets == {HeatDistribution.WaterTemperatureInput, HeatDistribution.WaterMassFlowInput}


@pytest.mark.base
@pytest.mark.parametrize("opening", [-0.1, 1.5, 50.0, float("nan")])
def test_a_valve_opening_outside_0_to_1_is_refused(opening: float) -> None:
    """Catches a percentage, a sign for cooling or a missing number that is quietly taken for a shut or an open valve."""
    rig = HdsRig()
    with pytest.raises(ValueError, match=r"the valve opening in timestep \d+ is .*, but it must lie from 0 to 1"):
        rig.step(valve_state=1, supply_in_celsius=35.0, room_in_celsius=20.0, valve_opening=opening)


@pytest.mark.base
def test_what_the_emitters_could_give_does_not_depend_on_the_valve() -> None:
    """Catches a shut or half-open valve that makes the emitters look too small in the KPIs of their shortfall."""
    rig = HdsRig()
    capacities_in_watt = [
        rig.step(valve_state=state, supply_in_celsius=35.0, room_in_celsius=20.0, valve_opening=opening).outputs[
            HeatDistribution.EmitterCapacityAtFullFlowInWatt
        ]
        for state, opening in ((1, 1.0), (1, 0.5), (0, 0.0))
    ]
    assert capacities_in_watt[0] > 0.0
    assert capacities_in_watt == [capacities_in_watt[0]] * 3


@pytest.mark.base
def test_the_shut_valve_check_is_inline_not_a_trivial_wrapper() -> None:
    """A helper around the valve-state comparison would split off what the circuit reads at a glance."""
    assert not hasattr(HeatDistribution, "pump_stopped_by_the_valve")


@pytest.mark.base
def test_behind_a_buffer_the_circuit_runs_the_commanded_fraction_of_its_flow_and_heat() -> None:
    """At a ratio of 0.4 the circuit pumps 0.4 of its design flow, runs 360 s and stands 540 s, and reports 0.4.

    Worked out from 21 °C pipe water at 35 °C supply into a 20 °C room: running 360 s gives mean return 22.3811 °C and
    end 23.5674 °C; standing 540 s cools to 22.5898 °C, raising the step's delivered heat to 4125.93 W while closing
    the heat balance with the buffer.
    """
    part_rig = HdsRig()
    part = part_rig.step(valve_state=1, supply_in_celsius=35.0, room_in_celsius=20.0, part_load_ratio=0.4)
    design_flow_in_kg_per_second = HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert part.outputs[HeatDistribution.WaterMassFlowHDS] == pytest.approx(0.4 * design_flow_in_kg_per_second)
    assert part.outputs[HeatDistribution.WaterTemperatureOutput] == pytest.approx(22.3811, abs=1e-4)
    assert part_rig.hds.state.pipe_water_temperature_in_celsius == pytest.approx(22.5898, abs=1e-4)
    assert part.outputs[HeatDistribution.ThermalPowerDelivered] == pytest.approx(4125.93, rel=1e-4)
    drop_in_kelvin = 35.0 - part.outputs[HeatDistribution.WaterTemperatureOutput]
    booked_in_watt = part.outputs[HeatDistribution.WaterMassFlowHDS] * Water.SPECIFIC_HEAT_J_PER_KG_K * drop_in_kelvin
    stored_in_watt = part.outputs[HeatDistribution.ThermalEnergyIncreaseInPipeWater] * 3600.0 / 900.0
    assert booked_in_watt == pytest.approx(part.outputs[HeatDistribution.ThermalPowerDelivered] + stored_in_watt)
    assert part.outputs[HeatDistribution.ActualPartLoadRatio] == 0.4


@pytest.mark.base
def test_a_non_pumping_circuit_passes_its_generator_flow_on_for_the_whole_step() -> None:
    """Catches a circuit without its own pump throttling its generator's flow on a fractional controller request."""
    config = HeatDistributionConfig(
        component_id=ComponentID(name="HeatDistributionSystem"),
        water_mass_flow_rate_in_kg_per_second=HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
        absolute_conditioned_floor_area_in_m2=HdsRig.FLOOR_AREA_IN_M2,
        emitter_design_load_in_watt=HdsRig.EMITTER_DESIGN_LOAD_IN_WATT,
        heating_system=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        cooling_enabled=False,
        pumps_the_distribution_loop=False,
    )
    hds = HeatDistribution(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900))
    stsv, fakes = AllInputsRig.build(hds)
    values = {
        HeatDistribution.State: 1,
        HeatDistribution.ValveOpening: 1.0,
        HeatDistribution.WaterTemperatureInput: 35.0,
        HeatDistribution.ResidenceTemperatureIndoorAir: 20.0,
        HeatDistribution.WaterMassFlowInput: HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
        HeatDistribution.RequestedPartLoadRatio: 0.4,
    }
    outputs = AllInputsRig.step(hds, stsv, fakes, values)
    assert outputs[HeatDistribution.WaterMassFlowHDS] == HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND
    assert outputs[HeatDistribution.ThermalPowerDelivered] == pytest.approx(HdsRig.EMITTER_DESIGN_LOAD_IN_WATT, rel=1e-9)
    assert outputs[HeatDistribution.ActualPartLoadRatio] == 1.0


@pytest.mark.base
def test_a_circuit_without_the_cooling_option_refuses_a_cooling_command() -> None:
    """Catches a circuit that cools on its controller's command although its configuration does not enable cooling.

    Only a controller whose configuration enables cooling sends ``State`` -1, and the circuit copies that option, so
    a cooling command it may not follow means the two disagree; the run fails instead of taking the room's heat into
    the buffer.
    """
    rig = HdsRig()
    with pytest.raises(ValueError, match="cooling_enabled is false"):
        rig.step(valve_state=-1, supply_in_celsius=16.0, room_in_celsius=26.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("valve_state", "supply_in_celsius", "room_in_celsius"),
    [(1, 35.0, 20.0), (-1, 16.0, 26.0), (0, 35.0, 20.0)],
    ids=["heating", "cooling", "shut"],
)
def test_the_signed_heat_is_published_as_heating_and_cooling_each_at_least_zero(
    valve_state: float,
    supply_in_celsius: float,
    room_in_celsius: float,
) -> None:
    """Catches a split that books cooling as negative heating, or a direction in the wrong output.

    ``HeatDeliveredInWatt`` is the positive part of the signed
    ``ThermalPowerDelivered``, ``HeatDrawnForCoolingInWatt`` minus its negative part, so their difference is the
    signed heat in every step. With the valve shut the heat is the standing pipe water's, 21 °C in a room at 20 °C.
    """
    rig = HdsRig(cooling_enabled=True)
    step = rig.step(
        valve_state=valve_state,
        supply_in_celsius=supply_in_celsius,
        room_in_celsius=room_in_celsius,
    )
    signed_heat = step.outputs[HeatDistribution.ThermalPowerDelivered]
    assert step.outputs[HeatDistribution.HeatDeliveredInWatt] == pytest.approx(max(0.0, signed_heat))
    assert step.outputs[HeatDistribution.HeatDrawnForCoolingInWatt] == pytest.approx(max(0.0, -signed_heat))
    assert step.outputs[HeatDistribution.HeatDeliveredInWatt] - step.outputs[
        HeatDistribution.HeatDrawnForCoolingInWatt
    ] == pytest.approx(signed_heat)
    if valve_state == -1:
        assert step.outputs[HeatDistribution.HeatDeliveredInWatt] == 0.0
        assert step.outputs[HeatDistribution.HeatDrawnForCoolingInWatt] > 0.0
    else:
        assert step.outputs[HeatDistribution.HeatDeliveredInWatt] > 0.0
        assert step.outputs[HeatDistribution.HeatDrawnForCoolingInWatt] == 0.0


@pytest.mark.base
def test_the_two_directions_carry_the_ports_and_the_signed_heat_carries_none() -> None:
    """Catches a port left on the signed heat, or a direction booked with the wrong role or carrier.

    The heating direction is space-heating heat the circuit produces, the cooling direction cooling it
    consumes, and the signed ``ThermalPowerDelivered`` stays the physics channel the building computes with, without
    a port: one port books one direction only.
    """
    hds = HdsRig().hds
    ports = {output.field_name: output.energy_port for output in hds.outputs}
    assert ports[HeatDistribution.ThermalPowerDelivered] is None
    assert ports[HeatDistribution.HeatDeliveredInWatt] == EnergyPort(
        lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT
    )
    assert ports[HeatDistribution.HeatDrawnForCoolingInWatt] == EnergyPort(
        lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.COOLING
    )


@pytest.mark.base
def test_the_distribution_loop_lets_pipe_water_heat_go_back_to_a_buffer_without_cooling_the_rooms() -> None:
    """Catches a heating-only loop that refuses pipe-water backflow into a colder buffer or lets it into a boiler."""
    rig = HdsRig(cooling_enabled=False)
    step = rig.step(valve_state=1, supply_in_celsius=18.5, room_in_celsius=20.0).outputs
    flow = step[HeatDistribution.WaterMassFlowHDS]
    ret = step[HeatDistribution.WaterTemperatureOutput]
    assert flow > 0.0 and ret > 18.5
    assert step[HeatDistribution.HeatDrawnForCoolingInWatt] == 0.0
    hds_may_cool = rig.hds.distribution_loop.may_cool
    buffer_subject = LoopConservationRig.subject(
        hds_flows=[flow], boiler_flows=[flow], hds_returns=[ret], boiler_supplies=[18.5],
        boiler_may_cool=True, hds_may_cool=hds_may_cool,
    )
    assert not HeatingOnlyLoopNeverCools().check(buffer_subject)
    boiler_subject = LoopConservationRig.subject(
        hds_flows=[flow], boiler_flows=[flow], hds_returns=[ret], boiler_supplies=[18.5],
        boiler_may_cool=False, hds_may_cool=hds_may_cool,
    )
    assert len(HeatingOnlyLoopNeverCools().check(boiler_subject)) == 1


@pytest.mark.base
@pytest.mark.parametrize(
    ("heating_system", "design_supply_and_return_in_celsius", "source"),
    [
        (HeatDistributionSystemType.FLOORHEATING, (35.0, 28.0), "FLOORHEATING design point 35.0/28.0 °C"),
        (HeatDistributionSystemType.RADIATOR, (55.0, 45.0), "RADIATOR design point 55.0/45.0 °C"),
        (HeatDistributionSystemType.RADIATOR, (70.0, 55.0), "RADIATOR design point 70.0/55.0 °C"),
    ],
)
def test_the_distribution_loop_declares_the_configured_emitter_design_supply(
    heating_system: HeatDistributionSystemType, design_supply_and_return_in_celsius: Tuple[float, float], source: str
) -> None:
    """Catches a loop whose design limit is not the configured design supply, a hard-coded 35 °C, or an unnamed source.

    Floor heating 35/28, radiators 55/45 under a heat pump and 70/55 under a boiler are the configured design points
    of #1369; the loop declares the design point the emitter law rates the emitters at.
    """
    hds = HdsRig(
        heating_system=heating_system,
        design_supply_and_return_in_celsius=design_supply_and_return_in_celsius,
    ).hds
    design_supply_in_celsius, design_return_in_celsius = design_supply_and_return_in_celsius
    design = EmitterDesign.at(
        heat_distribution_system_type=heating_system,
        maximal_supply_temperature_in_celsius=design_supply_in_celsius,
        maximal_return_temperature_in_celsius=design_return_in_celsius,
    )
    assert hds.emitter_law.emitter_design == design
    assert hds.distribution_loop.design_supply_temperature_in_celsius == design.maximal_supply_temperature_in_celsius
    assert hds.distribution_loop.design_supply_temperature_in_celsius == design_supply_and_return_in_celsius[0]
    assert hds.distribution_loop.design_limit_source == source


@pytest.mark.base
@pytest.mark.parametrize("pumps", [True, False])
def test_the_distribution_loop_is_tagged_whole_and_pumps_where_the_configuration_says(pumps: bool) -> None:
    """Catches a loop the build cannot walk in some house, or one that declares another pump than the circuit runs on."""
    config = heat_distribution_system.HeatDistributionConfig(
        component_id=ComponentID(name="HeatDistributionSystem"),
        water_mass_flow_rate_in_kg_per_second=HdsRig.DESIGN_MASS_FLOW_IN_KG_PER_SECOND,
        absolute_conditioned_floor_area_in_m2=HdsRig.FLOOR_AREA_IN_M2,
        emitter_design_load_in_watt=HdsRig.EMITTER_DESIGN_LOAD_IN_WATT,
        heating_system=HeatDistributionSystemType.FLOORHEATING,
        emitter_design_supply_temperature_in_celsius=35.0,
        emitter_design_return_temperature_in_celsius=28.0,
        cooling_enabled=False,
        pumps_the_distribution_loop=pumps,
    )
    hds = HeatDistribution(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900))
    port_sets = hds.port_sets()
    assert len(port_sets) == 1
    port_set = port_sets[0]
    assert port_set.loop.pumps is pumps
    assert {quantity: channel.field_name for quantity, channel in port_set.channels.items()} == {
        LoopQuantity.TEMPERATURE_IN: HeatDistribution.WaterTemperatureInput,
        LoopQuantity.FLOW_IN: HeatDistribution.WaterMassFlowInput,
        LoopQuantity.TEMPERATURE_OUT: HeatDistribution.WaterTemperatureOutput,
        LoopQuantity.FLOW_OUT: HeatDistribution.WaterMassFlowHDS,
    }
    assert hds.port_sets_in_the_energy_balance() == (port_set,)
    assert (hds.pump is not None) is pumps

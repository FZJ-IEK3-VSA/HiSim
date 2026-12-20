"""Tests for energy-manager wiring and preparation before the simulation loop."""

from pathlib import Path

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components import electricity_meter, heating_curve
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.config import SizingContext
from hisim.simulationparameters import SimulationParameters
from tests.test_controller_l2_energy_management_system import (
    TestSurplusHysteresis,
    _energy_manager,
    _heat_pump,
    _simulator,
    _wire_measured_participant,
)


def _space_heating_controller(name: str) -> MoreAdvancedHeatPumpHPLibControllerSpaceHeating:
    """Build the space-heating controller whose own-need signal completes a heat pump's PV-mode wiring.

    Args:
        name: The instance name the simulator knows the controller by.

    Returns:
        The controller.
    """
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard(name).resolve(
        SizingContext(
            set_heating_temperature_in_celsius=21.0,
            heat_distribution_system_type=heating_curve.HeatDistributionSystemType.FLOORHEATING,
        )
    )
    return MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        config=config,
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15),
    )


@pytest.mark.base
def test_a_port_grown_while_wiring_becomes_a_result_column(tmp_path: Path) -> None:
    """Catches a grown dispatch port that never reaches the values vector it is written into.

    The port is created after the component was registered, so nothing but the wiring pass gives
    it a global index; a port left without one would silently write into index 0 or off the end
    of the vector. This drives the whole seam — the simulator's automatic connection, the
    wrapper's registration of what grew, and the sizing that follows — rather than the component
    method alone.
    """
    my_sim = _simulator(str(tmp_path))
    my_sim.add_component(_heat_pump("HeatPump"))
    my_sim.add_component(_space_heating_controller("SpaceHeatingController"))
    my_sim.add_component(_energy_manager(), connect_automatically=True)

    my_sim.prepare_calculation()

    grown = [
        output
        for output in my_sim.all_outputs
        if output.field_name == "ElectricityToOrFromGridOfSHMoreAdvancedHeatPumpHPLib_2"
    ]
    assert len(grown) == 1
    assert [output.global_index for output in my_sim.all_outputs] == list(range(len(my_sim.all_outputs)))
    values = cp.SingleTimeStepValues(len(my_sim.all_outputs))
    values.set_output_value(grown[0], 42.0)
    assert values.values[grown[0].global_index] == 42.0


@pytest.mark.base
def test_a_meter_connected_automatically_beside_the_manager_reads_the_devices_not_the_balance(tmp_path: Path) -> None:
    """Catches the meter billing the manager's grid balance instead of the devices' electricity ports.

    A meter reads physics ports only (bead hisim-component-physics-4g9.39): with both added with
    ``connect_automatically=True``, the meter reads each of the heat pump's electricity ports once and nothing of
    the manager, whose ``TotalElectricityToOrFromGrid`` is a controller's sum for its own decisions.
    """
    my_sim = _simulator(str(tmp_path))
    heat_pump = _heat_pump("HeatPump")
    my_sim.add_component(heat_pump)
    my_sim.add_component(_space_heating_controller("SpaceHeatingController"))
    manager = _energy_manager()
    my_sim.add_component(manager, connect_automatically=True)
    meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15),
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )
    my_sim.add_component(meter, connect_automatically=True)

    my_sim.prepare_calculation()

    assert not [item for item in meter.inputs if item.src_object_name == manager.component_name]
    heat_pump_reads = [
        str(item.src_field_name) for item in meter.inputs if item.src_object_name == heat_pump.component_name
    ]
    assert sorted(heat_pump_reads) == [
        "ElectricalInputPowerBrinePump",
        "ElectricalInputPowerForCooling",
        "ElectricalInputPowerHeatingRod",
        "ElectricalInputPowerSH",
    ]


@pytest.mark.base
def test_preparation_derives_the_participants_and_pairs_their_inputs() -> None:
    """Catches participant derivation left in the first i_simulate instead of the preparation.

    The ranked inputs, dispatch outputs and battery limits come from the wiring alone, so preparation fills them
    once before the loop: the first pass is already a function of the manager's state and inputs.
    """
    manager, outputs = TestSurplusHysteresis.manager_with_pv_and_heat_pump_outputs()
    TestSurplusHysteresis.wire_battery(manager, outputs)
    assert not manager.inputs_sorted
    assert not manager.battery_charging_limit_inputs

    manager.i_prepare_simulation()

    assert [item.src_object_name for item in manager.inputs_sorted] == ["HeatPump", "Battery"]
    assert manager.component_types_sorted == [lt.ComponentType.HEAT_PUMP_DHW, lt.ComponentType.BATTERY]
    assert [item.src_object_name for item in manager.production_inputs] == ["PV"]
    assert list(manager.battery_charging_limit_inputs) == ["Battery"]
    assert manager.heat_pump_information is None


@pytest.mark.base
def test_preparation_refuses_a_ranked_participant_without_a_dispatch_output() -> None:
    """Catches a ranked participant whose dispatch output is missing, refused before the loop rather than at step 0."""
    manager = _energy_manager()
    _wire_measured_participant(manager, "HeatPump", lt.ComponentType.HEAT_PUMP_DHW, 3)

    with pytest.raises(ValueError, match="Lengths of inputs, component types, and outputs must match"):
        manager.i_prepare_simulation()

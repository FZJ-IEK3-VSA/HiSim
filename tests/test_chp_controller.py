"""The modulating CHP's L1 controller passes the L2 offer to the CHP without changing a number."""

from pathlib import Path

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.advanced_fuel_cell import CHP, CHPConfig
from hisim.components.controller_l1_chp import CHPController, CHPControllerConfig
from hisim.components.controller_l2_energy_management_system import (
    EMSConfig,
    L2GenericEnergyManagementSystem,
)
from hisim.config import ComponentID
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import AggregatorFeed
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator


@pytest.mark.base
def test_the_component_publishes_the_offer_on_its_command_port() -> None:
    """Catches a controller that reads or writes the wrong port, or that shapes the offer.

    Either would move every CHP result: the controller's law is that the commanded target equals the offer.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    config = CHPControllerConfig.preset_pass_through("CHPController")
    controller = CHPController(my_simulation_parameters=parameters, config=config)

    offer_source = cp.ComponentOutput(
        object_name="Source",
        field_name="ElectricityOfferFromEMSInWatt",
        load_type=lt.LoadTypes.ELECTRICITY,
        unit=lt.Units.WATT,
        component_id=ComponentID(name="Source"),
    )
    offer_source.global_index = 0
    controller.electricity_target_channel.global_index = 1
    controller.electricity_offer_from_ems_channel.source_output = offer_source
    values = cp.SingleTimeStepValues(2)
    values.set_output_value(offer_source, 1250.0)

    controller.i_simulate(0, values, False)

    assert values.values[controller.electricity_target_channel.global_index] == 1250.0


@pytest.mark.base
@pytest.mark.parametrize("component_type", [lt.ComponentType.CHP, lt.ComponentType.FUEL_CELL])
def test_the_manager_offers_a_deficit_to_a_chp_or_fuel_cell(component_type: lt.ComponentType) -> None:
    """Catches a CHP or fuel cell the manager leaves at zero, or offers only on a surplus.

    The offer is the deficit before the participant and zero on a surplus; the electricity the
    participant actually produced still enters the surplus after it.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    manager = L2GenericEnergyManagementSystem(
        my_simulation_parameters=parameters,
        config=EMSConfig.preset_optimize_own_consumption("EMS"),
    )
    production = cp.ComponentOutput(
        object_name="CHP",
        field_name="ElectricityOutput",
        load_type=lt.LoadTypes.ELECTRICITY,
        unit=lt.Units.WATT,
        component_id=ComponentID(name="CHP"),
    )
    target = cp.ComponentOutput(
        object_name="EMS",
        field_name="Target",
        load_type=lt.LoadTypes.ELECTRICITY,
        unit=lt.Units.WATT,
        component_id=ComponentID(name="EMS"),
    )
    production.global_index = 0
    target.global_index = 1
    measured = cp.ComponentInput("EMS", "Measured", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, True)
    measured.source_output = production

    for available_surplus_in_watt, production_in_watt, expected_target_in_watt, expected_left_in_watt in [
        (-1500.0, 0.0, 1500.0, -1500.0),
        (2000.0, 0.0, 0.0, 2000.0),
        (-500.0, 1200.0, 500.0, 700.0),
    ]:
        values = cp.SingleTimeStepValues(2)
        values.values[production.global_index] = production_in_watt
        left_in_watt = manager.control_electricity_component_iterative(
            available_surplus_electricity_in_watt=available_surplus_in_watt,
            stsv=values,
            current_component_type=component_type,
            current_input=measured,
            current_output=target,
        )
        assert values.values[target.global_index] == pytest.approx(expected_target_in_watt, abs=1e-9)
        assert left_in_watt == pytest.approx(expected_left_in_watt, abs=1e-9)


@pytest.mark.base
@pytest.mark.parametrize("component_type", [lt.ComponentType.CHP, lt.ComponentType.FUEL_CELL])
def test_total_consumption_does_not_include_generation_of_a_dispatched_producer(
    component_type: lt.ComponentType,
) -> None:
    """Catches a CHP's or fuel cell's generation being added to reported household consumption."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    manager = L2GenericEnergyManagementSystem(
        my_simulation_parameters=parameters,
        config=EMSConfig.preset_optimize_own_consumption("EMS"),
    )
    occupancy_output = cp.ComponentOutput(
        "Occupancy",
        "ElectricalPowerConsumption",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID(name="Occupancy"),
    )
    producer_output = cp.ComponentOutput(
        "CHP",
        "ElectricityOutput",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID(name="CHP"),
    )
    manager.add_component_input_and_connect(
        source_object_name="Occupancy",
        source_component_output="ElectricalPowerConsumption",
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
        source_weight=999,
    )
    manager.inputs[-1].source_output = occupancy_output
    manager.add_component_input_and_connect(
        source_object_name="CHP",
        source_component_output="ElectricityOutput",
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[component_type, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED],
        source_weight=3,
    )
    manager.inputs[-1].source_output = producer_output
    target = manager.add_component_output(
        source_output_name="Target",
        source_tags=[component_type, lt.InandOutputType.ELECTRICITY_TARGET],
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_weight=3,
        output_description="Target electricity for the producer.",
    )
    manager.i_prepare_simulation()
    all_outputs = [occupancy_output, producer_output, *manager.outputs]
    for index, output in enumerate(all_outputs):
        output.global_index = index
    values = cp.SingleTimeStepValues(len(all_outputs))
    values.set_output_value(occupancy_output, 1000.0)
    values.set_output_value(producer_output, 800.0)

    manager.i_simulate(0, values, False)

    assert values.values[target.global_index] == pytest.approx(1000.0)
    assert values.values[manager.total_electricity_consumption_channel.global_index] == pytest.approx(1000.0)


@pytest.mark.base
def test_the_offer_input_and_the_chp_target_input_are_mandatory() -> None:
    """Catches either wire becoming optional, which would let an unoffered CHP idle for a whole run."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    controller = CHPController(
        my_simulation_parameters=parameters,
        config=CHPControllerConfig.preset_pass_through("CHPController"),
    )
    chp = CHP(
        my_simulation_parameters=parameters,
        config=CHPConfig.preset_hydrogen("CHP"),
    )

    assert controller.electricity_offer_from_ems_channel.is_mandatory
    assert chp.electricity_target_channel.is_mandatory


@pytest.mark.base
def test_each_controller_gets_its_own_default_display_config() -> None:
    """Catches a mutable default argument shared by every default-constructed controller."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    config = CHPControllerConfig.preset_pass_through("CHPController")
    first = CHPController(my_simulation_parameters=parameters, config=config)
    second = CHPController(my_simulation_parameters=parameters, config=config)

    assert first.my_display_config is not second.my_display_config
    first.my_display_config.pretty_name = "Changed"
    assert second.my_display_config.pretty_name is None


@pytest.mark.base
def test_two_chp_controllers_cannot_both_claim_a_chp_through_default_connections(tmp_path: Path) -> None:
    """Catches the second controller silently overwriting the first on a CHP's target input."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    parameters.result_directory = str(tmp_path / "results")
    simulator = Simulator(
        module_directory=str(tmp_path),
        module_filename="chp_default_connection",
        my_simulation_parameters=parameters,
    )
    controllers = [
        CHPController(
            my_simulation_parameters=parameters,
            config=CHPControllerConfig.preset_pass_through(name),
        )
        for name in ("CHPController1", "CHPController2")
    ]
    chp = CHP(
        my_simulation_parameters=parameters,
        config=CHPConfig.preset_hydrogen("CHP"),
    )
    for controller in controllers:
        simulator.add_component(controller)
    simulator.add_component(chp, connect_automatically=True)

    with pytest.raises(ValueError, match="Ambiguous automatic default connections") as caught:
        simulator.prepare_calculation()

    message = str(caught.value)
    assert "CHPController1" in message
    assert "CHPController2" in message
    assert CHP.ElectricityFromCHPTarget in message


@pytest.mark.base
def test_recorded_dynamic_components_dispatches_chp_through_chp_controller() -> None:
    """The recorded ``dynamic_components`` twin dispatches each CHP through its L1 ``CHPController``."""
    twin_path = Path(__file__).resolve().parents[1] / "energy_systems" / "dynamic_components.energy_system.yaml"
    model = load_energy_system(twin_path)
    feeds = model.all_components()["L2EMSElectricityController"].inputs
    for index in (1, 2):
        chp = next(item for item in feeds if item.source == f"CHP{index}")
        assert isinstance(chp, AggregatorFeed)
        assert chp.dispatch is not None
        assert chp.dispatch.target_input == CHPController.ElectricityOfferFromEMSInWatt
        assert chp.dispatch.target_component == f"CHPController{index}"

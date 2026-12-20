"""The modulating CHP's L1 controller passes the L2 offer to the CHP without changing a number."""

from pathlib import Path

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.advanced_fuel_cell import CHP, CHPConfig
from hisim.components.controller_l1_chp import CHPController, CHPControllerConfig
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

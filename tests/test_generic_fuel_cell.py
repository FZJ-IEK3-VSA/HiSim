"""Test for generic fuel cell."""

import pytest

from hisim import component as cp, loadtypes as lt, log
from hisim.components import generic_fuel_cell
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


@pytest.mark.base
def test_electrolyzer() -> None:
    """Validate the FuelCell component's hydrogen demand calculation.

    This test simulates a single timestep with a fake electricity demand
    (7.6 kW) and control signal (1), then asserts that the calculated
    hydrogen demand matches the expected reference value of 0.3650165 kg/h.
    """
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)

    name: str = "NedstackFCS10XXL"
    type_electrolyzer: str = "PEM"
    nom_output_in_kilowatt: float = 10.3
    max_output_in_kilowatt: float = 8.81
    min_output_in_kilowatt: float = 0.0
    nom_h2_flow_rate_in_m3_per_h: float = 0.647  # [m^3/h]
    faraday_eff: float = 0.98
    i_cell_nom_in_ampere_per_cm2: float = 0.7
    ramp_up_rate_in_percent_per_s: float = 0.1
    ramp_down_rate_in_percent_per_s: float = 0.2

    timestep = 1

    # ===================================================================================================================
    # Setup Electrolyzer
    my_fuelcell_config = generic_fuel_cell.FuelCellConfig(
        component_id=ComponentID(name=name),
        type=type_electrolyzer,
        nom_output_in_kilowatt=nom_output_in_kilowatt,
        max_output_in_kilowatt=max_output_in_kilowatt,
        min_output_in_kilowatt=min_output_in_kilowatt,
        nom_h2_flow_rate_in_m3_per_h=nom_h2_flow_rate_in_m3_per_h,
        faraday_eff=faraday_eff,
        i_cell_nom_in_ampere_per_cm2=i_cell_nom_in_ampere_per_cm2,
        ramp_up_rate_in_percent_per_s=ramp_up_rate_in_percent_per_s,
        ramp_down_rate_in_percent_per_s=ramp_down_rate_in_percent_per_s,
    )
    my_fuelcell = generic_fuel_cell.FuelCell(
        config=my_fuelcell_config, my_simulation_parameters=my_simulation_parameters
    )

    # ===================================================================================================================
    # Set Fake Inputs
    demand_profile_target = cp.ComponentOutput(
        "FakeDemandProfile",
        "DemandProfile",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.KILOWATT,
        component_id=ComponentID("FakeDemandProfile"),
    )

    control_signal = cp.ComponentOutput(
        "FakeControlSignal",
        "ControlSignal",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("FakeControlSignal"),
    )

    number_of_outputs = fft.get_number_of_outputs([demand_profile_target, control_signal])

    my_fuelcell.demand_profile_target.source_output = demand_profile_target
    my_fuelcell.control_signal.source_output = control_signal

    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    # Add Global Index and set values for fake Inputs
    fft.add_global_index_of_components([demand_profile_target, control_signal])

    stsv.values[demand_profile_target.global_index] = 7.6

    stsv.values[control_signal.global_index] = 1

    # Simulate
    my_fuelcell.i_prepare_simulation()
    my_fuelcell.i_restore_state()
    my_fuelcell.i_simulate(timestep, stsv, False)
    log.information(str(stsv.values))

    # Checking differnt values
    assert stsv.values[my_fuelcell.current_hydrogen_demand.global_index] == pytest.approx(0.3650165)

    # python -m pytest ../tests/test_generic_fuel_cell.py


@pytest.mark.base
def test_the_consumption_curves_agree_and_start_at_no_power() -> None:
    """Catches two curves that disagree, an efficiency at 0 kW and a mistyped technology that runs on another one's curve."""
    settings = {
        "nominal_power_in_kilowatt": 10.3,
        "nominal_hydrogen_flow_in_kilogram_per_hour": 0.647,
        "faraday_efficiency": 0.98,
        "nominal_current_density_in_ampere_per_cm2": 0.7,
    }
    flow, electricity_per_hydrogen = generic_fuel_cell.FuelCell.hydrogen_consumption_curves(fuel_cell_type="PEM", **settings)

    assert float(electricity_per_hydrogen(0.0)) == 0.0
    assert 7.6 / float(electricity_per_hydrogen(7.6)) == pytest.approx(float(flow(7.6)), rel=1e-4)
    assert float(flow(7.6)) == pytest.approx(0.62469, abs=1e-5)
    with pytest.raises(ValueError, match="Steam is invalid technology"):
        generic_fuel_cell.FuelCell.hydrogen_consumption_curves(fuel_cell_type="Steam", **settings)

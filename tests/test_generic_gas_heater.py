"""Test for generic gas heater module."""

import pytest
from hisim import component as cp

# import components as cps
# import components
from hisim.components import generic_boiler
from hisim import loadtypes as lt
from hisim.simulationparameters import SimulationParameters
from hisim import log
from hisim.config import ComponentID
from tests import functions_for_testing as fft


@pytest.mark.base
def test_gas_heater() -> None:
    """Test GenericBoiler (gas heater) output calculations.

    Verifies that the gas heater component correctly computes:
    - Water output mass flow (SH circuit)
    - Water output temperature (SH circuit)
    - Thermal output power

    Uses fake inputs for control signal, operating mode, temperature delta,
    and mass flow input temperature to drive the component.
    """

    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)
    # GasHeater
    temperature_delta_in_celsius = 10
    maximal_power_in_watt = 12_000
    # ===================================================================================================================
    # Set Gas Heater
    my_gas_heater_config = generic_boiler.GenericBoilerConfig.preset_condensing_gas_12kw("CondensingGasBoiler")
    my_gas_heater_config.temperature_delta_in_celsius = temperature_delta_in_celsius
    my_gas_heater_config.maximal_thermal_power_in_watt = maximal_power_in_watt

    my_gas_heater = generic_boiler.GenericBoiler(
        config=my_gas_heater_config, my_simulation_parameters=my_simulation_parameters
    )

    # Set Fake Outputs for Gas Heater
    control_signal_channel = cp.ComponentOutput(
        "FakeControlSignal",
        "ControlSignal",
        lt.LoadTypes.ANY,
        lt.Units.PERCENT,
        component_id=ComponentID("FakeControlSignal"),
    )
    operating_mode_channel = cp.ComponentOutput(
        "FakeOperatingMode",
        "OperatingMode",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("FakeOperatingMode"),
    )
    temperature_delta_channel = cp.ComponentOutput(
        "FakeTemperatureDelta",
        "TemperatureDelta",
        lt.LoadTypes.TEMPERATURE,
        lt.Units.KELVIN,
        component_id=ComponentID("FakeTemperatureDelta"),
    )

    mass_flow_input_temperature_channel = cp.ComponentOutput(
        "FakeMassflowInputTemperature",
        "MassflowInputTemperature",
        lt.LoadTypes.WATER,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeMassflowInputTemperature"),
    )
    is_modulating_channel = cp.ComponentOutput(
        "FakeIsModulating",
        "IsModulating",
        lt.LoadTypes.ANY,
        lt.Units.BINARY,
        component_id=ComponentID("FakeIsModulating"),
    )

    test_components = [
        control_signal_channel,
        operating_mode_channel,
        temperature_delta_channel,
        mass_flow_input_temperature_channel,
        is_modulating_channel,
        my_gas_heater,
    ]
    number_of_outputs = fft.get_number_of_outputs(test_components)
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    # Link inputs and outputs
    my_gas_heater.control_signal_channel.source_output = control_signal_channel
    my_gas_heater.operating_mode_channel.source_output = operating_mode_channel
    my_gas_heater.temperature_delta_channel.source_output = temperature_delta_channel
    my_gas_heater.water_input_temperature_sh_channel.source_output = mass_flow_input_temperature_channel
    my_gas_heater.is_modulating_channel.source_output = is_modulating_channel

    # Add Global Index and set values for fake Inputs
    fft.add_global_index_of_components(test_components)
    stsv.values[control_signal_channel.global_index] = 1
    stsv.values[operating_mode_channel.global_index] = 1
    stsv.values[temperature_delta_channel.global_index] = temperature_delta_in_celsius
    stsv.values[mass_flow_input_temperature_channel.global_index] = 30
    stsv.values[is_modulating_channel.global_index] = 1

    timestep = 30

    # Simulate
    my_gas_heater.i_simulate(timestep, stsv, False)
    log.information(str(stsv.values))

    # Full load on a 30 °C return: the current condensing gas curve gives 0.877 + 0.0030 * (60 - 30) = 0.967,
    # so 12 kW of gas become 11604 W of heat, carried over 10 K: 11604 / (4180 * 10) = 0.2776 kg/s
    heat_in_watt = 12_000 * (0.877 + 0.0030 * 30)
    # Mass-Flow out of Gas-Heater to heat up Storages or House
    assert stsv.values[my_gas_heater.water_output_mass_flow_sh_channel.global_index] == pytest.approx(
        heat_in_watt / (4180 * temperature_delta_in_celsius), rel=1e-12
    )
    # Temperature of Water out of GasHeater
    assert (
        stsv.values[my_gas_heater.water_output_temperature_sh_channel.global_index]
        == temperature_delta_in_celsius + stsv.values[mass_flow_input_temperature_channel.global_index]
    )
    # Real Power of GasHeater
    assert stsv.values[my_gas_heater.thermal_output_power_sh_channel.global_index] == pytest.approx(
        heat_in_watt, rel=1e-12
    )

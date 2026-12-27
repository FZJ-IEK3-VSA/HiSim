"""Tests of the boiler that heats the flow a heat distribution system pumps to its controller's supply set temperature."""

import math

import pytest

from hisim import hydronics
from hisim.components.generic_boiler import GenericBoilerController, GenericBoilerControllerConfig
from hisim.config import DisplayConfig
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig
from tests.test_generic_boiler import BoilerStep, DistributionFlowCase


@pytest.mark.base
@pytest.mark.parametrize(
    ("set_temperature_in_celsius", "is_modulating", "expected_supply_in_celsius", "expected_fuel_in_watt", "expected_signal"),
    [
        # 5 K: 5643 W at 5859.14 W of fuel, since P (0.952 + 0.011 / 0.7 (1 - P / 20 kW)) = 5643 W; 30 % of full power or less
        # burns at the 30 % efficiency 0.952 + 0.011 = 0.963
        (40.0, 1.0, 40.0, 5643.0 / 0.963, 5643.0 / 0.963 / 20000.0),
        # 1 K: 1128.6 W lie below the heat of the 2 kW minimal power, at which the burner cycles
        (36.0, 1.0, 36.0, 1128.6 / 0.963, 0.1),
        # an on/off burner cycles at its 20 kW
        (40.0, 0.0, 40.0, 5643.0 / 0.952, 1.0),
        # the heating curve fell below the return: nothing to heat, no fire
        (30.0, 1.0, 35.0, 0.0, 0.0),
    ],
    ids=["modulates", "cycles-at-its-minimum", "on-off", "return-above-the-set-temperature"],
)
def test_a_boiler_on_the_distribution_flow_heats_it_to_the_set_temperature(
    set_temperature_in_celsius: float,
    is_modulating: float,
    expected_supply_in_celsius: float,
    expected_fuel_in_watt: float,
    expected_signal: float,
) -> None:
    """Catches a boiler that follows the control signal or the lift instead of the set temperature and the flow.

    0.27 kg/s return at 35 °C; the controller sends full power and a lift of 0 K, neither of which may set the heat.
    """
    boiler, output = BoilerStep.run(
        space_heating_flow_in_kg_per_second=DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND,
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=0.0,
        space_heating_return=DistributionFlowCase.RETURN_TEMPERATURE_IN_CELSIUS,
        space_heating_set=set_temperature_in_celsius,
        is_modulating=is_modulating,
    )
    assert output(boiler.water_output_temperature_sh_channel) == expected_supply_in_celsius
    assert output(boiler.water_output_mass_flow_sh_channel) == DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND
    assert output(boiler.thermal_output_power_sh_channel) == pytest.approx(
        DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND * 4180.0 * (expected_supply_in_celsius - 35.0), rel=1e-12
    )
    assert output(boiler.total_fuel_input_power_channel) == pytest.approx(expected_fuel_in_watt, rel=1e-6)
    assert output(boiler.actual_control_signal_sh_channel) == pytest.approx(expected_signal, rel=1e-6)
    # the part of the step the boiler reports it ran: the whole one it was asked for, or none where it did not burn
    assert output(boiler.space_heating_part_load_command.actual_ratio_channel) == (1.0 if expected_fuel_in_watt > 0.0 else 0.0)


@pytest.mark.base
def test_a_boiler_on_a_standing_distribution_flow_reports_that_it_did_not_run() -> None:
    """Catches a boiler that burns nothing, since no water flows, and still reports a whole step of running."""
    boiler, output = BoilerStep.run(
        space_heating_flow_in_kg_per_second=0.0,
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        space_heating_return=35.0,
    )
    assert output(boiler.total_fuel_input_power_channel) == 0.0
    assert output(boiler.space_heating_part_load_command.actual_ratio_channel) == 0.0
    assert output(boiler.actual_control_signal_sh_channel) == 0.0


@pytest.mark.base
def test_a_boiler_refuses_a_distribution_flow_below_zero() -> None:
    """Catches a wiring with a turned sign that is taken for a standing circuit."""
    with pytest.raises(hydronics.NegativeMassFlowError):
        BoilerStep.run(
            space_heating_flow_in_kg_per_second=-0.27,
            control_signal=1.0,
            operating_mode=HeatingMode.SPACE_HEATING.value,
            space_heating_return=35.0,
        )


@pytest.mark.base
def test_a_set_temperature_that_is_no_number_reaches_the_results() -> None:
    """Catches a NaN set temperature replaced by the 80 °C limit, which would run the boiler at full power unnoticed."""
    boiler, output = BoilerStep.run(
        space_heating_flow_in_kg_per_second=DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND,
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        space_heating_return=35.0,
        space_heating_set=math.nan,
    )
    assert math.isnan(output(boiler.water_output_temperature_sh_channel))


@pytest.mark.base
@pytest.mark.parametrize(("has_a_buffer", "expected_set_in_celsius"), [(True, 50.0), (False, 45.0)])
def test_the_controller_adds_the_buffer_charge_offset_only_with_a_buffer(has_a_buffer: bool, expected_set_in_celsius: float) -> None:
    """Catches emitters without a buffer supplied 5 K above the heating curve, an offset meant for charging a buffer."""
    config = GenericBoilerControllerConfig.preset_modulating("Controller")
    config.with_domestic_hot_water_preparation = True
    config.minimal_thermal_power_in_watt = 2000.0
    config.maximal_thermal_power_in_watt = 20000.0
    controller = GenericBoilerController(SimulationParameters.one_day_only(2021, 60), config, DisplayConfig())
    stsv, fakes = AllInputsRig.build(controller)
    if not has_a_buffer:
        part = controller.space_heating_part_load
        for channel in (part.end_temperature_channel, part.end_temperature_without_circuit_channel):
            channel.source_output = None
    outputs = AllInputsRig.step(
        controller,
        stsv,
        fakes,
        {
            GenericBoilerController.WaterTemperatureInputFromDHWStorage: 60.0,
            GenericBoilerController.WaterTemperatureInputFromWaterStorage: 30.0,
            GenericBoilerController.SpaceHeatingSupplyTemperatureSetInCelsius: 45.0,
            GenericBoilerController.HeatingSeason: 1.0,
        },
    )
    assert outputs[GenericBoilerController.TargetTemperatureShInCelsius] == expected_set_in_celsius


@pytest.mark.base
@pytest.mark.parametrize(
    ("is_modulating", "burnt_share", "expected_efficiency"),
    [(1.0, 0.639312, 0.877 + 0.011 / 0.7 * (1.0 - 0.639312)), (0.0, 1.0, 0.877)],
    ids=["modulating", "on-off"],
)
def test_a_boiler_on_the_distribution_flow_is_throttled_and_burns_what_its_heat_needs(
    is_modulating: float, burnt_share: float, expected_efficiency: float
) -> None:
    """A throttled boiler that burnt its commanded fuel would bill heat the distribution system's flow does not carry.

    On a 70 °C return the burner's full-load heat, 20000 * 0.877 = 17540 W (no condensing gain above 60 °C), would
    raise 0.27 kg/s by 15.5 K to 85.5 °C. The supply stops at the 80 °C maximum, so the flow carries
    0.27 * 4180 * 10 = 11286 W. An on/off burner cycles at 20 kW and burns that heat over 0.877. A modulating one goes
    down to the power P that gives this heat, P * (0.877 + 0.011 / 0.7 * (1 - P / 20 kW)) = 11286 W, so P = 12786.2 W,
    and reports 0.639 of its maximal power, not the signal 1 it was sent.
    """
    boiler, output = BoilerStep.run(
        space_heating_flow_in_kg_per_second=DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND,
        control_signal=1.0,
        operating_mode=HeatingMode.SPACE_HEATING.value,
        lift=5.0,
        space_heating_return=70.0,
        hot_water_return=50.0,
        is_modulating=is_modulating,
    )
    booked_power_in_watt = output(boiler.thermal_output_power_sh_channel)
    assert output(boiler.water_output_temperature_sh_channel) == 80.0
    assert output(boiler.water_output_mass_flow_sh_channel) == DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND
    assert booked_power_in_watt == pytest.approx(
        DistributionFlowCase.MASS_FLOW_IN_KG_PER_SECOND * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 10.0, rel=1e-12
    )
    expected_fuel_in_watt = booked_power_in_watt / expected_efficiency
    assert output(boiler.total_fuel_input_power_channel) == pytest.approx(expected_fuel_in_watt, rel=1e-6)
    assert output(boiler.combustion_heat_loss_channel) == pytest.approx(expected_fuel_in_watt - booked_power_in_watt, rel=1e-5)
    assert output(boiler.actual_control_signal_sh_channel) == pytest.approx(burnt_share, rel=1e-6)

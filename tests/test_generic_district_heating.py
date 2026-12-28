"""District heating test."""

from __future__ import annotations

from typing import Dict

import pandas as pd
import pytest

from hisim import hydronics, loadtypes as lt, simulator as sim
from hisim.components.generic_district_heating import DistrictHeating, DistrictHeatingConfig, DistrictHeatingController, DistrictHeatingControllerConfig, HeatingMode
from hisim.config import SizingContext
from hisim.contracts.energy_ports import LoopQuantity
from hisim.subcomponents.pumps import FixedLiftPump
from tests.part_load_rigs import AllInputsRig


@pytest.mark.base
@pytest.mark.parametrize(
    [
        "with_warm_water",
        "is_heating_season",
        "sh_current_water_temperature",
        "sh_target_water_temperature",
        "dhw_input_temperature",
        "expected_mode",
    ],
    [
        (False, True, 20, 70, None, HeatingMode.SPACE_HEATING),
        (False, True, 55, 25, None, HeatingMode.OFF),
        (False, True, 40, 23, None, HeatingMode.OFF),
        (False, False, 20, 25, None, HeatingMode.OFF),
        (True, True, 15, 30, 30, HeatingMode.DOMESTIC_HOT_WATER),
        (True, False, 15, 30, 30, HeatingMode.DOMESTIC_HOT_WATER),
        (True, True, 40, 25, 50, HeatingMode.OFF),
        (True, True, 25, 60, 50, HeatingMode.SPACE_HEATING),
        (True, False, 25, 30, 50, HeatingMode.OFF),
    ],
)
def test_controller_determine_operating_mode(
    with_warm_water: bool,
    is_heating_season: bool,
    sh_current_water_temperature: float,
    sh_target_water_temperature: float,
    dhw_input_temperature: float | None,
    expected_mode: HeatingMode,
) -> None:
    """Test determination of operating mode."""

    testee = given_default_controller_testee(with_warm_water=with_warm_water)

    testee.determine_operating_mode(
        is_heating_season,
        sh_current_water_temperature,
        sh_target_water_temperature,
        dhw_input_temperature,
    )

    assert testee.controller_mode == expected_mode


@pytest.mark.base
@pytest.mark.parametrize(
    (
        "connected_load_in_watt",
        "return_temperature_in_celsius",
        "lift_in_kelvin",
        "supply_temperature_set_in_celsius",
        "expected_power_in_watt",
        "expected_supply_temperature_in_celsius",
        "expected_mass_flow_in_kg_per_second",
    ),
    [
        # the set temperature is the return plus the lift: the supply reaches it
        (15000, 50, 20, 70, 3000, 70, 0.03588516746411483),
        (20000, 50, 20, 70, 4000, 70, 0.04784688995215311),
        # the return is the step mean, not the start temperature the controller added its lift to, so the set
        # temperature differs from the return plus the lift: the supply stops at the set temperature
        (15000, 52.5, 20, 70, 0.03588516746411483 * 4180 * 17.5, 70, 0.03588516746411483),
        (15000, 47.5, 20, 70, 0.03588516746411483 * 4180 * 22.5, 70, 0.03588516746411483),
        # a return above the set temperature: the supply stays at the return, nothing flows into the tank
        (15000, 71, 20, 70, 0, 71, 0.03588516746411483),
        # no lift asked for: the circuit idles at its return
        (15000, 70, 0, 70, 0, 70, 0),
        # the set temperature 120 °C lies beyond the connected load: the supply stops at return + 100 K
        (15000, 20, 100, 120, 15000, 120, 0.03588516746411483),
        # a connected load of 0 W: no flow and no heat; the supply is the set temperature, not 0 / 0
        (0, 50, 20, 70, 0, 70, 0),
    ],
)
def test_the_hot_water_circuit_reaches_the_set_temperature_within_the_connected_load(
    connected_load_in_watt: float,
    return_temperature_in_celsius: float,
    lift_in_kelvin: float,
    supply_temperature_set_in_celsius: float,
    expected_power_in_watt: float,
    expected_supply_temperature_in_celsius: float,
    expected_mass_flow_in_kg_per_second: float,
) -> None:
    """A substation that supplied the return plus the lift rather than the set temperature would overshoot.

    The return is the tank's step mean while the controller adds its lift to the start temperature, so the two
    differ; the circuit must aim at the set temperature, within what the connected load carries at the pump's flow.
    """
    circuit = DistrictHeating.hot_water_circuit(
        return_temperature_in_celsius=return_temperature_in_celsius,
        lift_in_kelvin=lift_in_kelvin,
        supply_temperature_set_in_celsius=supply_temperature_set_in_celsius,
        connected_load_in_watt=connected_load_in_watt,
        pump=FixedLiftPump(target_lift_in_kelvin=100.0),
    )
    assert circuit.power_w == pytest.approx(expected_power_in_watt, rel=1e-12, abs=1e-9)
    assert circuit.t_supply_c == pytest.approx(expected_supply_temperature_in_celsius, rel=1e-15)
    assert circuit.mass_flow_kg_per_s == expected_mass_flow_in_kg_per_second
    assert circuit.power_w == hydronics.circuit_power_w(
        mass_flow_kg_per_s=circuit.mass_flow_kg_per_s,
        t_supply_c=circuit.t_supply_c,
        t_return_c=return_temperature_in_celsius,
    )


@pytest.mark.base
@pytest.mark.parametrize(
    [
        "connected_load_in_w",
        "water_input_temperature_deg_c",
        "delta_temperature_needed_in_celsius",
        "water_mass_flow_rate_in_kg_per_s",
        "expected_thermal_power_delivered_in_w",
        "expected_thermal_energy_delivered_in_watt_hour",
        "expected_water_output_temperature_deg_c",
    ],
    [
        (20000, 20, 5, 0.5, 0.5 * 4180 * 5, 0.5 * 4180 * 5 / 60, 25),
        (10000, 20, 5, 0.5, 10000, 10000 / 60, 24.784688995215312),  # max thermal power is limited
        (20000, 20, 0, 0.5, 0, 0, 20),
    ],
)
def test_component_get_space_heating_outputs(
    connected_load_in_w: float,
    water_input_temperature_deg_c: float,
    delta_temperature_needed_in_celsius: float,
    water_mass_flow_rate_in_kg_per_s: float,
    expected_thermal_power_delivered_in_w: float,
    expected_thermal_energy_delivered_in_watt_hour: float,
    expected_water_output_temperature_deg_c: float,
) -> None:
    """Test calculation of space heating outputs."""

    testee = given_default_component_testee()
    testee.config.connected_load_in_w = connected_load_in_w

    circuit = testee._calculate_space_heating_outputs(  # pylint: disable=protected-access  # the space-heating law
        water_mass_flow_rate_in_kg_per_s,
        delta_temperature_needed_in_celsius,
        water_input_temperature_deg_c,
        available_load_in_w=connected_load_in_w
    )

    assert circuit.thermal_power_in_watt == pytest.approx(expected_thermal_power_delivered_in_w, rel=1e-12)
    assert circuit.thermal_energy_in_watt_hour == pytest.approx(expected_thermal_energy_delivered_in_watt_hour, rel=1e-12)
    assert circuit.supply_temperature_in_celsius == pytest.approx(expected_water_output_temperature_deg_c, rel=1e-15)


def given_default_controller_testee(
    with_warm_water: bool = False,
) -> DistrictHeatingController:
    """Create default controller testee."""

    simulation_parameters = sim.SimulationParameters.full_year(
        year=2021, seconds_per_timestep=60
    )
    config = DistrictHeatingControllerConfig.preset_standard("DistrictHeatingController")
    config.with_domestic_hot_water_preparation = with_warm_water
    return DistrictHeatingController(simulation_parameters, config)


def given_default_component_testee(with_warm_water: bool = False) -> DistrictHeating:
    """Create default component testee."""

    simulation_parameters = sim.SimulationParameters.full_year(
        year=2021, seconds_per_timestep=60
    )
    config = DistrictHeatingConfig.preset_standard("DistrictHeating")
    config.with_domestic_hot_water_preparation = with_warm_water
    config.connected_load_in_w = 20000.0

    return DistrictHeating(simulation_parameters, config)


@pytest.mark.base
@pytest.mark.parametrize(
    ("both_at_once", "expected_mode"),
    [(True, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL), (False, HeatingMode.DOMESTIC_HOT_WATER)],
)
def test_the_controller_heats_both_circuits_at_once_only_if_configured(both_at_once: bool, expected_mode: HeatingMode) -> None:
    """Catches a controller that drops its parallel option: a 20 °C circuit below its 70 °C and a cold tank ask at once."""
    config = DistrictHeatingControllerConfig.preset_standard("DistrictHeatingController")
    config.with_domestic_hot_water_preparation = True
    config.parallel_space_heating_and_dhw_option = both_at_once
    controller = DistrictHeatingController(sim.SimulationParameters.one_day_only(2021, 900), config)
    controller.determine_operating_mode(True, 20.0, 70.0, 30.0)
    assert controller.controller_mode is expected_mode


@pytest.mark.base
@pytest.mark.parametrize("tank_temperature_in_celsius", [45.0, 65.0])
def test_the_controller_sets_the_tank_s_start_temperature_plus_the_lift_it_asks_for(
    tank_temperature_in_celsius: float,
) -> None:
    """A set temperature other than the tank's start temperature plus the lift would charge to the wrong target.

    Without a request the lift is 0 and the set temperature the start temperature itself, not a 0 °C marker.
    """
    controller = given_default_controller_testee(with_warm_water=True)
    outputs = AllInputsRig.step_once(
        controller,
        {
            DistrictHeatingController.WaterTemperatureInputFromWarmWaterStorage: tank_temperature_in_celsius,
            DistrictHeatingController.HeatingSeason: 0.0,
            DistrictHeatingController.WaterTemperatureInputFromHeatDistributionSystem: 30.0,
            DistrictHeatingController.SpaceHeatingSupplyTemperatureSetInCelsius: 30.0,
        },
    )
    lift_in_kelvin = outputs[DistrictHeatingController.DeltaTemperatureNeededForDHW]
    assert outputs[DistrictHeatingController.SupplyTemperatureSetForDHWInCelsius] == (
        tank_temperature_in_celsius + lift_in_kelvin
    )


@pytest.mark.base
def test_a_controller_without_hot_water_has_no_set_temperature_output() -> None:
    """A set temperature output without a tank would have to publish a made-up value; it is not declared at all."""
    controller = given_default_controller_testee(with_warm_water=False)
    assert DistrictHeatingController.SupplyTemperatureSetForDHWInCelsius not in [
        output.field_name for output in controller.outputs
    ]


@pytest.mark.base
def test_the_substation_passes_the_distribution_flow_on_and_refuses_to_pump_its_space_heating_loop() -> None:
    """Catches a substation that claims a pump it does not have, or whose loops the build cannot walk.

    HiSim's substation has no space-heating pump: it heats the flow the heat distribution system pumps and passes it
    on, which its configuration states with ``pumps_space_heating_loop`` false by default (D16 of
    ``roadmap/fluid_loops_spec.md``); true is refused when it is built. Its hot-water loop it pumps, and it reads its own
    flow back from the tank on ``WaterInputMassFlowRateReturningDhw``.
    """
    config = DistrictHeatingConfig.preset_standard("DistrictHeating")
    config.with_domestic_hot_water_preparation = True
    config.connected_load_in_w = 20000.0
    substation = DistrictHeating(sim.SimulationParameters.one_day_only(2021, 900), config)
    pumping = {port_set.loop.name: port_set.loop.pumps for port_set in substation.port_sets()}
    assert pumping == {"space_heating": False, "dhw": True}
    (hot_water,) = [port_set for port_set in substation.port_sets() if port_set.loop.name == "dhw"]
    assert hot_water.channels[LoopQuantity.FLOW_IN].field_name == DistrictHeating.WaterInputMassFlowRateReturningDhw
    config.pumps_space_heating_loop = True
    with pytest.raises(ValueError, match="the district-heating substation has no space-heating pump"):
        DistrictHeating(sim.SimulationParameters.one_day_only(2021, 900), config)


@pytest.mark.base
def test_the_connection_contributes_the_conventional_design_supply_class() -> None:
    """Catches a district heating connection whose radiators would be designed for 55/45 °C instead of 70/55 °C.

    The heat-distribution controller reads the class as the sizing fact ``generator_design_supply_class``; a district
    heating substation is ``CONVENTIONAL`` (owner decision D11 of 2026-12-10).
    """
    config = DistrictHeatingConfig.preset_standard("DistrictHeating")
    config.connected_load_in_w = 20000.0
    facts = DistrictHeatingConfig.sizing_facts(config, SizingContext())
    assert facts["generator_design_supply_class"] is lt.DesignSupplyClass.CONVENTIONAL


@pytest.mark.base
def test_the_controller_commits_the_mode_it_held_after_a_forced_pass() -> None:
    """A forced pass must not discard the mode the step decided, or the next step loses the charge latch.

    A forced pass republishes the outputs of the last unforced pass. Restoring the start-of-step mode into the
    controller on every pass and saving that instead would commit a different mode than the output shows, and the
    next step would ignore the running hot-water charge.
    """
    controller = given_default_controller_testee(with_warm_water=True)
    stsv, fakes = AllInputsRig.build(controller)
    step_values = {
        DistrictHeatingController.WaterTemperatureInputFromHeatDistributionSystem: 30.0,
        DistrictHeatingController.SpaceHeatingSupplyTemperatureSetInCelsius: 30.0,
        DistrictHeatingController.HeatingSeason: 0.0,
        DistrictHeatingController.WaterTemperatureInputFromWarmWaterStorage: 40.0,
    }
    controller.i_save_state()
    controller.i_restore_state()
    unforced = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(unforced[DistrictHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER
    controller.i_restore_state()
    forced = AllInputsRig.step(controller, stsv, fakes, step_values, force_convergence=True)
    assert forced[DistrictHeatingController.OperatingMode] == unforced[DistrictHeatingController.OperatingMode]
    controller.i_save_state()
    assert controller.previous_controller_mode is HeatingMode.DOMESTIC_HOT_WATER
    controller.i_restore_state()
    step_values[DistrictHeatingController.WaterTemperatureInputFromWarmWaterStorage] = 50.0
    next_step = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(next_step[DistrictHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER


@pytest.mark.base
def test_the_controller_decides_every_pass_from_the_start_of_step_mode() -> None:
    """A second pass in the same step must decide from the start-of-step mode, not latch the first pass's mode.

    The first pass sees a 40 °C tank and starts a hot-water charge. Raising the tank to 50 °C within the same step
    must end the charge decision because the start-of-step mode was OFF; deciding from the first pass's mode would
    keep charging to 60 °C.
    """
    controller = given_default_controller_testee(with_warm_water=True)
    stsv, fakes = AllInputsRig.build(controller)
    step_values = {
        DistrictHeatingController.WaterTemperatureInputFromHeatDistributionSystem: 30.0,
        DistrictHeatingController.SpaceHeatingSupplyTemperatureSetInCelsius: 30.0,
        DistrictHeatingController.HeatingSeason: 0.0,
        DistrictHeatingController.WaterTemperatureInputFromWarmWaterStorage: 40.0,
    }
    controller.i_save_state()
    controller.i_restore_state()
    first_pass = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(first_pass[DistrictHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER
    step_values[DistrictHeatingController.WaterTemperatureInputFromWarmWaterStorage] = 50.0
    second_pass = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(second_pass[DistrictHeatingController.OperatingMode]) is HeatingMode.OFF
    assert controller.previous_controller_mode is HeatingMode.OFF


@pytest.mark.base
def test_get_component_kpi_entries_rounds_the_total_heat_once_not_each_part() -> None:
    """Catches district heating summing two rounded parts instead of rounding the total once.

    76.531 kWh of space heat and 10.635 kWh of hot water total 87.166 kWh: rounding each part first gave
    76.5 + 10.6 = 87.1 kWh; rounding the unrounded total once gives 87.2 kWh.
    """
    simulation_parameters = sim.SimulationParameters.one_day_only(2021, 3600)
    config = DistrictHeatingConfig.preset_standard("DistrictHeating")
    config.with_domestic_hot_water_preparation = True
    config.connected_load_in_w = 20000.0
    district_heating = DistrictHeating(simulation_parameters, config)
    all_outputs = list(district_heating.outputs)

    def output_index(field_name: str) -> int:
        """Return the column index for ``field_name`` on this district heating component."""
        for index, output in enumerate(all_outputs):
            if output.component_name == district_heating.component_name and output.field_name == field_name:
                return index
        raise AssertionError(f"Expected output {field_name} not found in all_outputs")

    data = {index: [0.0, 0.0] for index in range(len(all_outputs))}
    data[output_index(DistrictHeating.ThermalOutputShPower)] = [38000.0, 38531.0]
    data[output_index(DistrictHeating.ThermalOutputDhwPower)] = [10000.0, 635.0]

    entries = {
        entry.name: entry.value
        for entry in district_heating.get_component_kpi_entries(
            all_outputs=all_outputs, postprocessing_results=pd.DataFrame(data)
        )
    }

    assert entries["Energy consumption for space heating"] == pytest.approx(76.5)
    assert entries["Energy consumption for domestic hot water"] == pytest.approx(10.6)
    assert entries["Total energy consumption"] == pytest.approx(87.2)


class SubstationRig:
    """A 10 kW substation without hot water, one 900 s step on fake inputs."""

    @staticmethod
    def space_heating_step(flow_in_kg_per_second: float, return_in_celsius: float, set_in_celsius: float) -> Dict[str, float]:
        """Return every output by name of a step in space-heating mode.

        Args:
            flow_in_kg_per_second: The flow the distribution system pumps, in kg/s.
            return_in_celsius: The distribution system's return temperature, in °C.
            set_in_celsius: The supply temperature the controller asks for, in °C.

        Returns:
            The substation's outputs by field name.
        """
        config = DistrictHeatingConfig.preset_standard("DistrictHeating")
        config.with_domestic_hot_water_preparation = False
        config.connected_load_in_w = 10_000.0
        return AllInputsRig.step_once(
            DistrictHeating(sim.SimulationParameters.one_day_only(2021, 900), config),
            {
                DistrictHeating.HeatingMode: HeatingMode.SPACE_HEATING.value,
                DistrictHeating.WaterInputMassFlowRateFromHeatDistributionSystem: flow_in_kg_per_second,
                DistrictHeating.WaterInputTemperatureSh: return_in_celsius,
                DistrictHeating.SupplyTemperatureSetForSHInCelsius: set_in_celsius,
            },
        )


@pytest.mark.base
@pytest.mark.parametrize(
    ("flow_in_kg_per_second", "return_in_celsius", "set_in_celsius", "expected_heat_in_watt", "expected_supply_in_celsius"),
    [
        (0.2, 30.0, 35.0, 4180.0, 35.0),
        (0.2, 30.0, 50.0, 10_000.0, 30.0 + 10_000.0 / 836.0),  # 16720 W asked for, the 10 kW connection carries 11.96 K
        (0.2, 36.0, 35.0, 0.0, 36.0),  # the heating curve fell below the standing water
        (0.0, 30.0, 35.0, 0.0, 30.0),
    ],
    ids=["to-the-set-temperature", "limited-by-the-connection", "return-above-the-set-temperature", "no-flow"],
)
def test_the_substation_heats_the_distribution_flow_to_the_set_temperature(
    flow_in_kg_per_second: float,
    return_in_celsius: float,
    set_in_celsius: float,
    expected_heat_in_watt: float,
    expected_supply_in_celsius: float,
) -> None:
    """Catches a substation that heats past the set temperature, cools a warmer return, or heats water that stands."""
    outputs = SubstationRig.space_heating_step(flow_in_kg_per_second, return_in_celsius, set_in_celsius)
    assert outputs[DistrictHeating.ThermalOutputShPower] == pytest.approx(expected_heat_in_watt, rel=1e-12)
    assert outputs[DistrictHeating.WaterOutputShTemperature] == pytest.approx(expected_supply_in_celsius, rel=1e-12)
    assert outputs[DistrictHeating.WaterOutputShMassFlowRate] == flow_in_kg_per_second


@pytest.mark.base
def test_the_substation_refuses_a_distribution_flow_below_zero() -> None:
    """Catches a wiring with a turned sign that is taken for a standing circuit."""
    with pytest.raises(hydronics.NegativeMassFlowError):
        SubstationRig.space_heating_step(-0.2, 30.0, 35.0)

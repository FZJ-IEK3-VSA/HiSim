"""Unit tests for :mod:`hisim.components.generic_electric_heating`.

These tests pin down the data-validation behaviour of
:meth:`ElectricHeating.get_cost_opex`, which previously relied on bare
``assert`` statements for runtime checks that depend on simulation data.
Bare asserts are stripped under ``python -O``, so the checks are replaced
with explicit :class:`ValueError` raises that survive optimization flags and
carry a meaningful message.

The tests construct an :class:`ElectricHeating` instance and call
``get_cost_opex`` directly with a hand-built ``all_outputs`` list and a
matching :class:`pandas.DataFrame`, avoiding the cost of a full simulation.
"""

from typing import List

import pandas as pd
import pytest

from hisim import hydronics
from hisim import loadtypes as lt
from hisim.component import ComponentOutput
from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig
from hisim.config import ComponentID, DisplayConfig, Size, SizingContext
from hisim.components.dual_circuit_system import HeatingMode
from hisim.components.generic_electric_heating import ElectricHeating, ElectricHeatingConfig
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pumps import ControllerLiftPump
from tests.part_load_rigs import AllInputsRig

# Mark every test in this module as a fast ``base`` test (see pytest.ini).
pytestmark: pytest.MarkDecorator = pytest.mark.base

# One-hour timestep keeps the Watt -> kWh conversion arithmetic simple:
#   sum(values) * seconds_per_timestep / 3.6e6 == sum(values) * 3600 / 3.6e6
#   == sum(values) * 1e-3.
_SECONDS_PER_TIMESTEP = 3600
_N_TIMESTEPS = 2


def _make_electric_heating(
    seconds_per_timestep: int = _SECONDS_PER_TIMESTEP,
) -> ElectricHeating:
    """Build an :class:`ElectricHeating` with DHW preparation enabled.

    Enabling domestic-hot-water preparation ensures both the space-heating and
    DHW electric power outputs are declared, which is what ``get_cost_opex``
    searches for in ``all_outputs``.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=seconds_per_timestep
    )
    config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
    config.with_domestic_hot_water_preparation = True
    config.maximum_electric_power_w = 40000.0
    return ElectricHeating(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
        my_display_config=DisplayConfig(display_in_webtool=True),
    )


def _matching_outputs(component: ElectricHeating) -> List[ComponentOutput]:
    """Return the component's own outputs to use as the ``all_outputs`` argument.

    ``get_cost_opex`` matches outputs by ``component_name``, ``load_type``,
    ``field_name`` and ``unit``; the component's declared outputs already carry
    the correct ``component_name`` and field-name constants, so reusing them
    keeps the test robust against renaming.
    """
    return list(component.outputs)


def _postprocessing_results(
    all_outputs: List[ComponentOutput],
    component: ElectricHeating,
    sh_power_watts: List[float],
    dhw_power_watts: List[float],
) -> pd.DataFrame:
    """Build a ``postprocessing_results`` frame aligned with ``all_outputs``.

    The column at position ``index`` corresponds to ``all_outputs[index]`` (the
    same convention ``get_cost_opex`` uses via ``postprocessing_results.iloc[:, index]``).
    The space-heating and DHW electric-power columns are set to the provided
    wattage profiles; every other column is zero-filled so it does not affect
    the consumption sums.
    """
    sh_index = _electric_power_index(all_outputs, component.ElectricOutputShPower)
    dhw_index = _electric_power_index(all_outputs, component.ElectricOutputDhwPower)
    data: dict = {
        i: ([0.0] * _N_TIMESTEPS) for i in range(len(all_outputs))
    }
    data[sh_index] = list(sh_power_watts)
    data[dhw_index] = list(dhw_power_watts)
    return pd.DataFrame(data)


def _electric_power_index(all_outputs: List[ComponentOutput], field_name: str) -> int:
    """Find the position of an ELECTRICITY/WATT output by field name."""
    for index, output in enumerate(all_outputs):
        if (
            output.load_type == lt.LoadTypes.ELECTRICITY
            and output.unit == lt.Units.WATT
            and output.field_name == field_name
        ):
            return index
    raise AssertionError(f"Expected output {field_name} not found in all_outputs")


def test_get_cost_opex_computes_consumption_from_both_outputs() -> None:
    """With both electric-power outputs present, OPEX consumption is summed correctly.

    1000 W for 2 h == 2.0 kWh (space heating); 2000 W for 2 h == 4.0 kWh (DHW);
    total == 6.0 kWh. The conversion is sum(W) * seconds_per_timestep / 3.6e6.
    """
    electric_heating = _make_electric_heating()
    all_outputs = _matching_outputs(electric_heating)
    postprocessing_results = _postprocessing_results(
        all_outputs,
        electric_heating,
        sh_power_watts=[1000.0, 1000.0],
        dhw_power_watts=[2000.0, 2000.0],
    )

    opex = electric_heating.get_cost_opex(
        all_outputs=all_outputs, postprocessing_results=postprocessing_results
    )

    assert opex.consumption_for_space_heating_in_kwh == pytest.approx(2.0)
    assert opex.consumption_for_domestic_hot_water_in_kwh == pytest.approx(4.0)
    assert opex.total_consumption_in_kwh == pytest.approx(6.0)
    assert opex.loadtype == lt.LoadTypes.ELECTRICITY


def test_get_cost_opex_rounds_the_total_once_not_each_part() -> None:
    """Catches electric heating summing two rounded parts instead of rounding the total once.

    76.531 kWh for space heating and 10.635 kWh for hot water total 87.166 kWh: rounding each part first gave
    76.5 + 10.6 = 87.1 kWh; rounding the unrounded total once gives 87.2 kWh.
    """
    electric_heating = _make_electric_heating()
    all_outputs = _matching_outputs(electric_heating)
    postprocessing_results = _postprocessing_results(
        all_outputs,
        electric_heating,
        sh_power_watts=[38000.0, 38531.0],
        dhw_power_watts=[10000.0, 635.0],
    )

    opex = electric_heating.get_cost_opex(
        all_outputs=all_outputs, postprocessing_results=postprocessing_results
    )

    assert opex.consumption_for_space_heating_in_kwh == pytest.approx(76.5)
    assert opex.consumption_for_domestic_hot_water_in_kwh == pytest.approx(10.6)
    assert opex.total_consumption_in_kwh == pytest.approx(87.2)
    factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(2021, "DE")
    assert opex.co2_footprint_in_kg == pytest.approx(87.166 * factors.electricity_footprint_in_kg_per_kwh)
    assert opex.opex_energy_cost_in_euro == pytest.approx(87.166 * factors.electricity_costs_in_euro_per_kwh)


def test_get_cost_opex_raises_when_space_heating_output_missing() -> None:
    """A missing ``ElectricOutputShPower`` raises ``ValueError``, not ``AssertionError``.

    This is the regression guard for replacing the bare ``assert`` with an
    explicit raise: the validation must survive ``python -O`` and name the
    missing output channel.
    """
    electric_heating = _make_electric_heating()
    all_outputs = [
        output
        for output in _matching_outputs(electric_heating)
        if output.field_name != electric_heating.ElectricOutputShPower
    ]
    # Provide a valid DHW column so the failure is attributable to the missing
    # space-heating output, not the missing DHW output.
    dhw_index = _electric_power_index(all_outputs, electric_heating.ElectricOutputDhwPower)
    data: dict = {i: ([0.0] * _N_TIMESTEPS) for i in range(len(all_outputs))}
    data[dhw_index] = [2000.0, 2000.0]
    postprocessing_results = pd.DataFrame(data)

    with pytest.raises(ValueError, match=electric_heating.ElectricOutputShPower):
        electric_heating.get_cost_opex(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )


def test_get_cost_opex_raises_when_dhw_output_missing() -> None:
    """A missing ``ElectricOutputDhwPower`` raises ``ValueError`` naming the output."""
    electric_heating = _make_electric_heating()
    all_outputs = [
        output
        for output in _matching_outputs(electric_heating)
        if output.field_name != electric_heating.ElectricOutputDhwPower
    ]
    sh_index = _electric_power_index(all_outputs, electric_heating.ElectricOutputShPower)
    data = {i: ([0.0] * _N_TIMESTEPS) for i in range(len(all_outputs))}
    data[sh_index] = [1000.0, 1000.0]
    postprocessing_results = pd.DataFrame(data)

    with pytest.raises(ValueError, match=electric_heating.ElectricOutputDhwPower):
        electric_heating.get_cost_opex(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )


def test_electric_heating_display_config_default_instances_are_isolated() -> None:
    """Omitting ``my_display_config`` must not share one default across instances.

    Regression guard for the mutable-default-argument pitfall: each
    :class:`ElectricHeating` constructed without an explicit
    ``my_display_config`` must receive its own :class:`DisplayConfig`
    instance, and the default must keep ``display_in_webtool=True``.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP
    )
    config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
    config.maximum_electric_power_w = 40000.0

    first = ElectricHeating(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    second = ElectricHeating(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    assert isinstance(first.my_display_config, DisplayConfig)
    assert isinstance(second.my_display_config, DisplayConfig)
    assert first.my_display_config is not second.my_display_config
    assert first.my_display_config.display_in_webtool is True
    assert second.my_display_config.display_in_webtool is True

    # Mutating one must not propagate to the other.
    first.my_display_config.display_in_webtool = False
    assert second.my_display_config.display_in_webtool is True


def test_electric_heating_controller_display_config_default_instances_are_isolated() -> None:
    """The controller default ``my_display_config`` must also be per-instance."""
    from hisim.components.generic_electric_heating import (
        ElectricHeatingController,
        ElectricHeatingControllerConfig,
    )

    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP
    )
    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")

    first = ElectricHeatingController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )
    second = ElectricHeatingController(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
    )

    assert isinstance(first.my_display_config, DisplayConfig)
    assert isinstance(second.my_display_config, DisplayConfig)
    assert first.my_display_config is not second.my_display_config
    # The controller default is DisplayConfig() -> display_in_webtool False.
    assert first.my_display_config.display_in_webtool is False
    assert second.my_display_config.display_in_webtool is False

    first.my_display_config.display_in_webtool = True
    assert second.my_display_config.display_in_webtool is False


@pytest.mark.base
@pytest.mark.parametrize(
    (
        "return_temperature_in_celsius",
        "lift_in_kelvin",
        "supply_temperature_set_in_celsius",
        "expected_supply_temperature_in_celsius",
        "expected_power_share",
    ),
    [
        (50.0, 25.0, 80.0, 75.0, 0.25),  # a quarter of the maximal power, nothing caps the supply
        (60.0, 25.0, 75.0, 75.0, 0.25 * 15.0 / 25.0),  # the controller's 75 °C caps: three fifths of the heat
        (45.0, 25.0, 75.0, 70.0, 0.25),  # below the set temperature: not capped
        (44.2, 115.0, 80.0, 80.0, 35.8 / 115.0),  # full power, but the 80 °C maximum caps the supply
        (78.0, 25.0, 75.0, 78.0, 0.0),  # the return above the cap: the supply stays at the return
        (60.0, 0.0, 75.0, 60.0, 0.0),  # no lift: the circuit idles at its return
    ],
)
def test_the_hot_water_circuit_books_the_heat_its_water_carries(
    return_temperature_in_celsius: float,
    lift_in_kelvin: float,
    supply_temperature_set_in_celsius: float,
    expected_supply_temperature_in_celsius: float,
    expected_power_share: float,
) -> None:
    """A heater that booked its regulated power instead of what its water carries would bill a capped charge in full.

    The heater regulates ``P = P_max lift / 100 K`` (at most ``P_max``), pumps ``P / (c lift)`` and supplies the
    return plus the lift, capped at the lower of the 80 °C maximum and the controller's set temperature; the heat
    is the share of the regulated power the capped lift carries.
    """
    maximal_power_in_watt = 40000.0
    circuit = ElectricHeating.hot_water_circuit(
        return_temperature_in_celsius=return_temperature_in_celsius,
        lift_in_kelvin=lift_in_kelvin,
        supply_temperature_set_in_celsius=supply_temperature_set_in_celsius,
        maximal_supply_temperature_in_celsius=80.0,
        maximal_power_in_watt=maximal_power_in_watt,
        pump=ControllerLiftPump(),
    )
    assert circuit.t_supply_c == pytest.approx(expected_supply_temperature_in_celsius, rel=1e-15)
    assert circuit.power_w == pytest.approx(expected_power_share * maximal_power_in_watt, rel=1e-12, abs=1e-9)
    assert circuit.power_w == hydronics.circuit_power_w(
        mass_flow_kg_per_s=circuit.mass_flow_kg_per_s,
        t_supply_c=circuit.t_supply_c,
        t_return_c=return_temperature_in_celsius,
    )


@pytest.mark.base
def test_the_idle_hot_water_circuit_supplies_its_return_while_the_rooms_are_heated() -> None:
    """An idle circuit whose supply was not its return would carry heat nobody booked into the tank."""

    heater = _make_electric_heating()
    outputs = AllInputsRig.step_once(
        heater,
        {
            ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING.value,
            ElectricHeating.TheoreticalHeatingDemand: 3000.0,
            ElectricHeating.TheoreticalHeatingEnergyDemand: 750.0,
            ElectricHeating.WaterInputTemperatureDhw: 52.5,
            ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 75.0,
        },
    )
    assert outputs[ElectricHeating.WaterOutputDhwTemperature] == 52.5
    assert outputs[ElectricHeating.WaterOutputDhwMassFlowRate] == 0.0
    assert outputs[ElectricHeating.ThermalOutputShPower] == 3000.0
    assert outputs[ElectricHeating.ElectricOutputShPower] == 3000.0


@pytest.mark.base
@pytest.mark.parametrize(
    (
        "seconds_per_timestep",
        "demand_in_watt",
        "demand_in_watt_hour",
        "expected_power_in_watt",
        "expected_energy_in_watt_hour",
    ),
    [
        (3600, 5000.0, 5000.0, 2000.0, 2000.0),  # both demand and step energy above the 2 kW cap
        (3600, 3000.0, 1500.0, 2000.0, 1500.0),  # power capped, the building's step energy already below the cap
        (3600, 1500.0, 1500.0, 1500.0, 1500.0),  # below the cap: the full demand is delivered
        (900, 3000.0, 750.0, 2000.0, 500.0),  # the 900 s energy cap: 2 kW over 900 s is 500 Wh
    ],
)
def test_space_heating_only_steps_are_capped_at_the_maximum_electric_power(
    seconds_per_timestep: int,
    demand_in_watt: float,
    demand_in_watt_hour: float,
    expected_power_in_watt: float,
    expected_energy_in_watt_hour: float,
) -> None:
    """Catches a space-heating-only step that follows the building demand past the appliance's electric limit."""
    heater = _make_electric_heating(seconds_per_timestep=seconds_per_timestep)
    heater.config.maximum_electric_power_w = 2000.0
    outputs = AllInputsRig.step_once(
        heater,
        {
            ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING.value,
            ElectricHeating.TheoreticalHeatingDemand: demand_in_watt,
            ElectricHeating.TheoreticalHeatingEnergyDemand: demand_in_watt_hour,
            ElectricHeating.WaterInputTemperatureDhw: 52.5,
            ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 75.0,
        },
    )
    assert outputs[ElectricHeating.ThermalOutputShPower] == pytest.approx(expected_power_in_watt, abs=1e-9)
    assert outputs[ElectricHeating.ThermalOutputShEnergy] == pytest.approx(expected_energy_in_watt_hour, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShPower] == pytest.approx(expected_power_in_watt, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShEnergy] == pytest.approx(expected_energy_in_watt_hour, abs=1e-9)


@pytest.mark.base
def test_maximum_electric_power_accepts_a_per_preset_sizing_law() -> None:
    """A per-preset SizingLaw on maximum_electric_power_w is unresolved, not an invalid concrete value."""
    config = ElectricHeatingConfig(
        component_id=ComponentID(name="ElectricHeating"),
        maximum_electric_power_w=Size.HEATING_LOAD_IN_WATT * 1.0,
    )
    resolved = config.resolve(SizingContext(heating_load_in_watt=3000.0))
    assert resolved.maximum_electric_power_w == pytest.approx(3000.0)


@pytest.mark.base
@pytest.mark.parametrize("invalid_power_in_watt", [0.0, -8000.0, float("nan"), float("inf")])
def test_invalid_maximum_electric_power_is_refused_when_built_and_before_use(
    invalid_power_in_watt: float,
) -> None:
    """Refuses a zero, negative, NaN or infinite maximum at config build, component build and simulation preparation."""
    with pytest.raises(ValueError, match="maximum_electric_power_w"):
        ElectricHeatingConfig(
            component_id=ComponentID(name="ElectricHeating"),
            maximum_electric_power_w=invalid_power_in_watt,
        )

    config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
    config.maximum_electric_power_w = invalid_power_in_watt
    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP
    )
    with pytest.raises(ValueError, match="maximum_electric_power_w"):
        ElectricHeating(
            my_simulation_parameters=my_simulation_parameters,
            config=config,
        )

    heater = _make_electric_heating()
    heater.config.maximum_electric_power_w = invalid_power_in_watt
    with pytest.raises(ValueError, match="maximum_electric_power_w"):
        heater.i_prepare_simulation()


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [3600, 900])
def test_parallel_steps_leave_the_hot_water_power_to_space_heating(
    seconds_per_timestep: int,
) -> None:
    """Parallel mode caps space heating at the maximum minus the 500 W hot-water circuit."""
    heater = _make_electric_heating(seconds_per_timestep=seconds_per_timestep)
    heater.config.maximum_electric_power_w = 2000.0
    demand_in_watt_hour = 3000.0
    expected_power_in_watt = 1500.0
    expected_energy_in_watt_hour = min(
        demand_in_watt_hour,
        expected_power_in_watt * seconds_per_timestep / 3600.0,
    )
    outputs = AllInputsRig.step_once(
        heater,
        {
            ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value,
            ElectricHeating.TheoreticalHeatingDemand: 3000.0,
            ElectricHeating.TheoreticalHeatingEnergyDemand: demand_in_watt_hour,
            ElectricHeating.DeltaTemperatureNeededForDHW: 25.0,
            ElectricHeating.WaterInputTemperatureDhw: 50.0,
            ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 75.0,
        },
    )
    assert outputs[ElectricHeating.ThermalOutputDhwPower] == pytest.approx(500.0, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputDhwPower] == pytest.approx(500.0, abs=1e-9)
    assert outputs[ElectricHeating.ThermalOutputShPower] == pytest.approx(expected_power_in_watt, abs=1e-9)
    assert outputs[ElectricHeating.ThermalOutputShEnergy] == pytest.approx(expected_energy_in_watt_hour, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShPower] == pytest.approx(expected_power_in_watt, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShEnergy] == pytest.approx(expected_energy_in_watt_hour, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShPower] + outputs[ElectricHeating.ElectricOutputDhwPower] == pytest.approx(
        2000.0, abs=1e-9
    )


@pytest.mark.base
def test_parallel_step_refuses_hot_water_power_that_takes_the_whole_maximum() -> None:
    """A hot-water circuit at the full 2 kW leaves no space-heating power and raises."""
    heater = _make_electric_heating()
    heater.config.maximum_electric_power_w = 2000.0
    heater.config.maximal_dhw_supply_temperature_in_celsius = 200.0
    with pytest.raises(ValueError, match="equal or higher"):
        AllInputsRig.step_once(
            heater,
            {
                ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value,
                ElectricHeating.TheoreticalHeatingDemand: 3000.0,
                ElectricHeating.TheoreticalHeatingEnergyDemand: 750.0,
                ElectricHeating.DeltaTemperatureNeededForDHW: 100.0,
                ElectricHeating.WaterInputTemperatureDhw: 50.0,
                ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 200.0,
            },
        )


@pytest.mark.base
def test_the_controller_states_its_hot_water_set_temperature() -> None:
    """A controller that published another set temperature than it charges to would cap the heater elsewhere."""
    from hisim.components.generic_electric_heating import (  # pylint: disable=import-outside-toplevel  # only here
        ElectricHeatingController,
        ElectricHeatingControllerConfig,
    )

    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP), config
    )
    outputs = AllInputsRig.step_once(controller, {ElectricHeatingController.HeatingSeason: 0.0})
    assert outputs[ElectricHeatingController.SupplyTemperatureSetForDHWInCelsius] == (
        60.0 + config.hysteresis_water_temperature_offset
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("heating_season", "tank_temperature_in_celsius", "expected_mode"),
    [
        (1.0, 40.0, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL),
        (0.0, 40.0, HeatingMode.DOMESTIC_HOT_WATER),  # out of the season the cold tank is charged, the rooms are not
        (1.0, 70.0, HeatingMode.SPACE_HEATING),
        (0.0, 70.0, HeatingMode.OFF),
    ],
)
def test_the_controller_heats_the_rooms_only_in_the_heating_season_the_curve_publishes(
    heating_season: float, tank_temperature_in_celsius: float, expected_mode: HeatingMode
) -> None:
    """Catches a controller that ignores the heating curve's season: rooms heated in summer, or not in winter.

    The controller of the electric twin prepares hot water and may serve both circuits at once; it is stepped from its
    initial mode with the season and the tank temperature, and its operating mode is read.
    """
    from hisim.components.generic_electric_heating import (  # pylint: disable=import-outside-toplevel  # only here
        ElectricHeatingController,
        ElectricHeatingControllerConfig,
    )

    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    config.with_domestic_hot_water_preparation = True
    config.parallel_space_heating_and_dhw_option = True
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP), config
    )
    outputs = AllInputsRig.step_once(
        controller,
        {
            ElectricHeatingController.HeatingSeason: heating_season,
            ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: tank_temperature_in_celsius,
        },
    )
    assert HeatingMode(outputs[ElectricHeatingController.OperatingMode]) is expected_mode


@pytest.mark.base
def test_the_controller_commits_the_mode_it_held_after_a_forced_pass() -> None:
    """A forced pass must not discard the mode the step decided, or the next step loses the charge latch.

    A forced pass republishes the outputs of the last unforced pass. Restoring the start-of-step mode into the
    controller on every pass and saving that instead would commit a different mode than the output shows, and the
    next step would ignore the running hot-water charge.
    """
    from hisim.components.generic_electric_heating import (  # pylint: disable=import-outside-toplevel  # only here
        ElectricHeatingController,
        ElectricHeatingControllerConfig,
    )

    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    config.with_domestic_hot_water_preparation = True
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP), config
    )
    stsv, fakes = AllInputsRig.build(controller)
    step_values = {
        ElectricHeatingController.HeatingSeason: 0.0,
        ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: 40.0,
    }
    controller.i_save_state()
    controller.i_restore_state()
    unforced = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(unforced[ElectricHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER
    controller.i_restore_state()
    forced = AllInputsRig.step(controller, stsv, fakes, step_values, force_convergence=True)
    assert forced[ElectricHeatingController.OperatingMode] == unforced[ElectricHeatingController.OperatingMode]
    controller.i_save_state()
    assert controller.previous_controller_mode is HeatingMode.DOMESTIC_HOT_WATER
    controller.i_restore_state()
    step_values[ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage] = 50.0
    next_step = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(next_step[ElectricHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER


@pytest.mark.base
def test_the_controller_decides_every_pass_from_the_start_of_step_mode() -> None:
    """A second pass in the same step must decide from the start-of-step mode, not latch the first pass's mode.

    The first pass sees a 40 °C tank and starts a hot-water charge. Raising the tank to 50 °C within the same step
    must end the charge decision because the start-of-step mode was OFF; deciding from the first pass's mode would
    keep charging to 60 °C.
    """
    from hisim.components.generic_electric_heating import (  # pylint: disable=import-outside-toplevel  # only here
        ElectricHeatingController,
        ElectricHeatingControllerConfig,
    )

    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    config.with_domestic_hot_water_preparation = True
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP), config
    )
    stsv, fakes = AllInputsRig.build(controller)
    step_values = {
        ElectricHeatingController.HeatingSeason: 0.0,
        ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: 40.0,
    }
    controller.i_save_state()
    controller.i_restore_state()
    first_pass = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(first_pass[ElectricHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER
    step_values[ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage] = 50.0
    second_pass = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(second_pass[ElectricHeatingController.OperatingMode]) is HeatingMode.OFF
    assert controller.previous_controller_mode is HeatingMode.OFF

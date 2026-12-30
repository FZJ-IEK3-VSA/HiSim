"""Unit tests for :mod:`hisim.components.generic_electric_heating`.

These tests pin down the data-validation behaviour of
:meth:`ElectricHeating.get_component_kpi_entries`, which previously relied on bare
``assert`` statements for runtime checks that depend on simulation data.
Bare asserts are stripped under ``python -O``, so the checks are replaced
with explicit :class:`ValueError` raises that survive optimization flags and
carry a meaningful message.

The tests construct an :class:`ElectricHeating` instance and call
``get_component_kpi_entries`` directly with a hand-built ``all_outputs`` list and a
matching :class:`pandas.DataFrame`, avoiding the cost of a full simulation. The others step the heater
or its controller on fake inputs, some over several passes and steps.
"""

from typing import List

import pandas as pd
import pytest

from hisim import hydronics, loadtypes as lt
from hisim.component import ComponentOutput
from hisim.components.generic_electric_heating import (
    ElectricHeating,
    ElectricHeatingConfig,
    ElectricHeatingController,
    ElectricHeatingControllerConfig,
    ElectricHeatingControllerState,
)
from hisim.config import ComponentID, ConfigSizingError, DisplayConfig, Size, SizingContext
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pi_thermostat import PiValveDecision, PiValveSecantMemory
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
    maximum_electric_power_w: float = 40000.0,
) -> ElectricHeating:
    """Build an :class:`ElectricHeating` with DHW preparation enabled.

    Enabling domestic-hot-water preparation ensures both the space-heating and
    DHW electric power outputs are declared, which is what ``get_component_kpi_entries``
    searches for in ``all_outputs``.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=seconds_per_timestep
    )
    config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
    config.with_domestic_hot_water_preparation = True
    config.maximum_electric_power_w = maximum_electric_power_w
    return ElectricHeating(
        my_simulation_parameters=my_simulation_parameters,
        config=config,
        my_display_config=DisplayConfig(),
    )


def _matching_outputs(component: ElectricHeating) -> List[ComponentOutput]:
    """Return the component's own outputs to use as the ``all_outputs`` argument.

    ``get_component_kpi_entries`` matches outputs by ``component_name``, ``load_type``,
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
    same convention ``get_component_kpi_entries`` uses via ``postprocessing_results.iloc[:, index]``).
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


def test_get_component_kpi_entries_computes_consumption_from_both_outputs() -> None:
    """With both electric-power outputs present, KPI consumption is summed correctly.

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

    entries = {
        entry.name: entry.value
        for entry in electric_heating.get_component_kpi_entries(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )
    }

    assert entries["Energy consumption for space heating"] == pytest.approx(2.0)
    assert entries["Energy consumption for domestic hot water"] == pytest.approx(4.0)
    assert entries["Total energy consumption"] == pytest.approx(6.0)


def test_get_component_kpi_entries_rounds_the_total_once_not_each_part() -> None:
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

    entries = {
        entry.name: entry.value
        for entry in electric_heating.get_component_kpi_entries(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )
    }

    assert entries["Energy consumption for space heating"] == pytest.approx(76.5)
    assert entries["Energy consumption for domestic hot water"] == pytest.approx(10.6)
    assert entries["Total energy consumption"] == pytest.approx(87.2)


def test_get_component_kpi_entries_raises_when_space_heating_output_missing() -> None:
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
        electric_heating.get_component_kpi_entries(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )


def test_get_component_kpi_entries_raises_when_dhw_output_missing() -> None:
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
        electric_heating.get_component_kpi_entries(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )


def test_electric_heating_display_config_default_instances_are_isolated() -> None:
    """Omitting ``my_display_config`` must not share one default across instances.

    Regression guard for the mutable-default-argument pitfall: each
    :class:`ElectricHeating` constructed without an explicit
    ``my_display_config`` must receive its own :class:`DisplayConfig`
    instance.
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
    assert first.my_display_config.pretty_name is None
    assert second.my_display_config.pretty_name is None

    # Mutating one must not propagate to the other.
    first.my_display_config.pretty_name = "Electric heater A"
    assert second.my_display_config.pretty_name is None


def test_electric_heating_controller_display_config_default_instances_are_isolated() -> None:
    """The controller default ``my_display_config`` must also be per-instance."""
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
    assert first.my_display_config.pretty_name is None
    assert second.my_display_config.pretty_name is None

    first.my_display_config.pretty_name = "Controller A"
    assert second.my_display_config.pretty_name is None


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
            ElectricHeating.SpaceHeatingPowerShare: 0.075,
            ElectricHeating.WaterInputTemperatureDhw: 52.5,
            ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 75.0,
        },
    )
    assert outputs[ElectricHeating.WaterOutputDhwTemperature] == 52.5
    assert outputs[ElectricHeating.WaterOutputDhwMassFlowRate] == 0.0
    assert outputs[ElectricHeating.ThermalOutputShPower] == pytest.approx(3000.0, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShPower] == pytest.approx(3000.0, abs=1e-9)


@pytest.mark.base
@pytest.mark.parametrize(
    (
        "seconds_per_timestep",
        "power_share",
        "expected_power_in_watt",
        "expected_energy_in_watt_hour",
    ),
    [
        (3600, 1.0, 2000.0, 2000.0),  # full share delivers maximal electric power
        (3600, 0.75, 1500.0, 1500.0),  # partial share scales linearly
        (3600, 0.0, 0.0, 0.0),  # zero share delivers nothing
        (900, 1.0, 2000.0, 500.0),  # 900 s step energy: 2 kW over 900 s is 500 Wh
        (60, 0.5, 1000.0, 1000.0 / 60.0),  # 60 s step energy: 1 kW over 60 s
    ],
)
def test_space_heating_only_steps_scale_with_power_share_up_to_maximum_electric_power(
    seconds_per_timestep: int,
    power_share: float,
    expected_power_in_watt: float,
    expected_energy_in_watt_hour: float,
) -> None:
    """Catches space-heating delivery that ignores SpaceHeatingPowerShare or scales step energy wrong."""
    heater = _make_electric_heating(seconds_per_timestep=seconds_per_timestep, maximum_electric_power_w=2000.0)
    outputs = AllInputsRig.step_once(
        heater,
        {
            ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING.value,
            ElectricHeating.SpaceHeatingPowerShare: power_share,
            ElectricHeating.WaterInputTemperatureDhw: 52.5,
            ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 75.0,
        },
    )
    assert outputs[ElectricHeating.ThermalOutputShPower] == pytest.approx(expected_power_in_watt, abs=1e-9)
    assert outputs[ElectricHeating.ThermalOutputShEnergy] == pytest.approx(expected_energy_in_watt_hour, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShPower] == pytest.approx(expected_power_in_watt, abs=1e-9)
    assert outputs[ElectricHeating.ElectricOutputShEnergy] == pytest.approx(expected_energy_in_watt_hour, abs=1e-9)


@pytest.mark.base
@pytest.mark.parametrize("invalid_share", [-0.1, 1.01, float("nan")])
def test_space_heating_refuses_invalid_power_share(invalid_share: float) -> None:
    """Refuses a power share outside [0, 1] or not a number rather than silently clamping or propagating NaN."""
    heater = _make_electric_heating()
    with pytest.raises(ValueError, match="SpaceHeatingPowerShare"):
        AllInputsRig.step_once(
            heater,
            {
                ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING.value,
                ElectricHeating.SpaceHeatingPowerShare: invalid_share,
                ElectricHeating.WaterInputTemperatureDhw: 52.5,
                ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 75.0,
            },
        )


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
@pytest.mark.parametrize(("power_share", "expected_power_in_watt"), [(1.0, 1500.0), (0.5, 1000.0)])
def test_parallel_steps_leave_the_hot_water_power_to_space_heating(
    power_share: float, expected_power_in_watt: float, seconds_per_timestep: int
) -> None:
    """Parallel mode caps space heating at the maximum minus the 500 W hot-water circuit.

    The share is one of the whole 2000 W, not of the 1500 W left: half of it is 1000 W, which fits beside the hot water.
    """
    heater = _make_electric_heating(seconds_per_timestep=seconds_per_timestep, maximum_electric_power_w=2000.0)
    expected_energy_in_watt_hour = expected_power_in_watt * seconds_per_timestep / 3600.0
    outputs = AllInputsRig.step_once(
        heater,
        {
            ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value,
            ElectricHeating.SpaceHeatingPowerShare: power_share,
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
    assert outputs[ElectricHeating.MaximumSpaceHeatingPowerShare] == pytest.approx(0.75, abs=1e-12)


@pytest.mark.base
def test_a_hot_water_charge_with_the_whole_power_leaves_nothing_for_the_rooms() -> None:
    """Catches a stopped run, or heat to the rooms the heater does not have: a 2 kW heater charges the tank with 2 kW."""
    heater = _make_electric_heating(maximum_electric_power_w=2000.0)
    heater.config.maximal_dhw_supply_temperature_in_celsius = 200.0
    outputs = AllInputsRig.step_once(
        heater,
        {
            ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value,
            ElectricHeating.SpaceHeatingPowerShare: 1.0,
            ElectricHeating.DeltaTemperatureNeededForDHW: 100.0,
            ElectricHeating.WaterInputTemperatureDhw: 50.0,
            ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 200.0,
        },
    )
    assert outputs[ElectricHeating.ElectricOutputDhwPower] == pytest.approx(2000.0, abs=1e-9)
    assert outputs[ElectricHeating.MaximumSpaceHeatingPowerShare] == 0.0
    assert outputs[ElectricHeating.ElectricOutputShPower] == 0.0


@pytest.mark.base
def test_a_controller_that_leaves_the_hot_water_out_has_the_whole_power_for_the_rooms() -> None:
    """Catches a published share that is below 1 without a hot-water charge, which would stop the integral for no reason."""
    outputs = AllInputsRig.step_once(
        _make_electric_heating(),
        {ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING.value, ElectricHeating.SpaceHeatingPowerShare: 0.5},
    )
    assert outputs[ElectricHeating.MaximumSpaceHeatingPowerShare] == 1.0


@pytest.mark.base
def test_the_controller_states_its_hot_water_set_temperature() -> None:
    """A controller that published another set temperature than it charges to would cap the heater elsewhere."""
    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP), config
    )
    outputs = AllInputsRig.step_once(
        controller,
        {
            ElectricHeatingController.HeatingSeason: 0.0,
            ElectricHeatingController.TemperatureIndoorAir: 20.0,
            ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        },
    )
    assert outputs[ElectricHeatingController.SupplyTemperatureSetForDHWInCelsius] == (
        60.0 + config.hysteresis_water_temperature_offset
    )


@pytest.mark.base
@pytest.mark.parametrize(
    (
        "heating_season",
        "tank_temperature_in_celsius",
        "room_temperature_in_celsius",
        "expected_mode",
        "expect_positive_share",
        "expected_dhw_lift_in_kelvin",
    ),
    [
        (1.0, 40.0, 19.0, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, True, 35.0),
        (0.0, 40.0, 19.0, HeatingMode.DOMESTIC_HOT_WATER, False, 35.0),  # out of season: cold tank charged, rooms not
        (1.0, 70.0, 19.0, HeatingMode.SPACE_HEATING, True, 0.0),
        (1.0, 70.0, 22.0, HeatingMode.OFF, False, 0.0),  # warm room above PI band: no heating even in heating season
        (1.0, 40.0, 22.0, HeatingMode.DOMESTIC_HOT_WATER, False, 35.0),  # warm room + cold tank: DHW only
        (0.0, 70.0, 19.0, HeatingMode.OFF, False, 0.0),
    ],
)
def test_the_controller_heats_the_rooms_only_in_the_heating_season_the_curve_publishes(
    heating_season: float,
    tank_temperature_in_celsius: float,
    room_temperature_in_celsius: float,
    expected_mode: HeatingMode,
    expect_positive_share: bool,
    expected_dhw_lift_in_kelvin: float,
) -> None:
    """Catches a controller that ignores the heating season, the room thermostat PI band, or the hot-water lift."""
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
            ElectricHeatingController.TemperatureIndoorAir: room_temperature_in_celsius,
            ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
            ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: tank_temperature_in_celsius,
            ElectricHeatingController.MaximumSpaceHeatingPowerShare: 1.0,
        },
    )
    assert HeatingMode(outputs[ElectricHeatingController.OperatingMode]) is expected_mode
    assert outputs[ElectricHeatingController.DeltaTemperatureNeededForDHW] == pytest.approx(expected_dhw_lift_in_kelvin)
    if expect_positive_share:
        assert outputs[ElectricHeatingController.SpaceHeatingPowerShare] > 0.0
    else:
        assert outputs[ElectricHeatingController.SpaceHeatingPowerShare] == 0.0


@pytest.mark.base
def test_the_controller_commits_the_mode_it_held_after_a_forced_pass() -> None:
    """A forced pass must not discard the mode the step decided, or the next step loses the charge latch.

    A forced pass republishes the outputs of the last unforced pass. Restoring the start-of-step mode into the
    controller on every pass and saving that instead would commit a different mode than the output shows, and the
    next step would ignore the running hot-water charge.
    """
    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    config.with_domestic_hot_water_preparation = True
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP), config
    )
    stsv, fakes = AllInputsRig.build(controller)
    step_values = {
        ElectricHeatingController.HeatingSeason: 0.0,
        ElectricHeatingController.TemperatureIndoorAir: 20.0,
        ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: 40.0,
    }
    controller.i_save_state()
    controller.i_restore_state()
    unforced = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(unforced[ElectricHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER
    controller.i_restore_state()
    forced = AllInputsRig.step(controller, stsv, fakes, step_values, force_convergence=True)
    assert forced[ElectricHeatingController.OperatingMode] == unforced[ElectricHeatingController.OperatingMode]
    assert forced[ElectricHeatingController.SpaceHeatingPowerShare] == unforced[ElectricHeatingController.SpaceHeatingPowerShare]
    controller.i_save_state()
    assert controller.state_at_step_start.mode is HeatingMode.DOMESTIC_HOT_WATER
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
    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    config.with_domestic_hot_water_preparation = True
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=_SECONDS_PER_TIMESTEP), config
    )
    stsv, fakes = AllInputsRig.build(controller)
    step_values = {
        ElectricHeatingController.HeatingSeason: 0.0,
        ElectricHeatingController.TemperatureIndoorAir: 20.0,
        ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: 40.0,
    }
    controller.i_save_state()
    controller.i_restore_state()
    first_pass = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(first_pass[ElectricHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER
    step_values[ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage] = 50.0
    second_pass = AllInputsRig.step(controller, stsv, fakes, step_values)
    assert HeatingMode(second_pass[ElectricHeatingController.OperatingMode]) is HeatingMode.OFF
    assert controller.state_at_step_start.mode is HeatingMode.OFF


@pytest.mark.base
def test_the_controller_tracks_effective_set_point_shifts_and_integral_bias() -> None:
    """The integral raises the share of a cold room from step to step, and a raised set point heats a room of 20.5 °C."""
    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config
    )
    stsv, fakes = AllInputsRig.build(controller)
    # Cold room at 19.5 °C vs 20.0 °C set point: PI target is 0.75, integral grows each committed step.
    inputs = {
        ElectricHeatingController.HeatingSeason: 1.0,
        ElectricHeatingController.TemperatureIndoorAir: 19.5,
        ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        ElectricHeatingController.MaximumSpaceHeatingPowerShare: 1.0,
    }
    shares: List[float] = []
    for timestep in range(4):
        controller.i_save_state()
        controller.i_restore_state()
        out = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=timestep)
        shares.append(out[ElectricHeatingController.SpaceHeatingPowerShare])
    assert shares[-1] > shares[0] > 0.0
    assert controller.state_of_last_free_pass.valve.integral_heating > 0.0

    # A fresh controller in a room of 20.5 °C: a set point of 19 °C asks for no heat, one of 22 °C does.
    room = {
        ElectricHeatingController.HeatingSeason: 1.0,
        ElectricHeatingController.TemperatureIndoorAir: 20.5,
        ElectricHeatingController.MaximumSpaceHeatingPowerShare: 1.0,
    }
    fresh = [ElectricHeatingController(controller.my_simulation_parameters, config) for _ in range(2)]
    low, raised = (
        AllInputsRig.step_once(
            one, {**room, ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: set_point_in_celsius}
        )
        for one, set_point_in_celsius in zip(fresh, (19.0, 22.0), strict=True)
    )
    assert low[ElectricHeatingController.SpaceHeatingPowerShare] == 0.0
    assert raised[ElectricHeatingController.SpaceHeatingPowerShare] > 0.0
    assert HeatingMode(raised[ElectricHeatingController.OperatingMode]) is HeatingMode.SPACE_HEATING


@pytest.mark.base
def test_the_integral_moves_once_per_step_and_starts_at_zero_after_a_day_out_of_season() -> None:
    """Catches an integral that grows with every pass, with a forced pass, or while the heating season is over.

    A room 0.5 K below its set point moves the integral by ``0.5 K / 2 K * 900 s / 3600 s = 0.0625`` per step, however
    many passes the step takes. Out of season the integral goes to 0, so no bias of the winter waits for the next one.
    """
    controller = ElectricHeatingController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController"),
    )
    stsv, fakes = AllInputsRig.build(controller)
    cold_room = {
        ElectricHeatingController.HeatingSeason: 1.0,
        ElectricHeatingController.TemperatureIndoorAir: 19.5,
        ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        ElectricHeatingController.MaximumSpaceHeatingPowerShare: 1.0,
    }
    for timestep, unforced_passes in enumerate((1, 5, 11)):
        controller.i_save_state()
        for _ in range(unforced_passes):
            controller.i_restore_state()
            AllInputsRig.step(controller, stsv, fakes, cold_room, timestep=timestep)
        controller.i_restore_state()
        AllInputsRig.step(controller, stsv, fakes, cold_room, timestep=timestep, force_convergence=True)
        assert controller.state_of_last_free_pass.valve.integral_heating == pytest.approx(0.0625 * (timestep + 1), abs=1e-12)
    controller.i_save_state()
    out_of_season = AllInputsRig.step(
        controller, stsv, fakes, {**cold_room, ElectricHeatingController.HeatingSeason: 0.0}, timestep=3
    )
    assert out_of_season[ElectricHeatingController.SpaceHeatingPowerShare] == 0.0
    assert controller.state_of_last_free_pass.valve.integral_heating == 0.0


@pytest.mark.base
@pytest.mark.parametrize(("parallel", "tank_temperature_in_celsius"), [(True, 70.0), (True, 40.0), (False, 40.0)])
def test_the_integral_waits_while_the_hot_water_takes_the_power(parallel: bool, tank_temperature_in_celsius: float) -> None:
    """Catches an integral that grows although the heater can give the rooms no more, and overheats them afterwards.

    The room is 0.5 K too cold and asks for 0.75 of the power at once. A step with all the power left raises the integral by
    ``0.5 K / 2 K * 900 s / 3600 s = 0.0625``. While the hot water leaves only 0.6 for the rooms, or the heater charges the
    tank alone, the integral stays where it was.
    """
    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    config.with_domestic_hot_water_preparation = True
    config.parallel_space_heating_and_dhw_option = parallel
    controller = ElectricHeatingController(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config)
    stsv, fakes = AllInputsRig.build(controller)
    cold_room = {
        ElectricHeatingController.HeatingSeason: 1.0,
        ElectricHeatingController.TemperatureIndoorAir: 19.5,
        ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
    }

    def integral_after(timestep: int, tank_in_celsius: float, maximum_share: float) -> float:
        """Run the four passes of a step and return the integral it ends with."""
        controller.i_save_state()
        for _ in range(4):
            controller.i_restore_state()
            inputs = {
                **cold_room,
                ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: tank_in_celsius,
                ElectricHeatingController.MaximumSpaceHeatingPowerShare: maximum_share,
            }
            AllInputsRig.step(controller, stsv, fakes, inputs, timestep=timestep)
        return controller.state_of_last_free_pass.valve.integral_heating

    assert integral_after(0, 70.0, 1.0) == pytest.approx(0.0625, abs=1e-12)
    assert integral_after(1, tank_temperature_in_celsius, 0.6) == pytest.approx(0.0625, abs=1e-12)
    assert integral_after(2, 70.0, 1.0) == pytest.approx(0.125, abs=1e-12)


@pytest.mark.base
def test_controller_clamps_published_power_share_to_maximum_and_refuses_invalid_share() -> None:
    """Published SpaceHeatingPowerShare never exceeds MaximumSpaceHeatingPowerShare, and invalid bounds raise."""
    config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    config.with_domestic_hot_water_preparation = True
    config.parallel_space_heating_and_dhw_option = True
    controller = ElectricHeatingController(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config)
    stsv, fakes = AllInputsRig.build(controller)
    inputs = {
        ElectricHeatingController.HeatingSeason: 1.0,
        ElectricHeatingController.TemperatureIndoorAir: 19.0,
        ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: 40.0,
        ElectricHeatingController.MaximumSpaceHeatingPowerShare: 0.6,
    }
    for _ in range(10):
        outputs = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=0)
    assert HeatingMode(outputs[ElectricHeatingController.OperatingMode]) is (
        HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL
    )
    assert outputs[ElectricHeatingController.SpaceHeatingPowerShare] == pytest.approx(0.6)

    zero_cap_outputs = AllInputsRig.step(
        controller,
        stsv,
        fakes,
        {**inputs, ElectricHeatingController.MaximumSpaceHeatingPowerShare: 0.0},
        timestep=0,
    )
    assert HeatingMode(zero_cap_outputs[ElectricHeatingController.OperatingMode]) is HeatingMode.DOMESTIC_HOT_WATER
    assert zero_cap_outputs[ElectricHeatingController.SpaceHeatingPowerShare] == 0.0

    for bad_max_share in (-0.1, 1.5, float("nan")):
        with pytest.raises(ValueError, match="MaximumSpaceHeatingPowerShare"):
            AllInputsRig.step(
                controller,
                stsv,
                fakes,
                {**inputs, ElectricHeatingController.MaximumSpaceHeatingPowerShare: bad_max_share},
                timestep=0,
            )


@pytest.mark.base
def test_heater_and_controller_coupled_parallel_dhw_seam_shares_cap_and_halts_integral() -> None:
    """Closed-loop test of Heater.MaximumSpaceHeatingPowerShare -> Controller.MaximumSpaceHeatingPowerShare."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    controller_config = ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController")
    controller_config.with_domestic_hot_water_preparation = True
    controller_config.parallel_space_heating_and_dhw_option = True
    controller = ElectricHeatingController(params, controller_config)

    heater_config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
    heater_config.with_domestic_hot_water_preparation = True
    heater_config.maximum_electric_power_w = 2000.0
    heater = ElectricHeating(params, heater_config)

    ctrl_stsv, ctrl_fakes = AllInputsRig.build(controller)
    heat_stsv, heat_fakes = AllInputsRig.build(heater)

    max_share = 1.0
    for timestep, tank_c in ((0, 70.0), (1, 40.0)):
        controller.i_save_state()
        for _ in range(10):
            controller.i_restore_state()
            ctrl_out = AllInputsRig.step(
                controller,
                ctrl_stsv,
                ctrl_fakes,
                {
                    ElectricHeatingController.HeatingSeason: 1.0,
                    ElectricHeatingController.TemperatureIndoorAir: 19.5,
                    ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
                    ElectricHeatingController.WaterTemperatureInputFromWarmWaterStorage: tank_c,
                    ElectricHeatingController.MaximumSpaceHeatingPowerShare: max_share,
                },
                timestep=timestep,
            )
            heat_out = AllInputsRig.step(
                heater,
                heat_stsv,
                heat_fakes,
                {
                    ElectricHeating.HeatingMode: ctrl_out[ElectricHeatingController.OperatingMode],
                    ElectricHeating.SpaceHeatingPowerShare: ctrl_out[ElectricHeatingController.SpaceHeatingPowerShare],
                    ElectricHeating.DeltaTemperatureNeededForDHW: ctrl_out[ElectricHeatingController.DeltaTemperatureNeededForDHW],
                    ElectricHeating.SupplyTemperatureSetForDHWInCelsius: ctrl_out[
                        ElectricHeatingController.SupplyTemperatureSetForDHWInCelsius
                    ],
                    ElectricHeating.WaterInputTemperatureDhw: tank_c,
                },
                timestep=timestep,
            )
            max_share = heat_out[ElectricHeating.MaximumSpaceHeatingPowerShare]
        if timestep == 0:
            # No DHW charge: full share available, room asks 0.75, integral advances by 0.0625.
            assert max_share == pytest.approx(1.0)
            assert ctrl_out[ElectricHeatingController.SpaceHeatingPowerShare] == pytest.approx(0.75, abs=1e-3)
            assert heat_out[ElectricHeating.ElectricOutputShPower] == pytest.approx(1500.0, abs=2.0)
            assert controller.state_of_last_free_pass.valve.integral_heating == pytest.approx(0.0625, abs=1e-12)
        else:
            # Tank at 40 C -> 35 K lift -> 700 W DHW -> 0.65 share left (< 0.8125 requested).
            # Controller clamps published share to 0.65, heater delivers 1300 W, and integral stays at 0.0625.
            assert max_share == pytest.approx(0.65, abs=1e-9)
            assert ctrl_out[ElectricHeatingController.SpaceHeatingPowerShare] == pytest.approx(0.65, abs=1e-9)
            assert heat_out[ElectricHeating.ElectricOutputDhwPower] == pytest.approx(700.0, abs=1e-6)
            assert heat_out[ElectricHeating.ElectricOutputShPower] == pytest.approx(1300.0, abs=1e-6)
            assert controller.state_of_last_free_pass.valve.integral_heating == pytest.approx(0.0625, abs=1e-12)


@pytest.mark.base
def test_heater_refuses_non_finite_hot_water_power_lift_and_invalid_maximum_share() -> None:
    """Refuses NaN/negative/infinite hot-water power, NaN lift, and out-of-range maximum_power_share."""
    heater = _make_electric_heating(maximum_electric_power_w=2000.0)
    for bad_power in (-1.0, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="hot_water_power_in_watt"):
            heater.maximum_space_heating_power_share(bad_power)

    stsv, _ = AllInputsRig.build(heater)
    for bad_share in (-0.5, 1.2, float("nan")):
        with pytest.raises(ValueError, match="MaximumSpaceHeatingPowerShare"):
            heater.space_heating_delivery(stsv, HeatingMode.SPACE_HEATING, bad_share)

    with pytest.raises(ValueError, match="Delta temperature"):
        AllInputsRig.step_once(
            heater,
            {
                ElectricHeating.HeatingMode: HeatingMode.DOMESTIC_HOT_WATER.value,
                ElectricHeating.DeltaTemperatureNeededForDHW: float("nan"),
                ElectricHeating.WaterInputTemperatureDhw: 50.0,
                ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 75.0,
            },
        )


@pytest.mark.base
def test_electric_heating_controller_state_and_sizing_facts_enforce_invariants() -> None:
    """Refuses inconsistent controller states and vacuous power in ElectricHeatingConfig.sizing_facts."""
    with pytest.raises(ValueError, match="space-heating mode"):
        ElectricHeatingControllerState(mode=HeatingMode.SPACE_HEATING)
    with pytest.raises(ValueError, match="outside charging modes"):
        ElectricHeatingControllerState(mode=HeatingMode.OFF, delta_temperature_for_dhw_in_kelvin=10.0)
    with pytest.raises(ValueError, match="outside space-heating modes"):
        ElectricHeatingControllerState(
            mode=HeatingMode.OFF,
            space_heating_power_share=0.5,
            valve=PiValveDecision(state=1, opening=0.5, integral_heating=0.0, integral_cooling=0.0, secant=PiValveSecantMemory()),
        )

    vacuous_config = ElectricHeatingConfig(component_id=ComponentID(name="ElectricHeating"), maximum_electric_power_w=None)  # type: ignore[arg-type]
    with pytest.raises(ConfigSizingError, match="maximum_electric_power_w"):
        ElectricHeatingConfig.sizing_facts(vacuous_config, SizingContext())

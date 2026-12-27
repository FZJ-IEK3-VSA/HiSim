"""Unit tests for :mod:`hisim.components.generic_electric_heating`.

These tests pin down the data-validation behaviour of
:meth:`ElectricHeating.get_component_kpi_entries`, which previously relied on bare
``assert`` statements for runtime checks that depend on simulation data.
Bare asserts are stripped under ``python -O``, so the checks are replaced
with explicit :class:`ValueError` raises that survive optimization flags and
carry a meaningful message.

The tests construct an :class:`ElectricHeating` instance and call
``get_component_kpi_entries`` directly with a hand-built ``all_outputs`` list and a
matching :class:`pandas.DataFrame`, avoiding the cost of a full simulation.
"""

import datetime
from pathlib import Path
from typing import List, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim import hydronics, loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.component import ComponentOutput
from hisim.components import building, electricity_meter, lpg_household, weather
from hisim.components.generic_electric_heating import ElectricHeating, ElectricHeatingConfig, ElectricHeatingController, ElectricHeatingControllerConfig
from hisim.config import ComponentID, DisplayConfig, Size, SizingContext
from hisim.contracts.setup_kind import SetupKind
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import SimulationHooks, Simulator
from hisim.subcomponents.pumps import ControllerLiftPump
from tests.heating_season_rig import heating_season_into, room_thermostat_into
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
    DHW electric power outputs are declared, which is what ``get_component_kpi_entries``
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
    heater = _make_electric_heating(seconds_per_timestep=seconds_per_timestep)
    heater.config.maximum_electric_power_w = 2000.0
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
@pytest.mark.parametrize("invalid_share", [-0.1, 1.01, float("nan"), float("inf")])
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
def test_parallel_steps_leave_the_hot_water_power_to_space_heating(
    seconds_per_timestep: int,
) -> None:
    """Parallel mode caps space heating at the maximum minus the 500 W hot-water circuit."""
    heater = _make_electric_heating(seconds_per_timestep=seconds_per_timestep)
    heater.config.maximum_electric_power_w = 2000.0
    expected_power_in_watt = 1500.0
    expected_energy_in_watt_hour = expected_power_in_watt * seconds_per_timestep / 3600.0
    outputs = AllInputsRig.step_once(
        heater,
        {
            ElectricHeating.HeatingMode: HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value,
            ElectricHeating.SpaceHeatingPowerShare: 1.0,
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
                ElectricHeating.SpaceHeatingPowerShare: 1.0,
                ElectricHeating.DeltaTemperatureNeededForDHW: 100.0,
                ElectricHeating.WaterInputTemperatureDhw: 50.0,
                ElectricHeating.SupplyTemperatureSetForDHWInCelsius: 200.0,
            },
        )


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
    ("heating_season", "tank_temperature_in_celsius", "room_temperature_in_celsius", "expected_mode", "expect_positive_share"),
    [
        (1.0, 40.0, 19.0, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL, True),
        (0.0, 40.0, 19.0, HeatingMode.DOMESTIC_HOT_WATER, False),  # out of season: cold tank charged, rooms not
        (1.0, 70.0, 19.0, HeatingMode.SPACE_HEATING, True),
        (1.0, 70.0, 22.0, HeatingMode.OFF, False),  # warm room above PI band: no heating even in heating season
        (1.0, 40.0, 22.0, HeatingMode.DOMESTIC_HOT_WATER, False),  # warm room + cold tank: DHW only
        (0.0, 70.0, 19.0, HeatingMode.OFF, False),
    ],
)
def test_the_controller_heats_the_rooms_only_in_the_heating_season_the_curve_publishes(
    heating_season: float,
    tank_temperature_in_celsius: float,
    room_temperature_in_celsius: float,
    expected_mode: HeatingMode,
    expect_positive_share: bool,
) -> None:
    """Catches a controller that ignores the heating season or the room thermostat PI band."""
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
        },
    )
    assert HeatingMode(outputs[ElectricHeatingController.OperatingMode]) is expected_mode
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
    """Effective set-point raises (EMS surplus) and integral bias drive SpaceHeatingPowerShare smoothly."""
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
    }
    shares: List[float] = []
    for timestep in range(4):
        controller.i_save_state()
        controller.i_restore_state()
        out = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=timestep)
        shares.append(out[ElectricHeatingController.SpaceHeatingPowerShare])
    assert shares[-1] > shares[0] > 0.0
    assert controller.state_of_last_free_pass.integral_heating > 0.0

    # Raising effective set point to 22.0 °C while room is 20.5 °C activates heating even above 20 °C.
    controller.i_save_state()
    controller.i_restore_state()
    raised = AllInputsRig.step(
        controller,
        stsv,
        fakes,
        {
            ElectricHeatingController.HeatingSeason: 1.0,
            ElectricHeatingController.TemperatureIndoorAir: 20.5,
            ElectricHeatingController.EffectiveSetHeatingTemperatureInCelsius: 22.0,
        },
        timestep=4,
    )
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
    }
    for timestep, unforced_passes in enumerate((1, 5, 11)):
        controller.i_save_state()
        for _ in range(unforced_passes):
            controller.i_restore_state()
            AllInputsRig.step(controller, stsv, fakes, cold_room, timestep=timestep)
        controller.i_restore_state()
        AllInputsRig.step(controller, stsv, fakes, cold_room, timestep=timestep, force_convergence=True)
        assert controller.state_of_last_free_pass.integral_heating == pytest.approx(0.0625 * (timestep + 1), abs=1e-12)
    controller.i_save_state()
    out_of_season = AllInputsRig.step(
        controller, stsv, fakes, {**cold_room, ElectricHeatingController.HeatingSeason: 0.0}, timestep=3
    )
    assert out_of_season[ElectricHeatingController.SpaceHeatingPowerShare] == 0.0
    assert controller.state_of_last_free_pass.integral_heating == 0.0


@pytest.mark.base
def test_electric_heating_has_no_building_theoretical_demand_inputs() -> None:
    """Guard against re-introducing Building theoretical demand inputs on ElectricHeating."""
    heater = _make_electric_heating()
    input_names = {channel.field_name for channel in heater.inputs}
    assert "TheoreticalHeatingDemand" not in input_names
    assert "TheoreticalHeatingEnergyDemand" not in input_names
    assert ElectricHeating.SpaceHeatingPowerShare in input_names
    assert "Building" not in heater.default_connections


def _run_direct_electric_winter_day(tmp_path: Path, seconds_per_timestep: int) -> Tuple[float, float, float]:
    """Run ElectricHeating + ElectricHeatingController with Building for one winter day."""
    result_dir = tmp_path / f"electric_{seconds_per_timestep}"
    params = SimulationParameters(
        start_date=datetime.datetime(2021, 1, 1),
        end_date=datetime.datetime(2021, 1, 2),
        seconds_per_timestep=seconds_per_timestep,
    )
    params.result_directory = str(result_dir)
    my_sim = Simulator(
        module_directory=str(tmp_path),
        my_simulation_parameters=params,
        module_filename=f"direct_electric_{seconds_per_timestep}",
        hooks=SimulationHooks.unchecked(),
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(params)

    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=params)
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building").resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=my_weather_config.heating_reference_temperature_in_celsius
        )
    )
    my_building = building.Building(config=my_building_config, my_simulation_parameters=params)
    my_occupancy = lpg_household.LpgHousehold(
        config=lpg_household.LpgHouseholdConfig.preset_couple_both_at_work("Household"),
        my_simulation_parameters=params,
    )
    my_room_thermostat = room_thermostat_into(my_building)
    my_curve = heating_season_into(my_building, my_weather, my_room_thermostat)
    my_controller = ElectricHeatingController(
        my_simulation_parameters=params,
        config=ElectricHeatingControllerConfig.preset_standard("ElectricHeatingController"),
    )
    heater_config = ElectricHeatingConfig.preset_resistive("ElectricHeating").resolve(
        SizingContext(heating_load_in_watt=my_building.model_parameters.max_thermal_building_demand_in_watt)
    )
    my_heater = ElectricHeating(my_simulation_parameters=params, config=heater_config)
    my_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=params,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )

    my_building.connect_only_predefined_connections(my_weather, my_occupancy, my_heater)
    my_controller.connect_only_predefined_connections(my_building, my_room_thermostat, my_curve)
    my_heater.connect_only_predefined_connections(my_controller)
    for component in (my_weather, my_occupancy, my_building, my_room_thermostat, my_curve, my_controller, my_heater):
        my_sim.add_component(component)
    my_sim.add_component(my_meter, connect_automatically=True)

    with CalculationScope.open(label=f"electric_{seconds_per_timestep}", run_directory=str(result_dir)):
        my_sim.run_all_timesteps()

    df = my_sim.results_data_frame
    dt_h = seconds_per_timestep / 3600.0
    sh_kwh = float(df["ElectricHeating - ElectricOutputShPower [Electricity - W]"].sum() * dt_h / 1000.0)
    t_air = df["Building - TemperatureIndoorAir [Temperature - °C]"].to_numpy(dtype=float)
    return sh_kwh, float(np.mean(t_air)), float(np.min(t_air))


@pytest.mark.base
def test_direct_electric_heating_holds_room_temperature_and_agrees_between_60s_and_900s(tmp_path: Path) -> None:
    """Closed-loop PI room-thermostat control holds 20 °C and agrees within 1% between 60 s and 900 s."""
    sh_900, mean_900, min_900 = _run_direct_electric_winter_day(tmp_path, 900)
    sh_60, mean_60, min_60 = _run_direct_electric_winter_day(tmp_path, 60)

    assert sh_900 > 50.0
    assert abs(sh_900 - sh_60) / sh_60 < 0.01
    assert abs(mean_900 - 20.0) < 0.1
    assert abs(mean_60 - 20.0) < 0.1
    assert min_900 >= 19.5
    assert min_60 >= 19.5

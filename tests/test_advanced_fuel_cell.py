"""Test for advanced fuel cell."""

import dataclasses
import itertools
import json
from typing import Dict, NamedTuple

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt, log
from hisim.components import advanced_fuel_cell
from hisim.config import ComponentID
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


class _ChpTestSetup(NamedTuple):
    """A wired-up CHP system under test plus its fake input channels."""

    chp: advanced_fuel_cell.CHP
    stsv: cp.SingleTimeStepValues
    control_signal: cp.ComponentOutput
    massflow_input_temperature: cp.ComponentOutput
    electricity_target: cp.ComponentOutput


def build_chp_system(
    operating_mode: str,
    gas_type: str = "Hydrogen",
    seconds_per_timestep: int = 60,
) -> _ChpTestSetup:
    """Build and wire a CHP system with fake control, mass-flow, and target inputs.

    Constructs an ``advanced_fuel_cell.CHP`` from the hydrogen preset with the
    requested ``operating_mode`` and ``gas_type``, connects three fake
    ``ComponentOutput`` sources to its input channels, allocates a
    ``SingleTimeStepValues`` buffer, and assigns global indices. The returned
    fake outputs' ``global_index`` attributes can be used to inject input
    values before calling ``chp.i_simulate``.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(2017, seconds_per_timestep)

    my_chp_system_config = advanced_fuel_cell.CHPConfig.preset_hydrogen("CHP")
    my_chp_system_config.operating_mode = operating_mode
    my_chp_system_config.gas_type = gas_type

    my_chp_system = advanced_fuel_cell.CHP(
        config=my_chp_system_config, my_simulation_parameters=my_simulation_parameters
    )

    # Set Fake Outputs for CHP System
    control_signal = cp.ComponentOutput(
        "FakeControlSignal",
        "ControlSignal",
        lt.LoadTypes.ANY,
        lt.Units.PERCENT,
        component_id=ComponentID("FakeControlSignal"),
    )
    massflow_input_temperature = cp.ComponentOutput(
        "FakeMassflowInputTemperature",
        "MassflowInputTemperature",
        lt.LoadTypes.WATER,
        lt.Units.CELSIUS,
        component_id=ComponentID("FakeMassflowInputTemperature"),
    )
    electricity_from_chp_target = cp.ComponentOutput(
        "FakeElectricityFromCHPTarget",
        "ElectricityFromCHPTarget",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID("FakeElectricityFromCHPTarget"),
    )

    my_chp_system.control_signal_channel.source_output = control_signal
    my_chp_system.mass_inp_temp_channel.source_output = massflow_input_temperature
    my_chp_system.electricity_target_channel.source_output = electricity_from_chp_target

    components = [
        control_signal,
        massflow_input_temperature,
        electricity_from_chp_target,
        my_chp_system,
    ]
    number_of_outputs = fft.get_number_of_outputs(components)
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    # Add Global Index for fake Inputs
    fft.add_global_index_of_components(components)

    return _ChpTestSetup(
        chp=my_chp_system,
        stsv=stsv,
        control_signal=control_signal,
        massflow_input_temperature=massflow_input_temperature,
        electricity_target=electricity_from_chp_target,
    )


@pytest.mark.base
def test_chp_system() -> None:
    """Test the advanced fuel cell CHP system simulation outputs.

    Configures an advanced fuel cell CHP system with methane fuel, electricity-led
    operating mode, and specific operational constraints (min operation time 3600 s,
    min idle time 900 s, max electrical power 3 kW). Provides fake control, mass-flow
    input temperature, and electricity-target signals, then simulates a single
    timestep and asserts that mass flow, output temperature, gas demand, electrical
    power, thermal power, and cycle count match expected values. The 300 W asked for
    lie below the lowest power, so the machine delivers 500 W and 1,250 W from 2,500 W
    of gas, and warms the water by the configured 10 K.
    """
    setup = build_chp_system(operating_mode="electricity", gas_type="Methan")

    setup.stsv.values[setup.control_signal.global_index] = 0
    setup.stsv.values[setup.massflow_input_temperature.global_index] = 50
    setup.stsv.values[setup.electricity_target.global_index] = 300

    timestep = 100

    # Simulate
    setup.chp.i_simulate(timestep, setup.stsv, False)
    log.information(str(setup.stsv.values))

    # Check if the delivered electricity demand got produced by chp
    #
    gas_in_kilogram_per_second = 2500.0 / setup.chp.fuel_lower_heating_value_in_joule_per_kg
    assert setup.stsv.values[setup.chp.mass_out_channel.global_index] == pytest.approx(1250.0 / (4182 * 10))
    assert setup.stsv.values[setup.chp.mass_out_temp_channel.global_index] == 60.0
    assert setup.stsv.values[setup.chp.gas_demand_target_channel.global_index] == pytest.approx(gas_in_kilogram_per_second)
    assert setup.stsv.values[setup.chp.el_power_channel.global_index] == 500.0
    assert setup.stsv.values[setup.chp.number_of_cycles_channel.global_index] == 1
    assert setup.stsv.values[setup.chp.th_power_channel.global_index] == pytest.approx(1250.0)
    assert setup.stsv.values[setup.chp.gas_demand_real_used_channel.global_index] == pytest.approx(gas_in_kilogram_per_second)


@pytest.mark.base
def test_chp_raises_value_error_for_out_of_range_control_signal() -> None:
    """A control signal outside [0, 1] in heat-led mode raises ValueError.

    In ``heat`` operating mode the control signal is taken verbatim from the
    connected input channel (no clamping), so an out-of-range value must be
    rejected with a specific, catchable exception rather than the bare
    ``Exception`` base class.
    """
    setup = build_chp_system(operating_mode="heat")

    setup.stsv.values[setup.control_signal.global_index] = 1.5  # out of range (> 1)
    setup.stsv.values[setup.massflow_input_temperature.global_index] = 50
    setup.stsv.values[setup.electricity_target.global_index] = 300

    with pytest.raises(ValueError, match="control signal between 0 and 1"):
        setup.chp.i_simulate(100, setup.stsv, False)


@pytest.mark.base
@pytest.mark.parametrize(
    ("target", "expected"),
    [
        # Below the shutdown threshold -> control signal 0.
        (0.0, 0),
        (29.0, 0),
        # From there the share of the highest electrical power, 3,000 W, also below the lowest power.
        (30.0, 0.01),
        (300.0, 0.1),
        (1500.0, 0.5),
        # At and above the highest electrical power -> full output 1.
        (3000.0, 1),
        (5000.0, 1),
    ],
)
def test_calculate_control_signal_branches(target: float, expected: float) -> None:
    """Catches a signal that is not the requested share of the highest power, and a wrong stop or full-load limit."""
    setup = build_chp_system(operating_mode="electricity")
    setup.stsv.values[setup.electricity_target.global_index] = target
    assert setup.chp.calculate_control_signal(setup.stsv) == pytest.approx(expected)


@pytest.mark.base
@pytest.mark.parametrize("target", [500.0, 800.0, 1750.0, 3000.0])
def test_chp_tracks_an_electrical_offer_across_the_modulating_band(target: float) -> None:
    """Catches a delivered power multiplied by an efficiency, and a lowest power that overrides the request.

    In the default ``both`` mode with an idle control input, a cold CHP offered a
    target across [500, 3000] W must produce that target rather than zero or
    full power.
    """
    setup = build_chp_system(operating_mode="both")
    setup.stsv.values[setup.control_signal.global_index] = 0.0
    setup.stsv.values[setup.massflow_input_temperature.global_index] = 50.0
    setup.stsv.values[setup.electricity_target.global_index] = target

    setup.chp.i_simulate(100, setup.stsv, False)

    produced_in_watt = setup.stsv.values[setup.chp.el_power_channel.global_index]
    assert produced_in_watt == pytest.approx(target, abs=1e-6)


@pytest.mark.base
@pytest.mark.parametrize("target", [500.0, 700.0, 1750.0, 3000.0])
def test_a_running_chp_follows_a_changed_request(target: float) -> None:
    """Catches a lowest-power limit that differs between the step the machine starts in and the steps it runs in."""
    setup = build_chp_system(operating_mode="both")
    setup.stsv.values[setup.control_signal.global_index] = 0.0
    setup.stsv.values[setup.massflow_input_temperature.global_index] = 50.0
    setup.stsv.values[setup.electricity_target.global_index] = 900.0
    setup.chp.i_simulate(100, setup.stsv, False)
    setup.chp.i_save_state()

    setup.stsv.values[setup.electricity_target.global_index] = target
    setup.chp.i_simulate(101, setup.stsv, False)

    assert setup.stsv.values[setup.chp.el_power_channel.global_index] == pytest.approx(target, abs=1e-6)
    assert setup.stsv.values[setup.chp.number_of_cycles_channel.global_index] == 1


@pytest.mark.base
@pytest.mark.parametrize(
    ("target", "electricity_in_watt", "heat_in_watt", "fuel_in_watt", "water_in_kg_per_second"),
    [
        (100.0, 500.0, 1250.0, 2500.0, 0.02989),
        (500.0, 500.0, 1250.0, 2500.0, 0.02989),
        # Half way up the band: (1,750 + 2,625) W / (0.3 + 0.525).
        (1750.0, 1750.0, 2625.0, 5303.03, 0.06277),
        # (3,000 + 4,000) W / (0.4 + 0.55).
        (3000.0, 3000.0, 4000.0, 7368.42, 0.09565),
    ],
)
@pytest.mark.parametrize("gas_type", ["Hydrogen", "Methan"])
def test_the_chp_burns_one_fuel_flow_for_its_electricity_and_its_heat(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    gas_type: str,
    target: float,
    electricity_in_watt: float,
    heat_in_watt: float,
    fuel_in_watt: float,
    water_in_kg_per_second: float,
) -> None:
    """Catches a fuel counted twice, a delivered power multiplied by an efficiency, and water heated by more than 10 K."""
    setup = build_chp_system(operating_mode="electricity", gas_type=gas_type)
    setup.stsv.values[setup.massflow_input_temperature.global_index] = 50.0
    setup.stsv.values[setup.electricity_target.global_index] = target

    setup.chp.i_simulate(100, setup.stsv, False)

    chp, values = setup.chp, setup.stsv.values
    burnt_in_watt = values[chp.gas_demand_real_used_channel.global_index] * chp.fuel_lower_heating_value_in_joule_per_kg
    assert values[chp.el_power_channel.global_index] == pytest.approx(electricity_in_watt)
    assert values[chp.th_power_channel.global_index] == pytest.approx(heat_in_watt)
    assert burnt_in_watt == pytest.approx(fuel_in_watt, abs=0.01)
    assert values[chp.conversion_loss_channel.global_index] == pytest.approx(fuel_in_watt - electricity_in_watt - heat_in_watt, abs=0.01)
    assert values[chp.mass_out_channel.global_index] == pytest.approx(water_in_kg_per_second, abs=1e-5)
    assert values[chp.mass_out_temp_channel.global_index] == pytest.approx(60.0)


@pytest.mark.base
def test_more_electricity_never_needs_less_fuel_and_the_fuel_covers_both_products() -> None:
    """Catches a jump in the band: a fuel, heat or electricity that falls or stands still while the request rises."""
    chp = build_chp_system(operating_mode="electricity").chp
    points = [chp.operating_point_in_watt(500.0 / 3000.0 + step * 2500.0 / 3000.0 / 200) for step in range(201)]
    for electricity_in_watt, heat_in_watt, fuel_in_watt in points:
        assert 0.7 - 1e-12 <= (electricity_in_watt + heat_in_watt) / fuel_in_watt <= 0.95 + 1e-12
    for lower, higher in itertools.pairwise(points):
        assert all(0.0 < more - less < 50.0 for less, more in zip(lower, higher, strict=True)), (lower, higher)


@pytest.mark.base
def test_a_chp_without_a_power_band_always_runs_at_full_load() -> None:
    """Catches a division by zero for a machine whose lowest and highest powers are equal."""
    config = dataclasses.replace(
        advanced_fuel_cell.CHPConfig.preset_hydrogen("CHP"), p_el_min=3000, p_th_min=4000, eff_el_min=0.4, eff_th_min=0.55
    )
    chp = advanced_fuel_cell.CHP(SimulationParameters.one_day_only(2017, 60), config)
    assert chp.operating_point_in_watt(0.1) == pytest.approx((3000.0, 4000.0, 7000.0 / 0.95))


@pytest.mark.base
def test_the_fuel_is_the_sum_of_both_products_over_the_sum_of_both_efficiencies() -> None:
    """Catches the fuel for the electricity added to the fuel for the heat: 500 W and 1,250 W need 2,500 W, not 5,000 W."""
    assert advanced_fuel_cell.CHPConfig.fuel_power_in_watt(500.0, 1250.0, 0.2, 0.5) == pytest.approx(2500.0)
    assert advanced_fuel_cell.CHPConfig.checked_fuel_power_in_watt("highest", 3000.0, 4000.0, 0.4, 0.55) == pytest.approx(7368.42, abs=0.01)
    with pytest.raises(ValueError, match="at its highest power 3000.0 W of electricity at 0.4 need 7500 W .* need 1818 W"):
        advanced_fuel_cell.CHPConfig.checked_fuel_power_in_watt("highest", 3000.0, 1000.0, 0.4, 0.55)


@pytest.mark.base
@pytest.mark.parametrize(
    ("wrong", "message"),
    [
        ({"p_el_min": 0.0}, "lowest electrical power must lie above 0 W"),
        ({"p_el_min": 3500.0}, "lowest electrical power .* not above its highest"),
        ({"p_th_min": 4500.0}, "lowest thermal power .* not above its highest"),
        ({"eff_el_min": 0.0}, "efficiencies at its lowest power must lie above 0"),
        ({"eff_el_max": 0.5}, "efficiencies at its highest power .* not exceed 1 together"),
        # One rating raised alone: the electricity then needs far more fuel than the heat.
        ({"p_el_max": 10_000.0}, "at its highest power .* need 25000 W of fuel"),
        # 1,600 W at 0.2 and 4,000 W at 0.5 fit together, but need 8,000 W of fuel.
        ({"p_el_min": 1600.0, "p_th_min": 4000.0}, "more fuel at its lowest power"),
    ],
)
def test_a_configuration_that_contradicts_itself_is_refused(wrong: Dict[str, float], message: str) -> None:
    """Catches a machine that burns less than it delivers, or more at part load than at full load, reaching a run."""
    with pytest.raises(ValueError, match=message):
        dataclasses.replace(advanced_fuel_cell.CHPConfig.preset_hydrogen("CHP"), **wrong)  # type: ignore[arg-type]


@pytest.mark.base
@pytest.mark.parametrize(
    ("minimum_time_in_seconds", "timestep", "seconds_per_timestep", "expected"),
    [
        (3600.0, 69, 60, False),
        (3600.0, 70, 60, True),
        (3600.0, 13, 900, False),
        (3600.0, 14, 900, True),
        (1000.0, 11, 900, False),
        (1000.0, 12, 900, True),
        (0.0, 10, 900, True),
    ],
)
def test_a_minimum_time_passes_after_its_seconds(
    minimum_time_in_seconds: float, timestep: int, seconds_per_timestep: int, expected: bool
) -> None:
    """Catches a minimum time counted in steps, or one that ends a step early; the state started in step 10."""
    passed = advanced_fuel_cell.CHP.has_lasted(
        minimum_time_in_seconds, start_timestep=10, timestep=timestep, seconds_per_timestep=seconds_per_timestep
    )
    assert passed is expected


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_the_minimum_times_do_not_depend_on_the_step_length(seconds_per_timestep: int) -> None:
    """Catches a machine that runs for 15 h at 900 s steps because its minimum times are counted in steps.

    The fuel cell is asked to run until its first start, which comes after a quarter of an hour, and then to stop: it
    runs for one hour. Asked again from then on, it first stays off for a quarter of an hour.
    """
    setup = build_chp_system(operating_mode="heat", seconds_per_timestep=seconds_per_timestep)
    setup.stsv.values[setup.massflow_input_temperature.global_index] = 50.0
    seconds_on = []
    for timestep in range(3 * 3600 // seconds_per_timestep):
        seconds = timestep * seconds_per_timestep
        setup.stsv.values[setup.control_signal.global_index] = 1.0 if seconds <= 900 or seconds > 4500 else 0.0
        setup.chp.i_simulate(timestep, setup.stsv, False)
        if setup.stsv.values[setup.chp.th_power_channel.global_index] > 0.0:
            seconds_on.append(seconds)
    first_run = [seconds for seconds in seconds_on if seconds < 5000]
    second_run = [seconds for seconds in seconds_on if seconds >= 5000]
    assert (first_run[0], first_run[-1] + seconds_per_timestep) == (900, 4500)
    assert second_run[0] == 5400


@pytest.mark.base
def test_chp_state_defaults() -> None:
    """Class CHPState initialises to zero-valued int fields when given no arguments.

    The original untyped signature used ``None`` defaults for
    ``start_timestep`` and ``cycle_number``.  These were changed to ``int``
    defaults (0) because the fields participate in arithmetic and are
    assigned to int counters without null checks, so ``None`` would raise
    TypeError at runtime.  All production callers pass explicit values, but
    CHPState is a module-level class that downstream code may instantiate
    with no arguments, so the zero defaults must be verified.
    """
    state = advanced_fuel_cell.CHPState()
    assert state.start_timestep == 0
    assert state.electricity_output == 0.0
    assert state.cycle_number == 0
    assert state.activation == 0

    # Positive electricity output activates the CHP.
    active = advanced_fuel_cell.CHPState(start_timestep=5, electricity_output=400.0, cycle_number=2)
    assert active.start_timestep == 5
    assert active.electricity_output == 400.0
    assert active.cycle_number == 2
    assert active.activation == 1

    # Negative electricity output is rejected.
    with pytest.raises(ValueError, match="Impossible CHPState"):
        advanced_fuel_cell.CHPState(electricity_output=-1.0)


@pytest.mark.base
def test_chp_kpi_entries_integrate_the_period() -> None:
    """The four CHP KPIs integrate power to energy, mass flow to mass, and read the final cycle count.

    Two timesteps of 60 s at 3000 W electrical and 4000 W thermal are 0.1 kWh electrical and
    (4000+4000)*60/3600/1000 kWh thermal; a fuel draw of 0.001 kg/s over both steps is 0.12 kg; a
    cycle counter ending at 2 reports 2 cycles. The values are computed here by hand, so a broken
    integration cannot agree with itself.

    A foreign component's 'ElectricityOutput' column in watt is prepended the way the real caller
    hands the whole run's outputs over, because the component_name filter is what keeps the CHP
    from summing another device's power — a mutation dropping that filter must fail here, not in
    a live setup.
    """
    setup = build_chp_system(operating_mode="electricity", gas_type="Methan")
    chp = setup.chp
    foreign = cp.ComponentOutput(
        "PVSystem",
        "ElectricityOutput",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        component_id=ComponentID(name="PVSystem"),
    )
    outputs = [
        foreign,
        chp.el_power_channel,
        chp.th_power_channel,
        chp.gas_demand_real_used_channel,
        chp.number_of_cycles_channel,
    ]
    frame = pd.DataFrame(
        {
            0: [5000.0, 5000.0],
            1: [3000.0, 3000.0],
            2: [4000.0, 4000.0],
            3: [0.001, 0.001],
            4: [1.0, 2.0],
        }
    )

    entries = {entry.name: entry for entry in chp.component_kpi_entries(outputs, frame)}

    assert entries["Electrical energy produced"].value == pytest.approx(round(3000.0 * 2 * 60 / 3600 / 1000, 3))
    assert entries["Thermal energy produced"].value == pytest.approx(round(4000.0 * 2 * 60 / 3600 / 1000, 3))
    assert entries["Fuel consumed"].value == pytest.approx(round(0.001 * 2 * 60, 6))
    assert entries["Number of activation cycles"].value == 2.0
    assert all(entry.tag is KpiTagEnumClass.CHP for entry in entries.values())
    assert all(entry.source == chp.kpi_source() for entry in entries.values()), (
        "every entry carries its component's source, the address its key is qualified with"
    )
    assert all(entry.name_of_source_component == chp.component_name for entry in entries.values())
    for entry in entries.values():
        json.dumps(entry.to_dict())  # the KPI JSON writer serializes exactly this; it must not raise


@pytest.mark.base
def test_chp_kpi_entries_refuse_a_missing_output() -> None:
    """A KPI whose output column is absent raises naming the KPI instead of reporting nothing.

    Catches: an output dropped from the run's column list silently dropping its KPI. (A consistent
    rename would update the matcher and the channel together — both read the same ClassVar — so a
    rename is not what this guards; absence is.)
    """
    setup = build_chp_system(operating_mode="electricity", gas_type="Methan")
    chp = setup.chp

    with pytest.raises(ValueError, match="Electrical energy produced"):
        chp.component_kpi_entries([chp.th_power_channel], pd.DataFrame({0: [4000.0]}))


@pytest.mark.base
def test_chp_kpi_entries_refuse_nan_instead_of_understating() -> None:
    """A NaN in a KPI column raises instead of being silently dropped from the sum.

    pandas sums with skipna by default, so an all-NaN column is 0.0 and a partial NaN column
    understates the energy while looking exactly like a real value — the silent absence the
    missing-output guard exists to prevent, arriving through the values. Never reachable in a
    normal run (outputs initialize to 0.0), which is why it must be loud when it does happen.
    """
    setup = build_chp_system(operating_mode="electricity", gas_type="Methan")
    chp = setup.chp
    outputs = [
        chp.el_power_channel,
        chp.th_power_channel,
        chp.gas_demand_real_used_channel,
        chp.number_of_cycles_channel,
    ]
    frame = pd.DataFrame(
        {
            0: [3000.0, float("nan")],
            1: [4000.0, 4000.0],
            2: [0.001, 0.001],
            3: [1.0, 2.0],
        }
    )

    with pytest.raises(ValueError, match="Electrical energy produced"):
        chp.component_kpi_entries(outputs, frame)


@pytest.mark.base
def test_chp_config_refuses_a_non_positive_electrical_rating() -> None:
    """A maximum electrical power of zero or less is refused at construction, by value.

    The investment cost is that rating times a price per kilowatt, so an unrated machine would be
    costed at zero euros and reported as an answer -- a device that reads as free rather than as
    unsized. The configuration is where that stops.
    """
    for wrong in (0.0, -1.0):
        with pytest.raises(ValueError, match="maximum electrical power"):
            dataclasses.replace(advanced_fuel_cell.CHPConfig.preset_hydrogen("CHP"), p_el_max=wrong)

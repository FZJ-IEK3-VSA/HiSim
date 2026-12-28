"""Test for advanced fuel cell."""

import dataclasses
import itertools
import json
import math
from typing import Any, Dict, List

import pandas as pd
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.advanced_fuel_cell import CHP, CHPConfig, CHPFuel, CHPOperatingMode
from hisim.config import ComponentID
from hisim.contracts.kpi_structure import KpiTagEnumClass
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


class ChpRig:
    """The hydrogen preset, with some figures changed, and a source for each of its inputs."""

    #: The machine may start in this step: its minimum idle time of 900 s has passed.
    START: int = 100

    def __init__(self, operating_mode: CHPOperatingMode, seconds_per_timestep: int = 60, **changes: Any) -> None:
        """Build the machine and connect its inputs, with water entering at 50 °C and every other input at 0."""
        config = dataclasses.replace(CHPConfig.preset_hydrogen("CHP"), operating_mode=operating_mode, **changes)
        self.chp = CHP(SimulationParameters.one_day_only(2017, seconds_per_timestep), config)
        self.sources = {
            channel.field_name: cp.ComponentOutput("Source", channel.field_name, channel.loadtype, channel.unit, component_id=ComponentID("Source"))
            for channel in self.chp.inputs
        }
        for channel in self.chp.inputs:
            channel.source_output = self.sources[channel.field_name]
        components: List[Any] = [*self.sources.values(), self.chp]
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs(components))
        fft.add_global_index_of_components(components)
        self.stsv.values[self.sources[CHP.MassflowInputTemperature].global_index] = 50.0

    def step(self, timestep: int, **inputs: float) -> Dict[str, float]:
        """Set the named inputs, simulate one step, keep its state and return the outputs by name."""
        for name, value in inputs.items():
            self.stsv.values[self.sources[name].global_index] = value
        self.chp.i_simulate(timestep, self.stsv, False)
        self.chp.i_save_state()
        return {output.field_name: float(self.stsv.values[output.global_index]) for output in self.chp.outputs}


@pytest.mark.base
@pytest.mark.parametrize(
    ("gas_type", "target", "electricity_in_watt", "heat_in_watt", "fuel_in_watt", "fuel_in_kg_per_second", "water_in_kg_per_second"),
    [
        # A request below the lowest power: (500 + 1,250) W / (0.2 + 0.5). Hydrogen has 119.958 MJ/kg, natural gas 50.028 MJ/kg.
        (CHPFuel.HYDROGEN, 100.0, 500.0, 1250.0, 2500.0, 2.08407e-5, 0.029904),
        (CHPFuel.METHANE, 100.0, 500.0, 1250.0, 2500.0, 4.99721e-5, 0.029904),
        # Half way up the band: (1,750 + 2,625) W / (0.3 + 0.525).
        (CHPFuel.HYDROGEN, 1750.0, 1750.0, 2625.0, 5303.03, 4.42075e-5, 0.062799),
        # (3,000 + 4,000) W / (0.4 + 0.55); the water needs 4,000 W / (4,180 J/(kg K) x 10 K).
        (CHPFuel.HYDROGEN, 3000.0, 3000.0, 4000.0, 7368.42, 6.14252e-5, 0.095694),
    ],
)
def test_the_chp_burns_one_fuel_flow_for_its_electricity_and_its_heat(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    gas_type: CHPFuel,
    target: float,
    electricity_in_watt: float,
    heat_in_watt: float,
    fuel_in_watt: float,
    fuel_in_kg_per_second: float,
    water_in_kg_per_second: float,
) -> None:
    """Catches a fuel counted twice or by the other fuel's heating value, and a power multiplied by an efficiency."""
    values = ChpRig(CHPOperatingMode.ELECTRICITY, gas_type=gas_type).step(ChpRig.START, ElectricityFromCHPTarget=target)
    assert values[CHP.ElectricityOutput] == pytest.approx(electricity_in_watt)
    assert values[CHP.ThermalOutputPower] == pytest.approx(heat_in_watt)
    assert values[CHP.GasDemandTarget] == pytest.approx(fuel_in_kg_per_second, rel=1e-5)
    assert values[CHP.GasDemandReal] == pytest.approx(fuel_in_kg_per_second, rel=1e-5)
    assert values[CHP.ConversionLossInWatt] == pytest.approx(fuel_in_watt - electricity_in_watt - heat_in_watt, abs=0.01)
    assert values[CHP.MassflowOutput] == pytest.approx(water_in_kg_per_second, abs=1e-6)
    assert values[CHP.MassflowOutputTemperature] == pytest.approx(60.0)
    assert values[CHP.NumberofCycles] == 1


@pytest.mark.base
@pytest.mark.parametrize("inputs", [{"ControlSignal": 1.5}, {"ControlSignal": -0.1}, {"ControlSignal": math.nan}, {"ElectricityFromCHPTarget": math.nan}])
def test_a_control_signal_outside_0_to_1_is_refused(inputs: Dict[str, float]) -> None:
    """Catches a request that is no share of the highest power, or no number at all, reaching the outputs."""
    with pytest.raises(ValueError, match="between 0 and 1"):
        ChpRig(CHPOperatingMode.BOTH).step(ChpRig.START, **inputs)


@pytest.mark.base
@pytest.mark.parametrize(
    ("target_in_watt", "expected"),
    # Below 30 W the machine is asked to stop; from there the signal is the share of the 3,000 W, at most 1.
    [(29.9, 0.0), (30.0, 0.01), (1500.0, 0.5), (3000.0, 1.0), (5000.0, 1.0)],
)
def test_the_control_signal_is_the_share_of_the_highest_electrical_power(target_in_watt: float, expected: float) -> None:
    """Catches a signal that is not the requested share of the highest power, and a wrong stop or full-load limit."""
    assert ChpRig(CHPOperatingMode.ELECTRICITY).chp.calculate_control_signal(target_in_watt) == pytest.approx(expected)


@pytest.mark.base
@pytest.mark.parametrize(
    ("operating_mode", "target_in_watt", "electricity_in_watt", "heat_in_watt"),
    [
        # The heat controller asks for half the electrical rating: 1,250 W + 1,000 / 2,500 x 2,750 W of heat.
        (CHPOperatingMode.HEAT, 3000.0, 1500.0, 2350.0),
        (CHPOperatingMode.ELECTRICITY, 500.0, 500.0, 1250.0),
        (CHPOperatingMode.BOTH, 500.0, 1500.0, 2350.0),
        (CHPOperatingMode.BOTH, 3000.0, 3000.0, 4000.0),
    ],
)
def test_the_operating_mode_chooses_the_request_the_machine_follows(
    operating_mode: CHPOperatingMode, target_in_watt: float, electricity_in_watt: float, heat_in_watt: float
) -> None:
    """Catches a mode that follows the other request, or a signal of 0.5 read as half the heat."""
    values = ChpRig(operating_mode).step(ChpRig.START, ControlSignal=0.5, ElectricityFromCHPTarget=target_in_watt)
    assert (values[CHP.ElectricityOutput], values[CHP.ThermalOutputPower]) == pytest.approx((electricity_in_watt, heat_in_watt))


@pytest.mark.base
@pytest.mark.parametrize("target", [500.0, 1750.0, 3000.0])
def test_a_running_chp_follows_a_changed_request(target: float) -> None:
    """Catches a lowest-power limit that differs between the step the machine starts in and the steps it runs in."""
    rig = ChpRig(CHPOperatingMode.BOTH)
    rig.step(ChpRig.START, ElectricityFromCHPTarget=900.0)
    values = rig.step(ChpRig.START + 1, ElectricityFromCHPTarget=target)
    assert values[CHP.ElectricityOutput] == pytest.approx(target)
    assert values[CHP.NumberofCycles] == 1


@pytest.mark.base
@pytest.mark.parametrize("operating_mode", list(CHPOperatingMode))
def test_a_machine_held_on_by_its_minimum_time_runs_at_its_lowest_power(operating_mode: CHPOperatingMode) -> None:
    """Catches a machine that stops early or goes on at full load when it is asked to stop after one minute."""
    rig = ChpRig(operating_mode)
    rig.step(ChpRig.START, ControlSignal=1.0, ElectricityFromCHPTarget=3000.0)
    values = rig.step(ChpRig.START + 1, ControlSignal=0.0, ElectricityFromCHPTarget=10.0)
    assert (values[CHP.ElectricityOutput], values[CHP.ThermalOutputPower]) == pytest.approx((500.0, 1250.0))
    # 2,500 W of hydrogen at 119.958 MJ/kg.
    assert values[CHP.GasDemandReal] == pytest.approx(2.08407e-5, rel=1e-5)


@pytest.mark.base
def test_without_hydrogen_the_machine_stops_at_once_and_goes_on_asking() -> None:
    """Catches electricity made without fuel, a request the tank no longer sees, and a start counted that never came."""
    rig = ChpRig(CHPOperatingMode.ELECTRICITY)
    never_started = rig.step(ChpRig.START, ElectricityFromCHPTarget=3000.0, HydrogenNotReleased=0.1)
    assert never_started[CHP.NumberofCycles] == 0
    assert rig.step(ChpRig.START + 15, HydrogenNotReleased=0.0)[CHP.ElectricityOutput] == pytest.approx(3000.0)

    values = rig.step(ChpRig.START + 16, HydrogenNotReleased=0.1)
    assert values.pop(CHP.GasDemandTarget) == pytest.approx(6.14252e-5, rel=1e-5)
    assert values.pop(CHP.NumberofCycles) == 1
    assert set(values.values()) == {0.0}, values


@pytest.mark.base
def test_more_electricity_never_needs_less_fuel_and_the_fuel_covers_both_products() -> None:
    """Catches a jump in the band: a fuel, heat or electricity that falls or stands still while the request rises."""
    chp = ChpRig(CHPOperatingMode.ELECTRICITY).chp
    points = [chp.operating_point(watt / 3000.0, 50.0)[:3] for watt in range(500, 3001, 25)]
    for electricity_in_watt, heat_in_watt, fuel_in_watt in points:
        assert 0.7 - 1e-12 <= (electricity_in_watt + heat_in_watt) / fuel_in_watt <= 0.95 + 1e-12
    for lower, higher in itertools.pairwise(points):
        assert all(0.0 < more - less < 100.0 for less, more in zip(lower, higher, strict=True)), (lower, higher)


@pytest.mark.base
def test_a_chp_without_a_power_band_always_runs_at_full_load() -> None:
    """Catches a division by zero for a machine whose lowest and highest powers are equal."""
    rig = ChpRig(CHPOperatingMode.ELECTRICITY, p_el_min=3000, p_th_min=4000, eff_el_min=0.4, eff_th_min=0.55)
    # 7,000 W / 0.95 of fuel.
    assert rig.chp.operating_point(0.1, 50.0)[:3] == pytest.approx((3000.0, 4000.0, 7368.42), abs=0.01)


@pytest.mark.base
@pytest.mark.parametrize(
    ("wrong", "named"),
    [
        ({"gas_type": "Hydrogen"}, ["gas_type", "'Hydrogen'"]),
        ({"operating_mode": "bogus"}, ["operating_mode", "'bogus'"]),
        ({"p_el_max": -1.0}, ["p_el_max", "-1.0"]),
        ({"p_el_max": math.inf, "p_th_max": math.inf}, ["p_el_max", "inf"]),
        ({"p_th_max": math.nan}, ["p_th_max", "nan"]),
        ({"p_th_min": 0.0}, ["p_th_min", "0.0"]),
        ({"eff_th_min": 0.0}, ["eff_th_min", "0.0"]),
        ({"mass_flow_max": 0.0}, ["mass_flow_max", "0.0"]),
        ({"delta_temperature": -10.0}, ["delta_temperature", "-10.0"]),
        ({"min_idle_time_in_seconds": -1.0}, ["min_idle_time_in_seconds", "-1.0"]),
        ({"p_el_min": 3500.0}, ["p_el_min", "3500.0", "p_el_max", "3000"]),
        ({"p_th_min": 4500.0}, ["p_th_min", "4500.0", "p_th_max", "4000"]),
        # 29 W at 0.2 and 72.5 W at 0.5 fit together, but the machine stops below 30 W.
        ({"p_el_min": 29.0, "p_th_min": 72.5}, ["p_el_min", "29.0", "30"]),
        ({"p_el_min": 3000.0}, ["p_el_min", "p_th_min", "1250", "4000"]),
        # 4,000 W / (4,180 J/(kg K) x 10 K) = 0.0957 kg/s.
        ({"mass_flow_max": 0.0956}, ["mass_flow_max", "0.0956", "0.0957"]),
        ({"eff_el_max": 0.5}, ["highest", "0.5", "0.55"]),
        # 3,000 W / 0.4 = 7,500 W of fuel are 10.3 % more than 3,740 W / 0.55 = 6,800 W.
        ({"p_th_max": 3740.0}, ["highest", "7500", "6800"]),
        # 500 W / 0.2 = 2,500 W of fuel against 1,000 W / 0.5 = 2,000 W.
        ({"p_th_min": 1000.0}, ["lowest", "2500", "2000"]),
        # 1,600 W at 0.2 and 4,000 W at 0.5 fit together, but need 8,000 W of fuel.
        ({"p_el_min": 1600.0, "p_th_min": 4000.0}, ["lowest", "8000", "highest", "7368"]),
    ],
)
def test_a_configuration_that_contradicts_itself_is_refused(wrong: Dict[str, Any], named: List[str]) -> None:
    """Catches a machine that cannot exist reaching a run, and a refusal that does not name the values at fault."""
    with pytest.raises(ValueError) as refusal:
        dataclasses.replace(CHPConfig.preset_hydrogen("CHP"), **wrong)
    assert [value for value in named if value not in str(refusal.value)] == [], str(refusal.value)


@pytest.mark.base
@pytest.mark.parametrize(
    "allowed",
    [
        # 3,760 W / 0.55 = 6,836 W of fuel; the 7,500 W for the electricity are 9.7 % more.
        {"p_th_max": 3760.0},
        {"p_el_min": 30.0, "p_th_min": 75.0},
        {"mass_flow_max": 0.0958},
        {"min_operation_time_in_seconds": 0.0, "min_idle_time_in_seconds": 0.0},
    ],
)
def test_a_configuration_just_inside_the_limits_is_accepted(allowed: Dict[str, Any]) -> None:
    """Catches a limit that is stricter than stated."""
    dataclasses.replace(CHPConfig.preset_hydrogen("CHP"), **allowed)


@pytest.mark.base
def test_a_configuration_changed_after_it_was_made_is_checked_again() -> None:
    """Catches a contradiction that an assignment brings in behind the check of the configuration."""
    config = CHPConfig.preset_hydrogen("CHP")
    config.p_el_max = 10_000.0
    with pytest.raises(ValueError, match="25000 W"):
        CHP(SimulationParameters.one_day_only(2017, 60), config)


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
    passed = CHP.has_lasted(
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
    rig = ChpRig(CHPOperatingMode.HEAT, seconds_per_timestep=seconds_per_timestep)
    seconds_on = []
    for timestep in range(3 * 3600 // seconds_per_timestep):
        seconds = timestep * seconds_per_timestep
        values = rig.step(timestep, ControlSignal=1.0 if seconds <= 900 or seconds > 4500 else 0.0)
        if values[CHP.ThermalOutputPower] > 0.0:
            seconds_on.append(seconds)
    first_run = [seconds for seconds in seconds_on if seconds < 5000]
    second_run = [seconds for seconds in seconds_on if seconds >= 5000]
    assert (first_run[0], first_run[-1] + seconds_per_timestep) == (900, 4500)
    assert second_run[0] == 5400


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
    chp = ChpRig(CHPOperatingMode.ELECTRICITY, gas_type=CHPFuel.METHANE).chp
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
    chp = ChpRig(CHPOperatingMode.ELECTRICITY, gas_type=CHPFuel.METHANE).chp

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
    chp = ChpRig(CHPOperatingMode.ELECTRICITY, gas_type=CHPFuel.METHANE).chp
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

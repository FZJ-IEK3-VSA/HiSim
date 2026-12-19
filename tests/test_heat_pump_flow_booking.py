"""The heat pump books the heat its water carries: ``P_th = m c (T_out - T_in)`` and ``P_el = P_th / COP``.

The compressor's laws answer an outlet temperature with a thermal capacity, a COP or an EER and the nominal flow,
at water's specific heat of 4180 J/(kg K). The storage at the other end of the circuit integrates that flow at
the same return, so the heat pump books the heat the flow carries at HiSim's water ``c``
(:data:`hisim.hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K`), from the return temperature it read, and its
electricity at the step's COP. Every arrangement runs the pump at its nominal flow and books by the same rule.

The unit tests step the component once in each mode; the run tests simulate every recorded heat-pump twin, the
grouped twins RenoVisor translates from and the composed heat-pump file for a winter day, and check every step.
"""

from pathlib import Path
from typing import Dict, List, Mapping, Tuple

import numpy as np
from numpy.typing import ArrayLike
import pandas as pd
import pytest
import yaml

from hisim import component as cp
from hisim import hydronics
from hisim import loadtypes as lt
from hisim.components.more_advanced_heat_pump.backup_rod import (
    BackupHeatingRod,
    RodAssistedHeating,
    RodHeatingCircuit,
)
from hisim.components.more_advanced_heat_pump.carnot_cop import CompressorResult
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpStepConditions
from hisim.components.more_advanced_heat_pump.controller_dhw import (
    HeatPumpDhwState,
    MoreAdvancedHeatPumpHPLibControllerDHW,
    MoreAdvancedHeatPumpHPLibControllerDHWConfig,
)
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibState,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.config import ComponentID
from hisim.energy_system.executor import run_energy_system
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.pumps import ConstantFlowPump
from tests import functions_for_testing as fft


class HeatPumpTwins:
    """The energy-system files with a heat pump, and how their runs are read."""

    #: The directory of the recorded twins.
    ENERGY_SYSTEMS = Path(__file__).resolve().parents[1] / "energy_systems"

    #: Every file in ``energy_systems/`` that builds a :class:`MoreAdvancedHeatPumpHPLib`.
    FILES: Tuple[str, ...] = (
        "household_heatpump_building_sizer.energy_system.yaml",
        "household_heatpump_building_sizer.grouped.energy_system.yaml",
        "household_heatpump_building_sizer.composed.energy_system.yaml",
        "household_heatpump_car_building_sizer.energy_system.yaml",
        "household_heatpump_car_building_sizer.grouped.energy_system.yaml",
        "household_heatpump_solar_thermal_building_sizer.energy_system.yaml",
        "household_heatpump_solar_thermal_building_sizer.grouped.energy_system.yaml",
        "automatic_default_connections.energy_system.yaml",
    )

    #: A January day: the heat pump charges the buffer and the hot-water cylinder, each on some steps. On the Aachen TRY
    #: its daily mean is 5.75 °C, but the hourly temperature the defrost reads lies below the 5 °C window for 11 hours
    #: (3.4 to 8.3 °C), so the machine defrosts on some steps.
    WINTER_DAY: Tuple[str, str] = ("2021-01-10T00:00:00", "2021-01-11T00:00:00")
    #: A frosty January day: 3.0 to 4.6 °C all day at 89.5 % relative humidity on the Aachen TRY, so the machine
    #: defrosts in every hour it runs, also while it charges the hot-water cylinder.
    FROSTY_DAY: Tuple[str, str] = ("2021-01-14T00:00:00", "2021-01-15T00:00:00")

    #: Per circuit, the heat pump's outputs: mass flow, outlet and return temperature, heat and electricity.
    CIRCUITS: Dict[str, Tuple[str, str, str, str, str]] = {
        "space heating": (
            MoreAdvancedHeatPumpHPLib.MassFlowOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSH,
            MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH,
            MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH,
        ),
        "hot water": (
            MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW,
            MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW,
            MoreAdvancedHeatPumpHPLib.TemperatureInputDHW,
            MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW,
            MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW,
        ),
    }

    @classmethod
    def run(cls, file_name: str, directory: Path, seconds_per_timestep: int, day: Tuple[str, str] = WINTER_DAY) -> pd.DataFrame:
        """Simulate one file over a day, :attr:`WINTER_DAY` by default, and return its per-step results, one column per output.

        Args:
            file_name: A file of :attr:`FILES`.
            directory: An empty directory for the parameters file and the results.
            seconds_per_timestep: The resolution, 60 or 900 s.
            day: The start and end of the simulated day.

        Returns:
            The simulator's result frame, columns named ``"<component> - <field> [<load type> - <unit>]"``.
        """
        parameters = directory / "winter_day.simulation.yaml"
        start, end = day
        settings = {
            "start_date": start,
            "end_date": end,
            "seconds_per_timestep": seconds_per_timestep,
            "country": "DE",
            "logging_level": 3,
            "post_processing_options": [],
        }
        parameters.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
        built = run_energy_system(
            cls.ENERGY_SYSTEMS / file_name, parameters, result_directory=str(directory / "results")
        )
        return built.simulator.results_data_frame

    @classmethod
    def columns(cls, results: pd.DataFrame) -> Dict[str, pd.Series]:
        """The heat pump's columns by field name, together with its COP.

        The heat pump is the one component with a ``ThermalOutputPowerSH`` output; in a composed file it carries
        its member address (``heating-HeatPump``) instead of the twin's name.

        Raises:
            AssertionError: If not exactly one component has that output.
        """
        marker = f" - {MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH} ["
        owners = [column.split(marker)[0] for column in results.columns if marker in column]
        assert len(owners) == 1, owners
        prefix = f"{owners[0]} - "
        return {
            column[len(prefix):].split(" [")[0]: results[column]
            for column in results.columns
            if column.startswith(prefix)
        }


def check_every_step(outputs: Mapping[str, ArrayLike]) -> Dict[str, int]:
    """Assert, on every step of both circuits, that the booked heat is the flow's heat and the electricity follows it.

    The flow's heat is ``m c (T_out - T_in)`` from the heat pump's own mass-flow, outlet and return outputs, in the
    order :func:`hisim.hydronics.circuit_power_w` evaluates it. The per-mode electricity carries the start-up loss the
    step books, by the mode of the start it came from, so a hot-water start's loss may show as hot-water electricity in
    a space-heating step; the steady-state electricity is therefore the three modes' electricity less the step's
    ``ElectricalInputPowerStartUpLoss``. On every heating step without a defrost (a flow and a COP above 0) that
    electricity and the backup heating rod's are the heat over the COP. On every active-cooling step (the published
    mode -1, never a sign) it is the heat drawn over its EER, ``-P_th / EER``. A reverse-cycle defrost draws heat
    out of the space-heating water in a heating mode (``DefrostHeatFromCircuitInWatt``): there the electricity and
    the rod's are the step's net heat of both circuits over its COP, nothing is active cooling, and the hot-water
    circuit carries no defrost electricity, which belongs to the space-heating circuit whose water gives the heat
    (decision 3 of the heat-pump rework, owner decision D2 of 2026-12-14). On a step without flow the booked heat is
    zero, and on a step where neither circuit flows every mode's electricity and the loss are zero.

    Args:
        outputs: The heat pump's outputs by field name, one value per step.

    Returns:
        Per circuit, the number of steps with a flow.
    """
    cop = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.COP], dtype=float)
    eer = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.EER], dtype=float)
    electrical_power_heating_rod_in_watt = np.asarray(
        outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod], dtype=float
    )
    start_up_loss_in_watt = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss], dtype=float)
    electrical_power_for_cooling_in_watt = np.asarray(
        outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling], dtype=float
    )
    mode_electricity_in_watt = (
        np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH], dtype=float)
        + np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW], dtype=float)
        + electrical_power_for_cooling_in_watt
    )
    steady_state_electricity_in_watt = mode_electricity_in_watt - start_up_loss_in_watt
    defrost_heat_in_watt = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt], dtype=float)
    defrosting = defrost_heat_in_watt > 0.0
    cooling_mode = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState], dtype=float) == -1.0
    net_heat_in_watt = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH], dtype=float) + np.asarray(
        outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW], dtype=float
    )
    sum_of_electrical_ports_in_watt = (
        np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH], dtype=float)
        + np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW], dtype=float)
        + electrical_power_for_cooling_in_watt
        + np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump], dtype=float)
        + electrical_power_heating_rod_in_watt
    )
    running_steps: Dict[str, int] = {}
    any_flow = np.zeros_like(cop, dtype=bool)
    for circuit, (mass_flow, t_out, t_in, thermal, _electrical) in HeatPumpTwins.CIRCUITS.items():
        mass_flow_in_kg_per_second = np.asarray(outputs[mass_flow], dtype=float)
        carried_thermal_power_in_watt = mass_flow_in_kg_per_second * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * (
            np.asarray(outputs[t_out], dtype=float) - np.asarray(outputs[t_in], dtype=float)
        )
        booked_power_in_watt = np.asarray(outputs[thermal], dtype=float)
        np.testing.assert_allclose(
            booked_power_in_watt, carried_thermal_power_in_watt, rtol=1e-12, atol=1e-9, err_msg=circuit
        )
        running = mass_flow_in_kg_per_second > 0.0
        heating = running & (cop > 0.0) & ~defrosting
        cooling = running & cooling_mode
        np.testing.assert_allclose(
            steady_state_electricity_in_watt[heating] + electrical_power_heating_rod_in_watt[heating],
            booked_power_in_watt[heating] / cop[heating],
            rtol=1e-12,
            atol=1e-9,
            err_msg=circuit,
        )
        np.testing.assert_allclose(
            steady_state_electricity_in_watt[cooling],
            -booked_power_in_watt[cooling] / eer[cooling],
            rtol=1e-12,
            atol=1e-9,
            err_msg=circuit,
        )
        np.testing.assert_allclose(
            electrical_power_for_cooling_in_watt[defrosting], 0.0, rtol=1e-12, err_msg=f"{circuit}: defrost is not active cooling"
        )
        assert not (defrosting & cooling_mode).any(), f"{circuit}: a cooling step defrosts"
        assert not booked_power_in_watt[~running].any(), circuit
        any_flow |= running
        running_steps[circuit] = int(running.sum())
    defrost_heating = defrosting & (cop > 0.0)
    np.testing.assert_allclose(
        steady_state_electricity_in_watt[defrost_heating] + electrical_power_heating_rod_in_watt[defrost_heating],
        net_heat_in_watt[defrost_heating] / cop[defrost_heating],
        rtol=1e-12,
        atol=1e-9,
        err_msg="a defrost step's electricity is its net heat over its COP",
    )
    hot_water_flow = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW], dtype=float) > 0.0
    hot_water_electricity_in_watt = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW], dtype=float)
    defrost_without_hot_water = defrosting & ~hot_water_flow
    assert (hot_water_electricity_in_watt[defrost_without_hot_water] <= start_up_loss_in_watt[defrost_without_hot_water] + 1e-9).all(), (
        "a defrost's electricity on the hot-water circuit"
    )
    np.testing.assert_allclose(
        np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling], dtype=float)[~cooling_mode],
        0.0,
        err_msg="heat drawn for cooling outside a cooling step",
    )
    assert not mode_electricity_in_watt[~any_flow].any(), "electricity without a flow"
    assert not start_up_loss_in_watt[~any_flow].any(), "start-up loss without a flow"
    np.testing.assert_allclose(
        sum_of_electrical_ports_in_watt,
        np.asarray(outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal], dtype=float),
        rtol=1e-12,
        err_msg="the total electricity is the sum of the compressor's, rod's and brine pump's ports",
    )
    return running_steps


def run_and_check_every_step(file_name: str, directory: Path, seconds_per_timestep: int) -> None:
    """Simulate a twin over the winter day and apply :func:`check_every_step` to every step of its heat pump.

    Every circuit and reverse-cycle defrost must run on some step of the day, or the check would hold on nothing.
    """
    results = HeatPumpTwins.run(file_name, directory, seconds_per_timestep)
    columns = HeatPumpTwins.columns(results)
    running_steps = check_every_step(columns)
    for circuit, steps in running_steps.items():
        assert steps > 0, f"the {circuit} circuit never runs on the winter day"
    assert (columns[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt] > 0.0).any(), (
        "defrost never ran on the winter day"
    )


@pytest.mark.extendedbase2
@pytest.mark.parametrize("file_name", HeatPumpTwins.FILES)
def test_every_heat_pump_twin_books_the_heat_its_flow_carries_at_900_s(file_name: str, tmp_path: Path) -> None:
    """A winter day at 900 s of every heat-pump file: flow heat equals booked heat on every step, both circuits."""
    run_and_check_every_step(file_name, tmp_path, 900)


@pytest.mark.extendedbase2
@pytest.mark.parametrize("file_name", HeatPumpTwins.FILES)
def test_every_heat_pump_twin_books_the_heat_its_flow_carries_at_60_s(file_name: str, tmp_path: Path) -> None:
    """The same winter day at 60 s, where the heat pump starts and stops within the hour."""
    run_and_check_every_step(file_name, tmp_path, 60)


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_a_frosty_day_books_every_defrost_where_its_heat_leaves(seconds_per_timestep: int, tmp_path: Path) -> None:
    """The household twin on a frosty day: the defrost branches of the check hold, also in hot-water steps.

    The winter day of the other runs frosts only in its colder hours. On :attr:`HeatPumpTwins.FROSTY_DAY` the outdoor
    air stays inside the frost window all day; at 900 s every hot-water step in it defrosts a share of its running
    time, so the hot-water branch of the booking is taken.
    """
    results = HeatPumpTwins.run(
        "household_heatpump_building_sizer.energy_system.yaml", tmp_path, seconds_per_timestep, day=HeatPumpTwins.FROSTY_DAY
    )
    outputs = HeatPumpTwins.columns(results)
    check_every_step(outputs)
    defrosting = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt], dtype=float) > 0.0
    hot_water_mode = np.asarray(outputs[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState], dtype=float) == 2.0
    assert defrosting.any(), "the frosty day does not defrost"
    if seconds_per_timestep == 900:
        assert (defrosting & hot_water_mode).any(), "no hot-water step defrosts on the frosty day"


class SingleStep:
    """One step of a heat pump whose every input is a fake output holding a value."""

    @staticmethod
    def heat_pump(
        position: PositionHotWaterStorageInSystemSetup,
        seconds_per_timestep: int = 60,
        cycling_mode: bool = False,
        heating_rod_rated_electrical_power_in_watt: float = 9000.0,
    ) -> MoreAdvancedHeatPumpHPLib:
        """A 10 kW generic air/water heat pump with hot-water preparation, running for ten minutes already.

        Args:
            position: Where its storage sits, ``PARALLEL`` or ``SERIES``; both heat the nominal flow of 0.333 kg/s.
            seconds_per_timestep: The step length of its simulation, in s; above 600 s it runs part-load ratios.
            cycling_mode: Whether it keeps a minimum running and idle time, 3600 s each; off by default, so a step
                runs the mode the inputs command. 3600 s rather than the preset's 600 s, so that the times outlast a
                900 s step and a test sees whether a step started them.
            heating_rod_rated_electrical_power_in_watt: The backup heating rod's rated electrical power, in W.
        """
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        config.set_thermal_output_power_in_watt = 10000.0
        config.heating_rod_rated_electrical_power_in_watt = heating_rod_rated_electrical_power_in_watt
        config.compressor_control = CompressorControl.INVERTER
        config.heating_reference_temperature_in_celsius = -7.0
        config.flow_temperature_in_celsius = 52.0
        config.cycling_mode = cycling_mode
        config.minimum_running_time_in_seconds = 3600
        config.minimum_idle_time_in_seconds = 3600
        config.minimum_thermal_output_power_in_watt = 1500.0
        config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
        config.with_domestic_hot_water_preparation = True
        config.position_hot_water_storage_in_system = position
        heat_pump = MoreAdvancedHeatPumpHPLib(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep)
        )
        heat_pump.state = MoreAdvancedHeatPumpHPLibState(
            time_on_heating=600,
            time_off=0,
            time_on_cooling=0,
            on_off_previous=1,
            published_time_on_heating=600,
            published_time_on_cooling=0,
            published_time_off=0,
            published_on_off_previous=1,
            cumulative_thermal_energy_tot_in_watt_hour=0,
            cumulative_thermal_energy_space_heating_in_watt_hour=0,
            cumulative_thermal_energy_dhw_in_watt_hour=0,
            cumulative_electrical_energy_tot_in_watt_hour=0,
            cumulative_electrical_energy_space_heating_in_watt_hour=0,
            cumulative_electrical_energy_dhw_in_watt_hour=0,
            counter_switch_space_heating=0,
            counter_switch_dhw=0,
            counter_onoff=0,
            delta_t_secondary_side=5,
            delta_t_primary_side=0,
        )
        return heat_pump

    #: The hot-water set temperature a step uses unless the test names one, in °C: the 75 °C maximal hot-water supply
    #: itself, so that only the maximum limits the hot-water supply.
    UNLIMITING_SET_TEMPERATURE_IN_CELSIUS = 75.0

    @staticmethod
    def step(heat_pump: MoreAdvancedHeatPumpHPLib, values: Dict[str, float]) -> Dict[str, float]:
        """Step ``heat_pump`` once with its inputs set from ``values`` by field name (0 for the rest).

        The hot-water set temperature is :attr:`UNLIMITING_SET_TEMPERATURE_IN_CELSIUS` unless ``values`` names one, and
        the space-heating and the hot-water part-load ratios are 1, the whole step, unless ``values`` names them. Each
        set point without the energy manager's raise equals its raised set point, no raise, unless ``values`` names it.

        Returns:
            Every output of the heat pump by field name.
        """
        values = {
            MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
            MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
            MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 1.0,
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: values.get(
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH, 0.0
            ),
            MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: values.get(
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius,
                SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
            ),
            **values,
        }
        fakes: List[cp.ComponentOutput] = []
        for component_input in heat_pump.inputs:
            fake = cp.ComponentOutput(
                "Fake",
                component_input.field_name,
                lt.LoadTypes.ANY,
                lt.Units.ANY,
                component_id=ComponentID("Fake"),
            )
            component_input.source_output = fake
            fakes.append(fake)
        fft.add_global_index_of_components([*fakes, heat_pump])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, heat_pump]))
        for fake in fakes:
            stsv.values[fake.global_index] = values.get(fake.field_name, 0.0)
        heat_pump.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
        return {output.field_name: stsv.values[output.global_index] for output in heat_pump.outputs}


def flow_thermal_power_in_watt(outputs: Dict[str, float], mass_flow: str, t_out: str, t_in: str) -> float:
    """The heat a circuit's water carries, ``m c (T_out - T_in)`` in W, from the heat pump's own outputs."""
    return hydronics.circuit_power_w(
        mass_flow_kg_per_s=outputs[mass_flow], t_supply_c=outputs[t_out], t_return_c=outputs[t_in]
    )


def compressor_only_heating(cop: float) -> RodAssistedHeating:
    """A whole step of 0.4 kg/s from a return of 30.04 °C to 35.0 °C that the compressor delivers alone, at a COP.

    Args:
        cop: The compressor's coefficient of performance, dimensionless.

    Returns:
        The step.
    """
    return BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
        RodHeatingCircuit(
            part_load_ratio=1.0,
            mass_flow_in_kg_per_second=0.4,
            return_temperature_in_celsius=30.04,
            required_outlet_temperature_in_celsius=35.0,
            required_outlet_temperature_without_raise_in_celsius=35.0,
        ),
        compressor_thermal_capacity_in_watt=10000.0,
        compressor_maximal_outlet_temperature_in_celsius=60.0,
        compressor_cop=cop,
    )


@pytest.mark.base
def test_the_booked_powers_are_the_flow_s_heat_and_that_heat_over_the_cop() -> None:
    """A flow of 0.4 kg/s from a return of 30.04 °C to 35.0 °C books 0.4 * 4180 * 4.96 = 8293.12 W, over the COP."""
    heating = compressor_only_heating(3.5)
    assert heating.thermal_power_in_watt == pytest.approx(0.4 * 4180.0 * 4.96, rel=1e-12)
    assert heating.thermal_power_in_watt == pytest.approx(8293.12, rel=1e-12)
    assert heating.electrical_power_in_watt == heating.thermal_power_in_watt / 3.5
    assert heating.heating_rod_electrical_power_in_watt == 0.0


@pytest.mark.base
@pytest.mark.parametrize("cop", [0.0, -1.0])
def test_a_heating_circuit_without_a_positive_cop_is_refused(cop: float) -> None:
    """A COP of 0 or less would book infinite or negative electricity; the booking must refuse it by name."""
    with pytest.raises(ValueError, match="coefficient of performance above 0"):
        compressor_only_heating(cop)


@pytest.mark.base
def test_active_cooling_draws_the_heat_removed_over_the_eer() -> None:
    """3000 W removed at an EER of 4 draws 750 W; a sign or division error in the cooling electricity fails this."""
    assert MoreAdvancedHeatPumpHPLib.active_cooling_electrical_power_in_watt(
        thermal_power_in_watt=-3000.0, eer=4.0
    ) == pytest.approx(750.0, rel=1e-15)


@pytest.mark.base
@pytest.mark.parametrize("eer", [0.0, -2.0])
def test_active_cooling_without_a_positive_eer_is_refused(eer: float) -> None:
    """An EER of 0 or less used to book free cooling silently; the cooling electricity must refuse it instead."""
    with pytest.raises(ValueError, match="energy efficiency ratio above 0"):
        MoreAdvancedHeatPumpHPLib.active_cooling_electrical_power_in_watt(thermal_power_in_watt=-3000.0, eer=eer)


@pytest.mark.base
def test_the_parallel_mode_books_the_heat_of_the_nominal_flow_at_an_unrounded_return() -> None:
    """A return of 47.04 °C held at 49.04 °C: the nominal flow books ``m c (T_out - T_in)`` of its own outputs.

    Catches a booking that takes the compressor's capacity or a return rounded to a grid instead of the heat the
    published flow carries. The machine has run for ten minutes, so it delivers 99.47 % of the 2783.9 W its outlet
    control asks for, and draws that heat over its COP.
    """
    outputs = SingleStep.step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: -7.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: -7.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 47.04,
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 49.04,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 50.0,
        },
    )
    started_up_share = 1.0 - 2.0 * np.exp(-5.0) * (1.0 - np.exp(-0.5))
    assert outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH] == 0.333
    assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(47.04 + 2.0 * started_up_share, rel=1e-12)
    booked_power_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
    assert booked_power_in_watt == flow_thermal_power_in_watt(
        outputs,
        MoreAdvancedHeatPumpHPLib.MassFlowOutputSH,
        MoreAdvancedHeatPumpHPLib.TemperatureOutputSH,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSH,
    )
    assert booked_power_in_watt == pytest.approx(0.333 * 4180.0 * 2.0 * started_up_share, rel=1e-9)
    assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == (
        booked_power_in_watt / outputs[MoreAdvancedHeatPumpHPLib.COP]
    )


@pytest.mark.base
def test_the_capacity_law_is_continuous_in_the_outlet_without_a_grid() -> None:
    """The closed-form law changes smoothly between two outlets: no 0.1 K grid, interpolation or result cache."""
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    conditions = HeatPumpStepConditions(
        source_temperature_in_celsius=-7.0,
        ambient_temperature_in_celsius=-7.0,
        space_heating_return_temperature_in_celsius=47.0,
        hot_water_return_temperature_in_celsius=0.0,
        space_heating_set_temperature_in_celsius=52.0,
        hot_water_supply_set_temperature_in_celsius=None,
        minimal_cooling_supply_temperature_in_celsius=19.0,
        space_heating_set_temperature_without_raise_in_celsius=52.0,
        hot_water_supply_set_temperature_without_raise_in_celsius=None,
    )

    def results(outlet_temperature_in_celsius: float) -> CompressorResult:
        """Return the compressor's answer at this outlet, -7 °C outside."""
        return heat_pump.compressor_result(conditions, outlet_temperature_in_celsius=outlet_temperature_in_celsius, mode=1)

    lower, upper, between = results(52.0), results(52.1), results(52.04)
    for field in (
        "outlet_temperature_in_celsius",
        "mass_flow_in_kg_per_second",
        "thermal_power_in_watt",
        "electrical_power_in_watt",
        "cop",
    ):
        assert getattr(between, field) == pytest.approx(
            0.6 * getattr(lower, field) + 0.4 * getattr(upper, field), rel=2e-5
        )
    assert lower.mass_flow_in_kg_per_second == upper.mass_flow_in_kg_per_second
    assert results(52.1 - 1e-9).mass_flow_in_kg_per_second == pytest.approx(upper.mass_flow_in_kg_per_second, rel=1e-6)
    assert results(52.1 + 1e-9).mass_flow_in_kg_per_second == pytest.approx(upper.mass_flow_in_kg_per_second, rel=1e-6)


@pytest.mark.base
@pytest.mark.parametrize(
    ("switches", "circuit"),
    [
        ({MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1}, "space heating"),
        ({MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2}, "hot water"),
    ],
)
def test_the_series_mode_books_the_heat_of_the_nominal_flow(switches: Dict[str, float], circuit: str) -> None:
    """A series storage: the pump runs at 0.333 kg/s, the power sets the outlet and the flow books the heat.

    Space heating holds a set point 5 K above its 30.04 °C return, hot water its 5 K lift above 45.03 °C, so both ask
    for 6959.7 W and deliver the started-up share of it after ten minutes of running.
    """
    values = {
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.04,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.03,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.04,
        **switches,
    }
    outputs = SingleStep.step(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.SERIES), values)
    mass_flow, t_out, t_in, thermal, electrical = HeatPumpTwins.CIRCUITS[circuit]
    assert outputs[mass_flow] == 0.333
    booked_power_in_watt = outputs[thermal]
    assert booked_power_in_watt == flow_thermal_power_in_watt(outputs, mass_flow, t_out, t_in)
    started_up_share = 1.0 - 2.0 * np.exp(-5.0) * (1.0 - np.exp(-0.5))
    assert booked_power_in_watt == pytest.approx(0.333 * 4180.0 * 5.0 * started_up_share, rel=1e-9)
    assert outputs[electrical] == booked_power_in_watt / outputs[MoreAdvancedHeatPumpHPLib.COP]


@pytest.mark.base
@pytest.mark.parametrize(
    ("lift_in_kelvin", "time_on_heating_in_seconds", "expected_heat_power_in_watt"),
    [
        (5.0, 1e9, 0.333 * 4180.0 * 5.0),
        (5.0, 600.0, 0.333 * 4180.0 * 5.0 * (1.0 - 2.0 * np.exp(-5.0) * (1.0 - np.exp(-0.5)))),
        (0.5, 1e9, 1800.0),
        (0.0, 1e9, 1800.0),
        (5.0, 0.0, 0.333 * 4180.0 * 5.0 * (1.0 - 2.0 * (1.0 - np.exp(-0.5)))),
    ],
    ids=["running at the lift", "after ten minutes", "below the minimal power", "no lift", "just switched on"],
)
def test_the_nominal_flow_operating_point_runs_the_nominal_flow_and_the_outlet_follows_the_started_up_power(
    lift_in_kelvin: float, time_on_heating_in_seconds: float, expected_heat_power_in_watt: float
) -> None:
    """A step that ignored the minimal power, the start-up ramp or the nominal flow would set a wrong outlet.

    At 0.333 kg/s the heat pump aims at the power that flow carries over the lift, 6959.7 W over 5 K, at least its
    1800 W minimum, and a 60 s step delivers the step's mean of ``1 - e^(-t / 120 s)`` of it: 21.3 % in the first
    minute, 99.5 % after ten. The outlet is the return plus that power over ``m c``.
    """
    point = MoreAdvancedHeatPumpHPLib.nominal_flow_operating_point(
        pump=ConstantFlowPump(design_mass_flow_in_kg_per_second=0.333),
        return_temperature_in_celsius=40.0,
        lift_in_kelvin=lift_in_kelvin,
        minimal_thermal_power_in_watt=1800.0,
        time_on_heating_in_seconds=time_on_heating_in_seconds,
        seconds_per_timestep=60,
    )
    assert point.mass_flow_in_kg_per_second == 0.333
    assert not point.flow_is_clamped
    assert point.supply_temperature_in_celsius == pytest.approx(40.0 + expected_heat_power_in_watt / (0.333 * 4180.0), rel=1e-12)


@pytest.mark.base
def test_a_negative_lift_is_refused_by_the_nominal_flow_operating_point() -> None:
    """Catches a caller that passes a return above its set point unclipped, which would ask for a negative power."""
    with pytest.raises(ValueError, match="lift of 0 K or more"):
        MoreAdvancedHeatPumpHPLib.nominal_flow_operating_point(
            pump=ConstantFlowPump(design_mass_flow_in_kg_per_second=0.333),
            return_temperature_in_celsius=40.0,
            lift_in_kelvin=-1.0,
            minimal_thermal_power_in_watt=1800.0,
            time_on_heating_in_seconds=600.0,
            seconds_per_timestep=60,
        )


@pytest.mark.base
@pytest.mark.parametrize(
    "position", [PositionHotWaterStorageInSystemSetup.SERIES, PositionHotWaterStorageInSystemSetup.PARALLEL]
)
@pytest.mark.parametrize("mass_flow_in_kg_per_s", [-0.333, 0.0, float("nan")])
def test_a_nominal_mass_flow_that_is_not_positive_is_refused_when_the_heat_pump_is_built(
    position: PositionHotWaterStorageInSystemSetup, mass_flow_in_kg_per_s: float
) -> None:
    """Catches a flow of 0 that leaves the machine without a circuit, or a negative one that fails only in a step.

    Every arrangement heats the nominal flow, so the parallel one refuses it as the series one does.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.set_thermal_output_power_in_watt = 10000.0
    config.heating_rod_rated_electrical_power_in_watt = 9000.0
    config.compressor_control = CompressorControl.INVERTER
    config.minimum_thermal_output_power_in_watt = 1800.0
    config.heating_reference_temperature_in_celsius = -7.0
    config.massflow_nominal_secondary_side_in_kg_per_s = mass_flow_in_kg_per_s
    config.position_hot_water_storage_in_system = position
    with pytest.raises(
        ValueError,
        match=rf"massflow_nominal_secondary_side_in_kg_per_s must be a finite mass flow above 0 kg/s, "
        rf"got {mass_flow_in_kg_per_s!r} kg/s",
    ):
        MoreAdvancedHeatPumpHPLib(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60))


@pytest.mark.base
@pytest.mark.parametrize("field_name", ["minimum_running_time_in_seconds", "minimum_idle_time_in_seconds"])
@pytest.mark.parametrize("seconds", [-900, float("nan"), float("inf")])
def test_a_minimum_time_that_is_negative_or_not_finite_is_refused_when_the_heat_pump_is_built(
    field_name: str, seconds: float
) -> None:
    """Catches a negative minimum time that would mean no minimum in cycling mode without a word."""
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.set_thermal_output_power_in_watt = 10000.0
    config.heating_rod_rated_electrical_power_in_watt = 9000.0
    config.compressor_control = CompressorControl.INVERTER
    config.minimum_thermal_output_power_in_watt = 1800.0
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.heating_reference_temperature_in_celsius = -7.0
    setattr(config, field_name, seconds)
    with pytest.raises(ValueError, match=rf"{field_name} must be a finite time of at least 0 s, got"):
        MoreAdvancedHeatPumpHPLib(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60))


@pytest.mark.base
def test_active_cooling_books_the_heat_its_flow_draws_and_that_heat_over_the_eer() -> None:
    """Cooling at 30 °C outside from a 22.04 °C return: a negative flow heat, electricity at the Carnot EER."""
    outputs = SingleStep.step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 30.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 30.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 22.04,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 50.0,
        },
    )
    booked_power_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
    assert booked_power_in_watt < 0.0
    assert booked_power_in_watt == flow_thermal_power_in_watt(
        outputs,
        MoreAdvancedHeatPumpHPLib.MassFlowOutputSH,
        MoreAdvancedHeatPumpHPLib.TemperatureOutputSH,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSH,
    )
    assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling] == -booked_power_in_watt / outputs[
        MoreAdvancedHeatPumpHPLib.EER
    ]


@pytest.mark.base
def test_the_run_check_holds_on_an_active_cooling_step() -> None:
    """The run tests' per-step check on one cooling step, the branch no recorded twin reaches (none cools).

    The step books a negative heat, has a COP of 0 and so is no heating step, and its electricity for cooling is
    the heat drawn over its EER. The check also fails when that electricity is off, so it checks something.
    """
    outputs = SingleStep.step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 30.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 30.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 22.04,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 50.0,
        },
    )
    assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] < 0.0
    assert outputs[MoreAdvancedHeatPumpHPLib.COP] == 0.0
    steps = {field_name: [value] for field_name, value in outputs.items()}
    assert check_every_step(steps) == {"space heating": 1, "hot water": 0}
    steps[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling] = [
        outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling] * 1.01
    ]
    with pytest.raises(AssertionError, match="space heating"):
        check_every_step(steps)


@pytest.mark.base
def test_a_hot_water_outlet_above_the_maximal_supply_temperature_is_throttled() -> None:
    """A 72.04 °C return: the nominal outlet, 77.04 °C, stops at the 75 °C limit; the flow books up to it.

    The flow stays nominal, so the circuit carries ``m c (75 - 72.04)`` and the electricity is that heat over the COP.
    """
    outputs = SingleStep.step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 10.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 10.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 72.04,
        },
    )
    assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW] == 75.0
    booked_power_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW]
    assert booked_power_in_watt == flow_thermal_power_in_watt(
        outputs,
        MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW,
        MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW,
        MoreAdvancedHeatPumpHPLib.TemperatureInputDHW,
    )
    assert booked_power_in_watt == pytest.approx(
        outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW] * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 2.96,
        rel=1e-9,
    )
    assert (
        outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW]
        == booked_power_in_watt / outputs[MoreAdvancedHeatPumpHPLib.COP]
    )


@pytest.mark.base
def test_a_hot_water_outlet_above_the_controllers_set_temperature_stops_at_it() -> None:
    """With the controller's 60 °C set temperature, a 58 °C return's interpolated outlet stops at 60 °C.

    The flow stays nominal, so the circuit carries ``m c (60 - 58)`` and the electricity is that heat over the COP.
    """
    outputs = SingleStep.step(
        SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 10.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 10.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 58.0,
            MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: 60.0,
        },
    )
    assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW] == 60.0
    booked_power_in_watt = outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW]
    assert booked_power_in_watt == pytest.approx(
        outputs[MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW] * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 2.0,
        rel=1e-9,
    )
    assert (
        outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW]
        == booked_power_in_watt / outputs[MoreAdvancedHeatPumpHPLib.COP]
    )


class DhwControllerTable:

    """The transitions of the heat pump's hot-water controller with the default 40/60 °C band, a namespace.

    Each row is (state before, tank start temperature in °C, energy manager's raise in K, state after). The rows
    cover every transition of :meth:`MoreAdvancedHeatPumpHPLibControllerDHW.next_state` with the default charge end of
    2 K and the boundary values of each condition: the switch-on below 40 °C, the switch-off 2 K below 60 °C plus the
    raise, and the surplus switch-on below 58 °C while a raise is active. The heat pump reaches the 75 °C maximal
    hot-water supply, so its limit never stops a raised charge here.
    """

    #: The highest supply the heat pump reports for a raise, in °C: the default maximal hot-water supply.
    MAXIMAL_OUTLET_IN_CELSIUS = 75.0
    OFF = HeatPumpDhwState.OFF
    ON = HeatPumpDhwState.ON
    ROWS = [
        (OFF, 39.99, 0.0, ON),  # cold tank: on
        (OFF, 40.0, 0.0, OFF),  # at the minimum: no switch-on (strict)
        (OFF, 50.0, 0.0, OFF),  # inside the band: keeps off
        (ON, 50.0, 0.0, ON),  # inside the band: keeps on
        (ON, 57.99, 0.0, ON),  # just below the switch-off point
        (ON, 58.0, 0.0, OFF),  # at the switch-off point: off
        (OFF, 57.99, 10.0, ON),  # surplus switch-on just below 58 °C
        (OFF, 58.0, 10.0, OFF),  # surplus switch-on stops at 58 °C: keeps off in the raised band
        (ON, 65.0, 10.0, ON),  # charging in the raised band [58, 68)
        (ON, 67.99, 10.0, ON),  # just below the raised switch-off point
        (ON, 68.0, 10.0, OFF),  # at the raised switch-off point: off
        (ON, 61.0, 0.0, OFF),  # the raise came and went: off without it
    ]


@pytest.mark.base
@pytest.mark.parametrize(("state", "storage_temperature_in_celsius", "raise_in_kelvin", "expected"), DhwControllerTable.ROWS)
def test_the_hot_water_controller_takes_every_transition_of_its_table(
    state: HeatPumpDhwState, storage_temperature_in_celsius: float, raise_in_kelvin: float, expected: HeatPumpDhwState
) -> None:
    """A transition off its edge would start or end charges at the wrong tank temperature.

    The surplus switch-on stopping at 58 °C rather than 60 °C is the row that keeps a raise that comes and goes
    within a step from toggling the charge.
    """
    assert (
        MoreAdvancedHeatPumpHPLibControllerDHW.next_state(
            state=state,
            storage_temperature_in_celsius=storage_temperature_in_celsius,
            raise_in_kelvin=raise_in_kelvin,
            minimum_temperature_in_celsius=40.0,
            maximum_temperature_in_celsius=60.0,
            charge_end_below_target_in_kelvin=MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard(
                "HeatPumpControllerDHW"
            ).charge_end_below_target_in_kelvin,
            maximal_outlet_temperature_in_celsius=DhwControllerTable.MAXIMAL_OUTLET_IN_CELSIUS,
        )
        == expected
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("state", "storage_temperature_in_celsius", "raise_in_kelvin", "expected"),
    [
        (HeatPumpDhwState.ON, 57.0, 0.0, HeatPumpDhwState.OFF),  # switch-off 3 K below 60 °C, not 2 K
        (HeatPumpDhwState.OFF, 57.5, 10.0, HeatPumpDhwState.OFF),  # surplus switch-on stops 3 K below 60 °C
    ],
)
def test_the_hot_water_controller_ends_a_charge_at_its_configured_distance_below_the_target(
    state: HeatPumpDhwState, storage_temperature_in_celsius: float, raise_in_kelvin: float, expected: HeatPumpDhwState
) -> None:
    """With a 3 K charge end, the switch-off and the surplus switch-on both sit at 57 °C, not the default's 58 °C.

    The table above runs the default 2 K only, so a 2 K written into
    :meth:`MoreAdvancedHeatPumpHPLibControllerDHW.next_state` in place of its argument would pass it; each row here
    sits between 57 and 58 °C, where the two disagree.
    """
    assert (
        MoreAdvancedHeatPumpHPLibControllerDHW.next_state(
            state=state,
            storage_temperature_in_celsius=storage_temperature_in_celsius,
            raise_in_kelvin=raise_in_kelvin,
            minimum_temperature_in_celsius=40.0,
            maximum_temperature_in_celsius=60.0,
            charge_end_below_target_in_kelvin=3.0,
            maximal_outlet_temperature_in_celsius=DhwControllerTable.MAXIMAL_OUTLET_IN_CELSIUS,
        )
        == expected
    )


@pytest.mark.base
def test_the_hot_water_charge_ends_two_kelvin_below_its_target_by_default() -> None:
    """A charge that runs on to within 0.5 K of its capped supply empties the space-heating buffer.

    The heat pump's hot-water supply is capped at the target, so the tank's last kelvins come at a power falling
    towards zero (3.0, 1.5 and 0.9 kW in the last steps at 900 s) while space heating waits. The owner decided on
    2026-10-21 (hisim-room-air-dhw-dip-a5by) that the charge ends 2 K below the target, as a configuration field.
    """
    config = MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard("HeatPumpControllerDHW")
    assert config.charge_end_below_target_in_kelvin == 2.0


@pytest.mark.base
@pytest.mark.parametrize("charge_end_below_target_in_kelvin", [0.0, -1.0, 20.0, 25.0, float("nan"), float("inf")])
def test_a_charge_end_outside_the_band_is_refused(charge_end_below_target_in_kelvin: float) -> None:
    """A charge end of 0 K never ends a charge against the capped supply, one at or beyond the band ends it at once."""
    with pytest.raises(ValueError, match="charge_end_below_target_in_kelvin"):
        MoreAdvancedHeatPumpHPLibControllerDHWConfig(
            component_id=ComponentID(name="HeatPumpControllerDHW"),
            charge_end_below_target_in_kelvin=charge_end_below_target_in_kelvin,
        )


def dhw_controller_with_fake_inputs() -> Tuple[MoreAdvancedHeatPumpHPLibControllerDHW, cp.SingleTimeStepValues, Dict[str, cp.ComponentOutput]]:
    """Return a default hot-water controller whose inputs read fake outputs, the step values and the fakes by name."""
    controller = MoreAdvancedHeatPumpHPLibControllerDHW(
        my_simulation_parameters=SimulationParameters.one_day_only(2021, 60),
        config=MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard("HeatPumpControllerDHW"),
    )
    fakes: Dict[str, cp.ComponentOutput] = {}
    for component_input in controller.inputs:
        fake = cp.ComponentOutput(
            "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
        )
        component_input.source_output = fake
        fakes[component_input.field_name] = fake
    fft.add_global_index_of_components([*fakes.values(), controller])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes.values(), controller]))
    return controller, stsv, fakes


@pytest.mark.base
@pytest.mark.parametrize(
    ("start_temperature_in_celsius", "raise_in_kelvin", "expected_state", "expected_set_temperature_in_celsius"),
    [(57.9, 0.0, HeatPumpDhwState.ON, 60.0), (58.0, 0.0, HeatPumpDhwState.OFF, 60.0), (67.9, 10.0, HeatPumpDhwState.ON, 70.0), (68.0, 10.0, HeatPumpDhwState.OFF, 70.0)],
)
def test_the_hot_water_charge_ends_two_kelvin_below_the_set_temperature(
    start_temperature_in_celsius: float,
    raise_in_kelvin: float,
    expected_state: HeatPumpDhwState,
    expected_set_temperature_in_celsius: float,
) -> None:
    """A charge that ended only above the set temperature would never end, since the supply is capped at it.

    The controller publishes the set temperature it decides on, ``t_max`` plus the raise, and the state as the
    heat pump's hot-water signal.
    """
    controller, stsv, fakes = dhw_controller_with_fake_inputs()
    stsv.set_output_value(
        fakes[MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage], start_temperature_in_celsius
    )
    stsv.set_output_value(fakes[MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier], raise_in_kelvin)
    stsv.set_output_value(
        fakes[MoreAdvancedHeatPumpHPLibControllerDHW.MaximalOutletTemperatureForDHWInCelsius],
        DhwControllerTable.MAXIMAL_OUTLET_IN_CELSIUS,
    )
    controller.state_at_step_start = controller.state_at_step_start._replace(charge=HeatPumpDhwState.ON)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    assert controller.state_of_last_free_pass.charge == expected_state
    assert stsv.values[controller.state_dhw_channel.global_index] == expected_state.value
    assert (
        stsv.values[controller.supply_temperature_set_for_dhw_in_celsius_channel.global_index]
        == expected_set_temperature_in_celsius
    )


@pytest.mark.base
def test_a_charge_one_pass_asks_for_does_not_last_into_the_next_pass_of_the_step() -> None:
    """Catches a pass that decides from the pass before it instead of from the start of the step (4g9.24).

    The first pass of a run reads the tank's zeroed output, 0 °C, and asks for a charge; the next pass reads the
    tank's 50 °C, inside the 40/60 °C band, and must keep the state the step started from, off. Before, the controller
    decided from the pass before, so the charge latched for the step and, with the pass memory, for the day.
    """
    controller, stsv, fakes = dhw_controller_with_fake_inputs()
    storage_fake = fakes[MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage]
    stsv.set_output_value(storage_fake, 0.0)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    assert stsv.values[controller.state_dhw_channel.global_index] == HeatPumpDhwState.ON.value
    stsv.set_output_value(storage_fake, 50.0)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    assert controller.state_of_last_free_pass.charge == HeatPumpDhwState.OFF
    assert stsv.values[controller.state_dhw_channel.global_index] == HeatPumpDhwState.OFF.value


@pytest.mark.base
def test_a_raise_that_comes_and_goes_within_a_step_decides_each_pass_from_the_start_of_the_step() -> None:
    """Catches a surplus charge that one raised pass latches for the rest of the step (4g9.24).

    A tank at 50 °C, inside the band and off at the start of the step: a pass with the energy manager's 10 K raise asks
    for a charge, a later pass without the raise keeps the start of the step's off. A forced pass then holds the last
    unforced pass, which is what the step commits.
    """
    controller, stsv, fakes = dhw_controller_with_fake_inputs()
    stsv.set_output_value(fakes[MoreAdvancedHeatPumpHPLibControllerDHW.WaterTemperatureInputFromDHWStorage], 50.0)
    raise_fake = fakes[MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier]
    charges = []
    for raise_in_kelvin in (10.0, 0.0):
        stsv.set_output_value(raise_fake, raise_in_kelvin)
        controller.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
        charges.append(controller.state_of_last_free_pass.charge)
    assert charges == [HeatPumpDhwState.ON, HeatPumpDhwState.OFF]
    stsv.set_output_value(raise_fake, 10.0)
    controller.i_simulate(timestep=0, stsv=stsv, force_convergence=True)
    assert stsv.values[controller.state_dhw_channel.global_index] == HeatPumpDhwState.OFF.value
    controller.i_save_state()
    assert controller.state_at_step_start.charge == HeatPumpDhwState.OFF


@pytest.mark.base
def test_passive_cooling_books_the_heat_its_flow_draws_and_only_the_brine_pump_s_electricity() -> None:
    """Passive cooling through the brine runs no compressor; booking compressor electricity or another heat would fail.

    A 25 °C return cooled towards a 20 °C set temperature at the nominal 0.333 kg/s: the circuit draws
    ``0.333 * 4180 * 5`` W, its supply is 20 °C, and only the brine pump's 100 W is electricity. Entering
    cooling from off counts as a start of the machine, but its compressor stays off, so the step books no start-up
    loss: a passive-cooling start is no compressor start.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.set_thermal_output_power_in_watt = 10000.0
    config.heating_rod_rated_electrical_power_in_watt = 9000.0
    config.compressor_control = CompressorControl.INVERTER
    config.heating_reference_temperature_in_celsius = -7.0
    config.flow_temperature_in_celsius = 35.0
    config.cycling_mode = False
    config.minimum_thermal_output_power_in_watt = 1500.0
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.group_id = 2
    config.fluid_primary_side = "brine"
    config.specific_heat_capacity_of_primary_fluid = 3800.0
    config.electrical_input_power_brine_pump_in_watt = 100.0
    config.passive_cooling_with_brine = True
    heat_pump = MoreAdvancedHeatPumpHPLib(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60))
    outputs = SingleStep.step(
        heat_pump,
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: -1,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 10.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 28.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 25.0,
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 20.0,
        },
    )
    assert outputs[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == pytest.approx(20.0, abs=1e-12)
    assert outputs[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(-0.333 * 4180.0 * 5.0, rel=1e-12)
    assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal] == 100.0
    assert outputs[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 1
    assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] == 0.0
    assert outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt] == 0.0
    assert heat_pump.state.start_up_loss.created.total_in_joule == 0.0
    assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling] == 0.0
    assert outputs[MoreAdvancedHeatPumpHPLib.COP] == 0.0

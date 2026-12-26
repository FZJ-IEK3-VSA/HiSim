"""Space-heating L1 controller release of the backup heating rod on a sustained capacity shortfall.

Under design C outlet control (roadmap/heat_pump_modulation_spec.md §9, D11 amendment of 2026-12-26; beads
hisim-heat-pump-rod-release-12c3 and hisim-heat-pump-model-rework-fpqz.8), the backup heating rod covers a capacity
shortfall below the compressor's maximal outlet only when the L1 space-heating controller releases it via
``BackupRodReleased`` (0 or 1).

These tests verify:
- the pure shortfall timer (:func:`next_backup_rod_release`) accumulates elapsed seconds across steps while heating on
  the unraised need below the unraised switch-on point, waits for ``heat_pump_minimum_running_time_in_seconds``
  (strictly positive prior shortfall time so a coarse step never fires on step 0), and resets cleanly at recovery,
  switch-off or hot-water priority;
- the L1 space-heating controller never releases the rod on a PV-surplus raise or on a cold return after a hot-water
  charge, does not double-count repeated passes inside one step, and preserves the timer across save/restore and forced
  convergence;
- :meth:`BackupHeatingRod.heating` and :class:`MoreAdvancedHeatPumpHPLib` cover the part-load-scaled unraised shortfall
  ``Q_unraised - Q_compressor`` up to the rod's rated power when released, never cover a PV raise, keep outlet-limit
  behaviour intact, wire ``BackupRodReleased`` by default as an optional input, and book heat and electricity on their
  declared ports;
- an undersized heat pump with a parallel buffer holds room comfort with the rod's help at both 60 s and 900 s while
  closing the energy balance.
"""

import math
from pathlib import Path
from typing import ClassVar, Dict, List, Tuple

import pytest
import yaml

from hisim import component as cp, hydronics, loadtypes as lt
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod, BackupRodReleaseState, RodHeatingCircuit, next_backup_rod_release
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpMode, OperatingTrack
from hisim.config import ComponentID, SizingContext
from hisim.energy_system.assemblies.twins import metered_directly_shape
from hisim.energy_system.executor import run_energy_system
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from hisim.loadtypes import HeatDistributionSystemType
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_heat_pump_flow_booking import SingleStep


def _build_controller_harness(
    *,
    seconds_per_timestep: int = 60,
    minimum_running_time_in_seconds: float = 600.0,
    wire_actual_ratio: bool = True,
) -> Tuple[
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    cp.SingleTimeStepValues,
    Dict[str, cp.ComponentOutput],
]:
    """Build a space-heating controller wired to fake inputs for deterministic multi-step tests."""
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("ControllerSH").resolve(
        SizingContext(
            set_heating_temperature_in_celsius=20.0,
            heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            storage_heat_capacity_in_joule_per_kelvin=1_600_000.0,
            minimum_running_time_in_seconds=minimum_running_time_in_seconds,
            minimum_idle_time_in_seconds=600.0,
        )
    )
    controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep),
        config=config,
    )
    fakes: Dict[str, cp.ComponentOutput] = {}
    for component_input in controller.inputs:
        if not wire_actual_ratio and component_input.field_name == controller.ActualPartLoadRatioSh:
            component_input.source_output = None
            continue
        fake = cp.ComponentOutput(
            "Fake",
            component_input.field_name,
            component_input.loadtype,
            component_input.unit,
            component_id=ComponentID("Fake"),
        )
        component_input.source_output = fake
        fakes[component_input.field_name] = fake
    fft.add_global_index_of_components([*fakes.values(), controller])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes.values(), controller]))
    return controller, stsv, fakes


def _step_controller(
    controller: MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    stsv: cp.SingleTimeStepValues,
    fakes: Dict[str, cp.ComponentOutput],
    *,
    timestep: int,
    buffer_start_in_celsius: float,
    supply_set_in_celsius: float = 35.0,
    ems_raise_in_kelvin: float = 0.0,
    heating_season: float = 1.0,
    actual_ratio: float = 1.0,
    maximal_supply_in_celsius: float = 75.0,
    commit: bool = True,
    force_convergence: bool = False,
) -> Dict[str, float]:
    """Write controller inputs, run one pass (and optionally commit state), and return outputs by field name."""
    values: Dict[str, float] = {
        controller.WaterTemperatureInput: buffer_start_in_celsius,
        controller.SpaceHeatingSupplyTemperatureSetInCelsius: supply_set_in_celsius,
        controller.MaximalSpaceHeatingSupplyTemperatureInCelsius: maximal_supply_in_celsius,
        controller.HeatingSeason: heating_season,
        controller.CondensationFloorTemperatureInCelsius: 19.0,
        controller.DailyAverageOutsideTemperature: 0.0,
        controller.SimpleHotWaterStorageTemperatureModifier: ems_raise_in_kelvin,
        controller.ActualPartLoadRatioSh: actual_ratio,
        controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: buffer_start_in_celsius,
        controller.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: buffer_start_in_celsius - 1.0,
        controller.ElectricalPowerTargetFromEnergyManagerInWatt: 0.0,
        controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt: 2000.0,
    }
    for field_name, fake in fakes.items():
        stsv.set_output_value(fake, values.get(field_name, 0.0))
    controller.i_simulate(timestep=timestep, stsv=stsv, force_convergence=force_convergence)
    if commit:
        controller.i_save_state()
    return {output.field_name: stsv.values[output.global_index] for output in controller.outputs}


def _step_heat_pump_with_unwired_release(
    heat_pump: MoreAdvancedHeatPumpHPLib, values: Dict[str, float]
) -> Dict[str, float]:
    """Step ``heat_pump`` with ``BackupRodReleased`` left disconnected (``source_output = None``)."""
    full_values = {
        MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 1.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: values.get(
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH, 0.0
        ),
        MoreAdvancedHeatPumpHPLib.CoolingTargetTemperatureInCelsius: values.get(
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH, 0.0
        ),
        MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
        **values,
    }
    outdoor_fields = (
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient,
        MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius,
    )
    outdoor_in_celsius = next((full_values[field] for field in outdoor_fields if field in full_values), 0.0)
    for field in outdoor_fields:
        full_values.setdefault(field, outdoor_in_celsius)
    fakes: List[cp.ComponentOutput] = []
    for component_input in heat_pump.inputs:
        if component_input.field_name == MoreAdvancedHeatPumpHPLib.BackupRodReleased:
            component_input.source_output = None
            continue
        fake = cp.ComponentOutput(
            "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
        )
        component_input.source_output = fake
        fakes.append(fake)
    fft.add_global_index_of_components([*fakes, heat_pump])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, heat_pump]))
    for fake in fakes:
        stsv.values[fake.global_index] = full_values.get(fake.field_name, 0.0)
    heat_pump.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    return {output.field_name: stsv.values[output.global_index] for output in heat_pump.outputs}


@pytest.mark.base
class TestNextBackupRodRelease:
    """Pure state-machine tests of :func:`next_backup_rod_release`."""

    @pytest.mark.parametrize(("seconds_per_timestep", "steps_before_release"), [(60, 10), (300, 2), (600, 1)])
    def test_timer_waits_for_minimum_running_time_across_step_lengths(
        self, seconds_per_timestep: int, steps_before_release: int
    ) -> None:
        """At 60, 300 and 600 s with a 600 s minimum running time, release fires on the first step beyond 600 s."""
        state = BackupRodReleaseState(shortfall_time_in_seconds=0.0, backup_rod_released=False)
        for step_index in range(steps_before_release):
            state = next_backup_rod_release(
                shortfall_time_in_seconds=state.shortfall_time_in_seconds,
                backup_rod_released=state.backup_rod_released,
                heating_without_raise=True,
                heat_pump_heating_space=True,
                water_temperature_in_celsius=32.0,
                unraised_switch_on_in_celsius=35.0,
                minimum_running_time_in_seconds=600.0,
                seconds_per_timestep=float(seconds_per_timestep),
            )
            assert state.backup_rod_released is False
            assert state.shortfall_time_in_seconds == pytest.approx((step_index + 1) * seconds_per_timestep)
        released = next_backup_rod_release(
            shortfall_time_in_seconds=state.shortfall_time_in_seconds,
            backup_rod_released=state.backup_rod_released,
            heating_without_raise=True,
            heat_pump_heating_space=True,
            water_temperature_in_celsius=32.0,
            unraised_switch_on_in_celsius=35.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=float(seconds_per_timestep),
        )
        assert released.backup_rod_released is True
        assert released.shortfall_time_in_seconds == pytest.approx(600.0 + seconds_per_timestep)

    def test_coarse_step_does_not_fire_on_step_zero_and_releases_only_if_shortfall_persists(self) -> None:
        """At 900 s with a 600 s minimum running time, step 0 gives the compressor one step before releasing."""
        step_zero = next_backup_rod_release(
            shortfall_time_in_seconds=0.0,
            backup_rod_released=False,
            heating_without_raise=True,
            heat_pump_heating_space=True,
            water_temperature_in_celsius=31.0,
            unraised_switch_on_in_celsius=35.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=900.0,
        )
        assert step_zero == BackupRodReleaseState(shortfall_time_in_seconds=900.0, backup_rod_released=False)
        persisted = next_backup_rod_release(
            shortfall_time_in_seconds=step_zero.shortfall_time_in_seconds,
            backup_rod_released=step_zero.backup_rod_released,
            heating_without_raise=True,
            heat_pump_heating_space=True,
            water_temperature_in_celsius=31.0,
            unraised_switch_on_in_celsius=35.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=900.0,
        )
        assert persisted == BackupRodReleaseState(shortfall_time_in_seconds=1800.0, backup_rod_released=True)
        recovered = next_backup_rod_release(
            shortfall_time_in_seconds=step_zero.shortfall_time_in_seconds,
            backup_rod_released=step_zero.backup_rod_released,
            heating_without_raise=True,
            heat_pump_heating_space=True,
            water_temperature_in_celsius=35.0,
            unraised_switch_on_in_celsius=35.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=900.0,
        )
        assert recovered == BackupRodReleaseState(shortfall_time_in_seconds=0.0, backup_rod_released=False)

    @pytest.mark.parametrize(
        ("heating_without_raise", "heat_pump_heating_space", "water_temperature_in_celsius"),
        [
            (True, True, 35.0),  # reached unraised switch-on point
            (True, True, 36.5),  # above unraised switch-on point
            (False, True, 31.0),  # heating ended or PV-only raise
            (True, False, 31.0),  # heat pump busy with DHW or idle lockout
        ],
    )
    def test_exit_condition_resets_timer_and_clears_release(
        self, heating_without_raise: bool, heat_pump_heating_space: bool, water_temperature_in_celsius: float
    ) -> None:
        """Any exit condition resets shortfall_time_in_seconds to 0 and clears backup_rod_released immediately."""
        result = next_backup_rod_release(
            shortfall_time_in_seconds=1200.0,
            backup_rod_released=True,
            heating_without_raise=heating_without_raise,
            heat_pump_heating_space=heat_pump_heating_space,
            water_temperature_in_celsius=water_temperature_in_celsius,
            unraised_switch_on_in_celsius=35.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=60.0,
        )
        assert result == BackupRodReleaseState(shortfall_time_in_seconds=0.0, backup_rod_released=False)

    @pytest.mark.parametrize(
        ("shortfall_time_in_seconds", "minimum_running_time_in_seconds", "seconds_per_timestep"),
        [(-1.0, 600.0, 60.0), (math.nan, 600.0, 60.0), (0.0, -10.0, 60.0), (0.0, 600.0, 0.0), (0.0, 600.0, -60.0)],
    )
    def test_invalid_durations_are_refused(
        self, shortfall_time_in_seconds: float, minimum_running_time_in_seconds: float, seconds_per_timestep: float
    ) -> None:
        """Catches negative, zero or non-finite timer durations."""
        with pytest.raises(ValueError):
            next_backup_rod_release(
                shortfall_time_in_seconds=shortfall_time_in_seconds,
                backup_rod_released=False,
                heating_without_raise=True,
                heat_pump_heating_space=True,
                water_temperature_in_celsius=32.0,
                unraised_switch_on_in_celsius=35.0,
                minimum_running_time_in_seconds=minimum_running_time_in_seconds,
                seconds_per_timestep=seconds_per_timestep,
            )


@pytest.mark.base
class TestControllerBackupRodReleaseSignal:
    """End-to-end state-machine tests of ``BackupRodReleased`` on the space-heating L1 controller."""

    def test_pv_raise_never_releases_the_backup_rod(self) -> None:
        """With a +10 K PV raise, buffer at 38 °C sits below raised switch-on (45 °C) but above unraised (35 °C)."""
        controller, stsv, fakes = _build_controller_harness(seconds_per_timestep=60)
        for step_index in range(20):
            outputs = _step_controller(
                controller,
                stsv,
                fakes,
                timestep=step_index,
                buffer_start_in_celsius=38.0,
                supply_set_in_celsius=35.0,
                ems_raise_in_kelvin=10.0,
            )
            assert outputs[controller.State_SH] == HeatPumpSpaceHeatingMode.HEATING.value
            assert outputs[controller.BackupRodReleased] == 0.0
            assert controller.state_at_step_start.shortfall_time_in_seconds == 0.0

    @pytest.mark.parametrize(("seconds_per_timestep", "dhw_steps", "recovery_steps"), [(60, 20, 8), (900, 2, 1)])
    def test_cold_return_after_dhw_charge_never_falsely_releases_the_rod(
        self, seconds_per_timestep: int, dhw_steps: int, recovery_steps: int
    ) -> None:
        """During DHW priority (ActualPartLoadRatioSh=0) the timer stays 0, so post-DHW recovery never fires the rod."""
        controller, stsv, fakes = _build_controller_harness(seconds_per_timestep=seconds_per_timestep)
        timestep = 0
        # Buffer cools below 35 °C while the heat pump charges DHW (ActualPartLoadRatioSh = 0).
        for _ in range(dhw_steps):
            outputs = _step_controller(
                controller, stsv, fakes, timestep=timestep, buffer_start_in_celsius=30.0, actual_ratio=0.0
            )
            assert outputs[controller.BackupRodReleased] == 0.0
            assert controller.state_at_step_start.shortfall_time_in_seconds == 0.0
            timestep += 1
        # Space heating resumes and recovers the cold buffer within the minimum running time (60 s) or 1 step (900 s).
        for _ in range(recovery_steps):
            outputs = _step_controller(
                controller, stsv, fakes, timestep=timestep, buffer_start_in_celsius=31.0, actual_ratio=1.0
            )
            assert outputs[controller.BackupRodReleased] == 0.0
            timestep += 1
        # Buffer reaches unraised switch-on (35 °C): timer resets to 0 cleanly.
        recovered = _step_controller(
            controller, stsv, fakes, timestep=timestep, buffer_start_in_celsius=35.2, actual_ratio=1.0
        )
        assert recovered[controller.BackupRodReleased] == 0.0
        assert controller.state_at_step_start.shortfall_time_in_seconds == 0.0

    def test_repeated_passes_do_not_double_count_timer_and_save_restore_preserves_state(self) -> None:
        """Five convergence passes within one 60 s step advance the timer by 60 s once, never 300 s."""
        controller, stsv, fakes = _build_controller_harness(seconds_per_timestep=60)
        for _ in range(5):
            outputs = _step_controller(
                controller, stsv, fakes, timestep=0, buffer_start_in_celsius=32.0, commit=False
            )
            assert outputs[controller.BackupRodReleased] == 0.0
            assert controller.state_of_last_free_pass.shortfall_time_in_seconds == pytest.approx(60.0)
            assert controller.state_at_step_start.shortfall_time_in_seconds == 0.0
        forced = _step_controller(
            controller, stsv, fakes, timestep=0, buffer_start_in_celsius=32.0, commit=False, force_convergence=True
        )
        assert forced[controller.BackupRodReleased] == 0.0
        controller.i_restore_state()
        assert controller.state_at_step_start.shortfall_time_in_seconds == 0.0
        controller.i_save_state()
        assert controller.state_at_step_start.shortfall_time_in_seconds == pytest.approx(60.0)

    def test_controller_releases_after_sustained_shortfall_and_clears_on_recovery(self) -> None:
        """Full 60 s sequence: 10 steps below unraised switch-on stay 0, step 11 releases, recovery clears to 0."""
        controller, stsv, fakes = _build_controller_harness(seconds_per_timestep=60)
        for step_index in range(10):
            outputs = _step_controller(controller, stsv, fakes, timestep=step_index, buffer_start_in_celsius=32.0)
            assert outputs[controller.BackupRodReleased] == 0.0
        released = _step_controller(controller, stsv, fakes, timestep=10, buffer_start_in_celsius=32.0)
        assert released[controller.BackupRodReleased] == 1.0
        still_released = _step_controller(controller, stsv, fakes, timestep=11, buffer_start_in_celsius=34.9)
        assert still_released[controller.BackupRodReleased] == 1.0
        cleared = _step_controller(controller, stsv, fakes, timestep=12, buffer_start_in_celsius=35.0)
        assert cleared[controller.BackupRodReleased] == 0.0
        assert controller.state_at_step_start.shortfall_time_in_seconds == 0.0


@pytest.mark.base
class TestBackupRodShortfallExecution:
    """Shortfall execution in :class:`BackupHeatingRod` and :class:`MoreAdvancedHeatPumpHPLib`."""

    #: 0.4 kg/s * 4180 J/(kg K) = 1672 W/K; a 5 K lift from 60 °C to 65 °C asks for 8360 W.
    HEAT_PER_KELVIN_IN_WATT_PER_KELVIN: ClassVar[float] = 0.4 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K

    def test_released_rod_covers_capacity_shortfall_up_to_its_rated_power(self) -> None:
        """8360 W request on a 6 kW compressor: released rod adds 2360 W to hit 65 °C; a 1 kW rod caps at 1000 W."""
        circuit = RodHeatingCircuit(
            part_load_ratio=1.0,
            mass_flow_in_kg_per_second=0.4,
            return_temperature_in_celsius=60.0,
            required_outlet_temperature_in_celsius=65.0,
            required_outlet_temperature_without_raise_in_celsius=65.0,
        )
        unreleased = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            circuit,
            compressor_thermal_capacity_in_watt=6000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.5,
            capacity_shortfall_released=False,
        )
        released = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            circuit,
            compressor_thermal_capacity_in_watt=6000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.5,
            capacity_shortfall_released=True,
        )
        capped = BackupHeatingRod(rated_electrical_power_in_watt=1000.0).heating(
            circuit,
            compressor_thermal_capacity_in_watt=6000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.5,
            capacity_shortfall_released=True,
        )
        assert unreleased.heating_rod_electrical_power_in_watt == 0.0
        assert released.compressor_thermal_power_in_watt == pytest.approx(6000.0)
        assert released.heating_rod_electrical_power_in_watt == pytest.approx(2360.0)
        assert released.outlet_temperature_in_celsius == pytest.approx(65.0)
        assert capped.heating_rod_electrical_power_in_watt == pytest.approx(1000.0)
        assert capped.thermal_power_in_watt == pytest.approx(7000.0)
        assert capped.outlet_temperature_in_celsius == pytest.approx(60.0 + 7000.0 / self.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN)

    def test_released_rod_scales_with_part_load_ratio_and_prefers_compressor(self) -> None:
        """At part_load_ratio=0.5, the compressor covers up to its step capacity before any COP-1 rod heat is added."""
        # 0.5 * 8360 W = 4180 W <= 6000 W capacity -> compressor alone, 0 W rod.
        covered_by_compressor = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            RodHeatingCircuit(
                part_load_ratio=0.5,
                mass_flow_in_kg_per_second=0.4,
                return_temperature_in_celsius=60.0,
                required_outlet_temperature_in_celsius=65.0,
                required_outlet_temperature_without_raise_in_celsius=65.0,
            ),
            compressor_thermal_capacity_in_watt=6000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.5,
            capacity_shortfall_released=True,
        )
        assert covered_by_compressor.heating_rod_electrical_power_in_watt == 0.0
        assert covered_by_compressor.compressor_thermal_power_in_watt == pytest.approx(4180.0)
        # 0.5 * (1672 * 10 K) = 8360 W > 6000 W capacity -> compressor 6000 W, rod 2360 W.
        exceeds_compressor = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            RodHeatingCircuit(
                part_load_ratio=0.5,
                mass_flow_in_kg_per_second=0.4,
                return_temperature_in_celsius=55.0,
                required_outlet_temperature_in_celsius=65.0,
                required_outlet_temperature_without_raise_in_celsius=65.0,
            ),
            compressor_thermal_capacity_in_watt=6000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.5,
            capacity_shortfall_released=True,
        )
        assert exceeds_compressor.compressor_thermal_power_in_watt == pytest.approx(6000.0)
        assert exceeds_compressor.heating_rod_electrical_power_in_watt == pytest.approx(2360.0)
        assert exceeds_compressor.outlet_temperature_in_celsius == pytest.approx(65.0)

    def test_released_rod_never_covers_pv_raise_and_combines_cleanly_with_outlet_limit(self) -> None:
        """Even when released, the rod lifts only to the unraised outlet and never double-counts outlet + capacity."""
        # Raised 68 °C (13376 W), unraised 63 °C (5016 W), compressor 6 kW -> compressor exceeds unraised, rod = 0 W.
        pv_covered = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            RodHeatingCircuit(
                part_load_ratio=1.0,
                mass_flow_in_kg_per_second=0.4,
                return_temperature_in_celsius=60.0,
                required_outlet_temperature_in_celsius=68.0,
                required_outlet_temperature_without_raise_in_celsius=63.0,
            ),
            compressor_thermal_capacity_in_watt=6000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.5,
            capacity_shortfall_released=True,
        )
        assert pv_covered.heating_rod_electrical_power_in_watt == 0.0
        # Raised 68 °C, unraised 65 °C (8360 W), compressor 6 kW -> rod lifts only to unraised 65 °C (2360 W).
        pv_shortfall = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            RodHeatingCircuit(
                part_load_ratio=1.0,
                mass_flow_in_kg_per_second=0.4,
                return_temperature_in_celsius=60.0,
                required_outlet_temperature_in_celsius=68.0,
                required_outlet_temperature_without_raise_in_celsius=65.0,
            ),
            compressor_thermal_capacity_in_watt=6000.0,
            compressor_maximal_outlet_temperature_in_celsius=75.0,
            compressor_cop=2.5,
            capacity_shortfall_released=True,
        )
        assert pv_shortfall.heating_rod_electrical_power_in_watt == pytest.approx(2360.0)
        assert pv_shortfall.outlet_temperature_in_celsius == pytest.approx(65.0)
        # Combined capacity shortfall (2 kW compressor) and 62 °C outlet limit for 65 °C unraised (8360 W): 6360 W rod.
        combined = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
            RodHeatingCircuit(
                part_load_ratio=1.0,
                mass_flow_in_kg_per_second=0.4,
                return_temperature_in_celsius=60.0,
                required_outlet_temperature_in_celsius=65.0,
                required_outlet_temperature_without_raise_in_celsius=65.0,
            ),
            compressor_thermal_capacity_in_watt=2000.0,
            compressor_maximal_outlet_temperature_in_celsius=62.0,
            compressor_cop=2.5,
            capacity_shortfall_released=True,
        )
        assert combined.compressor_thermal_power_in_watt == pytest.approx(2000.0)
        assert combined.heating_rod_electrical_power_in_watt == pytest.approx(6360.0)
        assert combined.outlet_temperature_in_celsius == pytest.approx(65.0)

    def test_heat_pump_wires_backup_rod_released_by_default_and_keeps_it_optional(self) -> None:
        """``BackupRodReleased`` is wired by default from the SH controller and safely defaults to 0 when unwired."""
        heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        connections = heat_pump.get_default_connections_from_heat_pump_controller_space_heating()
        assert (
            MoreAdvancedHeatPumpHPLib.BackupRodReleased,
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname(),
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.BackupRodReleased,
        ) in [(c.target_input_name, c.source_class_name, c.source_output_name) for c in connections]
        release_input = next(
            component_input
            for component_input in heat_pump.inputs
            if component_input.field_name == MoreAdvancedHeatPumpHPLib.BackupRodReleased
        )
        assert not release_input.is_mandatory
        unwired = _step_heat_pump_with_unwired_release(
            heat_pump,
            {
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: -7.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: -7.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 25.0,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 45.0,
            },
        )
        assert unwired[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod] == 0.0

    def test_heat_pump_step_books_released_shortfall_rod_heat_and_electricity_on_ports(self) -> None:
        """With BackupRodReleased=1, the heat pump adds the shortfall up to rod rating and closes flow & power booking."""
        hp = MoreAdvancedHeatPumpHPLib
        base_inputs = {
            hp.OnOffSwitchSH: 1,
            hp.TemperatureInputPrimary: -7.0,
            hp.TemperatureAmbient: -7.0,
            hp.TemperatureInputSecondarySH: 28.0,
            hp.SetHeatingTemperatureSH: 40.0,
            hp.TemperatureInputSecondaryDHW: 45.0,
            hp.RequestedPartLoadRatioSh: 1.0,
        }
        hp_off = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        hp_off.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, 10**6)
        off_outputs = SingleStep.step(hp_off, {**base_inputs, hp.BackupRodReleased: 0.0})
        hp_on = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
        hp_on.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, 10**6)
        on_outputs = SingleStep.step(hp_on, {**base_inputs, hp.BackupRodReleased: 1.0})
        assert off_outputs[hp.ElectricalInputPowerHeatingRod] == 0.0
        rod_in_watt = on_outputs[hp.ElectricalInputPowerHeatingRod]
        assert rod_in_watt > 0.0
        assert on_outputs[hp.TemperatureOutputSH] == pytest.approx(40.0, abs=1e-6)
        carried_in_watt = hydronics.circuit_power_w(
            mass_flow_kg_per_s=on_outputs[hp.MassFlowOutputSH],
            t_supply_c=on_outputs[hp.TemperatureOutputSH],
            t_return_c=on_outputs[hp.TemperatureInputSH],
        )
        assert on_outputs[hp.ThermalOutputPowerSH] == pytest.approx(carried_in_watt, rel=1e-9)
        assert on_outputs[hp.ElectricalInputPowerTotal] == pytest.approx(
            on_outputs[hp.ElectricalInputPowerSH] + rod_in_watt, rel=1e-9
        )
        assert on_outputs[hp.ThermalPowerFromEnvironment] == pytest.approx(
            on_outputs[hp.ThermalOutputPowerSH] - on_outputs[hp.ElectricalInputPowerTotal], rel=1e-9
        )


def _run_undersized_house_week(
    work: Path, *, seconds_per_timestep: int, heating_rod_power_in_watt: float
) -> Dict[str, float]:
    """Run an undersized 4 kW heat pump with a 389 l buffer over a cold January week and return energies and comfort."""
    root = Path(__file__).resolve().parents[1]
    base_doc = metered_directly_shape(
        load_energy_system(root / "energy_systems" / "household_heatpump_building_sizer.composed.energy_system.yaml")
    )
    data = yaml.safe_load(dump_energy_system(base_doc).replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"))
    data["imports"]["heating"]["parameters"] = {
        "thermal_power_in_watt": 4000.0,
        "heating_rod_power_in_watt": heating_rod_power_in_watt,
        "buffer_volume_in_liter": 389.0,
    }
    energy_system = work / "undersized.energy_system.yaml"
    energy_system.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    parameters = work / "week.simulation.yaml"
    parameters.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-01-01T00:00:00",
                "end_date": "2021-01-08T00:00:00",
                "seconds_per_timestep": seconds_per_timestep,
                "country": "DE",
                "logging_level": 3,
                "post_processing_options": [],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    # run_energy_system runs the strict energy-balance check on every simulation and raises on any unclosed port/link.
    results = run_energy_system(
        energy_system, parameters, result_directory=str(work / "results")
    ).simulator.results_data_frame
    hours_per_step = seconds_per_timestep / 3600.0

    def column(component: str, field: str):
        matches = [name for name in results.columns if name.startswith(f"{component} - {field} [")]
        assert len(matches) == 1, (component, field, matches)
        return results[matches[0]]

    hp = "heating-HeatPump"
    indoor_air = column("Building", "TemperatureIndoorAir")
    return {
        "delivered_heat_in_kwh": float(column("HeatDistributionSystem", HeatDistribution.ThermalPowerDelivered).sum())
        * hours_per_step
        / 1000.0,
        "space_heating_electricity_in_kwh": float(column(hp, MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH).sum())
        * hours_per_step
        / 1000.0,
        "backup_rod_electricity_in_kwh": float(
            column(hp, MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod).sum()
        )
        * hours_per_step
        / 1000.0,
        "mean_room_temperature_in_celsius": float(indoor_air.mean()),
        "fifth_percentile_room_temperature_in_celsius": float(indoor_air.quantile(0.05)),
        "min_room_temperature_in_celsius": float(indoor_air.min()),
    }


@pytest.mark.extendedbase2
def test_undersized_heat_pump_with_buffer_holds_room_at_60_s_and_900_s_and_closes_balance(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """An undersized 4 kW heat pump on a 7.78 kW house releases its rod at 60 s and 900 s and holds room comfort.

    Fails without the L1 controller's capacity-shortfall release: the 0 W rod baseline underheats the room (mean
    ~19.0 °C, 5th percentile ~16.6 °C), while the released 9 kW rod restores mean indoor temperature to ~19.7-19.8 °C
    at both 60 s and 900 s with delivered heat and compressor electricity agreeing within 1 % and every energy balance
    closing cleanly.
    """
    with_rod_60 = _run_undersized_house_week(
        tmp_path_factory.mktemp("undersized_rod_60"), seconds_per_timestep=60, heating_rod_power_in_watt=9000.0
    )
    with_rod_900 = _run_undersized_house_week(
        tmp_path_factory.mktemp("undersized_rod_900"), seconds_per_timestep=900, heating_rod_power_in_watt=9000.0
    )
    no_rod_900 = _run_undersized_house_week(
        tmp_path_factory.mktemp("undersized_norod_900"), seconds_per_timestep=900, heating_rod_power_in_watt=0.0
    )
    # The rod actually releases and covers the shortfall at both 60 s and 900 s.
    assert with_rod_60["backup_rod_electricity_in_kwh"] > 20.0
    assert with_rod_900["backup_rod_electricity_in_kwh"] > 20.0
    assert no_rod_900["backup_rod_electricity_in_kwh"] == 0.0
    # Comfort is held near the 20 °C setpoint at both resolutions and clearly beats the unassisted baseline.
    assert with_rod_60["mean_room_temperature_in_celsius"] > 19.6
    assert with_rod_900["mean_room_temperature_in_celsius"] > 19.6
    assert with_rod_900["mean_room_temperature_in_celsius"] > no_rod_900["mean_room_temperature_in_celsius"] + 0.5
    assert with_rod_900["fifth_percentile_room_temperature_in_celsius"] > (
        no_rod_900["fifth_percentile_room_temperature_in_celsius"] + 1.0
    )
    # 60 s and 900 s agree within 1 % on delivered heat and compressor space-heating electricity.
    assert with_rod_900["delivered_heat_in_kwh"] == pytest.approx(with_rod_60["delivered_heat_in_kwh"], rel=0.01)
    assert with_rod_900["space_heating_electricity_in_kwh"] == pytest.approx(
        with_rod_60["space_heating_electricity_in_kwh"], rel=0.01
    )

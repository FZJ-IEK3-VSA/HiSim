"""Space-heating L1 controller release of the backup heating rod on a sustained capacity shortfall.

The heat pump holds its outlet at a set point (roadmap/heat_pump_modulation_spec.md §9 and D11), and its backup heating
rod covers a capacity shortfall below the compressor's maximal outlet only while the L1 space-heating controller
releases it via ``BackupRodReleased`` (0 or 1).

These tests verify:
- the pure shortfall timer (:func:`next_backup_rod_release`) accumulates elapsed seconds across steps while heating on
  the unraised need below the unraised switch-on point, waits for the release delay, and resets at recovery,
  switch-off or hot-water priority;
- the L1 space-heating controller never releases the rod on a PV-surplus raise, outside the heating season or within
  the delay after a hot-water charge, takes the delay from the heat pump's minimum running time, does not double-count repeated passes inside one step, and
  preserves the timer across save/restore and forced convergence;
- :meth:`BackupHeatingRod.heating` and :class:`MoreAdvancedHeatPumpHPLib` cover the part-load-scaled unraised shortfall
  ``Q_unraised - Q_compressor`` up to the rod's rated power when released, never cover a PV raise, keep outlet-limit
  behaviour intact, refuse an unwired release, and book heat and electricity on their declared ports;
- an undersized heat pump with a parallel buffer keeps the rooms much warmer with the rod's help at both 60 s and 900 s
  while closing the energy balance.
"""

import math
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
import yaml

from hisim import hydronics
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump.backup_rod import BackupRodReleaseState, next_backup_rod_release
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import OperatingTrack
from hisim.config import SizingContext
from hisim.contracts.compressor_running_time import HeatPumpMode
from hisim.energy_system.assemblies.twins import metered_directly_shape
from hisim.energy_system.executor import run_energy_system
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from hisim.loadtypes import HeatDistributionSystemType
from hisim.setup_rules.rule import SetupRuleViolation
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig
from tests.test_heat_pump_backup_rod import RodCase
from tests.test_heat_pump_flow_booking import SingleStep
from tests.test_heat_pump_outlet_control import WiredBuild


class ReleaseRig:
    """A space-heating controller on fake inputs, stepped with one buffer temperature after another."""

    def __init__(self, *, seconds_per_timestep: int = 60, minimum_running_time_in_seconds: Optional[float] = 600.0) -> None:
        """Build the controller as :meth:`unwired_controller` does and wire every input to a fake output.

        Args:
            seconds_per_timestep: The step length, in s.
            minimum_running_time_in_seconds: The heat pump's minimum running time, in s, or None where it states none.
        """
        self.controller = self.unwired_controller(
            seconds_per_timestep=seconds_per_timestep, minimum_running_time_in_seconds=minimum_running_time_in_seconds
        )
        self.stsv, self.fakes = AllInputsRig.build(self.controller)
        self.timestep = 0

    @staticmethod
    def unwired_controller(
        *, seconds_per_timestep: int = 60, minimum_running_time_in_seconds: Optional[float] = 600.0
    ) -> MoreAdvancedHeatPumpHPLibControllerSpaceHeating:
        """Return the controller of a floor-heated house with no input connected.

        Args:
            seconds_per_timestep: The step length, in s.
            minimum_running_time_in_seconds: The heat pump's minimum running time, in s, or None where it states none.

        Returns:
            The controller.
        """
        config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("ControllerSH").resolve(
            SizingContext(
                set_heating_temperature_in_celsius=20.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
                storage_heat_capacity_in_joule_per_kelvin=1_600_000.0,
                minimum_running_time_in_seconds=minimum_running_time_in_seconds,
                minimum_idle_time_in_seconds=600.0,
            )
        )
        return MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config
        )

    def step(
        self,
        *,
        buffer_start_in_celsius: float,
        ems_raise_in_kelvin: float = 0.0,
        heating_season: float = 1.0,
        actual_ratio: float = 1.0,
        commit: bool = True,
        force_convergence: bool = False,
    ) -> Dict[str, float]:
        """Run one pass at a 35 °C supply temperature (switch on below 35 °C, off above 40 °C) and return the outputs.

        Args:
            buffer_start_in_celsius: The buffer's temperature at the start of the step, in °C.
            ems_raise_in_kelvin: The energy manager's raise, in K.
            heating_season: 1 in the heating season, else 0.
            actual_ratio: The space-heating ratio the heat pump reports, 0 while it charges hot water.
            commit: Whether the pass ends its step.
            force_convergence: Whether the pass is forced.

        Returns:
            Every output of the controller by field name.
        """
        sh = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
        values = {
            sh.WaterTemperatureInput: buffer_start_in_celsius,
            sh.SpaceHeatingSupplyTemperatureSetInCelsius: 35.0,
            sh.MaximalSpaceHeatingSupplyTemperatureInCelsius: 75.0,
            sh.HeatingSeason: heating_season,
            sh.CondensationFloorTemperatureInCelsius: 19.0,
            sh.DailyAverageOutsideTemperature: 0.0,
            sh.SimpleHotWaterStorageTemperatureModifier: ems_raise_in_kelvin,
            sh.ActualPartLoadRatioSh: actual_ratio,
            sh.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: buffer_start_in_celsius,
            sh.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: buffer_start_in_celsius - 1.0,
            sh.ElectricalPowerTargetFromEnergyManagerInWatt: 0.0,
            sh.ElectricalPowerAtFullLoadSpaceHeatingInWatt: 2000.0,
            sh.DeliveredThermalPowerSpaceHeatingInWatt: 0.0,
            sh.ThermalPowerAtMinimumLoadSpaceHeatingInWatt: 0.0,
        }
        assert set(values) == set(self.fakes)
        outputs = AllInputsRig.step(
            self.controller, self.stsv, self.fakes, values, timestep=self.timestep, force_convergence=force_convergence
        )
        if commit:
            self.controller.i_save_state()
            self.timestep += 1
        return outputs

    def released(self, *, buffer_start_in_celsius: float, **step: Any) -> bool:
        """Run :meth:`step` and return whether the controller released the rod."""
        return self.step(buffer_start_in_celsius=buffer_start_in_celsius, **step)[self.controller.BackupRodReleased] == 1.0

    def shortfall_time_in_seconds(self) -> float:
        """Return the shortfall timer the last committed step left, in s."""
        return self.controller.state_at_step_start.shortfall_time_in_seconds


@pytest.mark.base
class TestNextBackupRodRelease:
    """Pure state-machine tests of :func:`next_backup_rod_release`."""

    @staticmethod
    def after(shortfall_time_in_seconds: float, **changes: Any) -> BackupRodReleaseState:
        """Return the state one 60 s pass after ``shortfall_time_in_seconds``, 3 K below switch-on with a 600 s delay."""
        arguments: Dict[str, Any] = {
            "heating_without_raise": True,
            "heat_pump_heating_space": True,
            "water_temperature_in_celsius": 32.0,
            "unraised_switch_on_in_celsius": 35.0,
            "release_delay_in_seconds": 600.0,
            "seconds_per_timestep": 60.0,
            **changes,
        }
        return next_backup_rod_release(shortfall_time_in_seconds=shortfall_time_in_seconds, **arguments)

    @pytest.mark.parametrize(
        ("seconds_per_timestep", "release_delay_in_seconds", "steps_before_release"),
        [
            (60.0, 600.0, 10),
            (300.0, 600.0, 2),
            (600.0, 600.0, 1),
            (900.0, 600.0, 1),
            (60.0, 300.0, 5),
            (900.0, 1800.0, 2),
        ],
    )
    def test_timer_waits_for_the_release_delay_across_step_lengths(
        self, seconds_per_timestep: float, release_delay_in_seconds: float, steps_before_release: int
    ) -> None:
        """The rod is released in the first step that starts at least the delay after the shortfall began."""
        lengths = {"seconds_per_timestep": seconds_per_timestep, "release_delay_in_seconds": release_delay_in_seconds}
        state = BackupRodReleaseState(shortfall_time_in_seconds=0.0, backup_rod_released=False)
        for step_index in range(steps_before_release):
            state = self.after(state.shortfall_time_in_seconds, **lengths)
            assert state == BackupRodReleaseState((step_index + 1) * seconds_per_timestep, False)
        for step_index in range(steps_before_release, steps_before_release + 3):
            state = self.after(state.shortfall_time_in_seconds, **lengths)
            assert state == BackupRodReleaseState((step_index + 1) * seconds_per_timestep, True)

    @pytest.mark.parametrize(
        "exit_condition",
        [
            {"water_temperature_in_celsius": 35.0},  # reached the unraised switch-on point
            {"water_temperature_in_celsius": 36.5},  # above it
            {"heating_without_raise": False},  # heating ended or PV-only raise
            {"heat_pump_heating_space": False},  # heat pump busy with DHW or idle lockout
        ],
        ids=["at_switch_on_point", "above_switch_on_point", "no_own_need", "no_space_heating"],
    )
    def test_exit_condition_resets_timer_and_clears_release(self, exit_condition: Dict[str, Any]) -> None:
        """Any exit condition resets the timer to 0 s and ends the release in the same step."""
        assert self.after(1200.0) == BackupRodReleaseState(1260.0, True)
        assert self.after(1200.0, **exit_condition) == BackupRodReleaseState(0.0, False)


@pytest.mark.base
class TestControllerBackupRodReleaseSignal:
    """End-to-end state-machine tests of ``BackupRodReleased`` on the space-heating L1 controller."""

    @pytest.mark.parametrize("steps_on_the_own_need", [0, 5])
    def test_pv_raise_never_releases_the_backup_rod(self, steps_on_the_own_need: int) -> None:
        """With a +10 K PV raise, a buffer at 38 °C sits below the raised switch-on (45 °C) but above the unraised (35 °C).

        With ``steps_on_the_own_need`` the controller first heats a 32 °C buffer on its own need, so it still heats on
        that need at 38 °C, inside the unraised 35 to 40 °C band: the timer must measure against the unraised point.
        """
        rig = ReleaseRig()
        for _ in range(steps_on_the_own_need):
            assert not rig.released(buffer_start_in_celsius=32.0)
        for _ in range(20):
            outputs = rig.step(buffer_start_in_celsius=38.0, ems_raise_in_kelvin=10.0)
            assert outputs[rig.controller.State_SH] == HeatPumpSpaceHeatingMode.HEATING.value
            assert outputs[rig.controller.BackupRodReleased] == 0.0
            assert rig.shortfall_time_in_seconds() == 0.0

    @pytest.mark.parametrize(("seconds_per_timestep", "steps_within_the_delay"), [(60, 10), (900, 1)])
    def test_after_a_hot_water_charge_the_compressor_has_the_delay_for_itself(
        self, seconds_per_timestep: int, steps_within_the_delay: int
    ) -> None:
        """A hot-water charge holds the timer at 0; the cold buffer it leaves gets the rod only after the delay.

        Catches a timer that runs on through the charge, which would release the rod on the first cold return.
        """
        rig = ReleaseRig(seconds_per_timestep=seconds_per_timestep)
        for _ in range(20):
            assert not rig.released(buffer_start_in_celsius=30.0, actual_ratio=0.0)
            assert rig.shortfall_time_in_seconds() == 0.0
        for _ in range(steps_within_the_delay):
            assert not rig.released(buffer_start_in_celsius=31.0)
        assert rig.released(buffer_start_in_celsius=31.0)

    def test_repeated_passes_do_not_double_count_timer_and_save_restore_preserves_state(self) -> None:
        """Five convergence passes within one 60 s step advance the timer by 60 s once, never 300 s."""
        rig = ReleaseRig()
        for _ in range(5):
            assert not rig.released(buffer_start_in_celsius=32.0, commit=False)
            assert rig.controller.state_of_last_free_pass.shortfall_time_in_seconds == 60.0
            assert rig.shortfall_time_in_seconds() == 0.0
        assert not rig.released(buffer_start_in_celsius=32.0, commit=False, force_convergence=True)
        rig.controller.i_restore_state()
        assert rig.shortfall_time_in_seconds() == 0.0
        rig.controller.i_save_state()
        assert rig.shortfall_time_in_seconds() == 60.0

    @pytest.mark.parametrize(
        "last_step",
        [{"buffer_start_in_celsius": 35.0}, {"buffer_start_in_celsius": 32.0, "heating_season": 0.0}],
        ids=["recovery", "season_end"],
    )
    def test_controller_releases_after_sustained_shortfall_and_clears_on_recovery_or_season_end(
        self, last_step: Dict[str, float]
    ) -> None:
        """10 steps of 60 s below the switch-on point stay 0, step 11 releases, recovery or the season's end clears."""
        rig = ReleaseRig()
        for _ in range(10):
            assert not rig.released(buffer_start_in_celsius=32.0)
        assert rig.released(buffer_start_in_celsius=32.0)
        assert rig.released(buffer_start_in_celsius=34.9)
        assert not rig.released(**last_step)
        assert rig.shortfall_time_in_seconds() == 0.0

    @pytest.mark.parametrize(
        ("minimum_running_time_in_seconds", "steps_before_release"), [(None, 10), (0.0, 10), (300.0, 5), (1200.0, 20)]
    )
    def test_the_release_waits_for_the_heat_pumps_minimum_running_time_or_600_s(
        self, minimum_running_time_in_seconds: Optional[float], steps_before_release: int
    ) -> None:
        """Catches a delay of 0 s for a machine that states no minimum running time, and one that ignores a stated time."""
        rig = ReleaseRig(minimum_running_time_in_seconds=minimum_running_time_in_seconds)
        for _ in range(steps_before_release):
            assert not rig.released(buffer_start_in_celsius=32.0)
        assert rig.released(buffer_start_in_celsius=32.0)

    def test_the_delay_without_a_stated_time_is_the_heat_pumps_default_minimum_running_time(self) -> None:
        """Catches a changed default of the heat pump that the controller's own 600 s does not follow."""
        assert (
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RELEASE_DELAY_WITHOUT_MINIMUM_RUNNING_TIME_IN_SECONDS
            == MoreAdvancedHeatPumpHPLibConfig.minimum_running_time_in_seconds
        )

    @pytest.mark.parametrize("minimum_running_time_in_seconds", [-300.0, math.inf, math.nan])
    def test_an_impossible_minimum_running_time_is_refused_when_the_controller_is_built(
        self, minimum_running_time_in_seconds: float
    ) -> None:
        """Catches a delay below 0 s, which releases the rod at once, and an endless one, which never releases it."""
        with pytest.raises(ValueError, match="heat_pump_minimum_running_time_in_seconds"):
            ReleaseRig.unwired_controller(minimum_running_time_in_seconds=minimum_running_time_in_seconds)

    def test_a_system_without_the_release_or_the_ratio_it_reads_is_refused(self) -> None:
        """Unwired, either input would read 0 and the rod would silently never cover a capacity shortfall."""
        release = MoreAdvancedHeatPumpHPLib.BackupRodReleased
        with pytest.raises(SetupRuleViolation, match=f"{release} .*is not connected"):
            WiredBuild.build(SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL), left_out=(release,))
        ratio = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.ActualPartLoadRatioSh
        with pytest.raises(SetupRuleViolation, match=f"{ratio} .*is not connected"):
            WiredBuild.build(ReleaseRig.unwired_controller(), left_out=(ratio,))
        WiredBuild.build(ReleaseRig.unwired_controller())


@pytest.mark.base
class TestBackupRodShortfallExecution:
    """Shortfall execution in :class:`BackupHeatingRod` and :class:`MoreAdvancedHeatPumpHPLib`."""

    def test_released_rod_covers_capacity_shortfall_up_to_its_rated_power(self) -> None:
        """8360 W request on a 6 kW compressor: released rod adds 2360 W to hit 65 °C; a 1 kW rod caps at 1000 W."""
        released = RodCase.heating(capacity_in_watt=6000.0, released=True)
        assert released.compressor_thermal_power_in_watt == pytest.approx(6000.0)
        assert released.heating_rod_electrical_power_in_watt == pytest.approx(2360.0)
        assert released.outlet_temperature_in_celsius == pytest.approx(65.0)
        capped = RodCase.heating(capacity_in_watt=6000.0, rated_electrical_power_in_watt=1000.0, released=True)
        assert capped.heating_rod_electrical_power_in_watt == pytest.approx(1000.0)
        assert capped.thermal_power_in_watt == pytest.approx(7000.0)
        assert capped.outlet_temperature_in_celsius == pytest.approx(60.0 + 7000.0 / RodCase.HEAT_PER_KELVIN_IN_WATT_PER_KELVIN)

    def test_released_rod_scales_with_part_load_ratio_and_prefers_compressor(self) -> None:
        """At part_load_ratio=0.5, the compressor covers up to its step capacity before any COP-1 rod heat is added."""
        # 0.5 * 8360 W = 4180 W <= 6000 W capacity -> compressor alone, 0 W rod.
        covered_by_compressor = RodCase.heating(part_load_ratio=0.5, capacity_in_watt=6000.0, released=True)
        assert covered_by_compressor.heating_rod_electrical_power_in_watt == 0.0
        assert covered_by_compressor.compressor_thermal_power_in_watt == pytest.approx(4180.0)
        # 0.5 * (1672 * 10 K) = 8360 W > 6000 W capacity -> compressor 6000 W, rod 2360 W.
        exceeds_compressor = RodCase.heating(part_load_ratio=0.5, return_in_celsius=55.0, capacity_in_watt=6000.0, released=True)
        assert exceeds_compressor.compressor_thermal_power_in_watt == pytest.approx(6000.0)
        assert exceeds_compressor.heating_rod_electrical_power_in_watt == pytest.approx(2360.0)
        assert exceeds_compressor.outlet_temperature_in_celsius == pytest.approx(65.0)

    def test_released_rod_never_covers_pv_raise_and_combines_cleanly_with_outlet_limit(self) -> None:
        """Even when released, the rod lifts only to the unraised outlet and never double-counts outlet + capacity."""
        # Raised 68 °C (13376 W), unraised 63 °C (5016 W), compressor 6 kW -> compressor exceeds unraised, rod = 0 W.
        pv_covered = RodCase.heating(
            capacity_in_watt=6000.0, required_outlet_in_celsius=68.0, required_outlet_without_raise_in_celsius=63.0, released=True
        )
        assert pv_covered.heating_rod_electrical_power_in_watt == 0.0
        # Raised 68 °C, unraised 65 °C (8360 W), compressor 6 kW -> rod lifts only to unraised 65 °C (2360 W).
        pv_shortfall = RodCase.heating(capacity_in_watt=6000.0, required_outlet_in_celsius=68.0, released=True)
        assert pv_shortfall.heating_rod_electrical_power_in_watt == pytest.approx(2360.0)
        assert pv_shortfall.outlet_temperature_in_celsius == pytest.approx(65.0)
        # Combined capacity shortfall (2 kW compressor) and 62 °C outlet limit for 65 °C unraised (8360 W): 6360 W rod.
        combined = RodCase.heating(capacity_in_watt=2000.0, maximal_outlet_in_celsius=62.0, released=True)
        assert combined.compressor_thermal_power_in_watt == pytest.approx(2000.0)
        assert combined.heating_rod_electrical_power_in_watt == pytest.approx(6360.0)
        assert combined.outlet_temperature_in_celsius == pytest.approx(65.0)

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
    }


@pytest.mark.extendedbase2
def test_undersized_heat_pump_with_buffer_holds_room_at_60_s_and_900_s_and_closes_balance(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """An undersized 4 kW heat pump on a 7.78 kW house releases its rod at 60 s and 900 s and warms the rooms.

    Fails without the L1 controller's capacity-shortfall release. Without a rod the room is 18.6 °C on average at 900 s
    (5th percentile 16.0 °C). With the 9 kW rod it is 19.7 °C at 60 s and 19.6 °C at 900 s (18.5 and 17.6 °C): not the
    full 20 °C, since every hot-water charge ends the release and the rod waits for its delay again. Delivered heat
    (558 and 554 kWh) and compressor electricity (151 kWh) agree within 1 %. The rod's electricity is recorded only, 49
    and 44 kWh: a 900 s step waits 900 s for the release, where 60 s steps wait 600 s.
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
    # The rooms come close to the 20 °C setpoint at both resolutions and are clearly warmer than without the rod.
    assert with_rod_60["mean_room_temperature_in_celsius"] > 19.5
    assert with_rod_900["mean_room_temperature_in_celsius"] > 19.5
    assert with_rod_900["mean_room_temperature_in_celsius"] > no_rod_900["mean_room_temperature_in_celsius"] + 0.5
    assert with_rod_900["fifth_percentile_room_temperature_in_celsius"] > (
        no_rod_900["fifth_percentile_room_temperature_in_celsius"] + 1.0
    )
    # 60 s and 900 s agree within 1 % on delivered heat and compressor space-heating electricity.
    assert with_rod_900["delivered_heat_in_kwh"] == pytest.approx(with_rod_60["delivered_heat_in_kwh"], rel=0.01)
    assert with_rod_900["space_heating_electricity_in_kwh"] == pytest.approx(
        with_rod_60["space_heating_electricity_in_kwh"], rel=0.01
    )

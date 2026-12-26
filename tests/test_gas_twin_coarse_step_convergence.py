"""Regression tests for coarse-step convergence of the gas building-sizer twin (hisim-hydronics-fxix.25).

At coarse step lengths (> 600 s), the space-heating buffer runs in start-of-step mode with floor-limiting part-load
control on ``HeatDistributionSystem`` and bracketed secant valve control in ``PiThermostatValve``. These tests pin:

* exact same-pass floor-ratio rescaling in :meth:`PartLoadCommand.requested_ratio_for_draw` when the room valve moves
  on a floor-limited buffer (so the fixed point stays exact when held and no 1-pass draw lag poisons the valve bracket);
* low forced-step counts and a closing energy balance for ``household_gas_building_sizer`` at 3600 s (full year 2021)
  and 900 s (winter fortnight).
"""

import json
from pathlib import Path
from typing import Tuple

import numpy as np
import pytest
import yaml

from hisim import component as cp, loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.part_load import PartLoadCommand
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base

REPO_ROOT = Path(__file__).resolve().parents[1]


class _DummyDevice(cp.PhysicsComponent):
    """Minimal physics component owning a PartLoadCommand and its paired power/inlet channels."""

    def __init__(self, sim_params: SimulationParameters) -> None:
        super().__init__(
            "DummyEmitter",
            my_simulation_parameters=sim_params,
            my_config=ConfigBase(component_id=ComponentID(name="DummyEmitter")),
            my_display_config=DisplayConfig(),
        )
        self.power_channel = self.add_output(
            self.component_name,
            "ThermalPowerDelivered",
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            output_description="Delivered thermal power.",
        )
        self.inlet_channel = self.add_output(
            self.component_name,
            "WaterTemperatureInlet",
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="Inlet water temperature.",
        )
        self.part_load = PartLoadCommand(
            self,
            requested_ratio_input_name="RequestedPartLoadRatio",
            actual_ratio_output_name="ActualPartLoadRatio",
            device_description="dummy emitter",
            delivered_power_channel=self.power_channel,
            inlet_temperature_channel=self.inlet_channel,
        )
        self.req_source = self.add_output(
            self.component_name,
            "ReqSource",
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description="Requested ratio test source.",
        )
        for idx, out in enumerate((self.power_channel, self.inlet_channel, self.part_load.actual_ratio_channel, self.req_source)):
            out.global_index = idx
        self.part_load.requested_ratio_channel.source_output = self.req_source

    def i_save_state(self) -> None:
        """No state to save."""

    def i_restore_state(self) -> None:
        """No state to restore."""

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """No doublecheck needed."""

    def i_prepare_simulation(self) -> None:
        """No preparation needed."""

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """No simulation body needed."""


class TestRequestedRatioForDraw:
    """Unit tests for same-pass floor-ratio rescaling on :class:`PartLoadCommand`."""

    @staticmethod
    def _setup_device_and_stsv(
        *,
        requested_ratio: float,
        prev_actual: float,
        prev_delivered_power: float,
        prev_inlet_c: float,
    ) -> Tuple[_DummyDevice, cp.SingleTimeStepValues]:
        sim_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        dev = _DummyDevice(sim_params)
        stsv = cp.SingleTimeStepValues(4)
        stsv.set_output_value(dev.power_channel, prev_delivered_power)
        stsv.set_output_value(dev.inlet_channel, prev_inlet_c)
        stsv.set_output_value(dev.part_load.actual_ratio_channel, prev_actual)
        stsv.set_output_value(dev.req_source, requested_ratio)
        return dev, stsv

    def test_rescales_floor_ratio_to_preserve_buffer_draw_budget(self) -> None:
        """Moving the valve on a floor-limited buffer rescales the ratio so actual_ratio * Q_full stays constant."""
        # Previous pass ran r=0.8 at Q_full_prev=4000 W (delivered 3200 W); controller asks for r_req=0.75 (budget 3000 W).
        # Valve now opens further so Q_full=5000 W -> rescaled ratio must be 3000 / 5000 = 0.60.
        dev, stsv = self._setup_device_and_stsv(
            requested_ratio=0.75, prev_actual=0.8, prev_delivered_power=3200.0, prev_inlet_c=35.0
        )
        ratio = dev.part_load.requested_ratio_for_draw(
            stsv, full_power_in_watt=5000.0, inlet_temperature_in_celsius=35.0, force_convergence=False
        )
        assert ratio == pytest.approx(0.6)
        assert ratio * 5000.0 == pytest.approx(0.75 * 4000.0)

    def test_returns_requested_ratio_identically_when_valve_unchanged_or_forced_or_unclamped(self) -> None:
        """At convergence (Q_full == Q_full_prev), under force_convergence, at r=1, or on inlet jump, no rescaling runs."""
        dev, stsv = self._setup_device_and_stsv(
            requested_ratio=0.75, prev_actual=0.8, prev_delivered_power=3200.0, prev_inlet_c=35.0
        )
        # Unchanged full-step draw -> exact fixed point.
        assert dev.part_load.requested_ratio_for_draw(
            stsv, full_power_in_watt=4000.0, inlet_temperature_in_celsius=35.0, force_convergence=False
        ) == pytest.approx(0.75)
        # Forced convergence -> honours requested_ratio verbatim.
        assert dev.part_load.requested_ratio_for_draw(
            stsv, full_power_in_watt=5000.0, inlet_temperature_in_celsius=35.0, force_convergence=True
        ) == pytest.approx(0.75)
        # Inlet temperature changed since previous pass -> skips rescaling.
        assert dev.part_load.requested_ratio_for_draw(
            stsv, full_power_in_watt=5000.0, inlet_temperature_in_celsius=36.0, force_convergence=False
        ) == pytest.approx(0.75)
        # Requested ratio at 1.0 (buffer not floor-limited) -> stays 1.0.
        stsv.set_output_value(dev.req_source, 1.0)
        assert dev.part_load.requested_ratio_for_draw(
            stsv, full_power_in_watt=5000.0, inlet_temperature_in_celsius=35.0, force_convergence=False
        ) == pytest.approx(1.0)

    def test_clamps_rescaled_ratio_to_one_when_valve_closes_below_floor_budget(self) -> None:
        """If the valve closes enough that full-step draw fits inside the buffer budget, ratio clamps to 1.0."""
        dev, stsv = self._setup_device_and_stsv(
            requested_ratio=0.75, prev_actual=0.8, prev_delivered_power=3200.0, prev_inlet_c=35.0
        )
        # Budget is 3000 W, new full-step draw is 2000 W -> min(1.0, 3000/2000) = 1.0.
        ratio = dev.part_load.requested_ratio_for_draw(
            stsv, full_power_in_watt=2000.0, inlet_temperature_in_celsius=35.0, force_convergence=False
        )
        assert ratio == 1.0


def _run_gas_twin(
    tmp_path: Path, *, seconds_per_timestep: int, start_date: str, end_date: str
) -> Tuple[np.ndarray, dict]:
    """Run household_gas_building_sizer with predefined occupancy and energy-balance export."""
    src = REPO_ROOT / "energy_systems" / "household_gas_building_sizer.composed.energy_system.yaml"
    es_path = tmp_path / src.name
    es_path.write_text(
        src.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"),
        encoding="utf-8",
    )
    sp_path = tmp_path / "sim.simulation.yaml"
    sp_path.write_text(
        yaml.safe_dump(
            {
                "start_date": start_date,
                "end_date": end_date,
                "seconds_per_timestep": seconds_per_timestep,
                "country": "DE",
                "logging_level": 5,
                "post_processing_options": ["EXPORT_ENERGY_BALANCE"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    res_dir = tmp_path / "results"
    with CalculationScope.open(label=es_path.name, run_directory=str(res_dir)):
        sp = SimulationParametersReader.read(sp_path)
        sp.result_directory = str(res_dir)
        built = build_energy_system(es_path, sp)
        built.simulator.run_all_timesteps()
        passes = np.array(built.simulator.pass_counts, dtype=int)
    report = json.loads((res_dir / "balance_report.json").read_text(encoding="utf-8"))
    return passes, report


def test_gas_twin_full_year_3600s_low_forced_steps_and_closing_balance(tmp_path: Path) -> None:
    """Full-year 2021 gas twin at 3600 s stays at or below 47 forced steps (> 12 passes) with a closing balance."""
    passes, report = _run_gas_twin(
        tmp_path,
        seconds_per_timestep=3600,
        start_date="2021-01-01T00:00:00",
        end_date="2022-01-01T00:00:00",
    )
    assert len(passes) == 8760
    assert report["verdict"] == "closes"
    assert sum(c["failing_steps"] for c in report["components"]) == 0
    assert len(report["loop_faults"]) == 0
    # Bead hisim-hydronics-fxix.25 target: <= 47 forced steps (> 12 passes) at 3600 s (was 690 before fix, 37 after).
    forced_gt12 = int((passes > 12).sum())
    assert forced_gt12 <= 47, f"Expected <= 47 forced steps (>12 passes) at 3600 s, got {forced_gt12}"
    assert int(passes.max()) <= 20
    assert float(passes.mean()) < 6.0


def test_gas_twin_winter_fortnight_900s_low_forced_steps_and_closing_balance(tmp_path: Path) -> None:
    """Winter fortnight of the gas twin at 900 s converges cleanly with <= 5 forced steps and a closing balance."""
    passes, report = _run_gas_twin(
        tmp_path,
        seconds_per_timestep=900,
        start_date="2021-01-01T00:00:00",
        end_date="2021-01-15T00:00:00",
    )
    assert len(passes) == 1344
    assert report["verdict"] == "closes"
    assert sum(c["failing_steps"] for c in report["components"]) == 0
    assert len(report["loop_faults"]) == 0
    forced_gt12 = int((passes > 12).sum())
    assert forced_gt12 <= 5, f"Expected <= 5 forced steps (>12 passes) in winter fortnight at 900 s, got {forced_gt12}"
    assert int(passes.max()) <= 16

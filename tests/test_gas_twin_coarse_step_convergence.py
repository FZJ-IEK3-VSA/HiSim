"""Regression tests for coarse-step convergence of the gas building-sizer twin (hisim-hydronics-fxix.25).

At coarse step lengths (> 600 s), the space-heating buffer runs in start-of-step mode with floor-limiting part-load
control on ``HeatDistributionSystem`` and bracketed secant valve control in ``PiThermostatValve``. These tests pin:

* the draw a floor-limited buffer allows in the same pass (:meth:`PartLoadCommand.draw_budget_in_watt`), from which the
  circuit finds its part-load ratio when the room valve moves (so no 1-pass draw lag poisons the valve bracket);
* low forced-step counts and a closing energy balance for ``household_gas_building_sizer`` at 3600 s (full year 2021)
  and 900 s (winter fortnight).
"""

import json
from pathlib import Path
from typing import Optional, Tuple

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
    """Minimal physics component owning a PartLoadCommand and its inlet channel."""

    def __init__(self, sim_params: SimulationParameters) -> None:
        super().__init__(
            "DummyEmitter",
            my_simulation_parameters=sim_params,
            my_config=ConfigBase(component_id=ComponentID(name="DummyEmitter")),
            my_display_config=DisplayConfig(),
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
            inlet_temperature_channel=self.inlet_channel,
        )
        self.req_source = self.add_output(
            self.component_name,
            "ReqSource",
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description="Requested ratio test source.",
        )
        for idx, out in enumerate((self.inlet_channel, self.part_load.actual_ratio_channel, self.req_source)):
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


class TestDrawBudget:
    """Unit tests of :meth:`PartLoadCommand.draw_budget_in_watt`: the draw a controller allows at a buffer's floor."""

    @staticmethod
    def budget_in_watt(
        *, requested_ratio: float = 0.75, previous_draw_in_watt: float = 3200.0, inlet_in_celsius: float = 35.0, forced: bool = False
    ) -> Optional[float]:
        """Return the budget after a pass at 35 °C that ran 0.8 of the step."""
        device = _DummyDevice(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600))
        stsv = cp.SingleTimeStepValues(3)
        stsv.set_output_value(device.inlet_channel, 35.0)
        stsv.set_output_value(device.part_load.actual_ratio_channel, 0.8)
        stsv.set_output_value(device.req_source, requested_ratio)
        return device.part_load.draw_budget_in_watt(
            stsv,
            previous_draw_in_watt=previous_draw_in_watt,
            inlet_temperature_in_celsius=inlet_in_celsius,
            force_convergence=forced,
        )

    def test_the_budget_is_the_previous_draw_scaled_to_the_requested_ratio(self) -> None:
        """3200 W at a ratio of 0.8 and a request of 0.75 allow 3000 W."""
        assert self.budget_in_watt() == pytest.approx(3000.0)

    def test_no_budget_where_the_requested_ratio_holds_as_it_is(self) -> None:
        """A forced pass, a whole step, a changed supply temperature and a pass without a draw give none."""
        assert self.budget_in_watt(forced=True) is None
        assert self.budget_in_watt(requested_ratio=1.0) is None
        assert self.budget_in_watt(inlet_in_celsius=36.0) is None
        assert self.budget_in_watt(previous_draw_in_watt=0.0) is None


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
    """Full-year 2021 gas twin at 3600 s stays at or below 70 forced steps (> 12 passes) with a closing balance."""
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
    # 58 of 8760 steps; 28 without the pipe water, whose temperature lets the room depend on the valve on a floor-limited buffer
    forced_gt12 = int((passes > 12).sum())
    assert forced_gt12 <= 70, f"Expected <= 70 forced steps (>12 passes) at 3600 s, got {forced_gt12}"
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

"""Seam tests for ``hisim-seam-setup-rules-b4e9``: import isolation and BUILD/AFTER_RUN firing on all paths.

Proves that:
1. Importing ``hisim.simulator`` loads no ``hisim.setup_rules`` module.
2. Importing ``hisim.postprocessing.postprocessing_main`` loads no ``hisim.setup_rules`` module.
3. ``Simulator.run_all_timesteps`` fails loudly when no hooks are installed and runs unchecked only when
   ``SimulationHooks.unchecked()`` is passed explicitly.
4. Both a BUILD rule and an AFTER_RUN rule still fire on violating systems built via ``energy_system``
   (``build_energy_system`` / ``run_energy_system``, even with no post-processing options enabled), via
   ``hisim_main``, and via a plain direct-``Simulator(...)`` test.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, List, Optional

import pytest
from dataclasses_json import dataclass_json

from hisim import hisim_main, loadtypes as lt
from hisim.component import ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.component_system import SimulationHooks
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.setup_kind import SetupKind
from hisim.energy_system.executor import build_energy_system, run_energy_system
from hisim.postprocessing.energy_balance import EnergyBalanceReport
from hisim.postprocessing.postprocessing_datatransfer import PostProcessingDataTransfer
from hisim.postprocessing.postprocessing_main import PostProcessor
from hisim.setup_rules.results import NonFiniteResultsError
from hisim.setup_rules.rule import SetupRuleViolation
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator

pytestmark = pytest.mark.base

_REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass_json
@dataclass
class SeamProbeConfig(ConfigBase):
    """Configuration for a minimal test probe that can trigger a BUILD fault or an AFTER_RUN NaN fault."""

    MAIN_CLASS: ClassVar[str] = f"{__name__}.SeamProbe"

    component_id: ComponentID
    make_input_mandatory_on_prepare: bool = False
    emit_nan_at_step: Optional[int] = None

    @preset
    @classmethod
    def preset_clean(cls, name: str) -> SeamProbeConfig:
        """Build a clean probe that passes BUILD and AFTER_RUN rules."""
        return cls(component_id=ComponentID(name=name))

    @preset
    @classmethod
    def preset_unfed_mandatory(cls, name: str) -> SeamProbeConfig:
        """Build a probe whose optional input turns mandatory during ``prepare_calculation`` (fires CB-06)."""
        return cls(component_id=ComponentID(name=name), make_input_mandatory_on_prepare=True)

    @preset
    @classmethod
    def preset_nan_at_step_two(cls, name: str) -> SeamProbeConfig:
        """Build a probe that publishes NaN at timestep 2 (fires AR-01 ``NonFiniteResultsError``)."""
        return cls(component_id=ComponentID(name=name), emit_nan_at_step=2)


class SeamProbe(PhysicsComponent):
    """Minimal physics probe for verifying BUILD and AFTER_RUN rule firing across all execution paths."""

    MODELS_NO_DEVICE: ClassVar[bool] = True

    def __init__(self, my_simulation_parameters: SimulationParameters, config: SeamProbeConfig) -> None:
        """Initialize the probe with one optional input and one numeric output."""
        self.config: SeamProbeConfig = config
        super().__init__(
            name=config.component_id.key,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=DisplayConfig(),
        )
        self.unfed_input = self.add_input(
            self.component_name,
            "Unfed",
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            mandatory=False,
        )
        self.value_output: ComponentOutput = self.add_output(
            self.component_name,
            "Value",
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="Probe value.",
        )

    def i_save_state(self) -> None:
        """No state to save."""

    def i_restore_state(self) -> None:
        """No state to restore."""

    def i_prepare_simulation(self) -> None:
        """Optionally mark the input mandatory right before the simulator checks BuiltSystem."""
        if self.config.make_input_mandatory_on_prepare:
            self.unfed_input.is_mandatory = True

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Nothing to double-check."""

    def write_to_report(self) -> List[str]:
        """No report lines."""
        return []

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Publish a finite number or NaN at the configured step."""
        value = math.nan if timestep == self.config.emit_nan_at_step else float(timestep)
        stsv.set_output_value(self.value_output, value)


def _write_probe_energy_system(path: Path, preset_name: str) -> Path:
    """Write a one-component energy-system YAML using ``SeamProbe`` with the requested preset."""
    path.write_text(
        "schema_version: 6\n"
        f"name: seam_probe_{preset_name}\n"
        "setup_kind: demo\n"
        "components:\n"
        "  Probe:\n"
        f"    class: {__name__}.SeamProbe\n"
        f"    preset: {preset_name}\n",
        encoding="utf-8",
    )
    return path


def _write_no_options_parameters(path: Path) -> Path:
    """Write a one-day hourly simulation-parameters YAML with zero post-processing options enabled."""
    path.write_text(
        'start_date: "2021-01-01T00:00:00"\n'
        'end_date: "2021-01-02T00:00:00"\n'
        "seconds_per_timestep: 3600\n"
        'country: "DE"\n'
        "logging_level: 3\n"
        "post_processing_options: []\n",
        encoding="utf-8",
    )
    return path


def _loaded_setup_rules_in_subprocess(module_name: str) -> List[str]:
    """Import ``module_name`` in a clean interpreter and return any loaded ``hisim.setup_rules`` modules."""
    script = (
        f"import json, sys, {module_name}\n"
        "loaded = sorted(m for m in sys.modules if m == 'hisim.setup_rules' or m.startswith('hisim.setup_rules.'))\n"
        "print(json.dumps(loaded))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    result: List[str] = json.loads(completed.stdout)
    return result


class TestImportIsolation:
    """Neither ``hisim.simulator`` nor ``hisim.postprocessing.postprocessing_main`` imports ``hisim.setup_rules``."""

    def test_importing_simulator_loads_no_setup_rules_module(self) -> None:
        """Importing ``hisim.simulator`` must never pull in ``hisim.setup_rules``."""
        assert _loaded_setup_rules_in_subprocess("hisim.simulator") == []

    def test_importing_postprocessing_main_loads_no_setup_rules_module(self) -> None:
        """Importing ``hisim.postprocessing.postprocessing_main`` must never pull in ``hisim.setup_rules``."""
        assert _loaded_setup_rules_in_subprocess("hisim.postprocessing.postprocessing_main") == []


class TestSimulationHooksContract:
    """A simulator without hooks fails loudly; ``SimulationHooks.unchecked()`` opts out explicitly."""

    def test_missing_hooks_fails_loudly_and_unchecked_opts_out(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without default hooks, ``run_all_timesteps`` raises ``RuntimeError`` unless ``unchecked()`` is passed."""
        monkeypatch.setattr(Simulator, "default_hooks", staticmethod(lambda: None))
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.result_directory = str(tmp_path / "results_missing")
        unhooked = Simulator(str(tmp_path), "unhooked", parameters)
        unhooked.add_component(SeamProbe(parameters, SeamProbeConfig.preset_clean("Probe")))

        with pytest.raises(RuntimeError, match="SimulationHooks"):
            unhooked.run_all_timesteps()

        unchecked_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        unchecked_params.result_directory = str(tmp_path / "results_unchecked")
        unchecked = Simulator(str(tmp_path), "unchecked", unchecked_params, hooks=SimulationHooks.unchecked())
        # Even without declare_setup_kind and with NaN output, explicit unchecked() opts out of setup rules.
        unchecked.add_component(SeamProbe(unchecked_params, SeamProbeConfig.preset_nan_at_step_two("Probe")))
        unchecked.run_all_timesteps()


class TestOneEnergyBalance:
    """The rules after the run and the post-processing read the same energy balance."""

    def test_a_run_works_its_energy_balance_out_once(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Catches a simulator that drops the balance the rules judged, so that the post-processing computes a second one."""
        calls: List[PostProcessingDataTransfer] = []
        original = PostProcessor.check_energy_balance

        def _counted(ppdt: PostProcessingDataTransfer) -> EnergyBalanceReport:
            calls.append(ppdt)
            report: EnergyBalanceReport = original(ppdt)
            return report

        monkeypatch.setattr(PostProcessor, "check_energy_balance", staticmethod(_counted))
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.result_directory = str(tmp_path / "results")
        simulator = Simulator(str(tmp_path), "one_balance", parameters)
        simulator.declare_setup_kind(SetupKind.DEMO)
        simulator.add_component(SeamProbe(parameters, SeamProbeConfig.preset_clean("Probe")))

        simulator.run_all_timesteps()

        assert len(calls) == 1


class TestRulesFireAcrossAllBuildPaths:
    """Both BUILD (CB-06) and AFTER_RUN (AR-01) rules fire via energy_system, hisim_main, and direct Simulator."""

    def test_energy_system_driver_fires_build_and_after_run_rules_even_without_postprocessing_options(
        self, tmp_path: Path
    ) -> None:
        """A system of ``build_energy_system`` refuses a BUILD fault when it runs, and ``run_energy_system`` an AFTER_RUN fault, with empty options."""
        params_file = _write_no_options_parameters(tmp_path / "no_pp.simulation.yaml")

        build_yaml = _write_probe_energy_system(tmp_path / "bad_build.energy_system.yaml", "unfed_mandatory")
        build_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        build_params.result_directory = str(tmp_path / "res_build")
        built = build_energy_system(build_yaml, build_params)
        with pytest.raises(SetupRuleViolation) as build_exc:
            built.simulator.run_all_timesteps()
        assert [fault.code for fault in build_exc.value.faults] == ["CB-06"]

        nan_yaml = _write_probe_energy_system(tmp_path / "bad_after_run.energy_system.yaml", "nan_at_step_two")
        with pytest.raises(NonFiniteResultsError) as after_exc:
            run_energy_system(nan_yaml, params_file, result_directory=str(tmp_path / "res_after_run"))
        assert [fault.code for fault in after_exc.value.faults] == ["AR-01"]

    def test_hisim_main_entry_point_fires_build_and_after_run_rules(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``hisim_main.main_cli`` refuses both BUILD and AFTER_RUN violations."""
        params_file = _write_no_options_parameters(tmp_path / "main_no_pp.simulation.yaml")
        build_yaml = _write_probe_energy_system(tmp_path / "main_build.energy_system.yaml", "unfed_mandatory")
        nan_yaml = _write_probe_energy_system(tmp_path / "main_after.energy_system.yaml", "nan_at_step_two")

        monkeypatch.setattr(sys, "argv", ["hisim_main.py", str(build_yaml), str(params_file)])
        with pytest.raises(SetupRuleViolation) as build_exc:
            hisim_main.main_cli()
        assert [fault.code for fault in build_exc.value.faults] == ["CB-06"]

        monkeypatch.setattr(sys, "argv", ["hisim_main.py", str(nan_yaml), str(params_file)])
        with pytest.raises(NonFiniteResultsError) as after_exc:
            hisim_main.main_cli()
        assert [fault.code for fault in after_exc.value.faults] == ["AR-01"]

    def test_direct_simulator_in_plain_test_still_fires_build_and_after_run_rules(self, tmp_path: Path) -> None:
        """A plain test building ``Simulator(...)`` directly without passing ``hooks=`` is still checked."""
        build_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        build_params.result_directory = str(tmp_path / "direct_build")
        build_sim = Simulator(str(tmp_path), "direct_build", build_params)
        build_sim.declare_setup_kind(SetupKind.DEMO)
        build_sim.add_component(SeamProbe(build_params, SeamProbeConfig.preset_unfed_mandatory("Probe")))
        with pytest.raises(SetupRuleViolation) as build_exc:
            build_sim.run_all_timesteps()
        assert [fault.code for fault in build_exc.value.faults] == ["CB-06"]

        nan_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        nan_params.result_directory = str(tmp_path / "direct_after_run")
        nan_sim = Simulator(str(tmp_path), "direct_after_run", nan_params)
        nan_sim.declare_setup_kind(SetupKind.DEMO)
        nan_sim.add_component(SeamProbe(nan_params, SeamProbeConfig.preset_nan_at_step_two("Probe")))
        with pytest.raises(NonFiniteResultsError) as after_exc:
            nan_sim.run_all_timesteps()
        assert [fault.code for fault in after_exc.value.faults] == ["AR-01"]

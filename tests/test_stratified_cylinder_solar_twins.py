"""Interchangeability and solar-twin yield tests for ``StratifiedDHWStorage`` (spec §6, T10)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Mapping, Tuple

import pandas as pd
import pytest

from hisim.calculation_scope import CalculationScope
from hisim.components.simple_water_storage import SimpleDHWStorage
from hisim.components.stratified_dhw_storage import StratifiedDHWStorage
from hisim.energy_system.assemblies.record import ImportRecord
from hisim.energy_system.executor import BuiltEnergySystem, EnergySystemExecutor, SimulationParametersReader
from hisim.energy_system.groups import ExpansionRecord
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile

LOGGER = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
ENERGY_SYSTEMS = ROOT / "energy_systems"
MIXED_CLASS_PATH = SimpleDHWStorage.get_full_classname()
STRATIFIED_CLASS_PATH = "hisim.components.stratified_dhw_storage.StratifiedDHWStorage"

SOLAR_COMPOSED_TWINS: Tuple[str, ...] = (
    "household_gas_solar_thermal_building_sizer.composed.energy_system.yaml",
    "household_heatpump_solar_thermal_building_sizer.composed.energy_system.yaml",
)

NON_SOLAR_COMPOSED_TWINS: Tuple[str, ...] = (
    "household_gas_building_sizer.composed.energy_system.yaml",
    "household_heatpump_building_sizer.composed.energy_system.yaml",
    "household_oil_building_sizer.composed.energy_system.yaml",
    "household_pellets_building_sizer.composed.energy_system.yaml",
    "household_wood_chips_building_sizer.composed.energy_system.yaml",
    "household_hydrogen_boiler_building_sizer.composed.energy_system.yaml",
    "household_district_heating_building_sizer.composed.energy_system.yaml",
    "household_electric_heating_building_sizer.composed.energy_system.yaml",
    "household_heatpump_car_building_sizer.composed.energy_system.yaml",
)


class _ClassSwapExecutor(EnergySystemExecutor):
    """Runs an energy-system file with optional expanded-component class overrides."""

    def __init__(self, class_overrides: Mapping[str, str], **arguments: Any) -> None:
        super().__init__(**arguments)
        self.class_overrides = class_overrides

    @classmethod
    def run_file(
        cls,
        energy_system: Path,
        parameters: Path,
        results: Path,
        class_overrides: Mapping[str, str],
    ) -> BuiltEnergySystem:
        """Build and run ``energy_system`` with ``class_overrides`` into ``results``."""
        with CalculationScope.open(label=str(energy_system), run_directory=str(results)):
            simulation_parameters = SimulationParametersReader.read(parameters)
            simulation_parameters.result_directory = str(results)
            model = load_energy_system(energy_system)
            built = cls(
                class_overrides,
                model=model,
                simulation_parameters=simulation_parameters,
                source_directory=str(energy_system.parent),
                source_filename=energy_system.stem,
                source_energy_system=str(energy_system),
            ).build()
            built.simulator.run_all_timesteps()
        return built

    def expand(self) -> Tuple[EnergySystemFile, ExpansionRecord, ImportRecord]:
        expanded, expansion, imports = super().expand()
        if not self.class_overrides:
            return expanded, expansion, imports
        components = dict(expanded.components)
        for name, class_path in self.class_overrides.items():
            components[name] = components[name].model_copy(update={"class_path": class_path})
        return expanded.model_copy(update={"components": components}), expansion, imports


def _column(frame: pd.DataFrame, component: str, field: str) -> pd.Series:
    """Return the single result column for ``component`` and ``field``."""
    prefix = f"{component} - {field} ["
    matches = [col for col in frame.columns if col.startswith(prefix)]
    assert len(matches) == 1, f"Expected 1 column matching {prefix!r}, got {matches!r}"
    return frame[matches[0]]


def _run_june_week(
    tmp_path: Path,
    setup_file: Path,
    *,
    seconds_per_timestep: int,
    class_overrides: Mapping[str, str],
) -> Dict[str, Any]:
    """Run the first week of June 2021 for *setup_file* and return tank totals, balance report, and pass stats."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    source_text = setup_file.read_text(encoding="utf-8").replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE")
    es_path = tmp_path / setup_file.name
    es_path.write_text(source_text, encoding="utf-8")
    params_path = tmp_path / "june_week.simulation.yaml"
    params_path.write_text(
        "start_date: '2021-06-01T00:00:00'\n"
        "end_date: '2021-06-08T00:00:00'\n"
        f"seconds_per_timestep: {seconds_per_timestep}\n"
        "country: DE\n"
        "logging_level: 3\n"
        "post_processing_options: [EXPORT_ENERGY_BALANCE]\n",
        encoding="utf-8",
    )
    results = tmp_path / "results"
    built = _ClassSwapExecutor.run_file(es_path, params_path, results, class_overrides)
    report: Dict[str, Any] = json.loads((results / "balance_report.json").read_text(encoding="utf-8"))
    frame: pd.DataFrame = built.simulator.results_data_frame
    passes = built.simulator.pass_counts
    return {
        "collector_kwh": float(_column(frame, "dhw-DHWStorage", StratifiedDHWStorage.ThermalEnergyFromSecondaryHeatGenerator).sum()) / 1000.0,
        "backup_kwh": float(_column(frame, "dhw-DHWStorage", StratifiedDHWStorage.ThermalEnergyFromHeatGenerator).sum()) / 1000.0,
        "tap_kwh": float(_column(frame, "dhw-DHWStorage", StratifiedDHWStorage.ThermalEnergyConsumptionDHW).sum()) / 1000.0,
        "unmet_kwh": float(_column(frame, "dhw-DHWStorage", StratifiedDHWStorage.ThermalEnergyUnmetDHWInWattHour).sum()) / 1000.0,
        "report": report,
        "mean_passes": sum(passes) / len(passes),
        "max_passes": max(passes),
    }


@pytest.mark.base
def test_recorded_solar_twins_use_stratified_cylinder_and_nonsolar_stay_mixed() -> None:
    """Fast smoke check for D12: all three solar twins use ``StratifiedDHWStorage``, non-solar twins keep mixed."""
    for file_name in SOLAR_COMPOSED_TWINS:
        model = load_energy_system(ENERGY_SYSTEMS / file_name)
        assert model.imports["dhw"].assembly == "dhw/stratified_cylinder", file_name

    flat_solar = load_energy_system(ENERGY_SYSTEMS / "household_gas_solar_thermal.energy_system.yaml")
    assert flat_solar.components["DHWStorage"].class_path == STRATIFIED_CLASS_PATH

    for file_name in NON_SOLAR_COMPOSED_TWINS:
        model = load_energy_system(ENERGY_SYSTEMS / file_name)
        assert model.imports["dhw"].assembly == "dhw/indirect_cylinder", file_name


@pytest.mark.system_setups
@pytest.mark.parametrize("twin_file", SOLAR_COMPOSED_TWINS, ids=["gas_solar", "heatpump_solar"])
@pytest.mark.parametrize("seconds_per_timestep", [60, 900], ids=["60s", "900s"])
def test_t10_solar_twins_interchangeability_and_yield(
    tmp_path: Path, twin_file: str, seconds_per_timestep: int
) -> None:
    """T10: first week of June 2021 at 60 s and 900 s, stratified as recorded vs ``SimpleDHWStorage`` swapped in."""
    setup_file = ENERGY_SYSTEMS / twin_file
    strat = _run_june_week(
        tmp_path / "stratified",
        setup_file,
        seconds_per_timestep=seconds_per_timestep,
        class_overrides={},
    )
    mixed = _run_june_week(
        tmp_path / "mixed",
        setup_file,
        seconds_per_timestep=seconds_per_timestep,
        class_overrides={"dhw-DHWStorage": MIXED_CLASS_PATH},
    )

    LOGGER.info(
        "T10 %s (%ds): collector %.2f vs %.2f kWh, backup %.2f vs %.2f kWh, tap %.2f vs %.2f kWh, "
        "unmet %.4f vs %.4f kWh, passes mean/max %.2f/%d vs %.2f/%d",
        twin_file,
        seconds_per_timestep,
        strat["collector_kwh"],
        mixed["collector_kwh"],
        strat["backup_kwh"],
        mixed["backup_kwh"],
        strat["tap_kwh"],
        mixed["tap_kwh"],
        strat["unmet_kwh"],
        mixed["unmet_kwh"],
        strat["mean_passes"],
        strat["max_passes"],
        mixed["mean_passes"],
        mixed["max_passes"],
    )

    for label, run in (("stratified", strat), ("mixed", mixed)):
        report = run["report"]
        assert report["verdict"] == "closes", (twin_file, seconds_per_timestep, label, report)
        assert not report["loop_faults"], (twin_file, seconds_per_timestep, label, report["loop_faults"])
        dhw_entry = next(entry for entry in report["components"] if entry["component"] == "dhw-DHWStorage")
        assert dhw_entry["verdict"] == "closes" and dhw_entry["failing_steps"] == 0

    assert strat["collector_kwh"] > mixed["collector_kwh"], (strat["collector_kwh"], mixed["collector_kwh"])
    assert strat["backup_kwh"] < mixed["backup_kwh"], (strat["backup_kwh"], mixed["backup_kwh"])
    assert abs(strat["tap_kwh"] - mixed["tap_kwh"]) / max(mixed["tap_kwh"], 1e-9) <= 0.01
    assert strat["unmet_kwh"] <= mixed["unmet_kwh"] + 1e-6

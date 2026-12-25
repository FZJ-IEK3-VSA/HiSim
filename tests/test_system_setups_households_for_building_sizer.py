"""Tests for the household building-sizer composed energy systems.

Each canonical composed building-sizer energy system is run for a single day with
the post-processing options the building sizer relies on (OpEx/CapEx/KPI
computation and writing the KPIs to JSON). Beyond confirming that the simulation
does not raise, every test also asserts that the run actually produced its result
artefacts in the result directory: the ``finished.flag`` completion marker and
the ``all_kpis.json`` file written by ``PostProcessingOptions.WRITE_KPIS_TO_JSON``.
The ``all_kpis.json`` is then loaded and checked to contain finite numeric KPI
values, including the ``Total electricity consumption`` KPI that every household
setup produces, so the tests verify real post-processing output rather than only
that the run did not crash.

Base-marked tests in this file run no simulation timesteps: every building-sizer
composed file sizes its battery from the local-LPG household fact, a Python setup
refuses a module-config path it cannot read, no source tree names a cluster cache
path or private cache variable, and ``SimulationParameters.cache_locations()``
routes occupancy entries into the run's declared cache directory.
"""
import json
import math
import re
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from hisim import hisim_main
from hisim import log
from hisim import utils
from hisim.calculation_scope import CalculationScope
from hisim.caching import CacheSettings
from hisim.components import lpg_household as lpg_connector
from hisim.energy_system.executor import build_energy_system, simulate_energy_system
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from tests.functions_for_testing import LocalLpgStandIn
from tests.testing_utils import TestingUtils

#: Directory holding the canonical composed building-sizer energy-system files.
ENERGY_SYSTEMS_DIR: Path = Path(__file__).resolve().parents[1] / "energy_systems"


def _make_building_sizer_simulation_parameters(result_directory: str) -> SimulationParameters:
    """Build one-day simulation parameters with the building-sizer post-processing options.

    The option set matches what the building sizer expects: scenario-evaluation
    outputs, OpEx/CapEx/KPI computation and writing the KPIs to JSON. Results are
    written to ``result_directory`` so each test can verify its own artefacts in
    isolation.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2024, seconds_per_timestep=60 * 15
    )
    my_simulation_parameters.result_directory = result_directory
    my_simulation_parameters.post_processing_options.append(
        PostProcessingOptions.PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION
    )
    my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_OPEX)
    my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_CAPEX)
    my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_KPIS)
    my_simulation_parameters.post_processing_options.append(PostProcessingOptions.WRITE_KPIS_TO_JSON)
    return my_simulation_parameters


def _assert_kpi_artefacts_written(result_directory: str, path: str) -> None:
    """Assert the run produced its result artefacts and valid KPI content.

    Beyond confirming that the ``finished.flag`` completion marker and the
    ``all_kpis.json`` file exist, this loads the KPI JSON written by
    ``PostProcessingOptions.WRITE_KPIS_TO_JSON`` (see
    ``PostProcessor.write_kpis_to_json_file`` in
    ``hisim/postprocessing/postprocessing_main.py``) and verifies that it holds
    finite numeric KPI values, including the ``Total electricity consumption``
    KPI that every household setup produces (created in
    ``KpiPreparation.compute_electricity_consumption_and_production_and_battery_kpis``
    with the tag ``"General"``).

    The ``all_kpis.json`` structure has been verified by code tracing of
    ``PostProcessor.write_kpis_to_json_file`` and
    ``KpiGenerator.sort_kpi_collection_according_to_kpi_tags`` (the tests are
    marked ``@pytest.mark.system_setups`` and are not part of the fast ``base``
    gate, so they are not executed in the sandbox).  It is serialised as::

        {building_object: {kpi_tag: {kpi_name: {name, unit, value, ...}}}}

    where ``building_object`` is the building name (e.g. ``"BUI1"``), ``kpi_tag``
    is a tag string such as ``"General"`` or ``"Costs"``, and each KPI entry is a
    ``KpiEntry.to_dict()`` mapping with the keys ``name``, ``unit``, ``value``,
    ``description``, ``tag`` and ``nameOfSourceComponent``.  The structure is
    built by ``KpiGenerator.sort_kpi_collection_according_to_kpi_tags`` in
    ``hisim/postprocessing/kpi_computation/compute_kpis.py``.

    This turns the test from a mere "does not crash" check into a meaningful
    smoke test of the full simulation and KPI post-processing pipeline.
    """
    results_dir = Path(result_directory)
    assert results_dir.is_dir(), f"results directory was not created for {path}"
    assert (results_dir / "finished.flag").is_file(), (
        f"simulation did not write finished.flag for {path}"
    )
    # Load the KPI JSON written by WRITE_KPIS_TO_JSON and verify it contains
    # finite numeric KPI values.  The explicit all_kpis.json check below is
    # stricter than a generic "*kpi*.json" glob (it pins the exact file name
    # produced by PostProcessor.write_kpis_to_json_file), so no separate glob
    # assertion is needed.
    all_kpis_path = results_dir / "all_kpis.json"
    assert all_kpis_path.is_file(), f"all_kpis.json was not written for {path}"
    with all_kpis_path.open("r", encoding="utf-8") as kpi_file:
        kpi_data = json.load(kpi_file)
    assert isinstance(kpi_data, dict) and len(kpi_data) > 0, (
        f"all_kpis.json is empty or not a JSON object for {path}"
    )

    finite_value_count = 0
    all_kpi_names: list[str] = []
    found_total_consumption = False
    # Track entries that do not match the expected dict structure so the
    # assertion message can report them if no finite values are found.
    skipped_entry_count = 0
    for building_object, tag_dict in kpi_data.items():
        assert isinstance(tag_dict, dict), (
            f"expected a tag dict for building {building_object!r} "
            f"in all_kpis.json for {path}"
        )
        for kpi_entries in tag_dict.values():
            if not isinstance(kpi_entries, dict):
                skipped_entry_count += 1
                continue
            for kpi_entry in kpi_entries.values():
                if not isinstance(kpi_entry, dict):
                    skipped_entry_count += 1
                    continue
                name = kpi_entry.get("name")
                if isinstance(name, str):
                    all_kpi_names.append(name)
                value = kpi_entry.get("value")
                # Skip non-numeric values (e.g. None for KPIs that do not apply
                # to a given setup); bool is a subclass of int, so exclude it
                # explicitly.
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                assert math.isfinite(value), (
                    f"non-finite KPI value {value!r} for "
                    f"{name!r} in all_kpis.json for {path}"
                )
                finite_value_count += 1
                if name == "Total electricity consumption":
                    found_total_consumption = True
    assert finite_value_count > 0, (
        f"no finite numeric KPI values found in all_kpis.json for {path}; "
        f"top-level keys: {list(kpi_data.keys())}; "
        f"skipped {skipped_entry_count} non-dict entries"
    )
    assert found_total_consumption, (
        f"'Total electricity consumption' KPI (with a finite numeric value) was not "
        f"found in all_kpis.json for {path}. "
        f"KPI names present: {all_kpi_names}"
    )
    # Only presence and finiteness are asserted here.  A physical range check
    # (e.g. non-negativity) is deliberately deferred: "Total electricity
    # consumption" is the consumption with battery losses included (charging
    # - discharging - stored energy increase, see
    # KpiPreparation.compute_battery_kpis), so a hard bound needs
    # human-confirmed expected ranges per setup.


@pytest.fixture(name="building_sizer_result_directory")
def fixture_building_sizer_result_directory() -> Iterator[str]:
    """Yield a fresh, isolated result directory for a building-sizer test.

    Uses :func:`TestingUtils.get_result_directory` so each test gets its own
    ``results/test/<test_name>`` directory (deterministic, git-ignored and inside
    the project's results root). The directory is removed again on teardown so no
    artefacts are left behind even when a test fails.
    """
    result_directory = TestingUtils.get_result_directory()
    if Path(result_directory).is_dir():
        shutil.rmtree(result_directory)
    Path(result_directory).mkdir(parents=True, exist_ok=True)
    try:
        yield result_directory
    finally:
        shutil.rmtree(result_directory, ignore_errors=True)


def _run_composed_building_sizer(stem: str, result_directory: str) -> None:
    """Run one canonical composed building-sizer file for a day and verify its KPI artefacts."""
    path = ENERGY_SYSTEMS_DIR / f"{stem}.composed.energy_system.yaml"
    parameters = _make_building_sizer_simulation_parameters(result_directory)
    with CalculationScope.open(label=str(path), run_directory=result_directory):
        simulate_energy_system(path, parameters)
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(result_directory, str(path))


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_gas(building_sizer_result_directory: str) -> None:
    """Test household gas building sizer composed file for a single day."""
    _run_composed_building_sizer("household_gas_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_oil(building_sizer_result_directory: str) -> None:
    """Test household oil building sizer composed file for a single day."""
    _run_composed_building_sizer("household_oil_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_heatpump(building_sizer_result_directory: str) -> None:
    """Test household heat pump building sizer composed file for a single day."""
    _run_composed_building_sizer("household_heatpump_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_pellet_heating(building_sizer_result_directory: str) -> None:
    """Test household pellet heating building sizer composed file for a single day."""
    _run_composed_building_sizer("household_pellets_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_district_heating(building_sizer_result_directory: str) -> None:
    """Test household district heating building sizer composed file for a single day."""
    _run_composed_building_sizer("household_district_heating_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_wood_chips_heating(building_sizer_result_directory: str) -> None:
    """Test household wood chips heating building sizer composed file for a single day."""
    _run_composed_building_sizer("household_wood_chips_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_hydrogen_heating(building_sizer_result_directory: str) -> None:
    """Test household hydrogen boiler building sizer composed file for a single day."""
    _run_composed_building_sizer("household_hydrogen_boiler_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_electric_heating(building_sizer_result_directory: str) -> None:
    """Test household electric heating building sizer composed file for a single day."""
    _run_composed_building_sizer("household_electric_heating_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_gas_solar_thermal_heating(building_sizer_result_directory: str) -> None:
    """Test household gas with solar thermal building sizer composed file for a single day."""
    _run_composed_building_sizer("household_gas_solar_thermal_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_heatpump_solar_thermal_heating(building_sizer_result_directory: str) -> None:
    """Test household heat pump with solar thermal building sizer composed file for a single day."""
    _run_composed_building_sizer("household_heatpump_solar_thermal_building_sizer", building_sizer_result_directory)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_heatpump_car(building_sizer_result_directory: str) -> None:
    """Test household heat pump with EV building sizer composed file for a single day."""
    _run_composed_building_sizer("household_heatpump_car_building_sizer", building_sizer_result_directory)


#: The eleven canonical composed building-sizer household files that include a house battery.
BUILDING_SIZER_COMPOSED_FILES: tuple[str, ...] = (
    "household_district_heating_building_sizer.composed.energy_system.yaml",
    "household_electric_heating_building_sizer.composed.energy_system.yaml",
    "household_gas_building_sizer.composed.energy_system.yaml",
    "household_gas_solar_thermal_building_sizer.composed.energy_system.yaml",
    "household_heatpump_building_sizer.composed.energy_system.yaml",
    "household_heatpump_car_building_sizer.composed.energy_system.yaml",
    "household_heatpump_solar_thermal_building_sizer.composed.energy_system.yaml",
    "household_hydrogen_boiler_building_sizer.composed.energy_system.yaml",
    "household_oil_building_sizer.composed.energy_system.yaml",
    "household_pellets_building_sizer.composed.energy_system.yaml",
    "household_wood_chips_building_sizer.composed.energy_system.yaml",
)


@pytest.mark.base
@pytest.mark.parametrize("file_name", BUILDING_SIZER_COMPOSED_FILES)
def test_building_sizer_setup_sizes_its_battery_from_the_local_lpg_household(
    file_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches any of the eleven composed building-sizer files dropping the local-LPG household fact from its battery sizing.

    The local-LPG CHR01 profile uses 4,658 kWh/a, which sizes the battery at 25.5 kWh with a
    12.75 kW inverter; the shipped profile's 2,972 kWh/a would land at 16.5 kWh (8.25 kW). The
    occupancy's profile generator is answered here (``LocalLpgStandIn``) so the test stays fast and
    offline, while recording the calcspecs, household and year, the build's preparation asks for. Every
    composed file must resolve its battery to the local-LPG size and pass the run's year to the occupancy fact.
    """
    seen = LocalLpgStandIn.install(monkeypatch, 4_658.0)
    path = ENERGY_SYSTEMS_DIR / file_name
    parameters = SimulationParameters.one_day_only(2021, 60 * 15)
    parameters.result_directory = str(tmp_path / "results")

    with CalculationScope.open(label=str(path), run_directory=parameters.result_directory):
        built = build_energy_system(path, parameters)

    battery = built.configured.config_of("battery-battery-Battery")
    assert battery.custom_battery_capacity_generic_in_kilowatt_hour == 25.5
    assert battery.custom_pv_inverter_power_generic_in_watt == 12_750.0
    assert [(calcspec.household.name, calcspec.first_day) for calcspec in seen] == [("CHR01 Couple both at Work", "2021-01-01")]


@pytest.mark.base
def test_building_sizer_setup_refuses_a_module_config_path_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that a setup handed a module-config path that does not exist refuses the run.

    This is the headline behaviour of the fail-loud reader seen from where it matters: a run
    driven through ``initialize_from_python`` with a typo'd module-config path used to simulate
    the setup's shipped default household with only a warning, so the caller got a complete,
    plausible result for a configuration that had never been read. The refusal happens on the
    first statement of the setup, before any component is built, so no simulation runs here.

    A minimal synthetic setup exercises ``read_in_configs`` through ``initialize_from_python``
    directly, and the per-reason messages are covered in
    ``tests/building_sizer_utils/test_modular_household_config.py``.
    """
    missing_config_path = tmp_path / "typo_in_the_path.json"
    assert not missing_config_path.exists()

    module_name = "synthetic_module_config_setup"
    setup_path = tmp_path / f"{module_name}.py"
    setup_path.write_text(
        '"""Synthetic setup reading my_module_config."""\n'
        "from hisim.building_sizer_utils.interface_configs.modular_household_config import read_in_configs\n"
        "def setup_function(my_sim, my_simulation_parameters=None):\n"
        "    del my_simulation_parameters\n"
        "    read_in_configs(my_sim.my_module_config)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    try:
        with pytest.raises(ValueError) as refusal:
            hisim_main.initialize_from_python(
                str(setup_path),
                my_simulation_parameters=SimulationParameters.one_day_only(2021, 60 * 15),
                my_module_config=str(missing_config_path),
            )
    finally:
        sys.modules.pop(module_name, None)
    message = str(refusal.value)
    assert str(missing_config_path) in message
    assert "Could not open" in message


@pytest.mark.base
def test_no_cluster_cache_path_or_private_cache_variable_is_left_in_the_trees() -> None:
    """Catch a component or energy-system file naming a cluster cache path or a second cache variable again.

    Building-sizer setups used to probe two absolute paths of one cluster and redirect the
    run's caches there when the paths existed. Such a path makes a recording and a cold cache behave
    differently on that machine, and the two private variables the original bead proposed would split
    the cache directories again. The energy-system files must name no cache path and read no
    environment variable of their own: ``SimulationParameters.cache_locations()`` resolves the run's
    directories alone.
    """
    root = Path(__file__).resolve().parents[1]
    forbidden = re.compile(r"benchtop|hisim_inputs_cache_dir", re.IGNORECASE)
    excluded_dir = root / "hisim" / "inputs"
    hits = []
    for tree in ("examples", "hisim", "energy_systems"):
        tree_root = root / tree
        if not tree_root.is_dir():
            continue
        for candidate in sorted(tree_root.rglob("*")):
            if not candidate.is_file():
                continue
            if excluded_dir in candidate.parents:
                continue
            if any(part in ("__pycache__", "results") for part in candidate.relative_to(root).parts):
                continue
            raw = candidate.read_bytes()
            if b"\x00" in raw:
                continue
            for line_number, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), start=1):
                if forbidden.search(line):
                    hits.append(f"{candidate.relative_to(root)}:{line_number}:{line}")
    assert not hits, "cluster cache paths or private cache variables found:\n" + "\n".join(hits)

    energy_system_files = sorted((root / "energy_systems").glob("*.energy_system.yaml"))
    assert energy_system_files
    for energy_system_file in energy_system_files:
        source = energy_system_file.read_text(encoding="utf-8")
        assert "cache_dir_path" not in source, energy_system_file.name
        assert "cache_directories" not in source, energy_system_file.name

    composed_files = sorted((root / "energy_systems").glob("*_building_sizer.composed.energy_system.yaml"))
    assert composed_files


@pytest.mark.base
def test_occupancy_cache_entries_follow_hisim_cache_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fast check that occupancy cache entries resolve inside ``HISIM_CACHE_DIRECTORIES`` without a cluster override."""
    cache_directory = tmp_path / "cache"
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(cache_directory))
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    assert parameters.cache_locations().directories == (str(cache_directory),)

    config = lpg_connector.LpgHouseholdConfig.preset_couple_both_at_work("Household")
    config.data_acquisition_mode = lpg_connector.LpgDataAcquisitionMode.USE_COMPUTED_PROFILE
    [calcspec] = lpg_connector.LpgHouseholdConfig.calcspecs_of_the_households(config, parameters)
    entry = LpgProfileStore(parameters.cache_locations(), LocalPylpgSource(base_calculation_index=1)).entry_of(calcspec)
    assert Path(entry.path).parent == cache_directory

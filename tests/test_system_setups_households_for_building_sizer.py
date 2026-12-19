"""Tests for the household building-sizer system setups.

Each setup is run for a single day with the post-processing options the building
sizer relies on (OpEx/CapEx/KPI computation and writing the KPIs to JSON). Beyond
confirming that the simulation does not raise, every test also asserts that the
run actually produced its result artefacts in the result directory: the
``finished.flag`` completion marker and the ``all_kpis.json`` file written by
``PostProcessingOptions.WRITE_KPIS_TO_JSON``.  The ``all_kpis.json`` is then
loaded and checked to contain finite numeric KPI values, including the
``Total electricity consumption`` KPI that every household setup produces, so the
tests verify real post-processing output rather than only that the run did not
crash.

Five base-marked test families in this file run no simulation at all. Every building-sizer setup
refuses a zero rooftop photovoltaic share while the energy manager is switched on, every one of them
refuses an LPG household name the profile registry does not define instead of quietly dropping it,
the custom-weather setups route a custom weather file through ``WeatherConfig.for_data_file``, and
one setup also stands in for the fleet in refusing a module-config path it cannot read. Another
family checks with ``git grep`` that no source tree names a cluster cache path or private cache
variable and verifies that ``SimulationParameters.cache_locations()`` routes occupancy entries into
the run's declared cache directory. A ``utsp``-marked test runs one setup twice against a fresh
cache directory to pin cold creation and warm cache reuse end to end.
"""
import importlib
import json
import math
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hisim import hisim_main
from hisim import log
from hisim import utils
from hisim.building_sizer_utils.interface_configs.modular_household_config import (
    ModularHouseholdConfig,
    read_in_configs,
)
from hisim.caching import CacheSettings
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from hisim.sim_repository import SimRepository
from tests.testing_utils import TestingUtils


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


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_gas(building_sizer_result_directory: str) -> None:
    """Test household gas building sizer setup for a single day."""
    path = "../system_setups/household_gas_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_oil(building_sizer_result_directory: str) -> None:
    """Test household oil building sizer setup for a single day."""
    path = "../system_setups/household_oil_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_heatpump(building_sizer_result_directory: str) -> None:
    """Test household heat pump building sizer setup for a single day."""
    path = "../system_setups/household_heatpump_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_pellet_heating(building_sizer_result_directory: str) -> None:
    """Test household pellet heating building sizer setup for a single day."""
    path = "../system_setups/household_pellets_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_district_heating(building_sizer_result_directory: str) -> None:
    """Test household district heating building sizer setup for a single day."""
    path = "../system_setups/household_district_heating_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_wood_chips_heating(building_sizer_result_directory: str) -> None:
    """Test household wood chips heating building sizer setup for a single day."""
    path = "../system_setups/household_wood_chips_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_hydrogen_heating(building_sizer_result_directory: str) -> None:
    """Test household hydrogen boiler building sizer setup for a single day."""
    path = "../system_setups/household_hydrogen_boiler_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_electric_heating(building_sizer_result_directory: str) -> None:
    """Test household electric heating building sizer setup for a single day."""
    path = "../system_setups/household_electric_heating_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_gas_solar_thermal_heating(building_sizer_result_directory: str) -> None:
    """Test household gas with solar thermal building sizer setup for a single day."""
    path = "../system_setups/household_gas_solar_thermal_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_heatpump_solar_thermal_heating(building_sizer_result_directory: str) -> None:
    """Test household heat pump with solar thermal building sizer setup for a single day."""
    path = "../system_setups/household_heatpump_solar_thermal_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


@pytest.mark.system_setups
@utils.measure_execution_time
def test_household_heatpump_car(building_sizer_result_directory: str) -> None:
    """Test household heat pump with EV building sizer setup for a single day."""
    path = "../system_setups/household_heatpump_car_building_sizer.py"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(building_sizer_result_directory))
    log.information(os.getcwd())
    _assert_kpi_artefacts_written(building_sizer_result_directory, path)


#: The eleven building-sizer setups paired with the ``ModularHouseholdConfig`` factory whose
#: heating system each one accepts. Every setup refuses a heating system other than its own before
#: it reaches anything else, so a test that wants to drive a setup past that check has to start
#: from this setup's own default configuration. Shared by the configuration-refusal and
#: module-config tests below so a new setup is added to all of them at once.
BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS: list[tuple[str, str]] = [
    ("household_district_heating_building_sizer.py", "get_default_config_for_household_district_heating"),
    ("household_electric_heating_building_sizer.py", "get_default_config_for_household_electric_heating"),
    ("household_gas_building_sizer.py", "get_default_config_for_household_gas"),
    ("household_gas_solar_thermal_building_sizer.py", "get_default_config_for_household_gas_solar_thermal"),
    ("household_heatpump_building_sizer.py", "get_default_config_for_household_heatpump"),
    ("household_heatpump_car_building_sizer.py", "get_default_config_for_household_heatpump"),
    (
        "household_heatpump_solar_thermal_building_sizer.py",
        "get_default_config_for_household_heatpump_solar_thermal",
    ),
    ("household_hydrogen_boiler_building_sizer.py", "get_default_config_for_household_hydrogen"),
    ("household_oil_building_sizer.py", "get_default_config_for_household_oil"),
    ("household_pellets_building_sizer.py", "get_default_config_for_household_pellet"),
    ("household_wood_chips_building_sizer.py", "get_default_config_for_household_wood_chips"),
]


class _StopAfterConfigResolution(Exception):
    """Signal that a setup resolved its config and reached the first simulator mutation."""


class _ConfigOnlySimulator:
    """Minimal simulator stub covering setup kind declaration, config resolution and parameter setup."""

    def __init__(self, my_module_config: str | None) -> None:
        self.my_module_config = my_module_config

    def declare_setup_kind(self, setup_kind: object) -> None:
        """Accept the setup kind without recording it on this config-only stub."""
        del setup_kind

    def set_simulation_parameters(self, simulation_parameters: object) -> None:
        """Stop the setup before it builds a component."""
        del simulation_parameters
        raise _StopAfterConfigResolution


def _load_setup_function(setup_file_name: str):
    """Import a setup module from ``system_setups`` and return its ``setup_function``."""
    module = importlib.import_module(f"system_setups.{setup_file_name.removesuffix('.py')}")
    return module.setup_function


class _BatteryCaptured(Exception):
    """Signal that a setup resolved its battery configuration."""

    def __init__(self, config: Any) -> None:
        """Stores the battery configuration captured at construction."""
        super().__init__()
        self.config = config


class _BatteryCaptureSimulator:
    """Minimal simulator stub that adds components nowhere and carries the run's repository."""

    def __init__(self) -> None:
        """Creates an empty repository the setup's occupancy fact can reach."""
        self.my_module_config = None
        self.simulation_repository = SimRepository()
        self.simulation_parameters: SimulationParameters | None = None

    def declare_setup_kind(self, setup_kind: object) -> None:
        """Accept the setup kind."""
        del setup_kind

    def set_simulation_parameters(self, simulation_parameters: SimulationParameters) -> None:
        """Store the run parameters the setup works with."""
        self.simulation_parameters = simulation_parameters

    def add_component(self, component: object, connect_automatically: bool = False) -> None:
        """Accept a component without building the simulator's wiring."""
        del component, connect_automatically


@pytest.mark.base
@pytest.mark.parametrize(
    "setup_file_name, default_config_getter_name",
    BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS,
    ids=[setup_file_name for setup_file_name, _ in BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS],
)
def test_building_sizer_setup_sizes_its_battery_from_the_local_lpg_household(
    setup_file_name: str,
    default_config_getter_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches any of the eleven setups dropping the local-LPG household fact from its battery sizing.

    The local-LPG CHR01 profile uses 4,658 kWh/a, which sizes the battery at 7.5 kWh with a
    3.75 kW inverter; the shipped profile's 2,972 kWh/a would land at the 5.0 kWh floor. The
    occupancy's profile generator is answered here so the test stays fast and offline, while
    recording the mode and year the setup asks it for. Every setup must resolve its battery to
    the local-LPG size and pass the run's year to the occupancy fact.
    """
    from hisim.components import advanced_battery_bslib
    from hisim.components.loadprofilegenerator_utsp_connector import (
        LpgDataAcquisitionMode,
        UtspLpgConnector,
    )

    del default_config_getter_name
    seen: list[tuple[object, int]] = []

    def fixed_consumption(
        cls: type[UtspLpgConnector],
        config: object,
        parameters: SimulationParameters,
        **_options: object,
    ) -> tuple[float]:
        """Returns one watt value whose 60 s minutes sum to the local-LPG CHR01 yearly 4,658 kWh."""
        del cls, _options
        seen.append((getattr(config, "data_acquisition_mode"), parameters.year))
        return (4_658.0 * 60_000.0,)

    def capture_battery(
        self: object,
        my_simulation_parameters: SimulationParameters | None = None,
        config: Any = None,
        **_options: object,
    ) -> None:
        """Stops at the battery's construction and keeps its resolved configuration."""
        del self, my_simulation_parameters, _options
        raise _BatteryCaptured(config)

    monkeypatch.setattr(UtspLpgConnector, "electricity_consumption_of", classmethod(fixed_consumption))
    monkeypatch.setattr(advanced_battery_bslib.Battery, "__init__", capture_battery)
    setup_function = _load_setup_function(setup_file_name)
    parameters = SimulationParameters.one_day_only(2021, 60 * 15)

    with pytest.raises(_BatteryCaptured) as captured:
        setup_function(_BatteryCaptureSimulator(), parameters)

    battery = captured.value.config
    assert battery.custom_battery_capacity_generic_in_kilowatt_hour == 7.5
    assert battery.custom_pv_inverter_power_generic_in_watt == 3_750.0
    assert seen == [(LpgDataAcquisitionMode.USE_LOCAL_LPG, 2021)]


@pytest.mark.base
@pytest.mark.parametrize(
    "setup_file_name, default_config_getter_name",
    BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS,
    ids=[setup_file_name for setup_file_name, _ in BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS],
)
def test_building_sizer_setup_keeps_module_config_a_path_string_or_none(
    setup_file_name: str, default_config_getter_name: str, tmp_path: Path
) -> None:
    """All eleven household building-sizer setups leave ``my_module_config`` a path string or ``None``.

    Nine setups used to overwrite ``my_sim.my_module_config`` with the decoded default config
    dict on the fallback path while ``household_heatpump_building_sizer.py`` and
    ``household_heatpump_car_building_sizer.py`` left it alone, so downstream readers saw a
    different type depending on the sibling. The attribute holds only the caller's path string
    or ``None``: on the fallback it stays ``None`` and with a config file it stays the same path
    string. The stub stops each setup as soon as its config is resolved, before any component is
    built, so the test stays fast while exercising the real setup code.
    """
    setup_function = _load_setup_function(setup_file_name)
    one_day_parameters = SimulationParameters.one_day_only(2021, 60 * 15)

    fallback_simulator = _ConfigOnlySimulator(my_module_config=None)
    with pytest.raises(_StopAfterConfigResolution):
        setup_function(fallback_simulator, one_day_parameters)
    assert fallback_simulator.my_module_config is None

    household_config = getattr(ModularHouseholdConfig, default_config_getter_name)()
    config_path = tmp_path / "configured_household.json"
    config_path.write_text(json.dumps(household_config.to_dict()), encoding="utf8")
    configured_simulator = _ConfigOnlySimulator(my_module_config=str(config_path))
    with pytest.raises(_StopAfterConfigResolution):
        setup_function(configured_simulator, one_day_parameters)
    assert configured_simulator.my_module_config == str(config_path)


@pytest.mark.base
@pytest.mark.parametrize(
    "setup_file_name, default_config_getter_name",
    BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS,
    ids=[setup_file_name for setup_file_name, _ in BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS],
)
def test_building_sizer_setup_refuses_zero_pv_share_with_energy_manager(
    setup_file_name: str, default_config_getter_name: str, tmp_path: Path
) -> None:
    """Test that a zero rooftop share combined with the energy manager is refused up front.

    ``share_of_maximum_pv_potential = 0`` used to switch off the battery and the energy management
    system as a side effect, so the run quietly became the metered household while the module
    configuration still asked for the managed one. Every building-sizer setup now refuses the
    combination before it builds a single component, which is why this test needs no simulation: for
    each setup it takes that setup's own default ``ModularHouseholdConfig`` (named by
    ``default_config_getter_name``), sets the zero share and leaves the manager on, hands the written
    file to ``initialize_from_python`` and asserts that the refusal arrives and names both fields the
    caller has to decide between.
    """
    household_config = getattr(ModularHouseholdConfig, default_config_getter_name)()
    assert household_config.energy_system_config_ is not None
    household_config.energy_system_config_.share_of_maximum_pv_potential = 0.0
    household_config.energy_system_config_.use_battery_and_ems = True
    config_path = tmp_path / "zero_pv_share_with_ems.json"
    config_path.write_text(json.dumps(household_config.to_dict()), encoding="utf8")

    # read_in_configs now refuses a config it cannot read instead of answering None, but a config it
    # reads only partially would still leave the setup with different values than this test wrote.
    # Reading the file back confirms the two fields under test really reach the setup.
    written_config = read_in_configs(str(config_path))
    assert written_config is not None and written_config.energy_system_config_ is not None
    assert written_config.energy_system_config_.share_of_maximum_pv_potential == 0.0
    assert written_config.energy_system_config_.use_battery_and_ems is True

    setup_path = Path(__file__).resolve().parents[1] / "system_setups" / setup_file_name
    with pytest.raises(ValueError) as refusal:
        hisim_main.initialize_from_python(
            str(setup_path),
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 60 * 15),
            my_module_config=str(config_path),
        )
    message = str(refusal.value)
    assert "share_of_maximum_pv_potential" in message
    assert "use_battery_and_ems" in message


@pytest.mark.base
@pytest.mark.parametrize(
    "setup_file_name, default_config_getter_name",
    BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS,
    ids=[setup_file_name for setup_file_name, _ in BUILDING_SIZER_SETUPS_AND_DEFAULT_CONFIGS],
)
def test_building_sizer_setup_refuses_an_unknown_lpg_household(
    setup_file_name: str, default_config_getter_name: str, tmp_path: Path
) -> None:
    """Test that a misspelled LPG household name is refused instead of quietly dropped.

    The occupancy block of every building-sizer setup used to skip any name the LPG household
    registry did not define, so a config asking for two households and misspelling one of them
    built a one-household building without a word about it. The name is now resolved by
    ``ArcheTypeConfig.resolve_lpg_households`` for all eleven setups, which refuses the unknown
    name. The refusal is raised before any component is built, so this test needs no simulation:
    it takes each setup's own default config (its heating system is checked first, and a foreign
    one would be refused before the households are read), adds a misspelled household beside a
    real one, and asserts the refusal names the typo and the registry the legal names live in.
    """
    household_config = getattr(ModularHouseholdConfig, default_config_getter_name)()
    assert household_config.archetype_config_ is not None
    household_config.archetype_config_.lpg_households = [
        "CHR01_Couple_both_at_Work",
        "CHR01_Couple_both_at_Wrok",
    ]
    config_path = tmp_path / "unknown_lpg_household.json"
    config_path.write_text(json.dumps(household_config.to_dict()), encoding="utf8")

    setup_path = Path(__file__).resolve().parents[1] / "system_setups" / setup_file_name
    with pytest.raises(ValueError) as refusal:
        hisim_main.initialize_from_python(
            str(setup_path),
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 60 * 15),
            my_module_config=str(config_path),
        )
    message = str(refusal.value)
    assert "CHR01_Couple_both_at_Wrok" in message
    assert "utspclient.helpers.lpgdata.Households" in message


#: The six building-sizer setups whose weather selection is checked with a custom weather file:
#: the pellet setup that used to parse its data source after the weather block, and the five
#: setups that indexed ``LocationEnum`` directly without a custom-file fallback.
BUILDING_SIZER_SETUPS_WITH_CUSTOM_WEATHER: list[tuple[str, str]] = [
    ("household_pellets_building_sizer.py", "get_default_config_for_household_pellet"),
    ("household_gas_solar_thermal_building_sizer.py", "get_default_config_for_household_gas_solar_thermal"),
    ("household_heatpump_car_building_sizer.py", "get_default_config_for_household_heatpump"),
    (
        "household_heatpump_solar_thermal_building_sizer.py",
        "get_default_config_for_household_heatpump_solar_thermal",
    ),
    ("household_hydrogen_boiler_building_sizer.py", "get_default_config_for_household_hydrogen"),
    ("simple_air_conditioner_household_building_sizer.py", "get_default_config_for_household_heatpump"),
]


class _ReachedBuildingConstruction(Exception):
    """Sentinel raised where the setup starts building components, after its weather config."""


@pytest.mark.base
@pytest.mark.parametrize(
    "setup_file_name, default_config_getter_name",
    BUILDING_SIZER_SETUPS_WITH_CUSTOM_WEATHER,
    ids=[setup_file_name for setup_file_name, _ in BUILDING_SIZER_SETUPS_WITH_CUSTOM_WEATHER],
)
def test_building_sizer_setup_reads_a_custom_weather_file(
    setup_file_name: str,
    default_config_getter_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A custom weather file must reach ``WeatherConfig.for_data_file`` in every one of these setups.

    The pellet setup parsed ``weather_datasource`` only after the weather config had already
    looked for a fallback file, so its custom-file branch could never run. The other five setups
    indexed ``LocationEnum[weather_location]`` directly, which raises ``KeyError`` for the
    non-catalogue label a custom weather file gets. Each setup is stopped at the building-config
    preset, after its weather config is created, so this test stays fast and proves the weather
    selection rather than only that a later component was reached.
    """
    from hisim.components import building, weather

    weather_file = tmp_path / "mro.epw"
    weather_file.write_text("custom weather placeholder", encoding="utf8")
    household_config = getattr(ModularHouseholdConfig, default_config_getter_name)()
    assert household_config.archetype_config_ is not None
    household_config.archetype_config_.weather_location = None
    household_config.archetype_config_.weather_try_region = None
    household_config.archetype_config_.weather_filepath = str(weather_file)
    household_config.archetype_config_.weather_datasource = weather.WeatherDataSourceEnum.EPW.name
    config_path = tmp_path / "custom_weather.json"
    config_path.write_text(json.dumps(household_config.to_dict()), encoding="utf8")

    recorded_configs: list[weather.WeatherConfig] = []
    original_for_data_file = weather.WeatherConfig.for_data_file

    def record_for_data_file(
        cls: type[weather.WeatherConfig],
        name: str,
        path: str,
        data_source: weather.WeatherDataSourceEnum,
        heating_reference_temperature_in_celsius: float,
    ) -> weather.WeatherConfig:
        del cls
        config = original_for_data_file(
            name, path, data_source, heating_reference_temperature_in_celsius
        )
        recorded_configs.append(config)
        return config

    def stop_at_building_construction(*args: object, **kwargs: object) -> None:
        raise _ReachedBuildingConstruction()

    monkeypatch.setattr(
        weather.WeatherConfig, "for_data_file", classmethod(record_for_data_file)
    )
    monkeypatch.setattr(
        building.BuildingConfig,
        "preset_german_single_family_home",
        stop_at_building_construction,
    )

    setup_path = Path(__file__).resolve().parents[1] / "system_setups" / setup_file_name
    simulation_parameters = SimulationParameters.one_day_only(2021, 60 * 15)
    simulation_parameters.result_directory = str(tmp_path / "results")
    with pytest.raises(_ReachedBuildingConstruction):
        hisim_main.initialize_from_python(
            str(setup_path),
            my_simulation_parameters=simulation_parameters,
            my_module_config=str(config_path),
        )

    assert len(recorded_configs) == 1
    weather_config = recorded_configs[0]
    assert weather_config.data_source is weather.WeatherDataSourceEnum.EPW
    assert weather_config.source_path == str(weather_file)
    assert weather_config.location == "mro"
    assert weather_config.heating_reference_temperature_in_celsius == -7.0


@pytest.mark.base
def test_building_sizer_setup_refuses_a_module_config_path_it_cannot_read(tmp_path: Path) -> None:
    """Test that a setup handed a module-config path that does not exist refuses the run.

    This is the headline behaviour of the fail-loud reader seen from where it matters: a run
    driven through ``initialize_from_python`` with a typo'd module-config path used to simulate
    the setup's shipped default household with only a warning, so the caller got a complete,
    plausible result for a configuration that had never been read. The refusal happens on the
    first statement of the setup, before any component is built, so no simulation runs here.

    The heat-pump sizer stands in for all thirteen callers: the reading is done by the shared
    ``read_in_configs``, not per setup, and the per-reason messages are covered directly in
    ``tests/building_sizer_utils/test_modular_household_config.py``.
    """
    missing_config_path = tmp_path / "typo_in_the_path.json"
    assert not missing_config_path.exists()

    setup_path = Path(__file__).resolve().parents[1] / "system_setups" / "household_heatpump_building_sizer.py"
    with pytest.raises(ValueError) as refusal:
        hisim_main.initialize_from_python(
            str(setup_path),
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 60 * 15),
            my_module_config=str(missing_config_path),
        )
    message = str(refusal.value)
    assert str(missing_config_path) in message
    assert "Could not open" in message


@pytest.mark.base
def test_no_cluster_cache_path_or_private_cache_variable_is_left_in_the_trees() -> None:
    """Catch a setup, component or twin naming a cluster cache path or a second cache variable again.

    Eleven building-sizer setups used to probe two absolute paths of one cluster and redirect the
    run's caches there when the paths existed. Such a path makes a recording and a cold cache behave
    differently on that machine, and the two private variables the original bead proposed would split
    the cache directories again. The setups must name no cache path and read no environment variable
    of their own: ``SimulationParameters.cache_locations()`` resolves the run's directories alone.
    """
    import subprocess

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            "git",
            "grep",
            "-n",
            "-I",
            "-i",
            "-E",
            "benchtop|hisim_utsp_cache_dir|hisim_inputs_cache_dir",
            "--",
            "system_setups",
            "hisim",
            "energy_systems",
            ":!hisim/inputs",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    assert not result.stdout.strip(), f"cluster cache paths or private cache variables found:\n{result.stdout}"

    setups = sorted((root / "system_setups").glob("*_building_sizer.py"))
    assert setups
    for setup in setups:
        source = setup.read_text(encoding="utf-8")
        assert "cache_dir_path" not in source, setup.name
        assert "cache_directories" not in source, setup.name
        assert not any(reader in source for reader in ("os.environ", "getenv", "get_environment_variable")), setup.name


@pytest.mark.base
def test_occupancy_cache_entries_follow_hisim_cache_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fast check that occupancy cache entries resolve inside ``HISIM_CACHE_DIRECTORIES`` without a cluster override."""
    from hisim.components import loadprofilegenerator_utsp_connector as lpg_connector

    cache_directory = tmp_path / "cache"
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(cache_directory))
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    assert parameters.cache_locations().directories == (str(cache_directory),)

    config = lpg_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    config.data_acquisition_mode = lpg_connector.LpgDataAcquisitionMode.USE_LOCAL_LPG
    occupancy = lpg_connector.UtspLpgConnector(config=config, my_simulation_parameters=parameters)
    entries, _ = occupancy.minute_profile_cache_entries_of_households()
    assert len(entries) == 1
    assert Path(entries[0].path).parent == cache_directory


@pytest.mark.utsp
def test_building_sizer_caches_where_the_run_says_and_hits_the_cache_on_the_second_run(
    building_sizer_result_directory: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end check that a building sizer caches in ``HISIM_CACHE_DIRECTORIES`` and reuses entries on rerun.

    Marked ``utsp`` because a cold run in an empty cache directory executes the local LoadProfileGenerator.
    """
    cache_directory = tmp_path / "cache"
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(cache_directory))
    path = "../system_setups/household_gas_building_sizer.py"

    cold_directory = Path(building_sizer_result_directory) / "cold"
    cold_parameters = _make_building_sizer_simulation_parameters(str(cold_directory))
    hisim_main.main(path, cold_parameters)
    _assert_kpi_artefacts_written(str(cold_directory), path)
    assert cold_parameters.cache_locations().directories == (str(cache_directory),)
    cold_entries = {entry.name: entry.stat().st_mtime_ns for entry in cache_directory.glob("*.cache*")}
    assert any(name.startswith("UTSPConnector_") for name in cold_entries), "the occupancy wrote no cache entry"
    assert any(name.startswith("weather_series_") for name in cold_entries), "the weather wrote no cache entry"
    assert any(name.startswith("building_solar_gains_") for name in cold_entries), "the building wrote no cache entry"
    cold_log = (cold_directory / "hisim_simulation.log").read_text(encoding="utf-8")
    assert "LPG data is not in the cache" in cold_log

    warm_directory = Path(building_sizer_result_directory) / "warm"
    hisim_main.main(path, _make_building_sizer_simulation_parameters(str(warm_directory)))
    _assert_kpi_artefacts_written(str(warm_directory), path)
    warm_log = (warm_directory / "hisim_simulation.log").read_text(encoding="utf-8")
    assert "LPG data taken from cache." in warm_log
    assert "cache hit" in warm_log
    assert "LPG data is not in the cache" not in warm_log
    assert {entry.name: entry.stat().st_mtime_ns for entry in cache_directory.glob("*.cache*")} == cold_entries
    assert json.loads((cold_directory / "all_kpis.json").read_text(encoding="utf-8")) == json.loads(
        (warm_directory / "all_kpis.json").read_text(encoding="utf-8")
    )

files(name="test_data", sources=["*.yaml", "*.json"])

python_test_utils(
    name="test_utils",
)

python_sources()

python_tests(
    name="tests0",
    dependencies=[
        ":test_data",
        "energy_systems:files",
        "energy_systems/assemblies:library",
        "simulation_parameters:files",
        "roadmap/declarative_energy_systems:yamls",
        "tests/energy_systems:yamls",
        "tests/economics:fixtures",
        "tests/goldens:files",
        "tests/worked_examples:files",
        "golden_references:files",
        ".github:files",
        ".github/workflows:files",
        "system_docs:files",
        "hisim:schemas",
        "hisim/building_sizer_utils",
        "hisim/building_sizer_utils/interface_configs",
        "hisim/lpg",
        "hisim/postprocessing",
        "hisim/postprocessing/kpi_computation",
        "hisim/subcomponents",
        "hisim/components:all_components",
        "//:repo_metadata",
        "scripts:scripts",
        "scripts:script_files",
        "scripts:data",
        "scripts/duplicate_purposes:duplicate_purposes",
        "system_setups:system_setups",
        "system_setups:setup_files",
    ],
    overrides={
        # Cache-testing modules expect a clean/empty cache rather than the shared host cache
        "test_caching_client.py": {"extra_env_vars": ["HISIM_CACHE_DIRECTORIES="]},
        "test_caching_settings.py": {"extra_env_vars": ["HISIM_CACHE_DIRECTORIES="]},
        "test_generic_pv_system.py": {"extra_env_vars": ["HISIM_CACHE_DIRECTORIES="]},
        "test_lpg_minute_profile_cache.py": {"extra_env_vars": ["HISIM_CACHE_DIRECTORIES="]},
        "test_weather.py": {"extra_env_vars": ["HISIM_CACHE_DIRECTORIES="]},
        # Modules whose tests are 100% deselected by the PR marker expression (avoids pytest exit code 5)
        "test_controller_l2_district_ems_sort_source_weights.py": {"tags": ["excluded_from_pr"]},
        "test_lpg_households_of_the_service.py": {"tags": ["excluded_from_pr"]},
        "test_lpg_local_smoke.py": {"tags": ["excluded_from_pr"]},
        # Dynamic test-to-test and script data imports
        "test_energy_system_recording.py": {"dependencies": ["tests/test_component_kinds.py:tests0"]},
        "test_heat_pump_carnot_cop.py": {"dependencies": ["scripts/heat_pump_laws:files"]},
        "test_ledger_completeness_runs.py": {"dependencies": ["system_setups/economic_example"]},
        "test_more_advanced_heat_pump_hplib.py": {
            "dependencies": [
                "tests/test_heating_meter.py:tests0",
                "tests/test_time_resolution.py:tests0",
                "tests/test_controller_l2_energy_management_system.py:tests0",
            ]
        },
        # Repo-wide git / full-tree lint audits (run outside hermetic sandboxes)
        "test_calculation_state.py": {"tags": ["repo_lint"]},
        "test_ci_split.py": {"tags": ["repo_lint"]},
        "test_economics_import_lint.py": {"tags": ["repo_lint"]},
        "test_file_size.py": {"tags": ["repo_lint"]},
        "test_module_graph.py": {"tags": ["repo_lint"]},
        "test_p3_parity.py": {"tags": ["repo_lint"]},
        "test_python_version.py": {"tags": ["repo_lint"]},
        "test_renovisor_import_lint.py": {"tags": ["repo_lint"]},
        "test_time_resolution_tolerances.py": {"tags": ["repo_lint"]},
    },
)

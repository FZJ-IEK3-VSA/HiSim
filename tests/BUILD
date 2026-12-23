files(name="test_data", sources=["*.yaml", "*.json"])

python_test_utils(
    name="test_utils",
)

python_sources()

python_tests(
    name="tests0",
    # Keep global deps minimal so editing one component/script never invalidates unrelated tests!
    dependencies=[
        ":test_data",
        "energy_systems:files",
        "simulation_parameters:files",
        "roadmap/declarative_energy_systems:yamls",
        "tests/energy_systems:yamls",
        "hisim:schemas",
    ],
    overrides={
        # Legacy system_setups tests dynamically load system_setups/*.py via path
        ("test_system_setups_*.py", "test_simple_air_conditioner_household_building_sizer.py", "test_hisim_main_python.py", "test_ledger_completeness_runs.py"): {
            "dependencies": [
                "system_setups:system_setups",
                "system_setups:setup_files",
                "system_setups/economic_example",
                "hisim/building_sizer_utils",
                "hisim/building_sizer_utils/interface_configs",
                "hisim/components:all_components",
            ],
        },
        # Specific tests needing extra data / dynamic imports
        "test_building_sizer_kpi_writer.py": {"dependencies": ["hisim/building_sizer_utils", "hisim/building_sizer_utils/interface_configs"]},
        "test_postprocessing_options.py": {"dependencies": ["hisim/postprocessing", "hisim/building_sizer_utils/interface_configs"]},
        "test_building_characterization.py": {"dependencies": ["tests/goldens:files"]},
        "test_building_one_day_snapshot.py": {"dependencies": ["tests/goldens:files"]},
        "test_economics_report_goldens.py": {"dependencies": ["tests/goldens:files"]},
        "test_economics_stated_provenance.py": {"dependencies": ["tests/economics:fixtures"]},
        "test_economics_extraction.py": {"dependencies": ["hisim/components:all_components"]},
        "test_worked_examples.py": {"dependencies": ["tests/worked_examples:files"]},
        "test_worked_examples_converter.py": {"dependencies": ["tests/worked_examples:files"]},
        "test_compare_lpg_profiles.py": {"dependencies": ["hisim/lpg"]},
        ("test_golden_*.py", "test_runner.py", "test_heat_distribution_mixing.py", "test_battery_round_trip_band.py"): {
            "dependencies": ["golden_references:files", "scripts:scripts", "scripts:script_files", "scripts:data", "hisim/postprocessing/kpi_computation"],
        },
        ("test_beads_overview.py", "test_rename_bead_ids.py", "test_ci_usage.py", "test_ci_changes.py", "test_ci_test_image.py", "test_find_duplicate_purposes.py"): {
            "dependencies": ["scripts:scripts", "scripts:script_files", "scripts/duplicate_purposes:duplicate_purposes", "//:repo_metadata", ".github:files", ".github/workflows:files"],
        },
        ("test_job_markers.py", "test_postprocessing_options_are_taken_as_given.py", "test_energy_system_record.py"): {
            "dependencies": ["//:repo_metadata", "system_docs:files"],
        },
        # Dynamic test-to-test and script data imports
        "test_energy_system_recording.py": {"dependencies": ["tests/test_component_kinds.py:tests0"]},
        "test_heat_pump_carnot_cop.py": {"dependencies": ["scripts/heat_pump_laws:files"]},
        "test_more_advanced_heat_pump_hplib.py": {
            "dependencies": [
                "tests/test_heating_meter.py:tests0",
                "tests/test_time_resolution.py:tests0",
                "tests/test_controller_l2_energy_management_system.py:tests0",
            ]
        },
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

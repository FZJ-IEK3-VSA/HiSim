files(name="test_data", sources=["*.yaml", "*.json"])

python_test_utils(
    name="test_utils",
)

python_sources()

python_tests(
    name="tests0",
    # Keep global deps minimal so editing one component never invalidates unrelated tests!
    dependencies=[
        ":test_data",
        "hisim:schemas",
    ],
    overrides={
        ("test_battery_round_trip_band.py", "test_boiler_space_heating_balance.py", "test_boiler_type_assemblies.py", "test_car_driving.py", "test_chp_controller.py", "test_cli.py", "test_complete_energy_sankeys.py", "test_component_trace.py", "test_dhw_chain_time_resolution.py", "test_dhw_chain_twins.py", "test_emitter_sizing_twins.py", "test_ems_off_mode.py", "test_energy_balance_building.py", "test_energy_balance_car.py", "test_energy_balance_electricity.py", "test_energy_balance_generators.py", "test_energy_balance_heat_and_cooling.py", "test_energy_balance_hydrogen.py", "test_energy_balance_storages.py", "test_energy_manager_meter_agreement.py", "test_energy_manager_roles.py", "test_energy_system_classes.py", "test_energy_system_configure.py", "test_energy_system_constructor_arguments.py", "test_energy_system_dispatch.py", "test_energy_system_executor.py", "test_energy_system_explicit_sizes.py", "test_energy_system_grouping.py", "test_energy_system_groups.py", "test_energy_system_loader.py", "test_energy_system_lpg_household.py", "test_energy_system_main.py", "test_energy_system_record.py", "test_energy_system_recording.py", "test_energy_system_recording_fleet.py", "test_energy_system_recording_probe_parallel.py", "test_energy_system_recording_sized_together.py", "test_energy_system_schema.py", "test_energy_system_validation.py", "test_energy_system_variants.py", "test_energy_system_wiring.py", "test_explicit_state_controllers.py", "test_fluid_loops.py", "test_generic_boiler.py", "test_golden_matrix.py", "test_grouping_overview.py", "test_heat_distribution_mixing.py", "test_heat_pump_cooling_into_buffer.py", "test_heat_pump_cycle_estimate.py", "test_heat_pump_defrost_season.py", "test_heat_pump_flow_booking.py", "test_heat_pump_minus_ten_year.py", "test_heat_pump_time_resolution.py", "test_household_electricity_sizing_fact.py", "test_hpc_harness_run_one.py", "test_hpc_harness_runners.py", "test_ledger_completeness_runs.py", "test_meter_channels.py", "test_more_advanced_heat_pump_hplib.py", "test_multiple_pv_arrays.py", "test_p3_parity.py", "test_part_load_twins.py", "test_pv_cache_round_trip.py", "test_pv_mode_twin.py", "test_room_thermostat.py", "test_runner.py", "test_simple_air_conditioner_household_building_sizer.py", "test_simulation_window_contract.py", "test_sizing_energy_systems.py", "test_space_heating_buffer_twins.py", "test_space_heating_buffer_whole_step_refusal.py", "test_space_heating_time_resolution.py", "test_system_setups_households_for_building_sizer.py", "test_water_storage_installation_location.py", "test_water_storage_temperature_check.py", "test_weather.py",): {
            "dependencies": [
                "energy_systems:files",
                "simulation_parameters:files",
                "roadmap/declarative_energy_systems:yamls",
                "tests/energy_systems:yamls",
            ],
        },
        ("test_advanced_battery_bslib.py", "test_advanced_fuel_cell.py", "test_air_conditioner.py", "test_air_conditioner_sizing.py", "test_battery_controller.py", "test_battery_installation_location.py", "test_building.py", "test_building_both_set_points.py", "test_building_comfort_kpis.py", "test_building_device_heat.py", "test_building_energy_ports.py", "test_building_heating_demand.py", "test_building_internal_heat_gains_warning.py", "test_building_manual_calculation_thermal_conductances.py", "test_building_one_day_snapshot.py", "test_building_preparation.py", "test_building_scalability_with_factor.py", "test_building_sizer_kpi_writer.py", "test_building_start_of_step_indoor_temperature.py", "test_building_theoretical_thermal_demand.py", "test_building_thermal_mass_energy_balance.py", "test_building_window_airing.py", "test_building_window_opening.py", "test_building_with_external_u_values.py", "test_caching_local.py", "test_caching_settings.py", "test_capex_computation.py", "test_component.py", "test_component_id.py", "test_component_identity_by_address.py", "test_component_kinds.py", "test_controller_l1_fuel_cell.py", "test_controller_l1_generic_electrolyzer.py", "test_controller_l2_energy_management_system.py", "test_controller_l2_energy_management_system_preparation.py", "test_controller_l2_ptx_ems_display_config.py", "test_controller_l2_xtp_fuel_cell_ems.py", "test_csvloader.py", "test_dhw_storage_node.py", "test_dual_circuit_system.py", "test_duplicate_component_feeds.py", "test_economics_bridge.py", "test_economics_declaration_gate.py", "test_electricity_meter.py", "test_electricity_meter_ports.py", "test_energy_port_flag_agreement.py", "test_example_component.py", "test_example_storage.py", "test_example_template.py", "test_example_transformer.py", "test_exp_cpu_independent.py", "test_finite_results.py", "test_fuel_meter.py", "test_gas_meter.py", "test_generic_boiler_opex.py", "test_generic_car.py", "test_generic_chp.py", "test_generic_district_heating.py", "test_generic_electric_heating.py", "test_generic_electrolyzer_and_h2_storage.py", "test_generic_electrolyzer_h2.py", "test_generic_fuel_cell.py", "test_generic_gas_heater.py", "test_generic_heat_pump.py", "test_generic_pv_system.py", "test_heat_distribution_pump.py", "test_heat_distribution_system.py", "test_heat_pump_backup_rod.py", "test_heat_pump_defrost.py", "test_heat_pump_dhw_controller.py", "test_heat_pump_dhw_part_load.py", "test_heat_pump_outlet_control.py", "test_heat_pump_pv_mode.py", "test_heat_pump_space_heating_minimum_power.py", "test_heat_pump_space_heating_part_load.py", "test_heat_pump_switch_on_floor.py", "test_heating_curve.py", "test_heating_meter.py", "test_hisim_main_python.py", "test_hot_water_priority_limit.py", "test_hydronics.py", "test_kpi_address.py", "test_kpi_preparation.py", "test_lpg_household_no_downgrade.py", "test_lpg_minute_profile_cache.py", "test_lpg_service_settings.py", "test_more_advanced_heat_pump_hplib_only_space_heating.py", "test_night_setback_controller.py", "test_output_aggregation.py", "test_part_load_threshold.py", "test_postprocessing_monthly_export.py", "test_postprocessing_options.py", "test_postprocessing_region.py", "test_postprocessing_run_metadata.py", "test_preparation_declarations.py", "test_pv_preparation.py", "test_random_numbers.py", "test_sankey_figure_renderer.py", "test_sim_repository.py", "test_simple_air_conditioner.py", "test_simple_heat_source.py", "test_simple_hot_water_storage.py", "test_simulation_parameters_library.py", "test_simulation_with_and_without_simulation_params.py", "test_simulator_get_std_results.py", "test_simulator_pass_limit.py", "test_simulator_progress.py", "test_simulator_result_directory.py", "test_simulator_simulation_parameters.py", "test_simulator_warm_start.py", "test_sizing.py", "test_solar_thermal_system.py", "test_start_of_step_part_load_controllers.py", "test_storage_circuit_wiring.py", "test_storage_start_values.py", "test_sumbuilder.py", "test_system_chart_build_graph.py", "test_system_setups_automatic_default_connections.py", "test_system_setups_basic_household_network_chart.py", "test_system_setups_default_connections.py", "test_tariff_provider.py", "test_time_resolution.py", "test_transformer_rectifier.py", "test_weather_epw.py", "test_weather_humidity.py", "test_weather_preparation.py", "test_weather_producer.py", "test_weather_year.py", "test_window_offset.py", "test_write_guard.py",): {
            "dependencies": ["simulation_parameters:files"],
        },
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
        "test_csvloader.py": {"dependencies": ["hisim/inputs:root_data"]},
        ("test_golden_*.py", "test_runner.py", "test_heat_distribution_mixing.py", "test_battery_round_trip_band.py"): {
            "dependencies": ["golden_references:files", "scripts:scripts", "scripts:script_files", "scripts:data", "hisim/postprocessing/kpi_computation"],
        },
        ("test_beads_overview.py", "test_rename_bead_ids.py", "test_ci_usage.py", "test_ci_changes.py", "test_ci_test_image.py", "test_find_duplicate_purposes.py", "test_pr_stack_roller.py", "test_no_per_step_finite_checks.py", "test_energy_system_recording_probe_parallel.py"): {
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

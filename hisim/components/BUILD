python_sources(
    sources=["*.py", "!tariff_provider.py"],
    overrides={
        "generic_fuel_cell.py": {"dependencies": ["hisim/inputs:root_data"]},
        "generic_electrolyzer_and_h2_storage.py": {"dependencies": ["hisim/inputs:root_data"]},
        "lpg_household.py": {
            "dependencies": ["hisim/inputs:loadprofiles_predefined", "hisim/inputs:smart_devices"]
        },
    }
)

# By itself, because no energy system uses it: in all_components a change of it would run every test that reads the energy systems.
# A test that imports it gets it from that import; one that walks through all components names this target.
python_sources(name="tariff_provider", sources=["tariff_provider.py"])

target(
    name="all_components",
    dependencies=[
        ":components",
        "hisim/components/advanced_battery_bslib",
        "hisim/components/air_conditioner",
        "hisim/components/building",
        "hisim/components/controller_l2_energy_management_system",
        "hisim/components/generic_boiler",
        "hisim/components/generic_car",
        "hisim/components/generic_chp",
        "hisim/components/generic_electrolyzer_h2",
        "hisim/components/generic_pv_system",
        "hisim/components/heat_distribution_system",
        "hisim/components/more_advanced_heat_pump",
        "hisim/components/shared",
        "hisim/components/solar_thermal_system",
        "hisim/components/stratified_dhw_storage",
        "hisim/components/stratified_hot_water_storage",
        "hisim/components/weather",
        "hisim/inputs:photovoltaic",
        "hisim/inputs:smart_devices",
        "hisim/inputs:chp_system",
        "hisim/inputs:price_signal",
        "hisim/inputs:root_data",
        "hisim/inputs:loadprofiles",
    ],
)

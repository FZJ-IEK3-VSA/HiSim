python_sources(
    overrides={
        "generic_fuel_cell.py": {"dependencies": ["hisim/inputs:root_data"]},
        "generic_electrolyzer_h2.py": {"dependencies": ["hisim/inputs:root_data"]},
        "generic_electrolyzer_and_h2_storage.py": {"dependencies": ["hisim/inputs:root_data"]},
        "lpg_household.py": {
            "dependencies": ["hisim/inputs:loadprofiles_predefined", "hisim/inputs:smart_devices"]
        },
    }
)

target(
    name="all_components",
    dependencies=[
        ":components",
        "hisim/components/building",
        "hisim/components/generic_chp",
        "hisim/components/generic_pv_system",
        "hisim/components/more_advanced_heat_pump",
        "hisim/components/shared",
        "hisim/components/stratified_dhw_storage",
        "hisim/components/weather",
        "hisim/inputs:photovoltaic",
        "hisim/inputs:smart_devices",
        "hisim/inputs:chp_system",
        "hisim/inputs:price_signal",
        "hisim/inputs:root_data",
        "hisim/inputs:loadprofiles",
    ],
)

python_sources(
    overrides={
        "loadprofilegenerator_utsp_connector.py": {"dependencies": ["hisim/inputs:loadprofiles"]},
        "configuration.py": {"dependencies": ["hisim/inputs:costs_and_emissions"]},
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
        "hisim/components/weather",
    ],
)

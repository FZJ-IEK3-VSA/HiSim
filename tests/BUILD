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
        "simulation_parameters:files",
        "roadmap/declarative_energy_systems:yamls",
        "tests/energy_systems:yamls",
        "tests/economics:fixtures",
        "golden_references:files",
        ".github/workflows:files",
        "system_docs:files",
        "hisim:schemas",
        "hisim/building_sizer_utils",
        "hisim/lpg",
        "hisim/postprocessing",
        "hisim/postprocessing/kpi_computation",
        "hisim/subcomponents",
        "hisim/components:all_components",
        "//:repo_metadata",
        "scripts:scripts",
        "scripts:script_files",
        "scripts/duplicate_purposes:duplicate_purposes",
        "system_setups:system_setups",
        "system_setups:setup_files",
    ],
)

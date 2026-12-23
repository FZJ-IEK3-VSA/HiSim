python_test_utils(
    name="test_utils",
)

python_sources()

python_tests(
    name="tests0",
    dependencies=[
        "energy_systems:files",
        "simulation_parameters:files",
        "roadmap/declarative_energy_systems:yamls",
        "tests/energy_systems:yamls",
        "hisim:schemas",
        "//:repo_metadata",
        "scripts:script_files",
        "system_setups:setup_files",
    ],
)

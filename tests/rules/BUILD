python_sources()

python_tests(
    name="tests",
    dependencies=[
        "energy_systems:files",
        "energy_systems/assemblies:library",
        "simulation_parameters:files",
        "hisim:schemas",
    ],
    overrides={
        "test_direct_tests.py": {"tags": ["repo_lint"]},
    },
)

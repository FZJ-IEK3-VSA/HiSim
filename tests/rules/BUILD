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
        "test_declarations.py": {"tags": ["repo_lint"]},
        "test_direct_tests.py": {"tags": ["repo_lint"]},
        "test_inventory.py": {"tags": ["repo_lint"]},
    },
)

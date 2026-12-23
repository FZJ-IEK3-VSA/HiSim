files(name="mock_assemblies", sources=["mock_assemblies/**/*"])
files(name="sim_yamls", sources=["*.yaml"])

python_sources(
    overrides={
        "helpers.py": {
            "dependencies": [
                ":mock_assemblies",
                ":sim_yamls",
                ":assemblies",
                "energy_systems:files",
                "energy_systems/assemblies:library",
                "hisim:schemas",
            ]
        },
    }
)

python_test_utils(name="test_utils")

python_tests(
    name="tests",
    dependencies=[
        ":sim_yamls",
        "energy_systems:files",
        "energy_systems/assemblies:library",
        "hisim:schemas",
        "scripts:scripts",
    ],
)

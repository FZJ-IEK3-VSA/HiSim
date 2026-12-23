files(name="mock_assemblies", sources=["mock_assemblies/**/*"])

python_sources(
    overrides={
        "helpers.py": {
            "dependencies": [
                ":mock_assemblies",
                ":assemblies",
                "energy_systems/assemblies:library",
                "hisim:schemas",
            ]
        },
    }
)

python_test_utils(name="test_utils")

python_tests(
    name="tests",
    dependencies=["hisim:schemas"],
)

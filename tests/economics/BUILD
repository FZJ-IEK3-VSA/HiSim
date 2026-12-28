files(name="fixtures", sources=["**/*.json", "**/*.yaml"])

python_sources()

python_tests(
    name="tests",
    dependencies=[":fixtures"],
    overrides={
        "test_every_grant_limit.py": {"dependencies": [":fixtures", "hisim/subsidy_catalog:data"]},
        "test_port_energies.py": {"dependencies": [":fixtures", "hisim/economics:economics"]},
        "test_subsidy_once_per_dwelling.py": {"dependencies": [":fixtures", "hisim/subsidy_catalog:data"]},
    },
)

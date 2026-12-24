files(name="fixtures", sources=["**/*.json", "**/*.yaml"])

python_sources()

python_tests(
    name="tests",
    dependencies=[":fixtures"],
    overrides={
        "test_port_energies.py": {"dependencies": [":fixtures", "hisim/economics:economics"]},
    },
)

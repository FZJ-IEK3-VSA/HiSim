files(name="fixtures", sources=["v1_mockup/**/*"])
files(name="issue126_files", sources=["issue126_rob_s00821/**/*"])

python_sources()

python_test_utils(name="test_utils")

python_tests(
    name="tests",
    dependencies=[
        ":fixtures",
        "roadmap/renovisor:files",
    ],
    overrides={
        "test_cache_directories.py": {"extra_env_vars": ["HISIM_CACHE_DIRECTORIES="]},
        "test_contract.py": {"tags": ["repo_lint"]},
        "test_issue126_rob_s00821.py": {
            "dependencies": [
                ":fixtures",
                ":issue126_files",
                "energy_systems:files",
                "roadmap/renovisor:files",
            ]
        },
        # reads the KPI names out of this file's text, so nothing imports it for the test
        "test_kpis.py": {
            "dependencies": [
                ":fixtures",
                "hisim/postprocessing/kpi_computation/kpi_preparation.py",
                "roadmap/renovisor:files",
            ]
        },
        "test_report.py": {"tags": ["repo_lint"]},
        "test_run.py": {"tags": ["repo_lint"]},
    },
)

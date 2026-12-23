files(name="fixtures", sources=["v1_mockup/**/*"])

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
    },
)

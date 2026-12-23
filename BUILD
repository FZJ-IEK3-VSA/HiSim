python_requirements(
    name="reqs",
    source="requirements.txt",
    module_mapping={
        "pyloadprofilegenerator": ["pylpg"],
        "PyYAML": ["yaml"],
        "Pillow": ["PIL"],
        "python-dotenv": ["dotenv"],
        "ruamel.yaml": ["ruamel"],
        "oemof.thermal": ["oemof"],
        "numpy_financial": ["numpy_financial"],
        "dataclasses_json": ["dataclasses_json"],
        "ordered_set": ["ordered_set"],
    },
)

files(
    name="setup_py",
    sources=["setup.py"],
)

files(
    name="repo_metadata",
    sources=[
        "Dockerfile",
        "Dockerfile.test",
        "setup.py",
        "setup.cfg",
        "pyproject.toml",
        "pytest.ini",
        "mypy.ini",
        "mypy_moderate.ini",
        "requirements.txt",
        "requirements-ci-linters.txt",
        ".beads/issues.jsonl",
    ],
)

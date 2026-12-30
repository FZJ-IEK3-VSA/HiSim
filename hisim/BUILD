python_sources()

files(name="schemas", sources=["*.schema.json"])

# Committed component records (RECORD_<ClassName>.md), read by the criteria and generated-table checks.
files(name="component_records", sources=["**/RECORD_*.md"])

# Every data file an installed HiSim reads, for the test that compares them with setup.py. One pattern instead of the
# targets of the folders, so that the test also sees a file in a new folder.
files(
    name="packaged_data",
    sources=[f"**/*.{suffix}" for suffix in ("csv", "jpg", "json", "png", "vendored", "yaml")] + ["!inputs/**"],
)

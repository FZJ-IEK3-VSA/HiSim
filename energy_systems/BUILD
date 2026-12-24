files(name="yamls", sources=["*.yaml", "*.md"])

target(
    name="files",
    dependencies=[
        ":yamls",
        "hisim/components:all_components",
    ],
)

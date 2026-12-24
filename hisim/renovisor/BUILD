files(name="yamls", sources=["*.yaml"])

python_sources(
    dependencies=[
        ":yamls",
        "hisim/renovisor/contract:data",
        "hisim:schemas",
        "energy_systems:files",
        "energy_systems/assemblies:library",
        "simulation_parameters:files",
    ],
)

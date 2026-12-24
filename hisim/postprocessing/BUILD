files(name="report_assets", sources=["report/**/*"])

python_sources(
    dependencies=[":report_assets"],
    overrides={
        "postprocessing_main.py": {
            "dependencies": [
                "hisim/postprocessing/kpi_computation",
                "hisim/postprocessing/cost_and_emission_computation",
            ]
        },
    },
)

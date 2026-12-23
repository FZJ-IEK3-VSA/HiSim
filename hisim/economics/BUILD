files(name="json_data", sources=["*.json"])

python_sources(
    dependencies=[
        "hisim/economics/calculators",
        "hisim/economics/reporting",
        "hisim/economics/subsidies",
    ],
    overrides={
        "database.py": {"dependencies": ["hisim/cost_database:data"]},
        "input_labels.py": {"dependencies": [":json_data"]},
        "staged_document.py": {"dependencies": [":json_data"]},
    },
)

files(name="json_data", sources=["*.json"])

python_sources(
    overrides={
        "database.py": {"dependencies": ["hisim/cost_database:data"]},
        "input_labels.py": {"dependencies": [":json_data"]},
        "staged_document.py": {"dependencies": [":json_data"]},
        "tariffs.py": {"dependencies": ["hisim/cost_database:data"]},
    },
)

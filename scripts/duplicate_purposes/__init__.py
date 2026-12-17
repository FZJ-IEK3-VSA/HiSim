"""Support modules for ``scripts/find_duplicate_purposes.py``.

The package separates the scanner into models, extraction, candidate generation, judging and
report rendering so no module exceeds the repository's code-line limit. The command-line entry
point remains ``scripts/find_duplicate_purposes.py`` and re-exports the public types and functions
its tests use.
"""

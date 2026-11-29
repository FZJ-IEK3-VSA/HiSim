"""The Python references the Rust crates are checked against: what Rust must compute, computed in Python.

Each module states the JSON or the cache files a crate reads and computes from them, with HiSim's own code, what the
crate must return; the tests (``tests/test_rust_wiring.py``, ``tests/test_rust_wiring_plan.py``,
``tests/test_rust_wiring_rules.py``, ``tests/test_rust_cache_readers.py``) compare the two, and the hy4 tasks under
``tools/rust_agents/tasks/`` name these modules as their contract. They are tests of the engine, not part of it: no
module under ``hisim/`` imports them, and nothing of a simulation runs them.
"""

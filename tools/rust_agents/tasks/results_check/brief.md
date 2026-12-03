# Task: check a run's results in Rust as judge_the_results does

After the last step, before any KPI is computed, Python's post-processing judges the run's results
(`PostProcessor.judge_the_results`, `hisim/postprocessing/postprocessing_main.py`): it runs every setup rule of the stage
`AFTER_RUN` the run's kind does not waive, and refuses the run with one violation listing every fault. The rules are
`hisim/setup_rules/results.py` (every column finite, a row for every step, then the energy balance: every port finite,
every component's balance and every link closes, no fluid loop at fault, every column readable, no port on a node, every
port linked, every component declared or exempt, a heating-only loop never cools) and `hisim/setup_rules/meters.py`
(every meter publishes what the ports it reads moved). The energy balance they read is
`hisim/postprocessing/energy_balance/` (`ports.py`: the declared ports, their peers through the wiring, the meters'
readings and the fluid loops; `check.py`: each component's balance and each link; `meters.py`: each meter's balance;
`export.py`: `EnergyBalanceReport`, its `report()` as `balance_report.json` holds it, and `port_energies()`, the record
RenoVisor's lifecycle cost engine reads). The Sankeys (`sankey.py`) are not part of this task.

A run without Python must judge its results as Python does, or a RenoVisor run would trust results Python refuses
(bead 4fhq.37.10). Read those modules first, and what Rust already has: the run and its post-processing
(`rust/executor/src/postprocessing.rs`: `postprocess_finished_run`, `all_kpis_of_record`), the setup-rule registry and
its rules (`rust/energy_system/src/setup_rules_*.rs`), the post-processing crate (`rust/postprocessing/`) and every
component's declaration (`rust/component/src/declaration.rs`, each crate under `rust/components/`).

**What the declarations lack.** The balance reads, of every component, more than a Rust declaration states today: each
input's energy port (`ComponentInput(..., energy_port=)`, `hisim/component.py`), each input's and output's fluid-loop
channel and the component's port sets (`FluidLoopChannel`, `Component.port_sets`, `hisim/energy_port.py`), the exchanges
a meter publishes (`Component.metered_exchanges`) and why a component is exempt (`Exemptions.reason`: its kind, or the
class's `ENERGY_PORTS_EXEMPT_BECAUSE`). Add each to the shared declaration (`rust/component/src/declaration.rs`) in its
own clearly named field, and state it in every component crate of the heat-pump household, read from the Python class
of the same name; a component that states none of them is unchanged.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. **The energy balance**, in `rust/postprocessing/src/energy_balance/` mirroring `ports.py`, `check.py`, `meters.py`
   and `export.py` (without the Sankeys and without writing files): `DeclaredPorts`, `BalanceCheck`, `MeterCheck`,
   `EnergyBalanceReport` with `report()` and `port_energies()`, every number computed in Python's order of operations.

2. **The rules after the run**, mirroring `hisim/setup_rules/results.py` and `meters.py` in the crate that holds the
   setup-rule registry, each rule under its Python identifier (`AR-01` ...), with Python's `requires`, waivers by setup
   kind and messages; the violation is Python's (`NonFiniteResultsError`, `EnergyBalanceError` or `SetupRuleViolation`,
   the message as `SetupRuleRegistry.run` writes it, the "Not run" lines included).

3. **The join**, in `rust/executor/src/postprocessing.rs`: `judge_the_results` runs before the KPIs, as
   `PostProcessor.run` orders it, so `all_kpis_of_record`, `all_kpis_of_authored` and `hisim_main` refuse a run whose
   results the rules refuse.

4. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`): one pyfunction
   `results_check_of_record(record_text: &str, parameters_text: &str, path_roots_json: &str, cache_directories:
   Vec<String>, inputs_directory: &str, columns: Option<Vec<u8>>) -> String`: plan and run the record as
   `all_kpis_of_record` does and judge the run's results; given `columns` (a results table as one column-major float64
   block, the columns in the outputs' order, its rows `len / 8 / outputs`), judge that table instead of the run's own.
   Answer `{"report": {...}, "port_energies": {...}, "failure": null}` (the report as `EnergyBalanceReport.report()`
   gives it, the port energies as `PortEnergies.to_json()` gives them) or `{"report": null, "port_energies": null,
   "failure": "<Python class>: <message>"}`.

Reuse what exists: the run is `all_kpis_of_record`'s, the results are the post-processing's `Results`, the registry is
the crate's. Do not copy a helper a crate already has. No component class or field name is written into the balance or
the rules: they read the declarations.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits).
`hisim_component::numbers` spells floats as Python does.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (a component whose ports sum to zero closes, a
port scaled breaks its component's balance, a NaN refuses the run before the balance is read, a meter that publishes
more than its ports moved fails, a rule whose requirement found a fault is listed as not run), never a number pasted from
Python. Agreement with Python is the oracle's: `/workspace/tests/test_rust_results_check.py` runs the heat-pump household
at 900 s and compares the report, the port energies or the refusal with Python's, for its week unchanged and with each
perturbation `tests/rust_references/results_check.py` chooses (a NaN, a port scaled, a port linked to another component
scaled, a meter's import scaled, a row missing), and for its full year unchanged: everything but the numbers exactly,
every number within the golden tolerance.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
for module in $(find . -name pyproject.toml -path "*python*" -not -path "./target/*" | sed 's|/pyproject.toml||'); do
    (cd "$module" && maturin build --release --out /tmp/wheels)
done
pip install --user --force-reinstall --no-deps /tmp/wheels/*.whl
# The tests build setups and need a writable cache: tests/conftest.py clears HISIM_CACHE_DIRECTORIES, so run them in
# a writable copy whose default cache is the warm cache volume.
rm -rf /tmp/ws && cp -a /workspace/. /tmp/ws/ && rm -rf /tmp/ws/hisim/inputs/cache && ln -sfn /home/agent/hisim-cache /tmp/ws/hisim/inputs/cache
cd /tmp/ws
HISIM_RESULTS_CHECK_REQUIRED=1 python -m pytest -p no:cacheprovider -q -rfE tests/test_rust_results_check.py -k "one_week and unchanged"
HISIM_RESULTS_CHECK_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 4 -rfE tests/test_rust_results_check.py
HISIM_PURE_RUN_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 2 -rfE tests/test_rust_pure_run.py -k all_kpis
```

The wheels are what the tests import; rebuild and reinstall them after a Rust change. The gate also runs the executor,
the wiring, the component-KPI and `all_kpis.json` harnesses. **What passes:** every case passes, none skipped; the other
harnesses still green; fmt and clippy clean; the workspace's tests green; nothing changed outside `rust/component/src/`,
`rust/components/`, `rust/postprocessing/`, `rust/energy_system/src/`, `rust/executor/`, `rust/simulator/src/`,
`rust/simulator/python/src/lib.rs`, `rust/simulator/python/Cargo.toml`, `rust/Cargo.toml` and `rust/Cargo.lock`.

## When you are done

Report: how each Python module and rule maps to the Rust; what you added to the declarations and which components state
it; anything a crate lacked and what you added; the last check results, with the time the full year's check takes.

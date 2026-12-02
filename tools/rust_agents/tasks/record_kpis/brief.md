# Task: a realized record's run writes all_kpis.json in Rust

A run without Python must end where Python's does for the heat-pump household's golden: `all_kpis.json` (bead
4fhq.38). Every part exists in Rust, but nothing joins them yet:

- **planning and running** (bead 4fhq.73): `rust/executor/src/executor.rs` — `plan_of_record` reads a realized record,
  declares every component, plans the wiring and writes the loop plan with every component's hand-over; `run_plan` runs
  the plan on the engine (`rust/simulator`, `Loop`) and gives every output's series in slot order;
- **each component's KPIs and costs** (beads 4fhq.37.x): every Rust component of the household implements
  `hisim_postprocessing::ComponentKpis` (`get_component_kpi_entries`, `get_cost_opex`, `get_cost_capex`) over a
  `ComponentRun` (its configuration, the run's `Results`, the simulation parameters); `rust/python_bridge` shows how the
  per-component modules call them;
- **the file** (4fhq.37.4–.37.6, .37.9): `rust/postprocessing` — the opex and capex tables
  (`opex_and_capex_cost_calculation.rs`), `KpiGenerator` (`kpi_computation/compute_kpis.rs`) with the general and cost
  entries, and `write_kpis_to_json_file` (`postprocessing_main.rs`), which `hisim_rust_engine.all_kpis_json` drives
  from what Python's run handed over.

Join them: a realized record planned, run and post-processed in Rust, the components' KPI entries and cost inputs taken
from the Rust components of the run, not from Python. Python's path is `hisim/simulator.py` (`run_all_timesteps`: the
results frame, `all_outputs`, then the `PostProcessor`) and `hisim/postprocessing/postprocessing_main.py` (`PostProcessor
.run` with the options `COMPUTE_OPEX`, `COMPUTE_CAPEX`, `COMPUTE_KPIS`, `WRITE_KPIS_TO_JSON`: the cost tables, then
`KpiGenerator`, then the file). Read them, and `tests/rust_references/all_kpis.py`, which records exactly what Python's
`KpiGenerator` reads, first.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. In `rust/executor/`, the post-processing of a run, mirroring `PostProcessor.run`'s order for the four options the
   run's parameters set: the run's results as `Results` (columns in `all_outputs`' order, each output with its
   component, field, unit, load type, tags and building label, as `KpiGenerator` reads them), every component's KPI
   entries (`component_kpi_entries`) and its opex and capex inputs from the Rust component itself, the two tables, the
   `KpiGenerator` and the text of `all_kpis.json`. A component's KPIs are computed from the component *after* the run,
   as Python's are: keep the run's components (the engine owns them during the run), do not rebuild one from its
   hand-over unless you show that its KPIs read nothing a run changes. The engine's registry (`TwinRegistry`,
   `rust/simulator/src/native.rs`) gives each class's post-processing code beside its twin; a class whose
   post-processing is not ported is refused with `Refusal::new("NotImplementedError", ...)`.

2. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`), beside `plan_of_record` and
   `run_plan`, one pyfunction `all_kpis_of_record(record_text: &str, parameters_text: &str, path_roots_json: &str,
   cache_directories: Vec<String>, inputs_directory: &str) -> String`: plan the record (every component declaring in
   Rust, no declaration handed in), run it, post-process it and answer the text of `all_kpis.json`. A refusal is a
   `ValueError("<Python class>: <message>")`, as the module's other functions raise it.

Reuse what exists: the plan and the run are `plan_of_record`'s and the engine's, the file is `KpiGenerator`'s and
`write_kpis_to_json_file`'s, the KPIs are the components' own. Do not change a component crate. If something lacks an
entry point you need (for example the engine handing its components back after a run, or an output's description in
the plan), add it in its own clearly named function and say so in your report.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits). Do not
copy a helper a crate already has.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (every output reaches `Results` once and in
order, a component's KPIs see the run's last state, a run without `COMPUTE_KPIS` writes no file), never a number pasted
from Python. Agreement with Python is the oracle's:
`/workspace/tests/test_rust_pure_run.py::test_a_realized_record_run_in_rust_writes_python_s_all_kpis` builds the
heat-pump household in Python with the goldens' options, writes its realized record, and compares your
`all_kpis.json` with the file Python's own run writes, for the first week and the full year at 900 s: everything but
the numbers byte for byte, every number within the golden tolerance. When it differs, compare what you hand
`KpiGenerator` with what `tests/rust_references/all_kpis.py` records Python handing it.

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
HISIM_PURE_RUN_REQUIRED=1 python -m pytest -p no:cacheprovider -q -rfE tests/test_rust_pure_run.py -k "realized_record_run and one_week"
HISIM_PURE_RUN_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 2 -rfE tests/test_rust_pure_run.py -k all_kpis
HISIM_ALL_KPIS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_all_kpis.py
HISIM_EXECUTOR_REQUIRED=1 HISIM_EXECUTOR_DECLARATIONS=rust python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_executor.py
```

The wheels are what the tests import; rebuild and reinstall them after a Rust change. The gate also runs the cost,
general-KPI, table and component-KPI harnesses. **What passes:** both cases pass, none skipped; the other harnesses still
green; fmt and clippy clean; the workspace's tests green; nothing changed outside `rust/executor/`, `rust/simulator/src/`,
`rust/simulator/Cargo.toml`, `rust/postprocessing/`, `rust/simulator/python/src/lib.rs`,
`rust/simulator/python/Cargo.toml`, `rust/Cargo.toml` and `rust/Cargo.lock`.

## When you are done

Report: how `PostProcessor.run`'s steps map to the Rust; where the results, each component's entries and its cost inputs
come from; how the components are kept after the run; anything a crate lacked and what you added; the last check
results, with the time the full year takes from the record to the file.

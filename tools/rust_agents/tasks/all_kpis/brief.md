# Task: a run's all_kpis.json in Rust

You are extending HiSim's shared Rust post-processing crate, `/workspace/rust/postprocessing/` (package
`hisim-postprocessing`). A run without Python writes the `all_kpis.json` its golden compares (bead 4fhq.37.6). The
crate already computes each part: every component's KPI entries (`ComponentKpis`, `component_kpi_entries`), a
building's general KPIs and its cost and emission entries (`kpi_computation/kpi_preparation.rs`, `KpiPreparation`:
`create_kpi_collection`, `read_opex_and_capex_costs_from_results`), and the two cost tables
(`cost_and_emission_computation/opex_and_capex_cost_calculation.rs`). What is missing is the generator that puts them
together and the file:

- `KpiPreparation.get_all_component_kpis` and `keyed_component_entries`
  (`/workspace/hisim/postprocessing/kpi_computation/kpi_preparation.py`), with `KpiAddress.key_for`
  (`kpi_address.py`);
- `KpiGenerator.__post_init__` and `sort_kpi_collection_according_to_kpi_tags`
  (`/workspace/hisim/postprocessing/kpi_computation/compute_kpis.py`);
- `PostProcessor.write_kpis_to_json_file` (`/workspace/hisim/postprocessing/postprocessing_main.py`):
  `json.dump(kpi_collection_dict, outfile, indent=5)`.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. Mirror each Python function in the Rust module of its Python module, under its Python name, its statements in
   Python's order: `get_all_component_kpis` and `keyed_component_entries` in `kpi_preparation.rs` (every refusal of
   `keyed_component_entries` as Python raises it, through `KpiEntry::require_consistent_source`), `key_for` in a new
   `kpi_computation/kpi_address.rs`, `KpiGenerator` with its construction and `sort_kpi_collection_according_to_kpi_tags`
   in a new `kpi_computation/compute_kpis.rs`, `write_kpis_to_json_file` in a new `postprocessing_main.rs` (it answers
   the text and has a sibling that writes it to `<result directory>/all_kpis.json`; `ALL_KPIS_FILE_NAME`).

   `KpiGenerator` takes what its Python reads, already answered: every component in the simulator's order with its
   building label and the entries `component_kpi_entries` gave; the run's `Results` (outputs with building labels);
   `building_objects_in_district_list`; `multiple_buildings`; and the two cost tables, `None` where the file was not
   written. For each building, in the list's order, it keys the building's component entries, runs the general part and
   the cost part on that building's `KpiPreparation`, then sorts every building's collection by tag (tags in the order
   of their first entry, entries in collection order within a tag). `return_table_for_report` feeds only the PDF report:
   leave it out. A district (`DistrictNames::is_district`) runs `create_overall_district_kpi`, which bead 4fhq.37.11
   ports later: refuse such a building with `Refusal::new("NotImplementedError", ...)` naming that bead.

   `json.dump(..., indent=5)` with Python's defaults: an object's members on their own lines indented five spaces per
   level, `": "` between key and value, `","` at line ends, `{}` and `[]` for an empty object or list, no trailing
   newline; `ensure_ascii=True` (`°` is `°`, lower-case hex, astral characters as surrogate pairs); a float as
   `float.__repr__` writes it (`hisim_component::numbers::py_float_repr`, which is CPython's digit for digit), an int
   as an int (`KpiValue::Integer`), `NaN`, `Infinity` and `-Infinity` bare, `None` as `null`. Python's JSON string
   encoder is in `rust/caching/src/python_json.rs` (`encode_py_string_ascii`): move what you need into a new
   `rust/component/src/python_json.rs` of `hisim-component`, make the caching crate use it from there, and use it
   here. Do not write a second encoder.

2. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`), one pyfunction
   `all_kpis_json(components_json: &str, outputs_json: &str, columns: &[u8], timesteps: usize, seconds_per_timestep:
   i64, buildings_json: &str, multiple_buildings: bool, opex_inputs_json: Option<&str>, capex_inputs_json: Option<&str>)
   -> String`, beside `general_kpi_entries` and `cost_kpi_entries`. It reads the oracle's JSON
   (`tests/rust_references/all_kpis.py`: `components_json` is `[{"building_label": ..., "entries": [KpiEntry.to_dict(),
   ...]}, ...]`; the outputs, columns and table inputs as the other two read them), builds the tables with the crate's
   `opex_calculation` / `capex_calculation`, runs `KpiGenerator` and answers `write_kpis_to_json_file`'s text. A refusal
   is a `ValueError("<Python class>: <message>")`, as `to_py_error` writes it.

The components, the general and cost parts, the tables and every other crate stay as they are.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits) and
the Rust modules named above first. Do not copy a helper the shared crates have. If they lack something the Python
uses, say so in your report and port it in its own clearly named function.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (a component entry's key names its source, two
entries with one key refuse, an entry without a tag refuses, tags keep the order of their first entry, an empty
collection writes `{}`, a non-ASCII unit is escaped, a NaN is written bare), never a number pasted from Python.
Agreement with Python is the oracle's: `/workspace/tests/rust_twins/test_all_kpis.py` runs the first week of every
golden setup at 900 s and the heat-pump household's year in Python with the goldens' options, records what the
generator read and the file Python wrote, calls your pyfunction with the same and compares the two texts: everything
but the numbers byte for byte, every number within the golden tolerance, the same float written as Python writes it.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-postprocessing -p hisim-component -p hisim-cache
(cd simulator/python && maturin build --release --out /tmp/wheels)
(cd caching/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
HISIM_ALL_KPIS_REQUIRED=1 HISIM_ALL_KPIS_SETUPS=household_heatpump_building_sizer \
    python -m pytest -p no:cacheprovider -q -rfE tests/rust_twins/test_all_kpis.py
HISIM_ALL_KPIS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_all_kpis.py
HISIM_COST_KPIS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_cost_kpis.py
HISIM_GENERAL_KPIS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_general_kpis.py
HISIM_TABLES_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_opex_capex_tables.py
HISIM_EXECUTOR_REQUIRED=1 python -m pytest -p no:cacheprovider -q tests/test_rust_cost_helpers.py
python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_cache_keys.py
```

Iterate on one setup with `HISIM_ALL_KPIS_SETUPS`; the gate runs them all. A failing case prints the setup and the
first differing line.

**What passes:** `all_kpis.json` of every compared run equal to Python's as the oracle compares it; the cost entries,
general KPIs, cost tables, cost helpers and cache keys still green; fmt and clippy clean; the three crates' tests
green; nothing changed outside `rust/postprocessing/`, `rust/component/src/python_json.rs`, `rust/component/src/lib.rs`,
`rust/component/Cargo.toml`, `rust/caching/src/python_json.rs`, `rust/caching/Cargo.toml`,
`rust/simulator/python/src/lib.rs`, `rust/simulator/python/Cargo.toml` and `rust/Cargo.lock`.

## When you are done

Report: how each Python function maps to the Rust; how the writer matches `json.dump(indent=5)`; what moved from the
caching crate; anything the shared crates lacked; the last check results.

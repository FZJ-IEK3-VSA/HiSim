# Task: a building's cost and emission entries in Rust

You are extending HiSim's shared Rust post-processing crate, `/workspace/rust/postprocessing/` (package
`hisim-postprocessing`). A run without Python computes its KPIs in Rust (bead 4fhq.37.9). The crate already has a
building's general KPIs (`kpi_computation/kpi_preparation.rs`, `KpiPreparation::create_kpi_collection`) and the two
cost tables (`cost_and_emission_computation/opex_and_capex_cost_calculation.rs`, `opex_calculation`,
`capex_calculation`, `CostTable`). What is missing is the last step of
`/workspace/hisim/postprocessing/kpi_computation/kpi_preparation.py`'s `create_kpi_collection`:
`read_opex_and_capex_costs_from_results`, with `get_total_energy_self_sufficiency` and `_read_cost_table_value`.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. In `rust/postprocessing/src/kpi_computation/kpi_preparation.rs`, three methods of `KpiPreparation`, under their
   Python names, after the general part, the statements in Python's order:

   - `get_total_energy_self_sufficiency`, `None` where Python returns `None`, `py_round(x, 2)` at the end;
   - `read_opex_and_capex_costs_from_results(&mut self, building_object: &str, multiple_buildings: bool,
     opex_table: Option<&CostTable>, capex_table: Option<&CostTable>) -> Result<(), Refusal>`. Python reads the two
     CSV files `opex_calculation` and `capex_calculation` wrote; in Rust the tables are handed over, `None` standing
     for a file that does not exist (Python's `else` branch: every total the int `0`). It sums the meters' entries out
     of the collection in the collection's order (the tag compared by value, the name exactly, `+=` from `0.0`), reads
     the totals, builds the 28 entries and adds them with `update`, in Python's order.
   - `_read_cost_table_value` (the multi-building branch) and the single-building branch's `df[column].loc[row]`.

   Reading a table back is `pd.read_csv(path, index_col=0, sep=";")` of the text `CostTable::to_csv` writes: the
   index is a row's first cell, a column is found by its headline, the value is what pandas parses from that cell (a
   float cell is the same `f64`, since `to_csv` writes Python's `repr`; a missing cell is NaN). Port this as one
   method of `CostTable` in `opex_and_capex_cost_calculation.rs`, named for what it does, that answers the cell of the
   first row with that index: `.loc[name]` on a missing row is pandas' `KeyError` (`Refusal::new("KeyError", ...)`),
   `_read_cost_table_value` falls back as Python does and answers `0.0` when both rows are missing; a row present more
   than once is read at its first occurrence (`value.iloc[0]`).

   Keep Python's kinds: `KpiValue::Integer(0)` where Python assigns the int `0`, a float where the arithmetic gives a
   float (`0 + 0` stays an int, `0 + 61.3` is a float), `None` where the self-sufficiency is `None`. A missing key
   Python indexes (`["Total electricity consumption"]`) is `KeyError`. The district tags
   (`KpiTagEnumClass::CostsDistrictGrid`, `EmissionsDistrictGrid` for `DistrictNames::is_district`) are part of the
   method; port them though the oracle runs single buildings.

2. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`), one pyfunction
   `cost_kpi_entries(collection_json: &str, building: &str, multiple_buildings: bool, opex_inputs_json: Option<&str>,
   capex_inputs_json: Option<&str>) -> String`, next to `general_kpi_entries`. `collection_json` is the building's
   collection when the method began, `[[key, entry], ...]` as `general_kpi_entries` reads its `prior_json`; each
   inputs JSON is what `opex_calculation` / `capex_calculation` of the engine module read (`TableInputs`), or `None`
   where the file did not exist. Build each table with the crate's `opex_calculation` / `capex_calculation`, run the
   method on a `KpiPreparation` made from the collection and answer the entries it added, `[[key, entry], ...]` in
   Python's order, a NaN or `None` as `null`. A refusal is a `ValueError("<Python class>: <message>")`, as
   `to_py_error` writes it.

The components, the general part's methods, the tables' functions and every other crate stay as they are.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits) and
the two Rust modules named above first. `round(x, 2)` is `hisim_component::numbers::py_round`; the sums are Python's
`+` and `+=` in Python's order, nothing else. Build entries as the general part does (`KpiEntry::derived`). Do not
copy a helper the shared crates have. If they lack something the Python uses, say so in your report and port it in
its own clearly named function.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (two electricity meters' costs are summed,
`Total costs` is maintenance plus rest-investment plus the three energy costs, a missing table gives zeros, a missing
per-building row falls back to `Total`, a system without an electricity rate has no total self-sufficiency), never a
number pasted from Python. Agreement with Python is the oracle's: `/workspace/tests/rust_twins/test_cost_kpis.py` runs
the first week of every golden setup at 900 s, the heat-pump household's year and its week without the two tables in
Python, records the collection the method found, the inputs of the tables whose files existed and the entries it
added, calls your pyfunction with the same and compares every entry within the golden tolerance.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-postprocessing
(cd simulator/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_engine-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
HISIM_COST_KPIS_REQUIRED=1 HISIM_COST_KPIS_SETUPS=household_heatpump_building_sizer \
    python -m pytest -p no:cacheprovider -q -rfE tests/rust_twins/test_cost_kpis.py
HISIM_COST_KPIS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_cost_kpis.py
HISIM_GENERAL_KPIS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_general_kpis.py
HISIM_TABLES_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_opex_capex_tables.py
HISIM_EXECUTOR_REQUIRED=1 python -m pytest -p no:cacheprovider -q tests/test_rust_cost_helpers.py
```

Iterate on one setup with `HISIM_COST_KPIS_SETUPS`; the gate runs them all. A failing case prints the setup, the
building and the first differing key.

**What passes:** the cost and emission entries of every building in every compared run equal to Python's; the
general KPIs, the cost tables and the cost helpers' tests still green; fmt and clippy clean;
`cargo test -p hisim-postprocessing` green; nothing changed outside `rust/postprocessing/`,
`rust/simulator/python/src/lib.rs`, `rust/simulator/python/Cargo.toml` and `rust/Cargo.lock`.

## When you are done

Report: how each Python statement group maps to the Rust; how a table value is read back and where it can differ
from pandas' parse; which values keep Python's int kind; anything the shared crates lacked; the last check results.

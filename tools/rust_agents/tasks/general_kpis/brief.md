# Task: a building's general KPIs in Rust

You are extending HiSim's shared Rust post-processing crate, `/workspace/rust/postprocessing/` (package
`hisim-postprocessing`). A run without Python computes its KPIs in Rust (bead 4fhq.37.4). Every component already
reports its own KPI entries in Rust; what is missing is the general part of
`/workspace/hisim/postprocessing/kpi_computation/kpi_preparation.py`, which `KpiGenerator.create_kpi_collection`
(`/workspace/hisim/postprocessing/kpi_computation/compute_kpis.py`) runs for each building before it reads the cost
tables.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. A new module `rust/postprocessing/src/kpi_computation/kpi_preparation.rs`, the mirror of the Python module's
   general part, declared in that directory's `mod.rs`: every method `create_kpi_collection` calls up to, not
   including, `read_opex_and_capex_costs_from_results`, in its order, under its Python name:
   `filter_results_according_to_postprocessing_flags` (with `_columns_in_unit`, `WATT_PER_POWER_UNIT`,
   `WATT_HOUR_PER_ENERGY_UNIT` and `_refuse_batteries_without_stored_energy_increase`),
   `compute_electricity_consumption_and_production_and_battery_kpis` (with `compute_battery_kpis` and
   `compute_total_energy_from_power_timeseries`), `compute_ratio_between_two_values_and_set_as_kpi`,
   `compute_self_consumption_injection_self_sufficiency` (with `self_sufficiency_within_rounding`),
   `get_electricity_to_and_from_grid_from_electricity_meter`, `compute_relative_electricity_demand`,
   `compute_self_consumption_rate_according_to_solar_htw_berlin` and
   `compute_self_sufficiency_according_to_solar_htw_berlin`. Python's object carries the collection
   (`kpi_collection_dict_unsorted[building]`, an ordered map from key to `KpiEntry.to_dict()`); in Rust a struct holds
   it and the methods add to it in Python's order. The district branch (`KpiTagEnumClass.ELECTRICITY_GRID`,
   `DistrictNames.is_district`) is part of each method; port it, though the oracle runs single buildings.

   The pandas frame Python filters and sums is columns of the run's results selected by each output's
   `postprocessing_flag` and `building_label`: read them from `Results` (`postprocessing_datatransfer.rs`). Give
   `OutputColumn` the field `building_label` (`#[serde(default)]`), which the oracle now writes. Its
   `postprocessing_flags` hold every flag as `<Enumeration>.<NAME>`; `OutputColumn::has_flag` is Python's
   `member in output.postprocessing_flag` for any of the three enumerations.

   Every number goes through the shared crates, each Python spelling to its one Rust counterpart: `Series.sum()` and
   `DataFrame.sum(axis=1)` (NaN skipped) are `hisim_component::numpy_reductions::nansum` over the values in their order,
   `.clip(lower=0)`, `min`, `max` and `round` are `hisim_component::numbers::{py_max, py_min, py_round}`,
   `KpiHelperClass.*` is `hisim_postprocessing::KpiHelperClass`. Read which sum the Python writes: a frame's row sum
   and a column's sum are different reductions. Where Python divides by zero and catches it, or lets a NaN through,
   do the same: the gas-boiler household's HTW Berlin rates are NaN.

2. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`), one pyfunction
   `general_kpi_entries(outputs_json: &str, columns: &[u8], timesteps: usize, seconds_per_timestep: i64, building: &str,
   prior_json: &str) -> String`, next to `compute_capex_costs_and_emissions`. `outputs_json` and `columns` are the
   run's outputs and results as `tests/rust_references/general_kpis.py` writes them (`Results::from_column_major_bytes`
   reads that block); `prior_json` is the building's collection when its turn began, `[[key, entry], ...]` with every
   entry as `KpiEntry.to_dict()` writes it (camelCase keys, the tag as its value). It answers the entries the general
   part adds, `[[key, entry], ...]` in the order Python adds them, each entry in the same form, a NaN as `null`. A
   refusal is a `ValueError("<Python class>: <message>")`, as `to_py_error` writes it. Give `KpiEntry` `Deserialize`
   if it lacks it.

The components and every other crate stay as they are.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits),
`/workspace/rust/postprocessing/src/postprocessing_datatransfer.rs` and
`/workspace/rust/postprocessing/src/kpi_computation/kpi_structure.rs` first. Do not copy a helper the shared crates
have. If they lack something the Python uses, say so in your report and port it in its own clearly named function.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (self-consumption never exceeds production or
consumption, a building without production has no injection, the ratio of equal values is 100 %, a column of another
building is not summed), never a number pasted from Python. Agreement with Python is the oracle's:
`/workspace/tests/rust_twins/test_general_kpis.py` runs the first week of every golden setup at 900 s and the
heat-pump household's year in Python, records what the general part read and the entries it added, calls your
pyfunction with the same and compares every entry within the golden tolerance.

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
HISIM_GENERAL_KPIS_REQUIRED=1 HISIM_GENERAL_KPIS_SETUPS=household_heatpump_building_sizer \
    python -m pytest -p no:cacheprovider -q -rfE tests/rust_twins/test_general_kpis.py
HISIM_GENERAL_KPIS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_general_kpis.py
HISIM_EXECUTOR_REQUIRED=1 python -m pytest -p no:cacheprovider -q tests/test_rust_cost_helpers.py
```

Iterate on one setup with `HISIM_GENERAL_KPIS_SETUPS`; the gate runs them all. A failing case prints the setup, the
building and the first differing key.

**What passes:** the general KPIs of every building in every compared run equal to Python's; the cost helpers' test
still green; fmt and clippy clean; `cargo test -p hisim-postprocessing` green; nothing changed outside
`rust/postprocessing/`, `rust/simulator/python/src/lib.rs`, `rust/simulator/python/Cargo.toml` and
`rust/Cargo.lock`.

## When you are done

Report: how each Python method maps to the Rust; which reduction each sum uses; anything the shared crates lacked;
the last check results.

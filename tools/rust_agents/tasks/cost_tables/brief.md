# Task: the opex and capex tables in Rust

You are extending HiSim's shared Rust post-processing crate, `/workspace/rust/postprocessing/` (package
`hisim-postprocessing`). A run without Python computes its costs in Rust (bead 4fhq.37.5). Every component already
reports its own `OpexCostDataClass` and `CapexCostDataClass` in Rust (`hisim_postprocessing::ComponentKpis`). What is
missing is the module that turns those per-component answers into the two cost tables:
`/workspace/hisim/postprocessing/cost_and_emission_computation/opex_and_capex_cost_calculation.py`, its
`opex_calculation` and `capex_calculation`.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

1. A new module `rust/postprocessing/src/cost_and_emission_computation/opex_and_capex_cost_calculation.rs`, the
   mirror of the Python module (same name, same functions, same order of statements), declared in that directory's
   `mod.rs`. Its two public functions take what the Python functions read of the components, already answered:

   - per component, in the simulator's order: its runtime name (`component_name`), its building
     (`component_id.building_label`), its role in the tables and the cost data class it answered (`get_cost_opex`
     for the opex table, `capital_cost_data` for the capex table);
   - `simulation_parameters.multiple_buildings`;
   - `building_objects_in_district_list`, in the order given.

   The role replaces Python's two `isinstance` tests: `HeatPump` for `MoreAdvancedHeatPumpHPLib` and
   `SimpleHeatSource`, `Meter` for `ElectricityMeter`, `GasMeter`, `FuelMeter` and `L2GenericEnergyManagementSystem`,
   `Other` for every other class. Make it a small public enum in this module.

   They return the table Python returns: the headline, then every row, where a cell is a string, a number or missing
   (`None`), and `[] * len(headline)`, which is `[]`, is an empty row. They do not write a file. Give the table a
   method that writes the CSV text `pd.DataFrame(rows, columns=headline).to_csv(index=False, header=True, sep=";")`
   writes for it, byte for byte: the column dtypes pandas infers, a float as Python's `repr` writes it (`0.0`, `25.0`,
   `13.57`), a missing cell and an empty row's cells as nothing, `\n` line ends. `hisim_component::numbers` has
   `py_float_repr` and `py_round`.

   Keep every rule of the Python, in its order:
   - a component whose cost data class holds a `None` anywhere (`any(v is None for v in asdict(opex).values())`) is
     skipped. In Rust the numbers cannot be missing, but `kpi_tag` can: a component answering without a tag is skipped,
     which is why the building and the controllers are not in the capex table;
   - each figure is rounded with `round(x, 2)` before it is summed or written; the rest-investment is rounded again
     after the subsidy is applied;
   - a capex row with a lifetime `<= 0` is skipped;
   - a meter's opex row is not summed and goes after the totals; a heat pump is left out of `without_hp`;
   - the per-building totals are rounded before they are added to the run's totals; `only_heatpump` is
     `round(all - without_hp, 2)` per field, `None` where both are `None`, and a mix of `None` and a number refuses with
     Python's `ValueError`;
   - the rows of several buildings (`multiple_buildings`) and of one building differ: port both branches.

2. In `rust/simulator/python/src/lib.rs` (the engine module `hisim_rust_engine`), two pyfunctions,
   `opex_calculation(inputs_json: &str) -> (String, String)` and `capex_calculation(inputs_json: &str) -> (String,
   String)`, next to `compute_capex_costs_and_emissions`. Each reads the JSON the oracle writes
   (`tests/rust_references/opex_capex_tables.py`, `inputs_json`):

   ```json
   {"multiple_buildings": false, "buildings": ["BUI1"],
    "components": [{"component_name": "Battery", "building_label": "BUI1", "role": "other",
                    "costs": {"capex_investment_cost_in_euro": 12.16, "kpi_tag": "Battery", ...}}]}
   ```

   `costs` is `dataclasses.asdict` of the answer, `loadtype` and `kpi_tag` written as their members' values. It
   answers `(rows_json, csv_text)`: the table headline first, a missing cell `null`, an empty row `[]`. A refusal is
   a `ValueError("<Python class>: <message>")`, as `to_py_error` writes it. Give `OpexCostDataClass` and
   `CapexCostDataClass` `Deserialize` if they lack it, reading the member values as `Serialize` writes them.

The step code, the components and every other crate stay as they are.

## Use the shared crates

Read `/workspace/system_docs/rust_coding_style.md` (§2 mirror the Python, §3 the shared crate, §4 the same bits)
and `/workspace/rust/postprocessing/src/component.rs` (the cost data classes) first. `round(x, n)` is
`hisim_component::numbers::py_round`; the sums are Python's `+=` in Python's order, nothing else. Do not copy a
helper the shared crates have. If they lack something the Python uses, say so in your report and port it in its own
clearly named function.

## Tests

Unit tests follow the style guide's §7: properties a reader can check (a meter's row comes after the totals and is
not in them, `Total` is `Total_without_heatpump` plus `Total_only_heatpump`, a component without a tag has no row, an
empty row writes only separators), never a number pasted from Python. Agreement with Python is the oracle's:
`/workspace/tests/rust_twins/test_opex_capex_tables.py` runs the first week of every golden setup at 900 s and the
heat-pump household's year in Python, records what the two functions read and gave, calls your two pyfunctions with
the same inputs and compares every row exactly and the CSV text byte for byte.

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
HISIM_TABLES_REQUIRED=1 HISIM_TABLES_SETUPS=household_heatpump_building_sizer \
    python -m pytest -p no:cacheprovider -q -rfE tests/rust_twins/test_opex_capex_tables.py
HISIM_TABLES_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -rfE tests/rust_twins/test_opex_capex_tables.py
HISIM_EXECUTOR_REQUIRED=1 python -m pytest -p no:cacheprovider -q tests/test_rust_cost_helpers.py
```

Iterate on one setup with `HISIM_TABLES_SETUPS`; the gate runs them all. A failing case prints the first differing
row.

**What passes:** both tables of every compared run equal to Python's, rows and CSV text; the cost helpers' test still
green; fmt and clippy clean; `cargo test -p hisim-postprocessing` green; nothing changed outside
`rust/postprocessing/`, `rust/simulator/python/src/lib.rs`, `rust/simulator/python/Cargo.toml` and
`rust/Cargo.lock`.

## When you are done

Report: how each Python rule maps to the Rust; how the CSV writer decides a column's format; anything the shared
crates lacked; the last check results.

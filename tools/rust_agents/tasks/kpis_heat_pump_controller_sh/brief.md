# Task: `MoreAdvancedHeatPumpHPLibControllerSpaceHeating` reports its KPIs, opex and capex in Rust

You are extending one Rust component of HiSim, a household energy simulator: `/workspace/rust/components/more_advanced_heat_pump/controller_space_heating/`
(package `hisim-heat-pump-controller-sh`), the accepted whole Rust port of the Python component `hisim.components.more_advanced_heat_pump.controller_space_heating.MoreAdvancedHeatPumpHPLibControllerSpaceHeating`. A run without Python
computes its KPIs in Rust (bead 4fhq.37): every component reports its own KPI entries, operational costs and capital
costs after the run, as Python's `get_component_kpi_entries`, `get_cost_opex` and `get_cost_capex` do. Implement
`hisim_postprocessing::ComponentKpis` for the crate's component type (it is there already, with the refusing
defaults). The step code and the declaration stay as they are.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

Read `/workspace/rust/postprocessing/src/component.rs` first: `ComponentKpis`, `ComponentRun`, the cost data classes
and the defaults. Then port, from the Python class and the module functions those methods call, in Python's order of
entries:

- `get_component_kpi_entries(&self, run)`: every `KpiEntry` the Python method returns, with its name, unit, value,
  tag and description; a value Python computes from a result column reads `run.own_outputs()` (or `run.results()`
  for another component's column) exactly as the Python loop over `all_outputs` does;
- `get_cost_opex(&self, run)`: the `OpexCostDataClass` the Python method returns; `self.calc_maintenance_cost()` is
  `Self::calc_maintenance_cost(run)`;
- `get_cost_capex(config, parameters)`: the `CapexCostDataClass`, through the shared helper, writing the result back
  into `config` where the Python does (`overwrite_config_values_with_new_capex_values`);
- `MODELS_NO_DEVICE` where the Python class sets it, and nothing else then.

Where Python raises, the Rust refuses with Python's exception class (`Refusal::new`), never with a default value.
What the Python reads from `self` is either the run (`run.component_name()`, `run.config()`,
`run.simulation_parameters()`) or what the twin already keeps from its hand-over; a value the step computed is the
twin's state, which the oracle sets to Python's at the end of the run.

Every number goes through the shared crates, each Python spelling to its one Rust counterpart:

| Python | Rust |
|---|---|
| builtin `sum(column)` (left to right) | `hisim_component::numbers::py_sum` |
| `Series.sum()`, `.mean()`, `.max()`, `.min()` (NaN skipped) | `hisim_component::numpy_reductions::{nansum, nanmean, nanmax, nanmin}` |
| `np.sum`, `np.mean`, `np.max`, `np.min` | `hisim_component::numpy_reductions::{sum, mean, max, min}` |
| `round(x, n)`, `min`, `max`, `math.fsum` | `hisim_component::numbers::{py_round, py_min, py_max, fsum}` |
| `concrete(config.field)` of a float field | `hisim_component::concrete_f64(config, "field")` |
| `self.config.component_id.name` | `run.configured_component_id_name()` |
| `KpiHelperClass.*` | `hisim_postprocessing::KpiHelperClass` |
| `CapexComputationHelperFunctions.*` | `hisim_postprocessing::CapexComputationHelperFunctions` |
| `EmissionFactorsAndCostsForFuelsConfig.get_values_for_year` | `hisim_configuration::EmissionFactorsAndCostsForFuelsConfig` |
| `KpiTagEnumClass.X`, `LoadTypes.X`, `Units.X`, `ComponentType.X` | the generated enums: `KpiTagEnumClass::X`, `hisim_component::loadtypes` |
| `output.load_type == LoadTypes.HEATING and output.unit == Units.WATT` | `output.is(LoadTypes::Heating, Units::Watt)` |
| `ComponentType.X in output.postprocessing_flag` | `output.has_flag(ComponentType::X)` |

Read which sum the Python writes: `sum(...)` and `.sum()` give different bits. Do not copy a price, a lifetime, a
tag's text or a helper into the crate. If the shared crates lack something the Python uses, say so in your report and
port it locally in its own clearly named function.

## Tests

Unit tests follow `/workspace/system_docs/rust_coding_style.md` §7: properties a reader can check (an entry exists
only when the component has the output it reads, the energy of a constant power over a day is the power times 24 h, a
deviceless component costs nothing), never a number pasted from Python. Agreement with Python is the oracle's
(`/workspace/tests/rust_twins/test_kpis.py`, which runs every golden setup's first week and the heat-pump household's
year in Python, builds the twin from each instance's hand-over with its end state, and compares the entries, opex and
capex within the golden tolerance).

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-heat-pump-controller-sh
(cd components/more_advanced_heat_pump/controller_space_heating/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_pump_controller_sh-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
HISIM_KPIS_TWINS=heat_pump_controller_sh HISIM_KPIS_REQUIRED=heat_pump_controller_sh python -m pytest -p no:cacheprovider -q -rfE tests/rust_twins/test_kpis.py
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heat_pump_controller_sh.py
```

Set `HISIM_KPIS_SETUPS` to one setup's name while you iterate (the setups that hold the class are named in a failing
case); the gate runs them all. A failing case prints the setup, the instance and the first differing key.

**What passes:** the entries, opex and capex of every instance in every compared run equal to Python's, the
component's harness still green on Rust with its traces, fmt and clippy clean, `cargo test -p hisim-heat-pump-controller-sh` green.

## When you are done

Report: where each entry and cost comes from in the Python; which sum each one uses; anything the shared crates
lacked; the last check results.

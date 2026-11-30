# Task: what the eight whole Rust components share goes into `hisim-component`, and what they need not do goes

You are working on HiSim, a household energy simulator whose components are being converted into Rust. Eight
components are already accepted as *whole* Rust components (D18 of the engine spec): each is built from its hand-over's
realized configuration, the run's simulation parameters and its ports, and does in Rust what the Python `__init__`,
`build()` and `i_prepare_simulation` do. Each of their gates passed bit for bit against Python. They were written one
by one, in parallel, so each solved the same few needs locally, and the first four also re-implemented work that is
not theirs. Your task is to clean that up without changing a single result.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

The eight crates, their Python and their harness:

| crate | Python class | harness |
|---|---|---|
| `rust/components/heating_curve` | `HeatingCurveController`, `hisim/components/heating_curve.py` | `tests/rust_twins/test_heating_curve.py` |
| `rust/components/heat_distribution_system/heat_distribution` | `HeatDistribution`, `hisim/components/heat_distribution_system.py` | `tests/rust_twins/test_heat_distribution.py` |
| `rust/components/more_advanced_heat_pump/controller_dhw` | `MoreAdvancedHeatPumpHPLibControllerDHW` | `tests/rust_twins/test_heat_pump_controller_dhw.py` |
| `rust/components/simple_water_storage/simple_dhw_storage` | `SimpleDHWStorage`, `hisim/components/simple_water_storage.py` | `tests/rust_twins/test_dhw_storage.py` |
| `rust/components/heat_distribution_system/heat_distribution_controller` | `HeatDistributionController` | `tests/rust_twins/test_heat_distribution_controller.py` |
| `rust/components/more_advanced_heat_pump/controller_space_heating` | `MoreAdvancedHeatPumpHPLibControllerSpaceHeating` | `tests/rust_twins/test_heat_pump_controller_sh.py` |
| `rust/components/simple_water_storage/simple_hot_water_storage` | `SimpleHotWaterStorage` | `tests/rust_twins/test_hot_water_storage.py` |
| `rust/components/advanced_battery_bslib` | `Battery`, `hisim/components/advanced_battery_bslib.py` | `tests/rust_twins/test_battery.py` |

## What to do

**1. Drop what is the reader's, not the component's.** The configuration a whole component receives is *realized*:
Python's reader has decoded it, resolved every sized field and validated it before the hand-over is written. Remove
from the crates every re-implementation of that generic work, with its unit tests:

- the checks of `component_id` and its names (`ComponentID.from_dict`, `NameSyntax`, `AddressStep`, identifier rules);
  a crate that needs the component's name reads `handover.component_name`;
- `ConfigSizingError` for a field left `AUTO`, with the sizing laws' text (`describe_auto_fields`);
- Python's `float()` of a string, Python's `repr` of a JSON value, Python's type names in messages;
- the simulation window's validation (`SimulationWindowError`), which belongs to the run's parameters.

Read each field with `hisim_component::Fields` as the type the configuration class declares; map an enum's wire spelling to
a Rust enum and refuse an unknown one with a `ValueError`. Keep every check the component's own `__init__`, `build()`,
`i_prepare_simulation` and the helpers they call make, with Python's exception class and message. The four crates
written later (heat distribution controller, space-heating controller, buffer, battery) were told this rule and show
the intended size.

**2. Put what they share into `hisim-component`.** Each crate solved these alone; give the shared crate one version, use it
in all eight, and delete the local copies:

- an initial state: `Memento` (and, where a controller keeps its state behind two references, the
  `ExplicitStateController` equivalents in the crates) built from the values `__init__` sets, without the hand-over's
  `state_types`; `state_record!`'s `from_attributes` stays for the twins of the step that still use it (the building,
  the energy manager, the meter, the PV system, the weather, the occupancy, the heat pump);
- an enum's wire decoding from `Fields`: one trait an enum implements (its wire spellings, Python's member names, and
  where Python's decoder accepts them, its values) and one `Fields` reader that refuses an unknown spelling with a
  `ValueError` naming the accepted ones;
- an input's full name, `"<component name> # <field name>"` (`ComponentInput.fullname`), which two controllers build.

A small enum that several components mirror from one Python module (`HeatDistributionSystemType`,
`InstallationLocation`, `PositionHotWaterStorageInSystemSetup`) stays in each crate that needs it: one Rust module per
Python module the crate uses, and no new crate.

**3. Change nothing else.** No step, save, restore or arithmetic changes; no change to a refusal the component itself
makes. `get_state`/`set_state` keep working.

## The rules

- Change only `rust/component/`, the eight crates above, their PyO3 crates (the `python/` folder beside each) if a signature
  change needs it, and `rust/Cargo.lock`. Not `hisim-python-bridge`, not another crate (the other twins still build against
  `hisim-component`: keep every public item they use), not `rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`.
- `/workspace/system_docs/rust_coding_style.md` holds: one Rust module per Python module with the Python names, Python's
  operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside tests, functions of at most
  100 code lines and 6 arguments, doc comments on every item. Each shared item states in its doc comment which Python
  it stands for.
- Every crate keeps unit tests of its derived values against Python's and of every refusal its component makes.
- Read first: `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md` D18 and §4.9 ("What a component ports"),
  `/workspace/rust/component/src/`, then the eight crates.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
for directory in components/heating_curve components/heat_distribution_system/heat_distribution \
    components/more_advanced_heat_pump/controller_dhw components/simple_water_storage/simple_dhw_storage \
    components/heat_distribution_system/heat_distribution_controller \
    components/more_advanced_heat_pump/controller_space_heating components/simple_water_storage/simple_hot_water_storage \
    components/advanced_battery_bslib; do
    (cd $directory/python && maturin build --release --out /tmp/wheels)
done
pip install --user --force-reinstall --no-deps /tmp/wheels/*.whl
cd /workspace

# the eight harnesses, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heating_curve.py \
    tests/rust_twins/test_heat_distribution.py tests/rust_twins/test_heat_pump_controller_dhw.py \
    tests/rust_twins/test_dhw_storage.py tests/rust_twins/test_heat_distribution_controller.py \
    tests/rust_twins/test_heat_pump_controller_sh.py tests/rust_twins/test_hot_water_storage.py \
    tests/rust_twins/test_battery.py

# a full year of a real household with all eight in mixed mode against its golden (about two minutes)
HISIM_TWINS=heating_curve,heat_distribution,heat_pump_controller_dhw,dhw_storage,heat_distribution_controller,heat_pump_controller_sh,hot_water_storage,battery \
    python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s --mode yaml \
    --results-root /tmp/golden
```

Your container has 4 CPUs: run several 60 s goldens with at most 4 jobs, or one by one.

**What passes:** clippy clean; every case of the eight harnesses, with the visible and the held-out traces replayed in
order (bit-identical is expected); full-year runs of eleven golden setups at 900 s and 60 s with all eight components
in mixed mode at once, each component running in Rust in at least one of them; no read of the hand-over's internals in
the eight crates; and none of the generic validation of step 1 left in them.

## When you are done

Finish with a short report: what moved into `hisim-component` and its API; per crate, what was removed and how many lines it
lost; anything you kept that the brief says to remove, and why; the last results of the checks above; and the clippy
result.

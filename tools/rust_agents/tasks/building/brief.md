# Task: HiSim's building, `Building`, as a whole Rust component built from its configuration

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/building/` holds the accepted twin of its
step: the 5R1C thermal zone of EN ISO 13790, built from a hand-over that carried what Python had derived (the
conductances, four values of `BuildingInformation`, the state, the solar gains through the windows). Make it a **whole
component** (D18, D19 and D20 of the engine spec): built from the component's interface alone (its configuration, the
run's simulation parameters, its ports as wired and the one simulation repository entry it declares it reads), it
derives its envelope itself, finds and reads its solar gains by key, and then steps as Python's `i_simulate` does. Its
outputs must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `BuildingConfig` as realized for the run, every sized field resolved: the TABULA `building_code`, the
  heat capacity class, the floor area, the set temperatures, the initial temperature, `enable_opening_windows`, the
  heating reference temperature, and fields only the reports read;
- `simulation_parameters` (`hisim_component::SimulationParameters`, read with `handover.parameters()?`): the window, the
  step length, the year, the number of timesteps, `cache_directories` (the directories the run reads prepared data
  from, in order) and `inputs_directory` (where the run's shipped data lies: the TABULA table);
- `repository`: the simulation repository entries the component declares it reads (D20), here one:
  `weather_series_artifact_key`, the digest of the weather's series key, which the run's weather published while it
  prepared. Read it with `handover.repository_text("weather_series_artifact_key")?`;
- `input_names`, `connected_inputs`, `output_names`, and, since the building is a `DynamicComponent`, its ports as wired
  (`handover.dynamic_ports()?`: the grown device-heat inputs with their tags, weights and sources; the gas and fuel
  meters and the electricity meter read theirs the same way);
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra (no solar gains, no device-heat input names). A read of any of them fails.

## What the component derives before its first step

Port `Building.__init__` and `build` (`hisim/components/building/building.py`) and what they call, in their order:

1. **`BuildingInformation`** (`hisim/components/building/information.py`, `BuildingInformation.__init__` and its
   pipeline): the TABULA row the configuration's building code names, read from the housing table below
   `inputs_directory` (`utils.HISIMPATH["housing"]`), the envelope areas and their scaling to the conditioned floor
   area, the U-values and adjustment factors, the heat-transfer parameters, the thermal-mass constants of the heat
   capacity class. Python reads the table with pandas: read the numbers so that they are Python's floats, and keep
   Python's order of operations in every derived value.
2. **The floor's adjustment factor** and the check of the unheated cellar's temperature that `__init__` runs once
   (`unheated_cellar_temperature_in_celsius`), with Python's refusal.
3. **`build`**: `get_building_params`, `get_conductances`, `share_of_gains_lost_through_windows` and `get_windows`, the
   window geometries (`WindowGeometry` in `solar_gains.py`) by direction.
4. **The initial state** (`BuildingState` from the configuration's initial temperature, as `__init__` sets `state` and
   `previous_state`).
5. **The solar gains through the windows** (`fetch_solar_heat_gains_through_windows`, `build_solar_gains_inputs`,
   `cache_entry`). Python fetches them at its first timestep (most setups add the building before the weather, so they
   are not published at prepare time); the component fetches them when it is built, which the hand-over makes
   possible: it is written once every component has prepared. The key: the DTO `SolarGainsInputs` (its key-material
   fields only: the weather's digest from the hand-over's repository, the year, the step length, the timesteps, the
   window's start and the window geometries; the six weather series are payload and stay out) as JSON, and its digest by
   `hisim_cache::producer_key("building_solar_gains", dto_json)`. `hisim-cache` (`/workspace/rust/caching/`) computes
   the canonical JSON and the key from the producer manifest the build embeds (`HISIM_PRODUCER_MANIFEST`, see below);
   depend on it, do not reimplement it. **The window geometries are key material**: every number of them must be
   Python's float bit for bit, or the digest names another entry. The entry: the file
   `building_solar_gains_<digest>.cache` in the first of `cache_directories`, in order, that holds it **with** its
   `.cache.meta` companion whose sha256 is the digest in the file's name (`CacheClient.lookup_producer`,
   `CacheEntryMetadata.describes` in `hisim/caching/`), read with `hisim_cache::cache_readers::solar_gains`. Where Python
   would compute a missing entry (or discard and recompute one that fails the check), the component refuses with a
   `ValueError` whose message names the artifact kind, the digest and the directories it looked in: the producer is
   ported later (bead 4fhq.64). It writes nothing and deletes nothing. `/workspace/rust/components/weather/src/caching.rs`
   does the same for the weather; read it.
6. **The device-heat channel** (`DynamicComponent.get_channel_inputs(DEVICE_HEAT_CHANNEL)`): its inputs in summation
   order, from the ports as wired; `/workspace/rust/components/electricity_meter/src/dynamic_component.rs` derives a
   channel the same way.

Python's first step also logs a warning for unconnected internal-heat-gain inputs and remembers that it did
(`internal_heat_gain_inputs_checked`); the component logs nothing, and keeps the flag only for `get_state`.

## The step

Unchanged from the accepted twin, which already follows Python's `i_simulate` operation by operation; only where its
values come from changes (derived above instead of read from the hand-over's attributes and extra). Save and restore
copy the state as Python's do; the window's state (`window_open`) and the flag above live outside the state record, as
in Python.

**What not to port.** The configuration is realized: do not re-implement its generic decoding or its sizing (the
`sized_field` rules, `SIZING_CONTRIBUTIONS`), no check of `component_id`, no `ConfigSizingError`, no check of the
simulation window. Read each field with `hisim_component::Fields`. The producer (`produce_solar_gains`, the sun position
on the windows), the costs, the KPIs (`get_component_kpi_entries`, the TABULA reference indicators only the KPIs read),
the default connections and the reports stay Python's.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18, D19, D20 and §4.9.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here, §7 on unit tests above all.
3. `/workspace/rust/component/src/` (`handover.rs`: `parameters`, `repository_text`, `dynamic_ports`; the `Component`
   trait) and `/workspace/rust/caching/src/` (`keys.rs`, `local.rs`, `csv.rs`, `cache_readers.rs`).
4. `/workspace/rust/components/weather/`: an accepted whole component that finds its entry by key the same way.
5. `/workspace/rust/components/building/`: the accepted twin of the step, which you turn into the whole component.
6. The Python you port: `building.py` (`__init__`, `build`, `get_building_params`, `get_conductances`, `get_windows`,
   `unheated_cellar_temperature_in_celsius`, `fetch_solar_heat_gains_through_windows`, `build_solar_gains_inputs`,
   `weather_artifact_key`, `cache_entry`, `i_simulate`, `i_save_state`, `i_restore_state`), `information.py`,
   `config.py`, `solar_gains.py` (`ARTIFACT_KIND`, `SolarGainsInputs`, `WindowGeometry`, `SERIES_COLUMN`),
   `hisim/caching/keys.py`, `client.py` and `local.py`, `hisim/dynamic_component.py`.
7. `/workspace/tests/rust_twins/test_building.py` and `harness.py`: the tests your crate must pass.

## What to build

Change only `/workspace/rust/components/building/` (its `src/`, its `tests/` and its `Cargo.toml`: add `hisim-cache`
and what else you need) and `Cargo.lock`. Its `python/` crate stays as it is and exposes the crate's root type. Do not
change the shared crates (`hisim-component`, `hisim-cache`, `hisim-python-bridge`), another crate, `rust/Cargo.toml`,
`rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something, write it in your
crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?`, `handover.repository_text(...)?` and the
  ports as wired alone. The gate refuses a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra`
  or `check_state_kinds`, or writes or deletes a file outside `src/tests.rs`.
- One Rust module per Python module: `building.rs` (the component, `build`, its step), `information.rs` (all of
  `BuildingInformation`), `solar_gains.rs` (the DTO and the window geometry), `caching.rs` or one module per Python
  module of `hisim/caching/` you port from, `dynamic_component.rs`, `ports.rs`.
- Unit tests of what the harness does not show, written as properties a reader can check (`rust_coding_style.md` §7:
  round inputs, expected values that follow from the law the function implements, never a number copied from
  Python's output; the digests themselves are the harness's, which computes both sides): the TABULA row's lookup by
  code and the refusal of an unknown code; the scaling of the envelope to the floor area (twice the floor area, twice
  every scaled area); the conductances' laws (a conductance is a U-value times an area times its adjustment factor); the
  window geometry by direction (south 180°, east 90°, horizontal without azimuth); the DTO's key-material fields, their
  order and the payload ones left out; every refusal with Python's class: an entry that is missing, one without its
  `.meta`, one whose `.meta` hashes to another name. Build the tests' hand-overs from `/task/handover_example.json`'s
  shape.

## The manifest and the cache

The key needs the producer manifest embedded at build time. Write it once in your session and export it for every
build and test (`cargo clippy`, `cargo test` and `maturin build` all compile `hisim-cache`):

```bash
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
```

The cache entries are on the volume at `/home/agent/hisim-cache`; the recorded traces name it as their cache
directory, and the harness must use it too (`HISIM_CACHE_DIRECTORIES`), since `/workspace/hisim/inputs/cache` is
read-only. Python fills a missing entry there when the harness steps a building before building yours.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json   # written as above
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/building/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_building-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_building.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=building python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ. A refusal of a missing entry names the digest your
component computed: compare it with Python's, `python -c "from tests.rust_twins import test_building as t; ..."`
(`t.python_digest(building)` gives Python's for a building built by one of `t.CONFIGURATIONS`); a digest that differs
while the weather's is the same points at a window geometry's last bits. To see what Python derives, build the
component from a hand-over: `hisim.rust_engine.standin.component_from_handover(handover)` returns the Python building.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected), full-year runs of four golden setups at 900 s and 60 s with this
component in mixed mode against their goldens, clippy clean with and without the manifest, and no read of Python's
internals.

## When you are done

Finish with a short report: what the component derives before its first step and from which Python it is ported; the
last results of the checks above; anything you could not make identical and why; anything the guidelines,
`hisim-component` or `hisim-cache` made hard, missed or got wrong; and the clippy result.

# Task: HiSim's PV system, `PVSystem`, as a whole Rust component that finds its prepared series by key

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/generic_pv_system/` holds the accepted twin
of its step, built from a hand-over that carried the three series Python had prepared. Make it a **whole component**
(D18, D19 and D20 of the engine spec): built from the component's interface alone (its configuration, the run's
simulation parameters, its ports and the one simulation repository entry it declares it reads), it finds and reads its
prepared series itself, as Python's `i_prepare_simulation` does on a cache hit, and then steps as Python's
`i_simulate` does. Its outputs must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `PVSystemConfig` as realized for the run, every sized field resolved (`power_in_watt`,
  `installation_location`, `weather_identity`): the module and inverter names and databases, `integrate_inverter`,
  `load_module_data`, `tilt`, `azimuth`, `predictive_control`, `prediction_horizon`, and fields only the reports read;
- `simulation_parameters` (`hisim_component::SimulationParameters`, read with `handover.parameters()?`): the window, the
  step length, the number of timesteps, `cache_directories` (the directories the run reads prepared data from, in
  order) and `inputs_directory` (where the run's shipped data lies: the module and inverter databases);
- `repository`: the simulation repository entries the component declares it reads (D20), here one:
  `weather_series_artifact_key`, the digest of the weather's series key, which the run's weather published while it
  prepared. Read it with `handover.repository_text("weather_series_artifact_key")?`;
- `input_names`, `connected_inputs`, `output_names`: its ports (eight weather inputs it does not read, eight outputs);
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra (no series, no `peak_power_in_watt`, no `releases_into_heated_zone`, no `publishes_a_forecast`). A read of any of
  them fails.

## What the component does before its first step

Port `PVSystem.__init__` and what `i_prepare_simulation` does on a cache hit, in its order, from
`hisim/components/generic_pv_system/pv_system.py` and `calculation.py`:

1. **The peak power and the installation location** (`peak_power_in_watt = float(power_in_watt)`; whether the
   inverter's loss goes into the heated zone, `InstallationLocation.releases_into_heated_zone` in `hisim/loadtypes.py`).
2. **The databases** (`database_path`, `DATABASE_FILE_KEYS`, `utils.HISIMPATH["photovoltaic"]`): the file each of the
   module and the inverter database is read from, below `inputs_directory`; none when `load_module_data` is set or the
   database has no bundled file. **Their content hashes** (`calculation.content_hash`): the sha256 hex digest of the
   file's bytes, `None` for no file, a `FileNotFoundError` for a path that names no file.
3. **The key** (`build_calculation_inputs`, `cache_entry`): the DTO `PvSeriesInputs` (its key-material fields only: the
   two database paths and the weather series are payload and stay out) as JSON, with the enums as their values, and
   its digest by `hisim_cache::producer_key("pv_series", dto_json)`. `hisim-cache` (`/workspace/rust/caching/`)
   computes the canonical JSON and the key from the producer manifest the build embeds (`HISIM_PRODUCER_MANIFEST`, see
   below); depend on it, do not reimplement it. The weather's digest from the hand-over's repository is the DTO's first
   field: a change to the weather moves this key.
4. **The entry** (`CacheClient.lookup_producer`, `lookup_across`, `CacheEntryMetadata.describes` in `hisim/caching/`):
   the file `pv_series_<digest>.cache` in the first of `cache_directories`, in order, that holds it **with** its
   `.cache.meta` companion whose sha256 is the digest in the file's name. Where Python would compute a missing entry
   (or discard and recompute one that fails the check), the component refuses with a `ValueError` whose message names
   the artifact kind, the digest and the directories it looked in: the producer is ported later (bead 4fhq.63). It
   writes nothing and deletes nothing. `/workspace/rust/components/weather/src/caching.rs` does the same for the
   weather; read it.
5. **The series** (the `entry.exists` branch): the three ratio columns, one value per timestep of the run, read with
   `hisim_cache::cache_readers::pv_series`, which refuses a length that is not the run's as Python's check does.

Python's preparation also reads the eight weather series of the run's window from the simulation repository: they are
the producer's payload, which a cache hit does not use, so the component neither reads nor needs them. A configuration
with `predictive_control` set and a `prediction_horizon` writes the forecast into the simulation repository every step,
which the component cannot reach: refuse it at construction with `Refusal::new("NotImplementedError", ...)`, as the
twin did.

## The step

Unchanged from the accepted twin: the AC, DC and solar power of the timestep are its ratio times the peak power, the
inverter's loss goes to `HeatToHeatedZoneInWatt` or `HeatLossInWatt` by the installation location, and the energy
output is the AC power times the step length over 3600; `force_convergence` changes nothing; a timestep past the
series' end is a `Refusal::new("IndexError", ...)` that publishes nothing. Save and restore do nothing.

**What not to port.** The configuration is realized: do not re-implement the configuration's generic decoding or its
sizing (`size_pv_system`, `ROOFTOP_POWER_LAW`), no check of `component_id`, no `ConfigSizingError`, no check of the
simulation window. Read each field with `hisim_component::Fields`, the enums with `Fields::wire_enum`. The producer
(`produce_pv_series`, pvlib), the costs, the KPIs and the reports stay Python's.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18, D19, D20 and §4.9.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here, §7 on unit tests above all.
3. `/workspace/rust/component/src/` (`handover.rs`: `parameters`, `repository_text`; the `Component` trait) and
   `/workspace/rust/caching/src/` (`keys.rs`, `local.rs`, `cache_readers.rs`).
4. `/workspace/rust/components/weather/`: an accepted whole component that finds its entry by key the same way.
5. `/workspace/rust/components/generic_pv_system/`: the accepted twin of the step, which you turn into the whole
   component.
6. The Python you port: `pv_system.py` (`__init__`, `i_prepare_simulation`, `build_calculation_inputs`,
   `database_path`, `weather_artifact_key`, `cache_entry`, `i_simulate`, `released_heat_in_watt`), `calculation.py`
   (`PVLibModuleAndInverterEnum`, `DATABASE_FILE_KEYS`, `content_hash`, `PvSeriesInputs`, `PvSeriesColumn`),
   `hisim/caching/keys.py`, `client.py` and `local.py`, `hisim/utils.py` (`HISIMPATH`).
7. `/workspace/tests/rust_twins/test_pv_system.py` and `harness.py`: the tests your crate must pass.

## What to build

Change only `/workspace/rust/components/generic_pv_system/` (its `src/` and its `Cargo.toml`: add `hisim-cache`,
`sha2` and what else you need) and `Cargo.lock`. Its `python/` crate stays as it is and exposes the crate's root type.
Do not change the shared crates (`hisim-component`, `hisim-cache`, `hisim-python-bridge`), another crate,
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something,
write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?`, `handover.repository_text(...)?` and
  the ports alone. The gate refuses a crate whose source reads `attributes`, `state_types`, `state_paths`, `extra`,
  `publishes_a_forecast` or `check_state_kinds`, or writes or deletes a file outside `src/tests.rs`.
- One Rust module per Python module: `pv_system.rs` (the component, its preparation and its step), `calculation.rs` (the
  databases, the content hash, the DTO), `caching.rs` or one module per Python module of `hisim/caching/` you port
  from (the entry's name and its validation), `ports.rs`.
- Unit tests of what the harness does not show, written as properties a reader can check (`rust_coding_style.md` §7:
  never a number copied from Python's output; the digests themselves are the harness's, which computes both sides):
  the database file of each enum member and none under `load_module_data`; the content hash's framing (a sha256
  computed in the test over a small file); the DTO's key-material fields, their order and the payload ones left out;
  every refusal with Python's class: `predictive_control`, a database path that names no file, an entry that is
  missing, one without its `.meta` and one whose `.meta` hashes to another name, a timestep past the series. Build the
  tests' hand-overs from `/task/handover_example.json`'s shape.

## The manifest and the cache

The key needs the producer manifest embedded at build time. Write it once in your session and export it for every
build and test (`cargo clippy`, `cargo test` and `maturin build` all compile `hisim-cache`):

```bash
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
```

The cache entries are on the volume at `/home/agent/hisim-cache`; the recorded traces name it as their cache
directory, and the harness must use it too (`HISIM_CACHE_DIRECTORIES`), since `/workspace/hisim/inputs/cache` is
read-only. Python fills a missing entry there when the harness prepares a PV system before building yours.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json   # written as above
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/generic_pv_system/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_pv_system-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_pv_system.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=pv_system python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ. A refusal of a missing entry names the digest your
component computed: compare it with Python's, `python -c "from tests.rust_twins import test_pv_system as t; ..."`
(`t.python_digest(system)` gives Python's for a system built by one of `t.CONFIGURATIONS`).

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected: the component reads Python's numbers), full-year runs of four golden
setups at 900 s and 60 s with this component in mixed mode against their goldens, clippy clean with and without the
manifest, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives before its first step and from which Python it is ported; the
last results of the checks above; anything you could not make identical and why; anything the guidelines,
`hisim-component` or `hisim-cache` made hard, missed or got wrong; and the clippy result.

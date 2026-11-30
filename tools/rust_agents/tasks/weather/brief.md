# Task: HiSim's weather, `Weather`, as a whole Rust component that finds its prepared series by key

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/weather/` holds the accepted twin of its step,
built from a hand-over that carried the twelve series Python had prepared. Make it a **whole component** (D18 and D19
of the engine spec): built from the component's interface alone (its configuration, the run's simulation parameters
and its ports), it finds and reads its prepared series itself, as Python's `i_prepare_simulation` does on a cache hit,
and then steps as Python's `i_simulate` does. Its outputs must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `WeatherConfig` as realized for the run: `location` (a label), `source_path` (the data file, or the
  stem of a `.dat` file, as an absolute path on this machine), `data_source` (the reader: `DWD_TRY`, `NSRDB`,
  `NSRDB_15MIN`, `DWD_10MIN`, `DWD_15MIN`, `ERA5`, `EPW`), `heating_reference_temperature_in_celsius` and
  `predictive_control`;
- `simulation_parameters` (`hisim_component::SimulationParameters`, read with `handover.parameters()?`): the window, the step
  length, the year, the number of timesteps and, new for this task, **`cache_directories`**: the directories the run
  reads prepared data from, in order (`SimulationParameters.cache_locations()`);
- `input_names`, `connected_inputs`, `output_names`: its ports (no inputs, twelve outputs);
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra (no series, no `publishes_a_forecast`). A read of any of them fails.

## What the component does before its first step

Port `Weather.__init__`'s own check (a set `weather_year` is refused) and what `i_prepare_simulation` does on a cache
hit, in its order, from `hisim/components/weather/weather.py` and `calculation.py`:

1. **The station header** (`get_coordinates`, `StationHeader.read`): the station's name, latitude and longitude, read by
   their labels from the data file's header, which differs by data source: the `LOCATION` line of an EPW file, the
   first two rows of a CSV export, the `label : value` lines at the top of a `.dat` file (a byte order mark dropped).
   The two coordinates are Python's `float()` of the header's text (Python strips surrounding whitespace first).
2. **The content hash** (`WeatherSourceFiles.content_hash`): sha256 over every file the data source's reader may open,
   in `SUFFIXES` order, each as its suffix, a NUL byte, its bytes (or `absent` when the file is not there) and a NUL
   byte; no file at all is a `FileNotFoundError` naming the candidates.
3. **The key** (`build_calculation_inputs`, `series_cache_key`): the DTO `WeatherSeriesInputs` (its key-material
   fields only: `source_path` is payload and stays out) as JSON, with `data_source` as its enum value, and its digest
   by `hisim_cache::producer_key("weather_series", dto_json)`. `hisim-cache` (`/workspace/rust/caching/`, accepted
   in bead 4fhq.60) computes the canonical JSON and the key from the producer manifest the build embeds
   (`HISIM_PRODUCER_MANIFEST`, see below); depend on it, do not reimplement it.
4. **The entry** (`CacheClient.lookup_producer`, `lookup_across`, `CacheEntryMetadata.describes` in `hisim/caching/`):
   the file `weather_series_<digest>.cache` in the first of `cache_directories`, in order, that holds it **with** its
   `.cache.meta` companion whose sha256 is the digest in the file's name. Where Python would compute a missing entry
   (or discard and recompute one that fails the check), the component refuses with a `ValueError` whose message names
   the artifact kind, the digest and the directories it looked in: the producer is ported later (bead 4fhq.62). It
   writes nothing and deletes nothing.
5. **The series** (`read_series`, `WindowOffset.resolve`): the twelve columns of `Weather.LIST_ATTRIBUTE_PER_COLUMN`
   from the entry's CSV, and the row of the run's first timestep. `hisim_cache::cache_readers::weather_series` reads
   them already cut to the run's window; the step, however, reads row `window_offset_in_timesteps + timestep` of the
   **whole** series, so a timestep past the window reads the next rows and only a row past the series' end raises
   Python's `IndexError` (the harness checks it). Keep the whole series and the offset, composing the read from
   `hisim_cache::csv::read_csv` and `hisim_cache::window_offset::resolve`, which are public; do not change
   `hisim-cache`.

A configuration with `predictive_control` set writes the 24 h forecast into the simulation repository every step,
which the component cannot reach: refuse it at construction with `Refusal::new("NotImplementedError", ...)`, as the
twin did. What `i_prepare_simulation` publishes into the simulation repository (the run-window series for the PV and
the building, the weather's key digest, its location and its year) is for Python's other components, which read the
run's own; the component does not publish it.

## The step

Unchanged from the accepted twin: first `if last_timestep_with_update == timestep: set nothing`, then
`if force_convergence: set nothing`; only then publish all twelve outputs (the pressure times 100.0; every other value as
it is) and set `last_timestep_with_update = timestep`. Save and restore do nothing. `last_timestep_with_update` starts at
-1; `get_state`/`set_state` read and write it for debugging, but nothing checks them. A row past the series' end is a
`Refusal::new("IndexError", ...)` that publishes nothing and leaves the remembered timestep as it was.

**What not to port.** The configuration is realized: Python's reader has decoded and validated it before the hand-over
is written, so do not re-implement the configuration's generic decoding: no check of `component_id`, no
`ConfigSizingError`, no check of the simulation window. Read each field with `hisim_component::Fields`, the enum with
`Fields::wire_enum`. The producer (`produce_weather_series`, the readers of the raw data files, the sun position) stays
Python's until bead 4fhq.62; so do the reports.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18, D19 and §4.9: what a whole component is, how a
   run without Python finds its prepared data, and how both are checked.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/` (`handover.rs`, `simulation_parameters.rs`, the `Twin` trait) and
   `/workspace/rust/caching/src/` (`keys.rs`, `local.rs`, `csv.rs`, `window_offset.rs`, `cache_readers.rs`).
4. `/workspace/rust/components/weather/`: the accepted twin of the step, which you turn into the whole component.
5. The Python you port: `/workspace/hisim/components/weather/weather.py` (`__init__`, `i_prepare_simulation` up to
   `read_series` and `WindowOffset.resolve`, `build_calculation_inputs`, `series_cache_key`, `cache_entry`,
   `read_series`, `i_simulate`), `calculation.py` (`WeatherDataSourceEnum`, `WeatherSourceFiles`, `StationHeader`,
   `get_coordinates`, `WeatherSeriesInputs`), `hisim/caching/keys.py`, `client.py` and `local.py`.
6. `/workspace/tests/rust_twins/test_weather.py` and `harness.py`: the tests your crate must pass. A recorded trace is
   replayed **in order from the run's first timestep** on the component as built from its hand-over
   (`harness.replay_recorded_trace`, `hisim.rust_engine.trace.replay_in_order`).

## What to build

Change only `/workspace/rust/components/weather/` (its `src/` and its `Cargo.toml`: add `hisim-cache`, `sha2` and what else
you need) and `Cargo.lock`. The Python module crate `rust/components/weather/python/` stays: it exposes `WeatherTwin` of
your crate's root, so keep that name. Do not change the shared crates (`hisim-component`, `hisim-cache`, `hisim-python-bridge`),
another crate, `rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. If a shared crate
lacks something, write it in your crate and say so in your report. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses a
  crate whose source reads `attributes`, `state_types`, `state_paths`, `extra`, `publishes_a_forecast` or
  `check_state_kinds`, or writes or deletes a file outside `src/tests.rs`.
- One Rust module per Python module: `weather.rs` (the component, its preparation and its step), `calculation.rs` (the
  data sources, the content hash, the station header, the DTO), `caching.rs` or one module per Python module of
  `hisim/caching/` you port from (the entry's name and its validation), `ports.rs`.
- Unit tests of what the harness does not show: the station header of every data source the repository ships (one file
  each under `/workspace/hisim/inputs/weather/`: its name and coordinates as the file states them, read off its header
  in the test), the content hash's framing (a hash computed in the test over a small file and an absent one, each as its
  suffix, a NUL byte, its bytes or `absent`, and a NUL byte) and the key DTO's fields and their order
  (`system_docs/rust_coding_style.md` §7: never a number copied from Python's output; the digests themselves are the
  harness's, which computes both sides); every refusal with Python's class: a `weather_year`, `predictive_control`, no
  data file, a header without a label, an entry that is missing, one without its `.meta` and one whose `.meta` hashes to
  another name. Build the tests' hand-overs from `/task/handover_example.json`'s shape.

## The manifest and the cache

The key needs the producer manifest embedded at build time. Write it once in your session and export it for every
build and test (`cargo clippy`, `cargo test` and `maturin build` all compile `hisim-cache`):

```bash
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
```

The cache entries are on the volume at `/home/agent/hisim-cache`; the recorded traces name it as their cache
directory, and the harness must use it too (`HISIM_CACHE_DIRECTORIES`), since `/workspace/hisim/inputs/cache` is
read-only. Python fills a missing entry there when the harness prepares a weather before building yours.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json   # written as above
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/weather/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_weather-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_weather.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=weather python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ. A refusal of a missing entry names the digest your
component computed: compare it with Python's,
`python -c "from tests.rust_twins import test_weather as t; ..."` (`t.python_digest(weather)` gives Python's for a
weather built by one of `t.CONFIGURATIONS`). To see what Python computes in its preparation, build the component from a
hand-over: `hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component built from it.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected: the component reads Python's numbers), full-year runs of four golden
setups at 900 s and 60 s and two July weeks with this component in mixed mode against their goldens, clippy clean with
and without the manifest, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives before its first step and from which Python it is ported; the
last results of the checks above; anything you could not make identical and why; anything the guidelines,
`hisim-component` or `hisim-cache` made hard, missed or got wrong; and the clippy result.

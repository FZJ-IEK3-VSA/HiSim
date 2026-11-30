# Task: HiSim's occupancy, `UtspLpgConnector`, as a whole Rust component that reads its households' profiles itself

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python component
is the reference and must not change. The crate `/workspace/rust/components/loadprofilegenerator_utsp_connector/` holds the accepted twin of its
step, built from a hand-over that carried the five series Python had read. Make it a **whole component** (D18 and D19
of the engine spec): built from the component's interface alone (its configuration, the run's simulation parameters
and its ports), it reads its households' minute profiles itself and cuts the run's series from them, as Python's
`__init__` (`build`) does when the profiles are shipped or cached, and then steps as Python's `i_simulate` does. Its
outputs must be Python's, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component gets

The hand-over of a whole component (`hisim/rust_engine/twins.py`, the module docstring and `TwinSpec.handover` with
`whole=True`; `/task/handover_example.json` is a real one of this component) carries:

- `config`: the `UtspLpgConnectorConfig` as realized for the run (`data_acquisition_mode`, `household` (one LPG
  reference or a list of them), `energy_intensity`, the three mobility sets, `profile_with_washing_machine_and_dishwasher`,
  `predictive_control`, `result_dir_path`, `cache_dir_path`, `name_of_predefined_loadprofile`,
  `predefined_loadprofile_filepaths`, `guid`, `calculation_index_for_local_lpg`, `cars`), as `to_json` writes it;
- `simulation_parameters` (`hisim_component::SimulationParameters`, read with `handover.parameters()?`): the window, the step
  length, the year, the number of timesteps and, new for these tasks, **`cache_directories`** (the directories the run
  reads prepared data from, in order) and **`inputs_directory`** (where the run's shipped data lies,
  `hisim.utils.get_input_directory()`);
- `input_names`, `connected_inputs`, `output_names`: its ports (two optional warm-water inputs, nine outputs);
- and **nothing of Python's internals**: `attributes` and `state_types` are empty, `state_paths` is empty, there is no
  extra (no series, no `warm_water` constants, no `publishes_a_forecast`). A read of any of them fails.

## What the component does before its first step

Port `UtspLpgConnector.build` and what it calls, in its order, for the two ways a profile is read (the generator itself
is not run: bead 4fhq.65):

**`USE_PREDEFINED_PROFILE`**, the mode every RenoVisor calculation runs: `get_profiles_from_predefined_profile` (the
default profile name; the files of `hisim.utils.HISIMPATH["occupancy"]` below the run's `inputs_directory`, the
electricity file with or without the washing machine and dishwasher; or, when `predefined_loadprofile_filepaths` is set,
that external directory with its name check and its two `ValueError`s), `read_minute_profile` (the two bodily-activity
JSON files and the `Sum [kWh]` / `Sum [L]` columns of the three `;`-separated CSV files, read as `pd.read_csv` reads
them; `common_start_time`), then `series_of_the_run`.

**`USE_LOCAL_LPG` and `USE_UTSP`**, the modes the goldens run: `minute_profile_cache_entries_of_households` (one
request per configuration, or for a list of households without a request guid one request per household with the guid
`vary_guids_for_lpg_utsp_requests_if_config_household_is_a_list_and_contains_duplicated_household_types` gives it), each
request's entry by its legacy key (`minute_profile_key_material`: the configuration's `cache_key_view().to_json()`, then
the entry's content, version and the run's year; `hisim_cache::lpg_minute_profile_key` computes it from the view's JSON
text), filed as `<component_id.name>_<digest>.cache` (`hisim.utils.get_cache_entry`, `CacheClient.lookup_across`) in the
one directory `cache_dir_path` names when the configuration sets it, else the first of `cache_directories`, in order,
that holds it **with** its `.cache.meta` companion whose sha256 is the digest in its name
(`CacheEntryMetadata.describes`). Then every request's households, each cut to the run by `series_of_the_run`, summed per
timestep with Python 3.11's `sum` (from the int 0, left to right) as `get_result_lists_by_summing_over_value_dict` does.
`hisim_cache::occupancy_series` already reads entries this way; reuse it.

**The key view's order.** `to_json` writes the configuration's fields in their declared order and the view clears some
(`ConfigBase.cache_key_view`: the identity's building; `UtspLpgConnectorConfig._clear_non_key_fields`:
`result_dir_path`, `cache_dir_path`, `calculation_index_for_local_lpg`). The hand-over's `config` is parsed into a map
that does not keep JSON's key order, so write the view's JSON from the typed fields in the order the dataclass declares
them, the nested `ComponentID` and LPG references as `to_json` writes them (compare with `.cache.meta` files under
`/home/agent/hisim-cache`, which record Python's key material).

**A missing entry.** Where Python would run the LoadProfileGenerator (or discard and recompute an entry that fails the
check), the component refuses with a `ValueError` whose message names the digest of **every** missing request's key and
the directories it looked in. It writes nothing and deletes nothing.

A configuration with `predictive_control` set writes the 24 h forecast into the simulation repository every step, which
the component cannot reach: refuse it at construction with `Refusal::new("NotImplementedError", ...)`, as the twin did.
What `build` keeps for other components (the cars' profiles, the flexibility) and `i_prepare_simulation` publishes is for
Python's other components; the component does not read or publish it.

## The step

Unchanged from the accepted twin, except that its warm-water constants are no longer handed over: port them from where
Python reads them (`HouseholdWarmWaterDemandConfig` and `PhysicsConfig` in `hisim/components/configuration.py`, the
connector's `DEFAULT_WW_TEMPERATURE_INPUT` and `DEFAULT_WW_MASS_INPUT`), with a unit test pinning each against Python's
value. A timestep past the series is Python's `IndexError`; a supply at the return's temperature its
`ZeroDivisionError`.

**What not to port.** The configuration is realized: do not re-implement its generic decoding and validation (no check
of `component_id`, no `ConfigSizingError`, no check of the simulation window). The LoadProfileGenerator and the UTSP
(`minute_profiles_from_the_generator`, pylpg, `PylpgWorkspace`) stay Python's until bead 4fhq.65, and so do the cars'
data, the flexibility and the reports.

## What to read first

1. `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`, D18, D19 and §4.9.
2. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here; one Rust module per Python module with the
   Python names, Python's operations and order, `hisim_component::Refusal` for every error, no `unwrap`/`expect` outside
   tests, functions of at most 100 code lines and 6 arguments, doc comments on every item.
3. `/workspace/rust/component/src/` (`handover.rs`, `simulation_parameters.rs`, the `Twin` trait) and
   `/workspace/rust/caching/src/` (`loadprofilegenerator_utsp_connector.rs`, `minute_profile_json.rs`,
   `lpg_local_time.rs`, `csv.rs`, `local.rs`, `keys.rs`): the occupancy's reader and key, accepted in beads 4fhq.52 and
   4fhq.60.
4. `/workspace/rust/components/loadprofilegenerator_utsp_connector/`: the accepted twin of the step, which you turn into the whole component.
5. The Python you port: `/workspace/hisim/components/loadprofilegenerator_utsp_connector.py` (`UtspLpgConnectorConfig`,
   `__init__`, `build`, `get_profiles_from_predefined_profile`, `read_minute_profile`, `common_start_time`,
   `minute_profile_cache_entries_of_households`, `minute_profile_key_material`, `lpg_request_days`, the guid variation,
   `series_of_the_run`, `get_result_lists_by_summing_over_value_dict`, `i_simulate`), `hisim/config/base.py`
   (`cache_key_view`), `hisim/utils.py` (`HISIMPATH`, `get_cache_entry`), `hisim/caching/client.py` and `local.py`.
6. `/workspace/tests/rust_twins/test_utsp_connector.py` and `harness.py`: the tests your crate must pass. A recorded
   trace is replayed **in order from the run's first timestep** on the component as built from its hand-over
   (`harness.replay_recorded_trace`, `hisim.rust_engine.trace.replay_in_order`).

## What to build

Change `/workspace/rust/components/loadprofilegenerator_utsp_connector/` (its `src/` and its `Cargo.toml`: add `hisim-cache` and what else you
need), and `/workspace/rust/caching/` where its occupancy reader must serve the component: make what the component
needs public (`series_of_the_run` for a profile read from the shipped files, the minute profile, the summation) and
add what is missing, **without changing what its public functions return**; the gate reruns its key and reader
harnesses. And `Cargo.lock`. The Python module crate `rust/components/loadprofilegenerator_utsp_connector/python/` stays: it exposes
`UtspConnectorTwin` of your crate's root, so keep that name. Do not change `hisim-component`, `hisim-python-bridge`, another crate,
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`; the gate refuses it. Do not depend on pyo3.

- `from_handover` builds the component from `config`, `handover.parameters()?` and the ports alone. The gate refuses a
  crate whose source reads `attributes`, `state_types`, `state_paths`, `extra`, `publishes_a_forecast` or
  `check_state_kinds`, or writes or deletes a file outside a `src/tests.rs`.
- One Rust module per Python module: the component's module for `__init__`, `build` and the step, and a module per other
  Python module you port from (`configuration.rs` for the warm-water constants, `utils.rs` for `HISIMPATH` and
  `get_cache_entry`, ...).
- Unit tests of what the harness does not show: the key view's JSON of at least three configurations (one household, a
  list with duplicates, another mode or name): its fields in the dataclass's order and the cleared ones empty
  (`system_docs/rust_coding_style.md` §7: never a number copied from Python's output; the digests themselves are the
  harness's, which computes both sides), the guids of lists with and without duplicates, the warm-water constants as
  Python's code states them, and every refusal with Python's class: `predictive_control`, an external profile directory
  that does not exist or is empty, a missing entry, one without its `.meta`, one whose `.meta` hashes to another name.
  Build the tests' hand-overs from `/task/handover_example.json`'s shape.

## The manifest and the cache

`hisim-cache`'s key functions need the producer manifest embedded at build time, though the occupancy's legacy key does
not use its fingerprints. Write it once in your session and export it for every build and test:

```bash
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
```

The cache entries are on the volume at `/home/agent/hisim-cache`; the recorded traces name it as their cache directory,
and the harness must use it too (`HISIM_CACHE_DIRECTORIES`), since `/workspace/hisim/inputs/cache` is read-only. It
holds the generator's CHR01 for 2021, which the harness's generator cases and the goldens read; the harness never runs
the generator.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json   # written as above
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd components/loadprofilegenerator_utsp_connector/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_utsp_connector-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache

# the harness, your crate's cases, with the visible traces replayed in order
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_utsp_connector.py

# if you changed hisim-cache: its harnesses, on the module built from it
(cd rust/caching/python && maturin build --release --out /tmp/wheels) && \
    pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_cache-*.whl
HISIM_CACHE_READERS_REQUIRED=1 HISIM_CACHE_READERS_IMPLEMENTATIONS=rust \
    python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_cache_readers.py

# a full year of a real household in mixed mode against its golden (about a minute)
HISIM_TWINS=utsp_connector python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

A failing trace case names the first calls whose outputs differ. A refusal of a missing entry names the digests your
component computed: `t.python_digests(config, parameters)` of `tests/rust_twins/test_utsp_connector.py` gives Python's.
To see what Python builds, `hisim.rust_engine.standin.component_from_handover(handover)` returns the Python component
built from a hand-over.

**What passes:** every case of the harness, the visible and the held-out traces replayed in order within relative 1e-9
/ absolute 1e-12 (bit-identical is expected: the component reads Python's numbers), `hisim-cache`'s key and reader
harnesses on Rust, full-year runs of four golden setups at 900 s and 60 s with this component in mixed mode against
their goldens, clippy clean with and without the manifest, and no read of Python's internals.

## When you are done

Finish with a short report: what the component derives before its first step and from which Python it is ported, and
what you changed in `hisim-cache`; the last results of the checks above; anything you could not make identical and why;
anything the guidelines, `hisim-component` or `hisim-cache` made hard, missed or got wrong; and the clippy result.

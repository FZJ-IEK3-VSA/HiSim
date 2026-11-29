# Task: the Rust reader of the occupancy's cache entries, the LoadProfileGenerator's minute profiles

You are writing a piece of HiSim, a household energy simulator, in Rust: the reader that turns the occupancy's cache
entries (the minute profiles the LoadProfileGenerator computed for a household) into the five series the occupancy
steps with, so a run without Python can start from them. Python is the reference and must not change; your reader
returns from the same files exactly the values Python's component holds, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`, and there you write only one crate,
`rust/hisim-cache/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and `Cargo.lock`). Write
nothing anywhere else. The internet is reachable (crates.io, documentation, source code you want to read).

The crate already reads the weather, PV and solar-gain cache files (`cache_readers.rs`, `csv.rs`) and ports
`WindowOffset.resolve` (`window_offset.rs`). Keep those working: the gate runs their cases too. Reuse
`window_offset.rs` for the window lookup rather than writing a second one.

## What the files are

The occupancy (`UtspLpgConnector`) asks the LoadProfileGenerator for a household's profile of a whole year, one value
per wall-clock minute, and files it as a cache entry (`UTSPConnector_<digest>.cache`): a JSON list with one object per
household of the request, written by `json.dump([vars(profile) for profile in profiles], file)`. Each object has
exactly the fields of `LpgMinuteProfile`: `start_time` (ISO 8601, no time zone), five lists of one number per minute
(`persons_at_high_activity`, `persons_at_low_activity`, `electricity_per_minute_in_kwh`,
`warm_water_per_minute_in_liter`, `inner_device_heat_gains_per_minute_in_kwh`) and four car and flexibility fields
(`flexibility`, `car_states`, `car_locations`, `driving_distances`: objects or lists of any JSON) that this reader does
not use. A real entry is 61 MB: 527,040 minutes per series and large car objects. Python's `json` writes floats in
their shortest round-trip form, a NaN as the bare token `NaN` (and infinities as `Infinity`, `-Infinity`), and an int
as an int (the persons may be ints).

An occupancy of several households has several entries; the run sums the series of every household of every entry.
Finding an entry from the run's inputs is **not** part of this task: you are given the paths.

## What to read first

1. `/workspace/tests/rust_references/cache_readers.py`, `occupancy_series`: **the contract and the reference**, the
   arguments and the result your function has. It calls the component's own methods, so read those:
2. `/workspace/hisim/components/loadprofilegenerator_utsp_connector.py`: `LpgMinuteProfile`,
   `read_cached_minute_profiles`, `minute_values_of` (the minutes in the occupancy's quantities),
   `series_of_the_run` (the window and the averaging to the step), `get_result_lists_by_summing_over_value_dict` (the
   sum over households), `BODY_HEAT_PER_PERSON_IN_WATT`, and `build` for how they fit together.
3. `/workspace/hisim/components/lpg_local_time.py`: `LpgLocalTime.window_in_standard_time`, `standard_time_rows`,
   `first_label_in_year`. Port them as `lpg_local_time.rs`.
4. `/workspace/hisim/window_offset.py` and its port `/workspace/rust/hisim-cache/src/window_offset.rs`.
5. `/workspace/tests/test_rust_cache_readers.py`: the tests your crate must pass (the occupancy cases are at the end;
   the golden case reads every golden setup's entries).
6. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here: one Rust module per Python module with the
   Python names, Python's operations in Python's order, `hisim_twin::Refusal` for every error with the Python
   exception's class name, no `unwrap`/`expect` outside tests, functions of at most 100 code lines and 6 arguments,
   doc comments on every item, the lints.

## What to build

`rust/hisim-cache/src/loadprofilegenerator_utsp_connector.rs` is a placeholder that refuses every call. Replace it,
keeping its public function and signature (re-exported from `lib.rs`):

```rust
pub fn occupancy_series(paths: &[String], window_start: &str, window_end: &str, seconds_per_timestep: i64)
    -> Result<BTreeMap<String, Vec<f64>>, Refusal>;
```

`window_start` and `window_end` are Python's `datetime.isoformat()` of the run's `start_date` and `end_date`, such as
`2021-01-01T00:00:00`; the run's year is the start's year. The keys are the component's attributes:
`electricity_consumption`, `heating_by_residents`, `water_consumption`, `heating_by_devices`, `number_of_residents`.
`/workspace/rust/python/hisim-rust-cache/` (written, do not change it) wraps it as `hisim_rust_cache.occupancy_series`.

Modules: `loadprofilegenerator_utsp_connector.rs` (reading the entries, `minute_values_of`, `series_of_the_run`, the
sum), `lpg_local_time.rs` (`hisim/components/lpg_local_time.py`), and a module for the JSON reading if it grows; unit
tests of what the harness does not show (a refusal's class name, a `NaN` token, an int field, the autumn hour's rows).

## Getting the same values

- **Parsing**: Python's `json` parses every float with a correctly rounded converter. `serde_json` is correctly
  rounded only with its `float_roundtrip` feature, and does not accept `NaN`/`Infinity`; whatever you use, every
  number must come out as the bits Python's `float()` gives, and `-0.0` keeps its sign. An int is read as its value.
  A household object with a missing or an extra field is `Refusal::new("TypeError", ...)` naming the field, as
  `LpgMinuteProfile(**household)` refuses it. The car and flexibility fields only have to be valid JSON; skip them.
- **The minutes** (`minute_values_of`): the residents are `0 + high + low` and their heat `(0.0 + 150 * high) + 100 *
  low`, per minute, over the shorter of the two persons series; electricity and device heat are `(x * 1000) * 60`;
  warm water as read. All five are then cut to the shortest of the five.
- **The clock** (`standard_time_rows`): the profile's minutes are labelled on the Berlin wall clock from
  `first_label_in_year(start_time, year)` (the start time with the run's year). A minute of the spring hour the clock
  skips is dropped; a minute of the autumn hour the clock passes twice appears twice, once at its summer-time instant
  and once at its winter-time instant an hour later; everything is labelled in standard time (UTC + 1 h) and ordered
  by instant, stably. Europe/Berlin follows the EU rule since 1996 (summer time from the last Sunday of March 01:00
  UTC to the last Sunday of October 01:00 UTC); the harness uses the years 2019 to 2021. You may hand-write that rule
  (then refuse a year before 1996, naming it) or use `chrono-tz`.
- **The window** (`window_in_standard_time`, `series_of_the_run`): first refuse a step that is not a whole number of
  minutes (`ValueError`, as Python does, before anything else of the household). `minutes_per_timestep =
  int(seconds_per_timestep / 60)`; `steps = int((end - start).days * 24 * (3600 / seconds_per_timestep))`, with the
  whole days of the span and Python's float arithmetic in that order; the window has `steps * minutes_per_timestep`
  minutes from the run's start, looked up among the standard-time labels as `WindowOffset.resolve` does (its
  refusals are `WindowOffsetError`).
- **The averaging**, only when a step is longer than a minute: the power series are `sum(minutes of the step) /
  minutes_per_timestep`, the warm water the sum, the residents `int(sum / minutes_per_timestep)` (truncated toward
  zero; a NaN mean is Python's `ValueError`). Python's `sum` here is Python 3.11's: it starts from the int 0 and adds
  left to right, so the first addition turns `-0.0` into `0.0`; it is **not** the compensated summation Python 3.12
  added. At a step of one minute the values are the minutes' values, unchanged.
- **The households**: every household of every entry, in order, gives its series; each series of the run is then the
  per-timestep `sum` over the households, again from the int 0, left to right. No paths give five empty series.
- **Refusals**: `ValueError` for a file that cannot be read or is not JSON (naming the file), `TypeError` for a
  household's fields, `ValueError` for the step and for a NaN number of residents, `WindowOffsetError` for the window.
  Never panic.
- **Speed**: a real 61 MB entry takes Python's `json.load` 0.83 s. Read it in well under a second (a release build),
  keeping only the five series; time it on a real entry (`ls -S /home/agent/hisim-cache/UTSPConnector_*.cache`).

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-cache && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_cache-*.whl

# The golden cases build setups and need a writable default cache: the suite clears HISIM_CACHE_*, and the checkout is
# read-only. Run the tests in a writable copy whose cache is the warm cache volume, as the gate does.
rm -rf /tmp/ws && cp -a /workspace/. /tmp/ws/ && ln -sfn /home/agent/hisim-cache /tmp/ws/hisim/inputs/cache
cd /tmp/ws

# minute profiles written as the occupancy writes them, the other readers' files, the refusals (seconds)
HISIM_CACHE_READERS_IMPLEMENTATIONS=rust HISIM_CACHE_READERS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m base tests/test_rust_cache_readers.py

# every golden setup at 900 s and 60 s built and prepared, its cache files read by your crate (a few minutes)
HISIM_CACHE_READERS_IMPLEMENTATIONS=rust HISIM_CACHE_READERS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m system_setups tests/test_rust_cache_readers.py
```

Copy `/workspace` again after you change the crate only if you changed something outside `rust/`; the tests import
your wheel, not the copy's sources. A failing case names the file, the series, the number of rows that differ and the
first of them with both values.

**What passes:** every case of `tests/test_rust_cache_readers.py` with `HISIM_CACHE_READERS_IMPLEMENTATIONS=rust`,
none skipped, and clippy clean. Nothing here needs an approximation: the values are equal bit for bit.

## When you are done

Finish with a short report: the modules you added or changed and which Python each mirrors; the last results of the
checks above; the time your crate takes to read a real 61 MB entry; anything you could not make equal and why;
anything the guidelines or `hisim-twin` made hard, missed or got wrong; and the clippy result.

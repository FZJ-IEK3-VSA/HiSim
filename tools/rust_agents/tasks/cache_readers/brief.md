# Task: Rust readers of the cache files HiSim's weather, PV system and building solar gains write

You are writing a piece of HiSim, a household energy simulator, in Rust: the readers that load the series three data
sources prepare from the cache files Python writes, so a run without Python can start from them. Python is the
reference and must not change; your readers return from the same file exactly the values Python's components hold,
bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`, and there you write only one crate,
`rust/hisim-cache/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and `Cargo.lock`). Write
nothing anywhere else. The internet is reachable (crates.io, documentation, source code you want to read).

## What the files are

A data source prepares its series once and files them in the cache directory; the next run with the same inputs reads
the file instead of computing again. Three of them file CSV text written by pandas `DataFrame.to_csv`, floats in
Python's shortest round-trip form (`0.30000000000000004`, `5.551115123125783e-17`, `-0.0`), a NaN as an empty field:

- **the weather** (`weather_series_<digest>.cache`): a header `standard_time,DNI,DHI,GHI,t_out,altitude,azimuth,
  apparent_zenith,Wspd,Pressure,DNIextra,t_out_daily_average,relative_humidity_in_percent`, then one row per step of
  the whole source year, the first field a naive standard-time label such as `2021-01-01 00:15:00`. The component
  reads the columns into twelve lists and publishes the rows of the run's *window*: the row labelled with the run's
  start and the `timesteps` rows from it, after checking the labels cover the window on an even grid;
- **the PV system** (`pv_series_<digest>.cache`): a header `output_power,dc_power_ratio,solar_power_on_modules_ratio`
  and one row per timestep of the run, no index column;
- **the building's solar gains** (`building_solar_gains_<digest>.cache`): one column `solar_gain_through_windows`,
  one row per timestep of the run.

Finding a file from the run's inputs (its key, `hisim/caching/keys.py`) is **not** part of this task: you are given
the path.

## What to read first

1. `/workspace/tests/rust_references/cache_readers.py`, **the contract and the reference**: `weather_series`,
   `pv_series` and `solar_gains`, the reading in Python from the file alone, with the arguments and the results your
   functions have. The harness checks this reference against the components themselves on every golden setup.
2. The components it states: `/workspace/hisim/components/weather/weather.py` (`i_prepare_simulation`'s cache hit,
   `read_series`, `run_window_of`, `LIST_ATTRIBUTE_PER_COLUMN`), `/workspace/hisim/components/generic_pv_system/
   pv_system.py` (the cache hit around line 615), `/workspace/hisim/components/building/building.py`
   (`fetch_solar_heat_gains_through_windows`).
3. `/workspace/hisim/window_offset.py`: `WindowOffset.resolve`, the window lookup and its refusals. Port it.
4. `/workspace/tests/test_rust_cache_readers.py`: the tests your crate must pass (below).
5. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here. It is written for component twins, but
   its rules hold for this crate too: one Rust module per Python module with the Python names, `hisim_twin::Refusal`
   for every error (with the Python exception's class name), no `unwrap`/`expect` outside tests, functions of at most
   100 code lines and 6 arguments, doc comments on every item, the lints.

## What to build

`/workspace/rust/hisim-cache/` exists with a `Cargo.toml` and a placeholder `src/lib.rs` that refuses every call.
Replace it. Keep its three public functions with their signatures:

```rust
pub fn weather_series(path: &str, window_start: &str, timesteps: usize, seconds_per_timestep: i64)
    -> Result<BTreeMap<String, Vec<f64>>, Refusal>;
pub fn pv_series(path: &str, timesteps: usize) -> Result<BTreeMap<String, Vec<f64>>, Refusal>;
pub fn solar_gains(path: &str) -> Result<Vec<f64>, Refusal>;
```

`window_start` is Python's `datetime.isoformat()` of the run's start, such as `2021-01-01T00:00:00`. The map keys are
the components' attribute names, as the reference returns them. `/workspace/rust/python/hisim-rust-cache/` (written,
do not change it) wraps the three as the Python module `hisim_rust_cache`.

One module per Python module: `cache_readers.rs` (the three readers, `tests/rust_references/cache_readers.py`),
`window_offset.rs` (`hisim/window_offset.py`, what `resolve` needs), and a module for the CSV reading you share
between them; unit tests of what the harness does not show (a refusal's class name, a label at midnight, a field in
exponent form).

## Getting the same values

- **Parsing**: pandas 3.1's `read_csv` parses every float with one correctly rounded converter, so a correctly
  rounded parser gives the same bits: Rust's `str::parse::<f64>` is one. Keep the sign of `-0.0`; read an empty field
  as NaN. Check the header names and look columns up by name, as pandas does; do not trust their position.
- **The weather's labels**: parse `YYYY-MM-DD HH:MM:SS` (a label at midnight may also be written as the date alone at
  a step of a day; the golden files have none) and compare them as times, without a time zone, as
  `WindowOffset.resolve` does: the window's start must be a label, the window's last timestep must be within the file
  and labelled `start + (timesteps - 1) * seconds_per_timestep`, the labels must be ascending. Each refusal is a
  `Refusal::new("WindowOffsetError", ...)` naming the file and what is wrong.
- **The window**: `run_window_of`'s rule exactly: the whole list when the offset is 0 and the list is not longer than
  the window, otherwise `timesteps` values from the offset. The pressure stays in hPa as the file holds it (the
  step multiplies it by 100, not the reader).
- **Refusals**: a file without a column the reader needs is `Refusal::new("KeyError", ...)` naming the column; a PV
  file whose length is not `timesteps` is `Refusal::value_error` naming both lengths; a file that cannot be read or a
  field that is not a number is `Refusal::value_error` naming the file, the line and the field. The solar gains have
  no length check, as in Python. Never panic.
- **Speed**: a weather file at 60 s has 525,600 rows; read it in well under a second (a release build). Do not keep
  columns no reader returns.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-cache && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_cache-*.whl
cd /workspace

# files written as the producers write them, with NaN, signed zeros, subnormal and huge values; the refusals (seconds)
HISIM_CACHE_READERS_IMPLEMENTATIONS=rust HISIM_CACHE_READERS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m base tests/test_rust_cache_readers.py

# every golden setup at 900 s and 60 s built and prepared, its cache files read by your crate (a few minutes)
HISIM_CACHE_READERS_IMPLEMENTATIONS=rust HISIM_CACHE_READERS_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m system_setups tests/test_rust_cache_readers.py
```

A failing case names the file, the series, the number of rows that differ and the first of them with both values.

**What passes:** every case of `tests/test_rust_cache_readers.py` with `HISIM_CACHE_READERS_IMPLEMENTATIONS=rust`,
none skipped, and clippy clean. Nothing here needs an approximation: the values are equal bit for bit.

## When you are done

Finish with a short report: the crate's modules and which Python each mirrors; the last results of the checks above;
the time your crate takes to read the largest weather file; anything you could not make equal and why; anything the
guidelines or `hisim-twin` made hard, missed or got wrong; and the clippy result.

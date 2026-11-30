# Task: HiSim's weather producer in Rust: a data source's raw file to the full-year weather frame

You are converting one producer of HiSim, a household energy simulator, into Rust. On a cache miss the weather computes
its full-year frame from the data source's raw file: `produce_weather_series` in
`/workspace/hisim/components/weather/calculation.py`. A run without Python must compute that miss itself (D19 of
`/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md`), with Python's producer as the oracle: **bit-identical
where it can be; where numpy's transcendental functions make that impossible, within D7's tolerance (relative 1e-9,
absolute 1e-12), every such case stated.** Only a producer bit-identical in every case may later write under Python's
cache key; a tolerant one computes in memory and writes nothing.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, the source of pandas 3.1.0, numpy 2.4.6 and pvlib 0.16.1).

## What the producer does

`produce_weather_series(inputs)` (read it whole, with every function it calls):

1. **Read the raw file** with its data source's reader (`read_source_data`): `read_dwd_try_data` (a `.dat` file; the
   direct normal irradiance computed from the beam horizontal one and the sun position, since no processed `.csv` ships),
   `read_nsrdb_data`, `read_nsrdb_15min_data`, `read_dwd_10min_data`, `read_dwd_15min_data`, `read_era5_data` (the last
   three also compute the direct normal irradiance from the sun position) and `read_epw_data`; then
   `RelativeHumidity.checked`. Each reader stamps its rows with an index in a zone: `Europe/Berlin` for the DWD test
   reference years and NSRDB (hourly, labelled at :30), a fixed UTC offset from the header for EPW, UTC for the
   sub-hourly sources.
2. **Bring every column to one minute** (`resample_to_one_minute`): linear interpolation in place for the sub-hourly
   sources; for the hourly ones `interpolate`, which pads the year's first midnight and the end of the last hour first.
3. **The sun position and the extraterrestrial irradiance** on the one-minute index: `pvlib.solarposition.get_solarposition`
   (method `nrel_numpy`, NREL's SPA in numpy, no numba) and `pvlib.irradiance.get_extra_radiation` (method `spencer`).
4. **Aggregate to the step length** (`aggregate_to_timestep`: a resample mean unless the step is 60 s, the wind speed
   resampled even then), **label each row** in the source's standard time (`timestep_labels`,
   `WindowOffset.standard_time_labels` in `/workspace/hisim/window_offset.py`), and add the **daily average temperature**
   (`calculate_daily_average_outside_temperature`, with its reproduced off-by-one).

The frame has the twelve columns of `PRODUCED_COLUMNS` in order and one label per row.

## What was measured on this image (numpy 2.4.6 with AVX512, pandas 3.1.0, pvlib 0.16.1)

- **numpy's `cos`, `sin`, `deg2rad` and `rad2deg` equal libm's** (Rust's `f64::cos`, ...) on 10⁶ arguments.
  **`tan`, `arcsin`, `arccos`, `arctan2`, `arctan` and `power` do not** (0.1 to 9 % of arguments differ in the last
  bit: numpy dispatches them to AVX512 kernels). SPA uses `arctan2`, `arcsin` and `tan`, so the sun position and
  everything computed from it are expected within tolerance, not exact. The harness's `TOLERATED` table states exactly
  which columns may differ, and why.
- **pandas' linear interpolation equals `np.interp`'s formula** exactly (on 525 541 interpolated minutes).
- **numpy's `mean` of a block equals `np.sum(block) / n`**, numpy's pairwise summation (8 accumulators, blocks of 128):
  port that algorithm, not a left-to-right sum; the daily average uses it.
- **pandas' resample mean equals none of** a left-to-right sum, numpy's pairwise sum, `math.fsum`, Kahan's or Neumaier's
  compensated sums (45 % of 15-minute bins differ from each). Your first step: read pandas 3.1.0's `group_mean` in
  `pandas/_libs/groupby.pyx` (the wheel ships no `.pyx`; take the source of the tag `v3.1.0`), find the summation and the
  division it does, and reproduce it. Without it the aggregated columns cannot be exact.
- **CSV floats**: pandas' C parser does not use a correctly rounded conversion by default; check each reader's columns
  against Rust's `str::parse::<f64>` over every shipped file, and port pandas' `precise_xstrtod` if any value differs.

Expected split, to be confirmed or improved by you: **exact** — the labels, `DHI`, `GHI`, `t_out`, `Wspd`, `Pressure`,
`relative_humidity_in_percent`, `t_out_daily_average`, `DNIextra` (Spencer uses only `cos` and `sin`), and `DNI` of the
sources that read it from the file (NSRDB, NSRDB_15MIN, EPW); **within tolerance** — `altitude`, `azimuth`,
`apparent_zenith`, and `DNI` of DWD_TRY, DWD_10MIN, DWD_15MIN and ERA5. If you make a tolerated column exact (for
example by porting numpy's kernels), say so; if an exact column cannot be, stop and report why with the first differing
case instead of loosening anything.

## What to build

The crate `/workspace/rust/components/weather/calculation/` (`hisim-weather-calculation`) is a placeholder that refuses
every input; it lies beside the weather component's crate as `calculation.py` lies beside `weather.py`. Write the
producer there, **one Rust module per Python module** with Python's names (`calculation.rs` for `calculation.py`, a
module per pvlib module you port: `solarposition.rs` and `spa.rs` for `pvlib/solarposition.py` and `pvlib/spa.py`,
`irradiance.rs`; one for the pandas and numpy operations you reproduce, named after what they are: `resample.rs`,
`pairwise_sum.rs`). Keep the public `WeatherSeriesInputs`, `ProducedFrame`, `produce_weather_series` and
`produce_weather_series_json`: the PyO3 crate `calculation/python/` (`hisim_rust_weather_calculation`) calls them and
may change only if a signature must. Depend on `hisim-component` (`Refusal`, Python's numerics); add crates you need
(a CSV reader, `chrono-tz` for `Europe/Berlin`). Do not change any other crate, `rust/Cargo.toml` (members are set),
`rust/clippy.toml` or `rust/rustfmt.toml`; do not change `rust/components/weather/src/`. Every refusal carries Python's
exception class (`FileNotFoundError` for a missing file, `ValueError` for a bad humidity, an EPW short of a year, an
unsupported data source).

**Unit tests** follow `/workspace/system_docs/rust_coding_style.md` §7: properties a reader can check, never a number
copied from Python's output (the harness compares with Python). For example: the interpolated value halfway between
two hourly samples is their mean; a one-minute series' 15-minute mean of a constant is that constant; the pairwise sum
of 8 ones is 8 and of 129 values sums its blocks of 128 and 1 in that order; the extraterrestrial irradiance lies
within 3.4 % of the solar constant; the sun is below the horizon at local midnight in Aachen in January. **Every
transcendental function you port or call gets its own table of property cases** (quadrants of `arctan2`, the domain
ends of `arcsin`, odd symmetry, `tan` near its poles), because the harness sees it only through whole frames.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-weather-calculation
(cd components/weather/calculation/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_weather_calculation-*.whl
cd /workspace
# every case against Python's producer (17 full years, about 3 s of Python each; -k narrows it while you work)
HISIM_PRODUCER_IMPLEMENTATIONS=rust HISIM_PRODUCER_REQUIRED=1 \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_producers/test_weather_series.py
```

A failing case names, per column, the rows that differ and the first one. `TOLERATED` in the harness is fixed: you
cannot widen it, and the gate runs the committed harness.

**What passes:** every case of the harness on the Rust module, clippy clean, `cargo test` green, nothing changed outside
the crate and its PyO3 crate.

## When you are done

Report: the module layout and what each module ports; which columns are exact for which sources and which within
tolerance, with the largest relative deviation you saw per tolerated column; how pandas' resample mean sums and how you
reproduced it; whether any CSV value needed pandas' parser; the producer's time for a minutely year against Python's
(about 3 to 5 s); and anything the guidelines or `hisim-component` made hard.

# Task: the cache keys a run without Python finds its prepared data by, in Rust

You are porting one piece of HiSim, a household energy simulator, into Rust. Python is the reference and must not
change. A run without Python (D19 of the engine spec) reads the weather, PV, solar-gain and load-profile series Python
prepared from HiSim's cache, and finds each file by its **cache key**. Your task is to compute those keys in Rust,
character for character as Python does.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What a key is

- **A producer's key** (`hisim/caching/keys.py`, `CacheKey`): the *material* is `kind:code_fingerprint:third_party_fingerprint:dto_json`,
  and the *digest* is the sha256 hex of the material's UTF-8 bytes. The kind names the producer (`weather_series`,
  `pv_series`, `building_solar_gains`, `car_profile`). The two fingerprints hash the producer's Python sources and
  pin the installed libraries; Rust cannot compute them, so **the build embeds them**:
  `python -m hisim.rust_engine.producer_manifest` prints them as JSON, and the build is pointed at that file with the
  environment variable `HISIM_PRODUCER_MANIFEST`. The `dto_json` is `CanonicalJson.dumps` of the producer's inputs:
  `json.dumps(tree, sort_keys=True, separators=(",", ":"))`, with Python's `ensure_ascii` and Python's float repr.
- **The occupancy's legacy key** (`hisim/components/loadprofilegenerator_utsp_connector.py`,
  `UtspLpgConnector.minute_profile_key_material`): its configuration's key view as `dataclasses_json`'s `to_json`
  writes it (`json.dumps(value)`: separators `", "` and `": "`, keys in the dataclass's order, `ensure_ascii`), then
  `:lpg_minute_profiles:version=2:lpg_request=<year>-01-01..<year+1>-01-01`; its digest
  (`hisim/caching/local.py`, `CacheEntryMetadata.hash_of`) is the sha256 hex of the material, the `<sha>` in the
  entry's file name `<component name>_<sha>.cache`.

Building each producer's inputs from a component's configuration is **not** this task: it belongs to each data
source's whole conversion. Here the inputs arrive as JSON text.

## What to build

In the crate `rust/hisim-cache` (it already holds the cache *readers*) and its Python module
`rust/python/hisim-rust-cache`, five functions with exactly the names, arguments and results of the Python reference
`/workspace/tests/rust_references/cache_keys.py`:

| function | returns |
|---|---|
| `producer_manifest()` | `{kind: {"code_fingerprint": ..., "third_party_fingerprint": ...}}`, the embedded manifest |
| `canonical_json(dto_text)` | the canonical JSON of a DTO given as JSON text in any formatting and key order |
| `producer_key(kind, dto_text)` | `(material, digest)` |
| `legacy_json(value_text)` | the `to_json` form of a value given as JSON text, keys in the text's order |
| `lpg_minute_profile_key(view_text, year)` | `(material, digest)` of an occupancy's key |

A refusal is a Python `ValueError` (`hisim_twin::Refusal`'s `ValueError`): text that is not exactly one JSON value, a
non-finite number (`NaN`, `Infinity`, which Python's parser accepts and canonical JSON refuses), a kind the manifest
does not name (the message names the kind), and any key function of a module built without a manifest (the message
names `HISIM_PRODUCER_MANIFEST`).

**The manifest at build time.** A `build.rs` in `hisim-cache` reads the file `HISIM_PRODUCER_MANIFEST` names and
embeds it (copy it to `OUT_DIR`, `include_str!` it; `cargo:rerun-if-env-changed` and `rerun-if-changed`). Without the
variable the crate still builds, clippy and `cargo test` still pass, and the key functions refuse. Parse the manifest
once.

**Python's JSON, exactly.** Read `json.dumps` and its encoder (CPython's `Lib/json/encoder.py` and `_json.c`):
- floats: `float.__repr__`, the shortest round-trip digits, with exponent notation below 1e-4 and from 1e16 up
  (`1e-05`, `0.0001`, `1e+16`, `1234567890123456.0`, `-0.0`, `5e-324`); `hisim_twin::numbers::py_float_repr` was written
  for error messages, so test it against these before you rely on it;
- an int stays an int, a float stays a float (`1` and `1.0` render differently); parse numbers exactly
  (serde_json's `float_roundtrip`), ints up to the range of `i64`/`u64`;
- strings with `ensure_ascii`: `\"`, `\\`, `\n`, `\r`, `\t`, `\b`, `\f`, other characters below 0x20 and from 0x7f
  up as `\u00XX`/`\uXXXX` in lower-case hex, characters beyond the basic plane as their UTF-16 surrogate pair; `/`
  is not escaped;
- `sort_keys` sorts by the keys' Python string order (code points), not by their escaped form;
- `legacy_json` keeps the keys in the order of the text. **Do not enable serde_json's `preserve_order` feature**:
  cargo unifies features, so it would change the map of every crate in the workspace. Parse into an ordered tree of
  your own (a `Visitor` over serde_json's `Deserializer`, or a small parser).

`sha2` from crates.io for the digest is fine.

## The rules

- Change only `rust/hisim-cache/`, `rust/python/hisim-rust-cache/` and `rust/Cargo.lock`. Not `hisim-twin`, not
  another crate, not `rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`. If the shared crate lacks
  something, write it in yours and say so in your report. `hisim-cache` does not depend on pyo3.
- `/workspace/system_docs/rust_coding_style.md`: one Rust module per Python module with the Python names (`keys.rs`
  for `hisim/caching/keys.py`, `local.rs` for the hash in `hisim/caching/local.py`, `producer_manifest.rs` for
  `hisim/rust_engine/producer_manifest.py`, a module for Python's `json` encoding, the occupancy's key in the
  existing `loadprofilegenerator_utsp_connector.rs`), Python's operations and order, `hisim_twin::Refusal` for every
  error, no `unwrap`/`expect` outside tests, functions of at most 100 code lines and 6 arguments, doc comments on
  every item naming the Python they stand for.
- Unit tests in Rust of the float and string spellings above and of every refusal.
- Read first: `/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md` D19, `/workspace/hisim/caching/keys.py`,
  `/workspace/hisim/rust_engine/producer_manifest.py`, `/workspace/tests/rust_references/cache_keys.py`,
  `/workspace/tests/test_rust_cache_keys.py`, then the crate.

## How to build and check

```bash
cd /workspace && python -m hisim.rust_engine.producer_manifest > /tmp/producer_manifest.json
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings          # without the manifest: must pass
HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json cargo test --workspace
(cd python/hisim-rust-cache && HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_cache-*.whl
cd /workspace

# the generated values, the refusals and the manifest (seconds)
HISIM_CACHE_KEYS_REQUIRED=1 HISIM_CACHE_KEYS_IMPLEMENTATIONS=rust python -m pytest -p no:cacheprovider -q -n 4 \
    -m base tests/test_rust_cache_keys.py
# every key of every golden setup at 900 s and 60 s (about two minutes; builds setups, so run it in a writable copy
# of the checkout whose hisim/inputs/cache is your cache directory, as the gate does)
HISIM_CACHE_KEYS_REQUIRED=1 HISIM_CACHE_KEYS_IMPLEMENTATIONS=rust python -m pytest -p no:cacheprovider -q -n 4 \
    tests/test_rust_cache_keys.py
# the readers of the same crate still pass
HISIM_CACHE_READERS_REQUIRED=1 HISIM_CACHE_READERS_IMPLEMENTATIONS=rust python -m pytest -p no:cacheprovider -q -n 4 \
    tests/test_rust_cache_readers.py
```

Your container has 4 CPUs.

**What passes:** clippy clean with and without the manifest; `cargo test`; every case of `tests/test_rust_cache_keys.py`
on the Rust module, none skipped (every producer key and occupancy key of every golden setup at 900 s and 60 s,
the generated values, the refusals, the embedded manifest equal to the environment's); and every case of
`tests/test_rust_cache_readers.py` still.

## When you are done

Finish with a short report: the modules and what each ports; how the manifest is embedded and what a build without
it does; the float and string cases that needed care; the last results of the checks above; anything the guidelines
or `hisim-twin` made hard, missed or got wrong; and the clippy result.

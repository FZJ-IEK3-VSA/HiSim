# Task: Rust reads a realized record and its parameters, as Python's reader does

You are converting one layer of HiSim, a household energy simulator, into Rust. The Python code is the reference and
must not change. A run without Python starts from a **realized record** (spec
`/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead 4fhq.71): the energy-system file a run writes
back, every preset expanded into a complete `config` block, every sized value written as the number it was sized to,
nothing `AUTO`, the switched-off groups absent; and its `realized.simulation.yaml`. Write the function that reads them,
in `/workspace/rust/energy_system/src/record.rs` (and the modules it needs beside it), so that its JSON equals the
reference's for every golden setup and it refuses what Python refuses, with Python's exception class and catalogue
identifier.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## The function

`hisim_wiring::realized_record_json(record_text, parameters_text, path_roots_json) -> Result<String, Refusal>`
(placeholder in `record.rs`; the PyO3 module `hisim_rust_wiring.realized_record` in `rust/energy_system/python/` already
calls it). The inputs are the record's YAML text, the parameters' YAML text, and the path roots as a JSON object of
variable name to directory (`{"inputs": "/…/hisim/inputs", "utsp_results": …, "cache": …, "cwd": …}`). The output is
the JSON of `tests/rust_references/realized_record.py`, `realized_record_of` (read its docstring first):

- `name` and `setup_kind` (the kind's value, `residential`);
- `simulation_parameters`: the run's parameters as a whole component's hand-over carries them
  (`hisim/rust_engine/twins.py`, `simulation_parameters_of`), without `cache_directories` and `inputs_directory`:
  `start_date`, `end_date` (ISO text, `2021-01-01T00:00:00`), `seconds_per_timestep`, `year`, `timesteps`, `country`,
  `weather_year`, `part_load_above_seconds`, `surplus_control`, `multiple_buildings`. Port what
  `SimulationParametersReader.build` (`hisim/energy_system/executor.py`) and `SimulationParameters`
  (`hisim/simulationparameters.py`) derive from the file: the defaults of what it leaves out, the year, the number of
  timesteps;
- `components`, in file order, each `name` (the file's key), `runtime_name`, `class` (the dotted path of the class,
  not the spelling the file wrote), `config_class`, `config` and `items`.

What turns a record's `config` block into the hand-over's `config` (Python: `hisim/energy_system/configure.py`,
`EntryConfigurator`; `hisim/energy_system/codec.py`, `ConfigValueCodec.to_deserializer_payload`; the class's own
`from_dict`/`to_json`):

1. **The identity:** a block carries none; `component_id` is `{"name": <the file's key>, "building": null, "unit":
   null}`, and `runtime_name` is its key (`ComponentID.key`: building, unit and name joined by `_`, the absent left
   out). Records written from files that import assemblies carry other identities: out of scope, refuse them as not
   implemented with a message that says so.
2. **Enums:** a field whose value is a member of an enum is written by the member's name (`energy_carrier: GAS`) and
   carried by its value (`"Gas"`). Only top-level fields of the block are enum fields; a name the enum lacks is
   Python's `EF-1A`.
3. **Paths:** a path field's `${var}/rest` is expanded against the path roots (`hisim/energy_system/path_resolver.py`,
   `PathFieldCodec.resolve`); a variable that is not a root is `EF-04`.
4. **Everything else passes through as written**: numbers, booleans, null, strings, nested mappings and lists. The
   comments a record carries (`# sized from …`) are YAML comments.

Which field is an enum (and its member-to-value map), which is a path, the class's field order, its configuration
class and the spellings a file may write under `class` for it are in the **config manifest**,
`rust/energy_system/config_manifest.json` (`tests/rust_references/config_manifest.py`), embedded as
`record::CONFIG_MANIFEST`. Read it; do not hard-code per-class knowledge, and do not edit the manifest (it is
generated; the harness keeps it current). A `class` that is not a spelling of any class in the manifest is `EF-10`.

**The YAML.** Python reads the record with PyYAML's safe loader, which is YAML 1.1: `yes`/`no`/`on`/`off` are booleans
there, a float needs a dot (`1e3` is text, `1.0e3` a float), and a number keeps every digit
(`8558.827420000001` must arrive as the same `f64`, and `20` as an integer). Use a parser and settings that give
PyYAML's values for what records contain; say in your report which crate and why. A text that is no YAML mapping is
`EF-03`, as `hisim/energy_system/document.py` says.

**What it refuses**, with the class and the identifier `tests/test_rust_realized_record.py` reads from the message
(`<Class>: <EF-..> at …`): a field left `AUTO` (`EnergySystemRecordError: EF-61`, as
`refuse_what_was_sized` in the reference says: a record sizes nothing), a class or module that does not exist
(`EnergySystemClassBindingError: EF-10`), an enum member the enum lacks (`EnergySystemClassBindingError: EF-1A`), a path
variable nobody registered (`EnergySystemClassBindingError: EF-04`), a text that is no YAML mapping
(`EnergySystemFormatError: EF-03`). Use `hisim_component::Refusal` with the class name and a message that starts with
the identifier and names the location as Python's does.

## Where it goes

`/workspace/rust/energy_system/` is the crate `hisim-wiring`, which mirrors `hisim/energy_system/` (its README is the
crate's `lib.rs` doc comment). One Rust module per Python module you port, named as it: `record.rs` holds the entry
function; add `document.rs`, `loader.rs`, `codec.rs`, `configure.rs`, `path_resolver.rs` and `simulation_parameters.rs`
(or the subset you need) for what you port of each. Change only `rust/energy_system/src/`, its `Cargo.toml` (add the
YAML crate) and `rust/Cargo.lock`; not `config_manifest.json`, not `rust/energy_system/python/`, not another crate.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: one module per Python module with Python's names, `Refusal` for
   every error, no `unwrap`/`expect` outside tests, functions of at most 100 code lines and 6 arguments, doc comments
   on every item; and **§7, the unit tests**: a unit test states a property a reader can check, never a number copied
   from Python's output; agreement with Python is the harness's.
2. The reference and the harness: `/workspace/tests/rust_references/realized_record.py`,
   `/workspace/tests/test_rust_realized_record.py`.
3. The Python you port: `hisim/energy_system/document.py`, `loader.py` (as far as a record needs), `classes.py` (the
   class resolution and its `EF-10`), `codec.py` (`to_deserializer_payload`, `_decode_enum`), `configure.py`
   (`EntryConfigurator._realize_origin`, `_expand_paths`, `is_path_field`), `path_resolver.py`, `record.py`,
   `executor.py` (`SimulationParametersReader`), `hisim/simulationparameters.py`, `hisim/config/base.py`
   (`ComponentID.key`).
4. A real record: build one (below) and read it beside the reference's JSON.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-wiring
(cd energy_system/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_wiring-*.whl

# The golden cases build setups, which need a writable cache: run them in a writable copy whose default cache is the
# persistent cache volume (the suite clears HISIM_CACHE_*, tests/conftest.py).
rm -rf /tmp/ws && cp -a /workspace/. /tmp/ws/ && rm -rf /tmp/ws/hisim/inputs/cache \
    && ln -sfn /home/agent/hisim-cache /tmp/ws/hisim/inputs/cache && cd /tmp/ws
HISIM_REALIZED_RECORD_IMPLEMENTATIONS=rust HISIM_REALIZED_RECORD_REQUIRED=1 \
    python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_realized_record.py
# one record to look at:
python -c "from tests.test_rust_realized_record import golden_record as g; r, p, _ = g('gas_boiler_household', 900); print(r); print(p)"
```

A failing golden case names the first component whose reading differs; compare its `config` with the reference's.

**What passes:** every case of `tests/test_rust_realized_record.py` on Rust, none skipped (all 23 golden setups at
900 s and 60 s, and the six broken records), the crate's wiring harnesses unchanged (`tests/test_rust_wiring.py`,
`test_rust_wiring_plan.py`, `test_rust_wiring_rules.py`), fmt and clippy clean.

## When you are done

Finish with a short report: which Python each module ports; the YAML crate and how its values match PyYAML's; the last
results of the checks above; anything you could not make identical and why; anything the guidelines,
`hisim-component` or the manifest made hard or missed.

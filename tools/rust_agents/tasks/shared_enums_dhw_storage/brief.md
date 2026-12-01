# Task: `hisim-dhw-storage` names every enum member through the shared crate

You are tidying one Rust component of HiSim, a household energy simulator: `/workspace/rust/components/simple_water_storage/simple_dhw_storage/` (package
`hisim-dhw-storage`), the accepted whole Rust port of a Python component, which already declares its ports
(`Component::declare`, bead 4fhq.72). It was written before the shared crate got one spelling of every enum member
(bead 4fhq.79), so it keeps its own copies. Remove them. Behaviour does not change: the step, the declaration and every
refusal stay exactly as they are.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else, and only in this crate.

## What to change

- Every enum the crate mirrors from `hisim/loadtypes.py` (`LoadTypes`, `Units`, `EnergyRole`, `EnergyBalanceCarrier`,
  `EnvironmentNode`, `ComponentType`, `InandOutputType`, `InstallationLocation`, ...) or `hisim/config/channels.py`
  (`DispatchRule`) goes; the crate uses `hisim_component::loadtypes` and `hisim_component::channels` instead
  (`/workspace/rust/component/src/loadtypes/`, `channels.rs`): `.name()` for a member's name, `.value()` for its value
  (a unit's symbol), `.qualified_name()` for `ComponentType.BATTERY`, `Fields::wire_enum::<InstallationLocation>` to
  read one from the configuration, the shared methods such as `InstallationLocation::releases_into_heated_zone`. A
  string constant that spells a member or a tag (`"ELECTRICITY"`, `"ComponentType.BUILDINGS"`) becomes the member.
  An enum of the component's own Python module stays, declared with `hisim_component::python_enum!`.
- Every declared port is built with the shared constructors: `DeclaredInput::new(name, load_type, unit, mandatory)`
  (`.allowing_unconnected()`), `DeclaredOutput::new(name, load_type, unit)` with `.with_energy_port(..)`,
  `.with_component_types(..)`, `.standing_for(..)`, `EnergyPortDeclaration::new(role, carrier)` with `.negated()`,
  `.with_environment(..)`; a constant port the crate needs in several places may stay a `const fn` or a function over
  the shared enums.
- A port's Python field name is written once, as `field: required "Name" => CONSTANT` in `input_ports!` /
  `output_ports!`, and the declaration names it by that constant.
- Unit tests that compared the crate's own mirror with spelled members go with the mirror; the shared crate tests its
  enums. Tests of the component's behaviour stay, rewritten onto the shared names, and keep stating properties
  (`/workspace/system_docs/rust_coding_style.md` §7).

`/workspace/rust/components/advanced_battery_bslib/src/declaration.rs` is a finished example of the target shape.
`/workspace/system_docs/rust_coding_style.md` §3 is the rule.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-dhw-storage
(cd components/simple_water_storage/simple_dhw_storage/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_dhw_storage-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
HISIM_DECLARATIONS_TWINS=dhw_storage HISIM_DECLARATIONS_REQUIRED=dhw_storage \
    python -m pytest -p no:cacheprovider -q tests/rust_twins/test_declarations.py -k test_the_rust_declaration_is_python_s
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_dhw_storage.py
```

**What passes:** no enum mirror and no struct literal of a declared port left in the crate (the gate greps for them),
the declaration of every instance in every golden setup still equal to Python's, the harness still green on Rust with
its traces, fmt and clippy clean, `cargo test -p hisim-dhw-storage` green.

## When you are done

Report: what you removed and what replaced it; any member or helper the shared crate lacked (do not change
`rust/component/`); the last check results.

# Task: `MoreAdvancedHeatPumpHPLibControllerSpaceHeating` declares its ports in Rust, from its realized configuration alone

You are extending one Rust component of HiSim, a household energy simulator: `/workspace/rust/components/more_advanced_heat_pump/controller_space_heating/`
(package `hisim-heat-pump-controller-sh`), the accepted whole Rust port of the Python component `hisim.components.more_advanced_heat_pump.controller_space_heating.MoreAdvancedHeatPumpHPLibControllerSpaceHeating`. A run without Python
(`/workspace/roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead 4fhq.72) wires a system from what every
component declares. Implement `Component::declare` for the crate's component type: from its realized configuration and
the run's simulation parameters, state exactly what Python's `__init__` declares. The step code stays as it is.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else.

## What to produce

`hisim_component::Declaration` (`/workspace/rust/component/src/declaration.rs`; read its doc comments first) is the JSON
of `/workspace/tests/rust_references/declarations.py`'s `declaration_of`, the oracle. Port, from the Python component's
module and the classes it inherits, in Python's order:

- `class_name`, `full_class_name`, `kind`: the class, its dotted path, the kind base class (`PhysicsComponent`, ...);
- `inputs`: every `add_input` / `ComponentInput` of `__init__` (and what a base class or a subcomponent adds), in
  creation order, with load type and unit by member name, the unit's symbol, `mandatory` and
  `allow_unconnected_mandatory`; an input that depends on the configuration (a flag, a carrier) only where Python
  creates it;
- `outputs`: every output in creation order, with load type, unit, symbol, `source_component_class`, the output's
  energy port (`EnergyPort`: role, carrier, environment, negated; `None` when it declares none) and the
  `ComponentType` members among its `postprocessing_flag`;
- `default_connections`: every `add_default_connections` (`get_default_connections_from_*`), keyed by the source class
  name, each `source_output` and `target_input`, in declaration order;
- `default_feeds` (a dynamic component's `dynamic_default_connections`, by participant class) and `feed_rule`
  (`by_class` unless the class overrides `default_connections_for`; the electricity meter and the building have their
  own rules, described on `FeedRule`);
- for an aggregator only (it declares `CHANNELS` and the resolution hook): `channels`, `published_signals` and the gas
  and fuel meters' `carrier_check`; otherwise `aggregator: false` and empty lists.

A configuration Python's `__init__` refuses is refused with Python's exception class. Read the configuration with
`hisim_component::Fields`, the enum readers; never re-implement the reader's generic validation.
Constants belong in one place, and every spelling has one:

- a member of an enum of `hisim/loadtypes.py` (`LoadTypes`, `Units`, `EnergyRole`, `EnergyBalanceCarrier`,
  `EnvironmentNode`, `ComponentType`, `InandOutputType`, `InstallationLocation`, ...) is named through
  `hisim_component::loadtypes`, generated from the Python: `LoadTypes::Electricity.name()`, `Units::Watt.value()`,
  `ComponentType::Battery.qualified_name()`; a channel's dispatch rule is `hisim_component::channels::DispatchRule`.
  Where the crate mirrors such an enum itself (a `loadtypes.rs`, an enum in
  another module), replace that mirror with the shared one; the step code changes only its imports. An enum of the
  component's own Python module stays in the crate, declared with `hisim_component::python_enum!`;
- a port's Python field name is written once, in the crate's `input_ports!` / `output_ports!` as
  `field: required "Name" => CONSTANT`, and the declaration names the port by that constant;
- a declared port is built with the shared constructors: `DeclaredInput::new(name, load_type, unit, mandatory)`,
  `DeclaredOutput::new(name, load_type, unit)` with `.with_energy_port(..)`, `.with_component_types(..)` and
  `.standing_for(..)`, `EnergyPortDeclaration::new(role, carrier)` with `.negated()` and `.with_environment(..)`;
- `default_connections` is `hisim_component::default_connections(groups)` over `DefaultConnectionGroup { source_class,
  connections: &[(source_output, target_input)] }` constants, one per `add_default_connections` call; a sizable field's
  `ConfigSizingError` is `hisim_component::refuse_unresolved_sized_fields(config, name, config_class, &FIELDS)`. Do not
  copy either, and do not add a table that checks the crate's own constants against each other.

`/workspace/rust/components/advanced_battery_bslib/src/declaration.rs` is a finished example.

## Tests

Unit tests follow `/workspace/system_docs/rust_coding_style.md` §7: properties a reader can check (an input exists only
when its flag is set, an output carries the port its quantity is, a default connection names an output the source
class declares), never a declaration pasted from Python. Agreement with Python is the harness's
(`/workspace/tests/rust_twins/test_declarations.py`, the case `test_the_rust_declaration_is_python_s`, which compares
every instance of the class in every golden setup at 900 s and 60 s).

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
(cd /workspace && python -m hisim.rust_engine.producer_manifest) > /tmp/producer_manifest.json
export HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test -p hisim-heat-pump-controller-sh
(cd components/more_advanced_heat_pump/controller_space_heating/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_heat_pump_controller_sh-*.whl
cd /workspace
export HISIM_CACHE_DIRECTORIES=/home/agent/hisim-cache
HISIM_DECLARATIONS_TWINS=heat_pump_controller_sh HISIM_DECLARATIONS_REQUIRED=heat_pump_controller_sh \
    python -m pytest -p no:cacheprovider -q tests/rust_twins/test_declarations.py -k test_the_rust_declaration_is_python_s
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_heat_pump_controller_sh.py
```

A failing declaration case prints the instance, its golden setup and both declarations; compare them key by key.

**What passes:** the declaration of every instance in every golden setup equal to Python's, the component's harness
still green on Rust with its traces, fmt and clippy clean, `cargo test -p hisim-heat-pump-controller-sh` green.

## When you are done

Report: where each part of the declaration comes from in the Python; anything the configuration alone could not
decide; the shared crate's types you found missing or awkward (do not change `rust/component/`); the last check results.

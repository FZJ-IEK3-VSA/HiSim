# Task: HiSim's wiring planner in Rust: the wires an energy-system file asks for, and the ports its feeds grow

You are writing a piece of HiSim, a household energy simulator, in Rust: the step that turns an energy-system file's
input items into field-level wires, growing the aggregators' ports on the way, and hands the result on as the *wired
system* the loop plan is computed from. Python is the reference and must not change; your crate computes from the same
input exactly the plan Python's planner computes, for every golden setup and every generated case.

`/workspace` is the repository, read-only except `/workspace/rust/`, and there you write only one crate,
`rust/energy_system/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and `Cargo.lock`). Write
nothing anywhere else. The internet is reachable (crates.io, documentation, source code you want to read).

The crate already computes the loop plan from a wired system (`wired_system.rs`, `simulator.rs`, ...). Keep that
working: the gate runs its cases too. Your plan's wired system must be the crate's own `WiredSystem`, so that a Rust
caller goes from a constructed system to the loop plan without JSON in between.

## What planning is

An energy-system file lists components, each with input items of three shapes
(`hisim/energy_system/model.py`): a **bare item** (`default_inputs`: only a source) expands through the target's
declared static default connections for the source's class, or through the default feeds the target declares from that
source; an **explicit wire** (`explicit_wire`) names both ports; an **aggregator feed** (`aggregator_feed`) hands a
participant's output to an aggregator, which matches it to one of its declared channels by tags and grows an input
for it, and an output for its dispatch signal when the feed has a dispatch block. `WiringPlanner.plan` walks the items
in file order, collects the feeds per aggregator, resolves every aggregator's feeds in sorted name order (each
aggregator's feeds sorted by weight, participant, output) and returns the wires: written and default-expanded first,
then the ones feed resolution derives.

The planner reads the constructed components by duck typing. Until the components' port declarations are Rust's,
Python hands what it reads over as JSON, the **constructed system** (`tests/rust_references/constructed_system.py`): the
step length and every component in file order with its names, class, kind, ports as constructed, static default
connections, the default feeds it declares per participant, its channels and published signals when it is an
aggregator, and its items as the file has them.

## What to read first

1. `/workspace/tests/rust_references/constructed_system.py`, **the contract and the reference**: the module docstring
   states the constructed system and the plan; `plan_from_constructed_system` runs Python's real planner over proxy
   components rebuilt from the JSON (`ComponentProxy`, whose `resolve_dynamic_connections` grows the ports), and
   `wired_system_from` composes the wired system. On every golden setup that stand-in equals the real planner and the
   simulator. Your output is compared with it.
2. The planner, port it function by function:
   - `/workspace/hisim/energy_system/wiring.py`: `WiringPlanner` (`plan`, `_feed_from`, `_wire_from`,
     `_wire_from_resolution`, `_planned`, `_expand_default_item`) and `PlannedWire`;
   - `/workspace/hisim/energy_system/feed_resolution.py`: `DynamicConnectionResolver` (`default_feeds_of`,
     `feed_from_declaration`, `expand_default_item`, `resolve_all`, `resolve_target`, `wires_for`, `_resolve_feed`,
     `output_name_of`);
   - `/workspace/hisim/energy_system/channel_matching.py`: `ChannelMatcher` (the most specific channel, the checks
     against it, `resolved_dispatch_tags`);
   - `/workspace/hisim/energy_system/channels.py`: `FeedRequest` (`effective_tags`), `TagDecoder`;
   - `/workspace/hisim/config/channels.py`: `DynamicConnectionChannel`, `DispatchRule`, `ResolvedDispatch`,
     `ResolvedDynamicConnection` (the port-name templates, `tags`, `order_key`, `sort_key`), `ResolvedDynamicWire`;
     and `NameSyntax.port_name_part` in `/workspace/hisim/config/names.py`;
   - `/workspace/hisim/energy_system/dispatch_signals.py` and `/workspace/hisim/energy_system/aggregator_ports.py`:
     the checks every aggregator's batch passes before ports are grown;
   - `/workspace/hisim/dynamic_component.py`: `resolve_dynamic_connections`, `add_resolved_dynamic_input`,
     `add_resolved_dispatch_output` (what the proxy does: one input per feed, one output per dispatch block).
3. `/workspace/tests/rust_references/wired_system.py` and the crate's `wired_system.rs`: the wired system your plan ends
   in.
4. `/workspace/tests/test_rust_wiring_plan.py`: the tests your crate must pass (below);
   `/workspace/tests/rust_twins/constructed_systems.json` holds five golden setups' constructed systems, which the
   generated cases rename, reorder, reweight and thin.
5. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here: one Rust module per Python module with the
   Python names, Python's operations and orders as written, `hisim_component::Refusal` for every error, no
   `unwrap`/`expect` outside tests, functions of at most 100 code lines and 6 arguments, doc comments on every item,
   the lints.

## What to build

`rust/energy_system/src/wiring.rs` is a placeholder that refuses every call. Replace it, keeping its public function and
signature (re-exported from `lib.rs`):

```rust
pub fn wiring_plan_json(constructed_system_json: &str) -> Result<String, Refusal>;
```

It returns the plan as JSON: `wires` (each `source_name`, `source_runtime_name`, `source_output`, `target_name`,
`target_runtime_name`, `target_input`, `origin`, in plan order), `written_wire_count`, `created_ports` (per aggregator
by its file name, the port names in the order created) and `wired_system` (the crate's `WiredSystem` JSON).
`/workspace/rust/energy_system/python/` (written, do not change it) wraps it as `hisim_rust_wiring.wiring_plan`.

Behind it, typed and usable from Rust, because the Rust executable will call this crate directly: a
`ConstructedSystem` (serde) parsed from the JSON and refusing a missing or mistyped field, the planner over it, and a
`WiringPlan` holding the wires and a `WiredSystem`. One module per Python module: `wiring.rs`, `feed_resolution.rs`,
`channel_matching.rs`, `channels.rs` (`hisim/energy_system/channels.py`), `config_channels.rs`
(`hisim/config/channels.py`), `dispatch_signals.rs`, `aggregator_ports.rs`, `dynamic_component.rs` (the port growth),
`constructed_system.rs` (the JSON, the proxies' reading and `wired_system_from`); unit tests of what the harness does
not show (a derived port name with a `-` in the participant's runtime name, the order of an aggregator's feeds, the
most specific channel winning).

## Getting the same plan

- **Tags**: in the constructed system a declared tag is written `ComponentType.<NAME>` or `InandOutputType.<NAME>`; an
  item's `component_type` is a `ComponentType` member's name and its `tags` (and its dispatch block's) are
  `InandOutputType` names, as `TagDecoder` reads them. A feed's effective tags are its component type first, then its
  flow tags. Where Python sorts tags or builds a signal key it uses the member's *name* (`BATTERY`), not the qualified
  form.
- **Names**: the derived port names come from `ResolvedDynamicConnection`'s templates over the participant's *file*
  name passed through `port_name_part` (`-` becomes `_`); a wire carries both the file names and the runtime names
  (`component_name`) of its ends; the wired system names components by runtime name.
- **Order**: items in file order, a bare item's connections in declaration order, the feeds of all aggregators
  resolved in sorted aggregator name, each aggregator's resolved feeds sorted by `(weight, participant, output)`, the
  forward wire of a feed before its dispatch wire. Python's sets do not order anything that reaches the plan: where it
  iterates one it sorts or takes a minimum.
- **Ports**: an aggregator grows one input per resolved feed (named `aggregator_input_name`) and one output per
  dispatch block (`dispatch_output_name`, `source_component_class` null), appended in the sorted order; the wired
  system lists every component's ports as constructed, then the grown ones.
- **Refusals**: a missing or mistyped field of the JSON is `Refusal::value_error` naming it. Where Python's planner
  records a refusal instead of a wire (an unknown output, no matching channel, a dispatch rule broken, a port name
  taken, a signal claimed twice, ...), it is enough in this task to refuse the whole plan with a `Refusal::value_error`
  naming the first one; equal refusals are the next task (bead 4fhq.50). A system Python's planner accepts must never
  be refused. Never panic.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd energy_system/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_wiring-*.whl

# The golden cases build setups and need a writable default cache: the suite clears HISIM_CACHE_*, and the checkout is
# read-only. Run the tests in a writable copy whose cache is the warm cache volume, as the gate does.
rm -rf /tmp/ws && cp -a /workspace/. /tmp/ws/ && ln -sfn /home/agent/hisim-cache /tmp/ws/hisim/inputs/cache
cd /tmp/ws

# generated systems, the refused file (seconds)
HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust HISIM_WIRING_PLAN_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m base tests/test_rust_wiring_plan.py

# every golden setup at 900 s and 60 s, built from its energy-system file (about a minute)
HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust HISIM_WIRING_PLAN_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m system_setups tests/test_rust_wiring_plan.py

# the loop plan the crate already computes
HISIM_WIRING_IMPLEMENTATIONS=rust HISIM_WIRING_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_wiring.py
```

The tests import your wheel, not the copy's sources, so copy `/workspace` again only if something outside `rust/`
changed. A failing case names the system, the plan field and the first wire or component that differs. To look at one
case, print `constructed_system.plan_from_constructed_system(system)` for a system of `generated_system(seed)` or of
`/workspace/tests/rust_twins/constructed_systems.json`.

**What passes:** every case of `tests/test_rust_wiring_plan.py` with `HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust` (the gate
generates ten times the visible number of systems) and of `tests/test_rust_wiring.py` with
`HISIM_WIRING_IMPLEMENTATIONS=rust`, none skipped, and clippy clean. The plan is names and orders: it is equal or it is
wrong.

## When you are done

Finish with a short report: the modules you added and which Python each mirrors; the last results of the checks above;
anything you could not make equal and why; anything the guidelines or `hisim-component` made hard, missed or got wrong; and
the clippy result.

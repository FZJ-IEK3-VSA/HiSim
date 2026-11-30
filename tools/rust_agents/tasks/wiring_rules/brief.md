# Task: HiSim's wiring rules in Rust: what a mis-wired energy-system file is refused for, and the warnings of a sound one

You are writing a piece of HiSim, a household energy simulator, in Rust: the setup rules that judge an energy-system
file's planned wires before anything is connected (a port that does not exist, two ends of one connection that
disagree on load type or unit, an input fed twice, a mandatory input left open, a feed no channel takes, ...) and the
warnings they log for a file that passes. Python is the reference and must not change; your crate computes from the
same input exactly the findings Python's rules compute, message for message, for every golden setup, every broken
file of the corpus and every generated case.

`/workspace` is the repository, read-only except `/workspace/rust/`, and there you write only one crate,
`rust/energy_system/` (its `src/` and, if you need them, dependencies in its `Cargo.toml`, and `Cargo.lock`). Write
nothing anywhere else. The internet is reachable (crates.io, documentation, source code you want to read).

The crate already plans the wires of a constructed system (`wiring.rs`, `feed_resolution.rs`, ...) and computes the
loop plan from a wired system (`wired_system.rs`, `simulator.rs`, ...). Keep both working: the gate runs their cases
too.

## What the rules judge

`hisim/energy_system/wiring.py` builds a `WiredSystem` of a file: the components in file order, the planned wires
(written and default-expanded first, then the ones feed resolution derives), how many were written, the ports each
aggregator grew, the feeds per aggregator, and the **refusals** the planner recorded instead of raising: a bare item
without declared defaults, an unknown tag, a feed no channel takes, a broken dispatch rule, a control signal claimed
twice, a derived port name taken, an aggregator's batch its resolution hook refused. The planner keeps planning past a
refusal: a refused item, feed or aggregator contributes no wire, everything else does.

The wiring rules (`hisim/setup_rules/wiring.py`, every `WiringRule` subclass, the selection's three in
`hisim/setup_rules/assemblies.py` among them) read that wired system. Some refuse what the planner recorded under
their code; the others judge the plan itself (`EF-21` outputs, `EF-22` inputs, `EF-26` an input fed twice, `EF-30`
port types, `EF-31` an open mandatory input, `EF-7T` two aggregators counting one flow, `EF-34` a component nothing
reads, which only logs). The registry (`hisim/setup_rules/registry.py`, `SetupRuleRegistry.findings`) runs them in
its execution order, skips a rule whose requirements found faults or were skipped, and sorts what they found.

## What to read first

1. `/workspace/tests/rust_references/constructed_system.py`, **the contract and the reference**: the module docstring
   states the constructed system (it gained `name`, `setup_kind`, the ports' `unit_value`, the inputs' `mandatory`
   and `allow_unconnected_mandatory`, the channels' `unit_value` and the aggregators' `carrier_check`) and the
   findings; `findings_from_constructed_system` runs the real planner and the real rules over proxy components
   rebuilt from the JSON (`ComponentProxy`, whose `check_carriers` is the gas and fuel meters' check), and
   `wiring_findings_of` and `findings_dict` give the findings' form. Your output is compared with it.
2. The rules and what they are built from, port them class by class and function by function:
   - `/workspace/hisim/setup_rules/wiring.py`: every rule, `WiringRule.refuse` and `recorded`, `DerivedPort`;
   - `/workspace/hisim/setup_rules/assemblies.py`: `SelectionRule` and the three selection rules (`EF-7S`, `EF-7U`,
     `EF-7V`), which find nothing in a file without imports but take part in the order and the skips;
   - `/workspace/hisim/setup_rules/rule.py`: `SetupRule` (`CODE`, `NAME`, `ENFORCED`, `REQUIRES`, `fault`,
     `pointer`), `Fault` and `to_dict`, `Skip`, `SetupKind`, `SetupRuleViolation.describe`;
   - `/workspace/hisim/setup_rules/registry.py`: `execution_order` (a heap over the codes), `findings` (the skips,
     the sort of the faults by code, component and port), `StageFindings.to_dict`;
   - `/workspace/hisim/energy_system/errors.py`: `EnergySystemErrorId` (the codes), `CatalogueRefusal`,
     `WiringRefusal`, `EnergySystemCatalogueError.build_message` and `suggest`, which calls Python's
     `difflib.get_close_matches`;
   - the planner's refusals, which you now record instead of returning the first:
     `/workspace/hisim/energy_system/wiring.py` (`WiringPlanner`, `PlannedWire.describe`),
     `/workspace/hisim/energy_system/feed_resolution.py` (every `WiringRefusal` it builds, `output_name_of` returning
     `None`), `/workspace/hisim/energy_system/channel_matching.py`, `/workspace/hisim/energy_system/channels.py`
     (`TagDecoder`, `FeedRequest.describe` and `location`), `/workspace/hisim/energy_system/dispatch_signals.py`,
     `/workspace/hisim/energy_system/aggregator_ports.py`;
   - the meters' resolution hooks: `/workspace/hisim/components/gas_meter.py` and
     `/workspace/hisim/components/fuel_meter.py` (`_check_feeds_carry_the_configured_gas`, `..._fuel`), which the
     constructed system describes as `carrier_check`.
3. `/workspace/tests/test_rust_wiring_rules.py`: the tests your crate must pass (below). `CORPUS` lists the broken
   golden files and the rules each is written for; `generated_system(seed)` changes the committed constructed
   systems (`/workspace/tests/rust_twins/constructed_systems.json`) in their items and ports.
4. `/workspace/system_docs/rust_coding_style.md`: how Rust is written here: one Rust module per Python module with the
   Python names, Python's operations and orders as written, `hisim_component::Refusal` for every error, no
   `unwrap`/`expect` outside tests, functions of at most 100 code lines and 6 arguments, doc comments on every item,
   the lints.

## What to build

`rust/energy_system/src/setup_rules_wiring.rs` is a placeholder that refuses every call. Replace it, keeping its public
function and signature (re-exported from `lib.rs`):

```rust
pub fn wiring_findings_json(constructed_system_json: &str) -> Result<String, Refusal>;
```

It returns the findings as JSON, as `findings_dict` writes them: `stage` (`"build"`), `subject` (`"BuiltDocument"`),
`kind` (the setup kind's value), `faults` and `logged` (each `code`, `name`, `stage`, `message`, `component`, `port`,
`key_path`), `skipped` (each `code` and `because_of`), and `violation`: the message of the error the faults raise
(`SetupRuleViolation.describe`), or null when there is no fault.
`/workspace/rust/energy_system/python/` (written, do not change it) wraps it as `hisim_rust_wiring.wiring_findings`.

Behind it, typed and usable from Rust, because the Rust executable will call this crate directly: the planner records
its refusals (`WiringRefusal`: error id, location, problem, alternatives, alternatives label, offending value, remedy)
and keeps planning as Python does; a `WiredSystem` of the energy system as the rules read it (the components, wires,
written-wire count, created ports, feeds per aggregator, refusals); the rules; the registry; and `Findings`. Keep
`wiring_plan_json`'s contract: a plan with refusals is refused, now with the message of its first refusal.

One module per Python module: `setup_rules_wiring.rs` (`hisim/setup_rules/wiring.py`), `setup_rules_assemblies.rs`
(the selection rules only), `setup_rules_rule.rs`, `setup_rules_registry.rs`, `energy_system_errors.rs` (the codes,
the refusals and the message), `difflib.rs` (`SequenceMatcher` and `get_close_matches`, as far as `suggest` uses
them), and the planner modules you change. Unit tests of what the harness shows least: a "Did you mean" hint with
ties among the candidates, a rule skipped because a rule it requires found faults, the order of two faults of one
code, component and port.

## Getting the same findings

- **Messages**: every message is built as Python builds it, character for character: `build_message` sorts and
  dedups the alternatives, puts `Did you mean: ...?` before `Valid <label>: ...` and the remedy last; a fault's message
  ends with `; see: hisim setup-rules show <code>`; a constructed system has no source map, so nothing is appended for
  one. A load type is written by its name (`ELECTRICITY`), a unit by its symbol (`unit_value`, `°C`), a component by
  its file name, its class as `class_name` or `full_class_name` where Python calls `get_classname()` or
  `get_full_classname()`.
- **Did you mean**: `difflib.get_close_matches(word, candidates, n=3, cutoff=0.6)` compares every candidate `x` with
  `SequenceMatcher` as `a = x`, `b = word`, keeps those whose `ratio()` is at least the cutoff (its `real_quick_ratio`
  and `quick_ratio` are upper bounds and drop nothing `ratio` keeps), and returns the best `n` by `heapq.nlargest`
  over `(score, x)`: a tie in score goes to the candidate that sorts **last**. Port `SequenceMatcher` with its junk
  heuristic (`autojunk`, which only acts on a `b` of 200 characters or more), `find_longest_match` and
  `get_matching_blocks` as written; the ratio is `2.0 * matches / (len(a) + len(b))` in floating point, over
  characters (code points), not bytes.
- **Order**: the registry runs the rules in `execution_order` (codes in string order, a rule after the rules it
  requires); a rule whose `REQUIRES` names a rule that found faults or was skipped is skipped, counts as failed and is
  listed; the faults and the logged faults are each sorted, stably, by `(code, component or "", port or "")`, the
  skips by code. Within a rule, its faults come in the order the rule finds them: the recorded refusals first, in the
  order the planner recorded them, then the rule's own, in its loops' order. Python's dicts keep insertion order
  (`feeds_by_target` in the order the planner first saw each aggregator); its sets order nothing that reaches a
  message, they are sorted first.
- **The rule table**: every `WiringRule` subclass with its `CODE`, `NAME`, `ENFORCED` and `REQUIRES` as Python declares
  them (`PLAN_RULES`, `SELECTION_RULES`): 22 rules, `EF-21` to `EF-7V`. A rule that cannot find anything in a
  constructed system (no carrier needs, no selection, every component constructed) still runs and finds nothing.
- **The carrier check**: an aggregator with a `carrier_check` refuses, before it grows a port, the first feed whose
  source port's load type neither agrees with the configured one (`PortTypeCompatibility.load_types_agree`, `ANY`
  agrees with everything) nor is among `also_accepted`; the planner records it as `EF-30` at
  `components.<aggregator>.inputs` with the hook's message, as `resolve_target` does.
- **Refusals**: a missing or mistyped field of the JSON is `Refusal::value_error` naming it. A file the rules refuse
  is not an error of the function: it returns the findings. Never panic.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd energy_system/python && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_wiring-*.whl

# The golden and corpus cases build files and need a writable default cache: the suite clears HISIM_CACHE_*, and the
# checkout is read-only. Run the tests in a writable copy whose cache is the warm cache volume, as the gate does.
rm -rf /tmp/ws && cp -a /workspace/. /tmp/ws/ && ln -sfn /home/agent/hisim-cache /tmp/ws/hisim/inputs/cache
cd /tmp/ws

# generated systems, the refused fields (seconds)
HISIM_WIRING_RULES_IMPLEMENTATIONS=rust HISIM_WIRING_RULES_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m base tests/test_rust_wiring_rules.py

# every golden setup and every broken file of the corpus, built (under a minute)
HISIM_WIRING_RULES_IMPLEMENTATIONS=rust HISIM_WIRING_RULES_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 -m system_setups tests/test_rust_wiring_rules.py

# the plan and the loop plan the crate already computes
HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust HISIM_WIRING_PLAN_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_wiring_plan.py
HISIM_WIRING_IMPLEMENTATIONS=rust HISIM_WIRING_REQUIRED=1 python -m pytest -p no:cacheprovider -q -n 8 tests/test_rust_wiring.py
```

The tests import your wheel, not the copy's sources, so copy `/workspace` again only if something outside `rust/`
changed. A failing case names the system and the first fault, skip or field that differs, with both values. To look at
one case, print `constructed_system.findings_from_constructed_system(system)` for a system of `generated_system(seed)`;
to see a broken file, `broken_file(mutation, setup, seed, directory)` writes it.

**What passes:** every case of `tests/test_rust_wiring_rules.py` with `HISIM_WIRING_RULES_IMPLEMENTATIONS=rust` (the
gate generates ten times the visible number of systems), of `tests/test_rust_wiring_plan.py` with
`HISIM_WIRING_PLAN_IMPLEMENTATIONS=rust` and of `tests/test_rust_wiring.py` with `HISIM_WIRING_IMPLEMENTATIONS=rust`,
none skipped, and clippy clean. The findings are messages and orders: they are equal or they are wrong.

## When you are done

Finish with a short report: the modules you added or changed and which Python each mirrors; the last results of the
checks above; anything you could not make equal and why; anything the guidelines or `hisim-component` made hard, missed or
got wrong; and the clippy result.

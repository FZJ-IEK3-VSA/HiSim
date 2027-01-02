# Component record template: what one existing component does, its acceptance criteria and its open findings

How the behaviour of one existing component class is written down and kept current: what it promises at its ports,
the acceptance criteria its tests prove, and what a review of the code found and nobody has fixed yet. A component
record is not a spec: a spec (`spec_template.md`) is a design agreed before the work, a record describes the code
that exists (`system_docs/documentation_map.md`, "Next to the code").

Copy the skeleton below to `RECORD_<ClassName>.md` in the directory of the class's module (for
`hisim/components/more_advanced_heat_pump/heat_pump.py` that is
`hisim/components/more_advanced_heat_pump/RECORD_MoreAdvancedHeatPumpHPLib.md`; for a module directly in
`hisim/components/` it is `hisim/components/RECORD_<ClassName>.md`) and replace every `<...>`. One record covers one
component class; a controller in the same module gets a record of its own. Records are not packaged
(`setup.py` `package_data`).

The record serves three readers: the reviewer, who decides which behaviour is intended; the test author, who proves
the criteria; and whoever reimplements the component (a Rust twin in the repository hisim-rust, a faster model), who
needs the behaviour without reading the code twice. The Python code stays the master: a reimplementation reads the
record, the record never names a path in another repository.

## Rules

- **A standing record, kept current.** Three parts are held to the code by CI and one is not:
  - the tables of sections 2 to 4 are generated from the class (`hisim component-record write <dotted class path>`)
    and CI fails when a committed table differs from what the command writes. The command constructs the component from
    every preset and with each discrete setting changed one at a time (yes/no, enumeration, whole number 1 to 9,
    district placement), before wiring or `i_prepare_simulation` (any mandatory flag set only during wiring or
    preparation belongs in the prose below), and the interface block lists the values the class refuses that way. If a
    port needs several settings at once, name them on a line of its own in section 2, outside the block, and run the
    command again:
    ``Also built with: `{group_id: 2, fluid_primary_side: brine, specific_heat_capacity_of_primary_fluid: 3800.0,
    electrical_input_power_brine_pump_in_watt: 100.0}` `` (all on one line; on a class with presets each mapping layers
    on the first preset). The same line (or `--also-built-with` when creating a new record; refused on an existing
    record so hand-written text stays untouched) gives a class without presets the required field values it needs to be
    built;
  - every acceptance criterion of section 6 is tied to its tests by a slug, checked in both directions (below);
  - the status line is checked against the criteria;
  - section 5, the behaviour in prose, is not checked. It is the readable account. Where it and the code or its
    docstrings differ, the code and the docstrings are right and the record has a defect.
- **Behaviour, not implementation.** A section states what the component does at its ports and with its
  configuration, as rules and formulas with units. How the code arrives there is the business of the code. Code is
  cited as `path` and `Class.method`; line numbers only against the commit of the review that cites them.
- **Every acceptance criterion is a property a test can check through the component's public surface**: its
  configuration, its ports (`stsv` values), its lifecycle methods and its static functions. Never through a
  private attribute. A criterion states a rule: "the supply temperature never falls below 19 °C in cooling". A
  number belongs in a criterion only with its source (a datasheet point, a value of a standard): "at 35 °C outdoors
  and 27 °C indoors the EER is 3.5 (datasheet X)"; never a number copied from a run. What a test must prove:
  `system_docs/testing.md` §4.
- **Every criterion has a slug, and the slug is on its tests.** A slug is the record's component key, a slash and
  two to four lowercase words joined by hyphens: `battery/never-below-empty`, `heat-pump/rod-only-on-shortfall`. The
  key is stated in the record's header and is unique among all records. A test that proves a criterion carries
  `@pytest.mark.criterion("battery/never-below-empty")`; a test may carry several. `scripts/check_criteria.py` (CI)
  fails when a slug on a test is in no record, when a criterion with status `covered` has no test, and when a
  criterion with another status has one. The test's name and docstring still state the rule in words
  (`system_docs/coding_style.md` §6); the slug is an address, not an explanation.
- **A criterion without a test says why**, in its status:
  - `covered`: at least one test carries the slug;
  - `missing (hisim-<bead>)`: nobody disputes the rule and its test is not written; the bead is open. When the bead
    closes, the status changes;
  - `disputed (F<n>, hisim-<bead>)`: a finding questions whether the behaviour is intended. It gets NO test until the
    owner decides; a test that pins disputed behaviour makes a suspected bug intended by the back door.
- **The writer finds, the owner decides.** Behaviour that looks wrong, a silent clamp, an unchecked limit, a dead
  branch: each is a finding (section 7) with a proposal, never quietly made intended by writing a criterion that
  fits it. A finding the owner must decide is an `owner-decision` bead.
- **Only open findings stay in the record.** The pull request that fixes a finding removes its row, and adds or
  changes the criterion the fix created; the bead and the pull request keep the history.
- **The pull request that writes or reviews a record changes no code except tests**: it may add the tests of
  undisputed criteria, each with its slug; a large gap becomes a bead and a `missing` status instead. A bug fix or
  a refactoring that a finding asks for is a pull request of its own, with its own bead.
- **A pull request that changes the component's behaviour changes the record in the same pull request**: the
  criterion, its test, section 5 and, through the command, the tables.
- **Every todo is a bead** (AGENTS.md); the record's bead table names them.

## Status

| Status | Means | Checked |
|---|---|---|
| `draft` | Written; the owner has not read it. | – |
| `reviewed (owner, YYYY-MM-DD)` | The owner has decided every disputed criterion or it is an `owner-decision` bead. | every `disputed` status names a bead |
| `aligned` | No criterion is `missing` or `disputed`: every rule has a test that carries its slug. | `scripts/check_criteria.py` refuses the word otherwise |

## The review checklist (section 8)

Each item is answered *yes*, *no* (with a finding) or *n/a*, from the guides that state the rule. The section
states the date and the commit of the review, so a reader sees how old the answers are.

| # | Question | Rule |
|---|---|---|
| R1 | Does the component have exactly one kind and keep to its role? | `component_design_principles.md` A, B3 |
| R2 | Is it a black box: no other component's model, config or state read, no SimRepository bypass of the wiring? | B1, B2, B9 |
| R3 | Does every output carry a port quantity with one stated sign convention? | B2, B10; `modelling_guide.md` §2 |
| R4 | Does every energy-moving output declare its energy port, and does the component close its balance? | `modelling_guide.md` §1 |
| R5 | Is `i_simulate` a function of the inputs and the saved state, the state advancing only in `i_save_state`? | B5; `modelling_guide.md` §6 |
| R6 | Does it behave the same at every step length, 60 s being the reference? | B6; `modelling_guide.md` §3 |
| R7 | Does it clamp or fail at every limit, stated, never silently? | `modelling_guide.md` §4 |
| R8 | Does every parameter have a source, and are invalid configurations refused when the config is built? | `modelling_guide.md` §5 |
| R9 | Is the business logic in pure functions, each with tests of its own? | `coding_style.md` §1 |
| R10 | Clean code: short functions, one level of abstraction, no flag arguments, no dead code, no unread field (YAGNI)? | `coding_style.md` §1, §2 |
| R11 | DRY: no formula, constant or check that lives elsewhere too? | `coding_style.md` §1, §4 |
| R12 | Names and docstrings: units in names, a purpose sentence on every function? | `coding_style.md` §5, §6 |
| R13 | Do its KPIs come from its own outputs and configuration only? | B11 |
| R14 | Reimplementation-readiness: no hidden input (file read, cache, random number, wall clock, global) outside `i_prepare_simulation`, no behaviour that depends on evaluation order? | B5, B9 |
| R15 | Is every default connection declared so that the Python setup and the energy-system file wire the same inputs to the same outputs? | CLAUDE.md, "Connecting components"; `energy_systems/README.md` |
| R16 | Does every water or brine circuit it is a member of declare its fluid loop, with one supplier and one pump owner per loop? | `hisim/contracts/energy_ports.py` `FluidLoop`; `modelling_guide.md` §1 |
| R17 | Are its subcomponents built once from its own configuration, marked, shared with no other component, and tested alone? | `component_design_principles.md` C |
| R18 | Does it declare its cost relevance, and return its cost facts itself if it is priced? | `hisim/component.py` `cost_relevance`, `get_cost_facts` |
| R19 | Are its public names (class path, config fields, presets, port names, KPI names) stable, and was every past change of a result or a name made by the rules? | `results_and_interfaces.md` §2, §4, §5 |

---

## Skeleton

```markdown
# Component record: <ClassName>

Status: <draft | reviewed (owner, YYYY-MM-DD) | aligned>. Component key: `<key>` (the prefix of its criteria slugs).
Class: `hisim.components.<module>.<ClassName>`. Kind: <data source | L2 controller | L1 controller | physics | meter>.
Tests: `tests/test_<module>.py`<, others>. Epic: <hisim-...>.

## 1. Purpose

<Two or three sentences: which device or decision this is, what it reads and what it publishes, where a system
uses it. Then, in a few lines, the order of one step: what is read, decided, computed and published.>

## 2. Interface

<!-- generated: interface (hisim component-record write) -->

### Inputs

| Input | Load type, unit | Mandatory | Default source | Energy port or fluid loop | Only with |
|---|---|---|---|---|---|
| `<FieldName>` | <LoadTypes.X, Units.Y> | <yes / no> | <Component.Output, or none> | <...> | <the setting it depends on> |

### Outputs

| Output | Load type, unit | Energy port or fluid loop | Only with |
|---|---|---|---|
| `<FieldName>` | <...> | <role, carrier and direction, or the loop and its quantity, or none> | <...> |

<Its fluid loops, its metered exchange and its dynamic channels, if it has any.>

<!-- end generated -->

Meaning and sign of each port, where the generated description does not say it: <one line per port: what it is,
what positive means, what an unconnected input is taken as.>

## 3. Configuration

<!-- generated: configuration (hisim component-record write) -->

| Field | Type, unit | Default | Sized by |
|---|---|---|---|
| `<field>` | <...> | <...> | <no / rule> |

- Preset `<preset_name>`: <what it sets>.
- Constructor `<name>(<arguments>)`

<!-- end generated -->

Source of each value and what is refused when the configuration is built: <one line per field: datasheet,
standard or assumption with its reason; the refusal and its condition.>

## 4. State

<!-- generated: state (hisim component-record write) -->

<"Stateless.", or the fields of the component's state record with their types and units, or that no record is declared.>

<!-- end generated -->

<For each state variable: its initial value and where it comes from, what `i_save_state` and `i_restore_state`
keep, and what a repeated or a forced pass may change.>

## 5. Behaviour

Not checked against the code; where this section and the code or its docstrings differ, they are right.

<The rules of one step, numbered, as statements and formulas with units, in the order they apply: what is
computed from what, every branch, every limit and whether it clamps or fails, what changes with the step length,
what happens at a NaN or an infinite input. Static functions are named with the rule they implement. Each rule
names the criterion that proves it, by its slug.>

## 6. Acceptance criteria

| Slug | Criterion | Status |
|---|---|---|
| `<key>/<two-to-four-words>` | <a property, stated as a rule> | covered / missing (hisim-<bead>) / disputed (F<n>, hisim-<bead>) |

The tests of a criterion are found by its slug: `grep -rn '"<key>/<slug>"' tests`, or
`python scripts/check_criteria.py --list <key>`.

Every record considers criteria of these kinds, and states why one does not apply: every output's law in its
normal range; every branch and limit; every refused configuration; inputs at 0, at the limits, NaN, infinite and
unconnected; another step length than 60 s; a repeated and a forced pass, and a restored state, giving the same
result; the energy balance at the ports; every preset builds and runs a step.

## 7. Open findings

| F | Where | What | Kind | Proposal | Bead |
|---|---|---|---|---|---|
| F1 | `<path>`, `<Class.method>` | <what was found> | bug / question / testability / code quality / docs | <intended, fix, or option with a recommendation> | <hisim-...> |

## 8. Review

Reviewed on <YYYY-MM-DD> against <commit sha>.

| # | Answer | Finding |
|---|---|---|
| R1 | <yes / no / n/a> | <F<n> or a short reason> |
| ... | | |
| R19 | | |

## 9. Notes for a reimplementation

<What a reimplementation needs beyond sections 2 to 6: external libraries and their versions, operations whose
floating-point order matters, data files read and when, caches, anything section 5 cannot state exactly.>

## 10. Beads

| Bead | Covers | PR |
|---|---|---|
| <hisim-...> | <F<n>, or the slug of a missing criterion> | <#PR or open> |
```

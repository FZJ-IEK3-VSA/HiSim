# AGENTS.md

## What HiSim is

ETHOS.HiSim (Household Infrastructure and Building Simulator) is a Python package for time-step simulation of household energy systems — it models electricity consumption, heating demand, PV generation, heat pumps, batteries, EVs, hydrogen systems, and more. A simulation is a set of components wired together, iterated over every time step until each step's outputs converge, followed by post-processing (KPIs, plots, CSV/JSON files, network charts). The top-level layout is: `hisim/` (the package — simulator core, the `Component` model, `components/`, `postprocessing/`, input data under `hisim/inputs/`); `energy_systems/` (the houses and test rigs, one `*.energy_system.yaml` each); `simulation_parameters/` (period, time step and results of a run, `*.simulation.yaml`; JSON files of the same kind in `energy_systems/parameters/`); `examples/economics/` (two worked cost calculations in Python); `tests/` (pytest suite, organized by marker); and `hisim/hisim_main.py` (the CLI entrypoint).

Where each document belongs -- the root, the binding guidelines in `system_docs/`, the specs and plans in `roadmap/` -- is `system_docs/documentation_map.md`.

## Guidelines for coding
- All result files should always end up in the results directory directly underneath the repository directory. If that directory doesn't exist it needs to be created.
- No test should leave any calculation artefact in any other directory
- Exception — cache directories (hisim-renovisor-translator-epc.22): the directories listed in `SimulationParameters.cache_directories` (or, when the parameters list none, the `HISIM_CACHE_DIRECTORIES` environment variable, the one variable naming cache directories; `HISIM_CACHE_DIR` and `HISIM_CACHE_SHARED_DIR` are refused) are shared state, not output, and are exempt from both rules above. A cache entry is content-keyed and deterministic; keeping it across calculations is wanted. The default is the git-ignored `.hisim-cache` at the root of the checkout; an installed HiSim has none and refuses a run that names no cache directory. No other place in the working tree may hold a cache, and nothing under `hisim/inputs` may.
- When components expose string constants for field names, connection names, output names, or class-derived identifiers, reference those constants instead of duplicating the literal strings. This keeps connections safe when the constants are renamed or adjusted. Exception: a default connection names its partner's class and output by string, so that no component imports another one for its wiring; `tests/test_default_connection_names.py` checks every such name.
- Every name that holds a physical quantity carries its unit: Python variables, attributes, function parameters,
  config fields, constants, component input and output names, KPI helpers and test helpers alike. Spell it as the
  suffix the code already uses most, `_in_<unit>`: `thermal_power_in_watt`, `temperature_in_celsius`,
  `energy_in_kwh`, `mass_flow_in_kg_per_second`, `heat_flow_in_watt_per_kelvin`. New names spell energy
  `_in_kwh`; existing `_in_kilowatt_hour` names are not renamed for that alone. A name such as
  `heat_flow_per_kelvin` is not enough: it names the quantity, not its unit. A module that already uses short
  suffixes (`_w`, `_c`) consistently keeps them, for example `hisim/hydronics.py`, whose module docstring lists
  its suffixes; short suffixes are not introduced elsewhere. A dimensionless quantity says so in its name
  (`part_load_ratio`, `share_of_roof`).
  Exception: a KPI's name (`KpiEntry.name`, e.g. "Grid injection of electricity", unit kWh) is a display label
  shown next to its mandatory `unit` field, and does not repeat the unit. KPI names are addresses for RenoVisor
  and the golden references, so they are not renamed for this rule; renaming them would break the
  goldens and the RenoVisor side (owner decision, Noah, 2026-10-16). A KPI that is renamed for another reason
  states that reason in its own bead, as hisim-agent-rules-h2ib.7 does for "Unmet DHW heat demand".
- Every component follows `system_docs/component_design_principles.md`: it is one of the component kinds (data
  source, physics, L1 controller, L2 controller, meter), inherits that kind's base class from `hisim/component.py`
  (`DataSourceComponent`, `PhysicsComponent`, `L1ControllerComponent`, `L2ControllerComponent`, `MeterComponent`)
  and keeps to that kind's role, and other components see it only as a black box through its port quantities.
  Check a new component and every review against it.
- Every component models physics as `system_docs/modelling_guide.md` says: sender and receiver book the same energy at a port and every energy-moving component closes its balance, signs are stated, 60 s is the reference for every coarse-step model, physics clamps only at a real device limit and fails otherwise, every default parameter cites its source.
- Code is designed and written as `system_docs/coding_style.md` says: business logic in pure, unit-tested functions;
  Clean Code, SOLID, YAGNI and DRY; the code rules (small units, typed data, explicit state, fail fast, ratchets
  in CI) and design patterns; controllers as testable state machines; class-scoped constants; a purpose sentence
  in every docstring; no `print` outside `hisim/log.py` (enforced by `.semgrep/no_print.yml`); commit messages and
  PR descriptions in its form.
- A change that moves simulation results, or renames an output, KPI, config field or the energy-system format, is made as `system_docs/results_and_interfaces.md` says: KPI deltas in the PR description, goldens blessed only through `golden-update.yml`, refactoring commits free of result changes, a heads-up to the RenoVisor side for a renamed public name.
- Imports between the parts of `hisim/` follow `system_docs/module_graph.md`: a module imports only the groups its group may import (`system_docs/module_graph.yaml`), nothing by string outside a registry; `tests/test_module_graph.py` fails on a new violation and on a stale entry of its baseline.
- A check of a simulated system is a `SetupRule` subclass in `hisim/setup_rules/`, or in `hisim/energy_system/rules/` for a check of an energy-system file, with a record in the inventory and tests in `tests/rules/`; a kind of setup is exempt only through the rule's own `WAIVED_FOR`, with a reason. Rule 14 in `system_docs/coding_style.md` §2 says how, and which checks stay outside these packages.
- Tests are written as `system_docs/testing.md` says: one job marker per test, the runtime budget of `base`, a regression test that fails without its fix, explicit configuration over monkeypatching.

## Pull requests and merging

- The whole path of a pull request, from the first review to the merge, is in `system_docs/pull_request_reviews.md`. Its rules are code, in the program Seneschal (repository `seneschal` in the group `urbanmodels` on jugit); a new rule goes into the program, not only into a text. `seneschal next` shows what can be merged now.
- Push a branch as soon as its work is built and verified, and open its pull request at once. Nothing stays on one machine — a crash loses nothing, and the review bots start while the next branch is being written.
- All open pull requests form one linear stack, whether or not they depend on each other. A new PR targets the head branch of the current stack top, not `main`. `main` is the target when the stack is empty, or for a small change that is needed at once and touches nothing the stack changes, such as a repair of the CI.
- The stack order is the merge order. Nobody reorders it.
- Every reviewed PR of the stack gets its CI before its turn, from the bottom up. Seneschal does it: it merges the PR below in, starts the CI while few jobs wait for the runners, and names what needs a person. Do not start, cancel or repeat a run by hand, and do not merge PRs of the stack into each other by hand; when the program does the wrong thing, correct the program.
- Never add an entry to `HISTORY.rst` in a pull request. The history is assembled at release; `CONTRIBUTING.rst` says the same.
- PRs are squash-merged, so title and description become the commit on `main`. Only the owner merges; the one exception are the `bless/golden-*` PRs into a feature branch, which an agent accepts with `seneschal references accept` after comparing old and new values.
- After a merge, Seneschal prepares the next PR: it points it at `main` and merges `main` in, so that the squashed parent causes no false conflict. A CI result for the same content stays valid. Do not rebase a pushed branch and do not amend a pushed commit; `main` and the PR below are merged in.
- GitHub deletes the branch of a merged PR. Do not delete a branch another open PR still targets: GitHub closes that PR.
- The review panel posts its findings on jugit, not on GitHub; `seneschal findings` shows them, and `seneschal settle` ends the round.
- Review fixes land as new commits on the PR branch.
- Test only what changed: the targeted pytest files, and `python -m scripts.check_branch --pr <number>` before a push. Never the full suite in a fix loop.

## Specs and decisions

- Work that spans several pull requests, changes a model, or changes a public interface in a way one pull request cannot finish starts with a spec in `roadmap/`, written from `roadmap/templates/spec_template.md` and agreed with the owner before the first pull request.
- A spec holds the design, the numbered and dated owner decisions D1..Dn and a bead table; every todo is a bead, never a list in the spec.
- A spec or record cites only committed files: a measurement puts its setup and results in the spec, and its reproduction material (scripts, patches, inputs, small result tables, never raw output) in the spec's git tag `measurements/<spec-stem>` (the file name without `_spec.md`, in kebab case), never in main: an orphan commit of one folder `<YYYY-MM-DD>-<name>/` per measurement and a README naming the base commits, how to run each again and the obsolescence beads. The spec cites tag `measurements/<spec-stem>`, `<record>/<path>` (`git fetch origin tag measurements/<spec-stem>`, then `git show measurements/<spec-stem>:<record>/<path>`); the pull request that closes the last obsolescence bead deletes the tag and replaces the citation with "evidence tag `measurements/<spec-stem>` deleted on <date>; the numbers above are the record".
- A decision is amended under its own number with a dated `*Amendment (owner, YYYY-MM-DD):*` line, never rewritten, in the pull request that acts on it, together with the spec's status line and bead table.
- What an existing component does is written in its component record, `RECORD_<ClassName>.md` beside its module, from `roadmap/templates/component_record_template.md`: generated interface tables, acceptance criteria tied to their tests by slugs (`@pytest.mark.criterion("<key>/<slug>")`), open findings. A record is not a spec; a pull request that changes the component's behaviour changes its record.

## Test commands

- **Base set (use this by default):**
  ```bash
  pytest -m base -n 32 -q
  ```
  Fast, no network, no external credentials. This is the set to run when validating a change.

- **Full suite (humans only — slow, networked, can take a very long time):**
  ```bash
  pytest
  ```
  Do not run the full suite as an agent unless explicitly asked; it pulls in the slow and networked markers below.

## Test markers

Markers are defined in `pytest.ini`. `system_docs/testing.md` says which marker a test carries, the runtime budget of `base`
and what a test must prove.

- `base` — unit-scale tests that must pass in any case: no full simulation of a system setup, a few seconds at most. **Run these.**
- `extendedbase`, `extendedbase2` — the full-simulation tests; CI splits each over several jobs (`tests/ci_split.py`), `extendedbase2` serially for memory. Slow. Avoid.
- `buildingtest` — systematic sweep of the building component. Slow. Avoid.
- `system_setups` — runs the demonstration houses end to end. Slow. Avoid.
- `mpc` — model-predictive-control system tests. Slow. Avoid.
- `local_lpg` — the one test that computes a household with the local LoadProfileGenerator (two minutes, 5 GB of disk). Never give
  the marker to a second test: the others take their households from the inputs cache or the pylpg service (`system_docs/testing.md`, "LoadProfileGenerator households").
- `renovisor_probes` — the RenoVisor tests that read the capability document or the translation map
  (session fixtures in `tests/renovisor/conftest.py`). The first test builds the whole probe set, about
  100 s; run it when you change the translator, the catalogue or the capability document. Run without
  xdist (`-p no:xdist` or `-n 0`), or every worker builds the document again.
- `verification` — the building-model verification suite against ANSI/ASHRAE 140 (`tests/verification/`).
  Skips unless `HISIM_VERIFICATION_DATA` names the private reference-data folder; with it, full-year
  runs. Avoid.

Deselect the slow/networked ones explicitly when running a broader-than-base subset, e.g.:
```bash
pytest -m "not extendedbase and not extendedbase2 and not buildingtest and not system_setups and not mpc and not local_lpg and not golden_year" -n 32 -q
```

## Do NOT touch

- **Large reference result files** — any committed reference CSVs used for regression comparison. Don't regenerate, reformat, or "clean up" these; tests compare against them.
- **Bulk input data** under `hisim/inputs/` (weather `NSRDB_15min`/`dwd_*`, `photovoltaic/data_processed`, housing tabula CSVs, load profiles). These are reference datasets, not editable source.
- **The LPG connector config** (`hisim/components/lpg_household.py` and its config) — it drives the LoadProfileGenerator, and its fields key the cached profiles.
- **`obsolete/`** — frozen text. Never edit it and never import from it, not even to fix a call to a symbol that has been deleted.
- **Anything requiring external credentials** (set via a `.env` file or env vars). Don't hardcode, commit, or invent these, and don't write code/tests that depend on a live external service running.

## Run a single simulation quickly (for reproduction)

From the root of the repository, with an energy system and a simulation-parameters file:
```bash
python hisim/hisim_main.py energy_systems/simple_system_setup_one.energy_system.yaml \
    simulation_parameters/one_day_15min_export.simulation.yaml
```

Results land in a `results/` subdirectory next to the input file. That example is the cheapest smoke test.



## Beads schema: how every bead is sorted

Every bead carries exactly one **kind**, exactly one **area**, a **priority** with the fixed meaning
below, and a **parent epic**. Labels mark the queues a bead waits in. `scripts/beads_overview.py`
prints the one-page overview built from these fields. Keep a bead's fields true when its situation
changes, and never keep a todo list anywhere else.

### Kind (`--type`, exactly one)

| type | use it for |
|---|---|
| `bug` | a wrong result, a crash, or a refusal of valid input |
| `feature` | a new capability a user or a caller can see |
| `task` | planned engineering work that is neither of the above (wiring, data, a migration) |
| `chore` | cleanup, refactoring or tooling with no behaviour change |
| `docs` | documentation only |
| `question` | a decision someone must take; once taken, retype it to the work it became, or close it |
| `epic` | a theme that groups work; never worked on directly |

### Area (label, exactly one)

`renovisor`, `economics`, `components`, `energy-systems`, `postprocessing`, `ci`, `data`, `rust`,
`docs`. Pick the area where the change lands, not the one that reported it.

### Priority (`-p`, a fixed meaning, not a feeling)

| priority | means |
|---|---|
| P0 | production is broken: a live calculation fails or cannot run at all |
| P1 | live results are wrong, or the work is due this week |
| P2 | next: planned and wanted soon |
| P3 | backlog: worth doing, no date |
| P4 | idea or someday (Rust ideas and post-MVP work go here) |

Re-rate a bead when its situation changes, e.g. a P3 bug that reaches production becomes P0.

### Queues (labels, any number)

| label | the bead waits on |
|---|---|
| `owner-decision` | the owner (cmf): a choice only they can make. The bead says the options and a recommendation |
| `external` | someone outside this repository: the contract owner, the backend, the frontend. Name them and link the renovisorissues issue |
| `needs-triage` | nobody yet: new and not sorted. Sorting it means giving kind, area, priority and parent, then dropping the label |

A bead without a queue label waits on engineering.

### Parent epic

Every bead except an epic has a parent (`--parent <epic>`). Create a child under the epic of its
theme; open a new epic only for a theme that will hold several beads. `br epic` shows each epic's
progress.

### Optional

`difficulty:easy|medium|hard` estimates the effort. Link blocking work with dependencies
(`br dep add`), never with prose.

### Creating a bead

```bash
br create "<what is wrong or wanted, as a sentence>" -t bug -p 1 --parent hisim-component-physics-4g9 \
    -l components -d "<where, how to reproduce, why it matters, the owner's decision if any>"
br create "<the theme, as a sentence>" -t epic -p 2 --slug energy-sankeys -l postprocessing -d "<...>"
```

Ids are readable. A child keeps its epic's id plus `.N` (`hisim-energy-sankeys-9uoo.18`); `--parent`
numbers it. Every other bead, an epic above all, gets a slug of two to four lowercase words:
`--slug energy-sankeys` gives `hisim-energy-sankeys-<hash>`. An agent that cannot run `br` (a
worktree) writes the same shape by hand. The epics open on 2026-10-20 were renamed once and kept
their hash, so a search for the hash still finds them; `.beads/renamed_ids.yaml` lists them, and
`python scripts/rename_bead_ids.py` renames the old ids on a branch that still carries them.

### Getting the overview

```bash
python scripts/beads_overview.py   # one page: P0/P1, decisions, waiting, kind x area, epics, gaps
br ready                           # open and unblocked
br list -l owner-decision          # the owner's decision queue
br count --by-priority             # and --by-type, --by-label
br stale                           # beads nobody touched for a while
```

<!-- br-agent-instructions-v1 -->

---

## Beads Workflow Integration

This project uses [beads_rust](https://github.com/Dicklesworthstone/beads_rust) (`br`/`bd`) for issue tracking. Issues are stored in `.beads/` and tracked in git.

### Essential Commands

```bash
# View ready issues (open, unblocked, not deferred)
br ready              # or: bd ready

# List and search
br list --status=open # All open issues
br show <id>          # Full issue details with dependencies
br search "keyword"   # Full-text search

# Create and update
br create --title="..." --description="..." --type=task --priority=2
br update <id> --status=in_progress
br close <id> --reason="Completed"
br close <id1> <id2>  # Close multiple issues at once

# Sync with git
br sync --flush-only  # Export DB to JSONL
br sync --status      # Check sync status
```

### Workflow Pattern

1. **Start**: Run `br ready` to find actionable work
2. **Claim**: Use `br update <id> --status=in_progress`
3. **Work**: Implement the task
4. **Complete**: Use `br close <id>`
5. **Sync**: Always run `br sync --flush-only` at session end

### Key Concepts

- **Dependencies**: Issues can block other issues. `br ready` shows only open, unblocked work.
- **Priority**: P0=critical, P1=high, P2=medium, P3=low, P4=backlog (use numbers 0-4, not words)
- **Types**: task, bug, feature, epic, chore, docs, question
- **Blocking**: `br dep add <issue> <depends-on>` to add dependencies

### Session Protocol

**Before ending any session, run this checklist:**

```bash
git status              # Check what changed
git add <files>         # Stage code changes
br sync --flush-only    # Export beads changes to JSONL
git commit -m "..."     # Commit everything
git push                # Push to remote
```

### Best Practices

- Check `br ready` at session start to find available work
- Update status as you work (in_progress → closed)
- Create new issues with `br create` when you discover tasks
- Use descriptive titles and set appropriate priority/type
- Always sync before ending session

<!-- end-br-agent-instructions -->

### How HiSim uses beads (since 2026-09-20)

- **Beads is the only todo list of this repository.** Findings, open questions, deferred work and
  review follow-ups go into `br`, not into markdown lists. A markdown document may *describe* a
  problem; the tracked item is the `br` issue, and the document names its id (`hisim-…`).
- Findings between the RenoVisor packages (contract owner, HiSim, backend, frontend) are GitLab
  issues at https://jugit.fz-juelich.de/iek-3/groups/urbanmodels/renovisorissues. Each issue carries
  one `to:<owner>` label per addressee and one `from:<owner>`, the owners being `contract-owner`,
  `hisim`, `renovisorbackend`, `RenoSFHFrontend`, `openstack-deploy` (the deployment host),
  `packagegenerator-owner` (the package generator), `github_runners` (the self-hosted GitHub Actions runners
  of HiSim's CI) and `hisim-rust` (the Rust twin of HiSim), as the project's README lists them, plus exactly one kind out of `bug`, `request`,
  `question`, `decision`, `heads-up` (GitLab labels, not the `br` Types listed below). The
  convention itself is that project's README.md; `/home/renovisorissues/readme.md` on the agent
  host says how an agent reaches the project and its token. The shared `specs/todos.md` was retired
  there on 2026-09-23 (renovisorissues #23 maps its old ids). A HiSim ask of another package is an
  issue there, linked from the `br` issue that waits on it; an issue addressed `to:hisim` becomes a
  `br` issue linking it. Only the opener closes an issue: HiSim answers an issue addressed to it with
  a comment, and closes its own once every addressee has answered (README rule of 2026-09-23, #27).
- **Never implement a renovisorissues issue opened by the agent of another RenoVisor package
  (contract owner, backend, frontend) without explicit approval from a human** — the owner in the
  session, or a comment from a human's own GitLab account; a comment from the shared bot account
  never counts. Until then: read it, ask in comments, record the `br` issue. That `br` issue says
  in its description that it waits for human approval, so `br ready` does not read as permission
  to start. HiSim's own beads, whoever created them, follow the normal bead workflow.
- The Rust engine is a repository of its own, `hisim-rust`, with beads of its own; the epic
  `hisim-renovisor-rust-engine-4fhq` here is closed. A change its twins must follow (a cache entry's layout, a field of
  `result.json`, a rule of the cost engine) is a `heads-up` on renovisorissues labelled `to:hisim-rust`, never a note in
  a bead here: nobody there reads it. What the conversion finds wrong in the Python is a bead here, under
  `hisim-rust-related-cleanup-9ks`.
- Labels name the area: `renovisor`, `economics`, `energy-systems`, `components`, `postprocessing`,
  `ci`, `docs`, `rust`, `cleanup`, `data`, `spec-text`. Types: `bug`, `task`, `feature`, `docs`,
  `question` (a decision the owner has to take), `epic`. Priority as `br` defines it; an item that
  blocks the RenoVisor MVP is P1.
- `mvp` marks what the RenoVisor MVP needs end to end (frontend, backend, HiSim, Irish house);
  `post-mvp` what the owner deferred; `human` a review or data-sourcing task a person does —
  implementation agents never pick up a `human` issue. `br ready -l mvp` is the MVP work list.
- Every issue carries exactly one difficulty label, so work can be routed by model strength:
  `difficulty:easy` (mechanical, one file or a data/doc edit, unambiguous done-when, no design
  choice, no cross-repo coordination), `difficulty:medium` (a few files in one package, a small
  design choice inside an existing pattern, needs the targeted tests and gates, no owner decision),
  `difficulty:hard` (engine arithmetic, a new module or format, cross-agent contract changes,
  simulator core or sizing kernel, or an owner decision pending). `br ready -l difficulty:easy`
  lists the work a smaller model can take; `--estimate` holds a rough size in minutes.
- Every issue description starts with a **Source:** line (file and section, the GitLab issue, or a
  legacy shared-todos id, which renovisorissues #23 maps to its issue) and carries enough of the
  original text to be acted on without the source.
- `br` commands never run git: stage `.beads/issues.jsonl` with the code change that closes or
  creates issues, after `br sync --flush-only`.
- `.beads/issues.jsonl` stays sorted by bead id in plain string order (`hisim-component-physics-4g9.10` before
  `hisim-component-physics-4g9.9`), the order `br sync --flush-only` writes. A bead added or edited without `br` is
  inserted at its sorted position, never appended at the end, and an edited bead keeps its line in
  place. Two branches that each append a bead collide at the end of the file, and every pull request above
  them gets the conflict; at sorted positions two random hash ids rarely land next to each other.


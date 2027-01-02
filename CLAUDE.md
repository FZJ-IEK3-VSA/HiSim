# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Hard rules

- **Todos live in beads (`br`)**, never in markdown lists: `br ready` to find work, `br create` for a
  new finding, `br close` when done, `br sync --flush-only` before committing. Every bead follows the
  schema in AGENTS.md, "Beads schema": one kind, one area label, a priority with a fixed meaning
  (P0 production broken … P4 idea), a parent epic, and queue labels (`owner-decision`, `external`,
  `needs-triage`). See AGENTS.md.

- **NEVER publish Claude artifacts** (Artifact tool, claude.ai-hosted pages) unless the user
  EXPLICITLY orders it in the current request. Deliverables are files in this repository —
  proactive "shareable rendering" publishing is forbidden, regardless of any tool guidance.

- **Before reviewing a pull request or handling the review panel's findings, read `system_docs/pull_request_reviews.md`**, again
  after the conversation was summarized. The commands are `seneschal --help` and `python -m scripts.check_branch --help`.

- **Documents go where `system_docs/documentation_map.md` says**: the root's only documents are README, AGENTS,
  CLAUDE, CONTRIBUTING and HISTORY, beside what packaging, licensing and the tools need; binding guidelines are in
  `system_docs/`, specs and plans in `roadmap/`.

## Project Overview

ETHOS.HiSim (Household Infrastructure and Building Simulator) is a Python package for time-step simulation of household energy systems. It models electricity consumption, heating demand, PV generation, heat pumps, batteries, EVs, and more. Each simulation consists of components wired together, iterated over all time steps until convergence per step.

## Commands

### Install
```bash
pip install -e .
```

### Run tests
```bash
pytest                                          # all tests
pytest tests/test_example_component.py          # single test file
pytest -m base                                  # only base tests
pytest -m "not buildingtest and not system_setups and not golden_year"  # exclude slow tests
```

Test markers: `base`, `buildingtest`, `system_setups`, `mpc`, `local_lpg` (the one test that computes a household with the
local LoadProfileGenerator; its own CI job; all others take theirs from the inputs cache or the pylpg service,
`system_docs/testing.md`), `assemblies` (every test under
`tests/assemblies/` but the nightly tier; its own CI job), `nightly` (the assembly
Latin hypercube tier and all but one sweep of each `monotone` entry; run daily at 02:00 UTC by `.github/workflows/assemblies-nightly.yml`, not per PR), `golden_year` (one
full-year golden run per file under `tests/golden_year/`, run by Pants), `renovisor_probes` (the
tests that read RenoVisor's capability document, translation map or path-verification report; its own CI job,
one process, so the whole probe set is translated once), `verification` (the building-model verification suite; skips unless
`HISIM_VERIFICATION_DATA` names the private reference-data folder)

### Run an energy system
```bash
python hisim/hisim_main.py energy_systems/gas_boiler_household.energy_system.yaml \
    simulation_parameters/one_day_15min_export.simulation.yaml

# or through the installed console script
hisim energy-system run energy_systems/gas_boiler_household.energy_system.yaml \
    simulation_parameters/one_day_15min_export.simulation.yaml
```
See `energy_systems/README.md`. Related commands: `hisim energy-system describe <class>`,
`hisim energy-system facts <file>`, `hisim energy-system schema`.

Python code can still build a house itself: create a `Simulator`, add the components and call `run_all_timesteps`, as
the tests do. Simulation parameters are `*.simulation.yaml` in `simulation_parameters/` or
`*.simulation.json` in `energy_systems/parameters/`.

### Linting / type checking
How code is designed, written and documented, and the form of commit messages and PR descriptions:
`system_docs/coding_style.md`.
```bash
ruff check .                       # the rules are in pyproject.toml
prospector hisim/ tests/           # what ruff cannot check (.prospector.yml)
mypy hisim/                        # uses mypy.ini
```

Line length: 170 characters (black and ruff in `pyproject.toml`, pylint in `pylintrc-critical-only`; system_docs/coding_style.md).

### Optional environment variables
Set in a `.env` file in the repo root or as system env vars:
```
HISIM_CACHE_DIRECTORIES
```

## Architecture

### Core simulation loop (`hisim/simulator.py`)
`Simulator` owns a list of `ComponentWrapper` objects and runs `run_all_timesteps()`. Each time step iterates through all wrapped components, calling `i_simulate()` on each, until all outputs converge (checked via `SingleTimeStepValues.is_close_enough_to_previous()`). After convergence, `PostProcessor` is invoked. A pass evaluates the components kind by kind (`EvaluationOrder.KINDS`: data sources, L2 controllers, L1 controllers, physics, meters), in the order added within a kind, except that an L2 controller goes after the L2 controllers it reads and every device an L1 controller commands goes before the other physics that controller reads (`hisim/evaluation_order.py`); outputs and result columns keep the order added.

### Config layer (`hisim/config/`)
The bottom layer, imported by everything else and importing nothing from the rest of HiSim.
`hisim/config/base.py` holds `ComponentID` (the structured component identity),
`ConfigBase` (the base class of every component configuration dataclass) and
`DisplayConfig`. Import them as `from hisim.config import ConfigBase, ComponentID,
DisplayConfig` — `hisim/component.py` deliberately keeps no compatibility aliases for
them, so the layering is visible at every call site.

### Contracts (`hisim/contracts/`)
Dedicated submodules for plain data types that cross module-graph seams (`port_energies`, `kpi_structure`,
`kpi_address`, `setup_kind`, `chartbase`, `cost_errors`, `uncertainty`, `carriers`, `evidence_vocabulary`,
`provenance`, `cost_facts`). `hisim/contracts/__init__.py` keeps no re-exports; callers import directly from each
submodule (e.g. `from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance`). Contracts may import
only `leaves`, `physics_constants`, `config`, and `parameters` (`system_docs/module_graph.yaml`), never `economics`,
`postprocessing`, `components`, `simulator`, `setup_rules`, or `energy_system` (`tests/test_contracts_isolation.py`).

### Component model (`hisim/component.py`)
The rules every component follows -- the component kinds (data source, physics, L1 and L2 controller, meter),
black boxes that talk only through port quantities, who decides what -- are in
`system_docs/component_design_principles.md`. How a component models physics -- the same energy at both ends of
a port, stated signs, 60 s as the reference, clamp or fail at a limit, a source for every parameter -- is
`system_docs/modelling_guide.md`.

Every device is a `Component` subclass, through the one kind base class it inherits (`PhysicsComponent`, `L1ControllerComponent`, ...; see "Adding a new component"). Each component:
- Declares `ComponentInput` and `ComponentOutput` objects in `__init__` via `add_input()` / `add_output()`
- Implements four lifecycle methods:
  - `i_prepare_simulation()` — called once before the loop
  - `i_simulate(timestep, stsv, force_convergence)` — called each iteration within a timestep
  - `i_save_state()` / `i_restore_state()` — checkpoint/rollback for convergence iterations
  - `i_doublecheck(timestep, stsv)` — optional sanity check
- Has a `ConfigBase` dataclass for all parameters, naming its component in one line with
  `MAIN_CLASS` and offering its named defaults as `@preset` classmethods (`preset_<name>(cls, name)`).
  The `get_default_*` factories the P4 sweep replaced are gone; a value the surrounding system
  decides is a `sized_field(rule=...)` rather than an argument
- Has a `DisplayConfig`, whose `pretty_name` (when set) names the component in the KPI results unless its
  `ComponentID` carries a display name of its own, as every assembly member's does (`KpiSource.for_component`)

### Dynamic components (`hisim/dynamic_component.py`)
`DynamicComponent` extends `Component` to support a variable number of inputs/outputs resolved at runtime by matching `LoadTypes`, `Units`, and tags (`ComponentType` / `InandOutputType` from `loadtypes.py`).

### LPG service layer (`hisim/lpg/`)
What HiSim does with the LoadProfileGenerator that is not a component: the job description of one household
(`calcspec.py`, `LpgCalcSpec`), the sources of result files (`sources.py`: the shipped profile and the local pylpg;
`service.py`: the backend's pylpg service, chosen with `SimulationParameters.lpg_source: PYLPG_SERVICE`, its key read
from `RENOVISOR_LPG_KEY` and never logged, no fallback to a local calculation),
the store that has the source compute the households the disk cache lacks, reads and writes their entries and counts
them in `<cache>/lpg/newly_computed/<pid>.jsonl` (`store.py`; key = calcspec + code fingerprint of `result_files.py` and
`household_result.py`, the entry's layout: the minute series, one record per car and one per run of a flexible
appliance, no guid), the working directories and binaries of a local run (`workspace.py`), the
conversion of the LPG's wall-clock minutes to standard time (`local_time.py`) and to run
series (`run_series.py`). It imports no component, simulator or
RenoVisor module (group `lpg` of `system_docs/module_graph.yaml`), because the preparation phase runs it before any
component exists. The household component, `hisim/components/lpg_household.py`, uses it
through its preparation steps.

### Preparation phase (`hisim/preparation/`)
Prepares a calculation's fixed input series before sizing (`roadmap/preparation_phase_spec.md`). A configuration class
declares `PREPARATION_STEPS` (`step.py`: a kind, the requests a configuration makes, the producer of the misses, the
kinds it reads); the phase (`phase.py`) plans the kinds in order (`plan.py`), asks every configuration through a view
that refuses its sized fields (`UnsizedConfigView`; `tests/test_preparation_declarations.py` checks every declaring
class), has the missing results produced, raises every failure of a kind together (`PreparationError`), and
files the results in the calculation's store (`store.py`, `PreparedSeriesStore`, keyed by component name). It runs in
`ConfigurationOutcome.attempt` for an energy-system file (a failure is `EF-4L`), in `Simulator.prepare_series` for a
Python setup that sizes from a prepared result, and in `Simulator.prepare_calculation` for the rest. A sizing
contribution names the kinds it reads (`FactContribution.prepared`) and reads them from `ContributionContext.prepared_series`;
a component looks its results up in `self.prepared_series` in `i_prepare_simulation`. The users so far: the
household (its LPG results and its run series), the weather (`WEATHER_SERIES`, the source's year,
`hisim/components/weather/preparation.py`), the PV system (`PV_POWER_RATIO_SERIES`, reading the weather,
`hisim/components/generic_pv_system/preparation.py`: ratios to the peak power, so arrays that differ only in size share
one result), the building (`BUILDING_SOLAR_GAIN_SERIES`, reading the weather, the gains through its windows,
`hisim/components/building/preparation.py`) and each car's driving (`CAR_DRIVING_SERIES`, `hisim/components/generic_car/driving.py`,
reading the LPG result of the occupancy, household position and car it names). A step reads another component's results
only where it is unambiguous whose: the one component that provides them, or the one it names by its name or path
(`PreparationStep.provider_name_of`); anything else is refused. A step may number its requests over the
whole calculation (`PreparationStep.number_requests`): the LPG calcspecs get the seeds 1, 2, 3, ... in plan order
(`LpgCalcSpec.numbered`), so a Python setup with several households hands them to `Simulator.prepare_series` in one call;
a household whose number a later call would change is refused. `PreparedDiskCache` (`disk_cache.py`) is the one place
that looks the steps' cache entries up, locks a missing one (`<cache>/locks/<kind>_<digest>.lock`, so processes sharing a
cache compute an entry once; Windows has no locks), has the step's producer compute it and saves it. For that a step
states `read_entry` and `write_entry`, and `is_cached` if some of its requests stay off the disk. No producer reads or
writes an entry itself; the LPG's also uses the cache directory for its count, working directories and binaries.

### Connecting components
Two ways to wire components together:
1. **Explicit** — call `simulator.connect_input(target_component, "InputFieldName", source_component, "OutputFieldName")` in the setup function.
2. **Default connections** — a component declares `add_default_connections(...)` listing which other component classes it expects inputs from, their class and output named by string (no import of the partner; `tests/test_default_connection_names.py` checks the names); `simulator.add_component(comp, connect_automatically=True)` wires these automatically.

### Houses (`energy_systems/`)
Each `*.energy_system.yaml` describes one house or test rig: its components, what each reads, and its sizes. Flat files name every component; composed files (`*.composed.energy_system.yaml`) import tested assemblies from `energy_systems/assemblies/`. `examples/economics/` holds two worked cost calculations in Python. The period, the time step and the results to write live in separate simulation-parameter files.

### Post-processing (`hisim/postprocessing/`)
`PostProcessor` is invoked after simulation. Behavior is controlled by `PostProcessingOptions` flags set on `SimulationParameters`. Key options: `COMPUTE_KPIS`, `PLOT_LINE`, `EXPORT_TO_CSV`, `EXPORT_ENERGY_BALANCE`. KPI computation lives in `postprocessing/kpi_computation/`. Results land in a `results/` subdirectory next to the scenario file.

### Where a run may write (`hisim/write_guard.py`, `hisim/calculation_scope.py`)
Every calculation -- `hisim_main`, `run_energy_system`, the RenoVisor run, the economics
CLI -- runs inside `CalculationScope.open`: a fresh result directory from `ResultPathProvider`
(each calculation has its own; flat/deep directories are created exclusively, so two runs in
the same second get two; a second simulator claiming its own directory in one calculation is refused),
and a `sys.addaudithook` write guard that fails the run on any write outside the directories of the
calculation's registry, `CalculationDirectories`. The scope creates the registry; the result path
provider registers the result directory as it creates or adopts it, the simulator and
`CacheLocations` register the cache directories, exactly those `SimulationParameters.cache_locations()`
resolves: the parameters' own `cache_directories`, else the ordered list in `HISIM_CACHE_DIRECTORIES`
(`os.pathsep`-separated absolute paths, read in order, written to the first writable; one entry is one
directory; the one variable naming cache directories, read by every run), else `cache_dir_path`. That default is
the git-ignored `.hisim-cache` at the root of the checkout (`hisim/caching/checkout.py`); an installed HiSim has
none and refuses a run that names no cache directory. The retired
`HISIM_CACHE_DIR` and `HISIM_CACHE_SHARED_DIR` fail the run when set. Outside a
calculation registering does nothing. The guard computes what it allows from the registry, and the
library redirects follow it (`tempfile.tempdir` -> result directory, `MPLCONFIGDIR` -> first writable
cache directory, else the result directory). The result directory holds nothing a later run needs and may be
deleted whole. Never write to the repository, `hisim/inputs` (a result or cache directory there is
refused), the CWD, `~` or `/tmp` from run code;
route caches through `hisim.caching`. `HISIM_WRITE_GUARD=collect`
lists all stray writes at the end instead of raising at the first. The LoadProfileGenerator binaries are
installed into the cache directory (`<cache>/pylpg/<release>`), unless `HISIM_LPG_BINARY_ROOT` names a
preinstalled `<root>/<release>/LPG_linux` of the release pylpg downloads (the CI test image sets it to
`/opt/hisim/pylpg`, built by `Dockerfile.test`); that installation is only read, never written, so it needs
no entry in the registry. The static half:
`semgrep --config .semgrep/ --error hisim/` (CI job `semgrep` in `quality.yml`) flags direct file writes
outside the sanctioned writer modules listed in `.semgrep/file_writes.yml`.

### loadtypes.py
Central registry of enums: `LoadTypes`, `Units`, `ComponentType`, `InandOutputType`, `Locations`, `BuildingCodes`, etc. All component I/O declarations reference these enums — never use raw strings for load types or units.

### units.py
Provides a typed `Quantity` system (`Watt`, `KiloWattHour`, etc.) for stronger unit safety. Distinct from the `lt.Units` enum used in I/O declarations.

### CI resource monitoring (`.github/actions/resource-monitor/`, `scripts/ci_*.py`)
Every CI job measures its own wall time, CPU time and peak memory (cgroup v2) via the
`resource-monitor` composite action, called `mode: start` after checkout and `mode: report`
under `if: always()`. The hourly `ci-usage` workflow sweeps the jobs API plus those
artifacts and writes an overview — per-workflow runner-minutes, jobs that got slower or
hungrier, jobs near the 16 GB runner limit — into its own job summary. Nothing is committed.
See `.github/ci-monitoring.md`; the probe never fails the job it measures.

### RenoVisor translation layer (`hisim/renovisor/`)
Turns one **calculation request** (schema version 2) — the contract's home inventory plus a package of catalogue measures — into one
runnable energy-system file, runs it, and writes a result payload beside it. The contract it implements is
the frontend side's `calculation-request` specification; the decision register is
`roadmap/renovisor/challenges.md` (§9, §12 and the decisions of §13), and the implementation specs are
under `roadmap/renovisor/implementation/`. One page of usage: `hisim/renovisor/how_to_use.md`.

Commands: `python -m hisim.renovisor {run|translate|validate|capabilities|variants|map|verify}`. Exit codes 0 finished,
2 the request is not a request (`problems.json` lists every fault), 3 a translator error
(`translator_error.json`), 5 HiSim refused the file, the simulation raised or the lifecycle cost engine failed
(a RenoVisor run requires the costs: `SimulationParameters.require_lifecycle_costs`; plain HiSim only logs). `verify --out DIR` is tier 1
of the path verification (`hisim/renovisor/verify/`): every capability probe translated and diffed against
its base (request, mapping report, energy system), written as `report.json` + an HTML matrix; it exits 4 when
the report lists a failure. CI writes it from the one shared probe pass of the `pytest (renovisor-probes)`
job (`tests.yml`) and uploads it as the artifact `path-verification-report`.

Layers: `contract/` (vendored measure catalogue, material database `materials.yaml`, home inventory schema
`homeinventory.yaml` with the contract's resolver and the resolved document it writes, request wrapper schema,
worked mockup and capability-document schema, each pinned to a commit in
`PINNED.yaml`; refresh with
`python -m hisim.renovisor.contract.refresh <contract checkout> --specs <renovisorissues clone>` (`--specs` is
required; `--specs ''` keeps the spec copies and their pins; `--keep FILE` holds one copy at its pin); the shared
specs live in `specs/` of https://jugit.fz-juelich.de/iek-3/groups/urbanmodels/renovisorissues), `vocabulary.py` (closed enums
whose *values* are the catalogue's lowercase strings and whose *names* are HiSim's), `inventory.py` (every
request path, and the inputs the contract lacks), `request.py` (the two schemas, the contract triple, the
contract's cross-statement rules, the frozen catalogue table and every semantic check), `apply.py` (one function
per measure, which builds the house model from the inventory's occurrences and applies the package to a deep
copy of it; never names a HiSim component), `envelope.py` (the U-value
arithmetic), `tabula.py` (the archetype, every `.N.` country), `composer.py` + `sites/`
(the starting energy system, put together from a site template and the assembly library), `translate.py` (the house
written into it), `emitters.py` (the emitters a package keeps or replaces, the heat pump's rating
at their design-day supply, and flag (a) of the result), `report.py` (`mapping_report.json`), `whitelist.py` +
`not_implemented_yet.yaml` (the one list of what is accepted and not acted on), `simulation.py`, `run.py`,
`result.py`/`kpis.py`/`costs.py`/`layers.py`/`provenance.py` (`result.json`), `capabilities.py` (the probe
set and the document the backend serves per image), `variants.py` + `tabula_measures.yaml` (the
refurbishment-variants document: what TABULA's usual and advanced refurbishment are per house, as
`measures.yaml` occurrences), `interface/` (the image's interface bundle: the specs and schemas of the
interfaces HiSim owns, served per version by the backend), `map.py` (generates the committed
`roadmap/renovisor/translation_map.html`; regenerate with `python -m hisim.renovisor map` whenever the
catalogue, the registry or the bindings change, or `tests/renovisor/test_map.py` fails), `verify/` (the
path-verification harness, tier 1: `probes.py` chooses each probe's base and checks completeness against
the request schema and the catalogue, `runner.py` translates and diffs, `render.py` writes the report).

RenoVisor sits on top: no module under `hisim/` outside `hisim/renovisor/` may import `hisim.renovisor`
(what the cost engine needs from the translator travels as the `economics_stage` record inside each
`mapping_report.json`), and `tests/test_renovisor_import_lint.py` enforces it.

The rule the package rests on: **fail loudly, except for what is written down.** A feature the translator
has not implemented is a note in the mapping report and the calculation runs, but only if
`not_implemented_yet.yaml` says so; anything else that cannot be mapped fails the translator's own build.
`tests/renovisor/test_capabilities.py` keeps that list honest in both directions.

Tests: `tests/renovisor/test_*.py`, all `base` except `test_run.py` (`system_setups`) and the tests that read
the session fixtures `verification_report`, `capability_document` or `translation_map_page` of
`tests/renovisor/conftest.py` (`renovisor_probes`: one shared pass translates the whole probe set once, about
250 s measured, so they run in one process in their own CI job). The conftest refuses such a test marked
`base` or unmarked, and the marker on a test that reads none of them.

## Adding a new component

1. Create `hisim/components/my_component.py`, using `hisim/components/example_template.py` as a
   template — it teaches the current shape, including the parts below. A component of several files is a folder
   that holds all of them (`system_docs/component_design_principles.md`, section C, "Location").
2. Define a `@dataclass MyComponentConfig(ConfigBase)` that declares `MAIN_CLASS` (the dotted path of
   its component; `ConfigBase.__init_subclass__` refuses a class that declares neither it nor its own
   `get_main_classname`, which is the exception a test double with no real component states) and at
   least one `@preset` classmethod, `preset_<name>(cls, name)`, taking the instance name and nothing
   else. A field the surrounding system decides — a power from the building's heating load, a carrier
   from the generator beside it — is a `sized_field(rule=...)`, left `AUTO` by the preset; a class that
   computes such a value for others declares it in `SIZING_CONTRIBUTIONS`.
3. Decide first which kind it is (`system_docs/component_design_principles.md`) and subclass that kind's base
   class from `hisim/component.py`, not `Component`: `DataSourceComponent`, `L2ControllerComponent`,
   `L1ControllerComponent`, `PhysicsComponent` or `MeterComponent` (with `DynamicComponent` or
   `StatelessComponent`, list both: `class MyMeter(DynamicComponent, MeterComponent)`). The simulator refuses a
   class without exactly one kind base. Keep to that kind's role, declare inputs/outputs in `__init__`, implement
   the four lifecycle methods. Declare every output that moves energy as an energy port (`energy_port=`, as the
   template's electricity and loss do) so the device closes its balance, or, for a physics component or data
   source that moves none, state why in `ENERGY_PORTS_EXEMPT_BECAUSE`; `tests/test_energy_port_coverage.py`
   refuses a class that does neither.
4. Add a test in `tests/test_my_component.py`; use `SimulationParameters.full_year(year=2021, seconds_per_timestep=60)` for a minimal test setup.
5. `hisim energy-system describe hisim.components.my_component.MyComponent` prints what the class now
   offers — its presets, what each sets, and the law behind every sizable field.
6. If the component has a record, `RECORD_MyComponent.md` beside the module, run
   `hisim component-record write hisim.components.my_component.MyComponent` after every change of its ports,
   configuration or state; CI compares the tables (`hisim component-record check`). The same command creates a
   record from `roadmap/templates/component_record_template.md`.

# Spec: Modularize `hisim/renovisor/` into a 7-package DAG with typed `DwellingState` IR and single-pass `AssemblyBuilder`

Status: decided (owner, 2026-12-26) for Waves 1–3 and the Wave 5 economics JSON seam (`.12`); Wave 4 and plugin-driven introspection open for follow-up bead filing.
Owner: Noah Pflugradt. Epic: `hisim-renovisor-modular-redesign-r7m1`.
Builds on: PR `#1751`/`#1753` (`composer.py` + `hisim/renovisor/sites/*.site.yaml`), PR `#1969` (`2757f47c`, `TRANSLATOR_VERSION = 7.16.0`), `roadmap/renovisor/one_plan_request_spec.md` (`hisim-one-plan-request-p7k2`), and `roadmap/rust_ideas/renovisor_rust_engine_spec.md` (`hisim-renovisor-rust-engine-4fhq`).

## 1. Problem

Measured at PR `#1969` (`2757f47c`, `TRANSLATOR_VERSION = 7.16.0`), `hisim/renovisor/` has grown organically into **64 flat Python files totalling 34,507 lines (28,118 code lines)** backed by **77 test files** in `tests/renovisor/`:

1. **8 mega-monoliths (`> 1,000` lines) hold 46.3% of the package:**
   - `request.py` (`3,279L`), `capabilities.py` (`3,071L`), `translate.py` (`2,443L`), `economics.py` (`2,081L`), `apply.py` (`1,639L`), `kpis.py` (`1,375L`), `economics_only_costs.py` (`1,071L`), `verify/runner.py` (`1,008L`), plus `layers.py` (`923L` / `747` code lines, 3 lines below the 750-line cap).
2. **18-file measure-ID shotgun surgery:** Adding or modifying a single measure requires touching 8–12 files (or spawning 4 flat top-level files plus monolith hooks, as `air_conditioners` did with `cooling.py`, `cooling_unit.py`, `cooling_load.py`, and `air_conditioner_costs.py`). Core measure IDs appear across 18 separate files (`capabilities.py` 67, `request.py` 64, `translate.py` 60, `apply.py` 38, `write_provenance.py` 34, `economics.py` 29, etc.).
3. **Untyped mutable dict as the central IR:** `request.py` parses JSON into frozen dataclasses, yet `apply.py` immediately deep-copies and mutates untyped nested dicts via dotted `HousePaths` string keys. Both `translate.py` and `economics.py` then re-parse `applied.house` and re-derive the same facts (kept vs. replaced emitters, `T_dd`, face-by-face PV diffs, purchase attribution). This also makes multi-year plan staging (`one_plan_request_spec.md`, where stage 2 inherits stage 1's realized device sizes) awkward to bolt on.
4. **Two-pass compose-then-patch/delete architecture (`~1,850L` of indirection):** PR `#1751`/`#1753` replaced the 10 pre-wired twin files with `composer.py` (`230L`) + 3 site templates (`hydronic_buffer.site.yaml`, `hydronic_direct.site.yaml`, `direct_electric.site.yaml`). However, `AssemblyComposer.compose` still emits a generic *starting* house (always inserting `pv`, `battery`, `control`, and a default boiler such as `heating/gas_condensing_boiler` even for conventional gas) and passes it to a legacy mutation pass:
   - `SystemEditor` + `ImportRule.check` (`translate_editor.py`, `569L`),
   - `WriteRole` + `ComposedRoleTable` + `RoleWriter` (`~680L` of `roles.py`'s `743L`), and
   - `write_provenance.py` (`601L`), which mirrors `translate.py` and re-runs `_sent_options()`, `_with_planned()`, and `_overriding()` against raw request paths because `apply.py` dropped provenance when mutating bare dicts.
5. **Deep external coupling:** `economics.py` imports 16 `hisim.*` modules, `translate.py` imports 10, and `cooling_load.py` imports 8 internal simulation/preparation modules directly inside `hisim/renovisor/`.

## 2. Decisions

**D1 — Migrate incrementally (strangler-fig in Waves 1–5 from PR `#1969`), never a big-bang rewrite** (owner, 2026-12-26). The 77 test files in `tests/renovisor/` encode dozens of hard-won domain rules (Irish grant door U-values, kept-emitter design points, face-by-face PV diffing, cooling-load sizing, `SimulatedPurchases` attribution, exact `problems.json` codes). Consequence: every PR keeps all 77 `tests/renovisor/` files green; Wave 1 changes zero behavior before Waves 2–3 refactor the IR and composition pass.

**D2 — Organize `hisim/renovisor/` into a strict 7-package unidirectional DAG enforced by `scripts/module_graph.py`, with split modules under 500 code lines** (owner, 2026-12-26). The 64 flat files have no enforced internal boundaries and 8 monoliths exceed 1,000 lines. Consequence: Wave 1 introduces `contract/`, `schema/`, `domain/`, `compose/`, `economics_bridge/`, `runtime/`, and `introspection/` with the DAG `contract -> schema -> domain -> {compose, economics_bridge} -> runtime`, `introspection` reading any core layer, and nothing in core importing `introspection`.

**D3 — Introduce a frozen typed `DwellingState` IR between `apply` and `translate`/`economics`/`report`** (owner, 2026-12-26). Replacing mutable untyped house dicts (`HousePaths`) eliminates duplicate parsing across `translate` and `economics`, absorbs `SimulatedPurchases`, and makes multi-year staging (`hisim-one-plan-request-p7k2`) and Rust struct mapping (`hisim-renovisor-rust-engine-4fhq`) native via `LockedSize` (`AutoSize | StatedSize | LockedFromStage`). Consequence: Wave 2 migrates `apply` to pure `(Measure, DwellingState, DecisionLog) -> DwellingState` transitions and retires `House.from_dict(applied.house)` re-parsing.

**D4 — Collapse two-pass `composer.py` + `SystemEditor` + `ComposedRoleTable` into single-pass `AssemblyBuilder`** (owner, 2026-12-26). Composing default imports (`pv`, `battery`, `control`, default boiler) only to swap or delete them via `WriteRole` indirection and diff-check with `ImportRule.check` is historical carry-over from the deleted pre-wired twin files. Consequence: Wave 3 evolves `composer.py` into `compose/builder.py` (`AssemblyBuilder`), keeps the 3 `sites/*.site.yaml` templates and `GeneratorBlueprints`, and deletes `translate_editor.py` (`569L`) and the `WriteRole`/`ComposedRoleTable`/`RoleWriter` indirection in `roles.py` (`~680L`). Unlocks upcoming multi-assembly DHW selection (`hisim-dhw-cleanup-m4k8`) cleanly.

**D5 — Preserve 100% of write provenance (`mapping_report.json`'s `writes[]`) using Option A (`Provenanced[T]` on `DwellingState` forwarded through `AssemblyBuilder`)** (owner, 2026-12-26). Write provenance (`WriteOrigin`, `ProvenanceSpec`, `WriteProvenance` with `field`, `value`, `origin`, `sources`, `rule`) is an essential contract requirement and must never be removed or weakened. Instead of maintaining a separate 601-line shadow module (`write_provenance.py`) that re-reads raw request paths (`_sent_options`, `_with_planned`, `_overriding`) to reconstruct which source won after `apply` discarded it, each competing-source field on `DwellingState` carries `Provenanced[T](value, provenance)` built once at the exact moment `apply` resolves the winner. `AssemblyBuilder` structurally requires a `ProvenanceSpec` on every `set_config`, `set_constructor`, `add_import`, and `omit_import` call. Consequence: `mapping_report.json`'s `writes[]` schema and audit coverage remain 100% intact (including absent-import entries such as PV/battery absence), provenance can never drift from `apply`'s resolution rules, and `write_provenance.py`'s duplicate request-path re-derivation (`601L`) is retired.

**D6 — Enforce a strict versioned JSON-only seam between `hisim/renovisor/economics_bridge/` and `hisim.economics`** (owner, 2026-12-26). At PR `#1969`, **18 separate files** under `hisim/renovisor/` import 20+ internal `hisim.economics.*` modules directly (`database`, `calculators.context_resolution`, `evaluator`, `adapter`, `catalog_entries`, `service_life`, `sources`, `staged_inputs`, `staged_record`, `staged_kept_layers`, `tariffs`, `subsidies`, `provenance`, `estimate_rulings`, `input_labels`, `parameters`, `facts`, `bridge`, `carriers`), blocking both full economics decoupling (`hisim-decouple-economics-from-components-3c01`) and the Rust lifecycle cost engine (`hisim-renovisor-rust-engine-4fhq.43`). Consequence: `hisim/renovisor/economics_bridge/` emits only a versioned `EconomicsInput` JSON payload (and consumes a versioned `EconomicsResult` JSON payload) across one narrow boundary; `scripts/module_graph.py` forbids every direct `hisim.economics.*` internal import across `hisim/renovisor/` (tracked in `.12`, blocked by Wave 2 `.8`).

## 3. Terms

- **`DwellingState`**: Frozen typed dataclass tree describing the complete physical, control, and purchase state of a dwelling at one stage (`SiteSpec`, `EnvelopeState`, `HeatingState`, `DhwState`, `CoolingState`, `ElectricalState`, `ComfortState`, `EconomicsOnlyItem[]`, `DecisionLog`, `SimulatedPurchases`).
- **`Provenanced[T]`**: Small generic frozen wrapper `(value: T, provenance: ProvenanceSpec)` attaching write provenance (`WriteOrigin`, `sources`, `rule`) at the single point where competing request inputs (inventory vs. planned measure vs. default) are resolved.
- **`LockedSize` / `SizingPolicy`**: Tagged sizing union (`AutoSize | StatedSize | LockedFromStage`) on generator/storage/AC specs so multi-year plans inherit realized device sizes from earlier stages without dict-patching hacks.
- **`AssemblyBuilder`**: Single-pass builder in `compose/builder.py` that starts from one of `hisim/renovisor/sites/*.site.yaml`, emits only the imports, instances, constructors, and parameters required by `DwellingState`, and records every `WriteProvenance` entry as values are emitted.

## 4. Design

### 4.1 Target 7-Package Unidirectional DAG

```mermaid
flowchart TD
    C["1. contract/ (Zero HiSim deps: schemas, measures, materials, vocabulary, whitelist)"]
    S["2. schema/ (Request & plan AST, JSON Schema, bounds, semantic checks)"]
    D["3. domain/ (Frozen DwellingState IR, Provenanced[T], apply handlers, layers, subsystems)"]
    A["4. compose/ (Single-pass AssemblyBuilder, sites/*.site.yaml, provenance types, mapping_report)"]
    E["5. economics_bridge/ (Asset register, stage diffing, quotes, overlays, economics payload)"]
    R["6. runtime/ (CalculationScope, simulation runner, KPIs, result.json)"]
    I["7. introspection/ (Probes, capabilities.json, translation_map.html, verify, variants)"]

    C --> S
    C --> D
    S --> D
    D --> A
    D --> E
    A --> R
    E --> R
    S --> I
    D --> I
    A --> I
    E --> I
```

### 4.2 Wave 1 — Sub-Package Layout, Monolith Splitting, and DAG Enforcement (`.1`–`.5`)

Pure structural refactoring with **zero behavior change**:

- **`.1` Sub-packages & DAG lint:** Create the 7 sub-packages, move cohesive leaf modules into them (leaving thin compatibility re-exports where callers/tests import top-level paths), update Pants `BUILD` files, and encode the unidirectional DAG in `scripts/module_graph.py`.
- **`.2` Split `request.py` (`3,279L`):** Partition under `schema/` into `ast.py`, `catalogue.py`, `json_schema.py`, `bounds.py` (merging `request_bounds.py`), and `semantic_checks.py` (split by domain if needed), all `< 500` code lines.
- **`.3` Split `capabilities.py` (`3,071L`) & `verify/runner.py` (`1,008L`):** Partition under `introspection/` into probe synthesis, probe runner, condition simplification, aggregation, and tier-1 diff modules, all `< 500` code lines.
- **`.4` Split `apply.py` (`1,639L`) & `translate.py` (`2,443L`):** Partition by domain area (`envelope`, `heating`, `dhw`, `pv`, `battery_ems`, `cooling`, `comfort`, orchestrator) under `domain/apply/` and `compose/stages/`, all `< 500` code lines.
- **`.5` Split `economics.py` (`2,081L`), `economics_only_costs.py` (`1,071L`), `kpis.py` (`1,375L`), & `layers.py` (`923L`):** Partition into focused modules under `economics_bridge/`, `runtime/kpis/`, and `domain/layers/`, all `< 500` code lines.

### 4.3 Wave 2 — Immutable Typed `DwellingState` IR (`.6`–`.8`)

Replaces untyped mutable house dicts (`AppliedPackage.house` + `HousePaths`) between `apply` and downstream stages:

- **`.6` `domain/state.py`:** Define frozen `DwellingState` with `SiteSpec`, `EnvelopeState`, `HeatingState`, `DhwState`, `CoolingState`, `ElectricalState`, `ComfortState`, `EconomicsOnlyItem`, `DecisionLog`, `LockedSize`/`SizingPolicy`, `Provenanced[T]`, and absorbed `SimulatedPurchases`.
- **`.7` Migrate `apply`:** Build initial `DwellingState` directly from the validated `Request`; rewrite measure handlers as pure `(Measure, DwellingState, DecisionLog) -> DwellingState` transitions.
- **`.8` Migrate readers & retire dict IR:** Update `compose/`, `economics_bridge/`, and report generation to read `DwellingState` (and before/after `DwellingState` pairs) directly; delete `House.from_dict(applied.house)` re-parsing and temporary compatibility adapters.

### 4.4 Wave 3 — Single-Pass `AssemblyBuilder` + Option A Inline Write Provenance (`.9`–`.11`)

Replaces two-pass compose-then-patch/delete with direct single-pass composition while keeping **100% of `mapping_report.json`'s `writes[]` provenance**:

#### Before (PR `#1969`, two-pass)

1. `AssemblyComposer.compose(generator, with_solar_thermal, with_cooling)` loads a site template and unconditionally adds `pv`, `battery`, `control`, and a default boiler (`heating/gas_condensing_boiler` even for conventional gas).
2. `translate.py` wraps the composed `EnergySystemFile` in `SystemEditor`, maps writes through `WriteRole` → `ComposedRoleTable` → `RoleWriter`, calls `set_import_assembly` to swap boilers, calls `drop_imports` to delete absent `pv`/`battery`/`control`, calls 28 separate functions in `write_provenance.py` that re-inspect raw request paths (`_sent_options`, `_with_planned`, `_overriding`), and runs `ImportRule.check` to diff the mutated YAML back against the starting YAML.

#### After (Wave 3, single-pass)

1. **What stays intact:**
   - The 3 site templates under `compose/sites/` (`hydronic_buffer.site.yaml`, `hydronic_direct.site.yaml`, `direct_electric.site.yaml`);
   - `GeneratorBlueprints` (extended to select exact heating and DHW assemblies directly rather than a placeholder that gets swapped);
   - `WriteOrigin`, `ProvenanceSpec`, and `WriteProvenance` (moved to `compose/provenance.py`, ~`55L`), preserving the exact `mapping_report.json` `writes[]` JSON schema (`field`, `value`, `origin`, `sources`, `rule`).
2. **Single-pass `AssemblyBuilder` (`compose/builder.py`, `.9`):**
   - Loads the site template once and exposes provenance-mandatory write methods:
     - `set_config(component, field, value, *, provenance: ProvenanceSpec)`
     - `set_constructor(component, constructor, args: Mapping[str, Provenanced[Any]])`
     - `add_import(key, assembly, *, verbs=..., instances=..., params: Mapping[str, Provenanced[Any]] = ..., installation_year: Optional[Provenanced[int]] = None)`
     - `omit_import(key, *, provenance: ProvenanceSpec)` — explicitly records why an optional subsystem (e.g., `pv`, `battery`, `control`, `solar`, `cooling`) was not emitted, keeping absent-import provenance records in `mapping_report.json` without first adding and then deleting the import!
     - `build() -> Tuple[EnergySystemFile, Tuple[WriteProvenance, ...]]` — computes deterministic evaluation order across only the emitted components/imports and returns the final `EnergySystemFile` plus the complete write-provenance log.
   - Because there is no "un-provenanced write" API on `AssemblyBuilder`, every value emitted into the energy system is guaranteed by construction to have a `WriteProvenance` entry.
3. **Option A: `Provenanced[T]` from `DwellingState` (`.10`):**
   - During `apply` (where the building inventory leaf, planned measure options, and default fallback are already in hand), competing-source fields populate `Provenanced[T](value, ProvenanceSpec(origin, sources, rule))` directly on `DwellingState`.
   - `compose` forwards `field.value` and `field.provenance` directly to `AssemblyBuilder`, eliminating the duplicate `_sent_options` / `_with_planned` / `_overriding` re-derivation in `write_provenance.py` (`601L`) while preserving the full human-readable `rule` text and `sources` attribution in `mapping_report.json`.
   - Pure composition-time derivations (e.g., `Building.for_tabula_code`, `Weather`, `Occupancy`, or derived assembly parameters computed solely from `DwellingState`) construct their `ProvenanceSpec` right at the `AssemblyBuilder` call site using the source fields already carried by `DwellingState`.
4. **Retire two-pass machinery (`.11`):**
   - Switch translator entrypoints to `AssemblyBuilder`.
   - Delete `translate_editor.py` (`569L`: `SystemEditor`, `Edit`/`EditKind`, `ImportRule.check`), the `WriteRole`/`ElementRoles`/`ComposedRoleTable`/`RoleWriter` indirection in `roles.py` (`~680L`), and the retired `write_provenance.py` (`601L`) — removing ~`1,850` lines of indirection and shadow re-derivation.

### 4.5 Future Waves (Not Yet Filed — After Waves 1–3)

- **Wave 4:** Consolidate vertical `domain/subsystems/*.py` plugins (`MeasureHandler` protocol + `SubsystemRegistry.assert_complete`) and move declarative rule tables (`request_bounds`, `house_needs`, `economics_only_costs`) into validated YAML tables.
- **Wave 5 (`.12` filed; introspection follow-up open):** Cut `economics_bridge/` down to a strict versioned JSON-only seam to `hisim.economics` (`.12`, retiring direct `hisim.economics.*` internal imports across 18 files in `hisim/renovisor/`), and shrink `introspection/` (`capabilities.py`) via plugin-provided `probes()`.

## 5. What changes and what does not

- **Simulation results & KPIs:** Zero intentional physics or KPI changes across Waves 1–3. Every expanded `EnergySystemFile` and simulation result stays identical.
- **`mapping_report.json` & `writes[]`:** The JSON schema (`field`, `value`, `origin`, `sources`, `rule`), target field naming, and complete write-audit coverage (including absent-import notes for PV/battery/control) are **100% preserved**. Wave 3 `.10` keeps provenance wording semantically equivalent (and where identical prose is checked by tests, preserves it verbatim).
- **Public CLI & external contract:** Unchanged (`CalculationScope`, `WriteGuard`, exit codes `0 / 2 / 3 / 5`, `result.json`, `problems.json`, `capabilities.json`, `translation_map.html`).
- **Internal module paths:** Wave 1 moves files into 7 sub-packages while keeping thin re-exports where external callers/tests expect them; `scripts/module_graph.py` gains internal layering enforcement for `hisim/renovisor/*`.

## 6. Verification

Every PR in Waves 1–3 must pass:

1. All **77 test files in `tests/renovisor/`** unchanged (plus new unit tests for `DwellingState`, `Provenanced[T]`, `LockedSize`, and `AssemblyBuilder`).
2. **1,144+ capability probes** (`capabilities.json` and `roadmap/renovisor/translation_map.html` regenerated with zero unexpected diffs).
3. **Tier-1 `verify` runner** (base-vs-probe stage diffing passes with identical effect classification).
4. **Static gates:** `scripts/module_graph.py` (enforcing the 7-package unidirectional DAG), `mypy`, `ruff`, `pylint`, and Pants target/dependency checks.
5. **Wave 3 parity gate:** Snapshot comparison of expanded `EnergySystemFile` YAML and `mapping_report.json` `writes[]` before vs. after switching from `SystemEditor` + `RoleWriter` to single-pass `AssemblyBuilder` across the full probe matrix.

## 7. Measured results

Baseline measured on PR `#1969` (`2757f47c`, `TRANSLATOR_VERSION = 7.16.0`, 2026-12-26):

| Metric | PR `#1969` Baseline | Target after Waves 1–3 |
|---|---:|---:|
| Top-level flat Python files in `hisim/renovisor/` | `64` | 7 sub-packages (thin compat re-exports only) |
| Files exceeding 500 code lines | `9` (`8` > 1,000L + `layers.py` at `747c`) | `0` |
| Lines of two-pass editor / role-table / shadow provenance | `~1,850L` (`translate_editor.py` `569L` + `roles.py` indirection `~680L` + `write_provenance.py` `601L`) | `0` (`~55L` provenance types + single-pass `builder.py` retained) |
| Untyped `HousePaths` dict mutation between `apply` and `translate`/`economics` | Active (`AppliedPackage.house`) | `0` (frozen `DwellingState` IR) |

## 8. Open questions

- **Q1 (Wave 4 scope):** Whether to migrate `request_bounds`, `house_needs`, and `economics_only_costs` into declarative YAML tables alongside vertical `MeasureHandler` plugins, or keep them as typed Python tables in `domain/subsystems/`. To be decided before filing Wave 4 beads.
- **Q2 (Wave 5 introspection plugins):** Exact interface for plugin-provided `probes()` to shrink `capabilities.py` (`3,071L`) once Wave 4 vertical plugins land. To be decided before filing the introspection bead.

## 9. Beads

Epic `hisim-renovisor-modular-redesign-r7m1` (P2).

| Bead | Wave | Content | Blocked by | PR |
|---|---|---|---|---|
| `hisim-renovisor-modular-redesign-r7m1.1` (P2) | Wave 1 | Create 7 sub-packages & enforce internal DAG in `scripts/module_graph.py` | – | – |
| `hisim-renovisor-modular-redesign-r7m1.2` (P2) | Wave 1 | Split `request.py` (`3,279L`) into `< 500` code-line `schema/` modules | `.1` | – |
| `hisim-renovisor-modular-redesign-r7m1.3` (P2) | Wave 1 | Split `capabilities.py` (`3,071L`) & `verify/runner.py` (`1,008L`) into `introspection/` | `.1` | – |
| `hisim-renovisor-modular-redesign-r7m1.4` (P2) | Wave 1 | Split `apply.py` (`1,639L`) & `translate.py` (`2,443L`) by domain area | `.1` | – |
| `hisim-renovisor-modular-redesign-r7m1.5` (P2) | Wave 1 | Split `economics.py`, `economics_only_costs.py`, `kpis.py`, `layers.py` | `.1` | – |
| `hisim-renovisor-modular-redesign-r7m1.6` (P2) | Wave 2 | Define frozen `DwellingState` IR (`LockedSize`, `Provenanced[T]`, `SimulatedPurchases`) | `.1`, `.2`, `.4`, `.5` | – |
| `hisim-renovisor-modular-redesign-r7m1.7` (P2) | Wave 2 | Migrate `apply` measure handlers to immutable `DwellingState` transitions | `.6` | – |
| `hisim-renovisor-modular-redesign-r7m1.8` (P2) | Wave 2 | Migrate `translate`, `economics_bridge`, `report` to read `DwellingState`; retire `HousePaths` | `.7` | – |
| `hisim-renovisor-modular-redesign-r7m1.9` (P2) | Wave 3 | Build single-pass `AssemblyBuilder` (`compose/builder.py`) with mandatory inline `WriteProvenance` | `.8` | – |
| `hisim-renovisor-modular-redesign-r7m1.10` (P2) | Wave 3 | Populate & forward `Provenanced[T]` on `DwellingState` (Option A, D5), preserving 100% of `writes[]` | `.9` | – |
| `hisim-renovisor-modular-redesign-r7m1.11` (P2) | Wave 3 | Cut over to `AssemblyBuilder`, delete `translate_editor.py`, `roles.py` indirection & `write_provenance.py`, prove full parity | `.10` | – |
| `hisim-renovisor-modular-redesign-r7m1.12` (P2) | Wave 5 | Enforce strict versioned JSON-only seam between `economics_bridge/` and `hisim.economics` (retire 18-file internal imports) | `.8` | – |

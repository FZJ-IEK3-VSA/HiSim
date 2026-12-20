# Cost provenance and cost gaps in HiSim — state on main 8ea7ad664 (2026-12-20)

Read-only survey. Every count below was measured on the files (scripts in this directory:
`relevance.py`, `rating_prototype.py`); `[unverified]` marks what was read in code but not run.

## 0. The headline facts

1. **AI estimates are already the bulk of the cost database.** `sources.json` has an entry
   `src_ai_estimates` ("AI Estimates (Claude, July 2026): placeholder techno-economic estimates for DE
   and IE, 2026 and 2035, for testing"), kind `EXPERT_ESTIMATE`, no URL. It is cited by **128 of 167
   device rows** (DE 64/86, IE 64/64), **34 energy-price rows** (DE 18/90, IE 16/17), the IE escalation
   file and all three IE CO2 paths. Every IE device row and every DE 2026/2035 row is AI or AI-mixed.
   README §4.2 and bead `hisim-cost-data-l07.7` (P3, open) say "for testing only, replace before
   scientific use". A second kind of AI involvement exists: the 10 `src_seai_*_2026` subsidy sources
   (kind `STATUTE`) are "AI-generated transcription ... not legally verified" (45 IE schemes,
   bead `hisim-economics-engine-cyc.2`, P1).
2. **AI-ness is not machine-readable.** It is visible only through the id `src_ai_estimates`, free
   text in `notes`/`citation`, and the row's `notes`. The kind is `EXPERT_ESTIMATE`, shared with 4
   human/engine estimates; the AI subsidy transcriptions are `STATUTE`.
3. **Sourcing is per row, not per field**, except 5 rows using `field_sources`
   (DE LT-radiator 2024, DE/IE EXTERIOR_DOOR 2026/2035). A row citing three sources does not say
   which field came from which.
4. **Missing data mostly refuses** (`CostDataError` → `UnresolvableSubjectsError`, run fails;
   RenoVisor exit 5), with a handful of silent zero/fallback paths listed in §2.4.
5. **RenoVisor's `result.json` carries no money at all** (step 10); the money is in
   `economics_result.json`, whose rows say `investment_origin` ∈ {reader_quote,
   included_in_reader_quote, request, cost_database} but not whether a `cost_database` price is
   sourced or AI. A frontend cannot tell today.
6. **The September Q8/Q9 decision is honoured only for the envelope *investment*.** A priced envelope
   measure takes its price from the request's cost block, but its service life, maintenance rate,
   fixed operation cost and embodied CO2 still come from the IE AI envelope rows
   (`context_resolution.py:313-391`, `renovisor/economics.py:2155-2177`).

## 1. Provenance today

### 1.1 The chain

| Step | Where | What it carries |
|---|---|---|
| Source registry | `hisim/cost_database/sources.json` (87), `hisim/subsidy_catalog/sources.json` (14) | id, citation, url, publication_year, retrieved, kind, notes |
| Validation | `sources.py:96-116` | mandatory id/citation/year/retrieved/kind; kind ∈ `SOURCE_KINDS` (`sources.py:62`); no url ⇒ notes required |
| Data row | `devices_<C>.json`, `energy_prices_<C>.json`, `escalation_defaults_<C>.json`, `co2_price_paths.json`, `allocation_DE_2024.json`, `tariffs/*.json` | `source_ids` (mandatory), optional `field_sources` |
| Ledger record | `provenance.py:62` `ParameterProvenance` | parameter path, value, origin, data_file, source_ids, detail; interned |
| Ledger guard | `provenance.py:106-126` | refuses a record whose origin requires sources and has none |
| Cash-flow entry | `timeline.py:783` `CashFlowEntry.provenance_ids` | ids into the ledger |
| Published | `cash_flow_timeline.csv` (ids per entry), `cost_provenance.json` (records, **source ids only, no kinds**), `cost_audit.json` (resolved sources with kind), HTML report "sources" table (`reporting/sections.py:300`) |
| Query | `results.py:768` `explain(value_path)`; `python -m hisim.economics explain` | union of the entries' records + resolved citations |

`ParameterOrigin` (`provenance.py:21-56`): DATABASE_ENTRY, CONFIG_OVERRIDE, REQUEST, SCENARIO_OVERLAY,
ENGINE_DEFAULT, SIMULATION_OUTPUT, IN_MEMORY_DEFINITION, LEGACY_MIGRATION_SHIM. The last four are
exempt from citing sources (`requires_sources`, `provenance.py:47`).

Recording sites (all `ledger.record` calls): `database.py:674,724` (DATABASE_ENTRY),
`context_resolution.py:337,570` + `evaluator.py:1041` (CONFIG_OVERRIDE), `energy.py:347` (REQUEST),
`energy.py:407,504` (SIMULATION_OUTPUT), `database.py:883` (SCENARIO_OVERLAY),
`subsidies/catalog.py:1182,1192` (DATABASE_ENTRY / IN_MEMORY_DEFINITION).
**ENGINE_DEFAULT is recorded nowhere** (0 call sites); LEGACY_MIGRATION_SHIM is load-only.

### 1.2 Where the chain breaks or ends without a citation

| Break | Location | Effect |
|---|---|---|
| Cash-flow entries built without `provenance_ids` | `calculators/co2.py:144` (CO2_DAMAGE), `actors.py:699,708` (MODERNIZATION_LEVY), `calculators/reserve.py:77` (REPLACEMENT_RESERVE), `calculators/financing_application.py:150,160,173,182` (LOAN_DISBURSEMENT, financing SUBSIDY, LOAN_INTEREST, LOAN_PRINCIPAL) | `explain` lists the entry with no parameters |
| Engine defaults never recorded | interest rate, horizon, general/investment escalation, CO2 damage cost 250 €/t, anyway threshold, `FALLBACK_SERVICE_LIFE_IN_YEARS = 20` (`context_resolution.py:40`) | `ProvenanceReport.discounting_parameters` (`provenance.py:224`) exists but nothing fills it |
| Escalation rates not in the ledger | `calculators/escalation.py` | rates from `escalation_defaults_*` (DE/AT `src_expert_engine_defaults`, IE `src_ai_estimates`) shape every escalated entry, uncited |
| CO2 price path not in the ledger | `energy.py:628-641` | ENERGY_CO2_PRICE entries cite the price row and the energy, not the path (DE `src_nehs_ets2`, AT `src_expert_engine_defaults`, IE `src_ai_estimates`) |
| Embodied CO2 not in the ledger | bead `hisim-mlpl` | carbon has no provenance at all |
| Raw lookups with no record | `context_resolution.py:423-431` (removal cost of replaced asset), `:505-523` (old entry's price/life for sunk cost and anyway credit) | values used without a record |
| Entry installation/planning cost unrecorded | `context_resolution.py:357-362` | taken from the entry without appending an id (all 0 today) |
| Override text instead of a citation | `context_resolution.py:337-344`: `source_ids=("inline:<override_source>",)` | the citation is a sentence, kind `INLINE` in reports |
| Request cost block's `source` dropped | `renovisor/economics.py:1135` defines `COST_SOURCE_KEY`, never read; the contract's `cost_band` makes `source` **required** | the materials team's citation never reaches the ledger; the ledger says "the request's measures[X].cost block, over <area origin>" |
| Staged document has no ids | `staged_document.py` (0 references to ledger/ids); `staged_cli.py:901` writes only `cost_provenance.json` beside it, no timeline | `economics_result.json` figures cannot be traced to records from the published files; its `explain_command` points at a stage directory, i.e. a single-state run, not the spliced plan `[unverified by running]` |
| LEGACY_MIGRATION_SHIM | `provenance.py:40` | archived results only; nothing emits it |
| IN_MEMORY_DEFINITION | `subsidies/catalog.py:1196` | Python-defined schemes (tests); never shipped data |

### 1.3 Source registry quality (`hisim/cost_database/sources.json`, 87 entries)

| Kind | Count | without url |
|---|---|---|
| MARKET_SURVEY | 48 | 0 |
| LITERATURE | 14 | 0 |
| STATUTE | 8 | 0 |
| PROJECT_DATA | 8 | 0 |
| EXPERT_ESTIMATE | 5 | 5 |
| MANUFACTURER | 3 | 0 |
| STANDARD | 1 | 1 |

Weak entries:
- **58** "Migrated 1:1 from configuration.py docstring citations; original retrieval date unknown"
  (`retrieved` = 2026-07-07, the migration date, not a real retrieval); **62** entries mention
  migration in total (src_capex_*/src_opex_*).
- **6** without url (the 5 EXPERT_ESTIMATE + 1 STANDARD).
- EXPERT_ESTIMATE: `src_ai_estimates` (AI), `src_tariff_synthetic_fixture_2024` (synthetic test
  tariff), `src_expert_migration` ("no idea, assumption" values of the legacy dicts),
  `src_expert_engine_defaults` (escalation + CO2 corridor), `src_capex_32` (a HiSim function).
- Publication years: 44 × 2024, 16 × 2025, 12 × 2026, the rest 2006–2023.
- `validate_all()` today: 0 errors, 0 warnings (no orphans; nothing older than 365 days — the 65
  entries retrieved 2026-07-07 turn stale on 2027-07-07).

Rows citing only weak sources (unknown retrieval, EXPERT_ESTIMATE or no url): devices DE 81/86,
AT 17/17, IE 62/64.

Subsidy registry (`hisim/subsidy_catalog/sources.json`): 14 entries, all `STATUTE`; 10 of them are
AI transcriptions (notes), 4 encoded from statute but "not yet legally reviewed" (README §4.2).

## 2. Missing costs

Countries: plain HiSim prices any country with a `devices_<C>.json` + `energy_prices_<C>.json`
(today DE, AT, IE). RenoVisor accepts `IE`, `NL`, `ES` (`renovisor/vocabulary.py:313`); ES is refused
at translation (no TABULA), so RenoVisor's priced countries are **IE (works) and NL (no data)**.
RenoVisor simulates year 2019 (`simulation.py:71`), so IE prices at basis year 2026 via the
earliest-year fallback with a warning (`evaluator.py:138`).

### 2.1 Device rows (`devices_<C>.json`; label = valid_from years and sourcing)

`mig` = migrated legacy row, `AI` = only `src_ai_estimates`, `mix` = AI + other sources, `src` = sourced.

| Asset class | DE | AT | IE | NL |
|---|---|---|---|---|
| HEAT_PUMP, GAS/OIL/PELLET/WOOD_CHIP_HEATER, DISTRICT_HEATING, BATTERY, PV, FLOORHEATING, RADIATOR, SPACE_HEATING/DHW/THERMAL_ENERGY_STORAGE, SOLAR_THERMAL, ELECTRICITY_METER, GAS_METER, EMS (16 classes) | 2024 mig, 2026 AI, 2035 AI | 2025 mig | 2026 AI, 2035 AI | missing |
| HYDROGEN_HEATER, ELECTRIC_HEATER | 2024 mig, 2026/2035 AI | **missing** | 2026/2035 AI | missing |
| HEAT_DISTRIBUTION_SYSTEM_LOW_TEMPERATURE_RADIATOR | 2024 src (7 sources, field_sources) | **missing** | **missing** | missing |
| ELECTROLYZER, TRANSFORMER_AND_RECTIFIER | 2024 mig only | **missing** | **missing** | missing |
| 10 insulation/window classes + AIR_SEALING + VENTILATION_SYSTEM (12) | 2026/2035 AI | **missing** | 2026/2035 AI | missing |
| EXTERIOR_DOOR | 2026/2035 mix (IWU 2015 + Destatis index + AI) | **missing** | 2026/2035 mix (contract measure costs + IWU + AI) | missing |

Within existing rows: `fixed_installation_cost_in_euro`, `planning_cost_in_euro` and
`removal_cost_in_euro` are **0 in all 167 rows** (stated zeros cited by the row's sources, never
flagged as gaps — labour/installation is either inside `specific_investment` or absent; the row
does not say which). `price_basis` is `AS_LEGACY` in all 167 (VAT status undocumented, bead
`hisim-cost-data-l07.4`). Service life is mandatory (>0) in every row. Embodied CO2 is 0 in
DE 15, AT 5, IE 10 rows.

Component classes the engine cannot price at all (`relevance.py`): 25 classes declare `PRICED`; 14 have
a facts source (adapter table `FactsExtractors.BY_CLASS_NAME` or own `get_cost_facts`); **11 have
none**: CarBattery, Car, CHP, SimpleCHP, FuelCell, HydrogenStorage, AdvancedElectrolyzer,
AirConditioner, SimpleAirConditioner, SimpleHeatSource, SimpleWaterStorage. Setup rule CB-09
(`setup_rules/components.py:480`) refuses them before the first timestep. Bead
`hisim-cost-data-l07.12` says "fourteen" (dated 2026-09-08). No CHP, FUEL_CELL, H2_STORAGE, CAR or
air-conditioner asset class has a row anywhere.

### 2.2 Core table: cost item × country → behaviour when missing

| Cost item | DE | AT | IE | NL (RenoVisor) | Behaviour when missing |
|---|---|---|---|---|---|
| Device price (investment) | present (AI from 2026) | 17 classes; 18 missing (see 2.1) | present except LT radiator, electrolyzer, transformer | no file | `missing_device_entry` `ResolutionProblem` (`evaluator.py:796`) → `UnresolvableSubjectsError` (a `CostDataError`) → always fails postprocessing (`postprocessing_main.py:241-257`), RenoVisor exit 5. Year before the earliest row: refused, but the price basis year itself falls back to the earliest device year with a warning |
| Device facts source | — | — | — | — | PRICED class without facts: CB-09 refusal before the run |
| Lifetime | in every row | in every row | in every row | — | row missing ⇒ as device price. RenoVisor translator alone uses the 20-year fallback for undated assets when the class/country has no row (`renovisor/economics.py:932-935`), reported in the mapping report and `service_life_origin: engine_fallback` |
| Maintenance rate, fixed operation | in every row (DE 6, IE 4 rows rate 0) | in every row | in every row | — | as device price |
| Installation / planning / removal (labour) | 0 everywhere | 0 everywhere | 0 everywhere | — | stated zero; a replaced asset with no row ⇒ removal cost **silently 0** (`context_resolution.py:427-431`) |
| Replaced asset sunk cost / anyway credit | | | | | no row and no `replacement_cost_override_in_euro` ⇒ refusal (`context_resolution.py:513-521`); with override ⇒ 20-year fallback life, unrecorded |
| Removed asset without successor | | | | | not booked at all (bead `hisim-tqkn`) |
| Embodied CO2 | in rows (some 0) | in rows | in rows | — | unpriced RenoVisor envelope measure ⇒ 0 kg by decision (hisim-hq4z) |
| Energy price | 9 carriers × 10 years (2018–2050; 2026+ AI) | 9 × {2025, 2040} | 9 × 2026, 8 × 2035 (feed-in 2035 absent ⇒ 2026 row carries on by design) | no file | carrier without any row: `missing_energy_price` (`evaluator.py:812-821`) ⇒ refusal; staged plan for a country with no price file: `StagedEvaluator.COUNTRY_MESSAGE` refusal (`staged.py:675,985`) |
| Escalation defaults | `src_expert_engine_defaults` | same | `src_ai_estimates` | no file | no file ⇒ `EconomicParameters` general rate (`database.py:595-601`), unrecorded; per-asset-class tables empty in all three ⇒ investment escalation = engine default (README §3.5) |
| CO2 price path | statute 2021–26 + ETS2 corridor (eu_shared, no source of its own) | `src_expert_engine_defaults` | `src_ai_estimates` | none | scenario ≠ "none" and no path ⇒ `CostDataError` (`database.py:579-592`) |
| Subsidies | 9 schemes, statute, not legally reviewed | 1 | 45 AI-transcribed, unverified | no catalogue | no catalogue ⇒ no support booked, subsidy rows "undetermined" with `NO_CATALOGUE_NOTE` (`staged_document.py`) — not a refusal |
| Allocation (landlord/tenant) | `allocation_DE_2024.json` | — | — | — | only DE ruleset `[unverified for other countries]` |
| Envelope measure price (RenoVisor) | n/a (RenoVisor does not accept DE) | n/a | request `cost` block, from `materials.yaml measure_costs` | same mechanism | no block ⇒ subject in the plan at investment 0, flagged `unpriced`, embodied CO2 0; `economics_result.json` then withholds every total the investment enters (null) and lists `unpriced_investment` (`staged_document.py:555-563`) |
| Kept envelope element renewal (RenoVisor) | | | | | always unpriced (`KEPT_ELEMENT_UNPRICED_NOTE`, `renovisor/economics.py:1188`) |
| Non-envelope request cost blocks (PV kWp band etc.) | | | | | accepted, not read; `not_implemented_yet.yaml` item `package.measures[].cost` (bead `hisim-5j3h`) |
| Hot-water cylinder lagging measure | | | | | unpriced by name (`renovisor/economics.py:547-553`) |
| LT radiator in a RenoVisor IE house | | | missing row | | **physics changed to dodge the gap**: simulated as floor heating (`translate.py:1914`, `not_implemented_yet.yaml:379`) |
| Legacy cost KPIs (`all_kpis.json`) | `configuration.py` tables | same | `PlaceholderCountryFactors` −1e9 sentinel (`configuration.py:696`) | same | intentional placeholder, noted only |

NL end to end: translation succeeds, the run's cost engine refuses; bead `hisim-wec7` (P2) records
it `[exit code 5 inferred from code, not run]`.

### 2.3 `materials.yaml` (vendored contract, the materials team's file)

- There is **no total-cost column** (the Q8/Q9 decision requested one). What exists:
  - `measure_costs`: 17 installed-price rows **for IE only** (€/m², `{min, max}`, `label`,
    `measures`, optional `materials`, **no source field**). They cover 10 of the 18 measure ids;
    missing for IE: basement_ceiling, basement_external, basement_internal,
    external_foundation, internal_thermal_plaster, room_in_roof, suspended_ground_floor,
    window_shading. No rows for NL/ES/DE/AT.
  - per material `cost_<ie|es|nl>_{min,max}_eur_m3`: material only, per m³; 29 materials;
    a cost exists for IE 16, ES 17, NL 6 (missing 13 / 12 / 23). Products carry `price_eur_m3`,
    `source`, `price_checked_on` (54 / 60 product rows).
- HiSim does not read any of these prices. The frontend copies `measure_costs` into the request's
  `cost` block; HiSim reads `min/max_in_euro_per_m2` and ignores the block's required `source`.

### 2.4 Silent defaults (no refusal, no record)

`removal_cost` 0 for a replaced asset without a row; installation/planning from the entry
unrecorded; 20-year fallback life on the override path; escalation from engine defaults when
the file lacks a country; RenoVisor envelope request band's best estimate = midpoint
(`renovisor/economics.py:2155-2160`).

### 2.5 Known gaps and earlier decisions (roadmap + beads)

| Item | Where | Status |
|---|---|---|
| Q8/Q9 "envelope priced from the materials database only; total-cost column owned by the materials team; HiSim estimates no envelope costs and does not use its 13 AI envelope entries for RenoVisor" | `roadmap/renovisor/challenges.md:323` | decided 2026-09-15; investment only (§0.6) |
| Q6/Q13: PIR etc., windows/doors blocked until rows exist, "no HiSim fallback rows" | `challenges.md` §9 | decided |
| R8: no plausible zero, absent fields say why | `renovisor/costs.py`, `provenance.py` | decided |
| AI estimates for testing, replace before scientific use | `cost_module_issues.md` #25, README §4.2, `hisim-cost-data-l07.7` (P3) | open |
| Escalation + CO2 paths EXPERT_ESTIMATE need review | Q2, `hisim-cost-data-l07.6` (P2) | open |
| IE escalation sourced instead of AI | `hisim-ie-escalation-sourced-ypgq` (P2) | open |
| Envelope embodied CO2 rough AI | `hisim-cost-data-l07.10` (P4) | open |
| VAT / price basis | `hisim-cost-data-l07.4` (P2) | open |
| 11 (bead: 14) unpriceable PRICED classes | `hisim-cost-data-l07.12` (P2) | open |
| NL has no cost database | `hisim-wec7` (P2) | open, decide ship data vs mark unpriced |
| Non-envelope request cost blocks | `hisim-5j3h` (P3) | blocked on renovisorissues #39 |
| Expert price override per m² | `hisim-n6sw` (P3) | blocked on renovisorissues #26 |
| Buffer price from data owner | `hisim-heat-pump-buffer-plan-7e58` (P2) | open (buffer priced from IE AI row: 9,192 € of 58,699 € in one plan) |
| Thermal-storage price law | `hisim-4wo2` (P2) | open |
| Solar thermal price incl. cylinder? | `hisim-solar-price-includes-cylinder-7a3c` (P2) | open |
| AI SEAI subsidy transcriptions | `hisim-economics-engine-cyc.2` (P1) | open |
| Embodied CO2 no provenance, field_sources unchecked | `hisim-mlpl` (P3) | open |
| Plausibility table with "checked by a person or marked as estimate" | `hisim-sankey-mpl-plausibility-table-b4d9` (P2) | open; precedent: an agent never writes a `checked` block |
| Legacy cost cut-over | `hisim-legacy-cost-cutover-7300` (P1) | open |
| CI coverage matrix | `tests/test_economics_data_and_integration.py:164` checks only HEAT_PUMP, PV, BATTERY, ELECTRICITY_METER × shipped countries and 3 carriers | the §9.6 "every class × country" promise is not enforced for the other 31 classes |

## 3. Uncertainty and plausibility

- Band syntax (README §3.1): a number (exact) or `{"min", "best_estimate", "max"}`; loader
  enforces order. Semantics: envelope of fully correlated cheap/expensive worlds, not a
  confidence interval (§4.1). Rates, lives and emission factors are exact in v1 (spec Q25),
  although AI rows band `maintenance_rate_per_year`. Band width says nothing about source quality.
- `plausibility_checks.json`: generous **output** ranges (effective carrier prices, EAC per m²,
  LCOH, maintenance/investment ratio, band width warning, reconciliation tolerance), one table for
  all countries, **no source ids**, report-only (WARN/FAIL panel). It does not judge inputs.
- Self-marking as estimate: only via source kind `EXPERT_ESTIMATE`. No row-level quality field,
  no per-field quality, no "AI" kind.
- Adding `AI_ESTIMATE` (or `AI_TRANSCRIPTION`) as a kind: one tuple entry
  (`sources.py:62`) — the loader rejects unknown kinds, nothing branches on kind (consumers only
  display it: `input_audit.py:192`, `reporting/sections.py:300`, `ProvenanceReport.to_json`). Both
  registries (cost and subsidy) use the same `SourceRegistry`. To change with it: README §3.6 kind
  list, `roadmap/cost_spec.md` §3.10 kind list (line 377), the 1 + 10 sources to re-kind, tests
  that pin kinds `[not enumerated]`. §9.6 CI (`validate_cost_database`) would need nothing unless a
  rule is added (e.g. "AI rows need a band", "AI rows need a dated generation record").
  `cost_provenance.json` does not carry kinds at all, so no consumer of it changes by itself.
- What an AI row cannot record today: the model, prompt/agent run, date of generation, the
  sources the agent read, per-field reasoning. The only place for it is `notes` (free text) and
  the registry entry's `citation`/`notes`. `field_sources` is the existing per-field mechanism
  (unchecked keys, `hisim-mlpl`).

## 4. What RenoVisor's result exposes about cost provenance

| File | Cost provenance today |
|---|---|
| `result.json` | no money (`renovisor/costs.py`: every cost field in `missing` with "the money is in economics_result.json"). KPIs carry Q21 `provenance` ∈ SIMULATED / MOCKED / PARTIAL (`vocabulary.py:326`) + `source` sentence. The operational-CO2 KPI is SIMULATED for a full year (`kpis.py:822-828`) although the IE emission factors come from `src_ai_estimates` rows (gas also IPCC) — PARTIAL's definition ("a real computation used at least one mocked or unreviewed input") would fit, it is not applied |
| `economics_result.json` (schema v13, `staged_document.py:391`, `economics_result.schema.json`) | per `by_subject` row: `investment_origin` (reader_quote / included_in_reader_quote / request / cost_database), `investment_source` (sentence), `service_life_origin` (request / cost_database / engine_fallback), `installation_year_origin`, `note`; top level `unpriced_investment`, `provenance.cost_provenance` (file name) and an `explain_command`. No source ids, no kinds, nothing for energy, maintenance, escalation, CO2, subsidy rows |
| `cost_provenance.json` beside it | flat ledger records with `source_ids`; no kinds, no citations; no mapping from document figures to records |
| `mapping_report.json` | notes for unpriced / fallback-life subjects |

Answer: **no** — a frontend can see "came from the cost database" vs "from the request/quote" for
the year-0 investment of a row, and which subjects are unpriced, but not whether a database figure
is sourced or AI-estimated, and nothing at all for energy/maintenance/CO2/subsidy figures. To find
out it would need `cost_provenance.json` + HiSim's `sources.json`, and it still could not map a
document figure to its records.

## 5. A per-value provenance/confidence rating (owner's new requirement)

### 5.1 Can it be derived from the ledger?

Mostly yes for figures built from cash-flow entries: a figure = filter/pivot/discount of entries
(`provenance.py` docstring, `results.py:768`), so its rating = an aggregate over the entries'
`provenance_ids` → records → origin + source ids → registry kinds. Measured on a real RenoVisor IE
run (`/home/noah/hisim/agent-tmp/lt0b24/out/run_mockup/results`, produced 2026-12-11 on an older
main) with `rating_prototype.py` (abs. discounted best estimate, entry-level classification):

| Perspective | AI only | AI + request (envelope) | no AI (sourced) | unrated (no ids) | other |
|---|---|---|---|---|---|
| brownfield_gross | 77.1 % (152 entries) | 11.5 % (26) | 11.3 % (20, Irish CEG feed-in) | 0 | — |
| macroeconomic | 83.0 % | 13.0 % | — | 4.0 % (20 CO2_DAMAGE) | — |
| owner_monthly | 50.6 % | 7.6 % | 7.4 % | 27.4 % (41 loan entries) | 7.0 % subsidies (ids resolve only against the subsidy registry; AI-transcribed but kind STATUTE) |

This shows both that the derivation works and that it fails today wherever §1.2's breaks are.

### 5.2 Mapping existing origins / kinds to rating categories

| Ledger content | Category it maps to | Machine-detectable today? |
|---|---|---|
| DATABASE_ENTRY citing only `src_ai_estimates` | AI-estimated | only by id |
| DATABASE_ENTRY citing AI + other ids (EXTERIOR_DOOR, IE/DE gas rows with IPCC) | mixed (record level); `field_sources` disambiguates the door's investment | partly |
| DATABASE_ENTRY citing MARKET_SURVEY/LITERATURE/STATUTE/STANDARD/MANUFACTURER/PROJECT_DATA | human-sourced (58 of them "retrieval date unknown") | yes (kind) |
| DATABASE_ENTRY citing `src_expert_migration`, `src_expert_engine_defaults`, `src_capex_32` | human estimate | only by id (same kind as AI) |
| `src_tariff_synthetic_fixture_2024` | synthetic / test | only by id |
| subsidy records citing `src_seai_*` | AI-transcribed, unverified | no (kind STATUTE, notes only) |
| CONFIG_OVERRIDE (request envelope band, reader quote, `override_source`) | request / user input; the request band's own source is dropped (§1.2) | yes (origin) |
| REQUEST (stated energy prices) | request / user input | yes |
| SCENARIO_OVERLAY | scenario assumption | yes |
| SIMULATION_OUTPUT | simulated quantity (neutral for money) | yes |
| ENGINE_DEFAULT | engine default | origin exists, never recorded |
| IN_MEMORY_DEFINITION, LEGACY_MIGRATION_SHIM | test / legacy | yes |
| no record | unrated | — |

### 5.3 What comes out "other"/unrated today, and why

- Entries with no ids: CO2_DAMAGE, MODERNIZATION_LEVY, REPLACEMENT_RESERVE, LOAN_DISBURSEMENT,
  financing SUBSIDY, LOAN_INTEREST, LOAN_PRINCIPAL (§1.2).
- Every escalated or discounted figure is rated without its escalation rates, interest rate,
  horizon and CO2 path (not in the ledger) — an NPV of AI prices escalated by an AI rate is rated
  only on the prices.
- Embodied-CO2 figures (no records), removal cost/sunk cost/anyway credit of replaced assets (raw
  lookups), installation/planning from entries.
- Figures not built from entries: delivered heat (LCOH denominator, from `port_energies`),
  payback year, warm-rent figures, `lifecycle_co2` masses `[not checked individually]`.
- `economics_result.json`: everything, because the document carries no ids and no timeline is
  written beside it; a rating has to be computed when the document is built, from the plan's
  in-memory timeline + ledger (`StagedResult.ledger`, `staged.py:464`).
- `result.json` KPIs: their `provenance` is set by hand per KPI in `kpis.py`, not derived from the
  ledger.
- Legacy KPIs in `all_kpis.json`: no provenance at all.

### 5.4 How "mixed" could be quantified (options the code allows)

| Option | How | Cost / caveat |
|---|---|---|
| A. Label set | union of categories over the value's records, e.g. `{"ai", "human_sourced", "request"}` + a derived headline (all-human / all-AI / mixed / unrated) | trivial; no share |
| B. Amount share | per entry pick the monetary driver record (price/investment), attribute the entry's |discounted amount| to its category, share = Σ category / Σ all (the prototype above) | cheap; needs a rule for entries whose amount multiplies several inputs (price × life × escalation); revenues/credits need abs or a separate sign rule |
| C. Field-weighted share | as B but split an entry's amount over all its non-simulation records equally or by field role | arbitrary weights |
| D. Sensitivity share | re-evaluate with AI inputs at their band ends (scenario overlays exist, `database.py:740`) and report how much of the value's band the AI inputs span | one extra evaluation per slot; the only option that measures influence rather than bookkeeping |

### 5.5 Where a rating would have to appear, and who consumes it

| Place | Change | Consumers touched |
|---|---|---|
| `sources.json` (both registries) | machine-readable category (new kind or a separate field) for AI estimates and AI transcriptions | loader, README §3.6, cost_spec §3.10, audit/report source tables |
| Data rows | optional per-field sourcing actually used (`field_sources`) for mixed rows; key validation (`hisim-mlpl`) | `database.py` loader, `validation.py` §9.6 |
| Ledger / `cost_provenance.json` | record carries resolved category (or kinds) and the missing records of §1.2 (ENGINE_DEFAULT, escalation, CO2 path, embodied CO2, raw lookups, request band source) | `ProvenanceLedger.from_json`, `serialization.read_results`, `explain` CLI, archived ledgers (back-compat) |
| `cash_flow_timeline.csv` | category per entry | serialization round trip, re-pricing, reports |
| `lifecycle_kpis.json` / `all_kpis.json` | `KpiEntry` (`kpi_structure.py:356`) has no provenance field | every KPI consumer and golden files |
| `lifecycle_report.html`, `cost_summary.md`, PNGs | rating column / colouring | `economics/reporting/*`, `report_prose.py` |
| `economics_result.json` + `economics_result.schema.json` | per row / total / energy / subsidy rating; schema bump past v13; validated before write | `staged_document.py`, backend + frontend, `roadmap/renovisor/implementation/step10/step13` specs; the schema is not yet in the interface bundle (`hisim/renovisor/interface/`, bead `…translator-epc.31`) |
| `result.json` | Q21 vocabulary SIMULATED/MOCKED/PARTIAL is a shared contract vocabulary (renovisorissues spec); extending it or adding a field is a contract change; capability document and `translation_map.html` render these rows (`CostSchema`, `KpiSchema`) | contract owner, backend, frontend, `tests/renovisor/test_capabilities.py`, `test_map.py` |
| Rust ports | `hisim-renovisor-rust-engine-4fhq.37/.43`: result.json and the economics result must equal Python's | every new field doubles in Rust |

## 6. Decisions the owner would have to take

1. **How AI is marked in the registry** — new kind `AI_ESTIMATE` (+ `AI_TRANSCRIPTION`) / keep
   `EXPERT_ESTIMATE` plus a separate `generated_by` field / id convention only. *One line: a kind is
   one tuple entry and the cleanest machine signal.*
2. **What an AI source record must contain** — model + date + agent run + sources read + per-field
   reasoning, in `sources.json` / a sidecar file per generation batch / row `notes`. *A sidecar keeps
   the registry flat.*
3. **Granularity of AI provenance** — per row (today) / per field via mandatory `field_sources` for
   mixed rows. *Per field is needed for "mixed" to mean anything inside one row.*
4. **The 128 + 34 existing AI rows** — re-kind as AI and keep / regenerate under the new procedure /
   delete where sourced data exists. *They are already the de-facto data of IE and DE 2026+.*
5. **Precedence** — sourced row > AI row by year (`valid_from_year` lookup can't express it) / a
   priority field / one row per class with per-field sources. *Today the newest row wins regardless
   of sourcing (DE 2026 AI rows supersede DE 2024 sourced/migrated rows).*
6. **Envelope** — AI rows fill envelope investment for RenoVisor where `materials.yaml` has no
   price (reverses Q8/Q9) / only for life, maintenance, embodied CO2 (today's de-facto state) / never.
   Plus: read the request band's `source` into the ledger (yes/no).
7. **NL (and later ES)** — generate AI rows so NL prices / keep refusing / mark unpriced (`hisim-wec7`).
8. **Labour/installation/planning/removal** — keep stated zeros / AI-fill them / require rows to state
   "included in specific_investment".
9. **Unrecorded inputs** — record ENGINE_DEFAULT, escalation, CO2 path, interest/horizon, embodied CO2,
   raw lookups, financing entries in the ledger (prerequisite for any honest rating) / rate them
   "other".
10. **Rating categories** — e.g. human_sourced / human_estimate / ai_estimate / ai_transcribed /
    request / engine_default / simulation / unrated; and whether weak human sources (unknown
    retrieval date) get their own class.
11. **"Mixed" metric** — label set (A) / amount share (B) / sensitivity share (D). *B is cheap and
    already prototyped; D measures influence.*
12. **Where it is published** — ledger + timeline only / also KPIs / also `economics_result.json` /
    also `result.json` (contract change with the renovisorissues owners; Rust twins follow).
13. **Gate** — AI-rated values allowed in RenoVisor production output / allowed with a flag / refused
    above a share threshold. *The existing PARTIAL definition would already flag the IE CO2 KPI.*
14. **Review state** — whether a person can promote an AI row to "reviewed" (precedent:
    `hisim-sankey-mpl-plausibility-table-b4d9`, "an agent never writes a checked block").

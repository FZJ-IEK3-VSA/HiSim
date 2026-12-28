# Cost module implementation — open issues and decisions to clarify

Open items are tracked in beads since 2026-09-20 (`br ready`); the ids below point at them. This file is no longer maintained as a list.

Running log of ambiguities found while implementing `roadmap/cost_spec.md`. Items marked **DECIDED (provisional)**
were resolved with a documented default to keep the implementation moving; they should be reviewed.

## Spec open questions (§11) — provisional defaults taken in code

- **Q1 (nominal vs real rates)**: implemented nominal as documented default (interest 3 %, general escalation 2 %).
- **Q2 (default escalation rates / CO2 paths)**: `escalation_defaults_DE.json` ships with a small, → hisim-cost-data-l07.6
  clearly-labeled EXPERT_ESTIMATE table (electricity 2 %, gas 3 %, oil 3 %, others 2 %); the
  per-asset-class investment escalation table ships **empty** per the spec proposal. CO2 price paths
  for DE encode nEHS 2024–2026 fixed prices and an ETS2 corridor estimate from 2027 — values are
  EXPERT_ESTIMATE and need team review against sources [33]–[35].
- **Q4 (replacement timing)**: end-of-year convention everywhere, as proposed.
- **Q5 (gross vs net storage)**: device entries migrated from `configuration.py` carry → hisim-cost-data-l07.4
  `vat_rate: 0.19` (DE) / `0.20` (AT) and are stored **as-is** from the legacy dicts. The legacy
  numbers' VAT status is *undocumented* — parity requires using them unchanged, so the migrated
  entries are flagged `"price_basis": "AS_LEGACY"` and the gross-up for FINANCIAL accounting is a
  no-op for them. Needs a data-review PR to reclassify each entry as net and set true VAT handling.
- **Q6 (anyway-cost threshold)**: default 2 years, credit on by default, gross figures always reported.
- **Q10 (EEG feed-in)**: fixed nominal for 20 years from install (escalation 0.0 default).
- **Q14 (strictness rollout)**: `strict_cost_completeness` defaults to warning; tests/CI use strict=True.
- **Q15 (capacity-field convention)**: dataclass field metadata `field(metadata={"capacity": True})`.
- **Q16 (spot series)**: no licensed EPEX data shipped; a synthetic reference profile generator is
  provided for tests plus a documented CSV loader for user-supplied series.
- **Q17 (spread escalation)**: defaults to the carrier escalation rate.
- **Q18 (default counterfactual)**: tariff counterfactual is always computed when a DYNAMIC contract is
  active; behavioral counterfactual is a second run (not automated).
- **Q19 (§14a depth)**: grid-fee discount as tariff data only; no dimming simulation requirement.
- **Q21 (cube explosion)**: warn > 1 000 scenarios, error > 100 000.
- **Q25 (bands beyond money)**: service lives and emission factors stay exact in v1. → hisim-economics-engine-cyc.20
- **Q27 (source granularity)**: per-entry `source_ids` mandatory, per-field `field_sources` optional.
- **Q28 (registry scope)**: one `sources.json` per directory (cost_database and subsidy_catalog).
- **Q30 (subsidy overlays)**: data overlays on subsidy catalog entries are accepted by the schema and
  re-run scheme selection per scenario.

## New issues found during implementation

1. **Legacy capex dict has meter "maintenance rates" > 1 — RESOLVED in cost database** (2026-12-12,
   bead `hisim-cost-data-l07.1`; legacy `configuration.py` unchanged until cutover): DE/2024 had
   `ELECTRICITY_METER: 2.4` and `GAS_METER: 1.8`, i.e. 240 %/180 % of investment per year, encoding absolute fees as
   rates. The two `devices_DE.json` rows now carry 240 EUR/a and 360 EUR/a in
   `fixed_operation_cost_in_euro_per_year` with rate 0; `configuration.py` stays unchanged until the cutover
   (owner, 2026-12-10). A DE 2024 gas twin (reproduce: `tests/test_economics_meter_fees.py`) keeps its total
   equivalent annual cost of 4,050.64 EUR/a and its total NPV of 60,263.32 EUR: the 10,636.02 EUR `MAINTENANCE` NPV
   becomes a 10,636.02 EUR `FIXED_OPERATION` NPV. Both categories escalate with the general price rate and fold into
   the same "Maintenance & operation" display group, so system KPIs, the plausibility ratio, grouped charts and
   `cost_parity_report.csv` (which compares only investment and investment for the simulated period) do not move. The
   raw category tables, cash-flow detail table, `component_costs.csv`, `cash_flow_timeline.csv`, `staged_document`
   `by_subject[].fixed_operation_in_euro` (schema version 13) and the ledger heatmap expose the `FIXED_OPERATION`
   booking separately. The German rented allocation is a deliberate, visible KPI delta: `MAINTENANCE` is 50 %
   apportionable to the tenant while `FIXED_OPERATION` is fully the tenant's, so in the checked gas twin landlord EAC
   moves 353.62 -> -3.84 EUR/a and tenant EAC 3,697.02 -> 4,054.48 EUR/a; actor-scoped KPIs, statements, payer pivots
   and PNGs move accordingly. For AT (`devices_AT.json`), `ELECTRICITY_METER@2025` (0.2 on 111 EUR = 22.20 EUR/a vs
   comment "assume 20 EUR per month") is contradicted by ~10x, while `GAS_METER@2025` (0.15 on 222 EUR = 33.30 EUR/a vs
   comment "assume around 30 EUR per year") matches in magnitude but is still booked as a maintenance rate; both are
   tracked in `hisim-cost-data-l07.19`. The opt-in `DE_DYNAMIC_SYNTHETIC_2024` 140 EUR/a standing-charge overlap
   question is tracked in `hisim-cost-data-l07.20`.
2. **Legacy `ENERGY_MANAGEMENT_SYSTEM` investment comment says "EUR/kW" but the key is absolute EUR** → hisim-cost-data-l07.2
   (`investment_costs_in_euro: 3500`). Migrated as absolute (per_unit = null); needs review.
3. **`opex_techno_economic_parameters` mixes carriers and units (DE/2018 diesel typo — RESOLVED**, 2026-12-12,
   bead `hisim-cost-data-l07.3`): oil is quoted in €/l, pellets in €/t, and DE/2018 diesel was `128.90` €/l — the
   Statista source's 128.9 ct/l read as euros. `configuration.py` now states `1.2890` €/l and
   `energy_prices_DE.json` states `0.13153061224489796` €/kWh (at 9.8 kWh/l), with the price row's note naming the
   published 128.9 ct/l. The mixed native units of the legacy table remain for → hisim-legacy-cost-cutover-7300.
4. **VAT status of legacy prices unknown** (see Q5 above): all migrated energy prices and device → hisim-cost-data-l07.4
   costs are treated as household-final prices; `tax_and_levy_share` is only filled where a source
   exists, otherwise 0 with an EXPERT_ESTIMATE source — macroeconomic results for migrated data are
   therefore approximate until the data review.
5. **`EconomicParameters` on `SimulationParameters`**: `SimulationParameters` has a custom → hisim-economics-engine-cyc.10
   `__init__` and its JSONWizard field list does not include e.g. `country`. To stay strictly
   additive (identical `*.simulation.json` round-trips), `economic_parameters` is a plain attribute
   (default None) set via keyword arg or `set_economic_parameters()`, **not** a dataclass field. A
   follow-up decision is needed on how `*.simulation.json` should carry it (spec Q3 proposes
   serializing it there — that changes the JSON schema of simulation files).
6. **New namespaced lifecycle KPIs are written to `lifecycle_kpis.json`**, not merged into → hisim-economics-engine-cyc.11
   `all_kpis.json`, so the legacy KPI JSON stays byte-identical during the parallel phase. The spec
   (§7.3) is ambiguous on whether new names should already appear in the existing KPI collection;
   merging them in is a one-line change at cutover.
7. **`KpiEntry` gains optional `value_min`/`value_max` fields (spec §7.3)**. dataclass-wizard emits → hisim-economics-engine-cyc.11
   `null` for unset optional fields, so `all_kpis.json` gains two null keys per entry. This is the
   one visible (backward-compatible) change to a legacy artifact; if the JSON golden parity check
   diffs byte-wise it must be re-baselined once.
8. **Meter identification during the parallel phase**: the compatibility adapter maps the known → hisim-economics-engine-cyc.8
   meter classes (`ElectricityMeter`, `GasMeter`, `FuelMeter`, `HeatingMeter`) to carriers by class
   name to avoid importing component modules (import cycles). District/EMS-as-meter setups are not
   yet covered by the adapter and fall back to a postprocessing warning listing unbilled carriers.
9. **Peak billing intervals**: `BillingDeterminants` peaks are computed from the meter's power → hisim-economics-engine-cyc.12
   series in postprocessing; if `seconds_per_timestep` does not divide the billing interval the
   pre-check fails per spec §8.4. For setups with 3600 s timesteps and 15-min intervals this means
   capacity tariffs simply cannot be billed — acceptable? (Spec says fail; implemented as fail.)
10. **CO2KostAufG tier table and modernization levy parameters** are shipped as data → hisim-cost-data-l07.8
    (`allocation_DE_2024.json`) with values per §559/§559e BGB and CO2KostAufG as of 2024 — the spec
    itself requires a legal review pass before release (§10 Phase 5).
11. **BEG EM catalog values** (`subsidy_catalog/DE.json`): base 30 %, speed bonus 20 %, income bonus → hisim-cost-data-l07.9
    30 % (income ≤ 40 000 €), efficiency bonus 5 %, combined cap 70 %, eligible-cost cap
    30 000 € first unit / 15 000 € units 2–6 / 8 000 € further; §35c EStG 20 % over 3 years
    (7/7/6 %) mutually exclusive with BEG. Encoded from the Richtlinie as of 2024 — needs legal
    verification, as the spec demands.
12. **Building envelope measures (Q7) — IMPLEMENTED** (2026-07-07, user-approved design; → hisim-economics-engine-cyc.7, hisim-cost-data-l07.10, hisim-cost-data-l07.11, hisim-renovisor-translator-epc.24
    taxonomy refined 2026-08-18 per review round 3): thirteen `ComponentType`s — ten insulation/
    window measures following the renovation measure database element by element
    (WALL_EXTERNAL_INSULATION, WALL_INTERNAL_INSULATION, ROOF_INSULATION_BETWEEN_JOISTS,
    ROOF_INSULATION_OVER_JOISTS, WARM_ROOF_INSULATION, TOP_CEILING_UPPER_INSULATION,
    BASEMENT_CEILING_BOTTOM_INSULATION, BASEMENT_WALLS_INTERNAL_INSULATION,
    GROUND_EXTERNAL_INSULATION, WINDOWS_TRIPLE_GLAZED) plus EXTERIOR_DOOR, AIR_SEALING and
    VENTILATION_SYSTEM — with AI-estimate entries for DE/IE 2026/2035, BEG EM envelope schemes
    (15 % + 5 % iSFP, U-value conditions) plus the `building.has_renovation_roadmap` question (iSFP in the German catalog; renamed 2026-08-18 per PR-3 review), and three
    engine mechanics (see README §3.2b).
    Decisions taken:
    - **(a)** `energy_related_cost_share` implemented as the coupled-cost (Ohnehin-Kosten)
      mechanism but **shipped as 1.0 everywhere** — user-acknowledged as "a bit of a hack, but
      good enough to start"; the credit logic is tested via scenario overlays and activates the
      moment reviewed shares land in the data.
    - **(b)** Granularity: the thirteen fine classes are authoritative; RenoVisor's three envelope
      MVP types (roof/wall/floor + windows) are temporary and need to be mapped onto the finer
      classes when the translator adopts the cost engine (extends issue #13).
    - **(c)** Envelope anyway-cost threshold ~5 a, implemented as the per-entry
      `anyway_threshold_years_override` (devices keep the 2 a default).
    Additional evaluator change worth knowing: the replaced-asset check now runs *before* the
    same-class "kept" match, so like-for-like measures (new windows replacing old windows) are
    charged as investments when the register declares `replaced_by_asset_classes` — previously
    they would have been silently treated as kept.
    Still open: BEG's 60 kEUR-with-iSFP eligible-cost cap cannot be expressed (caps are not
    conditional on context fields yet; shipped cap is the 30 kEUR base), and envelope embodied
    CO2 values are rough per-m2 AI estimates.
13. **RenoVisor integration**: engine-side APIs (perspectives, existing assets, question list, → hisim-renovisor-translator-epc.24
    economic parameters) are implemented and additive optional request fields are documented, but
    wiring them through the RenoVisor translation layer (`hisim/renovisor/`, v1 `mapping.py` since replaced by `registry.py` and the step-4 bindings) was deferred to keep the translator stable —
    the translator has its own spec/test suite and should adopt the cost engine in its own PR.
    (See §10 Phase 3: "RenoVisor request schema gains ... additive, optional fields".)
14. **Attribution view (Q7b)** is implemented per-component as each consumer's kWh share of the
    carrier total, sourced from `get_component_kpi_entries()` consumption KPIs where available.
    Components without consumption KPIs simply don't appear in the attribution view.
15. **Simulated-period fraction**: simulations shorter than a year are annualized by linear → hisim-economics-engine-cyc.13
    extrapolation with a warning (spec §3.6 rule 5). Simulations *longer* than a year are
    refused: `SimulationParameters` accepts only a window within one calendar year, with or without
    costs. The setup rule `CB-15` (before the first timestep) and the engine (after the run, or when
    it is called on its own) refuse more than 366 days with costs as well.
16. **Dynamic-tariff in-simulation cost integration** (§8.4) is implemented in postprocessing from → hisim-economics-engine-cyc.14
    the meter power series and the contract's spot series (native resolution). The optional
    `simulated_cost_in_euro` hand-off from a meter that already integrated cost during simulation
    is honored when present, but no meter currently computes it.
17. **`TariffProvider` component** publishes price signals per timestep; the price *forecast* → hisim-economics-engine-cyc.14
    publication to `SingletonSimRepository` mirrors what `generic_price_signal.py` does today
    (24 h horizon). Whether MPC should consume the new provider already in the parallel phase is a
    control-side decision (spec keeps EMS work out of scope).
18. **Heating meter / district heating carrier mapping**: `HeatingMeter` maps to DISTRICT_HEATING. → hisim-economics-engine-cyc.8
    Setups that use `HeatingMeter` for contracting-style heat delivery may need a different carrier;
    flagged in the adapter with a warning.
19. **Hydrogen price key**: legacy opex dict prices "green hydrogen gas" per kWh; the EnergyCarrier
    enum has HYDROGEN. Migrated as HYDROGEN with the legacy value; the name difference is recorded
    in the entry notes.
20a. **Latent legacy bug — battery capex size**: `advanced_battery_bslib.get_cost_capex` computes → hisim-economics-engine-cyc.9
    `size_of_energy_system = config.custom_battery_capacity_generic_in_kilowatt_hour * 1e-3`,
    i.e. it prices a 10 kWh battery as 0.01 kWh. The adapter declares the physically correct
    kWh size, so the parity report will show a deliberate, explained discrepancy for batteries
    (spec §9.7: legacy bugs are documented, not silently reproduced). Decision needed at
    cutover whether the legacy KPI keeps the bug until Phase 7. (Referenced in code as issue #21.)

21. **Energy-price field names vs native units — RESOLVED** (2026-08-18, PR-2 review): all
    shipped liter/ton quotes were converted to true €/kWh using the engine's own
    `energy_content_of` resolution (PhysicsConfig heating values), so the `*_per_kwh` field
    names read literally in the data. The as-published native quote and the heating value used
    are recorded in each converted row's `notes`. Engine output is unchanged — the same
    division previously happened at resolution. The conversion machinery (`in_euro_per_kwh`,
    `converted_from`) stays for user-supplied files that quote natively.

22. **`scenario_cube.csv` and `scenario_evaluation`**: the export is written in the long format → hisim-economics-engine-cyc.22
    the spec prescribes so the existing `scenario_evaluation` aggregation can consume it, but no
    ingestion code was added on the `scenario_evaluation` side (that module aggregates across
    runs and should adopt the cube in its own PR — spec §4.6 "which this layer feeds, not
    replaces").

24. **Emission-factor units in migrated pellet/wood-chip price entries**: the legacy dicts price → hisim-cost-data-l07.5
    pellets/wood chips per ton but state their emission factors per kWh; the migration kept both
    as-is, so for these two carriers the engine multiplies tons by a per-kWh factor —
    understating CO2 by a factor of a few thousand. The new AI-estimate entries (2026/2035)
    carry per-ton factors (pellets ~175 kg/t, wood chips ~80 kg/t); the migrated pre-2026
    entries should be corrected in the same data-review PR as issue #21.

25. **AI-estimate data for DE and IE, 2026 and 2035** (added 2026-07-07 for testing): all device → hisim-cost-data-l07.7
    classes and carriers have entries under source id `src_ai_estimates` ("AI Estimates",
    kind EXPERT_ESTIMATE) with real min/best_estimate/max bands. Deliberate modeling differences vs the
    migrated legacy entries, all of which exercise engine features the legacy data cannot:
    - fossil carriers carry `co2_price_exposure = 1.0` with working prices **excluding** the
      explicit CO2 price (legacy entries embed it, exposure 0) — so 2026+ basis years price
      carbon via `co2_price_paths.json`, including the new IE carbon-tax/ETS2 path;
    - electricity/gas/district/hydrogen entries have non-zero **standing charges** and gas a
      grid exit fee;
    - meter entries put the metering fee into `fixed_operation_cost_in_euro_per_year` instead
      of the bogus legacy >1 "maintenance rates" (fixes issue #1 for the new years);
    - `tax_and_levy_share` is filled with rough estimates so the macroeconomic view does
      something meaningful.
    All values are placeholders to be replaced by reviewed sources; the bands are honest
    guesses of market spreads, not survey data. Ireland has **no subsidy catalog yet** (SEAI
    grants would be the natural content); the retired legacy flat shim fields were removed in
    `hisim-orsv`, so `*_net` currently matches `*_gross` until an Irish subsidy catalog ships.

26. **Report layer (LIFECYCLE_COST_REPORT, added 2026-07-07)**: `reporting.py` + → hisim-economics-engine-cyc.23
    `report_plots.py` write `cost_summary.md`, `lifecycle_report.html` and five PNGs; the flag
    implies COMPUTE_LIFECYCLE_COSTS. Plausibility thresholds live in
    `cost_database/plausibility_checks.json` (deliberately generous — they catch unit mix-ups,
    not modelling disagreements; tighten as experience accumulates). Two notes:
    - **`UncertainValue.__sub__` semantics changed** while building the comparison view:
      slot-wise deltas can legitimately invert ordering when the subtrahend's band is wider
      (dropping a very uncertain gas bill), so the delta band is now the *envelope* of the
      three slot deltas — "minimum" reads "best-case delta", not "LOW-world delta". The
      warm-rent-neutrality flags keep their meaning ("neutral even in the worst case").
    - The HTML uses native SVG `<title>` tooltips instead of a JS hover layer — a deliberate
      trade for a dependency-free file that renders from any archived result directory.

27. **Config-mutation contamination found in a real run and fixed by ordering** (2026-07-07,
    full-year `household_heatpump_building_sizer` end-to-end): with the lifecycle engine
    running *after* COMPUTE_CAPEX, the legacy `get_cost_capex` had already written its computed
    values into the component configs (`overwrite_config_values_with_new_capex_values`), so
    adopted components' `get_cost_facts()` picked them up as "overrides" — the new engine
    inherited the legacy battery unit bug and the parity report showed vacuous zero deltas.
    Exactly the §10.0-rule-4 hazard the spec warns about. Fix: the engine now runs **before**
    the legacy opex/capex blocks (pristine configs), and the parity report is written in a
    second postprocessing step after them (`write_parity_from_stored_inputs`, reading the
    pre-captured `economic_inputs.json`). The parity report immediately became meaningful:
    Battery legacy 12.16 EUR vs new 12,159.42 EUR — the documented #20a discrepancy, now
    visible in every shadow run. Note for RenoVisor/building_sizer flows: config cost fields
    set *before* the simulation remain legitimate overrides; only post-hoc mutation is
    excluded by this ordering.

28. **EconomicContext + the economic clock** (2026-07-07): system setups can now attach an → hisim-economics-engine-cyc.16
    `EconomicContext` (existing assets, subsidy context, envelope measures, technical
    attributes per subject, tenancy data, scenario set) via
    `SimulationParameters.set_economic_context()`; the bridge merges it and the full
    perspective bundle/subsidy engine/scenario cube activate. Worked example:
    `system_setups/economic_example/`. **Semantic change**: subsidy scheme validity, the
    CO2-price-path anchor and existing-asset ages now follow the **price basis year** (the
    economic "today") instead of the possibly historical weather year — a 2021 weather year
    with 2026 economics previously found no valid 2024+ schemes. Reports gained: uncertainty
    band on the cumulative-NPV chart, actor-split section (6b), scenario tornado (9).
    Open question: should `WEATHER_YEAR != PRICE_BASIS_YEAR` emit an advisory note in the
    report header (currently only visible in the parameters line)?

29. **Report coverage pass + Ireland example** (2026-07-07): after a spec-coverage review, → hisim-economics-engine-cyc.14
    the report gained CO2 section 4b (§3.8 was previously unvisualized), the sources-used
    table (§3.10), category/subject/perspective/payer/investment/delta result tables, the
    loan amortization chart (§4.4), the subsidy composition bars + awards table (with a
    flat-shim note for countries without a catalog), the robustness summary (§4.6) and the
    KPI table section (§7.3); the `report` CLI accepts `--scenarios`. Second worked example:
    `economic_example_ireland_gas_to_heatpump.py` (two simulations, gas-kept reference vs.
    heat-pump variant, IE economics — result: −26.5 kEUR NPV, payback 5/6/7 a).
    Remaining known non-covered spec outputs (deliberate): the §8.5 dynamic-tariff
    decomposition (volume/flexibility/capacity) has no report section because no shipped
    example runs a dynamic contract yet (the synthetic contract exists; a meter-side
    cost-integration example is control-side work, issues #16/#17), and the parity report
    stays a CSV-only artifact (it is transition tooling, not a result).

30. **Actor-scoped timeline charts fixed** (2026-07-07, user-reported): `LifecycleCostResult.
    timeline` holds the FULL allocated timeline (all payers — needed for the zero-sum
    invariant and payer pivots), but the report's timeline charts (annual flows, cumulative
    NPV, loan chart, year-1 bill, PNG) plotted it unfiltered, so the tenant view showed the
    landlord's investment and the cumulative-NPV endpoint contradicted its own label. Fix:
    `scope_payer` on the result + `scoped_timeline()`; all presentation-of-"this
    perspective's flows" consumers filter by it (the actor-split payer table deliberately
    keeps the full timeline). The tables/KPIs were always correct — only the charts lied.
    Regression test: tenant chart must not contain investment flows.

31. **Per-component chart redesigned as diverging stacks** (2026-07-07, user-reported): the
    §7.4 chart previously stacked the *absolute values* of all display groups, so credits
    (residual value, subsidies, feed-in, anyway credit) were drawn as if they were costs —
    the bar showed gross activity Σ|group| and the net-NPV whisker therefore always ended
    "inside" it. Redesign (HTML SVG + PNG): costs stack right of a zero line, credits left,
    whisker + dot mark the net NPV band on the same signed axis (`net = costs - credits` is
    now visible geometry). Immediately made the envelope economics readable: wall insulation
    nets -6.5 kEUR [-26.9 | +14.5] in the German example because residual value + anyway
    credit outweigh the investment in the optimistic world. Regression test pins that
    residual-value segments render on the credit side with negative tooltips.

32. **Year-2 "residual value" drop in the German example explained + detail table added** → hisim-economics-engine-cyc.15, hisim-cost-data-l07.11
    (2026-07-07, user-reported): the spike is 58 kEUR of ANYWAY_COST_CREDIT — the example's
    old wall/windows/top-ceiling (1988/1993/1988) have exactly 2 years of life left at the
    2026 price basis, so §4.1 books the avoided like-for-like renovation at year 2. Correct
    behavior, but presented misleadingly: the display group was labeled just "Residual
    value" (now "Residual value & anyway credit"), and there was no way to attribute a
    timeline spike without opening the CSV. Section 3 now carries a **cash-flow detail
    table** (year x subject x category with bands, discounted values and year subtotals) per
    perspective. Two modelling notes this surfaced: (a) with the interim
    `energy_related_cost_share = 1.0`, a like-for-like envelope credit equals nearly the
    full measure cost — the "vs doing nothing" frame is only as honest as that share (user
    decision (a), issue #12); (b) the anyway credit is currently booked in *gross* views
    too, while spec §4.1 ties it to the *differential comparison* — worth a review whether
    `*_gross` perspectives should exclude it (the credit is separately reported either way).

33. **Wood chips / pellets per-ton prices**: energy prices for pellets/wood chips are stored per
    ton in the legacy dicts; converted to €/kWh at migration using the heating values from
    `PhysicsConfig` (pellets 5.0 kWh/kg — LHV 11.7 GJ/m3 at 650 kg/m3; wood chips 4.33 kWh/kg — LHV
    15.6 GJ/t fresh mass at 15 % water content per the UBA factsheet, 4.18 GJ per bulk m3 at 268 kg/m3, the
    share-weighted bulk density of the factsheet's typical German mix).
    The conversion factors are recorded in the entry notes and the provenance ledger. Until
    hisim-cost-data-l07.15 the wood chip figure had been read as 15.6 GJ/m3 (17.3 kWh/kg), and every wood
    chip row was divided by 17333 kWh/t instead of 4333 kWh/t.

34. **PRICED components with no facts source (2026-09-08, stack part 8/8 review)**: fourteen → hisim-cost-data-l07.12
    component classes declare `cost_relevance = CostRelevance.PRICED` while nothing can produce
    `ComponentCostFacts` for them — no `get_cost_facts()` of their own and no entry in
    `adapter.FactsExtractors.BY_CLASS_NAME`. Each of them therefore fails
    `Simulator.check_cost_declarations` before the first timestep of any run that asks for
    lifecycle costs, and would fail the postprocessing D7 check if it got that far. Closing one
    means two things, not one: a `devices_<COUNTRY>.json` row with real sources in `sources.json`
    for the device type it is priced against, **and** an adapter entry (or a hook) that maps its
    config to that asset class and a size. Grouped by the device type the cost database lacks:

    - **CHP** — `advanced_fuel_cell.CHP`, `generic_chp.SimpleCHP`. No CHP device type exists at
      all. This is the reason `system_setups/dynamic_components.py` fails fast under all options:
      it wires two CHPs, and the run is refused before the first timestep.
    - **Fuel cell / reversible SOC** — `generic_fuel_cell.FuelCell`, ~~`generic_rsoc.Rsoc`~~ (the
      reversible cell moved to `obsolete/components/` under component sweep decision D-25 on
      2026-09-11, so only the fuel cell is left to close here).
    - **Electrolyzers other than the one migrated** — `generic_electrolyzer.GenericElectrolyzer`,
      `generic_electrolyzer_and_h2_storage.AdvancedElectrolyzer`. The `ELECTROLYZER` device type
      now exists (migrated from the proposed legacy rows, see below), so these two need an adapter
      entry each — but only after someone checks that their configs state a rating in kW and that
      an industrial PEM price is the right one for them.
    - **Hydrogen storage** — `generic_hydrogen_storage.GenericHydrogenStorage`,
      `generic_electrolyzer_and_h2_storage.HydrogenStorage`. No hydrogen-storage device type.
    - **Mobility** — `generic_car.Car`, `advanced_ev_battery_bslib.CarBattery`. No car or
      car-battery device type; the stationary `BATTERY` entry is not a vehicle pack.
    - **Wind** — `generic_windturbine.Windturbine`. No wind device type.
    - **Air conditioning** — `air_conditioner.AirConditioner`,
      `simple_air_conditioner.SimpleAirConditioner`. No air-conditioner device type.
    - **`simple_heat_source.SimpleHeatSource`** — a case of its own. Its config declares its own
      `investment_costs_in_euro`, `lifetime_in_years` and `device_co2_footprint_in_kg`, so it needs
      no database row; what it lacks is an *asset class*, because `SimpleHeatSourceType` says how
      the source behaves (constant power / constant temperature / brine) and never which fuel it
      burns. Nothing in the config maps it unambiguously to one priced heater type, so it was
      deliberately left without an adapter entry rather than mapped by guess.

    A class scan finds a fifteenth, `simple_water_storage.SimpleWaterStorage`, which is not in the
    list because it is an abstract base that is never instantiated — both of its concrete subclasses (`SimpleHotWaterStorage`,
    `SimpleDHWStorage`) have adapter entries — and `generic_heat_pump.GenericHeatPump`,
    `generic_electrolyzer_h2.Electrolyzer` and `transformer_rectifier.Transformer` were closed in
    this PR (the heat pump by a hook, because its config carries no size at all; the other two by
    adapter entries against the `ELECTROLYZER` and `TRANSFORMER_AND_RECTIFIER` rows migrated from
    the *proposed, unreviewed* legacy table — see their `notes` in `devices_DE.json`).

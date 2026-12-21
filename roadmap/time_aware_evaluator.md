# Design note: a time-aware evaluator that prices staged plans without splicing

**Status:** design note for Phase D of epic `hisim-economics-engine-cyc.24`; it records a
recommendation for owner-decision bead `hisim-economics-engine-cyc.24.13` and takes no owner
decision itself. No code, schema or golden is changed by this note.

**Bead:** `hisim-economics-engine-cyc.24.12` (this note); implementation, if the owner accepts the
recommendation, is `hisim-economics-engine-cyc.24.14`.

This note cites committed files and symbols, not line numbers. The five E-spec §1.3 invariants are
cited through their committed transcription in
`roadmap/renovisor/implementation/step10_staged_economics.md` §2.

## 1. Problem and scope

Today `StagedEvaluator` (`hisim/economics/staged.py`) prices a staged plan in two layers. First,
`StagedEvaluator.evaluate` evaluates every stage independently over the whole horizon with
`EconomicEvaluator`, building a `per_stage` result for each stage and merging earlier purchases into
later stages' registers through `_staged_inputs`. It then takes those independent timelines apart and
reconstructs one plan timeline in the splice: `StagedCategories` classifies entries, `_StageCharges`
carries the re-dating and escalation factors, and `_splice` / `_assemble` assemble the final entries.
The splice has to recompute engine mechanisms after the fact:

- replacements are re-dated and re-priced into their stage's year by `_spliced_entry`,
  `_stage_start_entry`, `_replacement_entry`, `_StageCharges`, and `_booked_price_levels`;
- residual values are recomputed from the plan's last installation of each subject by
  `_residual_entries`, because no single stage's evaluation saw the plan's whole installation history;
- the operating-view replacement reserve is re-levelized from the re-dated replacement schedule by
  `_staged_reserve_flows` (using `calculators.reserve.replacement_reserve_amount`);
- later-stage and per-kWh subsidies are repositioned and rebased by `_later_subsidy_entry`,
  `OperationalRebasing.awards` and `OperationalRebasing.rebasing`
  (`hisim/economics/staged_operational.py`), and `_leaving_years`;
- stage loans are rebuilt on the plan timeline by `_stage_loan`;
- CO2 accounting is composed across stages by `_splice_co2`;
- the discounted-heat denominator is recomputed across active stages by `_equivalent_annual_heat`;
- the plan's `LifecycleCostResult` is hand-built by `_aggregate` instead of being the ordinary output
  of `EconomicEvaluator.evaluate`.

That is a second implementation of investment dating, residual valuation, reserve levelization,
CO2 accounting, subsidy timing, financing and aggregation. Every rule the ordinary evaluator gains
has to be mirrored in the splice, and a mismatch appears only when a staged plan exercises it. The
staged oracle tests show the size of the surface that has to stay in agreement.

**Scope of this note.** Replace the splice with a time-aware core evaluator: one ordinary evaluation
path in which a plan is one horizon timeline whose subjects and billing records carry their active
years. A normal, unstaged evaluation is the one-stage plan, not a separate path. This is a design
note only: implementation is the separate bead `hisim-economics-engine-cyc.24.14`, after the owner
answers `hisim-economics-engine-cyc.24.13`.

## 2. Proposed time-aware evaluator

### 2.1 One horizon timeline and one evaluator path

`EconomicEvaluator.build_timeline` builds one `CashFlowTimeline` for the whole horizon from the
`EvaluationInputs`, and `EconomicEvaluator.evaluate` allocates, discounts and aggregates that
timeline through `calculators.aggregation.aggregate_timeline`. The time-aware model keeps that
single path:

- an `EvaluationInputs` describes a plan over one horizon; stage metadata says which behaviour is
  active in which plan years;
- each cost subject occurrence has an installation date and an active interval; each billing
  determinant has an active interval;
- the existing calculators read those intervals and emit each flow once, in the years the
  occurrence is active;
- a normal evaluation is simply the one-stage input: one stage active for the whole horizon, with
  the existing subject and billing records unchanged.

There is no second "time-aware engine" beside `EconomicEvaluator`: the plan and the plain evaluation
are the same code path with different active intervals. Consequently the five E-spec §1.3 invariants
are properties of the input model and the single evaluator, not formulas maintained in a splice.

### 2.2 Subject occurrences and installation dating

Each subject occurrence carries its installation year and its active interval. The installation year
is a calendar year, with an `InstallationYearOrigin` (the existing enum in `hisim/economics/facts.py`, extended with
a plan-aware origin if needed) or the existing default rule when absent. The active interval is
expressed in plan years, a half-open interval `[from_year, until_year)`, with `until_year` absent
meaning through the horizon. A replacement, removal or re-installation of the same subject name is a
new occurrence starting when the old one ends; stage 0's baseline inventory keeps its real
installation year and is not re-dated as a stage purchase.

The existing brownfield machinery does the investment arithmetic once over that single timeline:

- `ExistingAsset`, `ExistingAssetRegister` and `InstallationYearOrigin` (`hisim/economics/facts.py`) describe the
  house inventory and any earlier purchase bound to a subject;
- `InvestmentDating.replacement_years` and `InvestmentDating.residual_fraction`, with
  `build_investment_schedule` (`hisim/economics/calculators/investment.py`), schedule the year-0 purchase and
  removal, every replacement and the residual value from the occurrence's own installation year;
  `resolve_replaced_asset` (`hisim/economics/calculators/context_resolution.py`) computes a replaced asset's sunk
  cost and anyway-cost credit;
- a stage purchase is installed at `plan_year_zero + stage.from_year`; `plan_year_zero` remains
  `StagedEvaluator.plan_year_zero`: `plan_start_year` when stated, else `price_basis_year`, and a
  plan stating neither is refused with `StagedEvaluationError` (`YEAR_ZERO_MESSAGE`). The stages'
  simulation/weather year dates nothing.

Once subject occurrences carry install years and active intervals, `ExistingAsset.stated_age_in_years`
and the iterative register merge in `_staged_inputs` are no longer needed. The engine sees the
installation year directly on the plan timeline and derives age, first replacement, write-off age
and residual once. The existing special rules remain, now as properties of occurrence identity:

- a subject of size zero (`ComponentCostFacts.size == 0`, `is_not_installed`) enters no register and
  is not aged;
- `IncrementSubjects`, `own_register_entry`, `share_of_energy_sold`, and the bound register entry
  (`ExistingAsset.subject`) preserve increment semantics: an increment is a new purchase of its own
  size, ages on its own bound entry beside its base, leaves when its base is replaced, shrunk or
  removed without a residual of its own, and carries its share of sold energy for per-kWh payments;
- a subject whose asset class is newly declared replaced is bought whole even at the same or a
  smaller size; earlier-purchase replacement is written off at its own age;
- the plan keeps the **full-cost method**: `book_anyway_credit=False` for the plan, so it books no
  anyway-cost credit. The plan's staged reference is evaluated with `book_anyway_credit=False` as
  well; only a standalone `EconomicEvaluator` keeps its credit, and the modernization-levy basis
  still accounts for that credit.

### 2.3 Active-year billing determinants

`BillingDeterminants` (`hisim/economics/facts.py`) gains the years in which it is active, as a half-open plan-year
interval (or an equivalent explicit set of active years). An absent interval means the whole
horizon, which is the current file format and an ordinary one-stage evaluation.

Energy, tariff, CO2-price and modernization-levy flows are emitted once by the ordinary energy and
tariff calculators over the years the billing determinant is active. A kept stage whose
`BillingDeterminants` values are unchanged extends an active interval; any stage whose
`BillingDeterminants` values differ ends the old interval and starts a new billing determinant
occurrence active from that stage's `from_year`, whether or not equipment is replaced, so the old
flow stops and the new flow begins in that year. A carrier or subject active in no horizon year
emits no flow. This removes the need for
`StagedCategories` and the active-year filtering inside `_splice`: active years are inputs to the
calculators, not a post-processing filter on finished timelines.

### 2.4 Subsidies per stage year

There is one subsidy catalogue for the plan, or `subsidy_mode: NONE` when none exists (every
`subsidies[]` row then stays `undetermined`, as today through `StagedEvaluator.priced_under` and
`catalog_id`). Subsidy eligibility, stacking and award year are judged once, at the subject
occurrence's decision/installation year, against that one catalogue:

- package/stacking conditions see the purchases made in the same stage occurrence, not a
  heterogeneous mixture of stages;
- tax-credit instalments start at the award year and are dropped when they fall past the horizon;
- per-kWh operational payments run over the subject's active years and stop when the installation
  leaves the house; pieces of an enlarged subject are paid on their `share_of_energy_sold`;
- fixed grants and caps are valued on the cost booked in the stage year, including the existing
  reader's-quote rules.

The subsidy application calculator (`hisim/economics/calculators/subsidy_application.py`) and the subsidy solver
perform this once for each occurrence. `_later_subsidy_entry`, `OperationalRebasing`,
`_leaving_years` and the staging-only `subsidy_scale` corrections do not
survive as separate mechanisms.

### 2.5 All mechanisms run once

The plan timeline is built once, so every mechanism runs once:

- investment schedule and replacements: `build_investment_schedule` / `InvestmentDating`
  (`hisim/economics/calculators/investment.py`);
- replacement reserve under `OPERATING_ONLY`: `replacement_reserve_amount` /
  `build_replacement_reserve_entries` (`hisim/economics/calculators/reserve.py`), levelized once over the plan's own
  replacement flows;
- CO2 accounting: `hisim/economics/calculators/co2.py`, with operational emissions following active years and
  embodied emissions following the dated installations;
- discounted heat denominator: computed once from the delivered heat of the state active in each year
  (the port-based useful heat that `EvaluationInputs.annual_heat_demand` annualizes, read from that
  state's `port_energies`), then passed to `aggregate_timeline` as `annual_heat_demand_in_kwh`;
- financing: `hisim/economics/calculators/financing_application.py` and `hisim/economics/financing.py` schedule each loan on the
  plan timeline from its borrowing year;
- aggregation: `aggregate_timeline` (`hisim/economics/calculators/aggregation.py`), called by the ordinary
  `EconomicEvaluator.evaluate`, produces the plan's `LifecycleCostResult`. `_aggregate` is deleted;
  its output is the ordinary evaluation result.

### 2.6 Mapping the old splice helpers to the single mechanisms

| Old splice-only code | Replaced by the time-aware model |
|---|---|
| `StagedEvaluator.evaluate`'s per-stage evaluation loop, `_staged_inputs`, `_inventory`, `_charged_subjects`, `_carried_over_subjects`, `_newly_replaced_classes`, `_subject_lives` | One plan input with subject occurrences, active intervals and install years; `ExistingAssetRegister` and `build_investment_schedule` age the plan directly. |
| `StagedCategories`, `_active_by_year`, `_splice`, `_assemble`, `_SplicedTimeline` | One `EconomicEvaluator.build_timeline` timeline over the horizon; active years are input intervals, not a classification pass. |
| `_StageCharges`, `_stage_charges`, `_booked_price_levels`, `_stage_start_shares`, `_spliced_entry`, `_stage_start_entry`, `_replacement_entry`, `_subject_lives` | The engine dates each occurrence at `plan_year_zero + from_year`, escalates from the plan's price basis / year 0 using `hisim/economics/calculators/escalation.py`, and calls `build_investment_schedule` once. `_booked_price_levels` disappears because the engine books the purchase at its own dated cost. |
| `_residual_entries` | `build_investment_schedule` and `InvestmentDating.residual_fraction` write down the plan's last installation once. |
| `_staged_reserve_flows` | `replacement_reserve_amount` / `build_replacement_reserve_entries` levelize the plan's own replacement flows once. |
| `_later_subsidy_entry`, `OperationalRebasing` (`hisim/economics/staged_operational.py`), `_leaving_years`, staging-only `subsidy_scale` | `hisim/economics/calculators/subsidy_application.py` and the subsidy solver evaluate each occurrence at its award/install year, bounded by its active years and `share_of_energy_sold`. |
| `_stage_loan` | `hisim/economics/calculators/financing_application.py` / `hisim/economics/financing.py` schedule the loan once on the plan timeline. |
| `_splice_co2`, `_equivalent_annual_heat`, `_aggregate` | `hisim/economics/calculators/co2.py` once, one discounted heat denominator from active-year heat, and ordinary `EconomicEvaluator.evaluate` / `aggregate_timeline` producing one `LifecycleCostResult`. |

## 3. Input model

### 3.1 Per-subject records

A plan cost subject is an occurrence with:

- **identity** sufficient to distinguish a replacement or re-installation of the same subject name
  from the kept original, and to preserve the existing row name and provenance identity used by
  `hisim/economics/staged_document.py` and the timeline;
- **installation year** as a calendar year, plus `installation_year_origin` (existing
  `InstallationYearOrigin` or a plan-aware origin). Absent means today's rule. A stage purchase is
  dated `plan_year_zero + stage.from_year`; baseline inventory keeps its own stated year;
- **active interval** in plan years, half-open, so an occurrence stops contributing when replaced,
  removed or shrunk, and the new occurrence begins in that same year;
- facts for the occurrence: `ComponentCostFacts` and `SubjectCostFacts` fields, including
  `IncrementSubjects` naming, `own_register_entry`, the bound register entry, and
  `share_of_energy_sold`.

`IncrementSubjects` semantics are unchanged: an enlarged kept subject is represented as the original
unit plus one increment occurrence per enlargement (`<subject>#increment_stage<k>`), so the database
prices the increment as a new unit of its size and the unit it enlarges keeps its own schedule. A
replaced asset class is bought whole rather than as an increment.

### 3.2 Per-stage billing and active years

Every `BillingDeterminants` record carries the years in which it is active, as a half-open interval
or equivalent active-year set relative to plan year 0. A stage that keeps a subject with unchanged
`BillingDeterminants` values extends its interval; any stage whose `BillingDeterminants` values
differ ends the old interval and starts a new determinant occurrence active from that stage's
`from_year`, whether or not a subject or carrier installation is replaced. The ordinary calculators
emit energy, tariff, feed-in, CO2-price and levy flows only for active years, so a stage that never
starts emits no plan flow and a changed determinant changes the flow at its own year. Billing
records without the new field are active for the whole horizon.

### 3.3 Register ageing and plan year zero

The baseline inventory (`existing_assets`) keeps each asset's real installation year and origin. It
is not re-dated to plan year 0; stage 0's own charges are not purchases the plan makes. Stage
purchases are dated `plan_year_zero + stage.from_year`, where `plan_year_zero` is `plan_start_year`
if stated, else `price_basis_year`; a plan stating neither is refused rather than using a weather
year. `StagedEvaluator.plan_year_zero` remains the single implementation of that resolution.

With one occurrence per installation, `ExistingAsset.stated_age_in_years` is unnecessary: age is
derived once from the installation year against the plan horizon, and replacement, residual and
write-off dates follow from that. The existing edge rules remain part of the model: size-zero
subjects enter no register, increment leaves age on their own bound entries and leave with their
base, replaced asset classes are bought whole even at the same or smaller size, and the plan keeps
the full-cost method (`book_anyway_credit=False`) while the modernization-levy basis still accounts
for the avoided cost.

### 3.4 Subsidies per stage year

The plan uses one catalogue for the whole plan. Eligibility, stacking and award year are decided at
the occurrence's installation/decision year against that catalogue; with no catalogue every row is
`undetermined` and the plan runs with `NONE`, never a silent zero. Package/stacking applies to
purchases in the same stage occurrence. Tax-credit instalments start at the award year and stop at
the horizon; operational per-kWh payments follow active years and stop when the installation leaves;
caps and fixed grants are valued on the booked cost in the stage year; pieces of an enlarged subject
are paid on their `share_of_energy_sold`.

### 3.5 Price basis per stage

There is one plan-wide `price_basis_year`, not one price level per stage. `hisim/economics/staged_cli.py` continues
to read each stage's basis year through `stage_fact` and to refuse disagreement through
`agreed_across_stages` (`STAGE_PRICE_BASIS_YEAR_MISMATCH_CODE`; country disagreement stays
`STAGE_COUNTRY_MISMATCH_CODE`). Database prices are read at that basis year, and each purchase or
flow is escalated from the price basis / plan year 0 to its own year with the existing escalation
rules (`hisim/economics/calculators/escalation.py`, asset-class and carrier rates). This is what `_booked_price_levels`
currently simulates inside the splice; with the engine dating the purchase itself, the booking level
is simply the escalated cost in the purchase year, so that helper disappears.

Reader's quotes remain what they are today: nominal amounts for the quoted stage, not escalated, and
the quoted purchase prices the quoted measure's main subject while its other subjects are priced at
zero for that purchase. Quotes stay outside the stage-level escalation and subsidy-cap arithmetic in
the existing way.

## 4. What changes in `EvaluationInputs` and `economic_inputs.json`

The changes are additive and optional on `EvaluationInputs` (`hisim/economics/evaluator.py`) and in
the serialization round-trip (`hisim/economics/serialization.py`):

- plan-stage metadata: the stage boundaries in plan years and labels (and the optional job id
  already carried by `Stage`), enough to identify stages without a separate per-stage evaluation.
  Measures stay where they are defined (the mapping report's stage record) rather than becoming
  economic assumptions;
- per subject occurrence: installation year, installation-year origin, identity and active interval;
- per billing determinant: active years or the equivalent half-open interval;
- the existing `existing_assets` field keeps its distinction: `null` is greenfield, `[]` is
  brownfield, and neither may collapse into the other;
- old files without these keys load as one stage active for the whole horizon, with absent install
  years and origins following today's rules, and evaluate bit-identically to today.

The round-trip is updated in `inputs_to_json` / `inputs_from_json`, `facts_to_json` /
`facts_from_json`, `billing_to_json` / `billing_from_json`, `asset_to_json` / `asset_from_json`, and
`write_inputs`. A `schema_version` on the serialized inputs is coordinated with Phase B bead
`hisim-economics-engine-cyc.24.8` (declarative serialization models, one codec and a schema
version), so this design does not add a competing hand-written codec. `SerializationFileNames`
keeps `country` and `price_basis_year` written beside the payload as today. No economic assumptions
(prices, escalation rates, subsidy catalogues, perspectives or financing terms) enter
`economic_inputs.json`; the new fields are extract/plan structure only.

## 5. E-spec §1.3 invariants that carry over

`roadmap/renovisor/implementation/step10_staged_economics.md` §2 transcribes the five invariants
from E-spec §1.3. All five carry over unchanged, and the time-aware model must prove them:

1. **One-stage plan equals plain evaluation, entry for entry.** A one-stage plan produces the same
   entries as `EconomicEvaluator(..., book_anyway_credit=False)` on that stage: same order, same
   years, same amounts and same provenance ids, not merely the same totals.
2. **A stage that never starts leaves the baseline alone.** Two stages at year 0 and `T + 1` equal
   the baseline alone (the second stage is inactive throughout the horizon).
3. **Moving a stage later changes no flow before it.** Moving a stage from `a` to `b > a` changes no
   flow in any year before `a`.
4. **Payer NPVs sum to system NPV per slot.** The payer breakdown sums to the system NPV in every
   uncertainty slot.
5. **Every breakdown sums to its total per slot.** Every `by_group` / `by_subject` (and the other
   breakdown stacks) sums to its total per slot to the cent.

The existing plan invariants also remain, not to be lost while removing the splice:

- **Plan year zero:** `StagedEvaluator.plan_year_zero` resolves `plan_start_year` first, else
  `price_basis_year`; a plan stating neither is refused (`StagedEvaluationError`,
  `YEAR_ZERO_MESSAGE`); stage weather/simulation years date nothing.
- **Full-cost method:** the plan and its staged reference both book no anyway-cost credit
  (`book_anyway_credit=False`); only a standalone `EconomicEvaluator` keeps its credit, and the
  modernization-levy basis still accounts for it.
- **One shared provenance ledger:** reference, every stage view and the plan resolve every timeline
  id through the one `ProvenanceLedger` (`StagedResult.ledger`), and a repeated database price is
  one interned record.
- **Document reconciliations:** `hisim/economics/staged_document.py` still enforces its schema validation, band
  ordering, subsidy reconciliation, measure rows and the investment-by-stage sum; breakdown stack
  sums are asserted by the staged oracle tests (`tests/economics/test_staged_document.py`). It still
  publishes `reference`, `plan`, `per_stage`-derived decisions, stage rows,
  `active_stage_by_year`, `lives_by_stage` and `investment_overrides` with the same meaning.

## 6. Recommendation and answer to the owner question

For owner-decision bead `hisim-economics-engine-cyc.24.13`, this note recommends **replacing the
splice with the time-aware evaluator**, after the oracle tests are frozen and the dual-run
comparison in §7 has shown entry-for-entry and field-for-field agreement. This is a recommendation,
not a recorded decision; the owner takes the decision in `hisim-economics-engine-cyc.24.13`.

**Benefits:**

- one mechanism each for investment dating, residual value, replacement reserve, CO2, discounted
  heat, subsidies, financing and aggregation, instead of a second implementation spliced over
  per-stage results;
- a normal evaluation is the one-stage plan, so the two paths cannot drift apart;
- deletion of the splice-only helpers and the 1,400-line `StagedEvaluator` machinery (subject to
  keeping the small public facade and result fields), making `hisim/economics/staged.py` much
  smaller and easier to maintain;
- no hand-built `LifecycleCostResult` and no after-the-fact re-dating of entries;
- active years and installation years become explicit input semantics, which also makes future
  evaluator changes single-place changes.

**Costs and risks:**

- input schema evolution and backward-compatible serialization, coupled to Phase B bead
  `hisim-economics-engine-cyc.24.8`; old files must load as one-stage whole-horizon plans and
  evaluate bit-identically;
- more explicit interval semantics for same-year supersession, replacements, shrunk/removed subjects
  and increments, all of which the oracle tests already exercise;
- `hisim/economics/staged_document.py` depends on `StagedResult` fields `reference`, `plan`, `per_stage`, `stages`,
  `charged_subjects_by_stage`, `active_stage_by_year`, `stage_by_entry`, `lives_by_stage`,
  `investment_overrides` and `energy_echo`, as well as its provenance ids and stage attribution;
  these must keep their public meaning through compatibility views or be migrated with the document
  consumers;
- `hisim/economics/staged_cli.py` calls `StagedEvaluator.evaluate` and `charged_subjects`;
  `hisim/economics/staged_document.py` calls `StagedEvaluator.priced_under`; tests exercise `catalog_id`, use
  `StagedEvaluator.split_increments`, and import `IncrementSubjects` and `InvestmentOverride` from
  the module;
- `StagedResult`'s public accessors (`stage_of_year`, `stage_of_timeline_entry`,
  `stage_of_subject`, `subsidy_scale`, `purchase_stage`, `quote_of`, `investment_origin` and
  `life_of`) and its `ledger` property also keep their meaning for callers and tests;
- temporary dual-run comparison cost and the risk of a subtle change in quote, increment, subsidy or
  ordering behavior, mitigated by keeping the staged behaviour oracle tests untouched.

## 7. Migration path

The behaviour oracle stays untouched for the whole migration:

- `tests/economics/test_staged*.py` (`test_staged.py`, `test_staged_cli.py`,
  `test_staged_document.py`, `test_staged_increments.py`, `test_staged_later_subsidies.py`,
  `test_staged_parameters.py`), except the direct splice-internal tests listed below;
- `tests/renovisor/test_staged_economics.py`;
- the safety net `tests/test_economics_report_goldens.py` and
  `tests/test_economics_invariants*.py` (`test_economics_invariants.py`,
  `test_economics_invariants_allocation.py`, `test_economics_invariants_conservation.py`,
  `test_economics_invariants_rules.py`).

A few unit tests reach directly into the splice helpers that phase 4 deletes:
`tests/economics/test_staged.py` calls `_charged_subjects` and `_staged_inputs`;
`tests/economics/test_loan_basis.py` imports `_StageCharges` and calls `_stage_loan`; and
`tests/economics/test_staged_operational.py` tests `OperationalRebasing` on its own. These tests are
migrated to the time-aware core in phase 4 before the helpers are removed; no end-to-end staged,
document or CLI oracle test changes.

The implementation in `hisim-economics-engine-cyc.24.14` proceeds in four phases:

1. **Load old inputs as one-stage plans.** Add the optional fields and defaults so an existing
   `economic_inputs.json` becomes a one-stage plan active over the whole horizon, and a normal
   evaluation is the same one-stage path. No result changes.
2. **Dual-run the splice and the time-aware path.** Compare both on the oracle plans per timeline
   entry (order, year, category, subject, amount bands, provenance ids) and per result field
   (totals, breakdowns, CO2, subsidies, financing, heat cost). Every mismatch is a failure, not a
   tolerance; the dual run exists only until the migration is proven.
3. **Switch the entry points and consumers.** Move `StagedEvaluator.evaluate`, `hisim/economics/staged_cli.py` and
   `hisim/economics/staged_document.py` onto the time-aware result while preserving the public `StagedResult`
   fields and accessors (`stage_of_year`, `stage_of_timeline_entry`, `stage_of_subject`,
   `subsidy_scale`, `purchase_stage`, `quote_of`, `investment_origin`, `life_of`, `ledger`) and the
   document's fields and reconciliations. Compatibility projections are derived from the plan's
   occurrence and stage metadata rather than by re-splicing.
4. **Delete splice-only code and fields.** Remove the splice helpers, old fields and dual-run code
   only after migrating the direct helper tests named above to the time-aware core and while the
   safety net, the staged behaviour oracle tests and the document tests pass. The future
   implementation must keep `cost_summary.md` and `lifecycle_report.html` unchanged and needs no
   golden re-blessing for this refactor.

### Beads

| Bead | Role |
|---|---|
| `hisim-economics-engine-cyc.24.12` | This design note (docs only). |
| `hisim-economics-engine-cyc.24.13` | Owner decision: accept or reject replacing the splice; this note feeds it. |
| `hisim-economics-engine-cyc.24.14` | Implement the time-aware evaluator and migrate the staged entry points after the decision. |
| `hisim-economics-engine-cyc.24.8` | Phase B serialization and schema-version coordination for the additive input fields. |
| `hisim-economics-engine-cyc.24.9` | Phase B staged parameter reader; keep stage parameter handling compatible. |
| `hisim-economics-engine-cyc.24.10` | Phase D calculator orchestration; the time-aware build timeline uses that order. |

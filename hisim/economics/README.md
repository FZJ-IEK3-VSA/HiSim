# `hisim.economics` — the lifecycle cost engine

This package is the only place where HiSim computes the costs and emissions of a simulated house. The RenoVisor
translator (`hisim.renovisor`) hands it the price and the embodied CO2 of the insulation a plan adds.
It computes **lifecycle costs over a configurable horizon** (default 20 years, annuity method
per VDI 2067-1 / DIN EN 15459-1) from three kinds of inputs: *facts* declared by components
(what am I, how big), *energy flows* measured by the meters (what crossed the system boundary),
and *versioned data files* (prices, lifetimes, subsidy schemes). Everything else — discounting,
replacements, subsidies, actor splits, uncertainty bands — happens in one central engine.

The full specification lives in **`roadmap/cost_spec.md`**; every provisional decision
and every legacy bug found during implementation is tracked in **`roadmap/cost_module_issues.md`**.
Section references like "§3.9" below point into the spec.

---

## 1. Overview

### 1.1 What it computes

For one simulated building variant the engine produces, per **perspective**:

| Output | Meaning |
|---|---|
| Net present cost (NPV) | All cash flows over the horizon, discounted to year 0 |
| Equivalent annual cost | NPV × annuity factor — the headline KPI |
| NPV by category / component / payer | Pivots of the same timeline |
| Per-component breakdowns | For stacked-bar frontends; sum exactly to the totals |
| Nominal annual cost series | The liquidity view ("euros out of pocket per year") |
| Monthly cost year 1 | Liquidity / affordability figure |
| Lifecycle CO2 | Embodied + operational, undiscounted, parallel to money |
| Subsidy decision audit trail | Which schemes applied, which caps bound, what was rejected and why |

Every monetary figure is a **(minimum, best_estimate, maximum) triplet** (`UncertainValue`, §3.9):
the engine evaluates three coherent worlds (LOW = everything comes in cheap, HIGH = everything
expensive) in one pass, so every published number carries a defensible band. The bounds are
*envelopes*, not statistical quantiles.

### 1.2 The pipeline

```
Components ──get_cost_facts()──▶ ComponentCostFacts   (asset class, size, overrides — NO prices)
Meters ──metered_exchanges()────▶ BillingDeterminants (kWh bought/sold, electricity peaks)
                                        │
   cost_database/*.json ───────────────▶│◀─────────── subsidy_catalog/*.json
   EconomicParameters ─────────────────▶│◀─────────── ExistingAssetRegister (brownfield)
                                        ▼
                              EconomicEvaluator (pure function)
                                        │
                      one canonical CashFlowTimeline per perspective
                     (year × category × subject × payer, all amounts banded)
                                        │
        ┌───────────────┬───────────────┼──────────────────┐
        ▼               ▼               ▼                  ▼
  LifecycleCostResult  exports    provenance ledger   cost audit
  (typed, in memory)   (JSON/CSV) (explain any value) (one table)
```

Principles (§3.1): components declare, the engine computes; energy is billed only at carrier
boundaries (no double counting by construction); every perspective/KPI is a filter or pivot of
one canonical timeline; the evaluator is a pure function; no unsourced numbers.

### 1.3 Perspectives (§4, §7.1)

A perspective is a named combination of five dimensions: installation context
(GREENFIELD / BROWNFIELD / STATUS_QUO / OPERATING_ONLY), actor scope (SYSTEM /
OWNER_OCCUPIER / LANDLORD / TENANT), subsidy mode (NONE / FULL / ONLY / EXCLUDE),
financing (cash or an annuity loan), and accounting (FINANCIAL / MACROECONOMIC).
The default bundle (`cost_database/perspectives_default.json`) evaluates nine of them;
greenfield rows are skipped automatically when an existing-asset register is present and
vice versa.

### 1.4 The only source of costs

Every cost and emission figure of a run comes from this engine; `all_kpis.json` holds no costs and no emissions.
The engine runs when `PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS` is set, or one of the two options that add
files to it (`LIFECYCLE_COST_REPORT`, `LIFECYCLE_COST_AUDIT_HEATMAP`), and writes:

`lifecycle_costs.json`, `component_costs.json/.csv`, `cash_flow_timeline.csv`,
`lifecycle_kpis.json`, `cost_audit.csv/.json`, `economic_inputs.json`,
`cost_provenance.json`. The ledger heatmap `cost_audit_timeline_heatmap.png` is opt-in
(`PostProcessingOptions.LIFECYCLE_COST_AUDIT_HEATMAP`).

### 1.5 How to run it

```python
# In a system setup / test:
my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_LIFECYCLE_COSTS)

# Additionally write the human-readable reports (implies the computation):
# cost_summary.md, lifecycle_report.html (plausibility panel + charts along the
# calculation chain) and the matplotlib PNG set listed in section 2:
my_simulation_parameters.post_processing_options.append(PostProcessingOptions.LIFECYCLE_COST_REPORT)

# Additionally draw the year x category ledger heatmap beside cost_audit.csv (implies the
# computation; the only option besides the report that needs matplotlib):
my_simulation_parameters.post_processing_options.append(PostProcessingOptions.LIFECYCLE_COST_AUDIT_HEATMAP)

# Optionally attach parameters (otherwise defaults with the simulation's country apply):
from hisim.economics import EconomicParameters
my_simulation_parameters.set_economic_parameters(EconomicParameters(interest_rate=0.03))
```

```bash
# Re-price stored results without re-simulating (§4.6):
# --audit-heatmap also draws cost_audit_timeline_heatmap.png:
python -m hisim.economics evaluate <results_dir> [--scenarios scenarios.json] [--audit-heatmap]

# Trace any result value back to its sources (§3.10):
python -m hisim.economics explain <results_dir> --value "brownfield_net/equivalent_annual_cost_in_euro"

# Data-file CI checks (§9.6):
python -m hisim.economics validate

# Human-readable report for stored results; --compare adds the variant comparison
# (delta waterfall by subject, discounted payback curve, warm-rent change):
python -m hisim.economics report <results_dir> [--compare <reference_results_dir>]

# Price a renovation plan spread over several years out of finished jobs (E-spec §6):
python -m hisim.economics staged --stage <dir0>:0:baseline --stage <dir1>:3:"stage 2" \
    --parameters economics.json --out results/economics_result.json
```

`staged` writes `cost_provenance.json` beside `--out`: the one provenance ledger the reference,
every stage and the spliced plan recorded into, in an ordinary run's format under the plan's
perspective id, so every `provenance_ids` entry of the plan resolves in it. `--out` has to name a
directory (`results/economics_result.json`, or an absolute path): that directory is the command's
result directory, and a bare file name, which would write into the working directory, is refused
with exit 2.

Each `--stage` directory carries the stage's `economic_inputs.json` and the `mapping_report.json`
the translator wrote for it. `staged` reads one thing from the report: its `economics_stage` record
(`staged_record.EconomicsStageRecord`) — the measures the stage carries out, which
measure created which cost subject, which subjects are unpriced or costless and why, which reference
subjects each measure subject replaces, and the translator's measure tables a quote is checked
against. The format belongs to this package and the translator writes it, so the engine imports
nothing from `hisim.renovisor`. A report without the record, a record of another schema version or
stages whose measure tables differ are refused with exit 2 and a `problems.json`.

`staged` is the exception to the paragraph below: its `--parameters` file is **not** an
`EconomicParameters` record but the `economics_result.json` document's own `parameters` block, so
a reader can feed a document's assumptions back in unchanged. Every key is optional —

```json
{"horizon_years": 20, "interest_rate": 0.03, "perspective_id": "brownfield_net",
 "financing": {"kind": "cash"}, "subsidy_mode": "full"}
```

— plus `country`, `price_basis_year`, `plan_start_year`, `escalation`, `energy_prices` and
`investment_overrides`, which are read. Only three keys are accepted and ignored: `weather_year`,
`subsidy_catalog` and `origins`. `plan_start_year`
(1900–2100) is the calendar year of the plan's year 0: every `annual[].calendar_year` of the
document is `plan_start_year + year`, and `null` when the plan states none — never the weather
year, which the document publishes as `weather_year` (`null` when it is not known; `simulation_year` up to schema version 4;
renovisorissues #57). With neither the stages nor the file stating a `price_basis_year`, a stated
`plan_start_year` anchors the price basis year, clamped to the earliest year the country's device
data covers — the one clamp `effective_price_basis_year` applies to the CLI and the Python API alike
— and `origins.price_basis_year` says `plan_start_year`. The plan's year 0 is `plan_start_year`, else
the price basis year: every asset the house keeps is aged at it, which dates its replacements, and a
subject a stage buys counts as installed in year 0 + the stage's `from_year`, which is its published
`installation_year` (hisim-dutz, hisim-nl6j). An asset a stage replaces has the age it has in the year
it is replaced, counted from the last renewal the plan paid for or, if there was none, from its
installation year (`staged_standing_units.StandingUnits`): a boiler of 2010 that lives 18 years, in a plan
from 2026, is renewed in year 2 and 3 years old in year 5; one of 2014 is 16 years old in year 4. It is
written down over the life it was renewed on, which is its class's unless its cost facts or the register
state another (`context_resolution._replaced_asset_price_and_life` has the order). The replacement it
would have needed anyway, which a rent increase deducts, is priced in the year it would have been due
(`context_resolution.resolve_replaced_asset`). A stage is paid for in its
`from_year` and is the active stage from the year after, for every `from_year` (`staged_years.StageYears`): energy,
maintenance, fees, CO2, heat, per-kWh payments and rent increases follow it from then on, as those of a purchase of
year 0 start in year 1. Year 0 shows the last stage of year 0. What is renewed follows the parts installed: a part a
stage replaces is not renewed in the stage's start year. A stage of the last year of the horizon is paid for and has
its residual value, but is never active. A stage of the year after the horizon is accepted and never priced:
its year, its simulated period, its mapping report and the reader's quotes for it are checked, the document lists it
and those quotes, and every figure is that of the plan without it (`StagedResult.stages_after_period`). Across stages the
parts are told apart by their subject, not by their asset class (`staged_register.StagedRegister`):
facade_south, bought in year 4 beside facade_north of year 1, is paid for, ages and is renewed on its
own. A part a new part of its class takes the place of is written off once, with all its units, by one
successor; a removed part answers for no later one. Only what is in the house in the last year of the
period earns a residual value: a part a stage removes or replaces up to that year earns none, and a part
that is removed without a successor is not written off, whether the plan or the house bought it. The house's inventory names no subjects, so its entries stay with the
parts the reference has, and a new part of the same class beside them is bought. Where the house's part
leaves and a new part of its class arrives in the same stage without a declared replacement
(`replaced_by_asset_classes`), the entry still means "kept" and the new part is not charged. A stage that
enlarges a subject the house keeps (5 kWp from stage 1, 8 kWp in stage 2), or has more units of it (a
second home charger), buys the increment, the added size times count, as a purchase of its own, the subject `<subject>#increment_stage<k>` (`IncrementSubjects`, hisim-1y0m):
priced as a new unit of that size by the database's law (device cost for 3 kWp plus the entry's
fixed installation and planning cost; an investment override states no law, so the increment takes
the stage's per-unit figure times its size), escalated to the stage's year, replaced on its own life,
and replaced exactly by a reader's quote for the stage's measure; the unit it enlarges keeps ageing
on its own schedule at the price its own stage paid. Per-kWh subsidies pay each piece on its size
share of the energy sold (5/8 and 3/8), each at its own scheme's terms. The document gives the increment a `by_subject` row of its
own under the enlarged subject's measure. A device of another kind in the place of the old one (a pellet boiler
for the gas boiler, both `heating-Boiler` in the composed files) is a subject of its own too,
`<subject>#exchange_stage<k>` (`staged_exchanges.ExchangedSubjects`), named so before anything is priced.
So is another device of the same kind (a ground-source heat pump for an air-source one, other solar modules on the same
face, a battery with less capacity, or with the same capacity and another power), and a device that one stage takes away and a
later one has again; each is paid in full. A battery that gains capacity and keeps at least its power is the same battery and
pays the increment. Which device a stage has is stated in `economics_stage.devices` of its mapping report; a plan whose
report leaves out a battery or a solar array is refused. `escalation.energy` names a
per-carrier rate (`ELECTRICITY_FEED_IN` is refused: a fixed tariff is held for 20 years and
then follows `escalation.feed_in`, and a market-linked one follows `ELECTRICITY`). `energy_prices` states what the household pays in year 1
(renovisorissues #52), per carrier —
`{"ELECTRICITY": {"working_price_in_euro_per_kwh": 0.31, "standing_charge_in_euro_per_year": 180},
"ELECTRICITY_FEED_IN": {"working_price_in_euro_per_kwh": 0.08}}`, each value a number or a band
`{min, best, max}` (bounds: working price > 0 and ≤ 2 EUR/kWh, feed-in 0–1 EUR/kWh, standing charge
0–5000 EUR/a). The working price is **all-in**, carbon included: for a carrier whose price entry
books a carbon price separately (`co2_price_exposure > 0`: in the shipped data Ireland's gas,
oil and district heating, and Germany's from its 2026 rows on) the engine subtracts the year-1 carbon price and keeps the CO2 path for later years, so
year 1 costs exactly the stated price, and a stated price below that carbon price is refused.
From year 2 the working price escalates at the carrier's rate, the standing charge (which replaces
the fixed annual charge) at `general`; the feed-in price is the electricity contract's feed-in
rate, paid the way the country's feed-in row says (fixed for 20 years in Germany, market-linked in
Ireland). The plan's reference and every stage are priced with it; a carrier some stage bills
under an explicit contract cannot be given a stated price. The provenance ledger records each
stated term as a `CONFIG_OVERRIDE` record, "the staged command's --parameters block
(parameters.energy_prices)"; a stated price no builder states an origin for is a `CONFIG_OVERRIDE` record,
"stated in the economic parameters (parameters.energy_prices)". The same holds for every assumption the
block sets: it is recorded as the block's `CONFIG_OVERRIDE`, also at the engine's default value
(`staged_parameter_origins.StagedParameterOrigins`, cost provenance spec D20).
The document echoes the rates and prices *actually used* — for every carrier a stage bills and
every carrier the plan named, prices all-in — and says in `origins` where each came from (rates:
`stated` | `country_default` | `general`; prices: `stated` | `database`), so its block fed back
reproduces the run. **The country and the price basis year come from the stages.**
Each stage job states both twice — in the parameters its evaluation was stored with
(`lifecycle_costs.json`) and in its extract (`economic_inputs.json`, where `write_inputs` puts
them because they are facts of the run, not assumptions: the country decides which price data
applies and the *resolved* basis year decides at which price level the run was costed) — so a
stage directory holding only the extract and the mapping report, which is what a backend's worker
ships, still states both. The two files of one stage must agree, and so must all the stages
(`stage.country.mismatch`, `stage.price_basis_year.mismatch`). A value in the parameters file is
only checked against theirs, and a plan whose stages state neither anywhere and whose file states
neither is refused — never priced as German, and never at a basis year the stages were not
priced at. A stage whose files state no `schema_version` was written by an older HiSim; it is
refused, and its simulation has to be run again.

`investment_overrides` states the reader's quoted prices (renovisorissues #53, schema version 6):
`[{"stage": 1, "measure_id": "heating_system", "amount_in_euro": 11800, "source": "installer quote"}]`,
a total in euro for one measure of one stage, installed, exact. The quote replaces the year-0
investment — investment, planning and removal, split in the database's proportions — of the
measure's **main** subject in that stage (the stage record's `MainSubjectRule`, declared by `hisim.renovisor.economics.MainSubjects`: the generator
for `heating_system`, the subject named by the measure id for an envelope measure, the array, the
battery, …); the measure's other subjects in that stage (the buffer a `heating_system` installs) are
bought at zero, keep their lifetimes and their later, database-priced replacements. The engine
carries it as the facts field `purchase_cost_override_in_euro`, which prices that one purchase
only: replacements, the maintenance base and the residual of a replaced unit stay the database's.
Subsidies on eligible cost and the coupled-cost anyway credit see the quote; a lump sum and the
like-for-like anyway credit (the old asset's price) do not. A quote is taken exactly as stated,
never escalated: a stage starting in year 3 books its 11,800 as 11,800 nominal in year 3, since
whoever quoted for that year has already accounted for inflation (owner decision 2026-09-27); the
database price it replaces would have been escalated. A later stage's loan finances exactly what the
stage books: its principal is the financed share of the stage's booked year-0 net investment (the
quote as stated, database prices escalated, grants as booked), never the stage's own loan escalated.
Fixed-amount grants (`LUMP_SUM`, `PER_UNIT`, `TIERED_PER_UNIT`) are booked nominal in their stage's
year, quoted or not, and so is their `max_amount_in_euro`; share-of-cost grants follow the cost they
are a share of, and a soft loan's repayment grant follows the principal. A later stage's award paid
after its own year 0 is dated from the stage's start: instalment `y` of a tax credit falls in plan
year `from_year + y`, valued on the cost the stage books (so escalated once, with that cost), and
every instalment is kept whichever stage is active by then; an `OPERATIONAL` payment is a nominal
rate per kWh, never escalated, dated the same way and kept while the installation that earns it is
run (up to the year in which a later stage no longer has the subject or buys it whole again). Payments past
the horizon are dropped (hisim-staged-tax-credit-placement-nvz7). A measure HiSim holds no price for
(one whose class has no row in the country) becomes priced: one year-0 purchase, never replaced,
maintained or written down. A stage the plan does not have
(`parameters.investment_overrides.stage.unknown`), a measure the stage does not carry out or
only carries over (`….measure_id.not_in_stage`), a costless one, or one that costs
nothing in the house of that stage (`….measure_id.costless`), an
id outside the catalogue (`….measure_id.invalid`) and a second quote for one measure of one stage
(`….duplicate`) are refused, exit 2; a quote whose main subject cannot be determined is exit 3.
The document echoes the quotes in `parameters.investment_overrides` and says on every `by_subject`
row where its investment came from (`investment_origin`: `reader_quote` |
`included_in_reader_quote` | `request` | `cost_database`, with `investment_source`); the ledger
records the quote as a `CONFIG_OVERRIDE` citing its source. Every `subsidies[]` row states
`max_amount_in_euro`, the most the scheme can pay for its subject whatever the row's status
(renovisorissues #54, `hisim.economics.subsidies.scheme_maximum`; null for a soft loan without a
repayment grant, which is no grant at all, #65), and `max_amount_for_measure_in_euro`, the sum of
that over the rows of the same scheme, measure and stage: what the household can get for the
measure (#65). The solver sees a measure's cost in the money of the year the plan books it -- plan
year 0, or a later stage's start year with the investment escalation to it -- so a nominal amount is
clamped, and an eligible-cost cap binds, on the cost booked beside the award, not on the price basis
year's (#65) nor on the year-0 cost of a later stage (hisim-xnkp).

The subsidy catalogue is the one input a stage does not carry, so `staged` resolves it the way
the RenoVisor translator does: `--subsidy-catalog` wins, then a `subsidy_catalog_path` in the
stages' stored record, and failing both the shipped `hisim/subsidy_catalog` directory when it
holds `<COUNTRY>.json`. A country that ships none runs with no catalogue and the document says
`subsidy_catalog: null` with every subsidy row undetermined. (`evaluate`, `explain` and `report`
keep their own rule — no path named means no catalogue — so no archived study is re-priced by
this.) Everything the file does not name stays what the stages were priced under, and
every refused key is exit 2 with a `problems.json` naming all of them at once.

`evaluate`, `explain` and `report` all accept `--parameters <file>` (an `EconomicParameters`
JSON document) and `--subsidy-catalog <dir>`, and all three mean the same thing: price under
*these* assumptions rather than the stored ones, the flag winning over the
`subsidy_catalog_path` inside the parameters file. `report` renders the stored evaluation when
neither flag is given — that is what keeps it a rendering step rather than a second
evaluation — and re-evaluates, saying so on stdout, when one of them is.

Without `--parameters`, every subcommand prices with the parameters the run itself was priced
under: they are stored on each result in `lifecycle_costs.json` and read back automatically,
subsidy catalog included. The file states a `schema_version` at its top, beside the perspective ids. A file
of another version (an older HiSim wrote none) is refused by every subcommand that reads it; the simulation has to run
again, or `evaluate <dir> --parameters <file>` prices the stored inputs again. `report` calculates the figures from
`cash_flow_timeline.csv`, which has to stand beside `lifecycle_costs.json`, and refuses the pair if the figures written
in the JSON are others, or if one of the two files is damaged. The context the figures need besides the cash flows, such as the
annual heat (`annual_heat_demand_in_kwh`) and the asset class of each component (`subject_metadata`), stands in the JSON once
per perspective. A directory carrying neither a `--parameters` file nor a stored
evaluation is an error, never a run at the engine defaults. A `subsidy_catalog_path` that cannot
be resolved is an error too, in the CLI and in the postprocessing bridge alike — a named catalog
is never silently replaced by a run priced without subsidies.

The report layer follows the money along the calculation chain — every spec feature has at
least one visualization plus a result table. Sections carry **names**, not numbers
(`reporting.ReportSections` holds every name with its anchor), and the document is told as the
**chapters** of `reporting.ReportChapters`: a perspective-free part, then one chapter per
question a reader actually has. Which perspectives belong to which chapter is decided by
`views.story_perspectives` from what each result *books* — a view that books CO2 damage **and
reports on the system as a whole** is the society story, one scoped to a landlord or tenant the
rented story (a party-scoped macroeconomic view included, since the macroeconomic statement is
defined only on the system's basis), an owner-scoped or support-carrying one the owner story —
never by matching ids. A chapter this run has no perspectives for is skipped, and so is a section
whose subject matter this chapter's perspectives do not have; both are named with their reason in
the document's own "Not drawn for this run" list under the contents, never in a log line the
reader of an HTML file will never see. A perspective-scoped section therefore renders once per
chapter, on that chapter's own perspectives, so **anchors are chapter-prefixed**
(`owner-cash-curve`, `rented-cash-curve`) rather than bare section anchors, section headings name
their chapter, and the two-level table of contents at the top provides the navigation the old
0-to-10 numbering was supposed to.

**The building** — what the technology costs, before asking whose money it is:
**How to read this report** (the primer: discounting, the three worlds of a band, the sign
rule), **At a glance** (assets, financing, support and milestones on one year axis),
**Plausibility** (automated panel, thresholds in
`cost_database/plausibility_checks.json` — range checks WARN, structural invariants FAIL),
**Input audit** + the §3.10 sources-used table, **Assumptions** (every rate, tariff term and
building quantity the run was priced under, each with its source or the honest
`configuration`), **Investment build-up** (year-0 waterfalls + investment table + sunk-cost
note), **Lifetimes** (the per-component purchase, replacement and write-down strip),
**Cash-flow timeline** (annual flows, cumulative discounted cost with its min/max band,
NPV-by-category and detail tables, each anyway credit multiplied out as `share x basis`, the
basis named by the branch that produced it), **Energy bill**
(year-1 per carrier with implied effective prices — the fastest unit-mix-up detector),
**Energy balance** (the year-1 household electricity balance in kWh, money only as an
annotation on the two grid nodes), **CO2** (§3.8: embodied vs. operational bars, cumulative
curve, the factors table in which every mass is one visible multiplication, and the totals
table), **Subsidies**
(composition bars + decision cards + awards table; omitted when no catalog ships for the
country, since nothing is booked then), **Uncertainty drivers** (which subjects make the band as wide as it is),
**Component breakdown** (per-subject stacks + subject table), **Cost structure** (the
composition as a treemap, gross and net of credits side by side), **Cost shapes** (which
subject causes which kind of cost, credits kept apart), **Scenarios** (tornado +
all-scenarios table, every row naming the assumption it changed with both values and every
row whose swing is exactly zero footnoting why its axis was inert here, + robustness
summary), **Perspectives** (whiskers + result table: NPV/EAC/monthly/levelized cost per kWh
heat/sunk cost) as the bridge into the story chapters, and **KPIs** (§7.3, with the heat-cost
figure written out as its own division — one per perspective that publishes it — and its
attribution set named).

**Owner-occupied** — how a household pays for this and lives with it: **Owner statement** (the
money that moved against the value that was merely booked), **Funding** (year-0 sources against
year-0 uses, balanced to the euro), **Cash curve** (the cumulative cash position nominal and
discounted, with the payback interval), **Loan** and **Cost of credit** (§4.4 debt service, then
what borrowing costs and at what effective rate), **Monthly burden** (the recurring cost per
month with its replacement reserve), **Equity build-up** (asset book value against outstanding
debt) and **Who pays whom**.

**Rented out** — the landlord's business case and the tenant's monthly reality: **Landlord
statement** (the cash side and the accounting side, and the income Sankey of the same
partition), **Tenant statement** (the levy set by law against the energy and operating costs set
by physics, with an empty credit side stated as the zero it is; the two halves of the levy are
checked against each other before either is drawn), **Who pays what** (payer
whiskers + payer-by-cost-group table, zero-sum checked), **Who pays whom** (the same money as a
flow diagram, one column per party), **Monthly burden**, **Cash curve** and the three financing
sections. Either party may be absent — a bundle can evaluate a tenant without a landlord — and
what the missing one would have carried is named under the contents rather than drawn on the
other party's numbers.

**Society** — the macroeconomic view in which transfers cancel and CO2 enters at its damage
cost: **Society statement**, **Cash curve** and **Who pays whom**. No financing sections: who
borrowed and at what rate is an owner's, a landlord's or a tenant's question, and a macroeconomic
view books no debt service at all, so the chapter does not offer them and has nothing to report as
undrawn either.

**Loan**, **Cost of credit** and **Equity build-up** are therefore offered by the two chapters
whose story can borrow — the owner-occupied one and the rented one — and drawn by whichever of
them has a financed perspective, on that story's own perspectives: the owner's debt service is not
the landlord's, and a chapter that showed the other party's loan would be answering a question
about somebody else's money. A chapter that offers them and has no financed perspective says so
under the contents.

**Comparison with the reference**, present only when a reference variant was evaluated and
carrying no authored lead-in because it answers a question about two runs rather than about one
party: **Comparison** (delta waterfall + delta table + payback band), **NPV bridge** (the same
difference decomposed by cost group) and **Bank benchmark** (renovate, or bank the money at
1-10 %).

Every section opens with the same four authored
parts — what it shows, what it adds, its terms of art and how its numbers are calculated —
held in `report_prose.py`, and a section name that appears in a second chapter links back to
the chapter that carries the full explanation instead of repeating it. That module also holds
the two run-specific captions both renderers print (the payback sentence and the treemap
disclosure), so the page and its PNG companion word the same figure identically. The HTML is
fully self-contained (inline SVG, light/dark aware, native tooltips); the markdown summary is
deliberately git-diffable so price-data PRs show up as clean textual deltas on golden
scenarios (§9.5).

To feed the engine what the simulation cannot know — the existing system, the applicant, the
tenancy, envelope measures, scenario sets — attach a
`hisim.economics.bridge.EconomicContext` via
`simulation_parameters.set_economic_context(...)`. With a register present, the full
brownfield/owner/landlord/tenant/macroeconomic bundle activates automatically. The complete
worked example is **`examples/economics/`** (run it with
`python examples/economics/economic_example_heatpump.py`).

Tests: `pytest tests/test_economics_*.py` (engine math against hand-computed examples,
property tests, subsidy/tariff/scenario behavior, data-file CI, and one real end-to-end
simulation).

---

## 2. Code modules — which file does what

| Module | Contents |
|---|---|
| `hisim/contracts/uncertainty.py` | `UncertainValue` (min/best_estimate/max triplet) and the slot arithmetic (§3.9). Revenue bands are mirrored via `as_revenue()` so slot ordering always holds. |
| `hisim/contracts/carriers.py`, `carriers.py` | `EnergyCarrier` enum — the pricing vocabulary at the system boundary (distinct from `LoadTypes`) — and `PricedCarriers`, what each carrier a meter counts can be bought as. |
| `parameters.py` | `EconomicParameters`: horizon, interest, escalation rates, CO2 scenario, country, data paths (§3.2). |
| `hisim/contracts/cost_facts.py` | What components declare: `ComponentCostFacts`, `CostRelevance` (§3.3). In the contracts, so `hisim/component.py` can import it. |
| `facts.py` | What the engine adds to it: `BillingDeterminants`, `QuotedPurchase`, `ExistingAsset(Register)` (§9.2). |
| `database.py` | Loads/validates `hisim/cost_database/` (device entries, energy prices, CO2 paths, escalation defaults, source registry) and applies scenario **data overlays** (§3.5, §4.6). |
| `hisim/contracts/provenance.py`, `provenance.py` | The provenance records and the ledger: interned `ParameterProvenance` records with the unit and evidence of each database value, `ProvenanceReport` rendering (§3.10). |
| `input_labels.py`, `input_names.json` | The English label of every ledger record ("Photovoltaics, price per kW"), built from the parameter and the committed name tables alone: one text per field, one name per asset class, carrier and catalogue measure, the subsidy schemes' display names. A parameter the tables cannot name raises `InputLabelError`, so no input is published under its identifier (cost provenance spec, step 4). |
| `engine_defaults.py` | `EngineDefaults`: the horizon, interest, escalation, CO2 damage cost, anyway threshold and fallback service life the engine assumes when the caller sets none, each recorded once per evaluation as `ENGINE_DEFAULT` (or `CONFIG_OVERRIDE` when set) (§4.3). |
| `sources.py`, `hisim/contracts/evidence_vocabulary.py` | The source registry and the evidence statements of the data files: the per-field provenance blocks (`FieldEvidence`), the one statement of a CO2 path, tariff or scheme (`RowEvidence`), and the vocabularies `EvidenceClass`, `EvidenceAuthor`, `BandBasis`, `PriceScope` (§3.0a). |
| `timeline.py` | `CashFlowEntry`, `CashFlowTimeline`, `CostCategory`, `Actor` — the canonical timeline and its NPV/pivot helpers (§3.6). |
| `financing.py` | `FinancingPlan` and annuity / interest-only loan schedules (§4.4). |
| `hisim/contracts/cost_overview.py`, `cost_overview.py` | `CostOverview`: the costs of the headline perspective by kind and by device, with the names and colours of the reports, for the overview chart of the post-processing, which does not import this package. |
| `perspectives.py` | `Perspective` and its five dimensions; loads the default bundle (§4, §7.1). |
| `subsidies.py` | The data-driven subsidy engine: condition language (tri-state), benefit/payout kinds, eligible-cost caps and proration, cumulation solver, questionnaire (`required_questions`) (§5). |
| `hisim/contracts/tariffs.py` | `TariffContract` (FLAT / TIME_OF_USE / DYNAMIC supply, capacity charges, feed-in, §14a discounts), the price of one moment and the synthetic test contract and profile (§8). In the contracts, so the price provider reads it without this package. |
| `tariffs.py` | The catalog and spot-series loaders, `DatabaseTariffResolver`, the pure `apply_tariff` billing function, the §8.5 decomposition and the tariff counterfactual (§8). |
| `actors.py` | Allocation rulesets: trivial owner-occupier, `DE_2024` (BetrKV split, CO2KostAufG tier table, modernization levy), zero-sum invariant (§6). |
| `evaluator.py` | **The core.** `EconomicEvaluator` builds the timeline (investment, replacements, residual value, maintenance, energy projection, subsidies, financing, CO2 damage) and evaluates perspectives. `EvaluationInputs` is the full input record. |
| `result_records.py` | The records a result is made of: `ComponentCostBreakdown`, `SubjectMetadata`, `LifecycleCo2Result`, `EmbodiedCo2Basis`, `AnnualEnergyQuantities`. |
| `results.py` | `LifecycleCostResult` (the timeline and its context; every KPI is derived from them at its first read), `EvaluationMatrix`, `VariantComparison` + `compare()` (slot-wise deltas, per-slot payback years and their range by value, `PaybackEnvelope`, warm-rent neutrality) (§3.7). |
| `scenarios.py` | Scenario sets (FACTORIAL / ONE_AT_A_TIME), parameter axes and data overlays, the evaluation cube, tornado / break-even / robustness helpers, cube exports (§4.6). |
| `staged.py` | `Stage`, `StagedResult`, `StagedEvaluator`: one renovation plan spread over several years, priced as a **splice** of per-stage evaluations, with each earlier stage's equipment ageing into the next stage's register. Adds no money of its own -- a plan of one stage equals `EconomicEvaluator` entry for entry. |
| `staged_side_figures.py` | `PlanSideFigures`: the plan's figures outside its timeline -- its CO2 accounting, the heat its levelized cost of heat divides by and the ids of that heat and of its sunk cost -- composed from the per-stage results by the stage active in each year. |
| `staged_operational.py` | `OperationalRebasing`: how a staged plan books the per-kWh subsidy payments of a subject a later stage splits into pieces, each on its size share of the active stage's energy sold, citing both. |
| `staged_levy.py` | `StagedLevy`: the rent increases of a staged plan. Each stage's purchases raise the rent from the year after the stage's start, for good or for the rule's duration, whatever stage is active later; the statutory caps hold for all increases that begin within the rule's `cap_window_in_years`. |
| `staged_renewal_prices.py` | `RenewalPrices`: an old part whose renewal has no price (windows, doors, a roof covering, the external foundation insulation a house already has; not the insulation of a facade, a roof or a floor) is renewed at the price per unit of size the plan pays for the part that replaces it: the reader's quote, else the price the part states. |
| `staged_years.py` | `StageYears`: which stage of a plan is installed (from its start year) and which is active (from the year after) in each year of the horizon. |
| `staged_exchanges.py` | `ExchangedSubjects`: a subject of its own for a device that takes the place of another one in a later stage (a pellet boiler for the gas boiler, a ground-source heat pump for an air-source one), or comes back after a stage without it. |
| `staged_register.py` | `StagedRegister`: the register a later stage of a plan is evaluated with, every entry bound to the one part (subject) that is this asset or replaces it. |
| `staged_standing_units.py` | `StandingUnits`: the last renewal of every part in the house just before a stage and the installation year of the house's own, and with them the age an old part has in the year it is replaced. |
| `staged_document.py` | `economics_result.json`: one staged plan in the shape a frontend draws from -- eight cost groups in a fixed order, per-subject build-up with the measure and the stage that bought it (and, per row, the investment each stage booked), annual series with markers, subsidies, financing and the comparison against doing nothing. Every document is validated against `economics_result.schema.json`, which ships beside it. |
| `staged_inputs.py` | The inputs of every figure of `economics_result.json`: `value_inputs` maps a figure's JSON Pointer to the ids of the `cost_provenance.json` records it was computed from, `input_values` lists those records with their English labels, `input_sources` the sources they cite. Refuses a document with a band that has no list. Also says which stage made a loan instalment or a subsidy decision (`PlanAttribution`). |
| `serialization.py` | `economic_inputs.json` round-trip — post-hoc re-pricing without re-simulation (§4.6). |
| `adapter.py` | Compatibility adapter for components that have not yet adopted `get_cost_facts()`: maps known classes/configs to facts, a meter's hardware included. What a meter measured is billed from its `metered_exchanges()` in `bridge.py`. Shrinks as adoption grows. |
| `audit.py` | `cost_audit.csv` (one row per component: origin, sources, bands, subsidies; §9.5). |
| `exports.py` | All JSON/CSV exports and the namespaced lifecycle KPIs with `value_min`/`value_max` bands (§7.2–§7.4). |
| `bridge.py` | The postprocessing entry point behind `COMPUTE_LIFECYCLE_COSTS`: collects facts/flows from a finished run, resolves the price basis year (stated year or 2026 default, moved up to the earliest covered device year if later), evaluates the default bundle, writes everything. Opt-in, and loud: a fleet the cost model cannot describe — an undeclared component (§9.2), a recognized one whose facts don't build, a meter that declares no exchange or whose run lacks an output it names, a declared fact the database can't price — fails the run rather than producing a cost report with a hole in it (D7). |
| `validation.py` | Data-file CI: source completeness, coverage matrix, question coverage, staleness, every AI estimate equal to its batch file (§9.6). |
| `estimate_batches.py` | The batch files of AI cost estimates (`cost_database/estimates/`): their loader, the agreement rule of the two blind estimates, and the committed values named as the ledger names them (§3.6). |
| `estimate_rulings.py` | What a batch file may record beside two estimates: the correction of a factual error, and the owner's decision after a disagreement (§3.6). |
| `reporting/` | Human-readable reports (option `LIFECYCLE_COST_REPORT`): plausibility panel, `cost_summary.md`, self-contained `lifecycle_report.html` with inline-SVG charts, told as the building / owner-occupied / rented-out / society chapters plus the comparison block. |
| `report_plots.py` | Matplotlib PNG companions, same display groups and colors as the HTML. `write_report_plots` writes the report-side set **once per perspective**, as `lifecycle_<chart>_<perspective_id>.png` — `annual_cash_flows`, `investment_waterfall`, `component_costs`, `swimlane` (V9), `liquidity_fan` (V2), `sources_and_uses` (V10), `cost_treemap` (V8), `actor_flows` (V1), `monthly_burden` (V14) — plus the matrix-wide `lifecycle_perspective_costs.png`, which is drawn once. Only with a comparison reference, and only for the perspective that reference names: `lifecycle_payback_curve_<id>.png`, `lifecycle_comparison_bridge_<id>.png` (V4) and `lifecycle_wealth_benchmark_<id>.png` (V13); a reference whose perspective the matrix does not carry skips them rather than substituting another. `write_audit_plots` writes `cost_audit_timeline_heatmap.png` (V6) next to `cost_audit.csv`, only when the run opts in (`LIFECYCLE_COST_AUDIT_HEATMAP`, or `evaluate --audit-heatmap`); without it or the report, the cost path imports no matplotlib. A chart whose view has nothing to draw writes no file and returns a `SkippedPlot` (chart, perspective, reason); nothing here logs. The callers report: the bridge logs each skip and writes `lifecycle_plots_not_drawn.txt` beside the images, the CLI prints the same lines. |
| `solar_faces.py`, `quantities.py` | Whether the modules on a roof face are kept, extended or exchanged (`SolarFaceRecords`, used by the translator and by `staged`), and whether two calculated quantities differ by more than a rounding error (`Quantities`). |
| `staged_record.py` | The economics stage record a stage's mapping report carries (`EconomicsStageRecord`, `StageCatalogue`, `MainSubjectRule`): what `staged` reads about a stage beyond its stored inputs, as plain JSON with a schema version. |
| `staged_cli.py` | `StagedCli`: the `staged` subcommand — reads the stage directories and their records, resolves parameters and quotes, prices the plan, writes the document and its ledger, and maps every refusal to exit 2 or 3. |
| `__main__.py` | The `evaluate` / `explain` / `report` / `staged` / `validate` CLI; `staged` dispatches to `staged_cli.py`. |

Related but outside this package: `hisim/components/tariff_provider.py` (the in-simulation
price signal driven by the same `TariffContract`, §8.3), and the additive hooks on
`hisim/component.py` (`get_cost_facts`, `metered_exchanges`, `cost_relevance`).

---

## 3. Data files — where the numbers live and how to edit them

All numbers live in JSON data files, never in Python. Two directories:

```
hisim/cost_database/          prices, lifetimes, emission factors, tariffs, allocation rules
hisim/subsidy_catalog/        subsidy schemes and the user questionnaire
```

Each directory has its own `sources.json` registry. **Every value must reference at least
one source id** — an unsourced datapoint fails loading (§3.10) — **and state its evidence** (§3.0a).
After any edit, run `python -m hisim.economics validate` (the same checks run in
`tests/test_economics_data_and_integration.py`).

### 3.0a Evidence statements — what stands behind a number

Every value states, beside the `source_ids` it cites:

| Field | Values | Meaning |
|---|---|---|
| `evidence_class` | `field_data`, `published`, `derived`, `judgement` | what stands behind the best estimate: an aggregate of completed projects delivered under a data agreement; a source that states the value for this item, country and unit; stated arithmetic on such values; an estimate by an expert or an AI without a source that states the value |
| `author` | `human`, `ai`, `ai_checked_by_human` | who set the value and its citation |
| `checked` | `{"by": "<name>", "on": "YYYY-MM-DD", "what": "<what was checked>"}` | mandatory with `ai_checked_by_human`, refused with any other author; only the person who checked writes it, and a pull request approval is no check |
| `band_basis` | `source_statistic`, `source_range`, `judgement` | mandatory where the value is a band (`min` ≠ `max`), refused where it is not: a statistic of the source (e.g. 10th and 90th percentile), a range the source gives, or an assumption |
| `derivation` | an object | optional: the arithmetic that reproduces the value from cited operands; carried into `cost_provenance.json` as it stands, not yet checked |

**Where the statement stands.** A row of the device, energy price, escalation and allocation
files states it **per field**: one provenance block per field under the row's `provenance` key,
keyed by the field's name in the file. There is no row-level statement and no default: a field
without its block, a block for a name that is not a field of the row, a row-level `source_ids` and
the retired `field_sources` all fail loading. The fields that need a block are derived from the
row's dataclass (`DeviceEntry`, `EnergyPriceEntry`, `EscalationDefaults`; `DE2024Ruleset.PROVENANCE_KEYS`
for the allocation file), so a field added to a row type needs a block in every row. A field the
row leaves to the loader's default (`energy_related_cost_share` 1.0 on a device that is no envelope
measure, `feed_in_kind` FIXED_TARIFF on the German feed-in row) needs its block too, because the
default enters the calculation as a stated value does.

```jsonc
"provenance": {
  "specific_investment":   {"evidence_class": "judgement", "author": "human", "band_basis": "judgement",
                            "source_ids": ["src_iwu_2015_hinz_component_costs", "src_destatis_index"]},
  "service_life_in_years": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
  ...                      // one block for every other field of the row
}
```

A CO2 path, a tariff contract and a subsidy scheme are each one priced object set by one source
(one carbon price series, one supplier's offer, one legal act) and state **one statement for the
row**, beside their other keys; `provenance` or `field_sources` on such a row fails loading.
`price_scope` (device rows, mandatory: `installed` is what the household pays for the finished job —
device or material, small parts, labour, commissioning; no planning, no removal of the old device —
`device_only` the device or material alone) and `price_basis` say what a device price covers and stay
at row level.

The class and the author rate a value, not a source: the same study can back a `published` value
in one row and be an operand of a `derived` one in another. The band states the spread between
buildings (asbestos doubling a roof's cost), not the quality of the data: an estimate gets no
wider band for being an estimate. The classes have no order; nothing in the engine prefers one.

The loaders refuse a missing or unknown value, `ai_checked_by_human` without a complete `checked`
block, a band without `band_basis` and a `band_basis` without a band, a device row without
`price_scope`, and `field_data` without a source of kind `FIELD_DATA`. A `judgement` value needs
only its registered sources.

Every `DATABASE_ENTRY` record of the provenance ledger (`cost_provenance.json`) carries the block of
its field — `evidence_class`, `author`, `checked` (the person's check, exactly for `ai_checked_by_human`),
`band_basis`, `derivation` — a device's specific investment also its row's `price_scope`, and the value's `unit`
(`"EUR/kW"`, `"EUR/a"`, `"1/a"`, `"a"`, `"1"` for a dimensionless share or a count, `"calendar
year"` for a year, null for a categorical value). Every numeric record states its unit, whatever its
origin, and a categorical one states none: `ProvenanceLedger.record` refuses either mistake. A
ledger archived before these keys existed loads with them null.

An `ENGINE_DEFAULT` record (§4.3) states the same keys: it cites `src_expert_engine_defaults` and is
rated `judgement`, author `human`. The rate an entry escalates with is a record that entry cites
(`calculators/escalation.EscalationRecords`): a rate of `escalation_defaults_<COUNTRY>.json` as
`DATABASE_ENTRY`, a rate set in `EconomicParameters` as `CONFIG_OVERRIDE`, and the general or
investment rate the chain falls back to as that rate's own record. A CO2 price entry cites the
path point it was priced at (§3.4).

Each entry cites the records of the inputs its amount is computed from and no others (cost
provenance spec D19; `calculators/context_resolution.CostingInput`): the investment its price, size,
count and installation cost, a planning or removal entry its own cost, maintenance the rate and the
gross investment, fixed operation its cost, a replacement and the residual value the gross
investment, the service life (and a kept asset's age) and the asset rate, a standing charge its
price and rate.

Every value of a device row the engine reads is a record: besides the price, life, maintenance and
operation cost, the fixed installation and planning cost (cited by the entries computed from them), the
embodied CO2 (recorded as `<row>.embodied_co2` in kg per size unit and cited, per subject, by
`lifecycle_co2.embodied_provenance_ids_by_subject` in `lifecycle_costs.json`, not by any euro
entry), the removal cost of a replaced asset (read from the replaced asset's row, cited by the
`REMOVAL` entry) and the replaced asset's price and life (cited by the `ANYWAY_COST_CREDIT` entry).
A register's `replacement_cost_override_in_euro` and `removal_cost_in_euro` win over the row and are
`CONFIG_OVERRIDE` records citing the register, and the 20-year life a register-priced asset without a
row is written down over cites its `ENGINE_DEFAULT` record. A stated 0 is recorded as a value. A
replaced asset whose removal cost neither its register entry nor a device row (valid at the price basis
year) states fails with `CostDataError` naming class, country and year, instead of booking an invented
0; so a register entry for a class without a row states both `replacement_cost_override_in_euro` and
`removal_cost_in_euro`.

The entries computed from other entries cite the records of what they are computed from
(`ProvenanceLedger.union_of_ids`). A loan flow cites the records of the year-0 entries its principal
is a share of and the records of the loan terms (`calculators/financing_application.LoanTermRecords`):
a term a soft-loan scheme's award states is the scheme's benefit value, e.g.
`subsidy.DE_KFW_358_LOAN_2024.benefit.interest_rate`, citing the scheme's sources; every other term is
the financing plan's: of the origin its builder states (`FinancingPlan.stated_origins`), else
`ENGINE_DEFAULT` at the `FinancingPlan` default (100 % financed, 4 %/a, 20 a, annuity, no repayment
grant) and `CONFIG_OVERRIDE` otherwise. The modernization levy cites the records
of its basis (the year-0 investment, planning and removal, every subsidy, the anyway credits) and one
record per parameter of the `modernization_levy` rule of `allocation_DE_2024.json`; in a staged plan a year's
levy cites the records of every rent increase it contains. The replacement
reserve cites the records of the replacements it levels and of the interest rate and the horizon. The
CO2 damage cites the damage cost and, per carrier, the price row's emission factor
(`<row>.emission_factor_in_kg_per_kwh`, recorded for every billed carrier) and the annualized
purchase. The source ids of a ledger are looked up in the cost database's and the subsidy catalogue's
`sources.json` together (`SourceRegistry.resolve_together`); an id in both with different content
fails the evaluation and `python -m hisim.economics validate`.

The rules and shares an amount is computed with are records too. A new subject records its row's
`vat_rate`, which a subsidy on a net eligible cost cites, and a stated `scaling_exponent`, which its
purchase cites; a share of an eligible cost cites the records of that cost. An `ANYWAY_COST_CREDIT`
entry cites the row's `energy_related_cost_share` and its `anyway_threshold_years_override` (or the run's
threshold), and the replaced asset's size and age as records `existing_assets.<CLASS>.<field>`: `size`, `count` of
several units, `installation_year` for a part of the house, `stated_age_in_years` for a part an earlier stage
bought, and both for a part of the house replaced after year 0. They state the source text `existing-asset register` (a
year the request stated is `REQUEST`, an assumed one `CONFIG_OVERRIDE` naming the assumption, and a
mid-life year also cites the life it halves). A subject without a row takes the engine's VAT rate (0)
and energy-related share (1) as `ENGINE_DEFAULT` records. The service lives the staged plan writes down
residual values over and the translator dates assets by come from one lookup
(`service_life.ServiceLifeLookup`) that records them. A CO2 price entry cites the row's emission
factor and `co2_price_exposure`; a stated all-in working price cites both and the year-1 path point
taken off it; the macroeconomic working price cites the `tax_and_levy_share` it is stripped of. Under
a tenancy, the CO2 price and the maintenance split cite the CO2 tier (or the engine's 100 % tenant
share without a tier) with the building's emission intensity, and the apportionable maintenance share;
the levy cites the living area and cold rent that cap it. The three building facts are
`economic_context.<field>` records of the origin the builder of the inputs states
(`EconomicContext.stated_origins`, `CONFIG_OVERRIDE` without one; the RenoVisor translator states the
floor area as `REQUEST`).

A value HiSim did not source -- an override, a register statement, a building fact, a value set in
`EconomicParameters` or a financing plan, a scenario overlay -- states its origin and its source in
words (`source_text`, e.g. an override's `override_source`) with no source id, evidence class or author
(cost provenance spec D13). Whoever builds `EconomicParameters` states each value's origin per field
(`EconomicParameters.stated_origins`, cost provenance spec D20); only a field nobody states is told by
comparing it with the engine's default, and a scenario that changes a field takes its statement away. A ledger archived before these records existed spells that text as a source
id `inline:<text>`; it loads as written. A `REQUEST` value read from one field of a RenoVisor calculation request also
carries that field's RFC 6901 JSON Pointer (`request_pointer`, e.g. `/home_inventory/building_config/general/construction_year`),
which the builder states beside the origin (`StatedProvenance.request_pointer`; for a register's installation year
`ExistingAsset.installation_year_request_pointer`); the ledger refuses one beside any other origin. A value the
statement covers beside its own field -- a subject's count, a subsidy answer below the stated field -- is recorded
without it. A value the translator computes from several request fields (a battery's rated capacity, an insulated
element's U-value, the array's peak power) is the translator's `CONFIG_OVERRIDE` and has none; the technical
attributes are stated one by one (`EconomicContext.technical_attribute_origins`). A staged plan prices each stage
inside `ProvenanceLedger.recording_stage`, so a pointer there also names the stage whose request it points into
(`request_stage`, the index of `stages`); a calculation priced alone has one request and states none. A priced subject's investment and embodied CO2 cite its
`<subject>.size` and `<subject>.count` records (an embodied CO2 stated in kg cites its
own record alone; that of an insulation layer names the area in it), whose origin the builder states per field
(`ComponentCostFacts.stated_provenance`): `SIMULATION_OUTPUT` for the size of a simulated component,
`REQUEST` for a size or price band the RenoVisor request states (citing the band's `source`),
`CONFIG_OVERRIDE` where a setup states it. A subsidy entry cites, beside its scheme, what its eligibility and
caps read (`calculators/subsidy_inputs.SubsidyInputRecords`): each answer as `subsidy_context.<field>`, of the
origin the caller states (`SubsidyContext.stated_origins`; the RenoVisor translator states the applicant's
keys and the building facts as `REQUEST`), else `ENGINE_DEFAULT` at the context's default value, else
`CONFIG_OVERRIDE`; a measure fact a condition reads as `<subject>.<field>` (its origin from
`stated_provenance["technical_attributes"]`); the size a per-unit amount is priced on; and for a per-kWh
payment the energy sold (`simulation.<carrier>.energy_sold`) and the subject's
`<subject>.share_of_energy_sold`, `SIMULATION_OUTPUT`. Under an explicit `TariffContract`, the bill entries cite the
contract's terms (`tariffs.<id>.<term>`, `calculators/contract_terms.py`): `DATABASE_ENTRY` with the
file's evidence statement for a catalog contract, `IN_MEMORY_DEFINITION` naming the citation otherwise. A
capacity charge entry also cites the peak it bills (`simulation.<carrier>.billed_peak` in kW, `SIMULATION_OUTPUT`,
`CapacityCharge.billed_peak_in_kw`: the annual peak, or the sum of the billing-period peaks).

The figures no entry carries name their records too (cost provenance spec §4.6), as id lists beside the figure in
`lifecycle_costs.json`. Each carrier's operational CO2 mass cites its emission factor and its energy bought
(`lifecycle_co2.operational_provenance_ids_by_carrier`); the sunk cost written off cites, per subject, the replaced
asset's price, size, life and age records (`sunk_cost_provenance_ids_by_subject`; a part of the house
cites its installation year and, replaced after year 0, its age in that year too); the levelized cost of heat cites
the heat it divides by (`delivered_heat_provenance_ids`: the declared `economic_context.annual_heat_demand_in_kwh`
of its stated origin, else `simulation.useful_heat_delivered`, `SIMULATION_OUTPUT`, in kWh/a), which
`explain levelized_cost_of_heat_in_euro_per_kwh` lists as the divisor beside the heat costs, each with the share of its amount that counts. Each scheme maximum
of a subsidy decision, awarded or not, carries the ids of the scheme, its answers and the purchase records its
eligible cost counts (`SchemeMaximum.provenance_ids`, `calculators/subsidy_application.maximum_provenance_ids`; not
serialized). A staged plan composes these by its own rule (`staged_side_figures.PlanSideFigures`): the operational
and heat ids of every stage active in years 1..T, the embodied ids of every stage that installs the subject, the sunk-cost
ids of every stage. A stage that starts after the observation period is none of them: it is not evaluated.

Today every value is `judgement`: no source in the registries stores the passage that states the
number, so none can be checked. The author is `ai` where the statement cites an AI-made source
(`src_ai_estimates`, the AI-transcribed `src_seai_*` statutes), `human` elsewhere; every band
basis is `judgement` and every device price `installed`.

### 3.1 Uncertainty bands — the universal value syntax

Every monetary field accepts either form:

```jsonc
"working_price_in_euro_per_kwh": 0.30                                  // exact (min = best_estimate = max)
"working_price_in_euro_per_kwh": {"min": 0.28, "best_estimate": 0.32, "max": 0.38}  // band
```

Use exact values only for genuinely certain numbers (statutory amounts, contracted tariffs).
Loaders enforce `min <= best_estimate <= max`.

### 3.2 `devices_<COUNTRY>.json` — device costs

One entry per `(component_type, valid_from_year)`. A lookup for year Y picks the entry with the
**greatest `valid_from_year <= Y`** (a 2030 simulation uses the 2026 entries until 2035 entries
exist). To change a price *from a given year on*, add a new entry with that `valid_from_year`
rather than editing an old one — old basis years keep reproducing their published results.

```jsonc
{
  "component_type": "HEAT_PUMP",             // ComponentType enum name
  "valid_from_year": 2026,
  "specific_investment": {"value": {"min": 1100, "best_estimate": 1500, "max": 2100}, "per_unit": "kW"},
  "scaling_exponent": null,                  // economies of scale; linear if null. With 0.6 and "at_size": 8 beside "per_unit",
                                             // the price per kW holds at 8 kW and cost = price * 8 * (size / 8)^0.6
  "fixed_installation_cost_in_euro": 0,
  "planning_cost_in_euro": 0,                // energy consultant, permits — subsidy-eligible
  "removal_cost_in_euro": 0,                 // disposal of THIS device type when it gets replaced
  "maintenance_rate_per_year": {"min": 0.01, "best_estimate": 0.015, "max": 0.025},   // share of gross investment in [0, 1]
  "fixed_operation_cost_in_euro_per_year": 0,  // chimney sweep, metering fee — NOT a rate (scaled by facts.count)
  "service_life_in_years": 18,
  "embodied_co2": {"value": 165.0, "per_unit": "kW"},
  "vat_rate": 0.19,
  "price_basis": "AS_LEGACY",                // see assumptions below
  "energy_related_cost_share": 1.0,          // coupled-cost share for envelope measures, see §3.2b
  "anyway_threshold_years_override": null,   // per-class anyway threshold; envelope ships 5.0
  "price_scope": "installed",                // mandatory on a device row, §3.0a
  "provenance": {                            // mandatory: one block per field, §3.0a
    "specific_investment": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"]},
    "scaling_exponent": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "fixed_installation_cost_in_euro": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "planning_cost_in_euro": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "removal_cost_in_euro": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "maintenance_rate_per_year": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"]},
    "fixed_operation_cost_in_euro_per_year": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "service_life_in_years": {"evidence_class": "judgement", "author": "human", "source_ids": ["src_vdi2067"]},
    "embodied_co2": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "vat_rate": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "energy_related_cost_share": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "anyway_threshold_years_override": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]}
  },
  "notes": "..."
}
```

`maintenance_rate_per_year` and `energy_related_cost_share` are dimensionless shares and must lie in
`[0, 1]` in every band slot; the loader, scenario overlays, and (for maintenance rates)
`ComponentCostFacts.maintenance_rate_override` refuse any negative slot or slot above `1.0`. An
absolute yearly fee (a metering fee, a chimney sweep) belongs in
`fixed_operation_cost_in_euro_per_year` instead.

#### 3.2a Retired flat subsidy shim (§10.1, W2.6)

The pre-catalog flat-percentage subsidy shim is **retired** (owner decision on the PR #799
review): with no subsidy catalog, no subsidy is booked on any path — the evaluator, the
postprocessing bridge, `python -m hisim.economics evaluate`, the reports and the scenario cube
alike. The retired device field has been removed from the data files and `DeviceEntry`. Results
archived before the retirement may still carry its `LEGACY_FLAT` support entries and
`LEGACY_MIGRATION_SHIM` provenance records; both still load and render, and nothing new emits
them. Support is priced from `subsidy_catalog/<COUNTRY>.json` only.

#### 3.2b Building envelope measures (spec Q7)

Insulation measures (external/internal wall, between/over the roof joists, warm roof, top-floor
ceiling, basement ceiling, basement walls, ground-contacting perimeter), triple-glazed windows,
exterior doors, air sealing and ventilation systems are ordinary cost subjects with their own
`ComponentType`s — one per measure of the renovation measure database — sized in **m² of the
respective envelope element**, the door in m² of door (renovisorissues #74), and
`VENTILATION_SYSTEM` per unit. They are *not* simulation components — the building physics
only sees changed U-values — so their
`SubjectCostFacts` are injected into `EvaluationInputs` by whoever defines the variant
(RenoVisor mapping or a system setup), with areas taken from the building's TABULA data and
the achieved `u_value` in `technical_attributes` (the BEG subsidy conditions test it).

Three envelope-specific mechanics, all data-driven:

- **`anyway_threshold_years_override`** (shipped 5.0 for envelope, devices keep the 2 a
  default): if the replaced element had at most this much life left, the anyway-cost credit
  applies.
- **Like-for-like replacements are recognized**: register the old element in the
  `ExistingAssetRegister` with `replaced_by_asset_classes` naming the measure's class (also
  when both are e.g. `WINDOWS_TRIPLE_GLAZED`) — the measure is then charged as an investment and the dead
  element's avoided like-for-like replacement is credited. Without the `replaced_by`
  declaration, a same-class register entry still means "kept" (in a staged plan, for the part it
  belongs to).
- **`energy_related_cost_share`** (coupled costs / Ohnehin-Kosten): when < 1 and the element
  was due anyway, the credit becomes `(1 − share) × gross` — the scaffolding/render share that
  would have been spent regardless — *replacing* the like-for-like credit so the two never
  double count. **Currently shipped as 1.0 everywhere** (deliberate interim decision: the
  mechanism exists and is tested, the data does not use it yet); it is scenario-overlayable
  for sensitivity studies. Acknowledged as a pragmatic simplification of the coupled-cost
  problem.

With 35–50 a service lives inside a 20 a horizon, envelope economics are dominated by the
**residual value** (half the wall insulation cost is credited back at year 20 of a 40 a life)
— that is the intended VDI 2067 treatment, not a bug. The DE catalog contains the BEG EM
envelope schemes (15 % base with per-class U-value conditions + 5 % iSFP bonus, capped at
20 %, mutually exclusive with §35c) and the `building.has_renovation_roadmap` questionnaire entry (iSFP in the German catalog).

`per_unit` is one of `"kW"`, `"kWh"`, `"liter"`, `"m2"` or `null` (absolute price per device);
it must match the `size_unit` the component declares — the pre-run resolution check enforces
this. Adding a **new country** = creating `devices_XX.json` + `energy_prices_XX.json`
(+ optionally `escalation_defaults_XX.json` and CO2 paths); no code changes.

### 3.3 `energy_prices_<COUNTRY>.json` — energy prices

One entry per `(carrier, year)`, same greatest-year-≤ lookup. Two-part tariff with an explicit
CO2 component:

```jsonc
{
  "carrier": "NATURAL_GAS",
  "year": 2026,
  "working_price_in_euro_per_kwh": {"min": 0.08, "best_estimate": 0.10, "max": 0.13},
  "standing_charge_in_euro_per_year": {"min": 140, "best_estimate": 180, "max": 240},   // Grundpreis
  "grid_exit_fee_in_euro": 250,              // one-off when the carrier is dropped
  "emission_factor_in_kg_per_kwh": 0.20,     // per quantity_unit as stored; per kWh once resolved
  "co2_price_exposure": 1.0,                 // share of emissions priced via co2_price_paths.json
  "tax_and_levy_share": 0.25,                // stripped in the MACROECONOMIC view
  "quantity_unit": "kWh",                    // "kWh" | "liter" (oil, diesel) | "ton" (pellets, wood chips)
  "calorific_basis": "GROSS",                // fuel rows only: "GROSS" (gas, hydrogen) | "NET" (oil, pellets, wood chips, diesel)
  "provenance": {                            // one block per field, §3.0a; feed_in_kind on a feed-in row only
    "working_price_in_euro_per_kwh": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"]},
    "standing_charge_in_euro_per_year": {"evidence_class": "judgement", "author": "ai", "band_basis": "judgement", "source_ids": ["src_ai_estimates"]},
    "grid_exit_fee_in_euro": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "emission_factor_in_kg_per_kwh": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "co2_price_exposure": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
    "tax_and_levy_share": {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]}
  }
}
```

**The calorific basis rule:** a fuel row states `calorific_basis`, the calorific value its working
price and emission factor are stated on: the gross (GCV) or the net (NCV). It must be the basis
HiSim reports the fuel on (`hisim.loadtypes.CalorificBasis.reported_for`: GCV for natural gas and
hydrogen, NCV for heating oil, pellets, wood chips and diesel), and every boiler reports its fuel on
it whatever its type, so a price per kWh multiplies kWh of the same basis. The loader refuses a fuel
row without the field or with the other basis, and a row of electricity, its feed-in or district
heating that states one (owner decision of 2026-11-13, bead hisim-boiler-fuel-one-basis-b7e2).

**The CO2 double-counting rule:** if `co2_price_exposure > 0`, the working price must EXCLUDE
the explicit CO2 price (the engine adds `emissions × co2_price(country, year)` from the paths
file). If the working price already contains carbon costs (as the migrated pre-2026 entries
do), exposure must be 0. Never both.

`quantity_unit` says how the **file** quotes the row — `"liter"` for oil and diesel, `"ton"`
for pellets and wood chips, as the cited sources publish them. Nothing is billed in those units:
`CostDatabase.get_energy_price` divides the working price and the emission factor by the
carrier's heating value on its calorific basis (from `PhysicsConfig`) and hands out an entry in EUR/kWh and
kg/kWh, recording the division in the provenance detail (decision D26). Quantities are kWh
everywhere, so the `*_per_kwh` field names are literally true by the time anything reads them.
The `ELECTRICITY_FEED_IN` carrier holds the feed-in remuneration as its working price. Its row
may state `feed_in_kind`: `FIXED_TARIFF` (the default, Germany's EEG: nominal for 20 years, then
`feed_in_escalation_rate`) or `MARKET_LINKED` (Ireland's Clean Export Guarantee, a supplier-set rate
that must reflect the market value of the export, CRU decision CRU202454: no fixed period, it
escalates with the `ELECTRICITY` rate from year 2 on). The revenue cites the row's working price and
its `feed_in_kind`, each with the sources of its own block, and the annualized energy sold.

### 3.4 `co2_price_paths.json` — carbon price trajectories

Named `low`/`central`/`high` paths per country, as year→€/t points with **step interpolation**
(the last defined point ≤ the year applies). Shared EU segments live under `eu_shared` and are
referenced via `include_eu_shared` instead of duplicated. Selected via
`EconomicParameters.co2_price_scenario` (`"none"` disables carbon pricing). A path states one
evidence statement beside its `points` (§3.0a), and so does each `eu_shared` segment
(`{"points": {...}, "source_ids": [...], "evidence_class": ..., "author": ...}`); a year defined
both by a path and by a segment it includes fails loading. A CO2 price entry cites the point that
priced its year, recorded as `co2_price_paths.<country>.<path>@<year>` or
`co2_price_paths.eu_shared.<segment>@<year>` with the statement of the part it comes from. The
ETS2 corridor from 2027 cites `src_expert_eu_ets2_corridor`, an estimate no source states.

### 3.5 `escalation_defaults_<COUNTRY>.json` — price-change defaults

Default nominal escalation rates per carrier and (optionally) per asset class (learning
curves). Fallback chain (§3.2): explicit `EconomicParameters` value → this file → the general
rate. The per-asset-class table ships empty on purpose (spec Q2) until reviewed sources exist.
Each table has its provenance block, `"provenance": {"carriers": {...}, "asset_classes": {...}}`
(§3.0a); a rate taken from the file cites the sources of its table's block.

### 3.6 `sources.json` — the source registry

```jsonc
{"id": "src_hp_survey_2026", "citation": "…", "url": "https://…", "publication_year": 2026,
 "retrieved": "2026-07-07", "kind": "MARKET_SURVEY", "author": "human", "notes": "…"}
```

`kind` ∈ MARKET_SURVEY | STANDARD | STATUTE | MANUFACTURER | LITERATURE | PROJECT_DATA |
EXPERT_ESTIMATE | FIELD_DATA. FIELD_DATA is an aggregate over the costs of completed projects,
delivered under a data agreement; its `citation` names no partner. `author` (mandatory, values as in
§3.0a, with the same `checked` rule) says who entered the entry and its citation. An honestly
labeled guess is fine; a number without provenance is not.
An AI estimate (an EXPERT_ESTIMATE entry of author `ai`) names its batch file in `estimate_batch`:
`hisim/cost_database/estimates/<date>_<name>.json` records the brief, both blind estimates and the
sources read, and `validate` holds every value citing the entry equal to the estimate the file
states, or to the correction or owner decision it records. The format and the two-agent procedure are in `hisim/cost_database/estimates/README.md`;
`src_ai_estimates`, the July 2026 placeholders, is the one AI estimate entry without a batch file.
`retrieved` feeds the 12-month staleness warning; entries referenced by no datapoint are
flagged as orphans. When you add a data entry, either reuse an existing source id or add a
registry entry first.

### 3.7 `perspectives_default.json`, `allocation_DE_2024.json`

The default perspective bundle (§7.1) and the German rented-building allocation parameters:
modernization-levy rates and caps (§559 BGB) with the years within which all increases share the caps, the avoided-maintenance deduction, the apportionable
maintenance share, and the CO2KostAufG tenant/landlord tier table. All legally sensitive —
flagged for legal review (issues #10). The allocation file has one provenance block per rule:
`maintenance_apportionable_share`, `modernization_levy` and `co2_cost_split_tiers` (§3.0a).

### 3.8 `tariffs/*.json` and `spot_series/*.csv`

Tariff contracts (§8.2), referenced by id (the file name without `.json`). Supply kinds FLAT, TIME_OF_USE
(band definitions with weekday/hour masks) and DYNAMIC (references a spot series). One example
ships: `DE_DYNAMIC_SYNTHETIC_2024` on the deterministic `synthetic_reference_hourly.csv`
profile — real EPEX series are not shipped for licensing reasons (spec Q16); drop a
user-supplied CSV of one year's hourly prices (one €/kWh price per line, from 1 January 00:00
standard time) into `spot_series/` instead. Non-energy
components (markup, grid fee, taxes/levies) are stored separately so the macroeconomic view
can strip them. Without an explicit contract, a default flat contract is generated from the
§3.3 price entries — behaviorally identical to the plain price lookup. `id`, `carrier`, `jurisdiction`
(`country`, `region`), `valid_from_year`, `supply`, `standing_charge_in_euro_per_year` and `source_ids` are
required; without a `capacity_charge`, `feed_in` or `controllability_discount` block there is none. An unknown
key is refused, except a `comment`, which any object of the file may carry.

### 3.9 `subsidy_catalog/<COUNTRY>.json` + `questions_<COUNTRY>.json`

Schemes (§5.2) with mandatory `legal_basis` and `url`, an eligibility condition tree
(`all`/`any`/`not` over `{field, op, value}` leaves — no Python eval), a benefit
(SHARE_OF_ELIGIBLE_COST, BONUS_SHARE, LUMP_SUM, PER_UNIT, TIERED_PER_UNIT, TAX_CREDIT, REDUCED_VAT,
SOFT_LOAN, OPERATIONAL), eligible-cost caps per dwelling unit, residential-share proration, and cumulation
rules (group + combined rate cap + excludes). `once_per_dwelling: true` marks a grant the dwelling gets once
over all purchases and stages: within a stage the choice that brings the dwelling the most is taken, and
between stages the first one keeps it, because it is paid when the work is done. Schemes marked so that
exclude each other count as one grant. `aggregate_over_subjects_in_stage: true` shares one amount by size
among what a stage buys of a class instead; a scheme can state only one of the two. `cumulation.not_after`
lists schemes after which this one is not paid in a later stage. Unknown keys and flags other than `true`
and `false` are refused. The two per-unit kinds multiply the measure's
`ComponentCostFacts.size` and must name its unit: `PER_UNIT` is `{amount, size_unit}`,
`TIERED_PER_UNIT` is `{tiers: [{up_to, amount_per_unit}, ...], size_unit, cap_in_euro?}` — ascending
bands, only the last open (`up_to: null`), a closed last band only with a cap. `size_unit` is spelled
as `ComponentCostFacts.size_unit` spells it (`"kW"`, `"kWh"`, `"L"`, `"m2"`, `"-"`); the solver refuses
a measure sized in another unit, and `validate` checks it against the cost database's unit for the
scheme's asset classes. The shipped `DE.json` encodes BEG EM (base 30 % +
speed/income/efficiency bonuses, 70 % cap), §35c EStG (mutually exclusive with BEG) and the
KfW supplementary loan; `AT.json` a lump-sum boiler-replacement grant. Support is priced from
`subsidy_catalog/<COUNTRY>.json` only.

Every context field a scheme's conditions reference must have a localized (de + en) entry in
`questions_<COUNTRY>.json`, or validation fails — that's what keeps the user questionnaire
(§5.7) complete by construction. The catalog itself is only used when
`EconomicParameters.subsidy_catalog_path` is set; otherwise no subsidy is booked.

### 3.10 Scenario overlays — tweaking values without editing files

For "what if" sweeps you usually should **not** edit the database at all. Scenario sets (§4.6)
can overlay individual datapoints by dotted path:

```jsonc
{"axes": [{"name": "hp_price", "field": "devices_DE.HEAT_PUMP.specific_investment",
           "levels": {"central": null, "cheap": {"min": 900, "best_estimate": 1100, "max": 1400}}}]}
```

Overlaid values enter the provenance ledger as `SCENARIO_OVERLAY`, so an explained result names
exactly which numbers were counterfactual. `country` and the dataset paths are deliberately not
sweepable.

---

## 4. Assumptions

### 4.1 Methodology (fixed in the engine, §2–§4)

- **Nominal rates, nominal euros, discounted to year 0.** Defaults: 3 % interest, 2 % general
  escalation. Real-term calculation works by supplying real rates consistently.
- **End-of-year convention** for all flows; replacements at multiples of the service life;
  intra-year discounting is out of scope (monthly figures = annual / 12).
- **Residual value** = straight-line share of the last-installed unit's *escalated* purchase
  price, credited at the horizon (VDI 2067).
- **Kept brownfield assets** cost no investment; their first replacement comes at
  `service_life − current_age`. Replaced assets add the old device's removal cost; their
  written-off book value is reported as `sunk_cost_written_off_in_euro` but kept out of
  decision KPIs; if ≤ 2 years of life remained (`anyway_threshold_years`), the avoided
  like-for-like replacement is credited (Sowieso-Kosten, §4.1).
- **Energy projection** (§8.5): year-1 bills are decomposed into volume effect (escalated with
  the carrier rate), flexibility value (spread escalation rate, default = carrier rate),
  standing charges (general rate), capacity charges (grid-fee rate) and the CO2-price component
  (from the trajectory). EEG-style feed-in stays nominally fixed for its contract duration; a
  market-linked feed-in (Ireland) escalates with the electricity rate.
  Simulations shorter than a year are annualized linearly with a warning.
- **Uncertainty = envelope, not confidence interval** (§3.9): LOW/HIGH are fully correlated
  cheap/expensive worlds. Physical quantities, economic *rates*, service lives and emission
  factors stay exact in v1 (spec Q25); their uncertainty belongs to scenario axes.
- **Choices are made on the BEST_ESTIMATE slot** (subsidy combination, counterfactual selection) and
  then valued in all three slots, so the three results describe one plan.
- **Macroeconomic view** (§4.5): subsidies dropped, tax/levy shares stripped, CO2 damage cost
  (default 250 €/t, UBA) applied to operational emissions. It is a socio-economic research
  view, not a household bill.
- **Zero-sum actor split**: landlord + tenant (+ owner) NPVs sum exactly to the system NPV;
  asserted per slot in tests.

### 4.2 Data assumptions — three vintages of data

**Migrated legacy entries (DE 2018–2024/2050, AT 2025/2040).** Copied 1:1 from the tables of HiSim's former
cost calculation, as degenerate bands (min = best_estimate = max). Known warts are preserved and tracked in
`roadmap/cost_module_issues.md`: VAT status undocumented (`price_basis: "AS_LEGACY"` = "use as-is",
issue Q5/#4), CO2 price embedded in the fuel prices (exposure 0), per-kWh emission factors on
per-ton fuels (#24). The DE/2024 meter fees now use `fixed_operation_cost_in_euro_per_year`
(#1, resolved), and the DE/2018 diesel price
typo (#3) is resolved. Fix the remaining warts in explicit data-review PRs, not silently.

**AI-estimate entries (DE + IE, 2026 and 2035; source id `src_ai_estimates`).** Placeholder
values *for testing only*, created 2026-07-07 (issue #25). They are honest guesses with real
min/best_estimate/max bands and deliberately use the engine's full modeling: CO2-exclusive fuel prices
with `co2_price_exposure = 1.0`, standing charges and grid exit fees, metering fees as fixed
operation costs, filled tax/levy shares, an Irish carbon-tax/ETS2 price path, and learning
curves toward 2035 (PV/battery falling, labor-heavy trades rising; Irish heat-pump installs
~25 % above German). Replace them with reviewed sources before any scientific use — the
`explain` CLI will tell you exactly which results rest on them.

**Statute-derived data** (subsidy catalogs, allocation rules, nEHS/ETS2 path segments). Encoded
from the legal texts as of 2024 with `STATUTE` sources, but **not yet legally reviewed** — the
spec requires a legal review pass before release (issues #10, #11). The ETS2 corridor from 2027
onward is an expert estimate, not statute.

### 4.3 Engine defaults you might want to change

All on `EconomicParameters` (settable per run, per RenoVisor request, or per scenario axis). Every rate
is a fraction, 0.03 for 3 %; one of 1 or more is refused:
`observation_period_in_years` (20), `interest_rate` (0.03), `general_price_escalation_rate`
(0.02), `investment_price_escalation_rate` (0.02), `co2_price_scenario` ("central"),
`co2_damage_cost_in_euro_per_ton` (250), `anyway_threshold_years` (2),
`price_basis_year` (unset, non-staged evaluations read prices at `EconomicParameters.DEFAULT_PRICE_BASIS_YEAR`, 2026,
the year of the reviewed cost rows, in every country and whatever year was simulated; a staged plan
that states its `plan_start_year` takes that year instead, and a staged plan stating neither is
refused (`parameters.price_basis_year.missing`). Both unstated anchors are moved up to the country's
earliest covered device year if they lie before it — see `evaluator.effective_price_basis_year`, and
the resolved year is recorded on the result's `parameters`; the emission factors stand in the energy
price rows and follow the same year. A country or class without a row of that year is priced at its
latest earlier row if one exists; otherwise the lookup is refused),
`apply_subsidies` (True), `allow_counterfactual_billing` (False — rebilling a load profile
under a tariff it was not simulated with must be opted into, §4.6).

Every evaluation records the horizon, the interest rate, the general and investment escalation
rates, the CO2 damage cost, the anyway threshold and the fallback service life of a replaced asset
without a database row (20 a) once in its ledger (`engine_defaults.EngineDefaults`): as
`ENGINE_DEFAULT`, citing `src_expert_engine_defaults`, rated `judgement` by a `human`, when the
run uses the engine's value, and as `CONFIG_OVERRIDE` when the caller set another. Whether the
caller set a value is told by comparing it with the default, so a value set to exactly the default
is recorded as the default; a value a RenoVisor request or a scenario axis sets is recorded as
`CONFIG_OVERRIDE` too. The interest rate and the horizon are the `discounting_parameters` of every
`explain` report. An evaluation whose cost database's `sources.json` lacks a source an `ENGINE_DEFAULT`
record cites fails with `CostDataError` (`EngineDefaults.require_registered`), so a database kept outside
the repository must register `src_expert_engine_defaults`.

---

## 5. Adding things — quick recipes

- **Any new component at all** (§9.2, not optional): declare `cost_relevance` in the class's own
  body — `PRICED`, `METER` or `FREE_OF_COST`. Inheriting a parent's declaration does not count.
  `tests/test_economics_adapter_contract.py::test_every_component_class_declares_cost_relevance`
  fails until you do. Pick `PRICED` for anything that is real hardware even when no database row
  describes it yet: such a component then *fails* every lifecycle-cost run containing it until
  someone adds the row, which is the intended outcome. `FREE_OF_COST` is for controllers, weather,
  load-profile providers, idealized or pass-through helpers and a meter that counts inside the
  house — declaring it for any other hardware silently prices that hardware at zero, which is the
  one thing §9.2 exists to prevent.
- **New component adopts the engine** (Phase 6 pattern, §9.1): set
  `cost_relevance = CostRelevance.PRICED` on the class, implement `get_cost_facts()` (~6 lines:
  asset class, size from the config, unit, KPI tag, optional per-field overrides with an
  `override_source`), and mark the capacity config field with
  `field(metadata={"capacity": True})` so the contract test can verify scaling.
- **New meter**: set `cost_relevance = CostRelevance.METER` and declare in `metered_exchanges()` one
  `MeteredExchange` per carrier it counts at the system boundary: the carrier, the output with its
  import and, if the carrier can also be sold, the output with its export. Each output is in a unit
  of power or energy, or for oil, pellets and wood chips in kg/s; no output serves two exchanges.
  The energy balance and the bill read these outputs. Rule `CB-15` refuses a meter without an
  exchange before a run with lifecycle costs; one that counts heat inside the house, as
  `HeatingMeter` does, declares `FREE_OF_COST` instead.
- **New asset class**: add the `ComponentType`, then device entries for *every* shipped country
  — the coverage-matrix check fails otherwise.
- **New country**: `devices_XX.json` + `energy_prices_XX.json` (+ escalation defaults, CO2
  paths, and — if needed — subsidy catalog with question file). The engine needs no code change;
  if it did, the schema failed (§10.1 Phase 4).
- **New envelope measure in a variant**: add a `SubjectCostFacts` entry (class, m², `u_value`
  in `technical_attributes`) and register the replaced element with
  `replaced_by_asset_classes` — see §3.2b.
- **New subsidy scheme**: append to the country catalog; make sure every context field your
  conditions reference has a question entry, and set `cumulation` correctly. `validate` catches
  the rest.
- **Price update**: new entry with a new `valid_from_year`/`year`; never rewrite history. The
  effect shows up as a reviewable diff of `cost_audit.csv` on the golden scenarios (§9.5).

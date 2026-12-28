# Spec: every cost input states its evidence, and every published cost value lists the inputs behind it

Status: decided (owner, 2026-12-20), nothing is built; no question is open (§8). Owner: Noah. Epic:
hisim-cost-provenance-k3r5 (P2, `economics`, under hisim-economics-engine-cyc). Builds on: the provenance ledger of
`roadmap/cost_spec.md` §3.10 (`hisim/economics/provenance.py`), the source registry (`hisim/economics/sources.py`),
the staged document (`hisim/economics/staged_document.py`, schema 13) and the interface bundle
(`hisim/renovisor/interface/`, owner decision of 2026-12-05).

Every count in this spec was measured on main `8ea7ad664` (2026-12-20) unless it is marked `[survey]` (taken from
the read-only survey of the same day and not re-measured) or `[unverified]`. `file:line` references are against that
commit; line numbers drift, the names do not. The survey and its two scripts are in tag
`measurements/cost-provenance` (§7).

State of the open pull request stack on 2026-12-20, on whose top (`5ebb9d8ba`, #1518) this spec was written: the
files under `hisim/cost_database/`, `hisim/subsidy_catalog/`, `hisim/renovisor/contract/` and
`hisim/renovisor/interface/`, and `provenance.py`, `sources.py` and the calculators are the same there as on
`8ea7ad664`, so the counts hold. Four pull requests of the stack touch the subject:

- #1510 adds the low-temperature radiator row to the **legacy** German and Austrian tables in
  `hisim/components/configuration.py`. It adds no row to the cost database; the Irish row (§4.7) stays missing.
- #1512 replaces the string-keyed `low` / `best_estimate` / `high` dictionaries of the economics by the typed
  `PerSlot` container (`hisim/economics/uncertainty.py`). It changes neither the ledger nor a stored key; step 4
  builds on its `staged_document.py`.
- #1509 removes listed-only measures (those `not_implemented_yet.yaml` accepts without acting on them) from the
  RenoVisor economics. Such a measure has no cost subject and therefore no inputs; the overlay of D9 prices only
  measures the translator acts on.
- #1514 is stacked on #1512 and changes the building model only.

## 1. Problem

The lifecycle cost engine refuses a number without a source id, so every cost input can be traced to a registry
entry. The trace does not say how good the entry is, and it stops before the reader.

1. **Most device prices are AI placeholders, and nothing marks them as such.** `hisim/cost_database/sources.json`
   holds `src_ai_estimates` ("AI Estimates (Claude, July 2026): placeholder ... for testing"), kind
   `EXPERT_ESTIMATE`, no URL. It is cited by 128 of the 167 device rows (DE 64 of 86, IE 64 of 64, AT 0 of 17). The
   same kind is shared by four human entries (`src_expert_migration`, `src_expert_engine_defaults`, `src_capex_32`,
   `src_tariff_synthetic_fixture_2024`). A program can tell an AI estimate from a human one only by the id. The ten
   `src_seai_*_2026` subsidy sources are AI transcriptions of statutes and carry kind `STATUTE` `[survey]`.
2. **Sourcing is per row.** 162 of 167 device rows cite sources for the row as a whole; 5 use `field_sources`. The
   German low-temperature radiator row cites seven sources for five fields; without its `field_sources` nobody could
   say which source backs the price and which the service life.
3. **A citation cannot be checked.** A registry entry is `id, citation, url, publication_year, retrieved, kind,
   notes`. 58 of the 87 entries say "original retrieval date unknown" `[survey]`. No entry stores the sentence that
   contains the number, so neither a person nor CI can confirm that a source states the value the row holds. The
   radiator row shows the gap: its note derives 46.8 / 85.7 / 128.4 EUR/m2 and the row states 46 / 80 / 120.
4. **The ledger has holes.** Seven kinds of cash-flow entry carry no provenance ids (`calculators/co2.py`,
   `calculators/reserve.py`, `calculators/financing_application.py`, `actors.py`: 8 `CashFlowEntry` constructions,
   0 mentions of `provenance_ids`). `ParameterOrigin.ENGINE_DEFAULT` has no recording site, so the interest rate,
   the horizon, the escalation rates and the CO2 damage cost are in no ledger. A replaced asset without a row gets a
   removal cost of 0 without a record (`calculators/context_resolution.py:423-431`). §4.5 lists all breaks.
5. **The frontend sees none of it.** `economics_result.json` says per subject row whether the year-0 investment came
   from a reader quote, the request or the cost database (`investment_origin`), and nothing about energy,
   maintenance, CO2 or subsidy figures. It carries no source id. A reader of a RenoVisor result cannot tell a
   surveyed price from a placeholder.
6. **Real gaps are refused or dodged.** Austria has 17 device rows and lacks 18 asset classes, among them all
   envelope classes; the Netherlands has no cost file (bead hisim-wec7); Ireland lacks the low-temperature radiator
   row, and the RenoVisor translator simulates floor heating instead (`not_implemented_yet.yaml`) `[survey]`.
   `materials.yaml` prices 10 of the 18 envelope measure ids for Ireland and none for another country `[survey]`.

Measured on one RenoVisor run for Ireland (§7): 77 % of the absolute discounted cash flow of the gross perspective
rests on inputs citing only `src_ai_estimates`, 11.5 % on such inputs together with request values, 11.3 % on sourced
inputs.

## 2. Decisions

**D1 — Missing and placeholder costs are filled by estimates an agent makes offline and commits to the cost
database, reviewed in pull requests; no language model is called at run time; this covers devices and envelope
measures, and data from an owning team wins wherever it exists** (owner, 2026-12-20). A committed estimate is
reviewable, reproducible and versioned; a run-time call is none of these. Consequence: a calculation reads estimates
exactly as it reads any other row. This supersedes Q8/Q9 of `roadmap/renovisor/challenges.md` (2026-09-15, "HiSim
estimates no envelope costs"); the pull request that first prices an envelope measure from a HiSim estimate adds the
amendment there. "Owning team" today means the materials team for envelope prices in `materials.yaml`. Estimated
values enter RenoVisor results without a refusal threshold; they are made visible by D4. (The last sentence is implied
by D1 and D4, not stated by the owner in these words.)

**D2 — Every input is rated by evidence class, not by "human or AI"; the four classes are field data, published,
derived and judgement; the author (human, AI, AI checked by a human) is a separate attribute** (owner, 2026-12-20). A
careless human estimate is no better than a careful AI one; what matters to a reader is what stands behind the
number. Consequence: two new closed vocabularies (§3), stored with the data and carried through the ledger. Field
data that pilot partners deliver later is shown as "field data" with no partner name.

**D3 — A citation made by an AI is machine-checkable: URL, retrieval date, a verbatim excerpt that contains the
number, and a hash or an archived copy; a derivation is arithmetic a script recomputes; CI checks both** (owner,
2026-12-20). Consequence: a paywalled source without a stored excerpt counts as judgement. Field data cannot be
checked by URL; its registry entry stores the aggregate statistics with sample size, period, region, statistic, a
reference to the data agreement and a hash of the aggregate file.

**D4 — No percentage shares and no aggregate rating per output value; every published value lists the full set of
inputs behind it (value, unit, evidence class, author, sources), derived from the provenance ledger, in a form the
RenoVisor frontend can display** (owner, 2026-12-20). Shares need an attribution rule for every KPI that multiplies
several inputs, for little value. Consequence: the payload format is a contract with the frontend team: a spec on
renovisorissues before anything is built, and its JSON Schema in `hisim/renovisor/interface/`.

**D5 — The two kinds of uncertainty stay apart: the real spread between buildings belongs in the uncertainty band;
a lack of good data is expressed by the evidence class only and never widens the band** (owner, 2026-12-20).
Example of spread: asbestos doubling the cost of a roof. Consequence: an estimate is not given a wider band because
it is an estimate.

**D6 — The work is done in this order, each step as small stacked pull requests: (1) evidence class and author
fields, every existing row and source re-rated; (2) sources per field instead of per row; (3) the ledger breaks
closed; (4) the per-value input list in the payload; (5) data replacement as a parallel research track** (owner,
2026-12-20). In step 1 the July placeholders become judgement, author AI. In step 3 a missing removal cost fails
instead of becoming 0. Step 5 takes field data first, then systematic published sources (cost functions per
country), then single AI estimates, each with a blind second estimate; a disagreement beyond the band or a breach of
`plausibility_checks.json` goes to a person. Its order: the July placeholders first, then the real gaps (Austria,
the Netherlands, envelope installed prices, the Irish low-temperature radiator), by how much each moves RenoVisor
results.

**D7 — Every device row states what its price covers: `price_scope` is `installed` or `device_only`; no number
changes** (owner, 2026-12-20; was Q1). What the data shows: a device row has a size-dependent price,
`specific_investment`, and three fixed amounts per device, `fixed_installation_cost_in_euro`,
`planning_cost_in_euro` and `removal_cost_in_euro`, which are 0 in all 167 rows and which the engine adds as they
are. `price_basis` does not answer the question: it is about VAT only, its value `AS_LEGACY` means "VAT status
undocumented", and all 167 rows carry it, including the 128 July placeholders whose notes say "final household
prices incl. VAT". No row states in general that installation is included; three state it for themselves (the German
low-temperature radiator, the German door, the Irish door). The magnitudes of the others fit installed prices:
external wall insulation 210 EUR/m2 (DE) and 245 EUR/m2 (IE), triple-glazed windows 750 EUR/m2, heat pump 1500 to
1900 EUR/kW. One doubt: photovoltaics at 750 to 900 EUR/kW is low for an installed household system `[unverified, a
judgement on magnitude]`. Consequence: the July placeholders are declared `installed`, which is what their notes
mean; each migrated row is declared when its source is re-read (D17, bead hisim-cost-reread-human-sources-hc87), and
until then carries `installed` with its price rated judgement. `fixed_installation_cost_in_euro` stays for a genuine
fixed part (bead hisim-4wo2). An estimate brief and a field-data delivery name the scope. Splitting the price into
device and installation was rejected: most sources publish one total.

**D8 — A removal or planning cost of 0 stays a value, rated judgement; the removal costs of boilers and oil tanks
come early in the data track** (owner, 2026-12-20; was Q2). `removal_cost_in_euro` is the cost of disposing of this
device type when it is replaced; `planning_cost_in_euro` is the energy consultant and permits. Both are 0 in all 167
rows, so replacing an oil boiler and its tank costs nothing today. Consequence: no run changes now; the input list
shows "removal cost 0 EUR, judgement"; a missing row still fails (D6). Bead hisim-cost-removal-boiler-oil-tank-6q9x.
Making the fields nullable was rejected: every run that replaces a device would fail until the estimates exist.

**D9 — Envelope price estimates live in a HiSim-side overlay keyed by country, measure id and optionally material
id, with full provenance, used only when the request carries no cost block for the measure; CI fails when the
vendored `materials.yaml` covers an overlay row** (owner, 2026-12-20; was Q3). *Changed 2026-12-22:* the first
version also had every overlay row offered to the materials team in a renovisorissues issue, and a row without its
issue failed loading. The owner dropped that: "the materials team might take some of our prices into their database,
but we'll use the estimates to fill in everything missing so that we can calculate things now. and i'll need an
overview of things they might need to correct." So a row is committed as soon as its estimates agree, no issue is
posted, and the owner passes the team the doubtful entries of `materials.yaml` himself. `hisim/renovisor/contract/materials.yaml` is the materials
team's file: generated from their spreadsheet, vendored and pinned by hash, so HiSim cannot edit it. Its
`measure_costs` section holds 17 rows of euro per m2 for Ireland, keyed by measure and partly by material, covering
10 of the 18 measure ids, with no source field; other countries have none `[survey]`. A measure without a cost block
is "unpriced" today: investment 0 and every total it enters withheld. Consequence: gaps close at HiSim's pace; the
frontend shows no price before the calculation for these measures and learns it from the input list; two places hold
envelope prices until the team covers a row, and the CI check then forces its deletion. The key includes the
material because the team's own rows differ by a factor of two between materials (external insulation: EPS 50 to 70,
wood fibre 90 to 120 EUR/m2), a known difference that a band must not absorb (D5). HiSim's Irish placeholder for
external wall insulation (245 EUR/m2) is about twice the team's rows (50 to 150 EUR/m2); the first overlay pull
request has to explain that before either number is used as an operand. Design: §4.8.

**D10 — The lookup keeps its rule (the newest row at or below the price basis year wins, whatever its evidence);
the first German pull requests of the data track replace the 2026 placeholders by rows derived from the 2024 values
and a price index** (owner, 2026-12-20; was Q4). 19 of the 31 German classes with a 2026 placeholder have a 2024 row
with human sources. Consequence: no result changes through the lookup; German results from 2026 on rest on
placeholders until each is replaced; a derived row inherits the unknown VAT status of its 2024 operand (bead
hisim-cost-data-l07.4). A lookup that prefers better evidence was rejected: it needs an order between the classes,
which D4 avoids. Bead hisim-cost-de-2026-index-derived-3oj5.
**Changed on 2026-12-22** (owner: "Yes, new 2026 prices"): the German placeholders are replaced by new estimates for
2026 by the procedure of §4.7, two blind estimates per value, not by the 2024 values times a price index. The reason:
several 2024 values lie 40 to 70 % below newer pages (a gas boiler for 10 kW 5,760 EUR against 16,800 in the cost
functions of the housing institute IWU), so an index would carry an old error into 2026. The round covers the 19 classes,
the German energy prices of 2026 that cite the placeholder, and the Austrian heat generators, whose rows of 2025 look
as old. The rows of 2024 (Germany) and 2025 (Austria) stay, so calculations for those years do not move. The
placeholders for 2026 and 2035 go. The rule of the lookup stays.

**D11 — An AI judgement estimate is recorded in one batch file per estimate batch under
`hisim/cost_database/estimates/`: date, model, the brief, the sources read with their excerpts, the reasoning per
field and the blind second estimate** (owner, 2026-12-20; was Q5). Consequence: a reviewer can reproduce or
challenge an estimate; the registry entry of the batch names the file. Design: §4.7.

**D12 — A value is "AI, checked by a human" only with a signed `checked` block that a person writes; the loader
refuses `ai_checked_by_human` without it** (owner, 2026-12-20; was Q6). The block holds the person's name, the date
and what was checked. An agent never writes it (the precedent is the plausibility table of bead
hisim-sankey-mpl-plausibility-table-b4d9). Consequence: the claim is attributable; CI tests presence, not honesty.
The approval of a pull request does not count as a check.

**D13 — An input HiSim did not source shows its origin and the source text the request carries, and no evidence
class; class and author for request values are proposed in the contract** (owner, 2026-12-20; was Q7). The origins
concerned: a value of the request (an envelope price band from `materials.yaml`, a stated energy price), a reader's
quote, a scenario overlay and a simulation output. Consequence: a materials-team price appears as "request" with the
team's source string; the renovisorissues spec of §4.6 proposes that the team rates its own values. Step 3 applies the
same rule to the two further origins of values HiSim did not source: `CONFIG_OVERRIDE` (a setup's statement, the
asset register, building facts, values the caller set) and `IN_MEMORY_DEFINITION` (contract terms defined in code).

**D14 — The copy that proves a citation is kept in a private repository on the institute's GitLab
(jugit.fz-juelich.de), beside the group's `hisim-privat`, versioned and access-controlled; HiSim's registry holds
each file's hash and its path in that repository** (owner, 2026-12-20; was Q8). A public web archive was rejected.
Consequence: a citation is checkable by the team only, not by an outside reader; CI of the public repository cannot
fetch the files, so it checks the presence of hash, path and excerpt and the arithmetic, and a second check that
runs where the files are compares each excerpt with its file (§4.3). No copyrighted document is redistributed. Bead
hisim-cost-citation-archive-repo-sh0w (`external`).

**D15 — Every banded value states what its band is based on: `band_basis` is `source_statistic`, `source_range` or
`judgement`** (owner, 2026-12-20; was Q9). The German door price is derived (IWU × index) while its band, 0.5 and
1.5 times the best estimate, is assumed. Consequence: the evidence class rates the best estimate only; one more
field per banded value; the input list shows both.

**D16 — The input list goes into `economics_result.json` and into `result.json`, the latter for the KPIs that use
cost-database inputs such as emission factors; the operational CO2 KPI's label becomes honest in the same step;
both contract changes are one renovisorissues spec** (owner, 2026-12-20; was Q10). `result.json` labels its
operational CO2 KPI `SIMULATED` although the Irish emission factors are July placeholders; the contract's own
definition of `PARTIAL` ("a real computation used at least one mocked or unreviewed input") fits. Consequence: two
documents change, and each has a Rust twin that must write the same sections (beads
hisim-renovisor-rust-engine-4fhq.37 and .43 `[survey]`). Plain HiSim exports (`lifecycle_kpis.json`, the HTML
report) are not part of this decision, except that the report's existing sources table gains the columns class and
author. Bead hisim-renovisor-co2-kpi-label-780o records the wrong label.

**D17 — The citation checks of D3 apply to every existing citation at once, whoever made it; there is no exemption
list** (owner, 2026-12-20; was Q11). 86 of the 87 registry entries were entered by people or migrated, 58 with an
unknown retrieval date `[survey]`, none with an excerpt field. Consequence: no existing value can be rated published
or derived in step 1. The 39 device rows that cite no AI estimate and the energy prices with human sources drop to
judgement, author human, until someone re-reads their sources, stores the excerpts and files the copies; re-reading
them is an early item of the data track (bead hisim-cost-reread-human-sources-hc87). No cost figure changes; what a
reader sees is that almost the whole database is judgement on the day step 4 ships.

**D18 — A KPI of `result.json` with at least one cost-database input of author `ai` is labelled `PARTIAL`, proposed
to the frontend team as HiSim's suggestion** (owner, 2026-12-20). Measured on the Irish mockup over a full year, only
the yearly emissions change; the KPI's `partial_reasons` says which of the two reasons for `PARTIAL` applies
(D25).

**D19 — A cash-flow entry cites only the fields its amount uses** (owner, 2026-12-20): an investment cites price,
size, count, scaling, installation and a zero planning cost, not the row's maintenance rate, service life or VAT
(VAT enters only net-basis subsidies, which cite it). Done before step 4, with no number change.

**D20 — Whoever builds the economic parameters states each value's origin** (owner, 2026-12-20), as step 3e does for
sizes: a stated value equal to the engine default keeps its stated origin, not `ENGINE_DEFAULT`. The RenoVisor
request carries no economic parameters; the backend's staged `--parameters` block states its keys as
`CONFIG_OVERRIDE`, and a scenario that changes a field drops that field's statement. Units: a numeric record
always has one (`calendar year` for years, `1` for shares), a categorical record none.

**D21 — The embodied-CO2 KPI of `result.json` gets an input list too** (owner, 2026-12-20): its inputs (the
material footprint per m2, the thickness it holds for, the installed thicknesses and the areas) are recorded, although they are not cost-database values.

D22 to D28 are HiSim's answers to the open questions of the step-4 proposal (owner, 2026-12-21). They go to the
frontend and backend teams as proposals; the teams may still object.

**D22 — Every input carries a readable English `label`** beside its identifier, e.g. "Photovoltaics, price per kW"
for `devices_IE.PV@2026.specific_investment`, so the frontend shows it without a lookup file. HiSim writes the names (owner,
2026-12-21): committed tables with one English text per field, a display name on every cost row and subsidy scheme,
and the contract's own names for materials; a test fails on a row without a name.

**D23 — The three keys sit inside the document**, not in a second resource: `economics_result.json` grows from
98 kB to 234 kB (20 kB to 35 kB with gzip) with D22 and D24, measured, with no new route and no second fetch.

**D24 — Every row of an annual series gets its own input list**, not one list for the series, so a figure of year 12
shows the inputs of year 12. This covers every series: the annual rows, the cumulative rows (row y lists every year up
to y), the CO2 by year and the comparison's cumulative difference; 25 kB more compact, under 1 kB with gzip, measured.

**D25 — A `PARTIAL` KPI states why in `partial_reasons`**, a list from a closed set (`short_run`,
`unreviewed_input`), instead of the reader parsing the `source` sentence.

**D26 — The request states `evidence_class` and `author` for the values it carries** (price bands, material
footprints from `materials.yaml`), so the materials team rates its own numbers; proposed as a change of the
frontend's contract. The request may state the author `human` or `ai` only: `ai_checked_by_human` stays reserved for
values with a signed `checked` block in HiSim (D12) (owner, 2026-12-21). Until the contract carries them, D13 holds.

**D27 — The keys are `input_values`, `input_sources` and `value_inputs`**: one prefix, general enough for CO2
inputs, and not confusable with the existing `source` and `provenance` keys.

**D28 — An input's band is spelled `{min, best_estimate, max}` in both documents**, one schema for the inputs
table, whatever the spelling of the figures beside it. `result.json` gains a `schema_version` with this change,
so a reader fails loudly on an unknown version instead of testing for a key.

## 3. Terms

- **Input**: one resolved number or categorical choice that enters the cost calculation, i.e. one
  `ParameterProvenance` record of the ledger. Example: `devices_IE.PV@2026.specific_investment` = 900 EUR/kW.
- **Evidence class**: what stands behind an input's best estimate. One of four, with no order between them in code:
  - **field data**: an aggregate over the costs of completed projects, delivered to HiSim under a data agreement and
    not published. Example: the median installed price of 240 external wall insulations of 2023–2025 in one region.
  - **published**: a study, statistic, statute or price list that states the value for exactly this item, country
    and unit, with a checked excerpt (D3, D17). A published study built on project costs (IWU 2015: 1177 buildings)
    is "published", not "field data".
  - **derived**: stated arithmetic on field data or published values, each operand cited. Example: the German 2015
    door price times a construction price index, 1433 EUR/m2 × 149.5 / 80.3 = 2668 EUR/m2.
  - **judgement**: an estimate by an expert or an AI without a source that states the value, including every value
    whose source has no checked excerpt.
- **Author**: who set the value and its citation: `human`, `ai`, or `ai_checked_by_human` (D12).
- **Source**: one entry of a registry `sources.json`: a document, a statute, a data set or an estimate record.
- **Excerpt**: the verbatim text of a source that contains the number, with its place in the source (page, section
  or table).
- **Citation archive**: the private repository of D14 that holds the copies of the cited documents.
- **Derivation**: an arithmetic expression over named operands, each a number with a unit and a source excerpt or a
  reference to another database value, that reproduces the stored value.
- **Uncertainty band**: the `{min, best_estimate, max}` form of a monetary value (`hisim/economics/README.md` §3.1):
  the envelope of a cheap and an expensive world, not a confidence interval.
- **Band basis**: what a band rests on (D15): a statistic of the source or the field data (`source_statistic`, for
  example the 10th and 90th percentile), a range the source gives (`source_range`), or an assumption (`judgement`).
- **Price scope**: what a device price covers (D7). `installed`: what the household pays for the finished job, i.e.
  the device or material, the small parts, labour and commissioning, without planning and without the removal of the
  old device. `device_only`: the device or material alone.
- **Ledger**: `ProvenanceLedger`, the list of inputs of one evaluation; `cost_provenance.json` publishes it. Every
  `CashFlowEntry` carries the ids of the inputs behind its amount.
- **Ledger break**: a place where a value enters a calculation without a record, or an entry is built without ids.
- **July placeholders**: the rows citing `src_ai_estimates`, created 2026-07-07 for testing.
- **Estimate batch**: the estimates one agent run produced, recorded in one file (D11).
- **Correction**, **owner decision**: the two records in a batch file that let a committed value differ from the first
  estimate (§4.7).
- **Blind second estimate**: an estimate of the same item by a second agent that sees neither the first value nor
  the sources the first agent used.
- **Envelope overlay**: the HiSim-owned file of envelope prices of D9. Not to be confused with a scenario overlay
  (`hisim/economics/README.md` §3.10), which is a what-if value.

## 4. Design

### 4.1 The vocabularies (step 1)

String enums in `hisim/economics/evidence_vocabulary.py` (beside `sources.py`, which `provenance.py` cannot import without a cycle), values lowercase as they appear in the data files and the payload:

| Enum | Members |
|---|---|
| `EvidenceClass` | `FIELD_DATA = "field_data"`, `PUBLISHED = "published"`, `DERIVED = "derived"`, `JUDGEMENT = "judgement"` |
| `EvidenceAuthor` | `HUMAN = "human"`, `AI = "ai"`, `AI_CHECKED_BY_HUMAN = "ai_checked_by_human"` |
| `BandBasis` | `SOURCE_STATISTIC = "source_statistic"`, `SOURCE_RANGE = "source_range"`, `JUDGEMENT = "judgement"` |
| `PriceScope` | `INSTALLED = "installed"`, `DEVICE_ONLY = "device_only"` |
| source kind | the seven of `SourceRegistry.SOURCE_KINDS` plus `FIELD_DATA` |

The evidence class and the author belong to a **value**, not to a source: the IWU study is "published" for the 2015
German door price and an operand of a "derived" value for 2026. A registry entry gains `author`: who entered the
source and its excerpts.

Rules the loader enforces (a `CostDataError`, as for an unknown source id today), for every author (D17):

| Statement | Must have |
|---|---|
| `field_data` | at least one source of kind `FIELD_DATA` (§4.3) |
| `published` | an excerpt of a source that is not `EXPERT_ESTIMATE`, whose value and unit equal the stored best estimate, and that source's archive path and hash (§4.3) |
| `derived` | a `derivation` whose operands are excerpts or other database values (§4.3) |
| `judgement` | registered sources; an estimate (author `ai`, or a value no cited source states) also needs a source of kind `EXPERT_ESTIMATE` naming who estimated, when and on what basis, and for author `ai` or `ai_checked_by_human` its batch file (§4.7), named by that entry's `estimate_batch` field. `src_ai_estimates` is the one legacy entry without a batch; a ratchet test pins the number of values citing it, and each data pull request lowers it. An AI transcription of a source that states the value (the Irish subsidy schemes) is no estimate. A value whose cited source states it but has no checked excerpt is `judgement` with those sources alone (§3, D17) |
| `ai_checked_by_human` | a `checked` block: `{"by": "<name>", "on": "<date>", "what": "<what was checked>"}` (D12) |
| a band (`min` ≠ `max`) | `band_basis`; `source_statistic` and `source_range` need an excerpt or a `FIELD_DATA` source that states the two ends |
| a device row | `price_scope` (D7) |

### 4.2 Where the rating is stored (steps 1 and 2)

**Step 1** adds `evidence_class`, `author` and, on a banded value, `band_basis` at the level where sources are
stated today: the row, beside `source_ids`, and inside `field_sources` for a row whose fields differ.
`field_sources.<field>` changes from a list of ids to an object `{"source_ids": [...], "evidence_class": ...,
"author": ..., "band_basis": ...}`; the five rows that use it are rewritten. The fields are mandatory from the first
pull request, in every data file that has `source_ids`: the device, energy price, escalation, CO2 path, allocation
and tariff files and the subsidy catalogue. Device rows also gain `price_scope`.

Re-rating in step 1 (no value changes). Since no existing source has an excerpt or an archived copy (D17), every
existing value is `judgement`; the rows differ in their author:

| Rows and sources | Rated |
|---|---|
| 128 device rows, 34 energy price rows `[survey]`, the Irish escalation file and CO2 paths citing `src_ai_estimates` | `judgement`, `ai`; a field of such a row that cites only a human source (the 2026 door prices) is `judgement`, `human`. The 2035 door prices carry the 2026 price forward with the AI escalation and stay `ai`; the gas rows' emission factor is derived from the AI's value and stays `ai` until step 2 states it per field |
| 39 device rows that cite no AI estimate (DE 22, AT 17; 38 of them migrated from `configuration.py`), the energy prices with human sources, the German and Austrian escalation files and CO2 paths, the allocation rules, the tariff | `judgement`, `human` |
| subsidy schemes transcribed by an AI from `src_seai_*` (45 `[survey]`) | `judgement`, `ai` |
| the German and Austrian subsidy schemes | `judgement`, `human` |
| every band | `band_basis: judgement` |
| every device row | `price_scope: installed` (D7) |
| `src_ai_estimates`, the ten `src_seai_*` entries | registry `author: ai`; every other entry `human` |

A value leaves `judgement` only through a data pull request that stores what §4.1 asks for.

**Step 2** makes the statement per field and removes the row level. Every field of a row that enters a calculation
carries its own block under `provenance`:

```jsonc
"provenance": {
  "specific_investment":       {"evidence_class": "derived", "author": "human", "band_basis": "judgement",
                                "source_ids": ["src_iwu_2015_hinz_component_costs#door_sfh",
                                               "src_destatis_61261_0002_construction_price_index#2026_08"],
                                "derivation": { ... }},
  "service_life_in_years":     {"evidence_class": "judgement", "author": "ai", "source_ids": ["src_ai_estimates"]},
  "maintenance_rate_per_year": { ... }
}
```

`source_ids` and `field_sources` at row level are removed in the same pull request, with no fallback: a field
without a block fails loading. A field left to its loader default needs a block too, since the default enters the calculation; unit
qualifiers, row keys and `price_basis` (read by no calculator) get none, and `band_basis` is refused on a value that
is not a band. Per-field blocks apply to the device, energy price, escalation (`carriers`, `asset_classes`) and
allocation rows. CO2 paths, tariff contracts and subsidy schemes keep one statement per row: each is one object set
by one source, and tariffs share their schema with the contracts embedded in stored `economic_inputs.json`. The fields are those `DeviceEntry` and `EnergyPriceEntry` hand to a calculator; the
loader derives the list from the dataclass, so a new field cannot be added without its block. This closes the two
unchecked loader points of bead hisim-mlpl (keys of `field_sources`, the unit of embodied CO2 equal to the
investment's); its third point, a ledger record for the embodied CO2 booked, is step 3. The files grow: 167 device rows with
about ten blocks each. A row default was considered and rejected, because it restores the ambiguity step 2 removes.

`ParameterProvenance` gains `unit` (a string such as `EUR/kW`, taken from the entry's `per_unit`; the ledger has no
unit today and D4 needs one), `evidence_class`, `author`, `band_basis` and `derivation`. `DATABASE_ENTRY` records
always carry class and author. `cost_provenance.json` writes them; `ProvenanceLedger.from_json` reads an archived
ledger without them as `None`.

### 4.3 Checkable citations and derivations (D3, D14, D17)

A registry entry that backs a `published` value or an operand gains the fields below (the excerpt text, the ids and
the paths in this section's examples illustrate the shape; they were not read from the sources):

```jsonc
{"id": "src_...", "citation": "...", "url": "https://...", "retrieved": "2026-12-20", "kind": "LITERATURE",
 "author": "ai",
 "archive_path": "DE/iwu_2015_hinz_component_costs.pdf",   // path in the citation archive (D14)
 "content_sha256": "…",                                    // hash of that file
 "excerpts": [{"id": "door_sfh", "locator": "Section 2.4",
               "text": "… 1433 …", "quoted_number": "1433", "value": 1433.0, "unit": "EUR/m2"}]}
```

A value cites the excerpt, not only the source: `"source_ids": ["src_...#door_sfh"]`. A paywalled source is treated
like any other: with a copy in the archive and an excerpt it can back a `published` value; without them the value
is `judgement`.

A derivation is data, never Python:

```jsonc
"derivation": {"expression": "price_2015 * index_2026 / index_2015",
               "operands": {"price_2015": {"source": "src_iwu_2015_hinz_component_costs#door_sfh"},
                            "index_2026": {"source": "src_destatis_61261_0002_construction_price_index#2026_08"},
                            "index_2015": {"source": "src_destatis_61261_0002_construction_price_index#2015_02"}},
               "band": {"min": "0.5 * best_estimate", "max": "1.5 * best_estimate"},
               "rounding_in_significant_digits": 4}
```

An operand is an excerpt or a path to another database value (`devices_DE.HEAT_PUMP@2024.specific_investment`). The
expression grammar is numbers, operand names, `+ - * /` and parentheses.

The checks are functions in `hisim/economics/validation.py`. Two commands run them:

| Check | Command | Where and who | Verifies |
|---|---|---|---|
| repository check | `python -m hisim.economics validate` | every pull request, in the public CI (`tests/test_economics_data_and_integration.py`) | the loader rules of §4.1; every `quoted_number` occurs in its excerpt text and equals `value`; a `published` value's best estimate equals its excerpt's value in the same unit; every derivation recomputes to the stored value within its stated rounding; every source with excerpts has an `archive_path` and a well-formed `content_sha256` |
| archive check | `python -m hisim.economics validate --citation-archive <checkout>` | (1) the author of a data pull request, before opening it, who states the result in the description; (2) the pipeline of the citation archive on jugit, on every push there and once a day against HiSim's `main`; the cost-data owner maintains that repository and receives its failures | for every source with an `archive_path`: the file exists in the checkout, its SHA-256 equals `content_sha256`, and its text (PDF or HTML, whitespace normalised) contains every excerpt of the source |

The archive check runs where the files are, so no token of the private repository is stored in the public
repository. The checkout is an argument of the command, not an environment variable. A daily failure is turned into
a bead by the cost-data owner; it fails no pull request of the public repository. The person who signs a `checked`
block (D12) has run the archive check for that value. Whether the group's `hisim-privat` exists under that name and
who has access was not checked for this spec `[unverified]`; the set-up is bead
hisim-cost-citation-archive-repo-sh0w.

A `FIELD_DATA` registry entry carries, in place of URL and excerpt:

```jsonc
{"id": "src_field_data_external_wall_ie_2026", "kind": "FIELD_DATA", "author": "human",
 "citation": "Field data: completed renovation projects (anonymous)",
 "number_of_projects": 240, "period_start_year": 2023, "period_end_year": 2025, "region": "IE",
 "statistics": {"best_estimate": "median", "min": "p10", "max": "p90"},
 "data_agreement_reference": "…", "aggregate_file_sha256": "…"}
```

No partner name appears in any file HiSim writes; `citation` is what a reader sees. The aggregate file is kept in
the citation archive or with the party the agreement names, as the agreement says; the public repository holds the
statistics and the hash. The loader refuses a `FIELD_DATA` entry that lacks one of these fields.

### 4.4 Bands and evidence stay apart (D5, D15)

The band of a value states spread between buildings; the evidence class rates the best estimate; `band_basis` says
what the band rests on. No rule of the loader, the estimate procedure (§4.7) or the display derives the band from
the class or the class from the band. A field-data value takes its band from the statistics its source states
(`source_statistic`); an estimate's band is `judgement` and is not widened because the value is an estimate.

### 4.5 Closing the ledger breaks (step 3)

One small pull request per row or group of rows. Step 3 also found values read without a record that the table
below did not list; the last pull request records them too: `vat_rate`, `energy_related_cost_share`,
`anyway_threshold_years_override`, `scaling_exponent`, the service-life lookup of `staged.py` and the one of
`renovisor/economics.py` (`UnknownAge.service_life`, which dates installations). Part 3c found more: the emission factor behind the
`ENERGY_CO2_PRICE` entries, the allocation's CO2 split share and apportionable maintenance share, the living area,
cold rent and building emissions that set the levy caps and the CO2 tiers (stated in the economic context, so
recorded as `CONFIG_OVERRIDE` until the adapter that builds the context passes their origin, e.g. `REQUEST` for
RenoVisor), and the `tax_and_levy_share` the macroeconomic view strips. Loan flows cite the loan terms and
the year-0 entries their principal is netted from; the levy cites every parameter of its rule and its whole basis;
emission factors are recorded for every billed carrier. Part 3d adds four engine defaults for a subject or country without data: the VAT rate
and the energy-related cost share without a device row (0 and 1), the tenant CO2 share without a tier (1) and the
apportionable maintenance share without an allocation file (0). It leaves for the last two parts: a cost subject's
size and count and the economic-context facts, whose origin only the adapter knows; the terms of an explicit tariff
contract; the subsidy context answers that decide eligibility and caps; the energy sold under an operational
subsidy and the staged plan's share of energy sold (`SIMULATION_OUTPUT`). Some records stand uncited in a given
perspective (the VAT rate of a subject no net-cost scheme concerns), so the completeness test asks for at least one id per
entry and a record for every read, not a citation of every record. After the last one, a test asserts that every `CashFlowEntry` of
the reference setups carries at least one id and that no calculator reads a database value without a record.

| Break | Where | Fix |
|---|---|---|
| Engine defaults unrecorded: interest rate, horizon, general and investment escalation, CO2 damage cost 250 EUR/t, anyway threshold, fallback service life 20 a | `EconomicParameters`, `ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS` | recorded once per evaluation as `ENGINE_DEFAULT` when the value equals the default, else as `CONFIG_OVERRIDE` (`EconomicParameters` does not record who set a value, so a scenario axis or the backend's staged parameters also count as an override); `ENGINE_DEFAULT` loses its exemption from citing sources and cites `src_expert_engine_defaults`, class `judgement`, author `human`, until the data track sources each one |
| Escalation rates | `calculators/escalation.py`; `CostDatabase.get_escalation_defaults` returns empty defaults for a country without a file | the rate applied to an entry is a record on that entry, the feed-in, spread and grid-fee rates included; the fallback to the general rate is recorded as the engine default it is |
| CO2 price path | `calculators/energy.py` | the path points used are records on the `ENERGY_CO2_PRICE` entries; each `eu_shared` segment becomes an object of `points` and its own statement, and the ETS2 corridor, for which no published source exists, cites `src_expert_eu_ets2_corridor` (judgement) |
| Interest rate and horizon | `ProvenanceReport.discounting_parameters`, which nothing fills | filled from the two records above |
| Financing | `calculators/financing_application.py`: loan disbursement, interest, principal, financing subsidy | each entry cites the loan terms it was computed from (request or scheme record) |
| Subsidies | subsidy records resolve only against the subsidy registry; the modernisation levy (`actors.py`) and the replacement reserve (`calculators/reserve.py`) carry no ids | the two registries are resolved together for the input list; levy and reserve entries cite the allocation rule and the entries they are computed from |
| CO2 damage | `calculators/co2.py` | the entry cites the damage cost record and the emission records |
| Embodied CO2 | no record (bead hisim-mlpl) | `embodied_co2` is a provenance field like any other (§4.2); since it enters no euro amount, its ids live in `lifecycle_costs.json` under `lifecycle_co2.embodied_provenance_ids_by_subject` (decided 2026-12-20), and the staged plan's CO2 result gains them, with its sunk-cost and operational ids, in the second step-4 preparation |
| Residual values | computed from investment and service life | the entry carries the ids of both (already so; step 3 pins it with tests) |
| Removal cost of a replaced asset | `context_resolution.py:423-431`: a raw lookup, 0 when the row is missing | a recorded lookup; a missing row fails with `CostDataError` (D6); a stated 0 stays a value (D8). A register entry that states the old asset's price (`replacement_cost_override_in_euro`) may state `removal_cost_in_euro` beside it; without a row and without that field the run fails (decided 2026-12-20) |
| Old asset's price and life for sunk cost and anyway credit | `context_resolution.py:505-523` | recorded lookups |
| Installation and planning cost from the entry | `context_resolution.py:357-362`, taken without an id | recorded |
| An override's source is a sentence | `source_ids=("inline:<text>",)` | an override, a register statement, a building fact or a value the caller set carries its origin and the caller's `source_text`, with no evidence class or author (D13); new `inline:` ids are refused, archived ones still load; the RenoVisor translator passes the request cost band's required `source` as the `source_text` of a `REQUEST` record (`COST_SOURCE_KEY`, dropped before step 3) |

### 4.6 The input list of a published value (step 4, D4, D13, D16)

Derived, not stored: the inputs of a value are the union of the records of the cash-flow entries the value is built
from, which `LifecycleCostResult.explain` already computes for six value paths. A value that is not built from
entries (delivered heat, payback year) lists the inputs of the values it is computed from. An input of an origin
other than the cost database (a request value, a reader's quote, a scenario overlay, a simulation output) is listed
with its origin and the source text the request carries, and `evidence_class` and `author` null (D13).

Some figures are not built from cash-flow entries and cite records directly: operational CO2 per carrier
(emission factor, energy bought), the sunk cost per subject (the replaced asset's price, size, life and age), the
maximum of every subsidy scheme, awarded or not, the billed peak of a capacity charge, and the delivered heat the
levelized cost of heat divides by (`divisor_parameters`). They carry their ids beside the figure
(`operational_provenance_ids_by_carrier`, `sunk_cost_provenance_ids_by_subject`, `delivered_heat_provenance_ids`).
The embodied-CO2 KPI of `result.json` rests on no value of the cost database (D21); its records live in the RenoVisor KPI
block's own ledger (`KpiBlock.inputs`), since `hisim/economics` may not import
`hisim.renovisor`.

Built on 2026-12-21 as agreed with the frontend team on renovisorissues #145, under the key names `input_values`,
`input_sources` and `value_inputs` (D27); the binding text, its schema, the name tables and a worked example are
`cost-inputs.*` of the interface bundle, and `cost-inputs.md` §9.2 lists where the build differs from the sketch below
and from #145. The sketch as proposed, to be agreed with the frontend team in one renovisorissues spec before any code (D4,
D16; bead hisim-cost-inputs-contract-spec-crpz). The same three sections are added to `economics_result.json` and to
`result.json`; no existing key changes:

```jsonc
"input_values": [
  {"id": 12, "parameter": "devices_IE.PV@2026.specific_investment",
   "value": {"min": 750, "best_estimate": 900, "max": 1150}, "unit": "EUR/kW",
   "origin": "DATABASE_ENTRY", "evidence_class": "judgement", "author": "ai", "band_basis": "judgement",
   "price_scope": "installed", "source_ids": ["src_ai_estimates"], "derivation": null, "checked": null,
   "detail": null}
],
"input_sources": [
  {"id": "src_ai_estimates", "kind": "EXPERT_ESTIMATE", "citation": "…", "url": null, "retrieved": "2026-07-07",
   "excerpts": [], "field_data": null}
],
"value_inputs": {
  "/plan/total_npv_in_euro": [3, 4, 12, 13, 17],
  "/plan/by_subject/0/investment_in_euro": [12]
}
```

`value_inputs` maps the JSON pointer of each figure of the document to the sorted ids of its inputs; every row of a
series has its own list (D24). One table plus id lists keeps the documents small: on the Irish mockup after the
step-4 preparation, 143 to 195 inputs per perspective, 1 to 11 per cash-flow entry, and the three sections add about
136 kB to `economics_result.json` (15 kB with gzip), labels and per-row lists included. In `economics_result.json` an id is the input's index in the
`cost_provenance.json` beside it; `result.json` copies the inputs it cites from two ledgers (the cost ledger and the
KPI block's own) into one table and numbers them itself. The shape is the draft of the interface-bundle files
`cost-inputs.*`, proposed to the frontend and backend teams before any code. No share, no weight and no rating of a value is
written (D4). `input_sources` carries the citation, the URL and the excerpts, never `archive_path`: the archive is private
(D14).

- **`economics_result.json`**: every figure built from cash flows gets a pointer. Since schema version 14.
- **`result.json`**: the KPIs that use cost-database inputs get a pointer: the operational CO2 KPI (emission factors
  per carrier, read from the cost engine's `lifecycle_co2` accounting) and the embodied CO2 KPI. The other KPIs are
  simulation results and get none.
- **The Q21 label of a KPI** stays the contract's vocabulary (`SIMULATED`, `MOCKED`, `PARTIAL`). Proposed rule for
  the renovisorissues spec: a KPI with at least one cost-database input of author `ai` is `PARTIAL`, which is the
  existing definition ("at least one mocked or unreviewed input") applied; an input of author `human` or
  `ai_checked_by_human` counts as reviewed, unless the owner only chose it between two AI estimates (§4.7). The rule
  does not read the evidence class, so it is no rating
  of the kind D4 excludes. With today's data the Irish operational CO2 KPI becomes `PARTIAL` (bead
  hisim-renovisor-co2-kpi-label-780o).
- **Rust twins**: the Rust ports of both documents write the same sections; a twin without them fails its parity
  check.

The interface bundle gains the four files its convention asks for (`cost-inputs.md`, `cost-inputs.core.md`,
`cost-inputs.schema.json`, `cost-inputs.example.json`), covering both documents. Since `hisim/economics` may not
import `hisim.renovisor`, the engine validates `economics_result.json` against
`hisim/economics/economics_result.schema.json` as today, and a test under `tests/renovisor/` holds the bundle's
schema equal to the matching definitions there, until bead hisim-renovisor-translator-epc.31 moves the whole schema
into the bundle.

### 4.7 Replacing the data (step 5, in parallel)

One data pull request per asset class and country, or per carrier and country. Each one that changes a value is a
result-changing change (`system_docs/results_and_interfaces.md`).

Sources, in this order of preference:

1. **Field data** from pilot partners, as §4.3 stores it, for the measures they deliver.
2. **Systematic published sources**, one per country where one exists, so that all classes of a country share a
   method and a price level:
   - Germany: IWU, Hinz (2015), "Kosten energierelevanter Bau- und Anlagenteile bei der energetischen Modernisierung
     von Altbauten" (cost functions from 1177 buildings; already in the registry as
     `src_iwu_2015_hinz_component_costs`), and IWU's re-basings to the price levels of 2020 (Koch et al. 2021) and
     2022/2023 (Müller et al. 2024). Both follow-ups were found on iwu.de by title on 2026-12-20; their content was
     not read.
   - The Netherlands: the RVO/Arcadis "kostenkentallen" for energy-saving measures in existing dwellings. The RVO
     page and the 2017 report were found by title on 2026-12-20; the current tables and their licence were not read.
   - Another country's value times a price-level index, class `derived`: Eurostat publishes price level indices for
     construction, residential buildings among them (purchasing power parities, table `prc_ppp_ind_1`). Found on
     2026-12-20; whether the table is fine enough for single trades was not checked.
   - Ireland and Austria: no systematic cost study is named here `[unverified: none was searched for]`; finding one
     is the first task of the track for these countries.
3. **Single AI estimates**, class `judgement`, each with a blind second estimate. The procedure:
   - Two agents with separate contexts estimate the same field with the same brief (item, country, year, unit,
     price scope). The second sees neither the first value nor its sources.
   - The estimates agree when each best estimate lies inside the other's band. The first estimate is committed.
   - They disagree otherwise. A disagreement, or a new WARN or FAIL of the plausibility panel
     (`hisim/cost_database/plausibility_checks.json`: effective carrier prices, equivalent annual cost per m2,
     levelized cost of heat, maintenance-to-investment ratio, band width) on the reference setups run with the new
     row, sends the item to a person; nothing is committed until that person decides.
   - A band is never widened to make two estimates agree (D5).
   - A committed value may differ from the first estimate in two cases only, each recorded in the batch file beside the
     untouched estimates (table below).

The batch file of D11, `hisim/cost_database/estimates/<date>_<name>.json`, one per agent run, named by the batch's
registry entry (kind `EXPERT_ESTIMATE`, author `ai`):

```jsonc
{"batch": "2027-01-15_ie_heat_generators", "date": "2027-01-15", "model": "<model name>",
 "brief": "<the text both agents were given: item, country, year, unit, price scope>",
 "estimates": [
   {"parameter": "devices_IE.HEAT_PUMP@2026.specific_investment", "unit": "EUR/kW",
    "value": {"min": …, "best_estimate": …, "max": …},
    "sources_read": ["src_...#excerpt_id"], "reasoning": "<one paragraph per field>",
    "second_estimate": {"value": {…}, "sources_read": [...], "reasoning": "…", "agrees": true}}]}
```

The repository check holds each committed `judgement`, `ai` value equal to the estimate its batch file states. A field
stored as one number equals the best estimate; a banded field equals the whole band. An entry may hold one of two
blocks that state another value, which the committed value must then equal
(`hisim/economics/estimate_rulings.py`):

| | `correction` | `owner_decision` |
|---|---|---|
| for | a factual error in a rule or in arithmetic that both estimates share; never a different judgement | a value the owner chose after a disagreement, or where a correction does not fit the bands |
| the two estimates | agree | may disagree; `agrees` states it |
| holds | the error, the original value, the corrected value, the calculation, and per page its registry id and the excerpt that proves the error | the decided value with its band, the date, the owner's wording, the registry id of the decision |
| refused when | the corrected best estimate lies outside either band, the band grows, the original value is not the first estimate, a text is missing, or the registry entry has no address or does not quote the excerpt | the wording is missing, the date lies before the batch, or the registry entry is not an `EXPERT_ESTIMATE` of author `human` whose citation says "a decision, not a check of the sources" |
| the row | its note says that no second estimate confirms the correction | the value has the author `human` and cites the batch and the decision |

An exact estimate, such as a VAT rate, has no band, so its correction is always the owner's case. Both blocks exist for
fields of device and energy price rows only: the rates of an escalation table and the points of a CO2 price path share
one statement of sources, so a single number of them cannot cite a decision, and the loader refuses the block.

A decided value has the author `human`, because a person set it (§3). It is not `ai_checked_by_human`: choosing between
two estimates is no check of their sources (D12), and the cited decision says so. Published KPIs therefore count a value
that cites a decision (`src_owner_decision_…`) as unreviewed (`hisim/renovisor/interface/cost-inputs.md`).

Until bead
hisim-cost-citation-checks-6doj adds excerpts, `sources_read` names registry ids without `#excerpt`. The procedure
and the brief template are in `hisim/cost_database/estimates/README.md`; the plausibility step is a person's check
there, since the panel needs simulated reference setups.

Order of work:

1. **The existing human sources are re-read** (D17; bead hisim-cost-reread-human-sources-hc87): for the 39 device
   rows and the energy prices with human sources, the document is filed in the citation archive, the excerpt stored
   and the value re-rated `published` or `derived`, or left `judgement` where the source does not state it; the
   row's `price_scope` is confirmed or corrected (D7). This needs the citation archive (bead
   hisim-cost-citation-archive-repo-sh0w) and changes no value unless a source contradicts a row, which is then its
   own result-changing pull request.
2. **The July placeholders** (bead hisim-cost-data-l07.7), sorted by the share of the absolute discounted cash flow
   the input carries in the RenoVisor reference runs. The one run measured so far (§7) gives, for Ireland: heat pump
   32.6 %, electricity price 23.9 %, feed-in 11.3 % (sourced, to be re-read), heat distribution 10.1 %, buffer
   storage 7.9 %, photovoltaics 6.6 %, external insulation 5.2 % (request band), hot-water cylinder 2.3 %. For
   Germany the 2026 rows are estimated anew instead of derived with an index (D10 as changed on 2026-12-22, bead
   hisim-cost-de-2026-index-derived-3oj5). The removal costs of boilers and oil tanks (D8, bead
   hisim-cost-removal-boiler-oil-tank-6q9x) belong to this group.
3. **The gaps**, in the same order of weight: envelope installed prices where `materials.yaml` has none (§4.8); the
   Irish low-temperature radiator, whose row ends the floor-heating substitution in the translator (bead
   hisim-cost-ie-lt-radiator-row-nddy, with hisim-renovisor-translator-epc.1); the Netherlands, which has no file
   (bead hisim-wec7); Austria, 18 asset classes without a row, the envelope classes among them (bead
   hisim-cost-at-missing-classes-e9vw).

Escalation defaults and CO2 paths (beads hisim-cost-data-l07.6, hisim-ie-escalation-sourced-ypgq), envelope embodied
CO2 (hisim-cost-data-l07.10) and the AI-transcribed Irish subsidy schemes (hisim-economics-engine-cyc.2) follow the
same rules under their own beads.

### 4.8 The envelope overlay (D9)

`hisim/renovisor/envelope_cost_overlay.yaml`, under `hisim/renovisor/` because its keys are the contract's measure
and material ids:

```yaml
- country: IE
  measure: basement_ceiling_insulation
  materials: null                     # or a list of material ids of materials.yaml; null prices any material
  price_in_euro_per_m2: {min: …, best_estimate: …, max: …}
  reference_thickness_in_mm: 100      # the layer the price holds for; null for windows and external_doors
  price_scope: installed
  provenance: {evidence_class: judgement, author: ai, band_basis: judgement, source_ids: [src_...]}
```

- **Rows.** One row per material group: `materials` is a list, as in `materials.yaml`, so materials of one price
  are one row. Two rows of one country and measure may not share a material, and only one may
  price any material. A row states the scope `installed` only, since the translator books no installation beside an
  envelope price, and no `derivation` until a check recomputes the overlay's.
- **Use.** The translator prices an envelope measure from the request's cost block when it has one, exactly as
  today. Without a block it looks for an overlay row of the request's country and the measure, first one naming the
  layer's material, then the one with `materials: null`. With a row, the subject is priced from it and the provenance
  block travels with the override into the ledger: the override is stated as a `DATABASE_ENTRY` with the row's
  location, sources, class, author, band basis and price scope (`StatedDataEntry`), because HiSim sourced it, unlike the stated
  values of §4.5, last row. Without a row the measure stays unpriced as today.
- **Thickness** (owner, 2026-12-22: "Yes, this rule (Recommended)"; "Scale, and ask for the field (Recommended)"). A
  price per m2 used for every thickness makes a thicker layer free. So a price is a fixed part plus an amount per
  centimetre (`hisim/renovisor/insulation_price_growth.yaml`). A row's price grows by the amount in euro from its
  reference thickness. The request's price names no thickness; it is taken to hold for the measure's usual one and
  grows by the share of the job that grows, and the result says so. The best estimate grows by the amount in euro; the
  lower and the upper end are multiplied by their own ratio, which keeps the lower end of a thin layer above zero
  (owner, 2026-12-24). The amounts come from the Dutch RVO cost sheet,
  which prices one job at several thicknesses; where it has no such series, one agent estimated them, with a band, and
  the next blind round estimates them again (bead hisim-insulation-amounts-per-cm-blind-5e27).
- **Sources.** The overlay's source ids resolve against `hisim/cost_database/sources.json`; the same loader rules
  and checks apply (§4.1, §4.3).
- **Retirement.** The loader refuses an overlay row when the vendored `materials.yaml` has a `measure_costs` row
  for its country and measure that prices one of its materials (a team row without a material prices every material,
  and so does an overlay row with `materials: null`, which stands only where the team prices nothing), and a test under `tests/renovisor/` loads the shipped file. The contract refresh
  that brings the team's price therefore deletes the row.
- **No offer** (owner, 2026-12-22, D9). A row names no issue. What the team might need to correct in `materials.yaml`
  is tracked by bead hisim-envelope-overlay-offer-materials-team-j8l3 (`external`).
- **The existing envelope rows** of `devices_<C>.json` keep supplying service life, maintenance rate and embodied
  CO2 of an envelope subject, as today, rated like every other row.

Bead hisim-envelope-cost-overlay-k5sy.

## 5. What changes and what does not

- Results: steps 1, 2 and 4 change no cost figure. Step 3 changes no number of a run that finishes today. A replacement of
  an asset whose class has no row already fails today at the sunk cost, unless the register states the old asset's
  price; such a register entry must now also state its removal cost, where it booked 0 before. No RenoVisor request
  is affected: its only register price, the energy-management controller, has an Irish row. Every data pull request of
  step 5 that changes a value changes cost results for its country and class; the overlay turns envelope measures
  from unpriced into priced, so totals that are withheld today appear.
- What a reader sees: after step 1 every existing value is rated `judgement` (D17), with author `ai` for the July
  placeholders and `human` for the rest, among them the 39 device rows and the energy prices with human sources. The
  operational CO2 KPI of `result.json` changes its label from `SIMULATED` to `PARTIAL` for every country whose
  emission factors are July placeholders (Ireland today), in step 4.
- Public interfaces: `devices_*.json`, `energy_prices_*.json` and the other data files gain mandatory fields (step
  1) and lose `source_ids` and `field_sources` at row level (step 2), so a cost database kept outside the repository
  must be migrated, and so must its `co2_price_paths.json`, whose `eu_shared` segments become objects (step 3); `sources.json` gains fields; `cost_provenance.json` records gain five keys;
  `economics_result.json` (schema 14) and `result.json` gain three sections each, announced on renovisorissues with
  the spec of §4.6; the Rust twins of both documents follow. `python -m hisim.economics validate` gains the argument
  `--citation-archive`.
- Documents: `hisim/economics/README.md` §3.2, §3.6 and §4.2; the kind list in `roadmap/cost_spec.md` §3.10; the
  amendment to Q8/Q9 in `roadmap/renovisor/challenges.md`; `hisim/renovisor/how_to_use.md` for the overlay.
- Goldens and twins: no KPI golden moves in steps 1 to 4 (no golden stores `cost_provenance.json` or
  `economics_result.json`); the byte golden `tests/goldens/lifecycle_report.html` gains a row in its sources table
  when a step registers a source (step 3); re-bless through `golden-update.yml` for each data pull
  request of step 5 that moves a golden cost KPI.
- Unchanged: the lookup rule (D10), the band arithmetic, the legacy cost KPIs of `all_kpis.json` and their
  placeholders, the legacy tables of `hisim/components/configuration.py`.

## 6. Verification

- Unit tests of the pure functions: the loader rules of §4.1 (one refusing case per rule, among them
  `ai_checked_by_human` without a `checked` block and a band without `band_basis`), the derivation parser and
  recomputation (including a refused expression that is not arithmetic), the excerpt check, the archive check on a
  temporary directory (a missing file, a wrong hash, an excerpt the file does not contain), the `FIELD_DATA` entry
  check, the union that builds `value_inputs`, the KPI label rule.
- Data tests in `tests/test_economics_data_and_integration.py`: the shipped database passes the repository check; no
  value is rated `published` without an excerpt, an archive path and a hash; after step 2 no row has row-level
  sources; every committed AI estimate equals its batch file, or the correction or owner decision the file records.
- Ledger completeness (step 3; `tests/economics/test_ledger_completeness.py` and, marked `system_setups`,
  `tests/test_ledger_completeness_runs.py`): on the reference setups every cash-flow entry has at least one id; every
  record has an evidence class or one of the origins D13 lets go without one (`REQUEST`, `CONFIG_OVERRIDE`,
  `SCENARIO_OVERLAY`, `SIMULATION_OUTPUT`, `IN_MEMORY_DEFINITION`), the ledger itself refusing an unrated
  `DATABASE_ENTRY` or `ENGINE_DEFAULT`; and a test-only read tracker holds every read of a device row, price row,
  escalation rate or CO2 path point during an evaluation to a record of the same parameter. The tracker sees only
  the paths the reference setups exercise, and not tariff catalogs, allocation files or subsidy schemes.
- Payload (step 4): both documents validate against their schemas; every pointer in `value_inputs` resolves to a
  figure of its document, every figure built from cash flows has a pointer, every id resolves in `input_values`, every
  source id in `input_sources`; no `archive_path` is written; `tests/renovisor/` holds the bundle's example to the schema
  and to the generator.
- Overlay (D9): the retirement test; a request without a cost block is priced from the overlay and its input list
  names the overlay row; a request with a block ignores the overlay.
- Archive check: run by the author of each data pull request and by the archive's pipeline (§4.3); its result is
  stated in the pull request description.
- Step 5: each data pull request shows the before and after of the affected cost KPIs on the reference setups and
  the plausibility panel's verdicts.

## 7. Measured results

**2026-12-20, cost database on main `8ea7ad664`.** Device rows: DE 86, AT 17, IE 64, together 167; citing
`src_ai_estimates`: DE 64, AT 0, IE 64, together 128. `price_basis` is `AS_LEGACY` in all 167.
`fixed_installation_cost_in_euro`, `planning_cost_in_euro` and `removal_cost_in_euro` are 0 in all 167. Rows with
`field_sources`: DE 3, IE 2. German classes with a 2024 row: 22; with a 2026 placeholder: 31; with both: 19.
Registry: 87 entries (48 market survey, 14 literature, 8 statute, 8 project data, 5 expert estimate, 3 manufacturer,
1 standard). Recording sites of the ledger: 10 calls in 5 modules; none with `ENGINE_DEFAULT`.

**2026-12-20, one RenoVisor run for Ireland** (the contract's worked mockup, produced on 2026-12-11 on an older
main; not re-run on `8ea7ad664`). Ledger: 49 / 46 / 54 records in the gross, macroeconomic and owner-monthly
perspectives; 200 / 200 / 246 cash-flow entries; at most 5 ids per entry. Share of the absolute discounted best
estimate by what the entry's inputs cite `[survey]`:

| Perspective | AI only | AI and request | sourced | no ids | other |
|---|---|---|---|---|---|
| gross | 77.1 % | 11.5 % | 11.3 % | 0 | — |
| macroeconomic | 83.0 % | 13.0 % | — | 4.0 % (CO2 damage) | — |
| owner, monthly | 50.6 % | 7.6 % | 7.4 % | 27.4 % (loan entries) | 7.0 % (subsidies) |

These shares are evidence for the problem and for the order of §4.7 only; no such share is published (D4).

Record: tag `measurements/cost-provenance`, `2026-12-20-cost-provenance-survey/README.md` (the survey text, the
script that classifies the entries of a run, the script that lists the cost relevance of the component classes).

## 8. Open questions

None. Q1 to Q11 of the draft were decided on 2026-12-20 and are D7 to D17. Not asked, because D1 to D6 settle them:
how AI is marked (the author attribute), the granularity of sourcing (per field), the fate of the July placeholders
(re-rated, then replaced), whether the Netherlands gets data (yes, in the data track), whether unrecorded inputs are
recorded (step 3), the rating categories (four classes), a metric for mixed values (none) and a gate on estimated
values (none, D1).

## 9. Beads

Epic hisim-cost-provenance-k3r5 (P2, `economics`, under hisim-economics-engine-cyc).

| Bead | Content | PR |
|---|---|---|
| hisim-cost-evidence-class-author-orp1 (P2) | Step 1: the enums, `price_scope`, `band_basis`, the `checked` block, the registry `author`, the loader rules of §4.1, every row and source re-rated (§4.2) | – |
| hisim-cost-provenance-per-field-d24d (P2) | Step 2: `provenance` per field, row-level sources removed; the ledger record's new keys | – |
| hisim-cost-citation-checks-6doj (P2) | D3, D14: excerpts, derivations, the repository check and the archive check | – |
| hisim-cost-citation-archive-repo-sh0w (P2, `external`) | D14: the private repository on jugit, its pipeline, who maintains it | – |
| hisim-cost-ledger-breaks-74fb (P2) | Step 3: the ledger breaks of §4.5, one pull request per row | – |
| hisim-cost-inputs-contract-spec-crpz (P2, `external`) | Step 4: the renovisorissues spec of the input list for both documents, the KPI label rule and the contract's class and author for request values (D13) | – |
| hisim-cost-inputs-payload-6pp4 (P2) | Step 4: `input_values`, `input_sources`, `value_inputs` in `economics_result.json` (schema 14) and `result.json`, the bundle files | – |
| hisim-renovisor-co2-kpi-label-780o (P2) | The operational CO2 KPI is labelled `SIMULATED` on placeholder emission factors; fixed with step 4 | – |
| hisim-cost-estimate-batches-jwep (P2) | D11, §4.7: the batch file's schema and loader, the check holding committed AI values equal to their batch, the brief template and the two-agent procedure | – |
| hisim-cost-estimate-rulings-m4tz (P2) | §4.7: a batch entry records the correction of a factual error, or the owner's decision after a disagreement | – |
| hisim-cost-systematic-sources-search-ypx4 (P2) | §4.7: one systematic cost study per country (DE, AT, IE, NL) read and recorded, the Eurostat index checked | – |
| hisim-cost-field-data-intake-mdvd (P3, `external`) | D2, §4.3: the pilot partners' aggregate format agreed and the first delivery loaded as anonymous field data | – |
| hisim-cost-reread-human-sources-hc87 (P2) | Step 5: the existing human sources re-read, excerpts and copies stored, values re-rated, `price_scope` confirmed | – |
| hisim-cost-data-l07.7 (P2, existing) | Step 5: the July placeholders of DE and IE replaced | – |
| hisim-cost-de-2026-index-derived-3oj5 (P2) | Step 5, D10 as changed: German 2026 placeholders and Austrian generators replaced by new estimates for 2026 | – |
| hisim-cost-removal-boiler-oil-tank-6q9x (P2) | Step 5, D8: removal costs of boilers and oil tanks | – |
| hisim-envelope-cost-overlay-k5sy (P2) | D9: the envelope overlay, its use in the translator, the retirement test, the first rows, and the amendment of the September decisions in `roadmap/renovisor/challenges.md` | – |
| hisim-envelope-overlay-offer-materials-team-j8l3 (P3, `external`) | D9: the materials team checks the doubtful entries of `materials.yaml` | – |
| hisim-cost-ie-lt-radiator-row-nddy (P3) | Step 5: the Irish low-temperature radiator row | – |
| hisim-wec7 (P2, existing) | Step 5: the Netherlands | – |
| hisim-cost-at-missing-classes-e9vw (P3) | Step 5: Austria's 18 missing asset classes | – |
| hisim-cost-data-l07.6 (P2), hisim-ie-escalation-sourced-ypgq (P2), hisim-cost-data-l07.10 (P4), hisim-economics-engine-cyc.2 (P1), hisim-cost-data-l07.4 (P2), hisim-mlpl (P3) (existing) | Escalation defaults and CO2 paths; envelope embodied CO2; the AI-transcribed Irish subsidy schemes; the VAT status of the migrated rows; the loader's unchecked keys | – |

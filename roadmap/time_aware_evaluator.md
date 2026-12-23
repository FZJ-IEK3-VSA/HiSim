# Design note: pricing a renovation plan without splicing

**Status:** decided by the owner on 2026-12-22 (§7): the rules move into the engine one at a time. The implementation is
bead `hisim-economics-engine-cyc.24.14`; this note is `hisim-economics-engine-cyc.24.12`.

**Code it describes:** `hisim/economics/staged.py` and its helpers `staged_register.py`, `staged_charges.py`,
`staged_operational.py` and `staged_side_figures.py`.

## 1. The problem

A renovation plan has stages: the house as it is, insulated façade in year 0, heat pump in year 4. Each stage is
simulated as a house of its own. `StagedEvaluator` prices it in two steps:

1. `EconomicEvaluator` prices every stage **as if it lasted the whole period**, starting in year 0.
2. The *splice* cuts the results apart and joins the pieces to one plan: energy costs from the stage the house is in,
   purchases moved to the year the stage starts.

The second step cannot simply copy. Several figures depend on the whole history of the plan, which no single stage
knows, so the splice computes them again:

| Figure | Computed again in |
|---|---|
| Purchases and replacements at the right year and price | `_spliced_entry`, `_stage_start_entry`, `_replacement_entry`, `StageCharges` |
| Residual value at the end of the period | `_residual_entries` |
| Yearly reserve for replacements | `_staged_reserve_flows` |
| Grants of later stages, payments per kWh | `_later_subsidy_entry`, `_leaving_years`, `OperationalRebasing` |
| Loans | `_stage_loan` |
| CO2, sunk cost, heat delivered | `PlanSideFigures`, `_equivalent_annual_heat` |
| The result record | `_aggregate` |

These are about 1,050 of the 2,900 lines of the five files. A rule that changes in the engine has to be changed here
too, and a forgotten one shows only in a plan that needs it.

## 2. Errors this has caused

The errors below are the strongest argument for a change. All were found by pricing small plans; no
existing test covered them.

| Error | Example | State |
|---|---|---|
| A purchase is lost when an earlier stage bought a part of the same kind | South façade in year 4 after the north façade in year 1: 0 € instead of 8,000 € | fixed (`staged_register.py`) |
| A second unit of a part is lost | Second home charger: 1,377 € instead of 2,754 € | fixed (`staged_register.py`) |
| A part that a later stage removes still earns a residual value | Insulation bought for 4,800 € in year 0 and gone in year 5 earns 3,360 € in year 12 | fixed separately, step 0 |
| A landlord's rent increase ends when the next stage starts | Insulation raises the rent by 384 € a year. From the heat pump's stage in year 4 on, 187 € are left, the heat pump's own increase. Over 12 years: 2,835 €; the insulation alone gives 4,608 € | fixed separately, step 0 |

The last one is an error of the specification, not of the code: it lists the rent increase among the running costs,
which are taken from the stage the house is in. The increase belongs to the purchase and stays.

**A convention that favoured waiting.** A stage was active from its start year on, and that year's energy costs were
already the new ones. A stage of year 0 is paid in year 0 and saves from year 1; a stage of year 1 was paid in year 1
and also saved from year 1. The plan that waits a year lost no savings: in a small example its cost fell from 16,002 €
to 15,428 €, and 542 € of this difference were the energy savings of year 1. Now every stage saves from the year after
its purchase.

## 3. What each figure depends on

A plan cannot be priced by running every rule once over one timeline. The rules work on four different things:

| Rule | Works on |
|---|---|
| Purchase, replacement, maintenance, removal, residual value, embodied CO2 | one **installation**: a part, the year it comes and the year it leaves |
| Energy, meter fees, CO2 price, operational CO2, heat delivered | one **stage**, in the years the house is in it |
| Grants and their limits, loans | one **purchase event**: everything a stage buys |
| Rent increase, reserve for replacements | the **whole plan** |

Two consequences:

- **Grants must stay separate per stage.** The solver looks at all purchases of an evaluation together: which grants
  can be combined, what the common limit is, which other parts are installed with them (`_with_package`). One
  evaluation of the whole plan would combine a grant of year 0 with a purchase of year 4.
- **The rent increase must see all stages.** Its upper limit holds for all increases within six years together
  (§ 559 (3a) BGB), so it cannot be computed per stage and added up either.

## 4. Ways to go

### A. Keep the splice and repair it

Fix the errors in place. Smallest change and no risk for figures that are right today. The double
implementation stays, and so does the chance of the next error of this kind.

### B. Replace it at once by one time-aware evaluation

Every part and every energy bill gets a first and a last year, and the engine prices the plan in one pass; a normal
evaluation is a plan of one stage. The end state is the cleanest. The risk is high: every rule changes at once,
`staged_document.py`, `staged_inputs.py` and `staged_energy_effect.py` read the results per stage, which would no
longer exist, and old and new cannot be required to agree as long as the old figures contain errors.

### C. Move the rules into the engine one at a time (chosen)

The plan gets one explicit **list of installations**: part, stage that bought it, first year, year it leaves, and how
it leaves (removed, replaced, end of the period). `StagedRegister` already computes most of it. Today three functions
derive "is this part still in the house?" on their own (`_leaving_years`, `_residual_entries`, `_subject_lives`), and
the residual-value error comes from there.

The rules then move from the splice to the engine's calculators one by one, each working on what §3 says. The stages
are still evaluated one by one for energy and grants, because that is what these rules need.

## 5. The way chosen

**C, after the errors of §2 are fixed in today's code.**

- Each step is a small pull request that can be checked on its own and leaves a working calculation.
- After step 3 the rules that caused every error so far are in one place. It can then be decided whether the rest is
  worth it.
- It reaches nearly the same end as B: about 1,000 lines less, one implementation per rule.
- It should happen **before the cost engine is converted to Rust** (`hisim-renovisor-rust-engine-4fhq.43`), otherwise
  the splice is converted first and replaced twice.

### Steps

| Step | Content | Figures change? |
|---|---|---|
| 0 | Fix the residual value of removed parts and the rent increase in today's code, each with a plan calculated by hand as its test. The savings of a stage start the year after its purchase | yes, the wrong ones, and every plan with a later stage |
| 1 | `hisim-economics-engine-cyc.24.10` (calculators as an ordered list) and `hisim-economics-engine-cyc.24.5` (totals derived from the timeline). The second one removes `_aggregate` almost entirely | no |
| 2 | The list of installations; `_leaving_years`, `_residual_entries`, `_subject_lives` and the register read it | no |
| 3 | Purchase, replacement, residual value, reserve and embodied CO2 are computed by the engine's calculators from the list | no |
| 4 | One grant decision and one loan per purchase event; `_stage_loan` and `_later_subsidy_entry` go | no |
| 5 | The remaining splice is the choice of the active stage per year for energy; delete what is left over | no |

### How a step is checked

- The published documents of the test plans are equal before and after, apart from the figures a step is meant to
  correct. No tolerance.
- The five rules of the specification stay tests: a plan of one stage equals the plain evaluation entry for entry; a
  stage that never starts changes nothing; moving a stage later changes nothing before it; the payers' shares add up to
  the total; every breakdown adds up to its total.
- New for every rule: a small plan **calculated by hand** that has more than one purchase, because the errors of §2
  appear only there.

Tests that call the splice's private functions move with them: `test_staged.py` (`_charged_subjects`,
`_staged_inputs`), `test_loan_basis.py` (`_stage_loan`, `StageCharges`), `test_staged_operational.py`,
`test_figure_input_ids.py` (`PlanSideFigures`) and `test_staged_parts.py` (`StagedRegister`), all in
`tests/economics/`.

## 6. What does not change

- **Input files.** `economic_inputs.json` describes one simulated house and does not know that it is part of a plan.
  The start years come from the `staged` command. First and last years exist in memory only, so neither the file nor its
  reader changes.
- **Published documents.** `economics_result.json` keeps its schema.
- **Accounting rules.** The plan and the house it is compared with both pay the full cost of every renewal. Year 0 is
  the plan's start year, else the year of the prices, never the weather year. A price quoted by the reader is paid as
  stated in its stage. A part that is enlarged keeps its age, and the enlargement ages on its own. A stage has one list
  of grants, or none, and then no grant is assumed.

## 7. Decisions

By the owner, 2026-12-22:

1. The rules move into the engine one at a time (way C).
2. The savings of a stage start in the year after its purchase.
3. The two errors of §2 that were still open are fixed now, before the rebuild.

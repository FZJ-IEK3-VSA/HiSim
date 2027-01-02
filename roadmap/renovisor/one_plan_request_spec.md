# Spec: one request holds the whole renovation plan, and one result answers it

Status: draft for the owner, 2026-12-24, revised 2026-12-28 (D11 to D13; D13 contract details proposed); nothing is built. Owner: Noah Pflugradt. Epic: hisim-one-plan-request-p7k2.
Builds on: `roadmap/renovisor/challenges.md` Q29 and Q30, which D1 replaces in part, and
`roadmap/renovisor/implementation/step10_staged_economics.md`, whose cost calculation stays.

## 1. Problem

A renovation plan in several steps reaches HiSim as one request per step. Each request describes a whole house, is sized and
simulated on its own, and knows nothing of the others. `python -m hisim.economics staged` then compares the finished
houses and works out what was bought when. Three kinds of fault follow.

**A device changes although nobody replaces it.** Every request sizes its devices anew. The contract's example house, with an
air-source heat pump in step 1 and 160 mm of stone wool on the walls and 300 mm in the attic in step 2, gives (commit
3faa7b644, full year at 900 s):

| | Step 1 | Step 2 today | Step 2 with the devices of step 1 |
|---|---|---|---|
| Heat pump's rated output | 16.8 kW | 10.2 kW | 16.8 kW |
| Buffer tank | 839 l | 512 l | 839 l |
| Starts of the heat pump in the year | | 408 | 848 |
| Electricity for space heating | | 6,339 kWh | 6,480 kWh |
| Final energy of the house | | 10,295 kWh | 10,471 kWh |

The heat pump of step 1 shrinks by 39 % for free. The effect on the energy is small, 1.7 %, but the device starts twice as
often as today's result says, and the reader sees two different heat pumps in one plan.

**What belongs together is guessed.** The review of the open pull request #1654, which introduces several solar arrays, found
that arrays are matched by a name that follows their number and size: a new array was taken for a removed one and 8,750 EUR
were missing, and in a plan with steps the first array was bought twice.

**A contradiction is found late.** When one layer has another thickness in a later step, the cost calculation refuses the
plan and asks for the same thickness in every step (`hisim/economics/staged_kept_layers.py`), after every house has been
simulated. This can also happen when the user states no thickness at all, because the minimum of a grant can differ between
two steps.

## 2. Decisions

**D1 — The frontend sends one plan, in which every measure has the year of its installation, and HiSim returns one detailed
calculation of the plan** (owner, 2026-12-24). Independent calculations per step create the faults of §1. Consequence: HiSim
derives the houses of the plan itself, and Q29's "the caller runs each stage" no longer describes the interface.

**D2 — A device is sized for the house as it is when the device is installed, and keeps that size** (owner, 2026-12-24).
A heat pump sized for the finished house would leave the house too cold for the years in between. Consequence: a later
insulation leaves the device too large, and the report says so.

**D3 — A solar array is recognised by its roof side, not by an ID** (owner, 2026-12-24; partially superseded by D12 and D13).
Originally this used the existing contract, where a planned `photovoltaic_system` lists the whole installation after the
measure and is compared face by face with the installed one, with the consequence that no new field was needed. That
whole-installation listing and "no new field is needed" consequence are superseded by D12 and D13 (see Q10): each array is
stated on its own with its own years, which requires a contract change.

**D4 — A quote is booked exactly as the user entered it, and says what it covers** (owner, 2026-12-24). HiSim never changes
the amount. Where a quote and an estimate would pay for the same work, the estimate changes. What a quote covers is asked, not
guessed, also for one quote for several measures. Consequence: the quote gets new fields (§5), which the contract owner and the
frontend have to agree to.

**D5 — Every simulation gets the whole plan and a calculation year, and applies the measures up to and including that year**
(owner, 2026-12-25). The houses of a plan are simulated at the same time, so that nobody waits several minutes for a result.
Consequence: no step has to prepare the houses before the simulations start. The backend sends the same plan several times and
changes only the year.

**D6 — The year of a planned measure is its option `installation_year`** (owner, 2026-12-26). The option exists for 29 of the 50
measures of the catalogue and is added to the other 21, for example lighting and radiator reflectors. The contract already uses it
for both what the house has and what the plan puts in, so no year can be stated twice. Consequence: the contract owner has to add it.

**D7 — A device that is renewed at the end of its life within the plan gets a new size for the house of that year, unless the
plan states one** (owner, 2026-12-26). Nobody replaces a heat pump that the insulation has made too large by one of the same size.
Example: a heat pump of 16.8 kW from 2026 is renewed in 2046. The house was insulated in 2028, so the new one has 10.2 kW.
Consequence: a renewal can change the house, and then its year is one more house of the plan (D10).

**D8 — When the run of one house fails, the user gets no result of the plan** (owner, 2026-12-26). Half a plan would look like an
answer. Consequence: the error names the calculation year and the reason. Finished runs may be reused for the corrected plan, but
are not shown.

**D9 — A quote first asks for three shared parts** (owner, 2026-12-26): the scaffold, a new finish where no measure of the plan is
one, and taking away the old part. Each further one is a question more for the user.

**D10 — A short command returns the years in which the house of a plan changes** (owner, 2026-12-26). The backend starts one run per
house at the same time, and the years of renewals follow from the lifetimes in HiSim's price data, not from the plan. The command
answers within seconds and simulates nothing. Example: for the plan of D7 it returns 2026, 2028 and 2046. The years are worked out in
`hisim.economics`, where the lifetimes are, and `hisim_main` has no part in it. Only the reading of the request stays in
`hisim.renovisor`, because the economics may not import it.

**D11 — The sizes are worked out forward through the years, beginning with what the house already has** (owner, 2026-12-28,
Seneschal Decision 65).
The plan holds all measures with their years, also those of the past, and a run applies them in the order of their years up to
its calculation year. A device is sized once, in the year it is installed, for the house of that year. It keeps that size until
it is replaced. Example: a boiler of 30 kW is installed in 1990. In 2000 the walls are insulated, and a new boiler would need
only 15 kW. The house still has the boiler of 30 kW, in 2000 and in every later year, until it is replaced at the end of its life;
the new one has 15 kW (D7). Consequences: the size of a device cannot change without a measure or a renewal, so no cost
calculation has to interpret a changed size. An existing device whose size is not stated is sized the same way, for the house as it was
when the device was installed. Example: a house of 1960 has an oil boiler of 1990 and a roof insulation of 2000. The boiler gets the size for
the higher heat demand before the insulation. A heat generator that a measure installs is a new device and is paid in full,
also when the old one is of the same kind.

**D12 — A solar array or a battery stays as it was installed; a plan adds another one or takes one out** (owner, 2026-12-28,
Seneschal Decision 65).
Each is an assembly of its own (`roadmap/declarative_energy_systems/assemblies_spec.md`) with its own size, age, lifetime, price
and export payment. Example: 5 kWp in 2026 and 3 kWp in 2032 are two arrays, not one that grew from 5 to 8 kWp. This replaces the
decision of 2026-10-01, by which a larger device in a later stage pays for the added part. That was an approximation from the time
before assemblies. Consequence: the purchase of an increment (`IncrementSubjects`, `StagedEvaluator.split_increments`) is no longer needed.

**D13 — Old assemblies can be decommissioned without a successor** (owner, 2026-12-28, Seneschal Decision 65; contract details
proposed). Decision 65 agrees that users can decommission old photovoltaic or battery assemblies in later years. **Proposed
(pending owner and contract-owner agreement):** represent decommissioning with an optional `removal_year` field on measures,
stating when the device is taken out without a successor (for example an array taken down in 2035, so the house of 2034 still
has it and the house of 2035 does not), and treat an omitted `removal_year` as automatic replacement at the end of service life
(D7) for the duration of the plan. Putting the year on the entry itself avoids naming or matching entries. If agreed, the
contract owner adds the option together with `installation_year` (D6); see Q10.

## 3. Terms

- **plan**: the house as it is today, and the measures with their years.
- **house state**: the house between two years in which something changes. A plan with measures in three different years has four
  states: today's house and one after each of the three years. A renewal with another size adds one (D7). A request without years has a single state, the finished house;
  today's house is not simulated for it.
- **kept**: installed in an earlier state and neither replaced nor taken out since.
- **quote**: the total installed price a contractor offered the user, with VAT and before any grant (renovisorissues #53). A
  price per square metre that the frontend copies from the contract's price table is no quote.
- **shared part**: work that serves more than one measure or that a quote may leave out: the scaffold, a new finish, taking away the old
  part.

## 4. Design (proposed)

The backend starts one HiSim run per house of the plan, all at the same time, and one short run for the costs at the end.

```
plan + year 2025 ──> the house as it is              ─┐
plan + year 2026 ──> ... with the measures of 2026    ├──costs──> one result of the plan
plan + year 2028 ──> ... and those of 2028            │
plan + year 2030 ──> ... and those of 2030           ─┘
        about 40 s, all at the same time                seconds
```

**The calculation year.** The request gets one new field beside the plan, `calculation_year`. A measure is applied when its
year is not later. Example: a house from 1983 with measures in 2026, 2028 and 2030 needs four runs. The run for 2028 applies the
measures of 2026 and 2028. Any year before the first measure gives the house as it is, so it needs no special value. A year
between two measures gives the state of the earlier one: 2029 is the same house as 2028.

**Each run derives its house from the plan.** It sorts the measures by year, those of the past included, applies all measures of one year together and
sizes only what is new in that year (D11). What is kept carries its values over as stated ones: the rated output of the heat
generator and its heating rod, the volumes of the buffer and hot-water tank, the battery, the solar arrays and collectors, the
emitters (which are kept already today), and thickness and material of every layer. So the run for 2030 also goes through 2026
and 2028, but only by calculation: it needs the size of the heat pump of 2026 and no simulation of 2026 (D2). Only the house of
the calculation year is simulated. The same plan gives the same sizes in every run, because the derivation reads nothing but the
plan and HiSim's own data.

**Each run checks the whole plan**, also the years after its own, before it simulates. A contradiction in 2030 is therefore
reported by all four runs with the same message, within seconds. Example: a layer that is planned a second time with another
thickness is either a replacement, and is paid for, or refused.

**What a run writes** besides its result: the hash of the plan, the calculation year, HiSim's version, and the hash of the
energy-system file it simulated. The last one saves time: a house that was simulated before is not simulated again. Moving a
measure from 2030 to 2032 changes no house as long as the order stays the same, so only the costs are calculated again.

One command, `python -m hisim.renovisor plan`, does all of it on one computer, for use without a backend.

**Costs.** The existing calculation (`StagedEvaluator`) reads the plan and the results of the runs. It receives with every device and
layer the year it was bought in and no longer has to find it by comparing states. It refuses results of different plans or
HiSim versions. When the result of a house is missing it calculates nothing and names the year (D8).

**The result** holds, per state, what `result.json` holds today with the years it is valid for, and once for the plan what
`economics_result.json` holds today. A kept device that has become too large is named with its rated output and the house's
heating load.

## 5. Quotes (proposed)

Today a quote is one entry of `investment_overrides` with a stage, one `measure_id`, an amount and a source. HiSim books the
amount as stated. Two things cannot be said. One quote for insulation, cladding and scaffold has no place, since an entry names one
measure. And a quote for the cladding alone does not say whether the scaffold is in it, while HiSim's own price for the
insulation of the wall holds a scaffold and new render: both are then paid for twice, and the result does not say so.

A quote gets three new fields:

```json
{
  "measure_ids": ["external_insulation", "facade_surface"],
  "amount_in_euro": 38000,
  "source": "reader's quote",
  "includes": { "scaffold": "yes", "removal_and_disposal": "unknown" },
  "parts": [
    { "measure_id": "external_insulation", "amount_in_euro": 24000 },
    { "measure_id": "facade_surface", "amount_in_euro": 14000 }
  ]
}
```

- **`measure_ids`** replaces `measure_id`. The amount is booked once, and HiSim adds no price of its own for any of these measures. All of them
  are installed in the same year; a quote over two years is refused.
- **`includes`** answers `yes`, `no` or `unknown` for each shared part the measures can have. A missing answer counts as
  `unknown`. The contract's `measures.yaml` lists the parts of each measure and their wording, so the frontend asks only what makes
  sense. A heat pump has no scaffold.
- **`parts`** is optional and splits the amount as the lines of the quote do. The parts add up to the amount, or the request is refused.

**What HiSim does with the answer.** The quote stays as it is; only estimates of the same year move.

| Answer | Another measure of the year that HiSim estimates with this part | The quoted measure itself |
|---|---|---|
| `yes` | the part is taken out of its estimate | nothing is added |
| `no` | its estimate stays whole and pays for the part | the part is added as an estimate of its own, unless another measure of the year pays for it |
| `unknown` | its estimate stays whole | nothing is added; the result says what may be paid twice or be missing, and about how much |

A finish that is a measure of the plan takes the place of the render in HiSim's estimate for the insulation, whatever the answers are.

Examples, with insulation and cladding of one wall in one year:

- The cladding is quoted with the scaffold. HiSim's estimate for the insulation loses the scaffold, and also the render, because the
  cladding takes its place.
- The cladding is quoted and the scaffold is `unknown`. The estimate for the insulation loses only the render. The result says: "The
  scaffold may be counted twice, about X EUR. Please check your quote."
- Both are in one quote. HiSim estimates neither.

**Grants** are calculated per measure, so a quote for several measures has to be split. With `parts` the user's own split is used.
Without them HiSim splits the amount in the ratio of its own prices and marks the split as an estimate; the parts always add up to the quote.
Where HiSim has no price for one of the measures, no ratio exists: a grant that depends on the cost stays open and the result asks for the
parts, as it does today for a measure without a price (renovisorissues #77).

**The result** states for each amount whether it is a quote or an estimate, which measures and parts the quote covers, what was taken
out of an estimate and why.

**What HiSim needs for it.** A price of its own for each shared part. The scaffold has none today: it is inside the prices of render,
cladding, insulation and roof coverings. The render has one, which holds a scaffold too.

**Not changed:** renewals at the end of a part's life are booked at HiSim's prices, and a quote says nothing about embodied CO2 (#53). The
share a finish costs beside insulation (`hisim/renovisor/covered_finish.py`) stays for prices from tables, HiSim's and the contract's.

## 6. What changes and what does not

- Results: a plan with all measures in one year gives the same numbers as today's two runs, the house as it is and the finished
  one. In a plan with several years, the later
  states move where a kept device was sized anew, as in §1.
- Number of simulations: the same as today, one per state. The house as it is counts today already, as the stage `baseline`. A plan of three steps has four
  states. At the 35 seconds of §8 they take about 40 seconds with the costs, because they run at the same time; one after the other it
  would be a little over two minutes.
- Public interfaces: the request gets a new version with `calculation_year`, and the result of a plan is a new document. This needs the contract
  owner, the backend, which today sends one request per step and then sends one plan with several years, and the frontend.
- Quotes: `investment_overrides` gets the fields of §5. An entry with one `measure_id` keeps its meaning, with every answer `unknown`.
- The same measure may stand in the plan more than once in different years, for example solar modules in 2027 and more in
  2032. Today a second one is refused (`measure.duplicate`).
- Not changed: the physics, the price data, the weather, which stays the same in all years (Q30), and the energy-system format.
- No longer needed: the comparison of layers in `staged_kept_layers.py`, the matching of arrays between requests, the
  case of a kept device that shrinks, and the purchase of an increment for one that grows (D12).

## 7. Verification

- A request without years gives the result of today's single request, number by number. A plan with one year gives that result for
  the finished house, and the costs of today's comparison of the two houses.
- In a plan with a heat pump first and insulation later, the heat pump and its tank have the same size in both states, and the
  costs contain one purchase.
- The same measures in the reverse order give a smaller heat pump, sized for the insulated house.
- A heat pump renewed after the insulation has the size of one bought for the insulated house, and the size the plan states where it states one.
- A boiler of 1990 with insulation of 2000 has the size of the uninsulated house in every calculation year until it is renewed. The
  boiler that replaces it has the size for the insulated house (D11).
- An array of 5 kWp in 2026 and one of 3 kWp in 2032 are two arrays with two purchases and two ages. Taking out the first leaves the
  second unchanged (D12).
- Under the proposed D13 contract rules, an array without a `removal_year` is replaced at the end of its service life and paid for again,
  while one with a `removal_year` is gone from that year on and no replacement is bought after it (D13, proposed).
- Moving a year without changing the order starts no simulation.
- A contradiction in the last step of a plan is reported by every run before it simulates.
- The run for 2030 gives the heat pump of 2026 the size it has in the run for 2026.
- Runs at the same time or one after the other give the same files.
- A calculation year between two measures gives the house of the earlier one, and a year before the first measure the house as it is.
- The cost calculation refuses results of two different plans, and a plan with the result of one house missing.
- Whatever a quote includes, the result books its amount to the cent, and the parts of a split add up to it.
- A cladding quote with the scaffold and one without it differ in the plan's total by HiSim's price of the scaffold when the insulation is an
  estimate.
- A quote with an `unknown` part changes no other price but names the part and its amount.

## 8. Measured results

The table of §1, 2026-12-24. Request: `ContractFiles.request_mockup()` with the measures `heating_system`
(`air_source_heat_pump`), `external_insulation` (160 mm, `stone_wool`) and `rolled_out_attic_insulation` (300 mm,
`stone_wool`). The last column states `power_w35_in_watt` and `power_w55_in_watt` of 16,781 and `storage_volume_in_liter` of
839. Each of the two runs took about 35 seconds, 30 of them the simulation, on a
workstation with a warm cache, both at the same time.

## 9. Open questions

- **Q1. Where does the year of a planned measure stand?** Settled by D6: in the option `installation_year` of every measure.
- **Q2. Who starts the simulations?** Settled by D5: the backend starts one run per house of the plan, with the same plan and
  another calculation year each, and then the run for the costs.
- **Q3. What size does a renewed device have?** Settled by D7: a new one for the house of that year.
- **Q4. What happens when one state fails?** Settled by D8: the plan has no result.
- **Q5. How long are requests per step still accepted?** Recommendation: until the backend has switched. A request without a
  calculation year is read as today: all its measures are applied, so there is one path in the code.

- **Q6. Do quotes wait for the plan request?** They need not: a quote changes prices only, and the staged command already reads
  `investment_overrides`. Recommendation: extend that block first. The same entry moves into the plan request later.
- **Q7. Who lists the shared parts of each measure?** Either the contract's `measures.yaml` or HiSim's capability document.
  Recommendation: the contract, because the frontend reads the wording of every option there. HiSim's own build fails when the list names a
  part HiSim has no price for.
- **Q8. Which shared parts are asked at first?** Settled by D9.
- **Q9. How does the backend learn the year of a renewal that changes a size?** Settled by D10.
- **Q10. How does a plan state a further array or battery, and one that is taken out?** D12 and D13 (Seneschal Decision 65) settle
  the principle that each array or battery stays constant and can be added or decommissioned on its own. The contract representation
  remains open (proposed in D13): state each entry on its own with `installation_year` and an optional `removal_year`, with automatic
  replacement at end of service life when `removal_year` is omitted. Both the owner (for field name, scope across measures and default
  renewal) and the contract owner (because today a planned `photovoltaic_system` lists the whole installation after the measure,
  originally noted in D3) have to agree.
- **Q11. For which house is an existing device sized when its size is not stated?** Settled by D11: for the house as it was when the
  device was installed. Where the year of the device or of an insulation is unknown, that house is unknown too. Recommendation: take the
  house as it is today and say so in the result.

## 10. Beads

Epic hisim-one-plan-request-p7k2. The quotes are hisim-quote-coverage-q4n8, the price of the scaffold hisim-scaffold-price-t6w3. The rest is
cut into beads when the draft is agreed.

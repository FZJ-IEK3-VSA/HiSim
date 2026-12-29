# NL.json — an AI-generated placeholder catalogue of the ISDE

**Status: AI-GENERATED PLACEHOLDER (2026-12-22), NEEDS TO BE EXAMINED.**

`NL.json` holds the *Investeringssubsidie duurzame energie en energiebesparing* (ISDE) for owners who live in their
home. An AI agent transcribed the amounts from RVO's pages and from the regulation on 2026-12-22. Every amount is
looked up, none is estimated. No person has checked a scheme against the regulation. The marking is the one of
`README_IE.md`: in every `display_name`, every `legal_basis`, every source's `notes` and the file's `review_status`.

## A plan shows the amounts of 2027

RVO rejects new applications, because the budget of 2026 is spent (page checked by RVO on 18 December 2026: "Het budget
voor 2026 is op"). It opens again on 5 January 2027, with some other amounts, which were published on 27 November 2026
(Staatscourant 2026, 40906). A plan made now would be paid by those. So a plan at price year 2026 shows the amounts of
2027 (owner decision of 2026-12-22), and every scheme's name says "applications from 5 January 2027".

The file holds the amounts of 2026 too, ending on 18 December 2026. The engine offers no scheme that had ended by the
day the catalogue was taken. In the file, `valid_from` of the new schemes is the day of their publication.

The largest differences: a heat pump gets 120 instead of 225 EUR per kW, triple glass in new frames 55 instead of 111 EUR
per m2. **Not in the file:** a heat pump or such glass bought before 2027 and installed in 2027 keeps the amounts of 2026.

## How the rules are mapped

1. **Heat pump**: two schemes, 1,025 EUR and an amount per kW. The size is HiSim's design heat load; the regulation counts
   the output at the bivalence temperature, which can be lower.
2. **Doubling**: the amount for insulation doubles beside a second type of insulation, a heat pump, a solar water heater
   or a heat network. Each insulation scheme has a second one for the same amount again. "Beside" means bought in the same
   stage of the plan; the regulation allows 24 months.
3. **Outer wall and dry lining** are one asset class with the cavity fill; the measure's `placement` tells them apart. An
   outer wall beside a cavity fill should double and does not, because the package's asset classes cannot say which it is.
4. **Glass**: the regulation asks for the glass's U-value, at most 0.7 with new frames and 1.2 for HR++. HiSim knows the
   whole window's. The file takes at most 1.0 for the first and 1.6 for the second. **This is a judgement.**
5. **Thickness**: the regulation asks for an R-value of the new layer, 3.5 m2K/W and 1.1 in a cavity. The file checks the
   layer's thickness over its thermal conductivity: 120 mm of ordinary EPS (0.0355 W/(m K)) has 3.38 and gets nothing, 130
   mm has 3.66. The regulation counts the value the manufacturer declares; a request can state that conductivity.
6. **Once per dwelling**: RVO pays a type of insulation once per house ("krijgt u maar één keer subsidie"). Within one stage
   the measure that brings the most gets the grant (`once_per_dwelling`); the areas of two measures of one type are not
   added, because in a request both cover the same element. An earlier stage keeps its grant, also when a later measure
   would get more: article 4.5.9 refuses a type for which a grant was paid before. Facade and cavity wall are two types,
   so a wall that gets both is paid twice. Roof and attic floor are one type: in one stage both are paid, in a later stage
   the other one is not any more (`not_after`). The doubling is paid only together with its grant, so a second roof
   measure of a later stage does not get it either.
7. **Glass and doors** may get a second grant within 24 months, so a later stage is paid again. The file does not count the
   grants: a third stage with glass would be paid too. The measures of one stage share the 45 m2, windows and doors each
   for themselves (`aggregate_over_subjects_in_stage`); the regulation limits both together.
8. **A second heat pump**, air to water, gets the amount per kW without the fixed part, so only the fixed part is marked
   `once_per_dwelling`.

## What a legal review has to settle

- Whether the mapping of glass and heat pump size above is acceptable.
- Whether insulating basement walls or the foundation counts as facade insulation. The file pays nothing for it.
- Ground-source and water-source heat pumps get 4,200 EUR up to 10 kW. The file pays every heat pump as an air-source one.
- The energy label (A++ at least) and the refrigerant of a heat pump. The file does not check them.
- Homes in Groningen and in Aa en Hunze, Noordenveld and Tynaarlo get no ISDE for insulation and ventilation. The request
  states no municipality.

## What the file leaves out

- **Solar water heaters.** Their grant is 1.02, 0.55 or 0.28 EUR per kWh of the yearly yield on the product's label; RVO
  names 300 to 1,750 EUR. HiSim does not know the label.
- The bonuses for the A+++ label (200 EUR, 250 from 2027) and for smart control (200 EUR from 2027).
- The bonus for bio-based insulation (1 to 6 EUR per m2), soil insulation (3 EUR per m2) and panels in window frames.
- The grant for an electric cooker beside a heat network (400 EUR, until 2026), monuments, and wind turbines.
- The programmes for landlords (SVOH) and owners' associations (SVVE), and grants of municipalities and provinces.

# Spec: HiSim has one air conditioner, which behaves like a real unit at 60 s and agrees with itself at longer steps

Status: decided (owner, 2026-12-25) and built in three steps (§9): the unit with its controller, the switch of RenoVisor, and
the deletion of `SimpleAirConditioner`. A fourth step took the building's two extra outputs away again (Q5). The five questions of §8
were decided on 2026-12-26; what they still ask for has a bead each (§9). **The controller of §4.2 to §4.4, its ramp in D3, its terms in §3 and Q4, and the values of §4.5 are history:**
`roadmap/air_conditioner_redesign_spec.md` replaces it with a room thermostat and measures again. Owner: Noah Pflugradt. Epic: hisim-component-physics-4g9.
Builds on: `roadmap/hydronic_part_load_spec.md`, #1638, #1755, #1845, #1869.

## 1. Problem

Before this work HiSim had two air conditioners, and neither was right.

| | `AirConditioner` | `SimpleAirConditioner` |
|---|---|---|
| Unit | one row of a catalogue, scaled | capacity and rated efficiency, Carnot law |
| Modes | cools and heats | only cools |
| Power | ramps between 10 % and 100 % | always 100 % |
| Run and idle times | 30 and 15 minutes | none |
| Decides on | the room of the step before | the room of the step before (since #1638) |
| Used by | `air_conditioned_house` | the RenoVisor translator and its assembly |

**The simple unit switches far too often.** The example house is the one of
`energy_systems/air_conditioner_household_building_sizer.composed.energy_system.yaml` (before this work
`simple_air_conditioner_household_building_sizer`): a single-family house of 121 m² in Aachen. At its full 2 kW the unit lowers the
room air by 1.66 K within the same 60 s step, and its band is only 1 K wide. Measured with the predefined household:

| | 60 s, first July week | 900 s, May to September |
|---|---|---|
| Starts before #1638 | 101 | 121 |
| Starts since #1638 | 918 | 432 |
| Forced steps before #1638 | 3513 | 1411 |
| Forced steps since #1638 | 0 | 0 |

(Tag `measurements/air-conditioner`, `2026-12-25-simple-air-conditioner-starts/README.md`.)

Before #1638 the unit decided within the step, but lost its decision in a forced pass: the controller fell back to its old
state, and the unit skipped its calculation. That booked 121.25 instead of 126.06 kWh of electricity from May to September.
Since #1638 it decides on the room of the step before, so it reacts one step late, and the room swings further.

**The older unit ramps its power, but also on the room of the step before.** Its loop is stable only up to a gain of 2 K per
kelvin and step, so in a step longer than 450 s it ramps only as far as in one of 450 s: by `min(step, 450 s)` over the ramp time.

## 2. Decisions

**D1 — There is one air conditioner, `AirConditioner`; `SimpleAirConditioner` is deleted** (owner, 2026-12-25). Two units
with different faults cost more than one that is right. Consequence: RenoVisor, its assembly and `air_conditioned_house` use
the same component and the same controller.

**D2 — The controller decides on the room of the current step** (owner, 2026-12-25). The iterations exist so that components
react to each other within the step. `force_convergence` is the safety net: a forced pass repeats the last decision and
stores it, and the unit, which is physics, always calculates. Consequence: neither the controller nor the unit decides on a value
of the step before, except the state the controller itself keeps. Only the first pass of a step reads such values, and the next ones
correct it.

**D3 — At steps of up to 600 s the unit runs like a real one** (owner, 2026-12-25): with a minimum power, a ramp, a minimum
run time and a minimum idle time. The 60 s run is the reference. *The ramp is gone since the room thermostat of
`roadmap/air_conditioner_redesign_spec.md`; the rest stands.*

**D4 — Above 600 s the part-load rule of the heat pump applies** (owner, 2026-12-25), switched by the same setting,
`SimulationParameters.part_load_above_seconds`. It is calibrated against the 60 s reference.

## 3. Terms

The first two belong to the controller that was replaced; the present one works without them.

- **Air without the unit**: the indoor air temperature the current step would end with if the unit were off, in °C.
- **Response**: how far one watt taken from the room lowers the indoor air of the current step, in K/W. The controller learns it.
- **Power share**: the unit's cooling or heating power over its greatest power at the current outdoor temperature.
- **Minimum share**: the smallest power share at which the compressor can run without stopping.

## 4. Design

### 4.1 The unit (`AirConditioner`, physics)

- The configuration holds **rating points** for cooling and, optionally, for heating: outdoor temperature, capacity and
  efficiency. A RenoVisor request states them in this form. A catalogue unit is a ready-made set of points.
- Between and beyond the points the efficiency follows the Carnot law `SimpleAirConditioner` had. The refrigerant evaporates 12 K
  below the air it takes heat from and condenses 10 K above the air it gives heat to; these two differences are the
  **approaches**. The **lift** is the difference between the two refrigerant temperatures, and the law counts at least 10 K, the
  **minimal lift**, so that the efficiency stays finite in cold outdoor air.
- The **quality grade** is the efficiency at a rating point over that of a loss-free cycle with the same lift. Example: at 35 °C
  outdoors and 27 °C indoors the refrigerant evaporates at 15 °C and condenses at 45 °C. The loss-free efficiency at this lift of
  30 K is 288.15 K / 30 K = 9.6, so a unit with 3.75 has a grade of 0.39. With several points the grade is interpolated between them.
- The approaches and the minimal lift still need a better source: hisim-air-conditioner-approach-sourcing-2be1.
- The capacity is interpolated between the points and constant beyond them.
- `AirConditionerType` and the size decide the price, as since #1869. The fixed price of a catalogue row is dropped.

### 4.2 What the controller knows about the room

Only the indoor air temperature, which every building publishes. Nothing about the room's heat capacity or its losses reaches the
controller. It assumes that within one step the unit moves the air in proportion to its heat. Where that is not quite so, a step
takes more passes. The settled result is the same, because the learned value cancels out of it; only where the minimum power decides,
when the unit stops or cycles, does it count a little.

The simulator repeats a step until its values settle, and the controller learns from these passes. Each pass reads the air
temperature of the pass before and the heat the unit gave for it, both of which are port quantities. Two such pairs of one step
give the response: 26.0 °C with the unit off and 25.2 °C while it takes 1000 W from the room are 0.0008 K/W. The air without the
unit is then the temperature read plus the response times the heat taken from the room.

- The response learned in one step is the first guess of the next. The very first guess is 0.0005 K/W; any value above 0 does.
- The first pass of a step reads the values of the step before, so nothing is learned from it.
- Two passes whose heat differs by less than 0.2 % of the greatest power teach nothing, because the other changes from pass to pass
  then decide the temperature. The same holds where the room warmed although more heat was taken from it.
- Where the air stayed the same but for rounding (1e-6 K), the unit has no effect, and the response is 1e-9 K/W, as good as none.
- The controller reads the heat the unit published and does not work it out from its own signal: the greatest power follows the
  outdoor air, so in the first passes of a step such a value belongs to another temperature, and the response came out wrong.

Compared with a building that publishes both quantities, as the first build did, every energy is the same within 0.005 % and every
start is the same
(measured on 2026-12-26 with an air-conditioned house: from May to September in Aachen and over a year in Seville at 900 s and 3600 s,
and over one to two weeks at 60 s). Single steps need one pass more. No step had to be forced.

Where the occupants open the windows of a heated room, its air stays at one temperature whatever the unit does. The controller then
learns that the unit has no effect, and takes the temperature it reads for the one without the unit. As soon as the unit moves the air
again, it learns the response anew. In the heating season they air down to
1 K above the set temperature or higher, and there the unit stops, because it stops as soon as it reaches the hysteresis (§4.3).
With a hysteresis above 1 K it could run on against the open windows, so the controller refuses one.

### 4.3 The controller up to 600 s

It is an `ExplicitStateController` with the mode, the power share, the part of the step it runs, the time since the last change and what it knows of the room as its state:
the response, and the last pass's step, air temperature and heat. For
cooling, with `T_wo` the air without the unit, `F` the response times the greatest cooling power, `T_set` the set
temperature, `m` the minimum share, `s_0` the share of the step before and `g` the step length over the ramp time per kelvin:

| Unit | Condition | Next share |
|---|---|---|
| off | idle time over and `T_wo > T_set` | `m` |
| off | otherwise | 0 |
| on | run time over, `s_0 = m` and `T_wo - m F <= T_set - hysteresis` | 0 |
| on | otherwise | `(s_0 + g (T_wo - T_set)) / (1 + g F)`, limited to `m` … 1 |

The last row is the ramp `s = s_0 + g (T - T_set)` solved for the air `T = T_wo - s F` this step ends with. Solving it
instead of iterating it makes it stable at any step length. **No condition depends on whether the unit runs in the current
pass**, so the passes cannot swing between on and off.

Heating mirrors the table at the heating set temperature. The unit cools only outside the heating season and heats only
inside it. When the season changes, it stops at once, whatever its run time, and rests for its idle time.

**Only the controller holds the run and idle times.** `system_docs/component_design_principles.md` (part A) says that they protect
the device, so physics enforces them. This unit does not: it follows any signal, and another controller could stop it after one
minute. hisim-component-physics-4g9.61 gives the unit a part that holds them.

### 4.4 The controller above 600 s

The unit runs the share that ends the step at an aim temperature, by the rule in `hisim/part_load.py`. Below the minimum
share it runs at the minimum share for a part of the step. Ramp, run time and idle time do not apply, because a step is
about as long as they are. So a unit that cooled in the step before the heating season starts may heat in the next one.

**The aim is where the short steps hold the air on average**, and that depends on whether the unit modulates or cycles. With
`T_wo`, `F` and `m` as in §4.3:

- If the share that ends the step at `T_set` is at least `m`, the unit modulates and the aim is `T_set`.
- Below it the unit cycles at its minimum share. The air swings between `T_set`, where the unit starts, and the point where it
  stops: `hysteresis` beyond it, or `m F` if the minimum power alone takes the room further, because the unit has to run for
  its minimum time. The aim is the middle of that swing, `T_set - max(hysteresis, m F) / 2`, and the unit runs at most `m`.

For cooling the share of the step is therefore

    min(1, max(0, (T_wo - T_set) / F, min(m, (T_wo - T_set + max(hysteresis, m F) / 2) / F)))

The first design aimed at `T_set - hysteresis / 2` at every load. Measured at 900 s (§7), that is right for cooling with a minimum
share of 0.65, whose unit cycles most of the time. It is wrong for a share of 0.35, whose unit modulates and holds the set
temperature, and for heating with 0.65 (-3.9 % heat, -6.1 % electricity), where the minimum power alone moves the room further than
the hysteresis. The new aim is Q2.

### 4.5 The minimum share and the efficiency at part load

**This section is history.** `roadmap/air_conditioner_redesign_spec.md` §4.3 and §6.2 replace it: medians of eight makers instead of Daikin's
series, a line between two sizes instead of the nearest one, 0.229 instead of 0.32 from 7.1 kW on, a share of its own for heating, and no scale
factor. What still holds is that the efficiency lies on a straight line between the minimum and the nominal power.

It is a parameter of the unit with a source, not a constant of the controller. Daikin's FTXP-N product sheet (ECPEN23-046,
cooling capacity and power input at minimum, nominal and maximum) gives:

| Unit | Capacity min / nominal / max, kW | Minimum over nominal | Efficiency min / nominal / max |
|---|---|---|---|
| 20N | 1.3 / 2.0 / 2.6 | 0.65 | 4.19 / 3.77 / 3.61 |
| 25N | 1.3 / 2.5 / 3.0 | 0.52 | 4.19 / 3.79 / 4.17 |
| 35N | 1.3 / 3.5 / 4.0 | 0.37 | 4.48 / 3.27 / 3.08 |
| 50N | 1.7 / 5.0 / 6.0 | 0.34 | 5.31 / 3.61 / 3.29 |
| 60N | 1.7 / 6.0 / 7.0 | 0.28 | 5.12 / 3.29 / 2.35 |
| 71N | 2.3 / 7.1 / 7.3 | 0.32 | 5.12 / 2.64 / 2.23 |

Full power in HiSim is the nominal capacity, so the share is the minimum over the nominal; the maximum is not used. The one share
of cooling is used for heating too, where the sheet gives 0.24 to 0.52.

The efficiency at the minimum share is that of full power times a ratio, the efficiency at minimum over that at nominal power of
the size nearest to the unit. Between the two powers it lies on the straight line; below the minimum share the unit cycles at it and
keeps its efficiency. It never passes that of a loss-free cycle.

| Unit | Ratio cooling | Ratio heating (COP min / nominal) | SEER of the sheet | SEER without the ratio | SEER with it |
|---|---|---|---|---|---|
| 20N | 1.11 | 1.08 (5.20 / 4.81) | 7.20 | 5.15 | 5.64 |
| 25N | 1.11 | 1.20 (5.20 / 4.35) | 7.20 | 5.29 | 5.73 |
| 35N | 1.37 | 1.11 (4.48 / 4.04) | 7.20 | 4.67 | 5.79 |
| 50N | 1.47 | 1.02 (3.86 / 3.80) | 7.30 | 5.17 | 6.68 |
| 60N | 1.56 | 1.03 (3.73 / 3.63) | 6.82 | 4.74 | 6.26 |
| 71N | 1.94 | 1.17 (3.73 / 3.19) | 6.20 | 3.79 | 5.87 |

The seasonal efficiency (SEER) of the sheet is an independent check, since the ratio does not use it. The last two columns are the
SEER of the simulated law, computed with the cooling hours, the load line and the cycling loss of 25 % of EN 14825. Without the
ratio it lies 27 to 39 % below the sheet, with it 5 to 22 %. A likely reason for the rest is that a real unit is most efficient at a
power between the minimum and the nominal one, which the sheet does not state.

A unit whose request or energy-system file states no minimum takes the one of the size nearest to it. Several units simulated as one take the
minimum share of one unit of the largest size. A scale factor on a catalogue unit leaves the share of that unit as it is.

In a RenoVisor request a multi-split or VRF system counts as one
outdoor unit of its whole size, because all its rooms share the compressor; above 7.1 kW it takes the 0.32 of 7.1 kW. The
request states neither the number of units nor their smallest power, so the mapping report says that this is assumed.

### 4.6 The points of a RenoVisor request

- The size, which decides the price, is the capacity of the point nearest 35 °C; at the same distance the warmer one counts.
- EU data sheets rate a unit at part load below 35 °C (EN 14825): 1100 W at 25 °C for a unit of 2500 W. Written as they are,
  such points make the unit too weak on every day below 35 °C. A point colder than the one that gives the size therefore gets
  at least the size as its capacity. Its efficiency holds at the stated power, here at a share of 0.44, which the point states as
  its `power_share`; at more power the efficiency is lower by the rule of §4.5 (Q3).
- At the point that gives the size, an efficiency above 9.5 when converted to 35 °C is refused, because a loss-free
  refrigerant cycle reaches 9.6 there.
- At every other point, an efficiency above that of a loss-free cycle (14.4 at 25 °C, 19.2 at 20 °C) is lowered to it. Data sheets
  state such values at part load, 20.3 at 20 °C for example.
- An efficiency that is below 1 when converted to 35 °C is refused at every point, since every point is simulated.
- The mapping report calls the points `approximated` where one was changed, and `used` otherwise.

## 5. What changes and what does not

- Results: every house with an air conditioner, at every step length. Every other house keeps its results.
- The older cost calculation no longer takes the price of the catalogue row. For `air_conditioned_house` its investment falls from
  4,080 to 1,500 EUR, its maintenance from 204 to 0 EUR a year and the unit's CO2 from 165.84 to 100 kg. These are fixed values for
  every size (hisim-cost-data-l07.17); the lifecycle cost engine prices the unit by kind and size.
- Public interfaces: the assembly `cooling/simple_air_conditioner` is now `cooling/air_conditioner`, and the component and its result
  columns are renamed with it. The frontend is told before the change reaches it.
- `SimpleAirConditioner`, its controller and their configurations are deleted without an alias: an energy-system file that
  names them is refused and has to name `AirConditioner`.
- The unit refuses a power signal beyond its full power. The simple unit cut such a signal to full power.
- Goldens and twins: the setups with an air conditioner are recorded again.
- Not part of this: heating a RenoVisor house with its air conditioner (hisim-air-conditioner-heats-rooms-q4w8).

## 6. Verification

- The table of §4.3 and the rule of §4.4 are pure functions with direct tests, for cooling and heating.
- The same step solved from different starting passes gives the same result.
- No forced step at 60 s, 900 s and 3600 s, in the cooling months May to September of the house in Aachen and in a year of the
  house in Seville (§7).
- Over the same periods, cooling, heat and their electricity at 900 s and 3600 s lie within 3 % of the 60 s run, for units with a
  minimum share of 0.65 and of about 0.35. `system_docs/modelling_guide.md` (§3) asks for 1 % unless a spec justifies another
  tolerance, and for a test. The reason for 3 %, what misses it and the test are in Q4.
- The energy balance of unit and building closes.

## 7. Measured results

Measured on 2026-12-25 with the code of the first pull request and the predefined household. Aachen is the example house of
§1 (121 m²) with a 2 kW unit from May to September 2021. Seville is `energy_systems/air_conditioned_house.energy_system.yaml`
(171 m²) over the year 2021, whose unit has 3.2 kW at 35 °C and also heats. The house files, scripts and result tables are in tag
`measurements/air-conditioner`, `2026-12-26-air-conditioner-step-length/README.md`. Run again on 2026-12-26, every row came out the
same. Set temperature 24 °C, hysteresis 1 K, ramp 1800 s per kelvin. No run had a forced step. The share of 0.37 is rounded;
the house itself has 1300 / 3500 = 0.3714, and its golden references lie up to 0.05 % beside these rows.

**Cooling:**

| House, minimum share | Step | Cooling, kWh | Electricity, kWh | Starts | Hours above 24.5 °C | Air while cooling, °C |
|---|---|---|---|---|---|---|
| Aachen, 0.65 | 60 s | 694.1 | 139.6 | 247 | 42 | 23.71 |
| | 900 s | 686.7 (-1.1 %) | 137.3 (-1.7 %) | 104 | 36 | 23.88 |
| | 3600 s | 691.1 (-0.4 %) | 138.2 (-1.0 %) | 61 | 35 | 23.84 |
| Aachen, 0.35 | 60 s | 664.1 | 131.2 | 112 | 47 | 24.00 |
| | 900 s | 648.6 (-2.3 %) | 129.1 (-1.6 %) | 101 | 42 | 24.06 |
| | 3600 s | 645.3 (-2.8 %) | 128.6 (-2.0 %) | 58 | 40 | 24.05 |
| Seville, 0.65 | 60 s | 5913.5 | 1123.0 | 1244 | 260 | 23.65 |
| | 900 s | 6028.1 (+1.9 %) | 1134.5 (+1.0 %) | 161 | 217 | 23.77 |
| | 3600 s | 6065.3 (+2.6 %) | 1142.0 (+1.7 %) | 98 | 209 | 23.73 |
| Seville, 0.37 | 60 s | 5679.5 | 1060.8 | 279 | 279 | 24.07 |
| | 900 s | 5670.3 (-0.2 %) | 1057.8 (-0.3 %) | 162 | 263 | 24.10 |
| | 3600 s | 5664.7 (-0.3 %) | 1056.9 (-0.4 %) | 99 | 255 | 24.09 |

**Heating, Seville:**

| Minimum share | Step | Heat, kWh | Electricity, kWh | Starts | Hours below 19.5 °C | Air while heating, °C |
|---|---|---|---|---|---|---|
| 0.65 | 60 s | 6287.3 | 1285.3 | 2545 | 242 | 21.29 |
| | 900 s | 6527.5 (+3.8 %) | 1313.2 (+2.2 %) | 115 | 14 | 20.88 |
| | 3600 s | 6595.6 (+4.9 %) | 1328.8 (+3.4 %) | 50 | 14 | 20.94 |
| 0.37 | 60 s | 5901.9 | 1173.2 | 905 | 23 | 20.34 |
| | 900 s | 5914.4 (+0.2 %) | 1169.4 (-0.3 %) | 122 | 14 | 20.23 |
| | 3600 s | 5938.9 (+0.6 %) | 1174.5 (+0.1 %) | 54 | 14 | 20.26 |

Cooling and its electricity lie within the 3 % of §6 everywhere. The heating of Seville at a minimum share of 0.65 does not, by up
to 4.9 % in heat and 3.4 % in electricity: at 0.65 its unit heats the room by about 2 K within a quarter of an hour and starts 2545 times a year. That unit's own share is 0.37, so
this is a stress test and no house HiSim has.

**The aim of the first design**, `T_set - hysteresis / 2` at every load, gives at 900 s:

| | Cooling | Cooling electricity | Heat | Heating electricity |
|---|---|---|---|---|
| Aachen, 0.65 | -0.2 % | +1.0 % | | |
| Aachen, 0.35 | +4.3 % | +7.5 % | | |
| Seville, 0.65 | +0.3 % | +0.4 % | -3.9 % | -6.1 % |
| Seville, 0.37 | +4.4 % | +6.3 % | +2.4 % | +2.9 % |

**The minimum share matters.** At 60 s, 0.1 instead of 0.35 gives 617.9 kWh of cooling and 123.0 kWh of electricity in
Aachen; the rule is 1.8 % and 0.9 % below that at 900 s.

**The controller of §4.3 used above its range** stays 1.6 % below the 60 s cooling at 900 s and 2.4 % below it at 3600 s
(Aachen, 0.35), about as good as the rule.

**Before**, `air_conditioned_house` with this household used 908 kWh of electricity for 5506 kWh of cooling and 1118 kWh for
5647 kWh of heat at 60 s. The new unit draws more per kWh of cooling because its efficiency now follows the indoor air: it cools a room at
24 °C, not at the 27 °C of the rating.

### RenoVisor

Measured on 2026-12-25 with the code of the second pull request and the predefined household, May to September 2019. The Dutch
house is a terraced house of 110 m² with a set temperature of 25 °C, the Irish one the contract's worked example with 24 °C. Scripts
and result tables: tag `measurements/air-conditioner`, `2026-12-26-renovisor-air-conditioner/README.md`.
"Too warm" counts the hours more than 0.5 K above the set temperature outside the heating season.

| House, request | Step | Cooling, kWh | Electricity, kWh | Starts | Hours too warm |
|---|---|---|---|---|---|
| Dutch, no cooling point: 3.5 kW, 3.75 | 60 s | 346.0 → 382.2 | 73.6 → 83.3 | 3374 → 70 | 74 → 20 |
| | 900 s | 347.4 → 377.1 | 73.6 → 82.3 | 227 → 38 | 75 → 16 |
| Dutch, one point: 3.5 kW, 3.2 | 60 s | 346.0 → 382.2 | 86.3 → 97.6 | 3374 → 70 | 74 → 20 |
| | 900 s | 347.4 → 377.1 | 86.3 → 96.4 | 227 → 38 | 75 → 16 |
| Dutch, three points at full power: 3.5 kW, 4.0 | 60 s | 346.0 → 391.2 | 69.0 → 86.1 | 3374 → 89 | 74 → 16 |
| | 900 s | 347.4 → 392.3 | 69.0 → 86.0 | 227 → 43 | 75 → 12 |
| Dutch, EU data sheet: 3.5 kW, 4.3 | 60 s | 346.0 → 382.2 | 64.2 → 47.8 | 3374 → 70 | 74 → 20 |
| | 900 s | 347.4 → 377.1 | 64.2 → 47.5 | 227 → 38 | 75 → 16 |
| Dutch, EU data sheet: 2.5 kW, 5.15 | 60 s | 311.1 → 354.0 | 47.4 → 38.0 | 2438 → 65 | 88 → 47 |
| | 900 s | 312.5 → 349.8 | 47.4 → 37.7 | 165 → 37 | 90 → 45 |
| Dutch, VRF of 12 kW, 3.2 | 60 s | 542.0 → 501.8 | 141.6 → 139.0 | 2710 → 207 | 45 → 28 |
| | 900 s | 558.0 → 604.0 | 144.9 → 160.2 | 186 → 48 | 47 → 0 |
| Irish, no cooling point: 2 kW, 3.75 | 60 s | 23.9 → 38.2 | 4.5 → 7.2 | 364 → 12 | 6 → 0 |
| | 900 s | 25.0 → 37.2 | 4.6 → 7.0 | 26 → 9 | 7 → 0 |
| Irish, one point: 3.5 kW, 3.2 | 60 s | 28.2 → 38.2 | 6.0 → 8.5 | 483 → 12 | 8 → 0 |
| | 900 s | 30.6 → 37.3 | 6.5 → 8.3 | 35 → 9 | 9 → 0 |

- **More cooling**, because the old controller decided on the room of the step before and switched the unit on and off every
  few minutes, so the room was too warm between two runs. The new unit runs longer at low power and holds the room. The
  exception is the system of 12 kW at 60 s, with 501.8 instead of 542.0 kWh: the old one always ran at 12 kW and cooled the room far
  below the set temperature.
- **More electricity per kWh of cooling** at the same rating point, by 2 to 6 %: the efficiency follows the air the unit holds during
  the step; the old one took the warmer air from before the step, which gives a higher efficiency.
- **Other efficiencies with several points**: the old translation used only the point nearest 35 °C. The three points of the
  full-power data sheet are less efficient in mild air than the Carnot process continues the 4.0 at 35 °C, those of the EU
  data sheets more efficient.
- **900 s against 60 s** lies within 3 % of cooling and electricity, but for the VRF system of 12 kW, with 20 % and 15 %. The house needs 3.5 kW, so the
  smallest power of 3.9 kW already cools it by several kelvin within minutes; at 60 s the room swings between about 21.5 and
  27.5 °C on a hot day, and the long step holds the middle of that swing.
- **Forced steps**: none at 60 s. At 900 s there are 18 to 22 in the five months, before and after. The same Dutch house
  without an air conditioner has 19: its boiler and hot-water tank swing between two states, in every one of these steps.
- **Prices** are unchanged.

## 8. Questions and their decisions

The owner decided all five on 2026-12-26. The options stay as the reasons; "built" marks what the code did at that time.

**Q1. Does the efficiency follow the power share?** The table in §4.5 shows up to 94 % more efficiency at minimum than at nominal
power (71N: 5.12 against 2.64), so leaving it out overstates the electricity of a unit that mostly runs at low power.

- (a) Yes, as its own pull request after the three of §9, with the ratios of §4.5.
- (b) No (built).

**Decided: (a)**, as its own pull request; built (§4.5).

**Q2. Which air temperature does a long step aim at while the unit runs without stopping?** The decided design aimed at
`T_set - hysteresis / 2` at every load. A unit that runs without stopping holds `T_set` at 60 s, for example 24 °C and not 23.5 °C.

- (a) Aim at `T_set` while the unit modulates, and at the middle of the swing while it cycles (built, §4.4).
- (b) Aim at `T_set - hysteresis / 2` at every load.

| 900 s against 60 s | (a) cooling / electricity | (b) cooling / electricity | (a) heat / electricity | (b) heat / electricity |
|---|---|---|---|---|
| Aachen, 0.35 | -2.3 % / -1.6 % | +4.3 % / +7.5 % | | |
| Aachen, 0.65 | -1.1 % / -1.7 % | -0.2 % / +1.0 % | | |
| Seville, 0.37 | -0.2 % / -0.3 % | +4.4 % / +6.3 % | +0.2 % / -0.3 % | +2.4 % / +2.9 % |
| Seville, 0.65 | +1.9 % / +1.0 % | +0.3 % / +0.4 % | +3.8 % / +2.2 % | -3.9 % / -6.1 % |

**Decided: (a)**, as built. It is better for a share of about 0.35, which every unit of 3.5 kW and more has. (b) is better for the
cooling of the smallest units only.

**Q3. How are the part-load points of an EU data sheet used?** Such a sheet states 1100 W with an efficiency of 12.7 at 25 °C for a
unit of 2500 W with 5.15 at 35 °C. The 12.7 holds at 44 % of the power. Before §4.5 HiSim had one efficiency for every power.

- (a) Raise the capacity to the size and keep the efficiency at every power. The efficiency is right near the stated
  power and too high above it.
- (b) Use only the point at 35 °C and continue it by the Carnot law. The efficiency is right at full power and too low below it.
- (c) Read each point as an efficiency at its own power share (built, §4.6). This needs Q1 (a).

| Dutch house, May to September, 60 s | Electricity (a) | Electricity (b) |
|---|---|---|
| 3.5 kW, 4.3 at 35 °C | 47.8 kWh | 72.6 kWh |
| 2.5 kW, 5.15 at 35 °C | 38.0 kWh | 54.2 kWh |

While the 2.5 kW unit runs, it delivers 72 % of its size on average, more than the 44 % of the sheet at 25 °C. So the true value
lies between the two columns. **Decided: (a) at first, and (c) together with Q1**, which is built (§4.6).

**Q4. How closely must 900 s and 3600 s agree with 60 s?** `system_docs/modelling_guide.md` (§3) asks for 1 % of the energies, unless a
spec states and justifies another tolerance, and for a test that asserts it. §6 uses 3 %, and no test asserts it.

The reason for 3 %: the energy depends strongly on the air temperature the unit holds. In Aachen an air 0.31 K cooler (23.75 instead
of 24.06 °C, first design against new one) takes 6.8 % more cooling. An agreement within 1 % therefore needs the mean air of the
short steps to within about 0.05 K, while the air of a cycling unit swings by 1 K and more between start and stop. A long step has no
starts, no ramp and no run time and only estimates the middle of that swing. The minimum share, itself an assumption, matters more:
0.1 instead of 0.35 takes 7 % off the cooling.

| Against 60 s | Within 1 % | Within 3 % | Outside 3 % |
|---|---|---|---|
| 0.37, Seville, the house's own unit | all | | |
| 0.35 and 0.65, Aachen | | all, up to -2.8 % | |
| 0.65, Seville | | cooling, up to +2.6 % | heat +3.8 % at 900 s, +4.9 % at 3600 s, its electricity +3.4 % at 3600 s |
| Dutch and Irish house, units of 2 to 3.5 kW, 900 s | the Dutch unit with three points | the others, up to -2.9 % | |
| Dutch house, 12 kW, 900 s | | | cooling +20 %, electricity +15 % |

The two cases outside have a minimum power above what the house needs. The unit in Seville heats the room by about 2 K within a
quarter of an hour, and with 12 kW the air swings by about 6 K on a hot day, so the middle of the swing is a poor estimate of the average.

- (a) 3 % over a cooling or heating season, and 1 % for `air_conditioned_house` with its own unit. The two cases outside are accepted as
  exceptions and stay in the table above with their deviation.
- (b) 1 % as in the guide. The rule of §4.4 then has to estimate the swing better; Aachen misses 1 % today, and how much work
  this is, is not known.

**Decided: 3 % for now**, with this test (`tests/test_air_conditioner_time_resolution.py`), which runs a few days and not a year.
Reaching the 1 % of the guide is a todo of its own (hisim-air-conditioner-one-percent-r2m8).

| Days, house | Runs | Largest deviation of the energies | The first design at 900 s | Asserted |
|---|---|---|---|---|
| 5 to 11 July, Seville | 60, 900, 3600 s | -0.1 % | +4.4 % cooling, +5.8 % electricity | 1 % |
| 4 to 10 January, Seville | 60, 900, 3600 s | -0.2 % | +3.2 % heat, +4.3 % electricity | 1 % |
| 2 to 8 August, Aachen, 0.35 | 60, 900, 3600 s | -1.0 % | +6.2 % cooling, +9.8 % electricity | 3 % |

Its nine runs take 13 s in one process on the development machine, and it would have caught the first design in each of the three
weeks. The 3 % of the August week gets an entry in `tests/time_resolution_tolerances.py`. A week with little cooling cannot be used:
from 14 to 20 June the house in Aachen needs 4.8 kWh, and 900 s deviates by 0.45 kWh, or 9 %. The test does not replace the season: it
does not see the 2 to 3 % of a whole summer in Aachen.

**Q5. May the building publish how far a watt moves its air?** The first build did: the air without the unit in °C and the response in
K/W, both calculated by the building. `system_docs/component_design_principles.md` (B.2) allows port quantities only.

**Decided: no.** The controller uses the temperature alone. A temperature change per watt is simple for a linear building with one
zone, but with several coupled zones it has no clear meaning. The controller may take a few passes per step to learn it, because that
is what the passes are for. §4.2 describes how, and B.2 needs no exception.

## 9. Beads

Epic hisim-component-physics-4g9.

| Bead | Content | PR |
|---|---|---|
| hisim-air-conditioner-one-unit-a7k3 (P2) | the building's two outputs, the unit with rating points, the new controller; `air_conditioned_house` is measured again | #1873 |
| hisim-air-conditioner-renovisor-switch-b4n6 (P2) | RenoVisor and the assembly use `AirConditioner` | #1876 |
| hisim-air-conditioner-simple-deleted-d9w2 (P2) | `SimpleAirConditioner` and its controller are deleted | #1879 |
| hisim-air-conditioner-part-load-efficiency-c5r8 (P3) | Q1 | – |
| hisim-air-conditioner-long-step-aim-h3v6 (P3) | Q2, as built | – |
| hisim-air-conditioner-eu-data-sheets-p8n2 (P3) | Q3 | – |
| hisim-air-conditioner-step-tolerance-w5j9 (P3) | Q4 and its test | – |
| hisim-air-conditioner-room-response-k7d4 (P3) | Q5 | #1921 |
| hisim-component-physics-4g9.61 (P3) | the unit itself holds its minimum run and idle times (§4.3) | – |

#1873 settles hisim-air-conditioner-runs-into-heating-season-t5hd and hisim-component-physics-4g9.59. Two older beads stay open
besides those of the table:

- hisim-2pwg asks for more than the controller has. Its memory is one declared state, its next power share is a pure function
  and the tests cover the rows and boundaries of §4.3. The declared transition table, the check that every transition is taken
  and the generated tests wait for the boiler pilot, hisim-component-physics-4g9.34.
- hisim-cost-data-l07.17 is settled once the older cost calculation follows the size too.

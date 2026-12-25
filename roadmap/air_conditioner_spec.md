# Spec: HiSim has one air conditioner, which behaves like a real unit at 60 s and agrees with itself at longer steps

Status: decided (owner, 2026-12-25), nothing built yet. Owner: Noah Pflugradt. Epic: hisim-component-physics-4g9.
Builds on: `roadmap/hydronic_part_load_spec.md`, #1638, #1755, #1845, #1869.

## 1. Problem

HiSim has two air conditioners, and neither is right.

| | `AirConditioner` | `SimpleAirConditioner` |
|---|---|---|
| Unit | one row of a catalogue, scaled | capacity and rated efficiency, Carnot law |
| Modes | cools and heats | only cools |
| Power | ramps between 10 % and 100 % | always 100 % |
| Run and idle times | 30 and 15 minutes | none |
| Decides on | the room of the step before | the room of the step before (since #1638) |
| Used by | `air_conditioned_house` | the RenoVisor translator and its assembly |

**The simple unit switches far too often.** At its full 2 kW it lowers the room air of the example house by 1.66 K within
the same 60 s step, and its band is only 1 K wide. Measured with the predefined household in Aachen:

| | 60 s, first July week | 900 s, May to September |
|---|---|---|
| Starts before #1638 | 101 | 121 |
| Starts since #1638 | 918 | 432 |
| Forced steps before #1638 | not compared | 1411 |

Before #1638 the unit decided within the step, but lost its decision in a forced pass: the controller fell back to its old
state, and the unit skipped its calculation. That booked 121.25 instead of 126.06 kWh of electricity from May to September.
Since #1638 it decides on the room of the step before, so it reacts one step late, and the room swings further.

**The older unit ramps its power, but also on the room of the step before.** Its loop is stable only up to a gain of 2 K per
kelvin and step, so it stops ramping above 450 s.

## 2. Decisions

**D1 — There is one air conditioner, `AirConditioner`; `SimpleAirConditioner` is deleted** (owner, 2026-12-25). Two units
with different faults cost more than one that is right. Consequence: RenoVisor, its assembly and `air_conditioned_house` use
the same component and the same controller.

**D2 — The controller decides on the room of the current step** (owner, 2026-12-25). The iterations exist so that components
react to each other within the step. `force_convergence` is the safety net: a forced pass repeats the last decision and
stores it, and the unit, which is physics, always calculates. Consequence: neither the controller nor the unit reads a value
of the step before, except the state the controller itself keeps.

**D3 — At steps of up to 600 s the unit runs like a real one** (owner, 2026-12-25): with a minimum power, a ramp, a minimum
run time and a minimum idle time. The 60 s run is the reference.

**D4 — Above 600 s the part-load rule of the heat pump applies** (owner, 2026-12-25), switched by the same setting,
`SimulationParameters.part_load_above_seconds`. It is calibrated against the 60 s reference.

## 3. Terms

- **Air without the unit**: the indoor air temperature the current step would end with if the unit were off, in °C.
- **Response**: how far one watt taken from the room lowers the indoor air of the current step, in K/W.
- **Power share**: the unit's cooling or heating power over its greatest power at the current outdoor temperature.
- **Minimum share**: the smallest power share at which the compressor can run without stopping.

## 4. Design

### 4.1 The unit (`AirConditioner`, physics)

- The configuration holds **rating points** for cooling and, optionally, for heating: outdoor temperature, capacity and
  efficiency. A RenoVisor request states them in this form. A catalogue unit is a ready-made set of points.
- Between and beyond the points the efficiency follows the Carnot law of today's `SimpleAirConditioner`, with its approaches
  and its minimal lift. With several points, the quality grade is interpolated between them.
- The capacity is interpolated between the points and constant beyond them.
- `AirConditionerType` and the size decide the price, as since #1869. The fixed price of a catalogue row is dropped.

### 4.2 What the building publishes

The building already solves the step's air temperature, which is linear in the heat taken from the room. It adds two outputs,
calculated only when something reads them:

- the indoor air temperature of this step without the air conditioner, in °C;
- the response, in K/W.

Both use the ventilation of the current pass, open windows included. They are port quantities of the room, so a controller
still knows nothing about how the building is modelled.

### 4.3 The controller up to 600 s

It is an `ExplicitStateController` with the mode, the power share and the time since the last change as its state. For
cooling, with `T_wo` the air without the unit, `F` the response times the greatest cooling power, `T_set` the set
temperature, `m` the minimum share, `s_0` the share of the step before and `g` the step length over the ramp time per kelvin:

| Unit | Condition | Next share |
|---|---|---|
| off | idle time over and `T_wo > T_set` | `m` |
| off | otherwise | 0 |
| on | run time over, `s_0 = m` and `T_wo - m F < T_set - hysteresis` | 0 |
| on | otherwise | `(s_0 + g (T_wo - T_set)) / (1 + g F)`, limited to `m` … 1 |

The last row is the ramp `s = s_0 + g (T - T_set)` solved for the air `T = T_wo - s F` this step ends with. Solving it
instead of iterating it makes it stable at any step length. **No condition depends on whether the unit runs in the current
pass**, so the passes cannot swing between on and off.

Heating mirrors the table at the heating set temperature. The unit cools only outside the heating season and heats only
inside it. When the season changes, it stops at once, whatever its run time.

### 4.4 The controller above 600 s

The unit runs the share that ends the step at an aim temperature, by the rule in `hisim/part_load.py`. Below the minimum
share it runs at the minimum share for a part of the step. Ramp, run time and idle time do not apply, because a step is
about as long as they are.

**The aim is the middle between the set temperature and the temperature at which the unit stops**, for cooling
`T_set - hysteresis / 2`. This is where the air of the 60 s reference lies on average while the unit cools.

### 4.5 The minimum share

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

A unit whose request states no minimum takes the one of the size nearest to it. Several units simulated as one take the
minimum share of one unit of the largest size.

## 5. What changes and what does not

- Results: every house with an air conditioner, at every step length. No other house changes: the building calculates the new
  outputs only where they are read.
- Public interfaces: the assembly `cooling/simple_air_conditioner` gets a new name, and so do the component and its result
  columns. The frontend is told before the change reaches it.
- Goldens and twins: the setups with an air conditioner are recorded again.
- Not part of this: heating a RenoVisor house with its air conditioner (hisim-air-conditioner-heats-rooms-q4w8).

## 6. Verification

- The table of §4.3 and the rule of §4.4 are pure functions with direct tests, for cooling and heating.
- The same step solved from different starting passes gives the same result.
- No forced step in a year of either example house, at 60 s, 900 s and 3600 s.
- At 900 s and 3600 s, yearly cooling and electricity lie within 3 % of the 60 s run, for both example houses and for units
  with a minimum share of 0.65 and of about 0.35.
- The energy balance of unit and building closes.

## 7. Measured results

Trial of 2026-12-25 on the example house in Aachen (predefined household, 2 kW, set temperature 24 °C, hysteresis 1 K, ramp
1800 s per kelvin, May to September), with both controllers patched into main. The first pull request replaces these numbers
with its own.

**The 60 s reference and the calibrated rule:**

| | 60 s reference, minimum share 0.65 | Rule at 900 s | Rule at 1800 s | Rule at 3600 s |
|---|---|---|---|---|
| Cooling, kWh | 714.6 | 706.5 | 705.0 | 703.1 |
| Electricity, kWh | 145.0 | 145.0 | 144.9 | 144.6 |
| Air while cooling, °C | 23.70 | 23.77 | 23.77 | 23.76 |
| Hours above 24.5 °C | 41 | 30 | 29 | 29 |
| Forced steps | 0 | 0 | 0 | 0 |

The daily cooling of rule and reference differs by 0.27 kWh on average at 900 s, against 10.2 kWh on a cooling day.

**The minimum share matters.** At 60 s, 0.35 gives 682.6 kWh of cooling and 135.9 kWh of electricity, and 0.1 gives 634.4 and
127.3 kWh. With the aim of §4.4 the rule is 3.5 % above the first and 11 % above the second. In the trial the rule itself had
no minimum share. If the tolerance of §6 is missed with it, the aim has to depend on the minimum share.

**The controller of §4.3 used above its range** gives 693.0 kWh at 900 s and 677.1 kWh at 3600 s, 3 % and 5 % below the
reference.

## 8. Open questions

- **Q1. Does the efficiency follow the power share?** The table in §4.5 shows up to 90 % more efficiency at minimum than at
  nominal power, so leaving it out overstates the electricity of a unit that mostly runs at low power. Recommendation: yes,
  as its own pull request after the three below, with the ratios of §4.5. Bead hisim-air-conditioner-part-load-efficiency-c5r8
  (`owner-decision`).

## 9. Beads

Epic hisim-component-physics-4g9.

| Bead | Content | PR |
|---|---|---|
| hisim-air-conditioner-one-unit-a7k3 (P2) | the building's two outputs, the unit with rating points, the new controller; `air_conditioned_house` is measured again | – |
| hisim-air-conditioner-renovisor-switch-b4n6 (P2) | RenoVisor and the assembly use `AirConditioner` | – |
| hisim-air-conditioner-simple-deleted-d9w2 (P2) | `SimpleAirConditioner` and its controller are deleted | – |
| hisim-air-conditioner-part-load-efficiency-c5r8 (P3) | Q1 | – |

The work also settles hisim-2pwg, hisim-air-conditioner-runs-into-heating-season-t5hd, hisim-component-physics-4g9.59 and
hisim-cost-data-l07.17; the pull request that does so closes the bead.

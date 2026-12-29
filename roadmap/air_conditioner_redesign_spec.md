# Spec: an air conditioner that fits any room, any number of rooms and any maker

Status: the direction and the building of it are decided (owner, 2026-12-26, after reading #1873); the details of §4 are the
author's and open to change. Owner: Noah Pflugradt. Epic: hisim-component-physics-4g9.
Bead: hisim-air-conditioner-redesign-g5w2. Replaces §4.2 to §4.5 of `roadmap/air_conditioner_spec.md`; its decisions D1 (one air
conditioner), D3 (up to 600 s it behaves like a real unit) and D4 (above 600 s the part-load rule) stay.
Builds on: #1862 (the thermostat controller of the radiators), the building's channel for device heat (`HEAT_TO_BUILDING`).

## 1. Problem

The one air conditioner of #1873 is better than the two it replaced, but three parts of its design are wrong.

1. **The building had inputs named after the air conditioner.** `HeatRemovedByAirConditionerInWatt` and
   `HeatDeliveredByAirConditionerInWatt` took exactly one unit. A second unit, a fan coil or a stove needed another pair of inputs and
   another branch in the building. A building with several zones would have needed them per zone. PR 1 of §7 removed them.
2. **The controller works out how far one watt moves the air.** It compares the passes of a step, derives kelvin per watt and
   divides by it. That assumes one room whose air answers linearly to this one device. With coupled zones, or a second device that
   reacts in the same step, the quotient mixes both effects. No real thermostat knows such a number.
3. **The unit without data of its own is a Daikin.** Its smallest power and its efficiency at part load come from the nearest size
   of one Daikin series, and the default preset is a 12 kW Samsung unit. `for_building_load` scales one maker's unit to any size.

## 2. Decisions

**D1 — The building takes the heat of any number of devices, without knowing what they are.** It reads one channel for heat given to
the room air and one for heat taken from it. A device says by a tag and an energy port that it heats or cools the room. No input,
output, method or file of the building names a kind of device for this purpose.

**D2 — A device belongs to one zone by its wiring.** It reads the air temperature of one zone and is connected to the channels of the
same zone. Today a building has one zone, so nothing has to be chosen; several zones (hisim-declarative-systems-b3b.29) add no line to
the air conditioner or its controller.

**D3 — The controller is a room thermostat.** It reads the air temperature, the two set temperatures, the heating season and the
unit's smallest power share. It never sees a watt, and nothing it keeps is a property of the room.

**D4 — There is one thermostat law in HiSim.** The controller uses the proportional-integral law and the within-step solver that the
radiator valves use (`hisim/subcomponents/pi_thermostat.py`). Its result, 0 to 1, is the valve opening there and the power share here.

**D5 — A generic unit has typical values, a product has its own.** Typical means the median of at least five makers. A named product
uses its own data sheet; what that does not state is the typical value, and the configuration says so. No code takes a value from a
single maker's product for a unit that is not that product.

## 3. Terms

- **Power share**: the unit's heating or cooling power over its greatest power at the current outdoor temperature, 0 to 1.
- **Minimum share** `m`: the smallest power share at which the compressor runs without stopping.
- **Demand** `u`: the result of the thermostat law, 0 to 1. With the 2 K band it is 0.5 at the set temperature, 1 when the room is 1 K
  on the wrong side of it, and 0 when it is 1 K on the right side; the integral part shifts this slowly.

## 4. Design

### 4.1 The building's channels

- Two new flows in `InandOutputType`: `HEATING_OF_ROOM_AIR` and `COOLING_OF_ROOM_AIR`, both in W and never negative. An output with both
  tags, or whose port, load type or unit does not fit its channel, is refused, and so is a negative value.
- The building declares one dynamic channel for each, beside the one for the waste heat of devices: `EnergyPort(CONSUMPTION,
  SPACE_HEATING_HEAT)` and `EnergyPort(PRODUCTION, COOLING)`. It adds up what arrives. An empty channel is allowed.
- The unit's outputs `HeatDeliveredInWatt` and `HeatDrawnForCoolingInWatt` carry the tags.
- The rule that occupants keep the windows shut while a device may cool asks whether the cooling channel has a member.
- `air_conditioner_ports.py`, its mixin and its two inputs are deleted. An energy-system file that names the old inputs is refused with
  a message that names the channels.
- The heat of radiators and electric heaters keeps its input `ThermalPowerDelivered`. Moving it to the channels is a bead of its own,
  because it touches every house.

### 4.2 The controller

It stays an `ExplicitStateController`. Its state: the published share and run time of the step, the time since the last change, the
integral part and the solver's memory, which also holds the step and the direction. Whether the unit heats, cools or is off follows from
the share and the direction. `RoomReaction` and everything that serves it is deleted, and so are
the inputs `ThermalPowerDelivered`, `GreatestCoolingPowerInWatt` and `GreatestHeatingPowerInWatt`.

The unit publishes its smallest power share once per direction, `MinimumCoolingPowerShare` and `MinimumHeatingPowerShare`, and 0 where it
does not work. Without that the controller of a unit that only cools would command it all winter and count its run times, now that it no
longer reads the greatest heating power.

Each pass after the first calculates the demand `u` from the air temperature of the pass. The integral part changes once per step. It stands still only while the
unit cannot follow it: at full power in a room on the wrong side, and switched off in a room that asks for nothing. **It keeps falling while a unit
has to run on in a room that asks for nothing.** The radiator valve closes there, so its integral part stands still, and at first the same was built
here. The integral part then rose between two runs and hardly fell during one, and the room was too cold at 60 s. Measured on 2026-12-28 in the
house of `energy_systems/air_conditioner_household_building_sizer.composed.energy_system.yaml` with a 3.5 kW unit (`m` = 0.37) from May to September
2021: 599.9 kWh of cooling with the valve's rule and 564.9 kWh with this one, 6 % less. At 900 s it is 562.5 kWh with either.

**In steps of up to 600 s**

| Unit | Condition | Power share |
|---|---|---|
| off | idle time over and `u >= m` | `m` |
| off | started by an earlier pass of the step | `m` |
| off | otherwise | 0 |
| on | run time over and `u = 0` in the room that `m` leads to | 0 |
| on | stopped by an earlier pass of the step | 0 |
| on | otherwise | `u`, at least `m` |

So a unit starts when the room asks for at least the smallest power it has, and stops when the room is a whole half band on the right
side. The distance between both is the hysteresis; the separate setting `hysteresis_in_kelvin` and the ramp time disappear.

"Off" and "on" mean the step before. **Within one step the unit changes between on and off at most once.** Starting it cools the room in the next
pass, which must not switch it off again: that would be a run shorter than a step. The first pass of a step still reads the room of the step
before, so it repeats the state at the start of the step and decides nothing. A forced pass repeats the last free decision, as the base class
does.

**A step never ends after the first pass.** The simulator ends a step when a pass changes no output, so in a room that stands still the first
pass would be the only one: the unit would not start when its rest is over, and the integral part would not move. The controller therefore
publishes how long the unit has run or rested, `SecondsSinceLastChange`, which changes in every step. In the two houses of
§6.1 every step took at least two passes without it as well, so there it costs nothing and moves no result.

- *A unit at high power goes down before it stops.* That the room is cold enough at a share of 0.9 says nothing about the share `m`, so only
  a pass whose room is the answer to `m` can stop the unit. The solver leads there within the step.
- *A unit that starts gives `m` for the whole step.* The room that its start cools asks for less, so there is nothing to solve.
- *A change of season is the one exception to the first pass*: a unit that ran the other way is off at once. It neither cools against the
  heating for a pass nor waits for its run time.

While the unit runs, the solver looks for the share at which the room, cooled with this share, asks for the same share. Where the answer lies
below `m`, the unit runs at `m` and there is nothing to solve.

**In longer steps** run and idle times do not apply. The unit gives the demand on average: at `u >= m` it runs the whole step at `u`,
below that it runs at `m` for the part `u / m` of the step. The same solver looks for `u`, from the mean share of the pass before.

The heating season decides the direction, as before. The integral part is set to 0 when the direction changes.

### 4.3 The unit

- Rating points, the Carnot law, the energy ports and the refusals stay as they are.
- The unit refuses a power share above 0 and below its smallest one. A smallest share of 0 is no smallest share: it says that the unit does
  not work in that direction, and the configuration refuses it.
- `SplitUnitSizes` with the Daikin table is replaced by `TypicalSplitUnits`, a table per size class of the minimum share, the nominal
  efficiency and the ratio of the efficiency at minimum to that at nominal power, each for cooling and heating, and of the nominal
  heating over the nominal cooling power. Each entry holds the median, the lowest and highest value and the number of makers.
- The data behind it is `hisim/inputs/split_unit_data_sheets.csv`: 32 wall units, one of each of 8 makers in each of 4 size classes, with
  maker, model, link and date of reading. The medians stand in the code, where they are read and reviewed, and
  `tests/test_split_unit_data_sheets.py` recalculates every number of the table from the file and fails when the two differ. **A value that no data
  sheet states is left out, never estimated**; §6.2 says which are missing.
- Between two size classes the values lie on the straight line, beyond them they stay at the outer class. A generic unit of 2 kW has the
  values of 2.5 kW and one of 12 kW those of 7.1 kW, which RenoVisor's note says.
- The unit has one minimum share for cooling and one for heating, because the medians differ (0.36 and 0.28 at 2.5 kW). Where a configuration states
  only one of them, the other stays the typical one.
- `for_generic_split(name, nominal_cooling_power_in_watt, can_heat)` builds the generic unit. It has one rating point per direction, at 35 °C
  and at 7 °C, because the file holds no other; so it has its nominal power also in frost and when it cools at more than 35 °C, where a real unit
  has less (hisim-air-conditioner-generic-frost-e7c2). `preset_generic_split`, the default, is its size of 3.5 kW that cools and heats. The name begins
  with `for_` because every constructor in HiSim begins with `for_` or `from_`. `preset_samsung_ac120`, `preset_cooling_only_split` and `for_building_load` are gone.
- `for_device` stays for a named product of the catalogue. Of its four products only Mitsubishi's SRK71ZR-W has its smallest powers there, from
  its data sheet. All other part-load fields stay `AUTO` in the configuration, which is how it says that the typical values are used. The scale factor is gone: a scaled product is not that product.
- Several units simulated as one state the minimum share of a single one, as before.

### 4.4 RenoVisor

The request does not change. A request can state a cooling point measured at part load, but neither the smallest power nor the efficiency there. So
every unit gets the typical smallest share and the typical ratio of the efficiencies instead of Daikin's, and a unit sized for its house also the
typical efficiency at 35 °C instead of 3.75. The mapping report says "typical of 32 split units of 8 makers", and for the ratio that 5 to 6 of the
makers state it. A multi-split or VRF system gets the same values, although the file holds none; its note says so. The translator's version is 7.16.0.

## 5. What changes and what does not

- Results change for every house with an air conditioner, at every step length, and for no other house.
- PR 1 of §7 changes no result at all, which its reference files show.
- The setups that use the removed presets state the generic unit instead.
- Not part of this: several zones, radiators on the channels, and the unit protecting its own run times (hisim-component-physics-4g9.61).

## 6. Verification

- Two units in one house: both connect without any change to the building, the heat adds up and the balance closes.
- A search test: no name under `hisim/components/building/` contains "air conditioner".
- The controller, tested with a room model that is **not** linear and with a second device that reacts in the same step, holds the
  temperature. This is the case the present controller cannot be right in.
- **The air temperature at which a unit starts and stops** is measured and reported. The integral part shifts the band so that the average
  is the set temperature; a unit that cools a room well below it is a fault of the law, not of the test.
- The table of §4.2 has direct tests for heating and cooling, and each row is played through over the passes of a step, once with a cold start
  and once with a forced pass.
- Measured as in §7 of `roadmap/air_conditioner_spec.md`, the house in Aachen from May to September and the one in Seville over a year, at
  60 s, 900 s and 3600 s, for a minimum share near 0.65 and one near 0.3: starts per day, hours above the set temperature, heat, electricity,
  passes per step, forced steps. Heat and electricity at 900 s and 3600 s lie within 3 % of 60 s. What misses this is reported, not tuned away.
- The seasonal efficiency of the generic unit by EN 14825 beside the median of the data sheets.

### 6.1 Measured: the controller

Both houses are the ones of `roadmap/air_conditioner_spec.md` §7, with the unit's data held the same before and after the change. Aachen: 2 kW
that only cool, May to September 2021. Seville: 3.2 kW that cool and heat, the whole of 2021. `m` is the smallest share. Set temperatures: 24 °C
for cooling and 20 °C for heating. "Start" and "stop" are the air at the beginning of the step in which the unit changes, median and the
range of 90 % of the changes. The average air is weighted with the heat the unit moves. "Too warm" counts the hours more than 0.5 K on the wrong side while the season asks for the unit, "too cool" those
more than 1 K on the right side while it runs. "Passes" is the mean number of passes per step.

Steps of 60 s, the controller of #1873 first and the thermostat second:

| House, `m` | Heat [kWh] | Electricity [kWh] | Starts per running day | Air on average [°C] | Start at [°C] | Stop at [°C] | Too warm [h] | Too cool [h] | Passes |
|---|---|---|---|---|---|---|---|---|---|
| Aachen 0.3 | 808 → 739 | 146 → 135 | 1.5 → 2.3 | 24.21 → 24.45 | 23.8 → 24.2 (23.3–24.8) | 23.0 → 23.5 (22.8–24.1) | 101 → 130 | 10 → 4 | 2.28 → 2.34 |
| Aachen 0.65 | 849 → 730 | 151 → 131 | 3.5 → 2.8 | 23.90 → 24.36 | 24.0 → 24.6 (23.9–25.1) | 22.8 → 23.3 (22.7–23.9) | 87 → 164 | 79 → 8 | 2.19 → 2.20 |
| Seville 0.3, cooling | 6240 → 6041 | 1080 → 1055 | 1.3 → 2.9 | 24.25 → 24.39 | 23.9 → 24.3 (23.8–24.7) | 23.0 → 23.5 (23.1–23.9) | 435 → 519 | 25 → 5 | 2.97 → 3.23 |
| Seville 0.3, heating | 5686 → 5444 | 1053 → 1012 | 2.8 → 7.0 | 20.18 → 20.02 | 20.0 → 19.4 (19.1–19.8) | 21.0 → 20.5 (20.1–21.0) | 20 → 166 | 76 → 13 | as above |
| Seville 0.65, cooling | 6502 → 6011 | 1100 → 1024 | 6.4 → 5.7 | 23.85 → 24.26 | 24.2 → 24.8 (24.3–25.2) | 22.7 → 23.2 (22.6–23.7) | 399 → 804 | 467 → 88 | 2.57 → 2.63 |
| Seville 0.65, heating | 6150 → 5402 | 1149 → 998 | 16.0 → 13.7 | 21.22 → 20.53 | 19.7 → 18.8 (18.2–19.4) | 21.8 → 20.9 (20.2–21.8) | 228 → 884 | 1067 → 396 | as above |

In the heating rows "too warm" means too cold, and the other way round. No step was forced in any run, and no step took more than 5 passes.

Longer steps, the thermostat alone, as the difference from its own 60 s:

| House, `m` | Heat at 900 s | Electricity at 900 s | Heat at 3600 s | Electricity at 3600 s |
|---|---|---|---|---|
| Aachen 0.3 | 0.0 % | +0.2 % | −0.3 % | 0.0 % |
| Aachen 0.65 | +1.2 % | +0.9 % | +0.9 % | +0.7 % |
| Seville 0.3, cooling | 0.0 % | +0.1 % | −0.1 % | +0.2 % |
| Seville 0.3, heating | 0.0 % | −0.2 % | 0.0 % | −0.1 % |
| Seville 0.65, cooling | +0.5 % | +0.6 % | +0.4 % | +0.8 % |
| Seville 0.65, heating | +0.8 % | −0.7 % | +0.8 % | −0.7 % |

What this shows:

- **The unit does not cool a room far below the set temperature.** It stops 0.5 to 0.8 K below it (median), and at most 5 % of the stops lie more
  than 1.4 K below. That is why it moves 3 to 14 % less heat: when cooling the air is 0.14 to 0.46 K warmer than before while the unit moves its heat,
  when heating 0.16 to 0.69 K colder.
- **Over time the room is at the set temperature on average.** In Seville, on the days of 2021 on which the unit runs, the air lies 0.01 K (`m` = 0.65)
  and 0.05 K (`m` = 0.37) below it when cooling and 0.04 K and 0.08 K above it when heating. "Air on average" in the table lies further off,
  because it is weighted with the heat: a cooling unit moves most of it on hot afternoons at full power, when the room is too warm all the same,
  and a heating one with a large `m` warms the room while it runs. In a hot week the average over time is off too: the week from 5 July
  2021 lies 0.6 K above, because the unit runs at full power 43 % of the time.
- **The room is further on the wrong side before the unit starts**: warmer when it cools, colder when it heats, because the average is now the set
  temperature. With `m` = 0.65 half of the starts for cooling lie more than 0.6 K above it, and the hours more than 0.5 K too warm double. When heating
  the hours more than 0.5 K too cold are four times as many (228 → 884), and the median start is at 18.8 °C. That is the swing of a unit whose
  smallest power is more than the house needs, around the right average. The old controller had the same swing around an average that was 1.2 K
  too warm when heating. The air of the building model has no heat capacity, so 2 kW move it by more than 1 K at once; a real room swings less.
- **A unit with a small `m` starts more often than before.** Start and stop lie `2 K · m` apart, 0.6 K at `m` = 0.3, where the old hysteresis was
  1 K. Seven starts per heating day in Seville are far below what the run and idle times allow.
- **Longer steps agree with 60 s to 1.2 %**, where the old controller missed by up to 5 %. All cases but one hold the 1 % of the modelling guide;
  the last one, a unit in Aachen that states `m` = 0.65, is hisim-air-conditioner-one-percent-r2m8. In a single week it is more: 2.0 % at 900 s and 2.1 %
  at 3600 s from 2 to 8 August 2021.
- **The generic unit holds 1 %.** The composed house in Aachen has one of 2 kW with `m` = 0.36. In the same week it moves 0.3 % more heat at 900 s
  and 0.5 % more at 3600 s than at 60 s, with 0.4 % and 0.6 % more electricity. From May to September it is +0.1 % and −0.1 %, of the heat and of the electricity (539.8 and 92.7 kWh at 60 s,
  with the house's own set temperature of 25 °C). `tests/test_air_conditioner_time_resolution.py` holds the week.

### 6.2 Measured: the generic unit

Medians of the data sheets, in brackets the lowest and the highest:

| Size class | 2.5 kW | 3.5 kW | 5 kW | 7.1 kW |
|---|---|---|---|---|
| Minimum share, cooling | 0.360 (0.340–0.520) | 0.261 (0.243–0.371) | 0.250 (0.173–0.340) | 0.229 (0.127–0.324) |
| Minimum share, heating | 0.281 (0.235–0.433) | 0.232 (0.200–0.325) | 0.200 (0.143–0.283) | 0.187 (0.113–0.280) |
| Efficiency at 35 °C, cooling | 4.10 (3.57–4.81) | 3.69 (2.87–4.07) | 3.57 (3.20–3.74) | 3.30 (2.64–3.68) |
| Efficiency at 7 °C, heating | 4.42 (3.81–4.79) | 4.07 (3.72–4.35) | 3.75 (3.53–4.04) | 3.53 (3.15–4.19) |
| Efficiency at minimum over nominal power, cooling | 1.06 (0.74–1.20) | 1.19 (0.87–1.49) | 1.30 (0.97–2.67) | 1.40 (0.71–1.94) |
| Efficiency at minimum over nominal power, heating | 1.11 (0.80–1.23) | 1.11 (0.86–1.29) | 1.27 (0.72–2.48) | 1.41 (0.67–1.72) |
| Heating over cooling power | 1.28 (1.12–1.36) | 1.14 (1.00–1.20) | 1.18 (1.16–1.21) | 1.14 (1.13–1.21) |

The makers are Daikin, Fujitsu, LG, Mitsubishi Electric, Mitsubishi Heavy Industries, Panasonic, Samsung and Toshiba. Six of them state the power
input at the smallest power, on which the two ratios rest: LG and Mitsubishi Electric do not, and Mitsubishi Heavy Industries does not
for 7.1 kW, so that class has five. The other values have all eight. **The ratios scatter widely**: some units are less efficient at their smallest power
than at the nominal one, one is 2.7 times as efficient.

What such a median can tell and what not:

- It gives the order of size of a usual unit. One odd data sheet moves it little, unlike a value taken from one maker.
- It says little about a particular unit. The efficiency at full power lies up to 22 % beside the median of its class, the two ratios between half and twice
  of it. With five or six values one more maker can move the median of a ratio clearly.
- Each maker counts once, however much it sells, and each unit is one that was found with a data sheet. It is not an average of the market.
- The seven medians of a class come from different units, so no single unit has all of them.
- The file holds wall split units only, none of 2 kW, none above 7.1 kW and no multi-split or VRF system.

The seasonal cooling efficiency by EN 14825, calculated from the simulated law as in `roadmap/air_conditioner_spec.md` §4.5, beside the seven
makers that state it (Mitsubishi Electric does not):

| Size class | 2.5 kW | 3.5 kW | 5 kW | 7.1 kW |
|---|---|---|---|---|
| Generic unit | 6.09 | 5.92 | 6.05 | 5.84 |
| Generic unit, if its efficiency did not follow its power | 5.86 | 5.34 | 5.16 | 4.78 |
| Median of the sheets (lowest–highest) | 7.9 (6.7–8.6) | 7.6 (6.5–8.6) | 7.3 (6.8–7.9) | 6.5 (6.2–7.4) |

**The generic unit lies 10 to 23 % below the sheets**, and below the lowest of them in every class, so HiSim overstates the electricity of cooling by 11 to 30 % for such a unit.
The sheets state only two powers. A likely reason is that a real unit is most efficient between them, which the straight line leaves out; this is
not shown. The number is not tuned away; hisim-air-conditioner-approach-sourcing-2be1 holds it. The seasonal heating efficiency was not calculated.

Two houses with the unit they had before and with the generic one, both with the controller of §4.2, at 60 s:

| House | Unit | Heat, kWh | Electricity, kWh | Starts per day | Hours above 26 °C |
|---|---|---|---|---|---|
| Seville (`air_conditioned_house`), 2021 | Daikin of the catalogue, scaled to 0.92 → generic 3.5 kW | cooling 6034 → 6076, heating 5440 → 5441 | 1002 → 1424, 1002 → 1183 | 4.9 → 2.4 | 87 → 48 |
| Aachen, May to September | 2 kW as Daikin's FTXP20N → generic 2 kW | cooling 730 → 739 | 136 → 128 | 1.05 → 0.95 | 42 → 42 |

The scaled Daikin was a top model with a rated efficiency far above the median, so the house in Seville takes 42 % more electricity for
cooling and 18 % more for heating. The generic unit of 3.5 kW is large enough there: the room is not colder in winter than before. At 900 s heat
and electricity lie within 0.2 % of 60 s in both houses. No step was forced.

## 7. Order of work

1. The channels of the building and the tags of the unit; no result changes.
2. The controller.
3. The typical values, the generic unit and RenoVisor's note.

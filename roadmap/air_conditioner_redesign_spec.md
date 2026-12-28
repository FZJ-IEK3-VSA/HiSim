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

It stays an `ExplicitStateController`. Its state: the mode (heating, cooling, off), the time since the last change, the published share
and run time of the step, the integral part and the solver's memory. `RoomReaction` and everything that serves it is deleted, and so are
the inputs `ThermalPowerDelivered`, `GreatestCoolingPowerInWatt` and `GreatestHeatingPowerInWatt`.

Each pass calculates the demand `u` from the air temperature of the pass. The integral part changes once per step.

**In steps of up to 600 s**

| Unit | Condition | Power share |
|---|---|---|
| off | idle time over and `u >= m` | `m` |
| off | otherwise | 0 |
| on | run time over and `u = 0` | 0 |
| on | otherwise | `u`, at least `m` |

So a unit starts when the room asks for at least the smallest power it has, and stops when the room is a whole half band on the right
side. The distance between both is the hysteresis; the separate setting `hysteresis_in_kelvin` and the ramp time disappear.

**Within one step the unit changes between on and off at most once.** Starting it cools the room in the next pass, which must not switch it
off again: that would be a run shorter than a step. The first pass of a step still reads the room of the step before, so it repeats the
state at the start of the step and decides nothing. A forced pass repeats the last free decision, as the base class does.

While the unit runs, the solver looks for the share at which the room, cooled with this share, asks for the same share. Where the answer lies
below `m`, the unit runs at `m` and there is nothing to solve.

**In longer steps** run and idle times do not apply. The unit gives the demand on average: at `u >= m` it runs the whole step at `u`,
below that it runs at `m` for the part `u / m` of the step.

The heating season decides the direction, as before. The integral part is set to 0 when the direction changes.

### 4.3 The unit

- Rating points, the Carnot law, the energy ports and the refusals stay as they are.
- `SplitUnitSizes` with the Daikin table is replaced by a table of typical values per size class: minimum share, and the ratio of the
  efficiency at minimum to that at nominal power, for cooling and heating. Each entry is a median and holds the lowest and highest value.
- The data behind it: at least five makers (for example Daikin, Mitsubishi Electric, Panasonic, LG, Samsung, Toshiba, Fujitsu), wall
  units sold in the EU, with nominal cooling powers near 2.5, 3.5, 5 and 7 kW. Minimum and nominal capacity and power input come from the
  makers' own data sheets. The rows, with maker, model, link and date of reading, are committed as a data file, and a test recalculates
  the table from it. **A value that no data sheet states is left out, never estimated.**
- Between two size classes the values lie on the straight line, beyond them they stay at the outer class. Today a unit of 4.24 kW
  and one of 4.26 kW jump from one product to another.
- `preset_generic_split` is the default: cools and heats, nominal efficiencies from the medians of the same data. Its size is stated by
  whoever builds the house. `preset_samsung_ac120`, `preset_cooling_only_split` and `for_building_load` go; a constructor
  `generic_split(name, nominal_cooling_power_in_watt, can_heat)` replaces them.
- `for_device` stays for a named product of the catalogue. The catalogue has no part-load data, so it takes the typical values there. The
  scale factor goes: a scaled product is not that product.
- Several units simulated as one state the minimum share of a single one, as before.

### 4.4 RenoVisor

The request does not change. A unit without its own part-load data gets the typical values instead of Daikin's, and the mapping
report's note says "typical of N split units of M makers". The translator's version goes up.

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

## 7. Order of work

1. The channels of the building and the tags of the unit; no result changes.
2. The controller.
3. The typical values, the generic unit and RenoVisor's note.

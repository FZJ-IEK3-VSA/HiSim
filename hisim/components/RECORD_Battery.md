# Component record: Battery

Status: draft. Component key: `battery` (the prefix of its criteria slugs).
Class: `hisim.components.advanced_battery_bslib.Battery`. Kind: physics.
Tests: `tests/test_advanced_battery_bslib.py`, `tests/test_battery_installation_location.py`, `tests/test_battery_sizing.py`, `tests/test_battery_round_trip_band.py`. Epic: `hisim-repo-cleanup-o6a`.

## 1. Purpose

`Battery` models an AC-coupled home battery storage system backed by `bslib` (`ACBatMod`). In each
timestep it reads the commanded AC power setpoint (`LoadingPowerInput`, from `BatteryController`),
computes the realized AC and DC power, standby draw, inverter/cell losses, stored-energy change and
updated state of charge from the saved start-of-step `BatteryState`, and publishes the electrical
ports (`ChargingPower`, `DischargingPower`, `StoredEnergyIncreaseInWattHour`) together with the
released heat (`HeatToHeatedZoneInWatt` when installed in the heated zone, `HeatLossInWatt`
elsewhere).

## 2. Interface

<!-- generated: interface (hisim component-record write) -->

Read from the component as built from each preset, from each configuration this record names under 'Also built with', and from each of them with one setting changed: a yes/no field turned over, an enumeration field set to another member, a whole number set to 1 to 9, the component placed in a district. A port that needs anything else is not listed.

### Inputs

| Input | Load type, unit | Mandatory | Default source | Energy port or fluid loop |
| --- | --- | --- | --- | --- |
| `LoadingPowerInput` | LoadTypes.ELECTRICITY, Units.WATT | yes | `BatteryController.LoadingPowerSetpointInWatt` | none |

### Outputs

| Output | Load type, unit | Energy port or fluid loop |
| --- | --- | --- |
| `AcBatteryPowerUsed` | LoadTypes.ELECTRICITY, Units.WATT | none |
| `DcBatteryPowerUsed` | LoadTypes.ELECTRICITY, Units.WATT | none |
| `StateOfCharge` | LoadTypes.ANY, Units.ANY | none |
| `ChargingPower` | LoadTypes.ELECTRICITY, Units.WATT | CONSUMPTION, ELECTRICITY |
| `DischargingPower` | LoadTypes.ELECTRICITY, Units.WATT | PRODUCTION, ELECTRICITY, negated |
| `StandbyPowerInWatt` | LoadTypes.ELECTRICITY, Units.WATT | none |
| `MaximumChargingPowerInWatt` | LoadTypes.ELECTRICITY, Units.WATT | none |
| `MinimumChargingPowerInWatt` | LoadTypes.ELECTRICITY, Units.WATT | none |
| `StoredEnergyIncreaseInWattHour` | LoadTypes.ELECTRICITY, Units.WATT_HOUR | STORED_CHANGE, ELECTRICITY |
| `InverterLossInWatt` | LoadTypes.ELECTRICITY, Units.WATT | none |
| `CellLossInWatt` | LoadTypes.ELECTRICITY, Units.WATT | none |
| `HeatToHeatedZoneInWatt` | LoadTypes.HEATING, Units.WATT | PRODUCTION, ROOM_HEAT |
| `HeatLossInWatt` | LoadTypes.HEATING, Units.WATT | LOSS, ELECTRICITY |

<!-- end generated -->

Meaning and sign of each port, where the generated description does not say it: <one line per port: what it is,
what positive means, what an unconnected input is taken as.>

## 3. Configuration

<!-- generated: configuration (hisim component-record write) -->

| Field | Type, unit | Default | Sized by |
| --- | --- | --- | --- |
| `component_id` | `ComponentID` | `(required)` | no |
| `source_weight` | `int` | `1` | no |
| `system_id` | `str` | `'SG1'` | no |
| `custom_pv_inverter_power_generic_in_watt` | `Sizable[float]`, Units.WATT | `AUTO` | `500.0 * Self("custom_battery_capacity_generic_in_kilowatt_hour")` |
| `custom_battery_capacity_generic_in_kilowatt_hour` | `Sizable[float]`, Units.KWH | `AUTO` | `Min(2.0 * (0.0027397260273972603 * Size.HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR), 1.5 * (0.001 * Sum(Many(Size.PV_PEAK_POWER_IN_WATT)))).at_least(10.0).rounded_to(0.5)` |
| `installation_location` | `Sizable[hisim.loadtypes.InstallationLocation]` | `AUTO` | `Size.TECHNICAL_ROOM_LOCATION` |

- Preset `sized_to_pv` (canonical): the defaults of the table.

<!-- end generated -->

Source of each value and what is refused when the configuration is built: <one line per field: datasheet,
standard or assumption with its reason; the refusal and its condition.>

## 4. State

<!-- generated: state (hisim component-record write) -->

State record: `BatteryState`

| Field | Type |
| --- | --- |
| `state_of_charge` | `float` |
| `recharging_is_blocked` | `bool` |

What the component keeps beside this record is not listed.

<!-- end generated -->

<For each state variable: its initial value and where it comes from, what `i_save_state` and `i_restore_state`
keep, and what a repeated or a forced pass may change.>

## 5. Behaviour

Not checked against the code; where this section and the code or its docstrings differ, they are right.

<The rules of one step, numbered, as statements and formulas with units, in the order they apply: what is
computed from what, every branch, every limit and whether it clamps or fails, what changes with the step length,
what happens at a NaN or an infinite input. Static functions are named with the rule they implement. Each rule
names the criterion that proves it, by its slug.>

## 6. Acceptance criteria

| Slug | Criterion | Status |
|---|---|---|
| `<key>/<two-to-four-words>` | <a property, stated as a rule> | covered / missing (hisim-<bead>) / disputed (F<n>, hisim-<bead>) |

The tests of a criterion are found by its slug: `grep -rn '"battery/<slug>"' tests`, or
`python scripts/check_criteria.py --list battery`.

Every record considers criteria of these kinds, and states why one does not apply: every output's law in its
normal range; every branch and limit; every refused configuration; inputs at 0, at the limits, NaN, infinite and
unconnected; another step length than 60 s; a repeated and a forced pass, and a restored state, giving the same
result; the energy balance at the ports; every preset builds and runs a step.

## 7. Open findings

| F | Where | What | Kind | Proposal | Bead |
|---|---|---|---|---|---|
| F1 | `<path>`, `<Class.method>` | <what was found> | bug / question / testability / code quality / docs | <intended, fix, or option with a recommendation> | <hisim-...> |

## 8. Review

Reviewed on <YYYY-MM-DD> against <commit sha>.

| # | Answer | Finding |
|---|---|---|
| R1 | <yes / no / n/a> | <F<n> or a short reason> |
| ... | | |
| R19 | | |

## 9. Notes for a reimplementation

<What a reimplementation needs beyond sections 2 to 6: external libraries and their versions, operations whose
floating-point order matters, data files read and when, caches, anything section 5 cannot state exactly.>

## 10. Beads

| Bead | Covers | PR |
|---|---|---|
| <hisim-...> | <F<n>, or the slug of a missing criterion> | <#PR or open> |

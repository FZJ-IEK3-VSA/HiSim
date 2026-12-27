# Spec: the heat pump model gets a Carnot-efficiency COP, a part-load penalty, defrosting and a sourced capacity law

Status: decided; implementation per step. Decisions (1) to (7) taken by the owner on 2026-10-21, decisions (8) to
(17) on 2026-11-07, decision (18) on 2026-12-12 (§2), decision 8 amended on 2026-11-08 for the PV-surplus raise and on 2026-12-24 for the supply limit (§3.1);
§8 keeps the review questions with their answers, none is open.
Owner: Noah Pflugradt. Epic: hisim-heat-pump-model-rework-fpqz (P1); children .1 research (closed), .2 COP layer,
.3 defrost, .4 part load and cycling, .5 capacity law, .6 outdoor humidity, hisim-heat-pump-backup-rod-a121 the
backup heating rod (decision 8), hisim-backup-rod-runs-on-ems-raise-9485 its PV-surplus correction (decision 8 as
amended). Evidence: hisim-x2mu (closed).

The model in question is `MoreAdvancedHeatPumpHPLib` (`hisim/components/more_advanced_heat_pump/heat_pump.py`, model
parts in `carnot_cop.py`, `backup_rod.py`, `hplib_operation.py` and `seasonal_cop.py` beside it). It calls hplib (https://github.com/FZJ-IEK3-VSA/hplib) for the
thermal power, the electrical power and the COP of each step, and since hisim-component-physics-4g9.15 scales the
COP to a stated EN 14825 SCOP pair (`ScopCalibration`). Every RenoVisor heat-pump calculation runs this model.

## 1. Problem

hplib fits the COP of a heat pump group (for `model="Generic"`: all air/water or all brine/water units of its
database) as a plane in source, outlet and ambient temperature. hisim-x2mu checked that plane, with HiSim's SCOP
calibration on top, against the certified rating points of about 1,930 Keymark units (1,743 air/water, 176
brine/water; hplib's own raw Keymark exports), three datasheets (Vaillant aroTHERM plus, Viessmann Vitocal 250-A,
alpha innotec Hybrox 8) and Fraunhofer ISE's field study "WP-QS im Bestand". Calibrated to each unit's own two
SCOPs, the Generic air/water plane misses the certified COP (median over units):

| Rating point | Error of hplib + calibration | Why it matters |
|---|---|---|
| A-7/W52 | -33 % | the cold design point of every radiator house |
| A7/W55 | +16 % | mild-day radiator heating and hot water |
| A2/W42 | +11 % | the most heat-weighted bin of the W55 rating |
| A12/W24 | -17 % | mild part load (cycling, see below) |
| A-7/W65 | rod alone (COP 1) | real units reach about 2.0-2.4 |
| hot water | calibrated 3.29 at A7/W55 vs 2.81 certified | field hot-water seasonal factor about 2.8 |

Mean absolute error over all ten points: 12.2 % (air), 10.0 % (brine). The error changes sign with the outdoor
temperature, not with the outlet, so no outlet-dependent calibration factor or cap can remove it; the two-anchor
calibration itself is confirmed (its mean-outlet anchors were the subject of hisim-x2mu).

Three further gaps:

* **No defrosting.** hplib has none. An air/water unit around 0-5 °C at high humidity loses capacity and COP to
  frost on its evaporator, and a reverse-cycle defrost takes heat back out of the water circuit. Field studies put
  the defrost heat at about 4-7 % of the seasonal heat. *Restated 2026-12-18 (decision 19): the 4-7 % was a
  full-load time fraction and UK field data of fixed-speed machines; the targets are now +5 to +8 % space-heating
  electricity and about 6 % of the heat delivered in the frost hours (§3.3).*
* **No part-load or cycling penalty.** The SCOP calibration factor absorbs the cycling losses at the mild rating
  bins, which pulls brine units' W55 COP about 15 % too low (2.5 vs 3.0); certified part-load points show on/off
  brine units +17 to +28 % too high at A12/W30 and air units -17 % at A12/W24.
* **An inverted capacity surface.** hplib's Generic air/water capacity rises towards cold outdoor temperatures at
  low outlets (sized to 8 kW at A-7/W52: 13.2 kW at A-7/W35, 5.75 kW at A7/W35), the opposite of real units
  (Vitocal 251: A-7 6.47 / A2 6.79 / A7 8.00 kW at W35). At the bivalent point hplib's capacity is +49 % above the
  certificates (median, IQR +28 to +70 %).

Data and scripts: the model benchmark of 2026-10-21 (`keymark_eval/`: every model's error per rating point, the A2
defrost dip, the EN 16147 hot-water check, the capacity at the bivalent point) and the defrost and closed-form fit
checks are in tag `measurements/heat-pump-model-rework`, `2026-10-21-heat-pump-keymark-benchmark/README.md`. The Keymark population it
scores (1,743 air/water and 176 brine/water units prepared from hplib's raw Keymark exports in hisim-x2mu), its
preparation scripts and the fit script of the step-(a) PR were not kept; η and d are decision 2. The literature is
§4.

## 2. Decisions

| # | Date | Decision | Reason |
|---|---|---|---|
| 1 | 2026-10-21 | **Hybrid, then replace.** First an own COP layer with hplib's thermal power kept; last, hplib's capacity surface is replaced by a sourced law and the hplib dependency dropped. | The COP error is the largest and is fixed by a closed-form law; the capacity needs its own sourced data. Doing the COP first keeps each step measurable on its own. |
| 2 | 2026-10-21 | **COP = η · T_out / (T_out − T_source + d)** (temperatures in K, the difference in K), one pooled Keymark fit per source type: air η 0.451, d 4.45 K; brine η 0.568, d 4.50 K. The two-anchor SCOP calibration stays on top, and a minimum-lift guard limits the law at small lifts. | It is the constant-Carnot-effectiveness model of IBPSA/AixLib and the principle of EN 15316-4-2. On the Keymark set it cuts the air error from 12.2 % to 7.7 % (A-7/W52 -33 → +12 %, A7/W55 +16 → 0 %, A2/W42 +11 → -2 %) and the brine error from 10.0 to 9.6 % (B0/W55 -15 → +1 %). It beats the quadratic-in-lift fits (when2heat 11.1 %, Staffell 9.1 % calibrated). Field studies find a stable Carnot efficiency (0.32-0.44 air, 0.44-0.52 ground). |
| 3 | 2026-10-21 | **Defrost in two modes, like the space-heating buffer:** at steps ≤ 600 s a dynamic ice-mass model (one ice-mass state, discrete reverse-cycle defrost events drawing heat from the buffer; Zanetti et al. 2025, AixLib style); above 600 s the EnergyPlus/DOE-2 defrost-time fraction from the humidity ratio, without its constant 0.917 derate. Both calibrated to the same targets (A2 about ×0.90; field defrost heat share about 4-7 %, restated by decision 19) so 60 s and 900 s agree over a year. Certified COPs are treated as defrost-free (the SCOP rating runs without defrost). | A 60 s run can resolve single defrost cycles and should; a 900 s step cannot, and a time fraction is the established averaged form. Certificates hardly contain defrost: units pass the EN 14511 test window without defrosting (Nordsyn 2019), and the Keymark A2 points dip by only about 1 % (median), so no double counting. |
| 4 | 2026-10-21 | **Outdoor humidity for all weather sources:** the TRY reader keeps RF and x; the NSRDB and DWD minute sources fetch humidity. No fixed fallback humidity as the plan. | Defrost depends on humidity; a fixed value would hide exactly the weather dependence the model is for. |
| 5 | 2026-10-21 | **Cycling:** no degradation coefficient on simulated steps (HiSim cycles explicitly: minimum running and idle times, part-load ratio); the EN 14825 Cdh (0.9, or 1.0 for an inverter) only inside `StandardizedSeasonalCop` below the minimum output; an explicit start-up loss per start. Default machine type: air/water = inverter, brine/water = on/off; configurable. | A Cd on top of explicit cycling counts the loss twice. Inside the rating the bin method needs Cdh to reproduce what the datasheet rated, so the calibration factor stops absorbing cycling losses. The start-up loss is the physical cost HiSim's own cycles must carry. |
| 6 | 2026-10-21 | **Hot water: no separate model;** the same curve at the hot-water outlet. EN 16147 serves as a check. | The pooled air curve at A7 and the EN 16147 reference outlet is -4 % from the certified hot-water COP (median of 456 units). A separate model would need data a request cannot state. |
| 7 | 2026-10-21 | **Capacity:** replace hplib's inverted capacity surface (+49 % at the bivalent point) in the last step. | The capacity decides when the backup heater runs and how often the unit cycles; it needs EN 14511 capacity tables, a separate data job. |
| 8 | 2026-11-07 | **The backup heating rod stays, as a real backup inside the heat-pump component.** Real units ship with an electric heating rod for the coldest days, so the component keeps one: its own rated electrical power (a sized field, default in §3.1), its own electricity output with its own energy port, its heat into the same circuit as the compressor's. It runs only where the compressor falls short, when the requested heat exceeds the compressor's thermal capacity at the current temperatures or the required outlet exceeds the compressor's maximal outlet, and adds only the missing heat at COP 1, up to its rated power. hplib's COP-1 switch goes, as decision 2 implies. Amends the rod paragraph of §3.1 and Q4; bead hisim-heat-pump-backup-rod-a121. | The 2026-10-21 reading dropped the rod with hplib's switch ("the rod no longer appears in the model's answer"); the owner had understood that as removing hplib's fit artefact, not the backup element every real unit has. Without a backup, a heat pump at its limit (undersized, a day colder than the design point, an outlet above its maximum) delivers less than the demand with nothing to cover it, and the rod's electricity, which decides the SPF of such a unit (hisim-heat-pump-outlet-limit-2vq7: 16 % of a year's space-heating electricity on 70/55 radiators), is missing from the balance. |
| 9 | 2026-11-07 | **Minimum-lift guard (Q1): a lift floor of 12 K for both source types.** Brine then extrapolates below its smallest certified lift (24 K, B0/W24) on rare mild days; the spec says so. | 12 K is the smallest certified lift of the air set (A12/W24); holding the lift keeps the COP at the edge of the data instead of growing without bound. A brine unit sees lifts below 24 K only on rare mild days with a low outlet, where little heat is made. |
| 10 | 2026-11-07 | **Water/water units (Q2) use brine's parameters** (η 0.568, d 4.50 K), flagged as an assumption in the docs. | No Keymark data; a liquid source behaves like brine. Refusing water/water would block a request that states one. |
| 11 | 2026-11-07 | **Named hplib models (Q3): the Carnot law replaces every model's COP;** a named model's datasheet SCOPs calibrate it. | One law for every machine keeps the calibration and the rating consistent; the datasheet SCOPs carry what the named model knows. |
| 12 | 2026-11-07 | **Capacity at hplib's former rod switch (Q4): superseded by decision 8.** The compressor's capacity at the switch stays `P_el,fit` as the interim until step d's capacity law; the backup rod covers the rest, up to its rated power. | With the backup rod the shortfall above the switch is covered instead of lost, so the low interim value only moves heat from the compressor to the rod until step d replaces the capacity surface. |
| 13 | 2026-11-07 | **Uncalibrated default (Q5): the pooled Keymark unit** (air W35 4.46 / W55 3.32); the heat-pump goldens are re-blessed. | A machine without a stated SCOP should be the population's unit, not hplib's Generic plane the law replaces. |
| 14 | 2026-11-07 | **Defrost modes (Q6): the 900 s mode within 1 % of the 60 s mode in yearly heat-pump electricity,** checked in step c's PR. | 1 % is the step-length tolerance the other models hold (emitter spec §7); a larger band would let the step length decide the result. |
| 15 | 2026-11-07 | **Start-up loss (Q7): `t_start_loss` derived from the EN 14825 Cdh test cycles.** | Consistent with the rating method: the same cycles that give Cdh inside `StandardizedSeasonalCop` give the loss per start outside it. |
| 16 | 2026-11-07 | **Brine (Q8): keep the pooled brine fit now, re-judge after step b's cycling term.** | The brine error moves little (10.0 → 9.6 %), and its mild-bin errors are cycling errors that step b's Cdh addresses; judging before that would mix the two. |
| 17 | 2026-11-07 | **Cooling in step d (Q9): a Carnot-efficiency EER fitted to the Keymark cooling data.** | hplib's EER plane goes with hplib; the same law shape with its own fit keeps cooling in the model without a second model family. |
| 18 | 2026-12-12 | **The space-heating charge target stays at today's end target, supply + raise + 2.5 K (fxix.27); the midpoint rule is rejected, and no other rule is chosen.** The owner's criterion of 2026-12-10 (bead hisim-rod-share-step-length-67f0): adopt the midpoint rule only if it brings case B's rod share, heat-pump electricity and delivered heat at 900 s within 1 % of 60 s for the January week and within 2 % for the year, without the floor-heated twin getting worse; otherwise keep today's target. | Measured in §5.1: at 900 s the midpoint rule raises case B's rod electricity by 23.11 % (January week) and 52.14 % (year) against 60 s, and moves the floor-heated twin's space-heating electricity from −0.22 % to +3.35 %. Today's target is within 1 % in both periods: January week rod −0.57 %, total heat-pump electricity −0.01 %; year rod −0.14 %, total +0.25 %. |
| 19 | 2026-12-18 | **The defrost targets, restated (review of #1373):** the A2/84 % multiplier stays ×0.90; the space-heating electricity rises +5 to +8 % over the defrost-free model on a German TRY; the defrost draws about 6 % of the heat delivered in the frost hours (the steps whose outdoor air can frost the coil). The defrost share of the whole year's heat is informative only. The defrost reads the hourly outdoor temperature; bead hisim-heat-pump-model-rework-fpqz.11 moves only the COP. | The 4-7 % "of the seasonal heat" was the prototype's heat-weighted defrost *time* fraction of a machine at full load on four other TRY regions, and UK field data of fixed-speed machines (Energy Saving Trust trial, 2011-12: mostly below 5 %, up to about 7-8 % of all heat delivered). The model meets the A2 value in every frost hour (6.35 %); the twin's year shows 2.7 % because its inverter machine runs at about half load in those hours, the hot water is in the denominator and only 43 % of its heat falls in them: usage and definition, not a model defect (§3.3). |

## 3. Design per step

Each step is its own PR (or a short stack), with its own measurement and golden re-bless. Units are in every name.

### 3.1 Step (a): the Carnot-efficiency COP layer (child .2)

**Law.** For heating (hplib mode 1), every operating point's COP is

    cop_carnot = η · (T_out + 273.15) / (max(T_out − T_source, lift_floor) + d)

with `T_out` the outlet (hplib's: return plus its lift, 5 K nominal), `T_source` the source the heat pump reads
(outdoor air for air/water; brine or well water for brine and water/water), all in °C. Parameters per source type,
as class constants with their source (no configuration fields, since no request or preset states them):

| Source | η | d in K | Fit |
|---|---|---|---|
| air (hplib groups 1, 4) | 0.451 | 4.45 | pooled least squares over the ten EN 14825 / EN 14511 points of 1,743 Keymark units |
| brine (groups 2, 5) | 0.568 | 4.50 | the same over 176 units, brine at 0 °C |
| water (groups 3, 6) | brine's | brine's | no Keymark data; liquid source like brine (decision 10, flagged as an assumption in the docs) |

**Minimum-lift guard.** The law grows without bound as the lift shrinks (it turns negative where the source is
warmer than the outlet, e.g. A30/W25). The lift in the denominator is held at no less than `lift_floor` = 12 K, the
smallest lift any certified point has (A12/W24). Below that the law is not evidenced; holding the lift keeps the
COP at its value at the edge of the data (air: 8.15 at W24 uncalibrated) instead of extrapolating. Decided for both
source types (decision 9); brine has no certified point below a 24 K lift (B0/W24), so between 12 K and 24 K the
brine law extrapolates, which happens on rare mild days with a low outlet.

**Calibration.** `ScopCalibration` and `StandardizedSeasonalCop` are unchanged in method; they rate the machine
with the new COP. With a stated SCOP pair the calibrated machine still rates exactly at the stated SCOPs. Without a
stated SCOP the machine is the pooled Keymark unit: EN 14825 rates it at W35 4.46 / W55 3.32 (air; Keymark median
4.60 / 3.39) and 4.74 / 3.94 (brine; median 5.20 / 3.90). hplib's Generic plane rated 4.74 / 3.40 and 4.85 / 4.02.
The law replaces the COP of every hplib model, also a named manufacturer model, whose datasheet SCOPs calibrate it
(decision 11).

**Thermal power and flow.** hplib still gives the thermal power, the mass flow and the outlet; the electrical power
becomes `P_el = P_th / cop`. hplib's own COP plane only shapes its capacity (`P_th = P_el,fit · COP_fit`).

**The heating rod.** hplib switches to its heating rod alone where its own COP plane reaches 1 (for the 8 kW
Generic air unit: A-7/W65, A0/W69; it then books its reference power, 8.1 kW, at COP 1), and adds the rod to the
compressor where the compressor alone cannot reach the minimum power. The new COP stays well above 1 at every
realistic lift (air A-15/W75: 1.66), so the rod no longer appears in the model's answer: where hplib's plane
switches to the rod, the capacity continues as the compressor's at hplib's switch, `P_th = P_el,fit` (continuous
there, so no 3.3 kW jump), and the compressor-plus-rod branch becomes the compressor raised to the minimum power.
A backup heater, where a system has one, is a separate component. Consequences: the straddle handling around the
rod switch (#930; its fix #1097, hisim-g0dp) no longer meets a jump, and hisim-z0v4 (calibrated compressor below
COP 1 next to the switch) is moot. Both stay consistent: whichever of #1097 and step (a) merges second removes or
keeps the straddle path as dead-but-harmless.

*Amendment (owner, 2026-11-07, decision 8):* the paragraph above stays as the record of the 2026-10-21 reading; what
is built is this. The model keeps a backup heating rod, as a real unit ships with one, but as a real backup and not
as hplib's COP-1 fit artefact:

* **Where.** The rod is part of the heat-pump component. Its rated electrical power is a configuration field
  `heating_rod_rated_electrical_power_in_watt`, a `sized_field`; the default rule gives 9 kW, reduced to the
  machine's rated thermal power at the design point where that is smaller. Source: the residential indoor units of
  the main manufacturers carry one element class, 6 or 9 kW, switchable in 3 kW stages by the installer (Vaillant
  uniTOWER plus / VWZ MEH 97: 9 kW; Viessmann Vitocal 250-A: 9 kW in 3/6/9 kW stages; Daikin Altherma 3: 3, 6 or
  9 kW; Bosch Compress 7000i AW indoor unit: 9 kW; Stiebel Eltron HPA-O and WPL: 8.8 kW), independent of the
  outdoor unit's size, and the installer's stage setting keeps the rod below the compressor's rated heat. This is an
  assumption to verify against the datasheets in the step PR. The field is in `describe`; a preset or a request may
  state it. The rod's electricity is its own output, `ElectricalInputPowerHeatingRod` (W), with its own energy port
  (consumption of electricity), and is also counted in `ElectricalInputPowerTotalHeatpump`, which the meter reads;
  its heat goes into the same flow as the compressor's (the space-heating or the hot-water outlet), so the heat
  ports do not change. The balance and the KPIs thereby see the rod's electricity apart from the compressor's.
* **When** (as amended by the owner on 2026-11-26 and 2026-11-08, below). Only where the outlet the controller needs
  without the energy manager's raise exceeds the compressor's maximal outlet. A request above the compressor's
  thermal capacity below that limit, case (1) of the original decision, is no longer a trigger of its own (owner,
  2026-11-26; the space-heating controller's release in the amendment of 2026-12-26 below is the exception):
  the heat pump holds its outlet at a set point, so its request is a control target, not a demand, and what the
  compressor cannot deliver below its maximal outlet is not delivered. That limit is the configured maximal supply temperature of hisim-heat-pump-outlet-limit-2vq7 once it
  exists; until then the outlet at which hplib's fitted plane reaches COP 1 at the current source temperature
  stands in, the line at which hplib switched to its rod: for the 8 kW Generic air unit 56.7 °C at A-7, 69.0 °C at
  A0 and 81.4 °C at A7, so a house on 70/55 radiators needs the rod on the coldest days until 2vq7 brings the
  configured limit. The compressor runs at its continuous COP (the law above) up to its capacity at its maximal outlet,
  and the rod adds only the missing heat, at COP 1, up to its rated power: the heat that lifts the compressor's flow
  from its maximal outlet to the outlet required without the raise, `m_flow · c_p · (T_unraised − T_max)`. What the
  rod cannot cover is not delivered. Where the
  compressor copes, the rod does not run at all: no rod on a mild day, and no rod inside the rating (the bins of
  `StandardizedSeasonalCop` are covered by the compressor; the rod is not part of the calibration).
* **Per step.** The rod decision is an energy decision per step, requested heat against the compressor's capacity
  over the step, not a fixed return temperature as hplib's switch was. Above 600 s, where the heating side runs
  the compressor for a part of the step (the start-of-step part-load rule), the rod covers only the missing share
  of the step as well: `E_rod = min(Q_unraised − Q_up_to_T_max, P_rod · Δt)`, with `Q_unraised` the step's request at
  the outlet required without the raise and `Q_up_to_T_max` the heat its flow carries up to the compressor's maximal
  outlet, never the whole step because the
  return crossed a line. This removes one cause of hisim-rod-share-step-length-67f0 (case B, January week: 37-41 % rod
  share at 60 s against 59-60 % at 900 s), hplib's whole-step switch at a fixed return. The investigation of
  2026-11-07 found the larger cause outside the heat pump: above 600 s the heat pump charges toward a target 2.5 K
  above the set point (fxix.27), so at 900 s it heats from water too hot for it and its outlet limit passes the heat
  to the rod (+6-8 % electricity). The owner left the target to a fresh measurement after #1113 (2026-11-07). That
  measurement (§5.1, 2026-12-12) no longer shows the gap with today's target (January week: 14.80 % rod at 60 s,
  14.72 % at 900 s), and the midpoint rule fails the owner's criterion, so the +2.5 K end target stays (decision 18).
* **hplib's switch.** hplib's COP-1 switch and its compressor-plus-rod branch go (the Carnot COP stays above 1 at
  every realistic lift, decision 2); the capacity continues as the compressor's at the switch, `P_el,fit` (decision 12),
  and the rod covers the shortfall above it. The straddle handling (#930, #1097, hisim-g0dp) and hisim-z0v4 stay
  moot as stated above. #1113 (child .2, open) keeps its Carnot COP and, instead of removing the rod, adds the
  backup rod: the sized field, the rod output and its port, the two triggers, the per-step share and the tests of
  §5; bead hisim-heat-pump-backup-rod-a121 holds the work.

*Amendment (owner, 2026-11-08, decision 8):* the raised part of a storage target is not a shortfall the backup rod
covers. The energy manager lifts the space-heating and hot-water targets on PV surplus, so an outlet it asks for can
lie above the compressor's maximal outlet while the outlet the house needs without the raise lies below it. The rod
runs only where the unraised outlet exceeds that limit, and lifts only to the unraised outlet; the compressor charges
towards the raised outlet but is capped at its maximal outlet, with the rod off for the raised part. Both L1
controllers publish the outlet they would ask for without the raise beside the raised one, so the physics component
never reads the energy manager's modifier. Above 600 s the part-load ratio follows the capped outlet through the
store's end temperature, and the heat booked is the heat the averaged flow carries. A raised hot-water charge ends
where the tank can get to: the heat pump publishes the highest hot-water supply a raise reaches
(`MaximalOutletTemperatureForDHWInCelsius`, its compressor's maximal outlet, at most the maximal hot-water supply), and
the hot-water controller aims a raised charge at `max(t_max, min(t_max + raise, that limit))`, ending it the charge
end below (owner, 2026-12-12); without it, below about -0.6 °C outside a raised charge never ended while the raise
lasted. Bead hisim-backup-rod-runs-on-ems-raise-9485 holds the work; its verification is the second rod row of §5.

*Amendment (owner, 2026-12-24, decision 8):* the compressor's maximal outlet in space heating is the setting
`maximal_space_heating_supply_temperature_in_celsius` (bead hisim-heat-pump-outlet-limit-2vq7), 75 °C by default and the
same at every outside temperature. The rod runs only for an unraised set point above it, not because the compressor's
minimum output would overshoot it. Left unwritten, the setting follows the heat pump's refrigerant (R290 75 °C, R32 60 °C,
R410A 55 °C; 75 °C without one; bead hisim-heat-pump-limit-by-refrigerant-h7qx). Behind a mixed buffer the compressor and
the rod share a lift above it from the emitters' colder return on, which the buffer passes on: the compressor up to the
limit, the rod the rest.

*Amendment (2026-12-26, decision 8; Option A of hisim-heat-pump-rod-release-12c3 / hisim-heat-pump-model-rework-fpqz.8):*
the space-heating L1 controller releases the backup rod on a sustained capacity shortfall below the **unraised**
switch-on point (`BackupRodReleased`, 0 or 1), as specified in `roadmap/heat_pump_modulation_spec.md` §9 and D11.
While the controller heats on its own unraised need, the heat pump is actually heating space (`ActualPartLoadRatioSh > 0`,
not charging hot water or locked in idle time) and the buffer's start-of-step temperature stays below the unraised
switch-on point, the controller accumulates elapsed shortfall seconds in its saved state; once prior shortfall time
reaches `heat_pump_minimum_running_time_in_seconds` (600 s where the heat pump states none), it publishes
`BackupRodReleased = 1`, resetting cleanly to 0 once the buffer
reaches the unraised switch-on point or heating stops. While `BackupRodReleased = 1`, `BackupHeatingRod.heating` adds
`min(max(Q_unraised − Q_compressor, 0), P_rod)` at COP 1, never covering a PV-surplus raise and keeping the existing
outlet-limit trigger unchanged when not released.

**Cooling** (mode 2) stays hplib's EER.

**Hot water** uses the same law at the hot-water outlet (decision 6).

**Hot path.** The law is closed-form and is evaluated where hplib is evaluated today, once per cached 0.1 K grid
point; the result cache stays.

### 3.2 Step (b): part load and cycling (child .4)

* `StandardizedSeasonalCop`: where a bin's demand is below the machine's minimum output, the bin's COP becomes
  `COP_full · CR / (Cdh · CR + 1 − Cdh)` (EN 14825:2022) with `CR` = demand / minimum output and Cdh
  0.9 for an on/off machine, 1.0 for an inverter (decision 5). The minimum output is the configuration's
  `minimum_thermal_output_power_in_watt` for an inverter and the full output for an on/off unit.
* A configuration field `compressor_control` (enum `INVERTER` / `ON_OFF`); default by source type: air/water
  inverter, brine/water on/off. RenoVisor states nothing about it and takes the default.
* A start-up loss per start (*since 2026-12-26 the start-up profile at the end of this section; the rule here and the
  two notes on its 60 s and its cap are the history*): each start books an extra electrical energy `E_start = P_el,nominal · t_start_loss`
  (an equivalent time of full-power electricity for the pressure build-up and the cold heat exchanger), taken in
  the first step of a run so the energy balance closes. `t_start_loss` is derived from the EN 14825 Cdh test cycles
  (decision 15); the derivation is in the step's PR.
  *As built (owner decisions of 2026-12-13, PR review of step b):*
  * **What a start is.** A start books the loss only in a step whose compressor draws electricity: a step whose
    compressor runs after a step in which it did not. A brine machine entering passive cooling runs only its brine
    pump and books no loss; the `Number of heat pump starts` KPI keeps counting mode entries.
  * **`P_el,nominal` is the step's own full-load electricity** in the mode the start enters: the published
    `ElectricalPowerAtFullLoadSpaceHeatingInWatt` for space heating, the same quantity at the tank's return for hot
    water, a whole active-cooling step's compressor electricity for cooling. It is the draw that goes with the
    full-load COP the derivation equates, and it follows the weather and the SCOP calibration. hplib's `p_el_ref`
    is not used: it scales hplib's own COP plane, which step a replaced, and lies 1.3 to 5 times above any draw the
    simulated machine has.
  * **`t_start_loss` = 60 s, provisional.** It assumes a 10 min on / 10 min off test cycle (CR 0.5, Cdh 0.9:
    600 s · 0.1 · 0.5 / 0.5); that cycle is HiSim's assumption, not a cited clause of EN 14825:2022. 60 s lies
    inside the 1-2 min of Q7. A sourced compressor warm-up time per start replaces it (bead
    hisim-compressor-warm-up-source-8c3e).
  * **Every compressor control pays it, the inverter too.** The rating's Cdh of 1.0 for an inverter does not
    contradict this (decision 5): the rating answers the label, measured where an inverter modulates, so its
    rating points hardly cycle; the simulated starts answer the run, and each is a real pressure build-up.
  * **KPIs.** The loss is its own KPI, `Start-up loss energy of the heat pump` (kWh), and part of
    `ElectricalInputPowerTotalHeatpump`, the meter, the costs and CO2. The SPF and the per-mode electricity
    exclude it until bead hisim-start-up-loss-spf-5e4b attributes each start's loss to the mode it enters; the
    per-step `COP` output is a steady-state COP and excludes it. *(Superseded on 2026-12-14: the loss is folded into
    the per-mode electricity, below.)*
  *Amendment of 2026-12-14 (owner decision, golden update of PR #1377): the loss never raises the compressor's
  electricity above full load.*
  * **The cap.** In every step the compressor's electricity, its running draw plus the booked start-up loss, stays at
    or below that step's full-load electricity of the mode it runs in (the same `P_el,full` as above). Each start
    still owes 60 s of its mode's full-load electricity; a step whose compressor runs books
    `min(pending / Δt, P_el,full − P_el,running)`, never below 0, and the remainder stays pending into the next steps
    the compressor runs in. A new start adds its own 60 s. At 900 s the step-average full load is the bound. The
    pending energy is part of the heat pump's step state (`StartUpLossLedger` in `cycling.py`), so repeated passes
    of a step book it once.
  * **A stop drops the remainder.** Whatever is still pending when the compressor stops (no compressor electricity,
    passive cooling) is dropped, not booked in the off step. The heat pump logs created, booked and dropped energy
    after the run. Measured on the full year 2021 of `household_heatpump_building_sizer`: at 60 s 16.29 kWh created,
    15.93 kWh booked, 0.37 kWh (2.2 %) dropped, almost all after hot-water starts; at 900 s 14.69 kWh created,
    13.90 kWh booked, 0.78 kWh (5.3 %) dropped, all after hot-water starts (before the fold below, which moves
    these figures a little). The KPI reports what was booked.
  * **Why.** Booked on top of the step's compressor electricity, a hot-water start, which already runs at full load,
    drew about twice its full load in its start step: in the July week at 60 s `Max power from grid` rose from
    0.21 kW on main to 2.33 kW (1.25 kW with the cap). Literature and the owner's own measurements agree that a start
    draws at least its start/hold power and at most its full load, while it delivers reduced heat: inverter heat pumps
    start with a fixed higher-frequency phase for the first minutes (IEA HPT Annex 57 Task 3 report, §2.5.4,
    https://heatpumpingtechnologies.org/annex57/wp-content/uploads/sites/69/2024/03/task-3reportdtifinal.pdf); a
    Panasonic inverter compressor manual asks to hold 50-70 rps for about 1 min after a start for oil return; the heat
    output rises over 168-723 s while the refrigerant redistributes (MERL TR2023-127,
    https://www.merl.com/publications/docs/TR2023-127.pdf).
  * **The fold into the per-mode electricity (owner decision of 2026-12-14, bead hisim-start-up-loss-spf-5e4b).**
    What a step books is added to the electricity output of the mode of the start it came from:
    `ElectricalInputPowerSH`, `ElectricalInputPowerDHW` or `ElectricalInputPowerForCooling`. The pending energy is a
    queue, oldest start first, so energy a hot-water start left pending and a later space-heating step books still
    counts as hot-water electricity. `ElectricalInputPowerStartUpLoss` stays as an informational output without an
    energy port, so the meter, the energy balance and the costs count the loss once, through the per-mode ports;
    `StartUpLossPowerInWatt` stays the loss port. Reason: the energy manager reads only `ElectricalInputPowerSH` and
    `ElectricalInputPowerDHW`, so with a separate loss port the loss never reached its balance. Its balance and the
    meter's sum differed by up to 83 W (`tests/test_energy_manager_meter_agreement.py`), and the loss came from the
    grid while PV charged the battery (July-week peak 1.25 kW). With the fold the agreement holds in all ten twins and
    the July-week `Max power from grid` is back at main's 0.21 kW. The SPF, the per-mode electricity KPIs and the
    SEER now include the loss: in the full year at 60 s the SH SPF falls from 4.229 to 4.221 (−0.18 %) and the
    hot-water heat over electricity from 2.872 to 2.848 (−0.84 %). Because the energy manager now sees the loss,
    its dispatch moves slightly: the starts go from 584 to 581 at 60 s and from 529 to 530 at 900 s, and 0.36 kWh
    (2.2 %) of the 16.26 kWh owed at 60 s is dropped, 0.85 kWh (5.8 %) of 14.75 kWh at 900 s.
  * **Replaced by a start-up profile (2026-12-26, bead hisim-start-up-power-profile-1b4b, superseding
    hisim-compressor-warm-up-source-8c3e).** The 60 s of equivalent loss time and the queue of pending energy, and with
    them the remainder a stop dropped, are gone. `StartUpProfile` in
    `hisim/components/more_advanced_heat_pump/cycling.py` gives the heat and the electricity of a start:
    * **Electricity.** For the first 60 s the compressor draws `P_el(t) = min(P_full, max(f_hold · P_full, P_cmd))`,
      then `P_cmd`. `f_hold = 0.50` for `INVERTER` (IEA HPT Annex 57 Task 3 report §2.5.4 fixed higher-frequency
      start-up phase, e.g. 40 Hz; Panasonic inverter compressor manual 50–70 rps for ~1 min for oil return; Danfoss
      VZH / CDS303 ~50 rps initial speed; the sources give speeds, and taking the share of the speed for the share of
      the power is an assumption) and `f_hold = 1.0` for `ON_OFF` (Uhlmann & Bertsch 2012, *Int. J. Refrig.*
      35(8):2138–2149; O'Neal & Katipamula 1991; Henderson & Rengarajan 1996). The 60 s have no source of their own for
      `ON_OFF`, which runs at full load anyway.
    * **Heat.** It rises along `1 - exp(-t / tau_th)` with `tau_th = 120 s` (Garde et al. 1997, CLIMA 2000,
      arXiv:1212.5665; O'Neal & Katipamula 1991; Uhlmann & Bertsch 2012; Qiao & Laughman 2023, MERL TR2023-127, rise
      time 168–723 s), in heating, hot water and active cooling. A step takes the mean of that curve over the time its
      compressor runs, and its COP at the outlet the reduced heat gives. The values were measured on air-source units and
      are used for every source type.
    * **Loss.** The electricity beyond that of the heat is booked for the first 600 s (`5 · tau_th`) in the mode of the
      step that draws it, never above `P_full`, and leaves through `StartUpLossPowerInWatt`. Nothing is carried over a stop.
      Where the capacity or the condensation floor caps the outlet, the machine withholds less heat and loses less.
    * **When a start-up begins.** At a start from standstill, and where the cycle turns round between heating and
      cooling: then the other heat exchanger is cold. The elapsed time is the control track's running time, so there is
      no second clock. `CounterOnOff` counts starts from standstill only.
    * **Above the part-load threshold.** The starts the controller estimates inside a step cost the loss of a whole run
      each, at least the minimum running time, and do not reduce the step's heat: the real machine runs a little longer
      for it. No starts are estimated inside a cooling step. In a step that charges hot water and cools, the hot water
      carries the start-up, and the cooling step that follows has its own.
* Verified against the certified A12 points (§5).

### 3.3 Step (c): humidity and defrost (children .6 and .3)

* **Humidity (.6).** The weather publishes `RelativeHumidity` (%) and the humidity ratio (g/kg) for every source:
  TRY keeps RF and x (dropped today by `RAW_COLUMNS` in `hisim/components/weather/calculation.py`); NSRDB and DWD
  minute sources fetch humidity from the upstream services (NSRDB "Relative Humidity", wetterdienst). The weather
  cache keys change with it. A test per source.
* **Defrost, steps ≤ 600 s.** One state, the ice mass on the evaporator, in kg. It grows while the coil
  (`T_coil = 0.82 · T_out − 8.589` °C, EnergyPlus's coil-temperature correlation) is below 0 °C and below the air's
  dew point, at a rate proportional to the humidity-ratio difference between the air and saturation at the coil
  and to the evaporator heat flow. Its effect while it grows: capacity and COP fall with the ice mass (blocked air
  flow). At a threshold mass the unit defrosts by reversing its cycle for a fixed time: the compressor draws
  electricity, the outlet delivers no heat, and the melt heat (latent plus sensible, over a defrost efficiency) is
  drawn from the water circuit (the buffer sees a negative heat flow). Then the ice mass is 0. One calibration
  parameter (the growth coefficient), fitted to the targets below. (Zanetti et al. 2025; AixLib's ice-mass
  approach.)
* **Defrost, steps > 600 s.** The EnergyPlus/DOE-2 time fraction `f = 1 / (1 + 0.01446 / Δw)`, `Δw` the
  humidity-ratio difference air minus saturation at `T_coil` (kg/kg, at least 0), below 5 °C outdoor; per step the
  heat delivered is reduced by the share `f`, and the defrost heat `f`-weighted is drawn from the circuit, without
  EnergyPlus's constant 0.917 derate. One scale parameter on `f`, fitted to the same targets.
* **Targets for both modes:** COP at A2 / 84 % relative humidity about ×0.90 of the defrost-free COP; defrost heat
  4-7 % of the seasonal heat on a German TRY (prototype on TRY: +5 to +8 % seasonal electricity). *Restated
  2026-12-18 (decision 19): space-heating electricity +5 to +8 % over the defrost-free model, and about 6 % of the
  heat delivered in the frost hours; the seasonal share is informative.* The 900 s mode
  agrees with the 60 s mode within 1 % of the heat pump's yearly electricity, checked in step c's PR (decision 14).
* Certified COPs and the SCOP rating stay defrost-free (decision 3), so the calibration does not change.
* Brine and water sources: no defrost.
  *As built (owner decisions D1-D5 of 2026-12-14 and of 2026-12-15 on the review of PR #1373, bead
  hisim-heat-pump-model-rework-fpqz.3; PR #1373 merged on 2026-12-17 with part of them, the follow-up of bead
  hisim-defrost-review-fixes-d29f with the rest):*
  * **The machine's size (D1).** The ice mass that starts a reverse cycle is 0.25 kg per kW of rated thermal power
    (2 kg at the 8 kW the constants were fitted on). So every size at full load defrosts as often as an 8 kW machine
    in the same weather and draws defrost heat in proportion to its size, in both modes.
  * **The coarse step (V2).** The heating operation keeps `1 - f` of its heat at every running share, and the
    reverse cycle runs `f r` of the step.
  * **Hot-water steps (D2).** The defrost heat comes from the space-heating water (decision 3), so the defrost's
    compressor electricity is space-heating electricity in a hot-water step too.
  * **Net heat (D3).** The heat KPIs and the SPF count the heat net of what the defrost draws back, at every step
    length. Cooling is decided by the mode, never by a negative sign: each step's operation carries its mode
    (`HeatPumpOperation.cools`), a defrost's draw is no cooling output, `ThermalPowerDrawnForCooling` carries none
    of it, and the EER output stays the cooling EER.
  * **The calibration (D5).** Both constants are fitted to x0.90 at A2/84 % with the average frost derate inside
    (`scripts/fit_heat_pump_defrost.py`). The coarse step's heating share runs at the average derate where frost
    grows (1 - 0.02 / 2), the fine step's at the derate of its ice. The reverse cycle's COP is the machine's own
    Carnot-efficiency law at the defrost's conditions: the heat flows downhill from the water to a 0 °C coil, so the
    law holds its 12 K minimal lift, 0.451 · 273.15 / 16.45 = 7.49 (as merged with #1373: 4, from a cooling-EER
    analogy that ran the wrong way, and a fit to 0.89). The 2 % derate at the threshold is derived from the Keymark
    A2 dip of about 1 % (decision 3): a linear derate that averages 1 % over a build-up is 2 % at its end.
  * **Residual ice.** At and above 5 °C outdoor the coil is cleared (passive melting).
  * **Temperature.** The defrost reads the hourly outdoor temperature (`Weather.TemperatureOutside`, wired with
    #1373), the COP law still the daily mean; bead hisim-heat-pump-model-rework-fpqz.11 moves the COP law.
  *Amendment of 2026-12-15 (owner decision on the review of PR #1373): ice grows with the evaporator heat the machine
  actually draws.*
  * **The coupling.** Frost is the water the coil takes out of the air it cools, and the air it cools in a step is the
    air that gives the evaporator its heat. So the ice grows in proportion to the step's evaporator heat, the
    defrost-free operation's heat less its electricity at the step's operating point and running share, not to a
    rated evaporator flow: a machine that modulates down collects less frost. The fine step grows `k dw Q_evap dt`;
    the coarse step reads the EnergyPlus fraction at `dw L`, `L` the evaporator heat of the running time over the
    rated evaporator heat (0.73 of the rated thermal power), because the fraction's frosting time is inversely
    proportional to the frost rate. D1's threshold stays.
  * **Refit.** The A2 target is a full-load rating point, so the fit couples to the full-load evaporator heat at A2
    with the average derate, `0.99 · 8000 W − 8000 W / 3.711 = 5764 W` (load 0.987): time-fraction scale **1.0230**,
    growth coefficient **1.3491e-4 kg/J**, duty 0.0903; the seasonal estimate gives 2.96 %.
  * **Measured** (A2/84 %, 24 h): COP multiplier 0.9017 at 60 s and 0.9000 at 900 s for 4, 8 and 30 kW alike
    (−0.18 %); at ratio 0.5 0.9035 and 0.9000 (−0.39 %), at 0.25 0.9056 and 0.9000 (−0.61 %); as merged with #1373
    (rated coupling) 0.7887 and 0.8900 at ratio 0.5 (+12.9 %) and 0.6277 and 0.8900 at 0.25 (+41.8 %). Full year 2021
    of `household_heatpump_building_sizer` (measured 2026-12-18): heat-pump electricity 4183.5 kWh at 60 s and
    4198.9 kWh at 900 s (+0.37 %), SPF 3.957 and 3.951, defrost heat 408.3 and 418.7 kWh, 2.68 and 2.74 % of the net
    heat; the space-heating electricity is 3019.0 kWh against 2837.1 kWh of the defrost-free year (+6.4 %); the
    frost hours' defrost share is 6.19 % (60 s) and 6.35 % (900 s).
  *Owner decision of 2026-12-18 (decision 19): the targets are restated.* The seasonal share was below the old 4-7 %.
  * **Where 4-7 % came from.** (1) The prototype of 2026-10-21 (tag `measurements/heat-pump-model-rework`,
    `fork_scripts/variant.py`): its "defrost heat share" at no water draw is `Σ w f / Σ w`, the heat-weighted
    defrost *time* fraction, with `w = max(0, 15 °C − T)`, for a machine at full load whenever it runs, space heating
    only, on Bremerhaven, Potsdam, Mannheim and Garmisch (6.1 / 6.6 / 4.4 / 7.5 %); its "+5 to +8 % seasonal
    electricity" is the same calculation's electricity. (2) Field data: the Nordsyn report (TemaNord 2019:502) cites
    the Energy Saving Trust's UK heat-pump field trial, phase II, April 2011 to April 2012 (Dunbabin, Charlick, Green,
    DECC 2013,
    https://assets.publishing.service.gov.uk/government/uploads/system/uploads/attachment_data/file/225825/analysis_data_second_phase_est_heat_pump_field_trials.pdf):
    heat used for defrost as a share of all heat delivered, mostly below 5 %, up to about 7-8 %, by mostly
    fixed-speed machines.
  * **Decomposition** (twin, full year 2021, 900 s, defrost heat over the net heat of space heating and hot water):

    | variant | share |
    |---|---:|
    | as built (ice grows with the evaporator heat drawn, hourly temperature) | 2.74 % |
    | the daily-mean temperature instead | 2.61 % |
    | ice grows at the rated evaporator heat | 4.99 % |
    | both | 4.66 % |
    | as merged with #1373 (rated coupling, fit 0.89, reverse-cycle COP 4) | 4.34 % |
    | as built, over the space-heating heat only | 3.51 % |

    The frost window (below 5 °C and below the coil's dew point, hourly) holds 1,888 h, 21.5 % of the year, and 43 %
    of the heat. There the machine runs 94.5 % of the time at about half its rated evaporator load (mean 0.50). In
    those hours the defrost draws 6.35 % of the heat delivered, the A2 calibration value (6.28 % at 60 s, 6.38 % at
    900 s at full load). Dublin (the RenoVisor mockup): 8.2 % of the year, 15 % of the heat, share 1.42 %.
  * **Conclusion.** The gap to 4-7 % is usage (an inverter machine at half load against a full-load prototype and
    fixed-speed field machines) and definition (a time fraction of space heating against heat over all heat), not a
    model defect. The nightly season test asserts the restated targets: the space-heating electricity +5 to +8 % over
    the defrost-free year, the frost hours' share 5 to 7.5 %, and the seasonal share only within 1 to 10 %.
  * **Follow-up.** An air/water heat pump is sized to the heating load with a margin for defrosting
    (`AirSourceDefrost.defrost_sizing_margin`; bead hisim-heat-pump-model-rework-fpqz.12).

### 3.4 Step (d): capacity law and dropping hplib (child .5)

* The thermal power at full load becomes a sourced law relative to the rated capacity, e.g. linear in the source
  temperature and weakly falling with the outlet, from EN 14511 capacity tables of the Keymark set or AixLib's
  air-to-water records. Sizing stays: the machine is sized to the building's heating load at the design point
  (since hisim-heat-pump-model-rework-fpqz.12 with a margin for defrosting).
* The minimum output (modulation floor) becomes a share of the rated capacity.
* hplib, its parameter tables and the result cache are removed; `CalculationRequest` and the 0.1 K grid with
  them. Cooling gets a Carnot-efficiency EER fitted to the Keymark cooling data in the same step (decision 17).
* Verified: capacity at the bivalent point vs certificates median within ±10 % (today +49 %).

## 4. Literature

Key references (the full 2020-2026 review of 41 entries with DOIs is in the research report of child .1):

* Rogeau, Vieubled, Ruche, Girard (2024): A generic methodology for mapping the performance of various heat pumps
  configurations considering part-load behavior. Energy and Buildings 318, 114490. doi:10.1016/j.enbuild.2024.114490
* Römer, Vering, Göbel, Müller (2026): Towards optimal heat pump system design: with a little help from the
  manufacturers. npj Clean Energy. doi:10.1038/s44406-026-00028-6
* Wüllhorst, Jansen, Mehrfeld, Müller (2021): Modelica heat pump models for system applications. Proc. 14th
  Modelica Conference. doi:10.3384/ecp21181561 (AixLib `ModularReversible`; BESMod 2023)
* Zanetti et al. (2025): fast model for air-source heat pump frosting and defrosting behaviour. Building Simulation
  2025. doi:10.26868/25222708.2025.1497
* Klingebiel et al. (2025), defrost initiation of air-source heat pumps, experimental. Energy, article 135871
  (DOI to be confirmed).
* Roccatello et al. (2023): defrost regression on temperature and relative humidity. Journal of Building
  Engineering (ScienceDirect pii S2352710222017739).
* Nordsyn (2019): heat pumps in humid Nordic climates; defrost in standard tests. TemaNord 2019:502.
  doi:10.6027/TN2019-502
* Tang, Wang, Wang, Yang (2021): frosting types and degrees of air-source heat pumps. Front. Energy Res. 9:708478.
  doi:10.3389/fenrg.2021.708478
* Baster (2017): air-source heat pump modelling from standard test data, PhD thesis, Strathclyde.
  doi:10.48730/ndz6-0r38
* Ruhnau, Hirth, Praktiknjo (2019): when2heat, Scientific Data 6:189. doi:10.1038/s41597-019-0199-y (the
  quadratic-in-lift comparison)
* Staffell, Brett, Brandon, Hawkes (2012): a review of domestic heat pumps. Energy Environ. Sci. 5:9291.
  doi:10.1039/c2ee22653g (the other quadratic comparison)
* EnergyPlus Engineering Reference, DX heating coil defrost (DOE-2 time fraction, coil-temperature correlation).
* Fraunhofer ISE (2025): WP-QS im Bestand, field monitoring of heat pumps in existing buildings.
* Standards: EN 14825:2022 (SCOP bin method, Cdh), EN 14511 (rating points), EN 16147 (hot water),
  EN 15316-4-2 (Carnot-efficiency method).

## 5. Verification per step

| Step | Check | Pass |
|---|---|---|
| a | The implemented law, calibrated per unit, against the Keymark population (same ten points as hisim-x2mu) | mean abs. error air ≈ 7.7 %, brine ≈ 9.6 %; A-7/W52 median within ±15 % |
| a | Unit tests: the curve at the Keymark points, exact rating at stated SCOPs (air and brine, several pairs), the lift guard, a calibrated generic air unit at A-7/W52 vs a certificate (fails on main at about -33 %) | pass |
| a | Full year 2021, `household_heatpump_building_sizer` at 60 s and 900 s, solar variant at 900 s: space-heating and hot-water electricity, SPF, cycles, before/after | reported in the PR |
| a | The backup rod (decision 8, as amended on 2026-11-26), unit tests: the rod runs only on a shortfall, the required outlet above the compressor's maximal outlet, and not for requested heat above the compressor's capacity unless the space-heating controller releases it; it adds only the missing heat at COP 1, up to its rated power; its electricity is on its own output and port and in the total; a mild day runs no rod; the outlet-limit trigger fires at the interim limit and, once hisim-heat-pump-outlet-limit-2vq7 exists, at the configured limit | pass |
| a | The PV-surplus raise (decision 8 as amended, bead hisim-backup-rod-runs-on-ems-raise-9485): for space heating and hot water, a raised outlet above the compressor's limit with no unraised shortfall runs no rod and caps the outlet at the limit, a real shortfall is lifted only to the unraised outlet, and a 900 s part-loaded step under a capped raise runs no rod, ends the buffer at or below the limit and books the heat its flow carries; with no raise, a set point above the limit gets the compressor's capacity at the limit; a raised hot-water charge ends at the heat pump's published limit less the charge end, never below the unraised end; both unraised set points and the limit are mandatory inputs. December week at 900 s: raised hot-water steps that deliver little back to the base's level. Full year 2021 at 900 s: no rod energy caused by a raise | pass |
| a | Case B of hisim-rod-share-step-length-67f0 (heat pump on 70/55 radiators, January week) at 60, 300, 900 and 3600 s: rod share, reached supply, delivered heat, electricity; the energy balance with the rod's port | reported in §5.1; the charge target is decided (decision 18); balance closes |
| b | Keymark A12/W24 and A12/W30 points with the rating's Cdh, by machine type | brine A12/W30 error from +15 % towards 0; air not worse |
| b | Starts × start-up loss in a full year, energy balance closes | reported |
| c | Humidity per weather source (test per source) | present, plausible range |
| c | Defrost: A2/84 % multiplier; space-heating electricity over the defrost-free model on TRY; defrost share of the heat in the frost hours; 60 s vs 900 s annual electricity; the buffer's energy balance with the defrost draw | ×0.90 ± 0.02; +5 to +8 % (decision 19; was "4-7 % seasonal share"); 5 to 7.5 %, about 6 %; the 900 s mode within 1 % of the 60 s mode in yearly heat-pump electricity (decision 14); balance closes |
| d | Capacity at the bivalent point vs certificates; run time; no hplib import left | median within ±10 %; not slower |

### 5.1 Case B's rod share against the step length (measured 2026-12-12)

**Setup.** Case B of appendix A.2 of `roadmap/emitters_and_room_temperature_spec.md`: the recorded
`household_heatpump_building_sizer` twin on the unrenovated TABULA row `DE.N.SFH.02.Gen.ReEx.001.001` (16,270 W
heating load), with its radiators pinned to 70/55 °C (`emitter_design_supply_class: CONVENTIONAL`) as the retrofit
case, a heat pump on old radiators kept at their design point. The heat pump, buffer, hot water, PV, battery and
energy manager are as recorded; the occupancy is the shipped predefined profile. Periods: the first January week
(2021-01-01 to 2021-01-08) and the year 2021, each at 60, 300, 900 and 3600 s. Three space-heating charge targets
above the 600 s part-load threshold:

* (a) today's end target: the heating curve's supply + the energy manager's raise + half the 5 K upper offset (+2.5 K);
* (b) an end target at supply + raise (+0 K);
* (c) the midpoint rule: a part-load step ends so that the mean of the buffer's start and end temperatures is the
  target of (a), never above the 60 s switch-off point, supply + raise + 5 K. At 60 and 300 s it equals (a).

The floor-heated twin itself ran the year at 60 and 900 s with (a) and (c). The runs are PR #1374's, on main
8fa917fbb (2026-12-11); the January week was rerun on main cc93dc8e0 (2026-12-12) with the same figures. The original
symptom of the bead (37-41 % rod at 60 s against 59-60 % at 900 s, 2026-11-07) is gone since #1113.

**Results** (energies in kWh; rod % is the rod's electricity over the heat pump's heat; SH electricity is the
space-heating compressor plus the space-heating rod; supply weighted by the circuit's mass flow):

| period | rule | dt s | rod kWh | rod % | SH electricity | total HP electricity | delivered heat | supply mean / p99 °C | forced steps |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|
| January week | a | 60 | 210.45 | 14.80 | 688.20 | 714.47 | 1261.92 | 56.84 / 62.36 | 0 |
| January week | a | 300 | 210.00 | 14.77 | 688.01 | 714.57 | 1261.92 | 56.83 / 62.36 | 86 |
| January week | a | 900 | 209.25 | 14.72 | 687.67 | 714.41 | 1261.92 | 56.74 / 62.35 | 21 |
| January week | a | 3600 | 207.00 | 14.56 | 688.21 | 717.13 | 1261.75 | 56.43 / 63.85 | 11 |
| January week | b | 60 | 210.45 | 14.86 | 670.93 | 697.19 | 1261.92 | 54.80 / 61.81 | 0 |
| January week | b | 300 | 210.00 | 14.83 | 670.73 | 697.30 | 1261.92 | 54.79 / 61.81 | 91 |
| January week | b | 900 | 209.25 | 14.78 | 670.40 | 697.15 | 1261.92 | 54.75 / 61.82 | 21 |
| January week | b | 3600 | 140.54 | 9.94 | 634.61 | 663.54 | 1260.55 | 54.31 / 65.74 | 11 |
| January week | c | 900 | 259.08 | 18.20 | 722.64 | 749.38 | 1261.92 | 57.77 / 63.78 | 21 |
| January week | c | 3600 | 277.18 | 19.54 | 735.49 | 764.41 | 1261.17 | 56.95 / 67.51 | 11 |
| year | a | 60 | 423.61 | 1.16 | 11,777.63 | 12,823.59 | 30,723.19 | 47.78 / 61.94 | 288 |
| year | a | 300 | 423.28 | 1.16 | 11,783.62 | 12,838.15 | 30,729.41 | 47.82 / 61.89 | 4629 |
| year | a | 900 | 423.00 | 1.16 | 11,769.16 | 12,855.27 | 30,729.07 | 47.63 / 61.97 | 1079 |
| year | a | 3600 | 386.49 | 1.06 | 11,779.89 | 12,967.12 | 30,711.24 | 47.55 / 62.66 | 531 |
| year | b | 60 | 317.18 | 0.87 | 11,282.41 | 12,327.45 | 30,722.26 | 46.27 / 59.82 | 178 |
| year | b | 300 | 316.58 | 0.87 | 11,286.01 | 12,340.71 | 30,728.09 | 46.28 / 59.82 | 4733 |
| year | b | 900 | 315.45 | 0.87 | 11,197.33 | 12,283.60 | 30,721.04 | 45.31 / 59.82 | 1065 |
| year | b | 3600 | 245.35 | 0.68 | 11,185.36 | 12,374.43 | 30,692.59 | 45.30 / 60.81 | 520 |
| year | c | 900 | 644.47 | 1.76 | 12,112.31 | 13,200.12 | 30,726.06 | 48.23 / 63.19 | 1084 |
| year | c | 3600 | 637.02 | 1.74 | 12,295.19 | 13,488.63 | 30,712.65 | 48.09 / 64.04 | 716 |

Rule (c) at 60 and 300 s equals rule (a) and is not repeated. Hours below 20 °C are not recorded here: the PR's
column did not reproduce from its own rig.

**Criterion and outcome.** The owner's criterion (2026-12-10): rule (c) at 900 s within 1 % of rule (a) at 60 s for
the January week and within 2 % for the year, in rod share, heat-pump electricity and delivered heat, and the
floor-heated twin's space-heating electricity at 900 s not further from 60 s than with rule (a). Rule (c) fails:

* January week: rod electricity +23.11 %, rod share +22.93 %, SH electricity +5.00 %, total heat-pump electricity
  +4.89 %, delivered heat −0.00 %;
* year: rod electricity +52.14 %, rod share +51.97 %, SH electricity +2.84 %, total heat-pump electricity +2.94 %,
  delivered heat +0.01 %;
* floor-heated twin, SH electricity at 900 s against 60 s: rule (a) −0.22 % (3,029.20 kWh), rule (c) +3.35 %
  (3,137.64 kWh).

Rule (a) itself is within 1 % in both periods (January week: rod −0.57 %, SH electricity −0.08 %, total −0.01 %;
year: rod −0.14 %, SH electricity −0.07 %, total +0.25 %).

**Case B as main sizes it now.** Since #1369 (2026-12-12) radiators under a heat pump are designed at 55/45 °C, so
case B without the pin is a different house. Its January week, rerun on cc93dc8e0, needs no rod at any step length
under any rule (0 kWh), and rule (c) still misses the 1 % at 900 s: SH electricity +2.41 %, total heat-pump
electricity +2.38 % (rule (a): +0.04 % and +0.13 %). The rod-share gap the bead was about exists only in the
retrofit case on 70/55 °C radiators.

**Decision.** Today's charge target stays (decision 18). Reproduction material (the rig, the matrix script, a patch
that adds the strategy switch to the controller, which main never received, and the result tables): tag
`measurements/heat-pump-model-rework`, `2026-12-12-rod-share-step-length/README.md`.

## 6. What moves

* **Goldens.** Every golden of a setup with `MoreAdvancedHeatPumpHPLib` moves at steps a, b (start-up loss), c
  and d. The coordinator blesses them per step; the PR lists which. At step a they move with the uncalibrated
  default, the pooled Keymark unit (decision 13). The PV-surplus correction of decision 8 moves four full-year
  heat-pump goldens with an energy manager: `household_heatpump_building_sizer` and
  `household_heatpump_car_building_sizer`, each at 60 s and 900 s; its PR lists the leaves it re-blesses.
* **RenoVisor.** Every heat-pump calculation's electricity, SPF and costs move at steps a, c and d (b mostly for
  brine). Each such PR carries a heads-up note for the frontend (renovisorissues). The stated SCOP pair still
  rates exactly; the range of SCOP pairs the calibration can reach changes with the new shape, so a pair refused
  today may be accepted and the other way round (reported in step a). A calculation whose compressor falls short
  (an undersized unit, an outlet above the compressor's maximum, a day colder than the design point) shows the
  backup rod's electricity and its share of the heat in the result from step a on (decision 8); the heads-up note
  of step a says so.
* **Energy balance and KPIs.** The rod's electricity is its own output with its own energy port, so the balance
  check sees it apart from the compressor's; the total electricity the meter reads includes it. A KPI reports the
  rod's electricity in kWh per year and its share of the heat pump's heat in percent.
* **Report lines.** The SCOP calibration factors in the component report change (they now scale the Carnot law).
* **Legacy cost and CO2 KPIs** are placeholders and are not checked.

## 7. Out of scope

Cooling beyond keeping hplib's EER until step d; air/air heat pumps; hybrid heat pump control; the SPF-based
calibration (hisim-f79l, waits on the frontend); wiring a brine machine for RenoVisor's ground-source heat pump
(hisim-ztt7, separate).

## 8. Questions for review

Every question was answered by the owner on 2026-11-07 (decisions 9 to 17 of §2); no question is open. The
questions stay here with their answers, so a reader of an earlier draft finds what became of each.

* **Q1 — Minimum-lift guard.** Proposed: a lift floor of 12 K (the smallest certified lift, A12/W24), for both
  source types. Alternatives: a COP cap (e.g. 8 for air) or no guard above a 1 K floor. Brine has no certified
  point below a 24 K lift (B0/W24); is 12 K acceptable there?
  *Decided (decision 9):* 12 K for both; brine extrapolates between 12 K and 24 K on rare mild days, stated in §3.1.
* **Q2 — Water/water units** (hplib group 3) have no Keymark data. Proposed: brine's parameters. Alternative:
  refuse water/water with a stated SCOP until data exists.
  *Decided (decision 10):* brine's parameters (η 0.568, d 4.50 K), flagged as an assumption in the docs.
* **Q3 — Named hplib models.** The law replaces the COP of every hplib model, a named manufacturer model too; its
  datasheet SCOPs then calibrate the pooled law. Acceptable, or keep hplib's own plane for named models?
  *Decided (decision 11):* the law replaces every model's COP; the datasheet SCOPs calibrate it.
* **Q4 — Capacity where hplib's plane switched to its rod** (step a only, until step d): the compressor's capacity
  at the switch, `P_el,fit`, continuous but low (about 4.8 kW of 8 kW at A0/W69). Acceptable as an interim?
  *Superseded (decisions 8 and 12):* the backup rod covers the shortfall above the switch, up to its rated power,
  so the house no longer loses the difference; `P_el,fit` stays the compressor's interim capacity until step d.
* **Q5 — Uncalibrated default.** Without a stated SCOP every machine becomes the pooled Keymark unit (air W35 4.46 /
  W55 3.32) instead of hplib's Generic plane (4.74 / 3.40). Goldens move with it. Agreed?
  *Decided (decision 13):* the pooled Keymark unit; the heat-pump goldens are re-blessed.
* **Q6 — Defrost targets and the 60 s / 900 s band.** A2 ×0.90 and a 4-7 % defrost heat share are the targets (the share restated by decision 19);
  what annual difference between the two modes is acceptable (proposed: 1 % of the heat pump's electricity)?
  *Decided (decision 14):* the 900 s mode within 1 % of the 60 s mode in yearly heat-pump electricity, checked in
  step c's PR.
* **Q7 — Start-up loss.** Which source for `t_start_loss` (EN 14825 Cdh test cycles, field data, AixLib)? Order of
  magnitude 1-2 min of full electrical power per start.
  *Decided (decision 15):* derived from the EN 14825 Cdh test cycles, consistent with the rating method.
  *As built (2026-12-13):* 60 s of the step's full-load electricity per compressor start, provisional until a
  sourced warm-up time replaces the assumed 10 min / 10 min test cycle (§3.2, bead
  hisim-compressor-warm-up-source-8c3e).
  *Replaced (2026-12-26, bead hisim-start-up-power-profile-1b4b, superseding hisim-compressor-warm-up-source-8c3e):*
  the provisional 60 s `t_start_loss` and `StartUpLossLedger` carry-over queue are removed and replaced by
  `StartUpProfile` (§3.2): during the first 60 s the compressor draws
  `min(P_full, max(f_hold · P_full, P_cmd))` (`f_hold = 0.50` inverter, `1.0` on/off) while heat rises with
  `tau_th = 120 s` over the 600 s window; fine and coarse steps integrate the same analytical profile with zero
  carry-over across stops.
* **Q8 — Brine.** The pooled brine fit gains little (10.0 → 9.6 %) and its hot-water COP is +13 % against EN 16147
  (29 units). Keep the pooled brine fit, or wait for step b's Cdh before judging?
  *Decided (decision 16):* keep the pooled brine fit now; re-judge after step b's cycling term.
* **Q9 — Cooling in step d.** hplib's EER plane goes with hplib. A Carnot-efficiency EER fitted to Keymark cooling
  data, or keep cooling out of the model until needed?
  *Decided (decision 17):* a Carnot-efficiency EER fitted to the Keymark cooling data, in step d.

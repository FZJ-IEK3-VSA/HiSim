# Case B's rod share against the step length: result tables

All energies in kWh, temperatures in °C. `rod %` is the rod's electricity divided by the heat pump's heat (space heating
plus hot water); `SH rod %` is the space-heating rod's electricity divided by the space-heating heat. Supply mean and
p99 are weighted by the distribution circuit's mass flow. `SH electricity` is the space-heating compressor plus the
space-heating rod; `total HP` is the heat pump's own total electrical input. `h<20 °C` counts the hours with the
indoor air below 20 °C. Rules: a = today's end target, supply + raise + 2.5 K; b = end target supply + raise + 0 K;
c = the midpoint rule (mean of start and end at the target of a, capped at supply + raise + 5 K, above 600 s only).

## 1. January week (2021-01-01 to 2021-01-08), case B on 70/55 °C radiators

Rerun on 2026-12-12 on origin/main cc93dc8e0 with `charge_target_strategy.patch` and the rig of this folder; every
energy, share, supply and forced-step figure equals the figures of PR #1374 (run on 8fa917fbb, before #1369, where
radiators were always 70/55 °C). The `h<20 °C` column is the rerun's; the PR's column (66.37, 67.00, 78.75, 93.00 h for
rule a) came from another version of the rig and does not reproduce.

| case | window | rule | dt s | rod kWh | rod % of HP heat | SH rod % of SH heat | supply mean °C | supply p99 °C | delivered kWh | SH compressor kWh | compressor kWh | total HP kWh | SH electricity kWh | h<20 °C | forced steps |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| case_b | january_week | a: end +2.5 K | 60 | 210.45 | 14.80 | 15.54 | 56.84 | 62.36 | 1261.92 | 477.75 | 504.02 | 714.47 | 688.20 | 64.95 | 0 |
| case_b | january_week | a: end +2.5 K | 300 | 210.00 | 14.77 | 15.51 | 56.83 | 62.36 | 1261.92 | 478.01 | 504.57 | 714.57 | 688.01 | 65.33 | 86 |
| case_b | january_week | a: end +2.5 K | 900 | 209.25 | 14.72 | 15.46 | 56.74 | 62.35 | 1261.92 | 478.42 | 505.16 | 714.41 | 687.67 | 79.50 | 21 |
| case_b | january_week | a: end +2.5 K | 3600 | 207.00 | 14.56 | 15.28 | 56.43 | 63.85 | 1261.75 | 481.21 | 510.13 | 717.13 | 688.21 | 90.00 | 11 |
| case_b | january_week | b: end +0 K | 60 | 210.45 | 14.86 | 15.61 | 54.80 | 61.81 | 1261.92 | 460.48 | 486.74 | 697.19 | 670.93 | 64.98 | 0 |
| case_b | january_week | b: end +0 K | 300 | 210.00 | 14.83 | 15.58 | 54.79 | 61.81 | 1261.92 | 460.73 | 487.30 | 697.30 | 670.73 | 66.25 | 91 |
| case_b | january_week | b: end +0 K | 900 | 209.25 | 14.78 | 15.52 | 54.75 | 61.82 | 1261.92 | 461.15 | 487.90 | 697.15 | 670.40 | 79.50 | 21 |
| case_b | january_week | b: end +0 K | 3600 | 140.54 | 9.94 | 10.43 | 54.31 | 65.74 | 1260.55 | 494.07 | 523.00 | 663.54 | 634.61 | 89.00 | 11 |
| case_b | january_week | c: midpoint | 60 | 210.45 | 14.80 | 15.54 | 56.84 | 62.36 | 1261.92 | 477.75 | 504.02 | 714.47 | 688.20 | 64.95 | 0 |
| case_b | january_week | c: midpoint | 300 | 210.00 | 14.77 | 15.51 | 56.83 | 62.36 | 1261.92 | 478.01 | 504.57 | 714.57 | 688.01 | 65.33 | 86 |
| case_b | january_week | c: midpoint | 900 | 259.08 | 18.20 | 19.10 | 57.77 | 63.78 | 1261.92 | 463.56 | 490.30 | 749.38 | 722.64 | 79.50 | 21 |
| case_b | january_week | c: midpoint | 3600 | 277.18 | 19.54 | 20.51 | 56.95 | 67.51 | 1261.17 | 458.30 | 487.23 | 764.41 | 735.49 | 89.00 | 11 |

Deviation of each run from its own rule's 60 s run, in percent:

| case | window | rule | dt s | Δrod kWh % | Δrod share % | ΔSH rod share % | ΔSH electricity % | Δtotal HP electricity % | Δdelivered heat % |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| case_b | january_week | a: end +2.5 K | 60 | +0.00 | +0.00 | +0.00 | +0.00 | +0.00 | +0.00 |
| case_b | january_week | a: end +2.5 K | 300 | -0.21 | -0.23 | -0.21 | -0.03 | +0.02 | +0.00 |
| case_b | january_week | a: end +2.5 K | 900 | -0.57 | -0.53 | -0.56 | -0.08 | -0.01 | -0.00 |
| case_b | january_week | a: end +2.5 K | 3600 | -1.64 | -1.65 | -1.66 | +0.00 | +0.37 | -0.01 |
| case_b | january_week | b: end +0 K | 60 | +0.00 | +0.00 | +0.00 | +0.00 | +0.00 | +0.00 |
| case_b | january_week | b: end +0 K | 300 | -0.21 | -0.23 | -0.21 | -0.03 | +0.02 | +0.00 |
| case_b | january_week | b: end +0 K | 900 | -0.57 | -0.53 | -0.57 | -0.08 | -0.01 | -0.00 |
| case_b | january_week | b: end +0 K | 3600 | -33.22 | -33.15 | -33.15 | -5.41 | -4.83 | -0.11 |
| case_b | january_week | c: midpoint | 60 | +0.00 | +0.00 | +0.00 | +0.00 | +0.00 | +0.00 |
| case_b | january_week | c: midpoint | 300 | -0.21 | -0.23 | -0.21 | -0.03 | +0.02 | +0.00 |
| case_b | january_week | c: midpoint | 900 | +23.11 | +22.93 | +22.88 | +5.00 | +4.89 | -0.00 |
| case_b | january_week | c: midpoint | 3600 | +31.71 | +31.99 | +31.98 | +6.87 | +6.99 | -0.06 |

## 2. January week, case B with the radiators sized by main (55/45 °C)

The same house and heat pump with `emitter_design_supply_class` left to sizing: since #1369, radiators under a heat
pump are designed at 55/45 °C. Rerun on 2026-12-12 on origin/main cc93dc8e0. The rod never runs ("n/a": a zero
reference has no relative deviation); the midpoint rule still misses the 1 % tolerance at 900 s (+2.41 % space-heating
electricity, +2.38 % total heat-pump electricity).

| case | window | rule | dt s | rod kWh | rod % of HP heat | SH rod % of SH heat | supply mean °C | supply p99 °C | delivered kWh | SH compressor kWh | compressor kWh | total HP kWh | SH electricity kWh | h<20 °C | forced steps |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| case_b_auto_emitters | january_week | a: end +2.5 K | 60 | 0.00 | 0.00 | 0.00 | 46.26 | 51.62 | 1261.92 | 487.50 | 513.76 | 513.76 | 487.50 | 65.12 | 0 |
| case_b_auto_emitters | january_week | a: end +2.5 K | 300 | 0.00 | 0.00 | 0.00 | 46.25 | 51.62 | 1261.92 | 487.53 | 514.09 | 514.09 | 487.53 | 63.42 | 80 |
| case_b_auto_emitters | january_week | a: end +2.5 K | 900 | 0.00 | 0.00 | 0.00 | 46.27 | 51.62 | 1261.92 | 487.69 | 514.43 | 514.43 | 487.69 | 79.50 | 21 |
| case_b_auto_emitters | january_week | a: end +2.5 K | 3600 | 0.00 | 0.00 | 0.00 | 46.14 | 54.53 | 1261.14 | 489.53 | 518.46 | 518.46 | 489.53 | 94.00 | 15 |
| case_b_auto_emitters | january_week | b: end +0 K | 60 | 0.00 | 0.00 | 0.00 | 43.79 | 49.12 | 1261.92 | 466.04 | 492.31 | 492.31 | 466.04 | 64.80 | 0 |
| case_b_auto_emitters | january_week | b: end +0 K | 300 | 0.00 | 0.00 | 0.00 | 43.78 | 49.12 | 1261.92 | 466.08 | 492.64 | 492.64 | 466.08 | 64.50 | 76 |
| case_b_auto_emitters | january_week | b: end +0 K | 900 | 0.00 | 0.00 | 0.00 | 43.80 | 49.12 | 1261.92 | 466.22 | 492.97 | 492.97 | 466.22 | 79.50 | 21 |
| case_b_auto_emitters | january_week | b: end +0 K | 3600 | 0.00 | 0.00 | 0.00 | 43.59 | 52.03 | 1255.95 | 466.85 | 495.78 | 495.78 | 466.85 | 97.00 | 13 |
| case_b_auto_emitters | january_week | c: midpoint | 60 | 0.00 | 0.00 | 0.00 | 46.26 | 51.62 | 1261.92 | 487.50 | 513.76 | 513.76 | 487.50 | 65.12 | 0 |
| case_b_auto_emitters | january_week | c: midpoint | 300 | 0.00 | 0.00 | 0.00 | 46.25 | 51.62 | 1261.92 | 487.53 | 514.09 | 514.09 | 487.53 | 63.42 | 80 |
| case_b_auto_emitters | january_week | c: midpoint | 900 | 0.00 | 0.00 | 0.00 | 47.45 | 53.08 | 1261.92 | 499.26 | 526.00 | 526.00 | 499.26 | 79.50 | 21 |
| case_b_auto_emitters | january_week | c: midpoint | 3600 | 0.00 | 0.00 | 0.00 | 46.57 | 56.21 | 1258.08 | 505.67 | 534.60 | 534.60 | 505.67 | 88.00 | 14 |

| case | window | rule | dt s | Δrod kWh % | Δrod share % | ΔSH rod share % | ΔSH electricity % | Δtotal HP electricity % | Δdelivered heat % |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| case_b_auto_emitters | january_week | a: end +2.5 K | 60 | n/a | n/a | n/a | +0.00 | +0.00 | +0.00 |
| case_b_auto_emitters | january_week | a: end +2.5 K | 300 | n/a | n/a | n/a | +0.01 | +0.06 | +0.00 |
| case_b_auto_emitters | january_week | a: end +2.5 K | 900 | n/a | n/a | n/a | +0.04 | +0.13 | -0.00 |
| case_b_auto_emitters | january_week | a: end +2.5 K | 3600 | n/a | n/a | n/a | +0.42 | +0.91 | -0.06 |
| case_b_auto_emitters | january_week | b: end +0 K | 60 | n/a | n/a | n/a | +0.00 | +0.00 | +0.00 |
| case_b_auto_emitters | january_week | b: end +0 K | 300 | n/a | n/a | n/a | +0.01 | +0.07 | +0.00 |
| case_b_auto_emitters | january_week | b: end +0 K | 900 | n/a | n/a | n/a | +0.04 | +0.13 | -0.00 |
| case_b_auto_emitters | january_week | b: end +0 K | 3600 | n/a | n/a | n/a | +0.17 | +0.71 | -0.47 |
| case_b_auto_emitters | january_week | c: midpoint | 60 | n/a | n/a | n/a | +0.00 | +0.00 | +0.00 |
| case_b_auto_emitters | january_week | c: midpoint | 300 | n/a | n/a | n/a | +0.01 | +0.06 | +0.00 |
| case_b_auto_emitters | january_week | c: midpoint | 900 | n/a | n/a | n/a | +2.41 | +2.38 | -0.00 |
| case_b_auto_emitters | january_week | c: midpoint | 3600 | n/a | n/a | n/a | +3.73 | +4.05 | -0.30 |

## 3. Year 2021, case B on 70/55 °C radiators, and the floor-heated twin

From PR #1374, run on 8fa917fbb (before #1369, so case B's radiators are 70/55 °C as in section 1); not rerun. The
rig of this folder carries the pin a rerun on a later main needs. The PR's `h<20 °C` column is left out: its week
values do not reproduce from the rig (section 1), so its year values are not taken either.

| case | window | rule | dt s | rod kWh | rod % of HP heat | SH rod % of SH heat | supply mean °C | supply p99 °C | delivered kWh | SH compressor kWh | compressor kWh | total HP kWh | SH electricity kWh | forced steps |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| case_b | year | a: end +2.5 K | 60 | 423.61 | 1.16 | 1.26 | 47.78 | 61.94 | 30723.19 | 11355.53 | 12399.98 | 12823.59 | 11777.63 | 288 |
| case_b | year | a: end +2.5 K | 300 | 423.28 | 1.16 | 1.26 | 47.82 | 61.89 | 30729.41 | 11362.12 | 12414.87 | 12838.15 | 11783.62 | 4629 |
| case_b | year | a: end +2.5 K | 900 | 423.00 | 1.16 | 1.26 | 47.63 | 61.97 | 30729.07 | 11348.41 | 12432.27 | 12855.27 | 11769.16 | 1079 |
| case_b | year | a: end +2.5 K | 3600 | 386.49 | 1.06 | 1.16 | 47.55 | 62.66 | 30711.24 | 11393.40 | 12580.63 | 12967.12 | 11779.89 | 531 |
| case_b | year | b: end +0 K | 60 | 317.18 | 0.87 | 0.95 | 46.27 | 59.82 | 30722.26 | 10965.23 | 12010.27 | 12327.45 | 11282.41 | 178 |
| case_b | year | b: end +0 K | 300 | 316.58 | 0.87 | 0.95 | 46.28 | 59.82 | 30728.09 | 10969.43 | 12024.13 | 12340.71 | 11286.01 | 4733 |
| case_b | year | b: end +0 K | 900 | 315.45 | 0.87 | 0.95 | 45.31 | 59.82 | 30721.04 | 10881.87 | 11968.14 | 12283.60 | 11197.33 | 1065 |
| case_b | year | b: end +0 K | 3600 | 245.35 | 0.68 | 0.74 | 45.30 | 60.81 | 30692.59 | 10940.01 | 12129.08 | 12374.43 | 11185.36 | 520 |
| case_b | year | c: midpoint | 60 | 423.61 | 1.16 | 1.26 | 47.78 | 61.94 | 30723.19 | 11355.53 | 12399.98 | 12823.59 | 11777.63 | 288 |
| case_b | year | c: midpoint | 300 | 423.28 | 1.16 | 1.26 | 47.82 | 61.89 | 30729.41 | 11362.12 | 12414.87 | 12838.15 | 11783.62 | 4629 |
| case_b | year | c: midpoint | 900 | 644.47 | 1.76 | 1.91 | 48.23 | 63.19 | 30726.06 | 11471.63 | 12555.64 | 13200.12 | 12112.31 | 1084 |
| case_b | year | c: midpoint | 3600 | 637.02 | 1.74 | 1.89 | 48.09 | 64.04 | 30712.65 | 11663.79 | 12851.60 | 13488.63 | 12295.19 | 716 |
| floor_twin | year | a: end +2.5 K | 60 | 8.87 | 0.06 | 0.00 | 31.58 | 41.45 | 11923.66 | 3036.01 | 4141.26 | 4150.13 | 3036.01 | 40 |
| floor_twin | year | a: end +2.5 K | 900 | 9.28 | 0.06 | 0.00 | 31.46 | 41.10 | 11923.09 | 3029.20 | 4140.07 | 4149.36 | 3029.20 | 1630 |
| floor_twin | year | c: midpoint | 60 | 8.87 | 0.06 | 0.00 | 31.58 | 41.45 | 11923.66 | 3036.01 | 4141.26 | 4150.13 | 3036.01 | 40 |
| floor_twin | year | c: midpoint | 900 | 7.92 | 0.05 | 0.00 | 32.11 | 41.76 | 11925.06 | 3137.64 | 4246.41 | 4254.33 | 3137.64 | 1637 |

## 4. The owner's criterion: 60 s shipped target against 900 s midpoint target

From PR #1374; the January-week half is confirmed by the rerun of section 1. Tolerance: 1 % for the week, 2 % for the
year (owner, 2026-12-10). Floor-heated twin, space-heating electricity at 900 s against 60 s: rule a −0.22 %, rule c
+3.35 % (+3.58 % against rule a at 900 s), so the midpoint rule also breaks the twin's 1 % calibration (fxix.27).

| period | figure | before | after | relative change | tolerance |
|---|---|---:|---:|---:|---:|
| January week | rod electricity, kWh | 210.4500 | 259.0812 | +23.11 % | 1 % |
| January week | rod share of HP heat, % | 14.8022 | 18.1964 | +22.93 % | 1 % |
| January week | SH rod share of SH heat, % | 15.5429 | 19.0991 | +22.88 % | 1 % |
| January week | SH electricity, kWh | 688.2020 | 722.6410 | +5.00 % | 1 % |
| January week | total HP electricity, kWh | 714.4653 | 749.3834 | +4.89 % | 1 % |
| January week | delivered heat, kWh | 1261.9230 | 1261.9211 | −0.00 % | 1 % |
| Year | rod electricity, kWh | 423.6129 | 644.4726 | +52.14 % | 2 % |
| Year | rod share of HP heat, % | 1.1583 | 1.7603 | +51.97 % | 2 % |
| Year | SH rod share of SH heat, % | 1.2621 | 1.9135 | +51.61 % | 2 % |
| Year | SH electricity, kWh | 11777.6309 | 12112.3106 | +2.84 % | 2 % |
| Year | total HP electricity, kWh | 12823.5900 | 13200.1173 | +2.94 % | 2 % |
| Year | delivered heat, kWh | 30723.1949 | 30726.0588 | +0.01 % | 2 % |

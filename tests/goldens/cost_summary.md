# Lifecycle cost summary

Simulation year 2026, country DE, horizon 20 a, interest 3.0%, price basis 2026. Monetary values as `best_estimate [min | max]` (roadmap/cost_spec.md §3.9).

## Plausibility checks

| Status | Check | Value | Expected |
|---|---|---|---|
| OK | subjects sum to total (brownfield_gross) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (brownfield_net) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (financed_net) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (landlord) | delta 0.00 EUR | 0 |
| OK | subjects sum to total (tenant) | delta 0.00 EUR | 0 |
| OK | residual value <= purchases (brownfield_gross) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | residual value <= purchases (brownfield_net) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | subsidies <= eligible basis (brownfield_net) | 14,736 vs 38,960 EUR | support below its cost basis |
| OK | residual value <= purchases (financed_net) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | subsidies <= eligible basis (financed_net) | 14,736 vs 38,960 EUR | support below its cost basis |
| OK | residual value <= purchases (landlord) | 17,268 vs 52,383 EUR | residual below discounted purchases |
| OK | subsidies <= eligible basis (landlord) | 14,736 vs 38,960 EUR | support below its cost basis |
| OK | effective ELECTRICITY price (year 1) | 0.351 EUR/kWh | 0.1 - 0.6 EUR/kWh |
| OK | equivalent annual cost per m2 (brownfield_gross) | 14.087 EUR/m2a | 5 - 80 EUR/m2a |
| OK | system cost per unit of heat | 0.141 EUR/kWh | 0.05 - 0.5 EUR/kWh |
| OK | maintenance / investment NPV ratio (brownfield_gross) | 0.081  | 0.02 - 0.8  |
| WARN(!) | uncertainty band width (max-min)/gross costs (brownfield_gross) | 1.288 x | 0 - 1.1 x |

- **uncertainty band width (max-min)/gross costs (brownfield_gross)**: over 20 years, against 88,954 EUR of costs before credits; very wide bands usually mean a band typo in the data

## Perspectives

| Perspective | NPV | Equivalent annual cost | Monthly (year 1) | System cost/kWh heat |
|---|---|---|---|---|
| brownfield_gross | 31,436 [-21,298 | 93,235] EUR | 2,113 [-1,432 | 6,267] EUR/a | -1,182 [-1,785 | -636] EUR/mo | 0.14 [-0.10 | 0.42] EUR/kWh |
| brownfield_net | 16,700 [-42,221 | 82,377] EUR | 1,123 [-2,838 | 5,537] EUR/a | -1,316 [-2,013 | -714] EUR/mo | 0.07 [-0.19 | 0.37] EUR/kWh |
| financed_net | 17,216 [-65,367 | 107k] EUR | 1,157 [-4,394 | 7,171] EUR/a | -1,168 [-1,947 | -447] EUR/mo | 0.08 [-0.29 | 0.48] EUR/kWh |
| landlord | -31,725 [-122k | 36,146] EUR | -2,132 [-8,227 | 2,430] EUR/a | -1,556 [-2,437 | -932] EUR/mo | -0.14 [-0.55 | 0.16] EUR/kWh |
| tenant | 48,426 [28,624 | 97,779] EUR | 3,255 [1,924 | 6,572] EUR/a | 240 [135 | 506] EUR/mo | 0.22 [0.13 | 0.44] EUR/kWh |

## Cost structure (brownfield_gross)

| Display group | NPV |
|---|---|
| Investment & financing | 38,960 [26,240 | 60,000] EUR |
| Feed-in revenue | -2,790 [-3,161 | -2,232] EUR |
| Residual value & anyway credit | -54,728 [-84,425 | -35,518] EUR |
| Replacements | 13,423 [10,738 | 17,450] EUR |
| Energy | 32,333 [27,937 | 38,928] EUR |
| Maintenance & operation | 4,237 [1,373 | 14,607] EUR |

## Per subject (brownfield_gross)

| Subject | NPV | Year-0 investment | Subsidies |
|---|---|---|---|
| HeatPump | 5,193 [-12,138 | 25,326] EUR | 16,000 [12,800 | 20,800] EUR | -0.00 EUR |
| Envelope.Windows | -3,301 [-33,936 | 31,214] EUR | 22,960 [13,440 | 39,200] EUR | -0.00 EUR |
| ELECTRICITY | 32,333 [27,937 | 38,928] EUR | 0.00 EUR | -0.00 EUR |
| ELECTRICITY_FEED_IN | -2,790 [-3,161 | -2,232] EUR | 0.00 EUR | -0.00 EUR |

## Subsidy decisions

- **HeatPump** (all perspectives with subsidy decisions): applied BEG EM heat pump — base grant (30 %) (DE_BEG_EM_HP_BASE_2024) (4,800 [3,840 | 6,240] EUR (30.0% x 16,000 EUR eligible basis = 4,800 EUR; cap not binding (30,000 EUR eligible cost))), BEG EM heat pump — income bonus (30 %) (DE_BEG_EM_HP_INCOME_2024) (4,800 [3,840 | 6,240] EUR (30.0% x 16,000 EUR eligible basis = 4,800 EUR; cap not binding (30,000 EUR eligible cost))), BEG EM heat pump — efficiency bonus (5 %) (DE_BEG_EM_HP_EFFICIENCY_2024) (800 [640 | 1,040] EUR (5.0% x 16,000 EUR eligible basis = 800 EUR; cap not binding (30,000 EUR eligible cost)))
  - undetermined BEG EM heat pump — speed bonus (20 %) (DE_BEG_EM_HP_SPEED_2024) (missing: building.existing_heating.energy_carrier, building.existing_heating.is_functional)
  - answering the open questions could unlock up to 800 EUR
- **Envelope.Windows** (all perspectives with subsidy decisions): applied §35c income-tax credit (20 % over 3 years) (DE_TAX_35C_2024) (4,592 [2,688 | 7,840] EUR, tax credit paid over 3 years (20.0% x 22,960 EUR eligible basis = 4,592 EUR; cap not binding (200,000 EUR eligible cost)))
  - undetermined BEG EM envelope grant (15 %) (DE_BEG_EM_ENVELOPE_2024) (missing: measure.technical_attributes.u_value)
  - undetermined BEG EM envelope — iSFP bonus (5 %) (DE_BEG_EM_ENVELOPE_ISFP_2024) (missing: building.has_renovation_roadmap)
  - answering the open questions could unlock up to 256 EUR

## Variant comparison (brownfield_net)

- NPV delta (variant - reference): -46,503 [-51,676 | -42,213] EUR
- Equivalent annual cost delta: -3,126 [-3,473 | -2,837] EUR/a
- Discounted payback [a]: earliest 0, expected 2, latest 4 across the three worlds (None = never within horizon)

| Subject | NPV delta |
|---|---|
| ELECTRICITY | -55,591 [-66,014 | -48,642] EUR |
| Envelope.Windows | 0.00 EUR |
| ELECTRICITY_FEED_IN | 0.00 EUR |
| HeatPump | 9,088 [-3,034 | 23,801] EUR |

_Generated <DATE> by hisim.economics; trace any value with `python -m hisim.economics explain`._

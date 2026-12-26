"""Lifecycle cost engine: the successor of the per-component capex/opex calculation.

It computes lifecycle costs over a configurable horizon (default 20 years, annuity method per VDI 2067-1) from facts
declared by components (:mod:`hisim.contracts.cost_facts`), energy flows measured by the meters and versioned data
files (prices, lifetimes, subsidy schemes). This module re-exports the economics-internal input records
(`BillingDeterminants`, `ExistingAsset`, `ExistingAssetRegister`) and `EconomicParameters`. Cross-seam contract types
(`ComponentCostFacts`, `CostRelevance`, `EnergyFlowFacts`, `EnergyCarrier`, `Slot`, `UncertainValue`) live in
:mod:`hisim.contracts`. ``hisim/economics/README.md`` has the package tour.
"""

from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister
from hisim.economics.parameters import EconomicParameters

__all__ = [
    "BillingDeterminants",
    "EconomicParameters",
    "ExistingAsset",
    "ExistingAssetRegister",
]

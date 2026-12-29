"""Types and pure helpers that two or more components share.

This package sits in the module graph's ``shared_code`` group: it may import the leaves and the configuration layer,
but no component or subcomponent module.
"""

__all__ = [
    "HouseholdWarmWaterDemandConfig",
]


class HouseholdWarmWaterDemandConfig:
    """Household warm water demand config."""

    freshwater_temperature = 10  # [°C]
    ww_temperature_demand = 45  # [°C]
    # german --> Grädigkeit
    # difference between T1_in and T2_out
    temperature_difference_hot = 5  # [°C]
    temperature_difference_cold = 6  # [°C]

    heat_exchanger_losses = 0

    kwh_per_year = 2000
    demand_factor = kwh_per_year / 1000

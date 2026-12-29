"""The thermal mass of a building that is described without TABULA, from the heat capacities of its surfaces (ISO 13790).

:func:`derive_iso_13790_thermal_mass` gives the three values a :class:`~hisim.components.building.description.BuildingDescription`
needs: the thermal capacity C_m, the effective mass area A_m and the total internal surface area A_tot.
"""

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import ClassVar, Mapping, Sequence

from hisim.components.building.description import Range, Ranges, check_and_store_as_float


@dataclass(frozen=True)
class ZoneSurfaceHeatCapacity:
    """One surface that faces the conditioned zone: its area and its heat capacity per area.

    For example, a concrete floor of 48 m² has 112000 J/(m²K). A window or a door stores no heat worth counting and has 0.
    """

    #: The area A_j facing the zone, in m².
    area_in_m2: float
    #: The internal heat capacity per area κ_j of ISO 13790 12.3.1.1, in J/(m²K): only the layers near the zone count.
    internal_heat_capacity_in_joule_per_m2_per_kelvin: float

    #: The interval of every field.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "area_in_m2": Ranges.NOT_NEGATIVE,
            "internal_heat_capacity_in_joule_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a field that is not a finite number in its range, naming the field and the value."""
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)


@dataclass(frozen=True)
class Iso13790ThermalMass:
    """The thermal mass of a building, its fields named as in ``BuildingDescription``, which checks their ranges."""

    #: The thermal capacity C_m, in J/K.
    thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: float
    #: The effective mass area A_m, in m².
    effective_mass_area_in_m2: float
    #: The total internal surface area A_tot, in m².
    total_internal_surface_area_in_m2: float


def derive_iso_13790_thermal_mass(surfaces: Sequence[ZoneSurfaceHeatCapacity]) -> Iso13790ThermalMass:
    """Return the thermal capacity, the effective mass area and the total area of the surfaces that face the zone.

    C_m = Σ κ_j · A_j (ISO 13790 12.3.1.1), A_m = C_m² / Σ A_j · κ_j² (12.2.2) and A_tot = Σ A_j (7.2.2.2). For example,
    100 m² with 50000 J/(m²K), 100 m² with 100000 J/(m²K) and 50 m² of windows give C_m = 15 MJ/K, A_m = 180 m² and
    A_tot = 250 m².

    Walls that differ in κ_j must be listed one by one, because their average would give too large an A_m.

    Args:
        surfaces: Every surface that faces the zone, with the windows, the doors and both sides of an inner wall.

    Returns:
        The three values.

    Raises:
        ValueError: If no surface has both an area and a heat capacity, so that A_m is undefined.
    """
    total_area_in_m2 = math.fsum(surface.area_in_m2 for surface in surfaces)
    thermal_capacity_in_joule_per_kelvin = math.fsum(
        surface.area_in_m2 * surface.internal_heat_capacity_in_joule_per_m2_per_kelvin for surface in surfaces
    )
    if thermal_capacity_in_joule_per_kelvin == 0:
        raise ValueError(f"At least one surface must have both an area and a heat capacity, not {surfaces!r}.")
    sum_of_area_times_squared_heat_capacity = math.fsum(
        surface.area_in_m2 * surface.internal_heat_capacity_in_joule_per_m2_per_kelvin**2 for surface in surfaces
    )
    return Iso13790ThermalMass(
        thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=thermal_capacity_in_joule_per_kelvin,
        # A_m equals A_tot when all heat capacities are equal; rounding may then put it just above, which a description refuses.
        effective_mass_area_in_m2=min(thermal_capacity_in_joule_per_kelvin**2 / sum_of_area_times_squared_heat_capacity, total_area_in_m2),
        total_internal_surface_area_in_m2=total_area_in_m2,
    )

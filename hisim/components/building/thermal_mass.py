"""ISO 13790 derivation of thermal mass parameters (C_m, A_m, A_tot) from per-element heat capacities.

Computes the three thermal-mass and surface quantities a :class:`BuildingDescription` carries directly from the
internal heat capacity per unit area kappa_j [J/(m²K)] and area A_j [m²] of every surface facing the conditioned zone:

- internal heat capacity ``C_m = sum(kappa_j * A_j)`` in J/K (EN ISO 13790:2008, 12.3.1.1 Eq. 68),
- effective mass area ``A_m = C_m^2 / sum(A_j * kappa_j^2)`` in m² (EN ISO 13790:2008, 12.2.2 Eq. 66),
- total internal surface area ``A_tot = sum(A_j)`` in m² (EN ISO 13790:2008, 7.2.2.2).

Glazed and massless elements (windows, doors) enter with ``kappa_j = 0`` so that their area contributes to ``A_tot``
without altering ``C_m`` or ``A_m``. Deriving ``kappa_j`` from multi-layer material stacks (ISO 13786 effective
thickness) is outside this module: callers pass each element's ``kappa_j`` explicitly.

:class:`ExplicitBuildingElements` connects opaque envelope elements carrying ``(area, u_value, kappa,
adjustment_factor)``, windows, door, optional internal surfaces, geometry and ventilation rates to a
:class:`BuildingDescription` while preserving each individual element's ``kappa_j`` in ``sum(A_j * kappa_j^2)``.
"""

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import ClassVar, Iterable, Mapping, Tuple, Union

from hisim.components.building.description import (
    BuildingDescription,
    ElementDescription,
    OpaqueElementDescription,
    Range,
    Ranges,
    SkyFacingSurfaceDescription,
    WindowDescription,
    check_and_store_as_float,
)


@dataclass(frozen=True)
class ZoneSurfaceHeatCapacity:
    """One internal surface facing the conditioned zone, with its area and areal heat capacity kappa.

    For example, a lightweight wall of 63.6 m² with an internal heat capacity of 9576 J/(m²K) has
    ``area_in_m2=63.6`` and ``internal_heat_capacity_in_joule_per_m2_per_kelvin=9576.0``. A window or door with
    negligible thermal capacity states ``internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0`` so that its area
    contributes to ``A_tot`` without adding to ``C_m`` or ``A_m``.
    """

    #: The surface area facing the conditioned zone A_j, in m² (>= 0).
    area_in_m2: float
    #: The internal heat capacity per unit area kappa_j (ISO 13790 12.3.1.1), in J/(m²K) (>= 0).
    internal_heat_capacity_in_joule_per_m2_per_kelvin: float

    #: The allowed interval of every numeric field.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "area_in_m2": Ranges.NOT_NEGATIVE,
            "internal_heat_capacity_in_joule_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a field that is not a finite non-negative number, naming the field and the value."""
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)


@dataclass(frozen=True)
class OpaqueElementWithHeatCapacity:
    """One opaque envelope element with its area, U-value, areal heat capacity kappa and adjustment factor b.

    Combines the transmission parameters of :class:`OpaqueElementDescription` with the element's internal heat capacity
    per unit area kappa_j (ISO 13790 12.3.1.1). The adjustment factor b defaults to 1.0 (element facing outdoor air).
    For example, a raised floor of 48.0 m² with U = 0.04 W/(m²K) and kappa = 19500 J/(m²K) facing outdoor air keeps the
    default ``adjustment_factor=1.0``.
    """

    #: The element's area A_j, in m² (>= 0).
    area_in_m2: float
    #: The element's thermal transmittance U_j, in W/(m²K) (>= 0).
    u_value_in_watt_per_m2_per_kelvin: float
    #: The element's internal heat capacity per unit area kappa_j (ISO 13790 12.3.1.1), in J/(m²K) (>= 0).
    internal_heat_capacity_in_joule_per_m2_per_kelvin: float
    #: The transmission adjustment factor b, dimensionless, in [0, 1]; 1.0 for outdoor air.
    adjustment_factor: float = 1.0

    #: The allowed interval of every numeric field.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "area_in_m2": Ranges.NOT_NEGATIVE,
            "u_value_in_watt_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
            "internal_heat_capacity_in_joule_per_m2_per_kelvin": Ranges.NOT_NEGATIVE,
            "adjustment_factor": Ranges.UNIT_INTERVAL,
        }
    )

    def __post_init__(self) -> None:
        """Refuse a field that is not a finite number in its range, naming the field and the value."""
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)


@dataclass(frozen=True)
class Iso13790ThermalMass:
    """The ISO 13790 thermal mass and internal surface triplet (C_m, A_m, A_tot) derived from surface heat capacities.

    Holds the three quantities :class:`BuildingDescription` expects: the internal heat capacity ``C_m`` in J/K
    (ISO 13790 12.3.1.1 Eq. 68), the effective mass area ``A_m`` in m² (12.2.2 Eq. 66), and the total internal surface
    area ``A_tot`` in m² facing the conditioned zone (7.2.2.2).
    """

    #: The internal heat capacity C_m = sum(kappa_j * A_j), in J/K (> 0).
    thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: float
    #: The effective mass area A_m = C_m^2 / sum(A_j * kappa_j^2), in m² (> 0 and <= A_tot).
    effective_mass_area_in_m2: float
    #: The total internal surface area A_tot = sum(A_j) facing the conditioned zone, in m² (> 0).
    total_internal_surface_area_in_m2: float

    #: The allowed interval of every numeric field.
    RANGES: ClassVar[Mapping[str, Range]] = MappingProxyType(
        {
            "thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin": Ranges.POSITIVE,
            "effective_mass_area_in_m2": Ranges.POSITIVE,
            "total_internal_surface_area_in_m2": Ranges.POSITIVE,
        }
    )

    def __post_init__(self) -> None:
        """Refuse non-positive or non-finite values and an effective mass area above the total internal surface area.

        Raises:
            TypeError: If any field is not an ``int`` or a ``float``.
            ValueError: If any field is not finite or not positive, or ``A_m > A_tot``.
        """
        for field_name, allowed in self.RANGES.items():
            check_and_store_as_float(self, field_name, allowed)
        if self.effective_mass_area_in_m2 > self.total_internal_surface_area_in_m2:
            raise ValueError(
                f"{type(self).__name__}.effective_mass_area_in_m2 must be at most "
                f"total_internal_surface_area_in_m2 ({self.total_internal_surface_area_in_m2!r}), "
                f"not {self.effective_mass_area_in_m2!r}"
            )


SurfaceWithHeatCapacity = Union[ZoneSurfaceHeatCapacity, OpaqueElementWithHeatCapacity]


def derive_iso_13790_thermal_mass(surfaces: Iterable[SurfaceWithHeatCapacity]) -> Iso13790ThermalMass:
    """Return the ISO 13790 thermal mass parameters (C_m, A_m, A_tot) from zone-facing surfaces with areal heat capacities.

    Applies EN ISO 13790:2008 Eq. (68) ``C_m = sum(kappa_j * A_j)`` [J/K], Eq. (66)
    ``A_m = C_m^2 / sum(A_j * kappa_j^2)`` [m²], and clause 7.2.2.2 ``A_tot = sum(A_j)`` [m²]. For example, four
    surfaces (wall 63.6 m² at 9576 J/(m²K), roof 48.0 m² at 7980 J/(m²K), floor 48.0 m² at 19500 J/(m²K), window
    12.0 m² at 0 J/(m²K)) yield ``C_m = 1928073.6 J/K``, ``A_m = 136.97 m²`` and ``A_tot = 171.6 m²``.

    The ratio for ``A_m`` is scaled internally by the largest active ``kappa_j`` so that squaring neither overflows nor
    underflows for extreme magnitudes, and capped at ``A_tot`` to eliminate any 1-ULP IEEE 754 overshoot beyond the
    exact Cauchy-Schwarz bound ``A_m <= A_tot``.

    Args:
        surfaces: Zone-facing surfaces (opaque elements and massless surfaces such as windows or doors with kappa = 0),
            each carrying ``area_in_m2`` in m² and ``internal_heat_capacity_in_joule_per_m2_per_kelvin`` in J/(m²K).

    Returns:
        :class:`Iso13790ThermalMass` holding ``C_m`` in J/K, ``A_m`` in m² and ``A_tot`` in m².

    Raises:
        TypeError: If an entry is neither :class:`ZoneSurfaceHeatCapacity` nor :class:`OpaqueElementWithHeatCapacity`.
        ValueError: If ``surfaces`` is empty, the total surface area ``A_tot`` is not positive, no surface with positive
            area has a positive ``kappa_j`` (leaving ``C_m = 0`` and ``A_m`` undefined), or a sum overflows to infinity.
    """
    surface_tuple = tuple(surfaces)
    if not surface_tuple:
        raise ValueError("surfaces must contain at least one zone-facing surface, not an empty iterable.")
    for index, surface in enumerate(surface_tuple):
        if not isinstance(surface, (ZoneSurfaceHeatCapacity, OpaqueElementWithHeatCapacity)):
            raise TypeError(
                f"surfaces[{index}] must be a ZoneSurfaceHeatCapacity or OpaqueElementWithHeatCapacity, "
                f"not {surface!r} of type {type(surface).__name__}"
            )

    total_internal_surface_area_in_m2 = math.fsum(surface.area_in_m2 for surface in surface_tuple)
    if not math.isfinite(total_internal_surface_area_in_m2) or total_internal_surface_area_in_m2 <= 0.0:
        raise ValueError(
            f"The total internal surface area A_tot = sum(A_j) must be a positive finite number, "
            f"not {total_internal_surface_area_in_m2!r}."
        )

    thermal_capacity_in_joule_per_kelvin = math.fsum(
        surface.internal_heat_capacity_in_joule_per_m2_per_kelvin * surface.area_in_m2 for surface in surface_tuple
    )
    if not math.isfinite(thermal_capacity_in_joule_per_kelvin) or thermal_capacity_in_joule_per_kelvin <= 0.0:
        raise ValueError(
            "At least one zone-facing surface must have both positive area_in_m2 and positive "
            "internal_heat_capacity_in_joule_per_m2_per_kelvin so that C_m > 0 and A_m = C_m^2 / sum(A_j * kappa_j^2) "
            f"is finite and defined; got C_m = {thermal_capacity_in_joule_per_kelvin!r} J/K."
        )

    max_kappa_in_joule_per_m2_per_kelvin = max(
        surface.internal_heat_capacity_in_joule_per_m2_per_kelvin for surface in surface_tuple if surface.area_in_m2 > 0.0
    )
    scaled_capacity_area_in_m2 = math.fsum(
        surface.area_in_m2 * (surface.internal_heat_capacity_in_joule_per_m2_per_kelvin / max_kappa_in_joule_per_m2_per_kelvin)
        for surface in surface_tuple
    )
    scaled_squared_capacity_area_in_m2 = math.fsum(
        surface.area_in_m2 * ((surface.internal_heat_capacity_in_joule_per_m2_per_kelvin / max_kappa_in_joule_per_m2_per_kelvin) ** 2)
        for surface in surface_tuple
    )
    effective_mass_area_in_m2 = min(
        (scaled_capacity_area_in_m2 * scaled_capacity_area_in_m2) / scaled_squared_capacity_area_in_m2,
        total_internal_surface_area_in_m2,
    )

    return Iso13790ThermalMass(
        thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=thermal_capacity_in_joule_per_kelvin,
        effective_mass_area_in_m2=effective_mass_area_in_m2,
        total_internal_surface_area_in_m2=total_internal_surface_area_in_m2,
    )


def aggregate_opaque_elements(elements: Iterable[OpaqueElementWithHeatCapacity]) -> OpaqueElementDescription:
    """Return one :class:`OpaqueElementDescription` preserving total area and transmission conductance sum(U_i * A_i * b_i).

    Combines zero, one or several opaque envelope parts belonging to the same category (for example four exterior walls
    of a test cell) into the single floor, wall or roof element that :class:`BuildingDescription` carries. The combined
    U-value is area-weighted (``sum(U_i * A_i) / sum(A_i)``) and the combined adjustment factor is conductance-weighted
    (``sum(U_i * A_i * b_i) / sum(U_i * A_i)``), so ``U * A * b`` equals ``sum(U_i * A_i * b_i)`` exactly. A single
    element is returned unchanged, and an empty iterable yields a zero-area element with U = 0 W/(m²K) and b = 1.

    Args:
        elements: Opaque elements of one category (floors, walls or roofs).

    Returns:
        An :class:`OpaqueElementDescription` with the summed area in m², area-weighted U-value in W/(m²K) and
        conductance-weighted adjustment factor b in [0, 1].

    Raises:
        TypeError: If an entry is not an :class:`OpaqueElementWithHeatCapacity`.
        ValueError: If the summed area or conductance overflows to infinity.
    """
    element_tuple = tuple(elements)
    for index, element in enumerate(element_tuple):
        if not isinstance(element, OpaqueElementWithHeatCapacity):
            raise TypeError(
                f"elements[{index}] must be an OpaqueElementWithHeatCapacity, "
                f"not {element!r} of type {type(element).__name__}"
            )
    if not element_tuple:
        return OpaqueElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.0, adjustment_factor=1.0)
    if len(element_tuple) == 1:
        single = element_tuple[0]
        return OpaqueElementDescription(
            area_in_m2=single.area_in_m2,
            u_value_in_watt_per_m2_per_kelvin=single.u_value_in_watt_per_m2_per_kelvin,
            adjustment_factor=single.adjustment_factor,
        )

    total_area_in_m2 = math.fsum(element.area_in_m2 for element in element_tuple)
    if not math.isfinite(total_area_in_m2):
        raise ValueError(f"The combined element area must be finite, not {total_area_in_m2!r}.")
    if total_area_in_m2 == 0.0:
        return OpaqueElementDescription(area_in_m2=0.0, u_value_in_watt_per_m2_per_kelvin=0.0, adjustment_factor=1.0)

    unweighted_conductance_in_watt_per_kelvin = math.fsum(
        element.u_value_in_watt_per_m2_per_kelvin * element.area_in_m2 for element in element_tuple
    )
    if not math.isfinite(unweighted_conductance_in_watt_per_kelvin):
        raise ValueError(
            f"The combined unweighted conductance sum(U_i * A_i) must be finite, "
            f"not {unweighted_conductance_in_watt_per_kelvin!r}."
        )
    weighted_u_value_in_watt_per_m2_per_kelvin = unweighted_conductance_in_watt_per_kelvin / total_area_in_m2

    if unweighted_conductance_in_watt_per_kelvin == 0.0:
        area_weighted_adjustment_factor = math.fsum(element.area_in_m2 * element.adjustment_factor for element in element_tuple) / total_area_in_m2
        weighted_adjustment_factor = min(1.0, area_weighted_adjustment_factor)
    else:
        total_conductance_in_watt_per_kelvin = math.fsum(
            element.u_value_in_watt_per_m2_per_kelvin * element.area_in_m2 * element.adjustment_factor for element in element_tuple
        )
        weighted_adjustment_factor = min(1.0, total_conductance_in_watt_per_kelvin / unweighted_conductance_in_watt_per_kelvin)

    return OpaqueElementDescription(
        area_in_m2=total_area_in_m2,
        u_value_in_watt_per_m2_per_kelvin=weighted_u_value_in_watt_per_m2_per_kelvin,
        adjustment_factor=weighted_adjustment_factor,
    )


@dataclass(frozen=True)
class ExplicitBuildingElements:
    """An explicit building stated by its per-element constructions (area, U-value, kappa) instead of pre-computed C_m, A_m and A_tot.

    Turns explicit opaque elements (floors, walls, roofs), window and door elements, optional internal thermal-mass
    surfaces, solar windows, sky-facing surfaces, geometry and ventilation rates into a :class:`BuildingDescription` via
    :meth:`to_building_description`. Each individual opaque element keeps its own ``kappa_j`` in the ISO 13790 sum
    ``sum(A_j * kappa_j^2)`` before elements of the same category are aggregated into the floor, wall and roof
    conductances. Window and door elements contribute their areas with ``kappa = 0`` to ``A_tot``.
    """

    #: Where the building numbers come from, one statement for the whole description; not empty.
    source: str
    #: Conditioned floor area A_f, in m² (> 0).
    conditioned_floor_area_in_m2: float
    #: Conditioned air volume V, in m³ (> 0).
    conditioned_air_volume_in_m3: float
    #: Floor elements of the envelope, each with area, U-value, kappa and adjustment factor.
    floors: Tuple[OpaqueElementWithHeatCapacity, ...]
    #: Wall elements of the envelope, each with area, U-value, kappa and adjustment factor.
    walls: Tuple[OpaqueElementWithHeatCapacity, ...]
    #: Roof elements of the envelope, each with area, U-value, kappa and adjustment factor.
    roofs: Tuple[OpaqueElementWithHeatCapacity, ...]
    #: The window element (total window transmission area and U-value; treated as kappa = 0 for A_tot).
    window: ElementDescription
    #: The door element (total door transmission area and U-value; treated as kappa = 0 for A_tot).
    door: ElementDescription
    #: The windows that receive solar gains, one per window orientation or pane.
    solar_windows: Tuple[WindowDescription, ...]
    #: All wall and roof planes for opaque solar absorption and sky radiation.
    sky_facing_surfaces: Tuple[SkyFacingSurfaceDescription, ...]
    #: Infiltration air change rate, in 1/h (>= 0).
    infiltration_air_change_rate_per_hour: float
    #: Use air change rate, in 1/h (>= 0); defaults to 0.0 for infiltration-only test cells.
    use_air_change_rate_per_hour: float = 0.0
    #: Optional internal zone-facing surfaces (such as interior partitions) that contribute to C_m, A_m and A_tot
    #: without adding exterior transmission conductance.
    internal_surfaces: Tuple[ZoneSurfaceHeatCapacity, ...] = ()
    #: Number of apartments, an integer >= 1.
    number_of_apartments: int = 1
    #: Thermal-bridging surcharge on every envelope element's U-value, in W/(m²K) (>= 0).
    thermal_bridging_surcharge_in_watt_per_m2_per_kelvin: float = 0.0

    def __post_init__(self) -> None:
        """Refuse wrong container or element types at construction time, naming the field and value.

        Raises:
            TypeError: If ``floors``, ``walls`` or ``roofs`` is not a tuple of :class:`OpaqueElementWithHeatCapacity`,
                ``internal_surfaces`` is not a tuple of :class:`ZoneSurfaceHeatCapacity`, or ``window`` or ``door`` is
                not an :class:`ElementDescription`.
        """
        owner = type(self).__name__
        for field_name in ("floors", "walls", "roofs"):
            group = getattr(self, field_name)
            if not isinstance(group, tuple) or not all(isinstance(item, OpaqueElementWithHeatCapacity) for item in group):
                raise TypeError(f"{owner}.{field_name} must be a tuple of OpaqueElementWithHeatCapacity, not {group!r}")
        if not isinstance(self.internal_surfaces, tuple) or not all(
            isinstance(surface, ZoneSurfaceHeatCapacity) for surface in self.internal_surfaces
        ):
            raise TypeError(
                f"{owner}.internal_surfaces must be a tuple of ZoneSurfaceHeatCapacity, not {self.internal_surfaces!r}"
            )
        for field_name in ("window", "door"):
            element = getattr(self, field_name)
            if not isinstance(element, ElementDescription):
                raise TypeError(f"{owner}.{field_name} must be an ElementDescription, not {element!r}")

    def derive_thermal_mass(self) -> Iso13790ThermalMass:
        """Return the ISO 13790 thermal mass triplet (C_m, A_m, A_tot) over all zone-facing elements of this building.

        Includes every individual floor, wall and roof element with its own ``kappa_j``, the window and door areas with
        ``kappa = 0``, and any ``internal_surfaces``.

        Returns:
            :class:`Iso13790ThermalMass` holding ``C_m`` in J/K, ``A_m`` in m² and ``A_tot`` in m².
        """
        zone_surfaces: Tuple[SurfaceWithHeatCapacity, ...] = (
            *self.floors,
            *self.walls,
            *self.roofs,
            ZoneSurfaceHeatCapacity(area_in_m2=self.window.area_in_m2, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0),
            ZoneSurfaceHeatCapacity(area_in_m2=self.door.area_in_m2, internal_heat_capacity_in_joule_per_m2_per_kelvin=0.0),
            *self.internal_surfaces,
        )
        return derive_iso_13790_thermal_mass(zone_surfaces)

    def to_building_description(self) -> BuildingDescription:
        """Build a validated :class:`BuildingDescription` with C_m, A_m and A_tot derived by ISO 13790 from these elements.

        Aggregates ``floors``, ``walls`` and ``roofs`` into one :class:`OpaqueElementDescription` each while computing
        ``C_m``, ``A_m`` and ``A_tot`` over the unaggregated per-element ``kappa_j`` values plus window, door and
        internal surfaces.

        Returns:
            A validated :class:`BuildingDescription` ready for :meth:`BuildingConfig.for_description`.
        """
        thermal_mass = self.derive_thermal_mass()
        return BuildingDescription(
            source=self.source,
            conditioned_floor_area_in_m2=self.conditioned_floor_area_in_m2,
            floor=aggregate_opaque_elements(self.floors),
            wall=aggregate_opaque_elements(self.walls),
            roof=aggregate_opaque_elements(self.roofs),
            window=self.window,
            door=self.door,
            solar_windows=self.solar_windows,
            sky_facing_surfaces=self.sky_facing_surfaces,
            use_air_change_rate_per_hour=self.use_air_change_rate_per_hour,
            infiltration_air_change_rate_per_hour=self.infiltration_air_change_rate_per_hour,
            conditioned_air_volume_in_m3=self.conditioned_air_volume_in_m3,
            thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin=(
                thermal_mass.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
            ),
            effective_mass_area_in_m2=thermal_mass.effective_mass_area_in_m2,
            total_internal_surface_area_in_m2=thermal_mass.total_internal_surface_area_in_m2,
            number_of_apartments=self.number_of_apartments,
            thermal_bridging_surcharge_in_watt_per_m2_per_kelvin=self.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin,
        )

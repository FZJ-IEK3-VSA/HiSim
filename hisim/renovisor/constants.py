"""Every number the translator writes that a simulation did not produce, in one reviewable place.

The physics owner reviews this module, not the code. Each constant carries a comment naming its
source; every constant whose source is an estimate rather than a measurement or a HiSim class
default is marked **TO BE REVIEWED**, which is the list §12 of the calculation-request
specification asks someone who owns the physics to work through.

Nothing else in the package writes a number of its own. A registry function that needs a default
thickness asks :class:`LayerDefaults`; a window replacement that needs a U-value asks
:class:`OpeningUValues`; the translator that needs a tilt asks :class:`RoofDefaults`. Two numbers
the earlier draft held here are gone: the per-country heating reference temperature, because
TABULA carries the climate region's own ``Theta_e_Base`` on every row (review §6), and the daily
electricity per resident, because the MVP sizes a battery from the CHR01 profile the run itself
uses rather than from a table (decision D-C).
"""

import math
from dataclasses import dataclass
from enum import Enum
from typing import ClassVar, Dict, Generic, Optional, Tuple, TypeVar

from hisim.renovisor.vocabulary import ShadingSystem

#: The type of a grade; every scale in use grades on the contract's shared Rating 1..5 (an ``int``).
Grade = TypeVar("Grade")


class Placement(str, Enum):
    """Where in a build-up an insulation layer goes, as ``materials.yaml`` spells it.

    The ten ``building_components`` values of the material catalogue. They are the key three
    different tables are read by — which element a measure insulates and with what layer
    (``apply.MeasureRegistry.INSULATION``), what share of the measure the building would have paid
    anyway (:class:`AnywayShareByPlacement`), and which cost-database asset class prices the new
    layer (``economics.EnvelopeAssets.BY_PLACEMENT``) — so they live here once instead of as
    literal strings in each. A placement added to the catalogue is then one member plus three
    table rows, and a placement present in one table and missing from another is a failing test
    rather than a silent fallback.

    Example::

        Placement.EXTERNAL_WALL_EXTERNAL.value   # 'external_wall_external', what a layer records

    The member names are HiSim's ``UPPER_SNAKE`` spelling and the values are the catalogue's own,
    exactly as :mod:`hisim.renovisor.vocabulary` does it for the request's vocabularies. This enum
    is *not* one of those: a request never carries a placement, the translator derives it from the
    measure, which is why it belongs here beside the tables that read it.
    """

    EXTERNAL_WALL_EXTERNAL = "external_wall_external"
    EXTERNAL_WALL_INTERNAL = "external_wall_internal"
    EXTERNAL_WALL_CAVITY = "external_wall_cavity"
    BASEMENT_CEILING = "basement_ceiling"
    BASEMENT_FLOOR_AND_WALLS_INSIDE = "basement_floor_and_walls_inside"
    BASEMENT_FLOOR_AND_WALLS_OUTSIDE = "basement_floor_and_walls_outside"
    FLOOR_AND_CEILING = "floor_and_ceiling"
    ROOF_EXTERNAL_RAFTER = "roof_external_rafter"
    ROOF_BETWEEN_RAFTER = "roof_between_rafter"
    TOP_FLOOR_CEILING = "top_floor_ceiling"

    @classmethod
    def values(cls) -> Tuple[str, ...]:
        """Every placement string, in declaration order, for an error message or a coverage test."""
        return tuple(member.value for member in cls)


class LayerDefaults:
    """How thick an insulation layer is when the request states no thickness.

    ``thickness_in_mm`` is an ``experts`` option of all twelve insulation measures (of
    ``basement_internal_insulation`` and ``top_floor_ceiling_insulation`` too since contract
    ``882a8c1``, hisim-1h7f), so most requests leave it out and the translator supplies one. Each
    number is the typical installed thickness of that build-up as the frontend side's
    specification §4.2 tabulates it; every use is a ``defaulted`` line in the mapping report
    naming the value.
    """

    # Source: calculation-request.md §4.2, "thickness_in_mm default" column. Typical installed
    # thicknesses per build-up, not derived from any target U-value. TO BE REVIEWED.
    BY_MEASURE: ClassVar[Dict[str, int]] = {
        "external_insulation": 100,
        "internal_dry_lining_insulation": 60,
        "cavity_wall_insulation": 100,
        "basement_ceiling_insulation": 100,
        "basement_internal_insulation": 80,
        "basement_external_insulation": 100,
        "solid_ground_floor_insulation": 100,
        "suspended_ground_floor_insulation": 150,
        "warm_roof_insulation": 120,
        "rafter_insulation": 150,
        "rolled_out_attic_insulation": 300,
        "top_floor_ceiling_insulation": 200,
    }

    # Source: calculation-request.md §4.2, "100, capped at 150" for cavity_wall_insulation. A
    # cavity cannot be filled deeper than it is wide, and 150 mm is the widest cavity the Irish
    # country pack describes. TO BE REVIEWED.
    CAVITY_MAXIMUM_IN_MM: ClassVar[int] = 150

    # Source: translator-implementation-spec.md §4, "option defaults: air_barrier true". The
    # option has no HiSim target either way, so the default only decides what the report says.
    AIR_BARRIER: ClassVar[bool] = True

    @classmethod
    def thickness_of(cls, measure_id: str) -> int:
        """Return the default layer thickness of one insulation measure, in millimetres.

        Args:
            measure_id: A catalogue id that adds an insulation layer.

        Returns:
            The thickness in millimetres.

        Raises:
            KeyError: When the measure adds no layer, which is a bug in the registry rather than
                in a request.
        """
        return cls.BY_MEASURE[measure_id]


class OpeningUValues:
    """The U-value a replaced window or door gets when the request states no expert value.

    Both tables are whole-unit U-values, glass and frame together, because that is what
    ``Building`` reads. A request that carries the expert
    ``u_value_in_watt_per_m2_per_kelvin`` option overrides them, and that is the only way to get
    a ``used`` rather than an ``approximated`` line out of an opening replacement. The frame
    material selects no row (bead hisim-hxaj): every row is the value of the opening whatever its
    frame. Single glazing with a low-emissivity coating has no row, because the source of the
    single-glazing rows gives none; such a window keeps its U-value unless one is stated.
    """

    # Source: calculation-request.md §4.2, window_replacement (the ``windows`` measure since contract 12da9bb). Typical certified whole-window
    # U-values by pane count and low-emissivity coating; not measured, not from materials.yaml
    # (the window rows do not exist yet, §12 blocker (b)). TO BE REVIEWED.
    #
    # Single glazing, a value of contract 12da9bb: SEAI, DEAP Guide 4.3.1, Table 2.28 "Default
    # U-values for windows, doors and roof windows" (formerly Table 6a), row "Windows and doors,
    # single glazed": 4.8 W/(m2K) with a wood or PVC-U frame and 5.7 with a metal frame; the wood/PVC-U
    # value, since the frame selects no row. Cross-check: the oldest Irish TABULA window rows,
    # IE.Window.ReEx.01.01 and .01.02, are 5.7 and 4.8. The table has no single-glazed row with a
    # low-emissivity coating. TO BE REVIEWED.
    # https://deapguide.seai.ie/fabric/windows-and-doors/default-u-values-for-windows-doors-and-roof-windows
    WINDOW: ClassVar[Dict[Tuple[int, bool], float]] = {
        (1, False): 4.8,
        (2, False): 1.4,
        (2, True): 1.1,
        (3, False): 0.8,
        (3, True): 0.7,
    }

    # Source: calculation-request.md §4.2, door_replacement (the ``external_doors`` measure since contract 12da9bb). Zero panes is a solid door, two and
    # three are glazed doors whose glazing dominates the unit value. One pane, a value of contract
    # 12da9bb: the same DEAP Table 2.28 row as the single-glazed window, which covers doors too, 4.8
    # W/(m2K) with a wood or PVC-U frame. TO BE REVIEWED.
    DOOR: ClassVar[Dict[int, float]] = {0: 1.4, 1: 4.8, 2: 1.8, 3: 1.2}

    @classmethod
    def window(cls, glazing_panes: int, low_emissivity_coating: bool) -> float:
        """Return the whole-window U-value of a replacement, in W/(m²·K).

        Args:
            glazing_panes: One, two or three.
            low_emissivity_coating: Whether the panes carry a low-emissivity coating.

        Returns:
            The U-value.

        Raises:
            KeyError: When the combination is not in the table: single glazing with a coating,
                which the caller checks for first.
        """
        return cls.WINDOW[(glazing_panes, low_emissivity_coating)]

    @classmethod
    def door(cls, glazing_panes: int) -> float:
        """Return the whole-door U-value of a replacement, in W/(m²·K).

        Args:
            glazing_panes: Zero, one, two or three.

        Returns:
            The U-value.

        Raises:
            KeyError: When the pane count is not in the table, which the catalogue's value list
                rules out before this is reached.
        """
        return cls.DOOR[glazing_panes]


class ShadingDevices:
    """What a window shading device does to the solar gains: one factor on the glazing's solar energy transmittance.

    A closed device lets through the share F_C of the solar energy the glazing alone would, its reduction factor
    (DIN 4108-2: F_C = g_tot / g). A movable device is closed only part of the time, f_sh,with, and it may cover only
    part of the window area, s, so the windows' gains scale by

        factor = 1 - s * f_sh,with * (1 - F_C),

    ISO 13790:2008, 11.4.3 (g_gl = (1 - f_sh,with) g_gl + f_sh,with g_gl+sh), weighted over the area as the partly
    closed roller shutter of TR Sonnenschutz 4.2.5 is. The ``Building`` multiplies the glazing's g_gl,n by it
    (``window_shading_device_factor``). Example: an outside roller shutter worked by hand on the whole window area,
    no transmittance stated, gives 1 - 1 * 0.7 * (1 - 0.30) = 0.51.

    The factor is a constant: the time-weighted closure is applied to every hour of the year, where a real device is
    drawn against summer sun and opened in winter. PHPP, the source of the closure shares, counts temporary shading
    in the cooling case only, so the winter solar gains here are too low and the heating demand too high.
    """

    # Source: DIN 4108-2:2013-02, Table 7 "Anhaltswerte fuer Abminderungsfaktoren F_C", column two-pane glazing with
    # g > 0.40, as reproduced in Bundesverband Rollladen + Sonnenschutz, "TR Sonnenschutz" (April 2024), Table 2.
    # Outside: row 3.1.1, shutters and roller shutters three-quarters closed, 0.30; row 3.2.1, venetian blinds at 45
    # degrees, 0.25; row 3.3, awnings parallel to the glazing, 0.25. Every outside type of the catalogue names
    # shutters or roller shutters, so 0.30. The fully closed row 3.1.2 (0.10) is for information only (footnote c).
    # Inside: row 2.1, white with low transparency, 0.70; row 2.2, light colours, 0.80; row 2.3, dark colours or
    # higher transparency, 0.90. The request states no colour, so the least effective row, 0.90.
    OUTSIDE_REDUCTION_FACTOR: ClassVar[float] = 0.30
    INSIDE_REDUCTION_FACTOR: ClassVar[float] = 0.90

    # Source: PHPP (Passive House Planning Package), shading worksheet: temporary sun protection counts as closed 70 %
    # of the time when worked by hand and 80 % when regulated, i.e. automatic ("Temporary shading factor",
    # passivhaus.substack.com). PHPP applies it in the cooling case only (see the class docstring). A device fixed in
    # place is closed all the time by definition. TO BE REVIEWED.
    MANUAL_CLOSED_SHARE: ClassVar[float] = 0.7
    AUTOMATED_CLOSED_SHARE: ClassVar[float] = 0.8
    PERMANENT_CLOSED_SHARE: ClassVar[float] = 1.0

    # Source: EN ISO 52022-1:2017 (formerly EN 13363-1), the simplified method for a stated device transmittance tau
    # and reflectance rho, as TR Sonnenschutz 4.2.3 and 4.2.4 reproduce it, alpha = 1 - tau - rho:
    #   outside:             g_tot = tau g + alpha G / G2 + tau (1 - g) G / G1,  G = 1 / (1/U_g + 1/G1 + 1/G2),
    #                        G1 = 5 W/(m2K), G2 = 10 W/(m2K);
    #   inside (ventilated): g_tot = g (1 - g rho - alpha G / G2),               G = 1 / (1/U_g + 1/G2),
    #                        G2 = 30 W/(m2K).
    # It covers tau <= 0.5 and 0.1 <= rho <= 0.8, which is why HiSim bounds the stated transmittance at 0.5
    # (request.Bounds).
    OUTSIDE_FIRST_CONDUCTANCE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[float] = 5.0
    OUTSIDE_SECOND_CONDUCTANCE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[float] = 10.0
    INSIDE_SECOND_CONDUCTANCE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[float] = 30.0
    MAXIMUM_SOLAR_TRANSMITTANCE: ClassVar[float] = 0.5

    # Source: EN 14501 reference glazing C, U_g = 1.2 W/(m2K) and g = 0.59, which TR Sonnenschutz 4.2.3 computes its
    # examples on: the glazing a device's g_tot is classified with. F_C is the device's g_tot over this g, and the
    # Building applies it to its own glazing's g.
    REFERENCE_GLAZING_U_VALUE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[float] = 1.2
    REFERENCE_GLAZING_SOLAR_ENERGY_TRANSMITTANCE: ClassVar[float] = 0.59

    # The request states no reflectance. 0.1 is the lowest the simplified method covers, so the device is credited
    # with the least shading its stated transmittance allows: a dark one (DIN V 18599-2 gives a dark grey roller
    # shutter 0.13, TR Sonnenschutz Table 5). TO BE REVIEWED.
    DEVICE_SOLAR_REFLECTANCE: ClassVar[float] = 0.1

    @classmethod
    def reduction_factor(cls, system: ShadingSystem, solar_transmittance: Optional[float]) -> float:
        """Return F_C, the share of the glazing's solar energy the closed device lets in.

        Without a stated transmittance it is DIN 4108-2's value for the device's position; with one, EN ISO
        52022-1's simplified method on the reference glazing with the reflectance :attr:`DEVICE_SOLAR_REFLECTANCE`.
        Example: ``reduction_factor(ShadingSystem.OUTSIDE_MANUAL_IN_WALL, None)`` is 0.30, and with a stated
        transmittance of 0.1 it is about 0.23.

        Args:
            system: The device's type.
            solar_transmittance: The share of the incident solar radiation the closed device lets through, 0 to
                :attr:`MAXIMUM_SOLAR_TRANSMITTANCE`, or ``None`` when the request states none.

        Returns:
            F_C, dimensionless, between 0 and 1.

        Raises:
            ValueError: When the transmittance lies outside 0 to :attr:`MAXIMUM_SOLAR_TRANSMITTANCE`, which the
                request's bounds refuse first.
        """
        if solar_transmittance is None:
            return cls.OUTSIDE_REDUCTION_FACTOR if system.is_outside else cls.INSIDE_REDUCTION_FACTOR
        if not 0 <= solar_transmittance <= cls.MAXIMUM_SOLAR_TRANSMITTANCE:
            raise ValueError(
                f"a shading device's solar transmittance of {solar_transmittance} lies outside the 0 to "
                f"{cls.MAXIMUM_SOLAR_TRANSMITTANCE} EN ISO 52022-1's simplified method covers"
            )
        glazing = cls.REFERENCE_GLAZING_SOLAR_ENERGY_TRANSMITTANCE
        total = cls.total_solar_energy_transmittance(
            outside=system.is_outside,
            solar_transmittance=solar_transmittance,
            solar_reflectance=cls.DEVICE_SOLAR_REFLECTANCE,
            glazing_solar_energy_transmittance=glazing,
            glazing_u_value_in_watt_per_m2_per_kelvin=cls.REFERENCE_GLAZING_U_VALUE_IN_WATT_PER_M2_PER_KELVIN,
        )
        return total / glazing

    @classmethod
    def total_solar_energy_transmittance(
        cls,
        outside: bool,
        solar_transmittance: float,
        solar_reflectance: float,
        glazing_solar_energy_transmittance: float,
        glazing_u_value_in_watt_per_m2_per_kelvin: float,
    ) -> float:
        """Return g_tot, the total solar energy transmittance of a glazing with a closed device, EN ISO 52022-1.

        The simplified method of the class's source comment: the device lets through tau, reflects rho and absorbs
        the rest, part of which reaches the room through the glazing's heat transfer. Example: TR Sonnenschutz's
        white roller shutter in front of reference glazing C, ``(True, 0.02, 0.65, 0.59, 1.2)``, gives about 0.04.

        Args:
            outside: Whether the device sits in front of the glass rather than on the room side.
            solar_transmittance: tau, the share of the incident solar radiation the device lets through.
            solar_reflectance: rho, the share it reflects.
            glazing_solar_energy_transmittance: g of the glazing alone.
            glazing_u_value_in_watt_per_m2_per_kelvin: U_g of the glazing alone.

        Returns:
            g_tot, dimensionless.
        """
        absorptance = 1 - solar_transmittance - solar_reflectance
        glazing = glazing_solar_energy_transmittance
        resistance = 1 / glazing_u_value_in_watt_per_m2_per_kelvin
        if outside:
            first = cls.OUTSIDE_FIRST_CONDUCTANCE_IN_WATT_PER_M2_PER_KELVIN
            second = cls.OUTSIDE_SECOND_CONDUCTANCE_IN_WATT_PER_M2_PER_KELVIN
            conductance = 1 / (resistance + 1 / first + 1 / second)
            return (
                solar_transmittance * glazing
                + absorptance * conductance / second
                + solar_transmittance * (1 - glazing) * conductance / first
            )
        second = cls.INSIDE_SECOND_CONDUCTANCE_IN_WATT_PER_M2_PER_KELVIN
        conductance = 1 / (resistance + 1 / second)
        return glazing * (1 - glazing * solar_reflectance - absorptance * conductance / second)

    @classmethod
    def closed_share(cls, system: ShadingSystem) -> float:
        """Return f_sh,with, the share of the time the device is taken as closed: 1 fixed, 0.8 automated, 0.7 by hand."""
        if system.is_permanent:
            return cls.PERMANENT_CLOSED_SHARE
        if system.is_automated:
            return cls.AUTOMATED_CLOSED_SHARE
        return cls.MANUAL_CLOSED_SHARE

    @classmethod
    def shaded_share(cls, shaded_area_in_m2: Optional[float], window_area_in_m2: float) -> float:
        """Return the share of the window area the devices cover, at most 1.

        Example: 12 m2 of shading on 30 m2 of windows is 0.4; 40 m2 on the same windows is 1, since a device cannot
        shade more window than there is.

        Args:
            shaded_area_in_m2: The window area the devices shade, or ``None`` for all of it.
            window_area_in_m2: The building's window area, which the ``Building`` simulates.

        Returns:
            The share, dimensionless, between 0 and 1.
        """
        if shaded_area_in_m2 is None:
            return 1.0
        return min(1.0, shaded_area_in_m2 / window_area_in_m2)

    @classmethod
    def device_factor(cls, system: ShadingSystem, solar_transmittance: Optional[float], shaded_share: float) -> float:
        """Return the factor on the glazing's solar energy transmittance, 1 - s * f_sh,with * (1 - F_C).

        Example: an inside blind drawn by hand on half the window area, no transmittance stated, gives
        1 - 0.5 * 0.7 * (1 - 0.90) = 0.965.

        Args:
            system: The device's type.
            solar_transmittance: Its stated transmittance, or ``None`` (:meth:`reduction_factor`).
            shaded_share: The share of the window area it covers, 0 to 1.

        Returns:
            The factor, dimensionless, between 0 and 1.

        Raises:
            ValueError: When the shaded share lies outside 0 to 1; the translator caps a stated area at the windows'.
        """
        if not 0 <= shaded_share <= 1:
            raise ValueError(f"a shading device covers a share of the window area between 0 and 1, not {shaded_share}")
        return 1 - shaded_share * cls.closed_share(system) * (1 - cls.reduction_factor(system, solar_transmittance))


class StorageDefaults:
    """What insulating a hot-water tank and its pipes does to the storage's loss coefficient."""

    # Source: half the class default of SimpleDHWStorage
    # (`heat_transfer_coefficient_in_watt_per_m2_per_kelvin` = 0.36,
    # hisim/components/simple_water_storage.py). Halving stands in for a measure that also
    # insulates the pipes, which have no HiSim parameter at all. TO BE REVIEWED.
    TANK_INSULATED_HEAT_TRANSFER: ClassVar[float] = 0.18


class RoofDefaults:
    """The orientation a roof-mounted array gets when the request does not state one."""

    # Source: calculation-request.md §3.4, "PV and solar-thermal tilt: pitched → 30, flat → 10".
    # A typical Irish pitched roof and the shallow frame angle of a flat-roof array.
    # TO BE REVIEWED.
    TILT_BY_ROOF_SHAPE: ClassVar[Dict[str, float]] = {"pitched": 30.0, "flat": 10.0}

    # Source: calculation-request.md §5.6, "house.building.roof.shape default pitched".
    SHAPE: ClassVar[str] = "pitched"

    # Source: calculation-request.md §3.13, "azimuth absent: 180, defaulted" — due south, the
    # HiSim convention and the best orientation in the northern hemisphere.
    AZIMUTH: ClassVar[float] = 180.0


class DesignTemperatures:
    """The outside design temperature a heating system is sized for, per country.

    HiSim's weather owns this fact (``WeatherConfig.heating_reference_temperature_in_celsius``,
    a required constructor argument since HiSim #771) and hands it to the building and the
    generators as the sizing fact of the same name; the recorded twins carry Aachen's -7 °C. TABULA
    cannot supply it: its ``Theta_e_Base`` column is the heating-degree-day base temperature (12 °C
    for every country) and ``Theta_e`` the annual mean, neither of which is a design condition.
    So the number is a reviewed constant per country, and a country without one is refused rather
    than sized for Aachen.

    Every value here is TO BE REVIEWED by whoever owns the physics.
    """

    #: Country code -> outside design temperature in °C.
    #:
    #: * ``IE``: -3.0 -- the external design temperature used for Irish heat-loss sizing
    #:   (I.S. EN 12831 national annex / SEAI heat pump sizing guidance). TO BE REVIEWED
    #: * ``NL``: -10.0 -- the Dutch design temperature (NEN 5060 / ISSO 51). TO BE REVIEWED
    #:
    #: ES has no entry: it has no TABULA typology and is refused before the weather is built.
    BY_COUNTRY: ClassVar[Dict[str, float]] = {"IE": -3.0, "NL": -10.0}


class BuildingDefaults:
    """What the translator writes into ``Building`` that no request field states."""

    # Source: calculation-request.md §3.3, "number_of_apartments is set by the translator: 1 for
    # every building_type (the AB archetype models one dwelling)".
    NUMBER_OF_APARTMENTS: ClassVar[int] = 1


class BatteryLaw:
    """How a battery's two pinned numbers follow from the one the request states."""

    # Source: hisim/components/advanced_battery_bslib.py — the class's own C-rate of 0.5 means
    # an inverter of 500 W per kilowatt hour of capacity. Pinning both keeps them consistent
    # when the request pins the capacity; it is a HiSim law, not an estimate. It is also the rule
    # measures.yaml states for the battery_system measure at contract 882a8c1: "power from the
    # capacity at the usual 0.5 C, which is the same rule HiSim applies when power is left unset".
    INVERTER_WATT_PER_KILOWATT_HOUR: ClassVar[float] = 500.0

    # Source: none beyond the catalogue's own conversion. Since contract 882a8c1 the
    # battery_system measure carries capacity_in_kwh and power_in_watt, both ``experts`` options,
    # and the frontend turns its "how many days should the battery carry the house?" question into
    # them before it sends anything. A request that carries neither is sized the way the frontend
    # would size it, at the smallest days_to_cover the request schema's house.battery admits: one
    # day of the household electricity the run simulates. TO BE REVIEWED.
    DAYS_TO_COVER_WHEN_UNSIZED: ClassVar[int] = 1


class BoilerEfficiency:
    """How a stated seasonal efficiency becomes a boiler's ``seasonal_efficiency``.

    The request states the Ecodesign seasonal space heating efficiency ``eta_s`` in percent, on the
    gross calorific value; the boiler takes it as a fraction and scales its sourced part-load curve
    to it (owner decision of 2026-10-20, hisim-component-physics-4g9.66).
    """

    # Source: a percentage is a hundredth.
    PERCENT: ClassVar[float] = 100.0


class OccupancyMode(str, Enum):
    """Where the household's electricity profile comes from.

    ``PREDEFINED_CHR01`` is the MVP (decision D-C): every household is simulated as the
    precomputed ``CHR01 Couple both at Work`` profile, written explicitly so that HiSim's own
    fallback chain is never entered. ``LOCAL_LPG`` is the mode the LoadProfileGenerator binary in
    the image would enable, which is why the household matcher of
    :mod:`hisim.renovisor.occupancy` is kept although nothing calls it today.
    """

    PREDEFINED_CHR01 = "PREDEFINED_CHR01"
    LOCAL_LPG = "LOCAL_LPG"

    @property
    def acquisition_mode(self) -> str:
        """Return the name of the HiSim ``LpgDataAcquisitionMode`` member this mode writes.

        The energy-system file carries enum member names, so the translator writes the name
        rather than the member: ``USE_PREDEFINED_PROFILE`` reads a shipped profile from disk and
        ``USE_LOCAL_LPG`` computes one with the binary in the image.
        """
        return "USE_PREDEFINED_PROFILE" if self is OccupancyMode.PREDEFINED_CHR01 else "USE_LOCAL_LPG"


class PredefinedHousehold:
    """The one LoadProfileGenerator household the MVP image ships a profile for.

    The reference is written into the energy-system file with the LoadProfileGenerator's own
    capitalised key names, because the constructor-argument codec deserialises ``name``/``guid``
    silently into an empty reference and only ``Name``/``Guid.StrVal`` round-trips.
    """

    # Source: utspclient.helpers.lpgdata.Households.CHR01_Couple_both_at_Work — the only
    # household HiSim ships a precomputed profile for (hisim/utils.py).
    NAME: ClassVar[str] = "CHR01 Couple both at Work"
    GUID: ClassVar[str] = "516a33ab-79e1-4221-853b-967fc11cc85a"

    @classmethod
    def reference(cls) -> Dict[str, object]:
        """Return the household as the energy-system file's constructor-argument codec reads it."""
        return {"Name": cls.NAME, "Guid": {"StrVal": cls.GUID}}


class AnywayShareByPlacement:
    """How much of an envelope measure's price the building would have spent anyway (§4.1).

    The lifecycle cost engine credits a renovation with the cost it *avoids*: money the building
    would have had to spend regardless, on a like-for-like replacement, is not a cost of the
    renovation. ``ExistingAsset.anyway_share`` is the fraction of the **new** measure's price that
    counterfactual would truly have bought, and it is the number that decides how flattering a
    retrofit's economics look. A first-time improvement must be well below 1: a facade that was
    never insulated would have been *repaired*, not insulated, so only the repair share —
    scaffolding, render, paint — was going to be paid. A genuine like-for-like replacement is 1.0:
    dead windows are replaced by windows.

    The table is keyed by the ``materials.yaml`` ``building_components`` placement, because that
    is what distinguishes the three cases that matter: an external layer that comes with
    scaffolding and a new render, an internal or cavity layer that comes with almost no shared
    work, and a replacement of a whole unit.

    Every share here is an estimate and none of them is measured.
    """

    # Source: roadmap/cost_module_issues.md #12, which records that the anyway shares are rough and asks
    # for a reviewed table. These three are the shares the RenoVisor translator writes; they are
    # estimates of the like-for-like share of a first-time envelope improvement, not measurements
    # and not taken from any price list. TO BE REVIEWED.
    EXTERNAL_FIRST_TIME: ClassVar[float] = 0.3
    INTERNAL_FIRST_TIME: ClassVar[float] = 0.15
    LIKE_FOR_LIKE: ClassVar[float] = 1.0

    #: Placement -> the share of the new measure's price the counterfactual would have spent.
    #: An external layer carries the render-and-scaffolding share; an internal, cavity or
    #: basement layer carries almost nothing, because nothing about the existing build-up had to
    #: be touched. TO BE REVIEWED, with the three shares above.
    BY_PLACEMENT: ClassVar[Dict[str, float]] = {
        Placement.EXTERNAL_WALL_EXTERNAL.value: EXTERNAL_FIRST_TIME,
        Placement.EXTERNAL_WALL_INTERNAL.value: INTERNAL_FIRST_TIME,
        Placement.EXTERNAL_WALL_CAVITY.value: INTERNAL_FIRST_TIME,
        Placement.BASEMENT_CEILING.value: INTERNAL_FIRST_TIME,
        Placement.BASEMENT_FLOOR_AND_WALLS_INSIDE.value: INTERNAL_FIRST_TIME,
        Placement.BASEMENT_FLOOR_AND_WALLS_OUTSIDE.value: EXTERNAL_FIRST_TIME,
        Placement.FLOOR_AND_CEILING.value: INTERNAL_FIRST_TIME,
        Placement.ROOF_EXTERNAL_RAFTER.value: EXTERNAL_FIRST_TIME,
        Placement.ROOF_BETWEEN_RAFTER.value: INTERNAL_FIRST_TIME,
        Placement.TOP_FLOOR_CEILING.value: INTERNAL_FIRST_TIME,
    }

    @classmethod
    def of(cls, placement: str) -> float:
        """Return the anyway share of one build-up position.

        Args:
            placement: The ``building_components`` value the insulation measure records.

        Returns:
            The share in ``(0, 1]``. A placement the table does not know falls back to
            :attr:`INTERNAL_FIRST_TIME`, the smaller of the two first-time shares, so an unlisted
            build-up is credited conservatively rather than generously.
        """
        return cls.BY_PLACEMENT.get(placement, cls.INTERNAL_FIRST_TIME)


@dataclass(frozen=True)
class GradeScale(Generic[Grade]):
    """One grade scale: the limits that cut annual degree-hours into grades, best grade first.

    A value on a limit takes the better grade, and a value above the last limit takes
    :attr:`worst`. The scale checks itself on construction, so a mistyped limit is an error at
    import rather than a grade that quietly never occurs.

    Args:
        limits: The upper limit of each grade in degree-hours per year, strictly ascending and
            never negative.
        grades: The grade each limit closes, in the same order, the best first.
        worst: The grade of every value above the last limit.
    """

    limits: Tuple[float, ...]
    grades: Tuple[Grade, ...]
    worst: Grade

    def __post_init__(self) -> None:
        """Refuse a scale whose limits are not strictly ascending, are negative or lack a grade."""
        if not self.limits:
            raise ValueError("a grade scale needs at least one limit")
        if len(self.limits) != len(self.grades):
            raise ValueError(
                f"a grade scale needs one grade per limit; got limits {self.limits} and grades {self.grades}"
            )
        if self.limits[0] < 0.0:
            raise ValueError(f"the limits of a grade scale are never negative; got {self.limits}")
        if any(lower >= upper for lower, upper in zip(self.limits, self.limits[1:])):
            raise ValueError(f"the limits of a grade scale must be strictly ascending; got {self.limits}")

    def grade(self, degree_hours: float) -> Grade:
        """Return the grade of the first limit the degree-hours do not exceed.

        Args:
            degree_hours: The annual degree-hours, a finite number that is never negative.

        Returns:
            The grade.

        Raises:
            ValueError: When the degree-hours are negative or not finite, which no sum of clipped
                temperature differences produces.
        """
        if not math.isfinite(degree_hours) or degree_hours < 0.0:
            raise ValueError(f"degree-hours to grade must be finite and never negative; got {degree_hours!r}")
        for limit, grade in zip(self.limits, self.grades):
            if degree_hours <= limit:
                return grade
        return self.worst

    def describe(self) -> str:
        """Return the scale as one phrase, e.g. ``5 <= 50, 4 <= 100, 3 <= 250, 2 <= 500, else 1``."""
        bands = ", ".join(f"{grade} <= {limit:g}" for limit, grade in zip(self.limits, self.grades))
        return f"{bands}, else {self.worst}"


class ComfortGrades:
    """Where the comfort grades of ``result.json`` cut the simulated degree-hours (hisim-sska).

    Decision of 2026-09-23 (renovisorissues #29): the grades are computed from a full year of the
    simulated indoor air temperature, not copied from the contract's examples. Owner decision of
    2026-09-25: every grade is on the contract's shared ``Rating``, an integer from 1 to 5 with 5
    the best, so the comfort grades and summer heat protection read alike.

    * ``comfort.heating`` grades the degree-hours the room spent more than 1 K below the house's
      own heating setpoint. The tolerance keeps an on/off controller's ripple out: on the mockup
      it leaves a working gas boiler at 3 and a working heat pump at 57 K·h/a, where the ripple
      alone made 331 and 729 (decision of 2026-09-23, after the controller fix hisim-q1rm).
    * ``comfort.cooling`` and ``summer_heat_protection`` grade the same quantity, the degree-hours
      above 26 °C (DIN 4108-2, summer climate region B), on the same scale: :attr:`SUMMER` *is*
      :attr:`SUMMER_HEAT_PROTECTION`, so the two grades agree by construction. No RenoVisor house
      has active cooling, so this is summer overheating of the free-floating building. Its last
      limit is 1200 K·h/a, DIN 4108-2's requirement for homes: 1 means "would fail it".

    A value on a limit takes the better grade. Every limit here is HiSim's proposal, chosen with
    the owner and not taken from a rating procedure except where named. TO BE REVIEWED.
    """

    #: Degree-hours per year more than 1 K below the heating setpoint -> Rating 5..1, 5 the best.
    HEATING: ClassVar[GradeScale[int]] = GradeScale(limits=(50.0, 100.0, 250.0, 500.0), grades=(5, 4, 3, 2), worst=1)

    #: Degree-hours per year above 26 °C -> Rating 5..1, 5 the best.
    SUMMER_HEAT_PROTECTION: ClassVar[GradeScale[int]] = GradeScale(
        limits=(250.0, 500.0, 900.0, 1200.0), grades=(5, 4, 3, 2), worst=1
    )

    #: ``comfort.cooling``'s scale: the very same object as :attr:`SUMMER_HEAT_PROTECTION`.
    SUMMER: ClassVar[GradeScale[int]] = SUMMER_HEAT_PROTECTION

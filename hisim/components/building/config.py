"""Configuration dataclass for the Building component.

Holds ``BuildingConfig`` with its named default preset, its TABULA constructor and the sizing
facts it contributes to every other component of a scenario. The physics behind those facts is
``BuildingInformation`` in ``information.py``, which the contribution calls. It also declares the building's
preparation step, whose functions are in ``preparation.py``.
"""

# pylint: disable=cyclic-import
# (the only backward edges are runtime-local imports of Building and BuildingInformation;
# module import order is acyclic)

import math
from dataclasses import dataclass
from typing import ClassVar, Optional, Tuple

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.components.building import solar_gains
from hisim.components.building.preparation import SolarGainsStep
from hisim.config import (
    ComponentID,
    ConfigBase,
    FactContribution,
    OwnFields,
    Sizable,
    Size,
    SizingContext,
    SizingLaw,
    constructor,
    law,
    preset,
    sized_field,
)
from hisim.preparation.step import PreparationStep, PreparedKind


def _technical_room_location_of_the_tabula_row(ctx: SizingContext, own: OwnFields) -> lt.InstallationLocation:
    """Derive where the building's technical room is from the cellar code of its TABULA row.

    The law behind the ``technical_room_location`` field of :class:`BuildingConfig`: it reads the row the sibling
    field ``building_code`` names, takes its cellar code (``Code_CellarCond``) and maps it by
    :attr:`BuildingInformation.TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION`. For example, the row
    ``DE.N.SFH.09.Gen.ReEx.001.002`` (cellar code ``N``, an unheated cellar) gives an unheated space, and
    ``DE.N.SFH.11.Gen.ReEx.001.002`` (``-``, no cellar) the heated zone. The house's own row is the one source HiSim
    has about where its technical room is; a construction year would only guess it.

    Args:
        ctx: The sizing facts of the surrounding system; unused, the row is the building's own.
        own: The sibling fields of the configuration being resolved, for ``building_code``.

    Returns:
        The heated zone or an unheated space.

    Raises:
        ValueError: If no TABULA row has the building code, or its cellar code is unknown.
    """
    del ctx
    # Imported here because information.py imports this module; the call is long after both are loaded.
    from hisim.components.building.information import (  # pylint: disable=import-outside-toplevel
        BuildingInformation,
    )

    cellar_code = BuildingInformation.cellar_code_of(own.value_of("building_code"))
    return BuildingInformation.technical_room_location_of_cellar_code(cellar_code)


@dataclass_json
@dataclass
class BuildingConfig(ConfigBase):
    """Configuration of the Building class.

    The named default variant is :meth:`preset_german_single_family_home`, and any other
    building comes from :meth:`for_tabula_code`. The building is the *source* of the sizing
    facts every other component sizes against (see :attr:`SIZING_CONTRIBUTIONS`) and therefore
    has few sizable fields of its own: the outside design temperature it is computed against, which
    the weather provides, and the technical room's location, which its own TABULA row decides. Its presets are plain concrete
    archetypes, and a setup that deviates from one — a different TABULA code, an explicit envelope
    U-value, a measured maximum thermal demand — takes the preset and assigns the field.
    """

    MAIN_CLASS = "hisim.components.building.Building"

    #: How far above the heating set temperature the occupants stop airing in the heating season, in K. Assumed. At the
    #: set temperature itself the heating would replace what the windows let out.
    AIRING_ABOVE_HEATING_IN_KELVIN: ClassVar[float] = 1.0

    #: Sizing law of the technical room's location: :func:`_technical_room_location_of_the_tabula_row`, the cellar
    #: code of the row the sibling ``building_code`` names, mapped to the heated zone or an unheated space. Named as
    #: a ClassVar so that the field declaration reads as one line.
    TECHNICAL_ROOM_LOCATION_LAW: ClassVar[SizingLaw] = law(
        _technical_room_location_of_the_tabula_row,
        reads=(),
        fields=("building_code",),
        description=(
            'the cellar code (Code_CellarCond) of the TABULA row Self("building_code") names: N (an unheated cellar)'
            " gives unheated_space, C, P, -, NI and 0 give heated_zone"
        ),
    )

    component_id: ComponentID
    #: TABULA/EPISCOPE code selecting the archetype, e.g. "DE.N.SFH.05.Gen.ReEx.001.002".
    building_code: str
    #: TABULA thermal-mass class, one of "very light" … "very heavy".
    building_heat_capacity_class: str = "medium"
    #: Indoor air and thermal mass temperature at the start of the run, in °C. It only starts the run; it is not the
    #: temperature the occupants close the windows at (:attr:`window_closing_temperature_in_celsius`).
    initial_internal_temperature_in_celsius: float = 22.0
    #: The indoor air temperature the occupants air toward, in °C: once open, the windows stay open while the room would
    #: rise above it with shut windows, and in each step only for the share that brings the room to it, at most the
    #: whole step. In the heating season they stop at least 1 K above the heating set temperature. 22 °C is the
    #: default initial temperature, an estimate.
    window_closing_temperature_in_celsius: float = 22.0
    #: Heated floor area. Unset lets the Building derive it from the archetype, and the same
    #: holds for every measurement below it: unset means "take the TABULA row's value".
    absolute_conditioned_floor_area_in_m2: Optional[float] = None
    total_base_area_in_m2: Optional[float] = None
    number_of_apartments: Optional[float] = None
    max_thermal_building_demand_in_watt: Optional[float] = None
    floor_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    floor_area_in_m2: Optional[float] = None
    facade_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    facade_area_in_m2: Optional[float] = None
    roof_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    roof_area_in_m2: Optional[float] = None
    window_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    window_area_in_m2: Optional[float] = None
    door_u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    door_area_in_m2: Optional[float] = None
    #: Whether the occupants open the windows when the room is too warm and the outside is cooler, on every day of the
    #: year. Off, they never do. In a house with a cooling device they leave the windows shut on the days it may cool,
    #: outside the heating season. Side by side, the device would hold the room at the temperature above which the
    #: windows open, so one short step above it would air the room for hours, and the cooling would depend on the length
    #: of the timestep.
    enable_opening_windows: bool = False
    #: Whether the device that delivers the rooms' heat (``ThermalPowerDelivered``) also cools them: a heat distribution
    #: system with ``cooling_enabled``, a reversible air conditioner or heat pump. The connection does not tell, since a
    #: heat distribution system has the same one with and without cooling. A device that cools with this off and
    #: ``enable_opening_windows`` on stops the run. An air conditioner beside the heating needs no statement.
    heating_device_also_cools: bool = False
    #: Whether the building's theoretical thermal demand holds both set temperatures on every day: heated below the
    #: heating set temperature and cooled above the cooling one in every step, as ISO 13790 C.4 and ANSI/ASHRAE
    #: Standard 140 have it. Off, the heating season decides: heated only in it, cooled only outside it. On needs a
    #: heating set temperature at or below the cooling one in every step, the energy manager's raise included; a
    #: step above it stops the run. Scope: applies to the building's theoretical heating/cooling demand (ideal-load /
    #: ASHRAE 140 runs); hydronic and L1 space-heating controllers (such as ``HeatDistributionController``), the
    #: windows beside a cooling device and heating-season comfort KPIs still follow ``HeatingSeason``.
    both_set_points_every_step: bool = False
    #: CO2 footprint of investment in kg. Unset throughout the repository, which is what makes
    #: postprocessing look the building up in the cost database instead.
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years
    lifetime_in_years: Optional[float] = None
    # maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: Optional[float] = None
    # subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: Optional[float] = None

    #: Outside design temperature the heating load is computed against, sized from the weather
    #: by the sizing engine. The design condition belongs to the place the building stands in
    #: rather than to the building, so ``WeatherConfig`` states it and the building, the
    #: heat-distribution controller and the heat pump all read the one number (D-21).
    heating_reference_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS
    )

    #: Where the building's technical room is, the heated zone or an unheated space: the place where every device
    #: stands unless its own configuration names another one. Left ``AUTO`` by every preset, it is derived from the
    #: cellar code of the TABULA row (:data:`TECHNICAL_ROOM_LOCATION_LAW`); a file pins it for a house whose row says
    #: otherwise. It cannot be outdoors: a technical room is under the house's roof.
    technical_room_location: Sizable[lt.InstallationLocation] = sized_field(
        rule=TECHNICAL_ROOM_LOCATION_LAW,
        value_type=lt.InstallationLocation,
        note="the TABULA row's cellar code: an unheated cellar gives an unheated space, every other code the heated zone",
    )

    def __post_init__(self) -> None:
        """Refuse a technical room outdoors, a non-bool set-point switch or a non-finite window closing temperature.

        A technical room is under the house's roof, in the heated zone or in an unheated space; a device that stands
        outdoors says so in its own configuration. A non-finite closing temperature would make every comparison with the room
        false and silently disable airing, so it is refused at configuration construction.

        Raises:
            ValueError: If ``technical_room_location`` is ``OUTDOORS``, ``both_set_points_every_step`` is not a
                ``bool`` or ``window_closing_temperature_in_celsius`` is not finite.
        """
        if self.technical_room_location is lt.InstallationLocation.OUTDOORS:
            raise ValueError(
                f"The building {self.component_id.name!r} has technical_room_location 'outdoors', but a technical room "
                "is under the house's roof: pin 'heated_zone' or 'unheated_space', or name 'outdoors' on the device "
                "that stands outside."
            )
        if not isinstance(self.both_set_points_every_step, bool):
            raise ValueError(
                f"The building {self.component_id.name!r} has both_set_points_every_step="
                f"{self.both_set_points_every_step!r} ({type(self.both_set_points_every_step).__name__}), "
                "which must be a bool (True or False)."
            )
        if not math.isfinite(self.window_closing_temperature_in_celsius):
            raise ValueError(
                f"The building {self.component_id.name!r} has window_closing_temperature_in_celsius="
                f"{self.window_closing_temperature_in_celsius!r}, which must be a finite temperature in °C."
            )

    def aired_temperature_in_celsius(self, is_heating_season: bool, set_heating_temperature_in_celsius: float) -> float:
        """Return the room air temperature the occupants air down to in this step, in °C.

        It is the configured closing temperature, and in the heating season at least
        :attr:`AIRING_ABOVE_HEATING_IN_KELVIN` above the heating set temperature, so that airing never makes the heating
        run. For example, with a 22 °C closing temperature they air to 22 °C in a house heated to 20 °C, and to 25 °C in
        one heated to 24 °C.

        Args:
            is_heating_season: Whether this day belongs to the heating season.
            set_heating_temperature_in_celsius: The effective heating set temperature of this step, in °C.
        """
        if not is_heating_season:
            return self.window_closing_temperature_in_celsius
        return max(self.window_closing_temperature_in_celsius, set_heating_temperature_in_celsius + self.AIRING_ABOVE_HEATING_IN_KELVIN)

    @staticmethod
    def sizing_facts(config: "BuildingConfig", ctx: SizingContext) -> dict:
        """Contributes the building-scope facts every other component sizes against.

        Runs the TABULA/EPISCOPE lookup once, through :class:`BuildingInformation`, and
        snapshots the quantities derived from it — the heating load, the apartment count, the
        conditioned floor area and the roof area. The room set points belong to the L1 thermostat,
        not to the building. Doing it here rather than per consumer is what keeps the
        lookup to one run per resolution, and it needs no constructed component.

        The outside design temperature is not among them: it belongs to the place rather than to
        the building, so ``WeatherConfig`` contributes it and this class reads it (D-21).

        Args:
            config: this building configuration.
            ctx: the sizing context; unused, the building is the root of the fact graph.

        Returns:
            dict: the five facts named in :attr:`SIZING_CONTRIBUTIONS`.
        """
        del ctx
        # Imported here because information.py imports this module; the call is long after both
        # are loaded.
        from hisim.components.building.information import (  # pylint: disable=import-outside-toplevel
            BuildingInformation,
        )

        information = BuildingInformation(config=config)
        return {
            "heating_load_in_watt": information.max_thermal_building_demand_in_watt,
            "number_of_apartments": information.number_of_apartments,
            "conditioned_floor_area_in_m2": information.scaled_conditioned_floor_area_in_m2,
            "roof_area_in_m2": information.roof_area_in_m2,
            "technical_room_location": config.technical_room_location,
        }

    #: Sizing facts this config contributes to the scenario-wide fact pool: the building is the
    #: root of the envelope fact graph, and these five are what the heaters and meters size against.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(
            facts=(
                "heating_load_in_watt",
                "number_of_apartments",
                "conditioned_floor_area_in_m2",
                "roof_area_in_m2",
                "technical_room_location",
            ),
            compute=sizing_facts,
        ),
    )

    #: The building's one preparation step: the solar gains through its windows
    #: over the run's window, computed from the prepared weather, keyed by the producer's code and inputs and filed in
    #: the cache.
    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
        PreparationStep(
            kind=PreparedKind.BUILDING_SOLAR_GAIN_SERIES,
            reads=(PreparedKind.WEATHER_SERIES,),
            requests_of=SolarGainsStep.requests_of,
            produce_missing=SolarGainsStep.produce_missing,
            key_module=solar_gains,
        ),
    )

    @preset(note="TABULA/EPISCOPE German single-family reference house")
    @classmethod
    def preset_german_single_family_home(cls, name: str) -> "BuildingConfig":
        """The German single-family reference house, the repo's default building."""
        return cls.for_tabula_code(
            name,
            building_code="DE.N.SFH.05.Gen.ReEx.001.002",
            absolute_conditioned_floor_area_in_m2=121.2,
        )

    @constructor
    @classmethod
    def for_tabula_code(
        cls,
        name: str,
        building_code: str,
        number_of_apartments: Optional[float] = None,
        absolute_conditioned_floor_area_in_m2: Optional[float] = None,
        total_base_area_in_m2: Optional[float] = None,
        building_heat_capacity_class: str = "medium",
    ) -> "BuildingConfig":
        """Builds a building from a TABULA/EPISCOPE building code and its few free numbers.

        The building is parameterised by a *lookup* — the TABULA building-code space has
        hundreds of members — rather than by a handful of variants, which is why it is a
        named constructor and not a preset per code: a preset name is wire format forever,
        and minting hundreds of them would freeze an arbitrary subset of the catalogue into
        the file format. Everything the code decides — every envelope U-value and area — keeps
        its unset default, so the Building derives it from the archetype.

        Args:
            name: Instance name of the building component; its ``ComponentID`` is built
                from it.
            building_code: TABULA/EPISCOPE code selecting the archetype, e.g.
                ``"DE.N.SFH.05.Gen.ReEx.001.002"``.
            number_of_apartments: Dwelling units in the building; ``None`` lets the
                Building derive it from the archetype.
            absolute_conditioned_floor_area_in_m2: Heated floor area; ``None`` lets the
                Building derive it from the archetype.
            total_base_area_in_m2: Footprint area, an alternative to the floor area for
                scaling the archetype; ``None`` unless the caller measured it.
            building_heat_capacity_class: TABULA thermal-mass class, one of ``"very light"``
                … ``"very heavy"``.

        Returns:
            A fresh, fully populated configuration; nothing about it is shared with any
            other instance.
        """
        return cls(
            component_id=ComponentID(name=name),
            building_code=building_code,
            building_heat_capacity_class=building_heat_capacity_class,
            absolute_conditioned_floor_area_in_m2=absolute_conditioned_floor_area_in_m2,
            total_base_area_in_m2=total_base_area_in_m2,
            number_of_apartments=number_of_apartments,
        )

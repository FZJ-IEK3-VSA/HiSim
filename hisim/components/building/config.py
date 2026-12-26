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
from typing import Any, ClassVar, Dict, Optional, Tuple

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.components.building import solar_gains
from hisim.components.building.preparation import SolarGainsStep
from hisim.config import ComponentID, ConfigBase, FactContribution, OwnFields, Sizable, Size, SizingContext, SizingLaw, concrete, constructor, law, preset, sized_field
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
    from hisim.components.building.information import BuildingInformation  # pylint: disable=import-outside-toplevel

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

    #: Sizing law of the technical room's location: :func:`_technical_room_location_of_the_tabula_row`, the cellar
    #: code of the row the sibling ``building_code`` names, mapped to the heated zone or an unheated space. Named as
    #: a ClassVar so that the field declaration reads as one line.
    TECHNICAL_ROOM_LOCATION_LAW: ClassVar[SizingLaw] = law(
        _technical_room_location_of_the_tabula_row,
        reads=(),
        fields=("building_code",),
        description=(
            "the cellar code (Code_CellarCond) of the TABULA row building_code names: N (an unheated cellar)"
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
    #: whole step. 22 °C is the default initial temperature, an estimate.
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
    #: Whether the occupants open the windows against heat outside the heating season. Off in a house with a cooling
    #: device, whose occupants keep the windows shut; a building that is cooled with it on stops the run. Side by side,
    #: the device holds the room at the temperature above which the windows open, so one short step above it would air
    #: the room for hours, and the cooling would depend on the length of the timestep.
    enable_opening_windows: bool = False
    #: Whether the building's theoretical thermal demand holds both set temperatures on every day: heated below the
    #: heating set temperature and cooled above the cooling one in every step, as ISO 13790 C.4 and ANSI/ASHRAE
    #: Standard 140 have it. Off, the heating season decides: heated only in it, cooled only outside it. On needs a
    #: heating set temperature at or below the cooling one in every step, the energy manager's raise included; a
    #: step above it stops the run. Scope: applies to the building's theoretical heating/cooling demand (ideal-load /
    #: ASHRAE 140 runs); hydronic and L1 space-heating controllers (such as ``HeatDistributionController``), window
    #: opening and heating-season comfort KPIs still follow ``HeatingSeason``.
    both_set_points_every_step: bool = False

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
        outdoors says so in its own configuration. A non-finite closing temperature would make the chained opening
        comparison false and silently disable airing, so it is refused at configuration construction.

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
        from hisim.components.building.information import BuildingInformation  # pylint: disable=import-outside-toplevel

        information = BuildingInformation(config=config)
        return {
            "heating_load_in_watt": information.max_thermal_building_demand_in_watt,
            "number_of_apartments": information.number_of_apartments,
            "conditioned_floor_area_in_m2": information.scaled_conditioned_floor_area_in_m2,
            "roof_area_in_m2": information.roof_area_in_m2,
            "technical_room_location": config.technical_room_location,
        }

    def sizing_context(self) -> SizingContext:
        """Derives the building-scope facts from this building configuration.

        Runs the TABULA/EPISCOPE lookup (:class:`BuildingInformation`) exactly once and
        snapshots the derived quantities, so no sizing law ever triggers hidden file I/O
        and no setup recomputes the heating load per component.

        The outside design temperature is not among the facts returned: it is a property of
        the place and ``WeatherConfig`` contributes it, the building itself being one of its
        readers (D-21). Neither is the heating set point: the room thermostat contributes it,
        so a config that reads it sizes from the thermostat rather than from the building.
        A caller that needs a fact the seed omits adds it with :meth:`SizingContext.with_facts`.

        Returns:
            SizingContext: A context with the building-derived facts filled in.
        """
        # Imported here because information.py imports this module; the call is long after both
        # are loaded.
        from hisim.components.building.information import BuildingInformation  # pylint: disable=import-outside-toplevel

        information = BuildingInformation(config=self)
        return SizingContext(
            heating_load_in_watt=information.max_thermal_building_demand_in_watt,
            number_of_apartments=information.number_of_apartments,
            conditioned_floor_area_in_m2=information.scaled_conditioned_floor_area_in_m2,
        )

    #: BuildingConfig fields consulted when computing ``heating_load_in_watt`` from the envelope
    #: (whenever ``max_thermal_building_demand_in_watt`` is not explicitly pinned). Fields left
    #: ``None`` fell back to the TABULA row selected by ``building_code``.
    HEATING_LOAD_ENVELOPE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "building_code",
        "absolute_conditioned_floor_area_in_m2",
        "total_base_area_in_m2",
        "floor_u_value_in_watt_per_m2_per_kelvin",
        "floor_area_in_m2",
        "facade_u_value_in_watt_per_m2_per_kelvin",
        "facade_area_in_m2",
        "roof_u_value_in_watt_per_m2_per_kelvin",
        "roof_area_in_m2",
        "window_u_value_in_watt_per_m2_per_kelvin",
        "window_area_in_m2",
        "door_u_value_in_watt_per_m2_per_kelvin",
        "door_area_in_m2",
        "heating_reference_temperature_in_celsius",
    )

    @staticmethod
    def sizing_provenance(config: "BuildingConfig", ctx: SizingContext) -> Dict[str, Tuple[Tuple[str, Any], ...]]:
        """Returns 1-step config-field provenance for every fact in :attr:`SIZING_CONTRIBUTIONS`.

        For ``heating_load_in_watt``: a pinned ``max_thermal_building_demand_in_watt`` is the
        sole input; otherwise every envelope U-value/area field, floor/base area, ``building_code``
        and the resolved ``heating_reference_temperature_in_celsius`` are reported (with ``None``
        where the TABULA row supplied the default). ``technical_room_location`` is a verbatim
        pass-through of the config field of the same name.
        """
        del ctx
        if config.max_thermal_building_demand_in_watt is not None:
            heating_load_inputs: Tuple[Tuple[str, Any], ...] = (
                ("max_thermal_building_demand_in_watt", config.max_thermal_building_demand_in_watt),
            )
        else:
            heating_load_inputs = tuple(
                (
                    field_name,
                    concrete(getattr(config, field_name))
                    if field_name == "heating_reference_temperature_in_celsius"
                    else getattr(config, field_name),
                )
                for field_name in BuildingConfig.HEATING_LOAD_ENVELOPE_FIELDS
            )
        return {
            "heating_load_in_watt": heating_load_inputs,
            "number_of_apartments": (
                ("building_code", config.building_code),
                ("number_of_apartments", config.number_of_apartments),
                ("absolute_conditioned_floor_area_in_m2", config.absolute_conditioned_floor_area_in_m2),
                ("total_base_area_in_m2", config.total_base_area_in_m2),
            ),
            "conditioned_floor_area_in_m2": (
                ("building_code", config.building_code),
                ("absolute_conditioned_floor_area_in_m2", config.absolute_conditioned_floor_area_in_m2),
                ("total_base_area_in_m2", config.total_base_area_in_m2),
            ),
            "roof_area_in_m2": (
                ("building_code", config.building_code),
                ("roof_area_in_m2", config.roof_area_in_m2),
                ("absolute_conditioned_floor_area_in_m2", config.absolute_conditioned_floor_area_in_m2),
                ("total_base_area_in_m2", config.total_base_area_in_m2),
            ),
            "technical_room_location": (("technical_room_location", config.technical_room_location),),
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
            provenance=sizing_provenance,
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

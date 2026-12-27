"""Configuration dataclass for the Building component.

Holds ``BuildingConfig`` with its named default preset, its TABULA and its explicit constructor and the sizing facts it
contributes to every other component of a scenario. The physics behind those facts is ``BuildingModelParameters`` in
``model_parameters.py``, which the contribution calls. It also declares the building's preparation step, whose functions
are in ``preparation.py``.
"""

import math
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Dict, Optional, Tuple

from dataclasses_json import config as json_config, dataclass_json

from hisim import loadtypes as lt
from hisim.components.building import solar_gains
from hisim.components.building.description import BuildingDescription, require_a_number_in_range, require_a_number_or_none
from hisim.components.building.envelope import EnvelopeRadiationParameters
from hisim.components.building.model_parameters import BuildingModelParameters
from hisim.components.building.preparation import SolarGainsStep
from hisim.components.building.tabula_derivation import HeatCapacityClass, TabulaBuildingDerivation
from hisim.components.building.tabula_facts import TabulaBuildingFacts
from hisim.config import ComponentID, ConfigBase, FactContribution, OwnFields, Sizable, Size, SizingContext, SizingLaw, concrete, constructor, law, preset, sized_field
from hisim.preparation.step import PreparationStep, PreparedKind


def _technical_room_location_of_the_tabula_row(ctx: SizingContext, own: OwnFields) -> lt.InstallationLocation:
    """Derive where the building's technical room is from the cellar code of its TABULA row.

    The law behind the ``technical_room_location`` field of :class:`BuildingConfig`: it reads the row the sibling
    field ``building_code`` names, takes its cellar code (``Code_CellarCond``) and maps it by
    :attr:`TabulaBuildingDerivation.TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION`. For example, the row
    ``DE.N.SFH.09.Gen.ReEx.001.002`` (cellar code ``N``, an unheated cellar) gives an unheated space, and
    ``DE.N.SFH.11.Gen.ReEx.001.002`` (``-``, no cellar) the heated zone. The house's own row is the one source HiSim
    has about where its technical room is; a construction year would only guess it.

    Args:
        ctx: The sizing facts of the surrounding system; unused, the row is the building's own.
        own: The sibling fields of the configuration being resolved, for ``building_code``.

    Returns:
        The heated zone or an unheated space.

    Raises:
        ValueError: If the building is explicit and so has no row, no TABULA row has the building code, or its
            cellar code is unknown.
    """
    del ctx
    building_code = own.value_of("building_code")
    if building_code is None:
        raise ValueError(
            "An explicit building has no TABULA row to derive its technical room from: pin technical_room_location to "
            "'heated_zone' or 'unheated_space'."
        )
    cellar_code = TabulaBuildingDerivation.cellar_code_of(building_code)
    return TabulaBuildingDerivation.technical_room_location_of_cellar_code(cellar_code)


@dataclass_json
@dataclass
class BuildingConfig(ConfigBase):
    """Configuration of the Building class.

    The named default variant is :meth:`preset_german_single_family_home`, any other TABULA
    building comes from :meth:`for_tabula_code` and an explicit building, stated in full by its
    ``description``, from :meth:`for_description`. The building is the *source* of the sizing
    facts every other component sizes against (see :attr:`SIZING_CONTRIBUTIONS`) and therefore
    has few sizable fields of its own: the outside design temperature it is computed against, which
    the weather provides, and the technical room's location, which its own TABULA row decides. Its presets are plain concrete
    archetypes, and a setup that deviates from one — a different TABULA code, an explicit envelope
    U-value, a measured maximum thermal demand — takes the preset and assigns the field.
    """

    MAIN_CLASS = "hisim.components.building.Building"

    #: How far above the highest heating set temperature of the season the occupants stop airing in the heating season, in K.
    #: Assumed. At the set temperature itself the heating would replace what the windows let out.
    AIRING_ABOVE_HEATING_IN_KELVIN: ClassVar[float] = 1.0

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

    #: The fields of the TABULA building specification that adjust the row: set only beside a ``building_code``.
    TABULA_OVERRIDE_FIELDS: ClassVar[Tuple[str, ...]] = TabulaBuildingDerivation.OVERRIDE_FIELDS

    component_id: ComponentID
    #: TABULA/EPISCOPE code selecting the archetype, e.g. "DE.N.SFH.05.Gen.ReEx.001.002"; ``None`` for an explicit
    #: building. Exactly one of ``building_code`` and ``description`` is set.
    building_code: Optional[str] = None
    #: The building stated in full, an explicit building specification; ``None`` for a TABULA building. It is read by its
    #: own ``from_dict``, which refuses a value of the wrong type instead of converting it.
    description: Optional[BuildingDescription] = field(default=None, metadata=json_config(decoder=BuildingDescription.from_dict))  # type: ignore[attr-defined]  # dataclass_json adds it
    #: TABULA thermal-mass class, one of "very light" … "very heavy"; mandatory with a ``building_code`` and ``None``
    #: beside a ``description``, which states the thermal capacity and the effective mass area itself.
    building_heat_capacity_class: Optional[str] = None
    #: Indoor air and thermal mass temperature at the start of the run, in °C. It only starts the run; it is not the
    #: temperature the occupants close the windows at (:attr:`window_closing_temperature_in_celsius`).
    initial_internal_temperature_in_celsius: float = 22.0
    #: The indoor air temperature the occupants air toward, in °C: once open, the windows stay open while the room would
    #: rise above it with shut windows, and in each step only for the share that brings the room to it, at most the
    #: whole step. In the heating season they stop at least 1 K above the highest heating set temperature of the season. 22 °C is the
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
    #: system with ``cooling_enabled`` or a reversible heat pump. The connection does not tell, since a
    #: heat distribution system has the same one with and without cooling. A device that cools with this off and
    #: ``enable_opening_windows`` on stops the run. A device on the building's channel for cooling the room air needs no statement.
    heating_device_also_cools: bool = False
    #: Whether the building's theoretical thermal demand holds both set temperatures on every day: heated below the
    #: heating set temperature and cooled above the cooling one in every step, as ISO 13790 C.4 and ANSI/ASHRAE
    #: Standard 140 have it. Off, the heating season decides: heated only in it, cooled only outside it. On needs a
    #: heating set temperature at or below the cooling one in every step, the energy manager's raise included; a
    #: step above it stops the run. Scope: applies to the building's theoretical heating/cooling demand (ideal-load /
    #: ASHRAE 140 runs); hydronic and L1 space-heating controllers (such as ``HeatDistributionController``), the
    #: windows beside a cooling device and heating-season comfort KPIs still follow ``HeatingSeason``.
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

    # The four values the absorbed radiation and the sky term of ISO 13790 11.3 compute with, on a TABULA and an explicit
    # building alike; each is a default a stated value replaces.
    #: The solar absorptance α of every wall and roof surface that states none, from 0 to 1; 0 switches the absorbed
    #: radiation of those surfaces off, and a surface that states its own α keeps it.
    opaque_solar_absorptance: float = EnvelopeRadiationParameters.opaque_solar_absorptance
    #: The difference Δθ_er between the outdoor air and the apparent sky temperature, in K; 0 switches the sky term off.
    sky_temperature_difference_in_kelvin: float = EnvelopeRadiationParameters.sky_temperature_difference_in_kelvin
    #: The external surface resistance R_se, in m²K/W; R_se · U is the share of the absorbed radiation and of the
    #: radiation to the sky that reaches the inside, so 0 switches both terms off.
    external_surface_resistance_in_m2_kelvin_per_watt: float = EnvelopeRadiationParameters.external_surface_resistance_in_m2_kelvin_per_watt
    #: The external radiative heat transfer coefficient h_r, in W/(m²K).
    external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = (
        EnvelopeRadiationParameters.external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin
    )

    def __post_init__(self) -> None:
        """Refuse a building that is not exactly one of TABULA or explicit, and a field whose value cannot be used.

        A TABULA building names its code, its heat capacity class and possibly overrides of the row; an explicit
        building states its description and nothing of a row. A technical room is under the house's roof, in the
        heated zone or in an unheated space; a device that stands outdoors says so in its own configuration. A
        non-finite closing temperature would silently keep the windows shut or give a meaningless open share, so it is
        refused at configuration construction.

        Raises:
            TypeError: If the description is no :class:`BuildingDescription`, for example a dictionary, or one of the
                four radiation values is not a number.
            ValueError: If both or neither of ``building_code`` and ``description`` are set, a field of the TABULA
                building specification is set beside a description, the description contradicts itself
                (:meth:`BuildingDescription.refuse_contradictions`), the heat capacity class beside a code is not
                one of the five, the apartment override is not a whole number, ``technical_room_location`` is
                ``OUTDOORS``, ``both_set_points_every_step`` is not a ``bool``,
                ``window_closing_temperature_in_celsius`` is not finite, or one of the four radiation values is not
                finite or out of its range (:attr:`EnvelopeRadiationParameters.RANGES`).
        """
        name = self.component_id.name
        if (self.building_code is None) == (self.description is None):
            raise ValueError(
                f"The building {name!r} must state exactly one of building_code (a TABULA building) and description "
                f"(an explicit building), not {'both' if self.description is not None else 'neither'}."
            )
        if self.description is not None:
            if not isinstance(self.description, BuildingDescription):
                raise TypeError(
                    f"The building {name!r} has a description of type {type(self.description).__name__}, which must be a "
                    "BuildingDescription; BuildingDescription.from_dict builds one from a dictionary."
                )
            stated = [name_of_field for name_of_field in ("building_heat_capacity_class", *self.TABULA_OVERRIDE_FIELDS) if getattr(self, name_of_field) is not None]
            if stated:
                raise ValueError(
                    f"The building {name!r} states a description and also {', '.join(stated)}, which adjust a TABULA row: an "
                    "explicit building has none, so remove them."
                )
            self.description.refuse_contradictions(building=name)
        else:
            classes = tuple(each.value for each in HeatCapacityClass)
            if self.building_heat_capacity_class not in classes:
                raise ValueError(
                    f"The building {name!r} has building_heat_capacity_class {self.building_heat_capacity_class!r}, but a "
                    f"TABULA building needs one of {', '.join(repr(each) for each in classes)}."
                )
            apartments = self.number_of_apartments
            require_a_number_or_none(type(self).__name__, "number_of_apartments", apartments)
            if apartments is not None and apartments % 1 != 0:
                raise ValueError(f"The building {name!r} has number_of_apartments {apartments!r}, which must be a whole number.")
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
        for field_name, allowed in EnvelopeRadiationParameters.RANGES.items():
            value = getattr(self, field_name)
            require_a_number_in_range(f"BuildingConfig of {name!r}", field_name, value, allowed)
            # as a float, because a record writes 11 and 11.0 differently
            setattr(self, field_name, float(value))

    def envelope_radiation_parameters(self) -> EnvelopeRadiationParameters:
        """Return the four values the absorbed radiation and the sky term of this building compute with."""
        return EnvelopeRadiationParameters(**{field_name: getattr(self, field_name) for field_name in EnvelopeRadiationParameters.RANGES})

    def aired_temperature_in_celsius(self, is_heating_season: bool, heated_up_to_in_celsius: float) -> float:
        """Return the room air temperature the occupants air down to in this step, in °C.

        It is the configured closing temperature, and in the heating season at least
        :attr:`AIRING_ABOVE_HEATING_IN_KELVIN` above the temperature the house is heated up to, so that airing never makes
        the heating run and leaves the heat an energy manager stored in the house. For example, with a 22 °C closing
        temperature they air to 22 °C in a house heated to 20 °C, and to 25 °C in one heated to 24 °C.

        Args:
            is_heating_season: Whether this day belongs to the heating season.
            heated_up_to_in_celsius: The temperature the house is heated up to, in °C
                (:meth:`~hisim.components.building.state.BuildingState.heated_up_to_in_celsius`).
        """
        if not is_heating_season:
            return self.window_closing_temperature_in_celsius
        return max(self.window_closing_temperature_in_celsius, heated_up_to_in_celsius + self.AIRING_ABOVE_HEATING_IN_KELVIN)

    def model_parameters(self) -> BuildingModelParameters:
        """Derive the building description if needed and compute its :class:`BuildingModelParameters`.

        An explicit building passes its :attr:`description` directly with ``tabula_facts=None``; a TABULA building
        derives its description and :class:`TabulaBuildingFacts` through :meth:`TabulaBuildingDerivation.derive`
        first. The outside design temperature is resolved before derivation so an unsized configuration fails
        immediately.
        """
        heating_reference_temperature_in_celsius = concrete(self.heating_reference_temperature_in_celsius)
        if self.description is not None:
            description: BuildingDescription = self.description
            tabula_facts: Optional[TabulaBuildingFacts] = None
        else:
            description, tabula_facts = TabulaBuildingDerivation.derive(self)
        return BuildingModelParameters(
            description=description,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            max_thermal_building_demand_in_watt=self.max_thermal_building_demand_in_watt,
            envelope_radiation_parameters=self.envelope_radiation_parameters(),
            tabula_facts=tabula_facts,
        )

    @staticmethod
    def sizing_facts(config: "BuildingConfig", ctx: SizingContext) -> dict:
        """Contributes the building-scope facts every other component sizes against.

        Runs the TABULA/EPISCOPE lookup once, through :meth:`model_parameters`, and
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
        information = config.model_parameters()
        return {
            "heating_load_in_watt": information.max_thermal_building_demand_in_watt,
            "number_of_apartments": information.number_of_apartments,
            "conditioned_floor_area_in_m2": information.scaled_conditioned_floor_area_in_m2,
            "roof_area_in_m2": information.roof_area_in_m2,
            "technical_room_location": config.technical_room_location,
        }

    def sizing_context(self) -> SizingContext:
        """Derives the building-scope facts from this building configuration.

        Runs the TABULA/EPISCOPE lookup (:meth:`model_parameters`) exactly once and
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
        information = self.model_parameters()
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

    #: The building's one preparation step: the solar gains through its windows, walls and roof
    #: over the run's window, computed from the prepared weather, keyed by the producer's code and inputs and filed in
    #: the cache.
    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
        PreparationStep(
            kind=PreparedKind.BUILDING_SOLAR_GAIN_SERIES,
            reads=(PreparedKind.WEATHER_SERIES,),
            requests_of=SolarGainsStep.requests_of,
            produce_missing=SolarGainsStep.produce_missing,
            key_module=solar_gains,
            read_entry=SolarGainsStep.read_entry,
            write_entry=SolarGainsStep.write_entry,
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

    @constructor(note="a building stated in full by its own description; no TABULA row")
    @classmethod
    def for_description(
        cls,
        name: str,
        description: BuildingDescription,
        technical_room_location: lt.InstallationLocation,
        initial_internal_temperature_in_celsius: float = 22.0,
        enable_opening_windows: bool = False,
    ) -> "BuildingConfig":
        """Builds an explicit building: every quantity of the model parameters comes from ``description``.

        An explicit building has no TABULA row, so it states where its technical room is; every field of the
        TABULA building specification stays unset.

        Args:
            name: Instance name of the building component; its ``ComponentID`` is built from it.
            description: The building stated in full, its ``source`` naming where the numbers come from.
            technical_room_location: ``heated_zone`` or ``unheated_space``.
            initial_internal_temperature_in_celsius: Indoor air temperature at the start of the run.
            enable_opening_windows: Whether the occupants open windows when it is too warm inside.

        Returns:
            A fresh configuration of an explicit building.
        """
        return cls(
            component_id=ComponentID(name=name),
            description=description,
            technical_room_location=technical_room_location,
            initial_internal_temperature_in_celsius=initial_internal_temperature_in_celsius,
            enable_opening_windows=enable_opening_windows,
        )

    def record_view(self) -> "BuildingConfig":
        """Return the configuration a realized record states: a TABULA building as its description.

        The description is the one the TABULA building derivation returns, its ``source`` naming the code, the class
        and the overrides; the fields of the TABULA building specification become ``None``. A record states facts,
        and a code is a lookup a later catalogue could answer differently. An explicit building is stated as it is.
        """
        if self.description is not None:
            return self
        unset: Dict[str, Any] = dict.fromkeys(("building_code", "building_heat_capacity_class", *self.TABULA_OVERRIDE_FIELDS))
        return replace(self, description=TabulaBuildingDerivation(self).description, **unset)

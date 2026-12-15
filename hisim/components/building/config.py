"""Configuration dataclass for the Building component.

Holds ``BuildingConfig`` with its named default preset, its TABULA and its explicit constructor and
the sizing facts it contributes to every other component of a scenario. The physics behind those
facts is ``BuildingModelParameters`` in ``model_parameters.py``, which the contribution calls.
"""

# pylint: disable=cyclic-import
# (the only backward edges are runtime-local imports of Building, BuildingModelParameters and
# TabulaBuildingDerivation; module import order is acyclic)

from dataclasses import dataclass, replace
from typing import Any, ClassVar, Dict, Optional, Tuple

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.components.building.description import BuildingDescription, require_a_number_in_range
from hisim.components.building.envelope import EnvelopeRadiationParameters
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


def _technical_room_location_of_the_tabula_row(ctx: SizingContext, own: OwnFields) -> lt.InstallationLocation:
    """Derive where the building's technical room is from the cellar code of its TABULA row.

    The law behind the ``technical_room_location`` field of :class:`BuildingConfig`: it reads the row the sibling
    field ``building_code`` names, takes its cellar code (``Code_CellarCond``) and maps it by
    :attr:`BuildingModelParameters.TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION`. For example, the row
    ``DE.N.SFH.09.Gen.ReEx.001.002`` (cellar code ``N``, an unheated cellar) gives an unheated space, and
    ``DE.N.SFH.11.Gen.ReEx.001.002`` (``-``, no cellar) the heated zone. The house's own row is the one source HiSim
    has about where its technical room is; a construction year would only guess it.

    Args:
        ctx: The sizing facts of the surrounding system; unused, the row is the building's own.
        own: The sibling fields of the configuration being resolved, for ``building_code``.

    Returns:
        The heated zone or an unheated space.

    Raises:
        ValueError: If the building is explicit and so has no row (R6), no TABULA row has the building code, or its
            cellar code is unknown.
    """
    del ctx
    building_code = own.value_of("building_code")
    if building_code is None:
        raise ValueError(
            "An explicit building has no TABULA row to derive its technical room from: pin technical_room_location to "
            "'heated_zone' or 'unheated_space'."
        )
    # Imported here because model_parameters.py imports this module; the call is long after both are loaded.
    from hisim.components.building.model_parameters import (  # pylint: disable=import-outside-toplevel
        BuildingModelParameters,
    )

    cellar_code = BuildingModelParameters.cellar_code_of(building_code)
    return BuildingModelParameters.technical_room_location_of_cellar_code(cellar_code)


@dataclass_json
@dataclass
class BuildingConfig(ConfigBase):
    """Configuration of the Building class.

    The named default variant is :meth:`preset_german_single_family_home`, any other TABULA
    building comes from :meth:`for_tabula_code` and an explicit building, stated in full by its
    ``description``, from :meth:`for_description`. The building is the *source* of the sizing
    facts every other component sizes against (see :attr:`SIZING_CONTRIBUTIONS`) and therefore
    has few sizable fields of its own: the two the weather provides — the identity of the
    weather it is computed with and the outside design temperature it is computed against — and
    the technical room's location, which its own TABULA row decides. Its presets are plain concrete
    archetypes, and a setup that deviates from one — a different TABULA code, an explicit envelope
    U-value, a measured maximum thermal demand — takes the preset and assigns the field.
    """

    MAIN_CLASS = "hisim.components.building.building.Building"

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

    #: The fields of the TABULA building specification that adjust the row: set only beside a ``building_code`` (R2).
    TABULA_OVERRIDE_FIELDS: ClassVar[Tuple[str, ...]] = (
        "absolute_conditioned_floor_area_in_m2",
        "total_base_area_in_m2",
        "number_of_apartments",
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
    )

    component_id: ComponentID
    #: TABULA/EPISCOPE code selecting the archetype, e.g. "DE.N.SFH.05.Gen.ReEx.001.002"; ``None`` for an explicit
    #: building. Exactly one of ``building_code`` and ``description`` is set (R1).
    building_code: Optional[str] = None
    #: The building stated in full, an explicit building specification; ``None`` for a TABULA building.
    description: Optional[BuildingDescription] = None
    #: TABULA thermal-mass class, one of "very light" … "very heavy"; mandatory with a ``building_code`` (R3) and
    #: ``None`` beside a ``description``, which states C_m and A_m itself (R2).
    building_heat_capacity_class: Optional[str] = None
    initial_internal_temperature_in_celsius: float = 22.0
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
    enable_opening_windows: bool = False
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
    #: heat-distribution controller and the hplib heat pump all read the one number (D-21).
    heating_reference_temperature_in_celsius: Sizable[float] = sized_field(
        rule=Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS
    )

    #: The weather this building is computed with, as ``WeatherConfig.identity()`` spells it,
    #: sized from the weather by the sizing engine. It is not cache-key material -- the
    #: solar-gains series are keyed by their producer, under the weather's own artifact key --
    #: but it is sizing wire format, spelled out in every recorded twin and in the schema.
    weather_identity: Sizable[str] = sized_field(rule=Size.WEATHER_IDENTITY, value_type=str)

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
    # building alike; each is a default a stated value replaces (D2, D13 of roadmap/opaque_solar_and_sky_radiation_spec.md).
    #: The solar absorptance α of every wall and roof surface that states none, from 0 to 1; 0 switches the absorbed
    #: radiation off.
    opaque_solar_absorptance: float = EnvelopeRadiationParameters.opaque_solar_absorptance
    #: The difference Δθ_er between the outdoor air and the apparent sky temperature, in K; 0 switches the sky term off.
    sky_temperature_difference_in_kelvin: float = EnvelopeRadiationParameters.sky_temperature_difference_in_kelvin
    #: The external surface resistance R_se, in m²K/W; R_se · U is the share of the absorbed radiation and of the
    #: radiation to the sky that reaches the inside.
    external_surface_resistance_in_m2_kelvin_per_watt: float = EnvelopeRadiationParameters.external_surface_resistance_in_m2_kelvin_per_watt
    #: The external radiative heat transfer coefficient h_r, in W/(m²K).
    external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin: float = (
        EnvelopeRadiationParameters.external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin
    )

    def __post_init__(self) -> None:
        """Refuse a building that is not exactly one of TABULA or explicit, a technical room outdoors and a radiation value out of range.

        A TABULA building names its code, its heat capacity class and possibly overrides of the row; an explicit
        building states its description and nothing of a row. A technical room is under the house's roof, in the
        heated zone or in an unheated space; a device that stands outdoors says so in its own configuration.

        Raises:
            ValueError: If both or neither of ``building_code`` and ``description`` are set (R1), a field of the TABULA
                building specification is set beside a description (R2), the heat capacity class beside a code is not
                one of the five, or the apartment override is not a whole number (R3), ``technical_room_location``
                is ``OUTDOORS``, or one of the four radiation values is not finite and in its range (D2).
            TypeError: If one of the four radiation values is not a number.
        """
        name = self.component_id.name
        if (self.building_code is None) == (self.description is None):
            raise ValueError(
                f"The building {name!r} must state exactly one of building_code (a TABULA building) and description "
                f"(an explicit building), not {'both' if self.description is not None else 'neither'}."
            )
        if self.description is not None:
            stated = [field for field in ("building_heat_capacity_class", *self.TABULA_OVERRIDE_FIELDS) if getattr(self, field) is not None]
            if stated:
                raise ValueError(
                    f"The building {name!r} states a description and also {', '.join(stated)}, which adjust a TABULA row: an "
                    "explicit building has none, so remove them."
                )
        else:
            # Imported here because tabula_derivation.py imports this module; the call is long after both are loaded.
            from hisim.components.building.tabula_derivation import (  # pylint: disable=import-outside-toplevel
                TabulaBuildingDerivation,
            )

            classes = tuple(TabulaBuildingDerivation.BUILDING_HEAT_CAPACITY_CLASS_F_A)
            if self.building_heat_capacity_class not in classes:
                raise ValueError(
                    f"The building {name!r} has building_heat_capacity_class {self.building_heat_capacity_class!r}, but a "
                    f"TABULA building needs one of {', '.join(repr(each) for each in classes)}."
                )
            apartments = self.number_of_apartments
            if apartments is not None and not float(apartments).is_integer():
                raise ValueError(f"The building {name!r} has number_of_apartments {apartments!r}, which must be a whole number.")
        if self.technical_room_location is lt.InstallationLocation.OUTDOORS:
            raise ValueError(
                f"The building {self.component_id.name!r} has technical_room_location 'outdoors', but a technical room "
                "is under the house's roof: pin 'heated_zone' or 'unheated_space', or name 'outdoors' on the device "
                "that stands outside."
            )
        for field_name, allowed in EnvelopeRadiationParameters.RANGES.items():
            require_a_number_in_range(f"BuildingConfig of {name!r}", field_name, getattr(self, field_name), allowed)

    def envelope_radiation_parameters(self) -> EnvelopeRadiationParameters:
        """Return the four values the absorbed radiation and the sky term of this building compute with."""
        return EnvelopeRadiationParameters(
            opaque_solar_absorptance=self.opaque_solar_absorptance,
            sky_temperature_difference_in_kelvin=self.sky_temperature_difference_in_kelvin,
            external_surface_resistance_in_m2_kelvin_per_watt=self.external_surface_resistance_in_m2_kelvin_per_watt,
            external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin=(
                self.external_radiative_heat_transfer_coefficient_in_watt_per_m2_per_kelvin
            ),
        )

    @staticmethod
    def sizing_facts(config: "BuildingConfig", ctx: SizingContext) -> dict:
        """Contributes the building-scope facts every other component sizes against.

        Runs the TABULA/EPISCOPE lookup once, through :class:`BuildingModelParameters`, and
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
        # Imported here because model_parameters.py imports this module; the call is long after both
        # are loaded.
        from hisim.components.building.model_parameters import (  # pylint: disable=import-outside-toplevel
            BuildingModelParameters,
        )

        information = BuildingModelParameters(config=config)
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

        An explicit building has no TABULA row, so it states where its technical room is (R6); every field of the
        TABULA building specification stays unset (R2).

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
        """Return the configuration a realized record states: a TABULA building as its description (D15, §4.8).

        The description is the one the TABULA building derivation returns, its ``source`` naming the code, the class
        and the overrides; the fields of the TABULA building specification become ``None``. A record states facts,
        and a code is a lookup a later catalogue could answer differently. An explicit building is stated as it is.
        """
        if self.description is not None:
            return self
        unset: Dict[str, Any] = {field: None for field in ("building_code", "building_heat_capacity_class", *self.TABULA_OVERRIDE_FIELDS)}
        return replace(self, description=BuildingDescription.from_tabula(self), **unset)

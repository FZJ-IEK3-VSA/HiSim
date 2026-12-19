"""The calculation request: what a valid one is, and the typed view the rest of the layer reads.

One request is one home inventory plus one package of catalogue measures, in schema version 2: a
thin wrapper around the RenoVisor contract (``specs/calculation-request.md`` of renovisorissues,
revision of 2026-12-04). This module is the only place that decides whether a document is one. It
answers in four steps, and reports every problem of every step it runs rather than the first::

    request = Request.parse(document)        # raises RequestError with every problem at once
    request.house.heating.type_of_system     # HeatGenerator.CONVENTIONAL_GAS_HEATING

1. **The wrapper** is validated against the vendored ``calculation-request.schema.json`` itself,
   through ``jsonschema``'s Draft 2020-12 validator; a body whose ``schema_version`` is not 2 is
   refused with that one problem (``schema_version.unsupported``), so a v1 body reads as what it
   is. Then the ``contract`` block is compared with the contract triple this release vendors
   (``contract.version.unsupported``), and nothing further is checked on a mismatch.
2. **The home inventory** is validated against the resolver's document,
   ``homeinventory.resolved.yaml`` (:class:`InventorySchema`), with the problems in the request's
   spelling (``home_inventory.already_performed_measures.heating_system.type_of_system``).
3. **The contract's cross-statement rules** (:class:`InventoryRules`), ``inventory.contradiction``.
4. **HiSim's own semantic checks** (:class:`SemanticChecks`): its required leaves, its bounds table
   (:class:`Bounds`), the country, the TABULA row, the generators and states it cannot simulate,
   the package against the frozen catalogue (:class:`CatalogueTable`) and the material database,
   and that every room the translation heats through a water circuit is colder than its emitters'
   design return.

The typed view (:class:`House`) is HiSim's house model, the shape the translator, the envelope
arithmetic and the economics read. It is built from the inventory: the blocks outside
``already_performed_measures`` directly, and every stage-0 occurrence through the same measure
function a planned measure of that id runs (:class:`hisim.renovisor.apply.InventoryHouse`), so the
house and the plan are read by one parser (route E).

A material is named by its ``asp_id`` (rule 5 of the spec): the translator reads the row's
conductivity, heat capacity, density, CO2 footprint and lifespan from the vendored
``materials.yaml`` (:class:`MaterialTable`).
"""

import functools
import json
import math
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar, Dict, FrozenSet, Iterator, List, Mapping, Optional, Sequence, Tuple, Union, cast

from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import ValidationError as SchemaValidationError
from jsonschema.protocols import Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from hisim import loadtypes as lt
from hisim.components.generic_boiler import BoilerType
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.vocabulary import (
    AirTightness,
    CollectorType,
    Country,
    FrameMaterial,
    HeatDistributionType,
    HeatGenerator,
    HotWaterSupply,
    RetrofitStatus,
    RoofShape,
    SolarThermalSupplies,
    TabulaBuildingType,
    TemperatureControl,
    VentilationType,
    WhiteAppliances,
)


class ProblemCode(str, Enum):
    """The codes ``problems.json`` carries, verbatim from §6 of the calculation-request specification.

    They are deliberately dotted strings rather than ``UPPER_SNAKE`` reason codes: the frontend
    matches on them and the spec spells them this way. The first seven come out of the two schemas
    (:class:`SchemaProblems`), the rest out of the contract version, the cross-statement rules and
    the semantic checks. Schema version 2 added ``contract.version.unsupported``,
    ``inventory.contradiction``, ``inventory.state.unsupported``, ``material.unknown`` and
    ``heat_distribution.type_of_system.unsupported``, and dropped v1's
    ``added_insulation.not_allowed``, ``hot_water.conflicting_volumes`` and
    ``tabula.variant_conflict``, whose leaves are gone. HiSim adds the codes of its own checks:
    ``heating.set_point.not_below_emitter_return`` (owner decision of 2026-12-08) and
    ``heat_distribution.no_water_circuit`` (owner decision of 2026-12-14), among others.
    """

    KEY_UNKNOWN = "key.unknown"
    TYPE_INVALID = "type.invalid"
    ENUM_UNKNOWN = "enum.unknown"
    RANGE_EXCEEDED = "range.exceeded"
    REQUIRED_MISSING = "required.missing"
    ONEOF_VIOLATED = "oneof.violated"
    SCHEMA_VERSION_UNSUPPORTED = "schema_version.unsupported"
    CONTRACT_VERSION_UNSUPPORTED = "contract.version.unsupported"
    INVENTORY_CONTRADICTION = "inventory.contradiction"
    INVENTORY_STATE_UNSUPPORTED = "inventory.state.unsupported"
    MEASURE_UNKNOWN = "measure.unknown"
    MEASURE_DUPLICATE = "measure.duplicate"
    MEASURE_OPTION_UNKNOWN = "measure.option.unknown"
    MEASURE_OPTION_MISSING = "measure.option.missing"
    MEASURE_OPTION_VALUE_UNKNOWN = "measure.option.value.unknown"
    MATERIAL_UNKNOWN = "material.unknown"
    LOCATION_COUNTRY_UNSUPPORTED = "location.country.unsupported"
    TABULA_UNRESOLVABLE = "tabula.unresolvable"
    MEASURE_COST_BAND_INVALID = "measure.cost.band_invalid"
    HEATING_SCOP_NOT_A_HEAT_PUMP = "heating.scop.not_a_heat_pump"
    HEATING_SCOP_W55_ABOVE_W35 = "heating.scop.w55_above_w35"
    HEATING_SCOP_NOT_FINITE = "heating.scop.not_finite"
    HEATING_POWER_W55_ABOVE_W35 = "heating.power.w55_above_w35"
    HEATING_TYPE_UNSUPPORTED = "heating.type_of_system.unsupported"
    HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN = "heating.set_point.not_below_emitter_return"
    HEAT_DISTRIBUTION_TYPE_UNSUPPORTED = "heat_distribution.type_of_system.unsupported"
    HEAT_DISTRIBUTION_NO_WATER_CIRCUIT = "heat_distribution.no_water_circuit"


@dataclass(frozen=True)
class Problem:
    """One reason a request was refused, at one path.

    Args:
        path: The dotted path of the offending value, with ``[i]`` for list indices, e.g.
            ``home_inventory.already_performed_measures.heating_system.type_of_system`` or
            ``package.measures[2].options.type_of_system``.
        code: Which kind of problem it is.
        message: One sentence a person can read, naming the value and what is wrong with it.
        accepted: For an unknown enum value or material, an unsupported country, an unsupported heat
            generator or emitter and an unsupported contract version, the values that would have been
            accepted; ``None`` for every other code.
    """

    path: str
    code: ProblemCode
    message: str
    accepted: Optional[Tuple[Any, ...]] = None

    def to_json(self) -> Dict[str, Any]:
        """Return the problem as the dictionary ``problems.json`` carries."""
        row: Dict[str, Any] = {"path": self.path, "code": self.code.value, "message": self.message}
        if self.accepted is not None:
            row["accepted"] = list(self.accepted)
        return row


class RequestError(Exception):
    """A request that cannot be simulated because it is not a valid request.

    Every problem found is carried, not just the first, because a frontend fixing one field at a
    time against a backend that reports one problem at a time is the slow way to find out that a
    form is wrong. Exit code 2 and ``problems.json`` (F-spec §3.3).

    Args:
        problems: The problems found, in the order they were found.
        structural: Whether the document is refused for its structure -- by the wrapper schema or
            the inventory's (:class:`SchemaProblems`), or because it cannot be read at all -- rather
            than by the contract version, a cross-statement rule or a semantic check. The two never mix: the semantic checks run
            only on a document the schema accepts. The path-verification harness tells a broken
            probe (structural) from an intended refusal (semantic) by it.
    """

    def __init__(self, problems: Sequence[Problem], structural: bool = False) -> None:
        """Store the problems and build the one-line message the command line prints."""
        self.problems: Tuple[Problem, ...] = tuple(problems)
        self.structural = structural
        count = len(self.problems)
        super().__init__(f"{count} problem{'' if count == 1 else 's'} in the calculation request")

    def to_json(self) -> Dict[str, Any]:
        """Return the ``problems.json`` document: ``{"problems": [...]}``."""
        return {"problems": [problem.to_json() for problem in self.problems]}


class AccessLevel(str, Enum):
    """Who can state an option, as the catalogue's ``access_level`` says (contract ``a2dc2f4``).

    ``BASIC`` options are the ones an average non-technical user knows, ``ADVANCED`` ones such a user
    can look up (an invoice, a label, the energy certificate, a plan), ``EXPERT`` ones that take a
    specialist on site; the owner's three-level scale of 2026-12-11 replaced ``everyone`` and
    ``experts``. The level does not say whether a request must state the option -- the translator's
    own needs do (:meth:`CatalogueTable.required`) -- but it decides a measure's status: a measure
    is ``used`` when every ``basic`` option it carries is (:class:`hisim.renovisor.apply.MeasureStatusRules`),
    the role ``everyone`` had in ``measure-capabilities.openapi.yaml``; an ``advanced`` or ``expert``
    option never changes it (owner decision of 2026-12-14). An absent option the translator has a
    default for (an insulation's ``thickness_in_mm``) takes it and gets a ``defaulted`` line; any other
    absent option gets no line.
    """

    BASIC = "basic"
    ADVANCED = "advanced"
    EXPERT = "expert"


class ValueType(str, Enum):
    """What kind of value an option carries, as ``measures.yaml`` declares it.

    ``ENUM`` values are checked against the option's own ``values`` list. ``MATERIAL`` is the
    ``material`` option, which the catalogue declares with a name and an access level only: its
    value is the ``asp_id`` of a ``materials.yaml`` row whose ``measures`` name the measure
    (``material.unknown`` otherwise), and the translator reads the row (:class:`MaterialTable`). The
    catalogue writes no ``value_type`` for it; the member is HiSim's name for that shape. ``ARRAY``
    is an option whose value is a non-empty list of records, each with the fields the catalogue's
    ``items`` declare (the ``faces`` of ``photovoltaic_system`` and ``solar_thermal_system``, the rating
    points of ``air_conditioners``).
    """

    ENUM = "enum"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    MATERIAL = "material"
    ARRAY = "array"


@dataclass(frozen=True)
class OptionSpec:
    """One option of one catalogue measure, as the frozen table states it.

    Args:
        name: The option's name in the request, e.g. ``thickness_in_mm``.
        access_level: Who can state it. It does not say whether a request must carry the option
            (:meth:`CatalogueTable.required` does), but a ``basic`` option decides whether its
            measure is reported ``used`` (:class:`AccessLevel`).
        value_type: What kind of value it carries.
        values: The accepted values for an enum or a closed integer option; ``None`` for a free
            number or integer, and for a boolean.
        fields: For an ``ARRAY`` option, the fields of one record, in the catalogue's order;
            ``None`` for every other option.

    The catalogue marks no option as one an occurrence must state since contract ``7df3b02``
    (``required_when_stated`` and ``plan_only`` are gone): which options a package entry must state
    is the translator's table, :meth:`CatalogueTable.required`.
    """

    name: str
    access_level: AccessLevel
    value_type: ValueType
    values: Optional[Tuple[Any, ...]] = None
    fields: Optional[Tuple["OptionSpec", ...]] = None


class CatalogueTable:
    """The 50 measures of the 2026-12-14 catalogue revision (contract ``a2dc2f4``, route E), frozen as code.

    The semantic checks need the ids, the option names, their access levels and their value lists,
    and reading ``measures.yaml`` at request time would turn a catalogue edit into a refused user
    request. So the facts live here and the ``capabilities`` command's first job is to assert that
    this table equals the vendored file (T-CAT): a catalogue edit then fails the build, by name,
    before an image is ever published. The measure-level keys (``envelope_element``, ``note``) are
    not frozen. Since contract ``7df3b02`` every measure is a key of a home inventory's
    ``already_performed_measures``, which takes the measure's occurrence, ``none`` or null; the
    resolved inventory document says so (:class:`InventorySchema`).

    The measures whose entry is an empty tuple carry no options at all -- the catalogue writes
    ``options: []`` for them, and a request may send no ``options`` key or an empty one.
    """

    #: The keys a catalogue option may declare: the ones this table freezes, the ``note`` (prose) and
    #: a ``default`` (an absence rule the measure functions follow). T-CAT fails on any other key, so
    #: a flag the catalogue adds -- as ``required_when_stated`` and ``plan_only`` were until contract
    #: ``7df3b02`` -- is a failing build rather than a fact nobody reads.
    DECLARED_OPTION_KEYS: ClassVar[FrozenSet[str]] = frozenset({"name", "access_level", "value_type", "values", "items", "note", "default"})

    #: The ``advanced`` option most measures share and no HiSim parameter receives.
    INSTALLATION_YEAR: ClassVar[str] = "installation_year"

    #: The option whose value names a row of ``materials.yaml`` by its ``asp_id``.
    MATERIAL: ClassVar[str] = "material"

    #: measure id -> its options, in the order the catalogue declares them.
    BY_ID: ClassVar[Dict[str, Tuple[OptionSpec, ...]]] = {
        "external_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "internal_dry_lining_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "internal_thermal_plaster_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "cavity_wall_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("fill_extent_in_percent", AccessLevel.EXPERT, ValueType.NUMBER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "windows": (
            OptionSpec("glazing_panes", AccessLevel.BASIC, ValueType.INTEGER, values=(1, 2, 3)),
            OptionSpec("frame_material", AccessLevel.BASIC, ValueType.ENUM, values=("wood", "plastic", "metal", "composite")),
            OptionSpec("low_emissivity_coating", AccessLevel.ADVANCED, ValueType.BOOLEAN),
            OptionSpec("u_value_in_watt_per_m2_per_kelvin", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("condition", AccessLevel.BASIC, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "window_shading": (
            OptionSpec(
                "type_of_system",
                AccessLevel.BASIC,
                ValueType.ENUM,
                values=(
                    "outside_automated_exterior", "outside_automated_in_wall", "outside_automated_in_wall_insulated", "outside_manual_exterior",
                    "outside_manual_in_wall", "outside_manual_in_wall_insulated", "inside_permanent", "inside_manual", "inside_automatic",
                ),
            ),
            OptionSpec("solar_transmittance", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("area_in_m2", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("condition", AccessLevel.BASIC, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "external_doors": (
            OptionSpec("glazing_panes", AccessLevel.BASIC, ValueType.INTEGER, values=(0, 1, 2, 3)),
            OptionSpec("frame_material", AccessLevel.BASIC, ValueType.ENUM, values=("wood", "plastic", "metal", "composite")),
            OptionSpec("u_value_in_watt_per_m2_per_kelvin", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("condition", AccessLevel.BASIC, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "facade_surface": (
            OptionSpec("condition", AccessLevel.BASIC, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec(
                "finish",
                AccessLevel.ADVANCED,
                ValueType.ENUM,
                values=(
                    "impervious_cladding_full_height", "impervious_cladding_above_facing_masonry", "render_full_height", "render_above_facing_masonry",
                    "facing_masonry_tooled_flush_joints", "facing_masonry_recessed_joints", "facing_masonry_flush_sills_and_copings", "ventilated_facade",
                ),
            ),
            OptionSpec("hydrophobic_coating", AccessLevel.ADVANCED, ValueType.BOOLEAN),
        ),
        "basement_ceiling_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "basement_internal_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "basement_external_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "external_foundation_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "solid_ground_floor_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "suspended_ground_floor_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "warm_roof_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "rafter_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "room_in_roof_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "rolled_out_attic_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "top_floor_ceiling_insulation": (
            OptionSpec("material", AccessLevel.ADVANCED, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "roof_covering": (
            OptionSpec(
                "type_of_system",
                AccessLevel.BASIC,
                ValueType.ENUM,
                values=("concrete_tiles", "clay_tiles", "slate", "metal", "bitumen_membrane", "green_roof"),
            ),
            OptionSpec("reflective_paint", AccessLevel.ADVANCED, ValueType.BOOLEAN),
            OptionSpec("condition", AccessLevel.BASIC, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "chimney_removal": (
            OptionSpec("extent", AccessLevel.BASIC, ValueType.ENUM, values=("complete", "internal")),
        ),
        "ventilation_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.BASIC,
                ValueType.ENUM,
                values=(
                    "mechanical_extract", "demand_controlled_extract", "intermittent_extract_ventilation", "mechanical_ventilation_with_heat_recovery",
                    "window_trickle_vent", "passive_stack_ventilation",
                ),
            ),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("heat_recovery_efficiency_in_percent", AccessLevel.ADVANCED, ValueType.NUMBER),
        ),
        "dehumidifier": (
            OptionSpec("type_of_system", AccessLevel.BASIC, ValueType.ENUM, values=("stand_alone_dehumidifier", "ventilating_dehumidifier")),
        ),
        "shallow_air_tightness_measures": (),
        "hot_water_tank_and_pipe_insulation": (),
        "hydraulic_balancing": (),
        "radiator_reflector_panels": (),
        "low_energy_lighting": (),
        "heating_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.BASIC,
                ValueType.ENUM,
                values=(
                    "air_source_heat_pump", "ground_source_heat_pump", "hybrid_heat_pump", "electric_heating", "electric_storage_heater", "micro_chp",
                    "biomass_heating", "pellet_heating", "woodchip_heating", "district_heating", "hvo_heating", "hydrogen_heating", "conventional_gas_heating",
                    "conventional_oil_heating", "conventional_lpg_heating", "condensing_gas_heating", "condensing_oil_heating", "condensing_lpg_heating",
                ),
            ),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("storage_volume_in_liter", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("electric_backup_heater", AccessLevel.ADVANCED, ValueType.BOOLEAN),
            OptionSpec("power_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("power_w35_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("power_w55_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("scop_en14825_w35", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("scop_en14825_w55", AccessLevel.ADVANCED, ValueType.NUMBER),
        ),
        "heat_distribution_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.BASIC,
                ValueType.ENUM,
                values=("surface_heating", "low_temperature_radiator", "conventional_radiator", "warm_air_heating"),
            ),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("design_flow_temperature_in_celsius", AccessLevel.EXPERT, ValueType.NUMBER),
            OptionSpec("duct_insulation", AccessLevel.ADVANCED, ValueType.BOOLEAN),
        ),
        "air_conditioners": (
            OptionSpec("type_of_system", AccessLevel.BASIC, ValueType.ENUM, values=("split", "multi_split", "vrf", "evaporative_cooling")),
            OptionSpec(
                "cooling_rating_points",
                AccessLevel.ADVANCED,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("outdoor_temperature_in_celsius", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("efficiency", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("capacity_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
                ),
            ),
            OptionSpec(
                "heating_rating_points",
                AccessLevel.ADVANCED,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("outdoor_temperature_in_celsius", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("efficiency", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("capacity_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
                ),
            ),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
        ),
        "hot_water_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.BASIC,
                ValueType.ENUM,
                values=(
                    "from_space_heating_combi", "from_space_heating_cylinder", "electric_storage_water_heater", "gas_storage_water_heater",
                    "oil_storage_water_heater", "electric_instantaneous_water_heater", "gas_instantaneous_water_heater", "lpg_instantaneous_water_heater",
                    "outdoor_air_heat_pump_water_heater", "indoor_air_heat_pump_water_heater", "exhaust_air_heat_pump_water_heater", "district_heating",
                ),
            ),
            OptionSpec("storage_volume_in_liter", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("immersion_backup", AccessLevel.ADVANCED, ValueType.BOOLEAN),
            OptionSpec("electric_showers", AccessLevel.BASIC, ValueType.INTEGER, values=(0, 1, 2, 3, 4)),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("shower_waste_water_heat_recovery", AccessLevel.ADVANCED, ValueType.BOOLEAN),
            OptionSpec("cylinder_thermostat", AccessLevel.ADVANCED, ValueType.BOOLEAN),
            OptionSpec("low_flow_fixtures", AccessLevel.ADVANCED, ValueType.BOOLEAN),
        ),
        "temperature_control_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.BASIC,
                ValueType.ENUM,
                values=("traditional_thermostats", "smart_heating_control_system", "energy_management_system"),
            ),
        ),
        "white_appliances": (),
        "consumer_unit": (),
        "photovoltaic_system": (
            OptionSpec(
                "faces",
                AccessLevel.BASIC,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("azimuth_in_degree", AccessLevel.BASIC, ValueType.NUMBER),
                    OptionSpec("tilt_in_degree", AccessLevel.BASIC, ValueType.NUMBER),
                    OptionSpec("used_area_in_percent", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("power_in_watt", AccessLevel.ADVANCED, ValueType.INTEGER),
                    OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
                    OptionSpec("remaining_performance_in_percent", AccessLevel.EXPERT, ValueType.NUMBER),
                    OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
                ),
            ),
        ),
        "battery_system": (
            OptionSpec("capacity_in_kwh", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("power_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("state_of_health_in_percent", AccessLevel.ADVANCED, ValueType.NUMBER),
        ),
        "solar_thermal_system": (
            OptionSpec("supplies", AccessLevel.ADVANCED, ValueType.ENUM, values=("dhw_only", "dhw_and_space_heating")),
            OptionSpec(
                "faces",
                AccessLevel.BASIC,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("azimuth_in_degree", AccessLevel.BASIC, ValueType.NUMBER),
                    OptionSpec("tilt_in_degree", AccessLevel.BASIC, ValueType.NUMBER),
                    OptionSpec("used_area_in_percent", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("power_in_watt", AccessLevel.ADVANCED, ValueType.INTEGER),
                    OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
                    OptionSpec("condition", AccessLevel.ADVANCED, ValueType.ENUM, values=("good", "medium", "bad")),
                ),
            ),
        ),
        "other_electricity_generation": (
            OptionSpec("rated_power_wind_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("rated_power_hydro_in_watt", AccessLevel.ADVANCED, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "vehicles": (
            OptionSpec(
                "cars",
                AccessLevel.BASIC,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("drivetrain", AccessLevel.BASIC, ValueType.ENUM, values=("electric", "gasoline", "diesel")),
                    OptionSpec("consumption_in_kwh_per_km", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("consumption_in_liter_per_km", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("battery_capacity_in_kwh", AccessLevel.ADVANCED, ValueType.NUMBER),
                    OptionSpec("charging_location", AccessLevel.BASIC, ValueType.ENUM, values=("home", "work", "mixed")),
                    OptionSpec("construction_year", AccessLevel.BASIC, ValueType.INTEGER),
                ),
            ),
        ),
        "temperature_setpoints": (
            OptionSpec("heating_setpoint_in_celsius", AccessLevel.BASIC, ValueType.NUMBER),
            OptionSpec("cooling_setpoint_in_celsius", AccessLevel.BASIC, ValueType.NUMBER),
        ),
        "diy_sealing_of_air_leaks": (),
        "window_thermal_covers": (
            OptionSpec("installation_year", AccessLevel.ADVANCED, ValueType.INTEGER),
        ),
        "optimize_behaviour_for_self_consumption_of_pv": (),
        "hygrothermal_assessment": (
            OptionSpec("includes_mould_growth", AccessLevel.ADVANCED, ValueType.BOOLEAN),
        ),
        "ventilation_concept": (),
        "wooden_beam_end_survey": (),
        "airtightness_test": (),
        "overheating_risk_assessment": (),
        "electrical_grid_capacity_check": (),
    }

    #: measure id -> the options a package entry of it must state (:meth:`required`). The catalogue
    #: marks none since contract ``7df3b02`` (an occurrence may be ``{}``), and a ``basic`` option
    #: is one an average user knows, not one every request states: the notes let a plan leave
    #: a setpoint, a collector's ``supplies`` or a cavity's ``fill_extent_in_percent`` unset. These are
    #: the options the translator reads to act and the catalogue says nothing about their absence:
    #: the type of a generator, of emitters, of a hot-water system, of a ventilation and of a heating
    #: control (until ``7df3b02`` the catalogue's own ``required_when_stated``), the material of the
    #: fourteen insulation measures it models, and the panes, frame and coating of a window and the
    #: panes and frame of a door, and the face records of a planned photovoltaic installation, whose
    #: powers are what it is simulated as (contract ``a2dc2f4`` took its roof share away). A measure
    #: HiSim does not act on requires nothing of its own (``vehicles``). Two former entries follow an
    #: absence rule of the catalogue instead:
    #: an unset ``supplies`` is read as ``dhw_only``, and an unset ``heating_setpoint_in_celsius``
    #: keeps the house's setpoint (:class:`hisim.renovisor.apply.MeasureRegistry`).
    REQUIRED_BY_THE_TRANSLATOR: ClassVar[Dict[str, Tuple[str, ...]]] = {
        **{
            measure_id: ("material",)
            for measure_id in (
                "external_insulation",
                "internal_dry_lining_insulation",
                "internal_thermal_plaster_insulation",
                "cavity_wall_insulation",
                "basement_ceiling_insulation",
                "basement_internal_insulation",
                "basement_external_insulation",
                "solid_ground_floor_insulation",
                "suspended_ground_floor_insulation",
                "warm_roof_insulation",
                "rafter_insulation",
                "room_in_roof_insulation",
                "rolled_out_attic_insulation",
                "top_floor_ceiling_insulation",
            )
        },
        "windows": ("glazing_panes", "frame_material", "low_emissivity_coating"),
        "external_doors": ("glazing_panes", "frame_material"),
        "heating_system": ("type_of_system",),
        "heat_distribution_system": ("type_of_system",),
        "hot_water_system": ("type_of_system",),
        "ventilation_system": ("type_of_system",),
        "temperature_control_system": ("type_of_system",),
        "photovoltaic_system": ("faces",),
    }

    #: ``measure_id.option`` of an array option -> the fields every record of it must state, in a
    #: package entry and on the building alike. ``measures.yaml`` (``7df3b02``) says of
    #: ``air_conditioners``: "The backend refuses a rating point that lacks its temperature, its
    #: efficiency or its capacity", so HiSim refuses it too (:meth:`required_fields`).
    REQUIRED_RECORD_FIELDS: ClassVar[Dict[str, Tuple[str, ...]]] = {
        "air_conditioners.cooling_rating_points": ("outdoor_temperature_in_celsius", "efficiency", "capacity_in_watt"),
        "air_conditioners.heating_rating_points": ("outdoor_temperature_in_celsius", "efficiency", "capacity_in_watt"),
    }

    @classmethod
    def ids(cls) -> Tuple[str, ...]:
        """Return every catalogue id, in the catalogue's own order."""
        return tuple(cls.BY_ID)

    @classmethod
    def required(cls, measure_id: str) -> Tuple[str, ...]:
        """Return the options a package entry of one measure must state, in the catalogue's order.

        They are the options the translator needs to act (:attr:`REQUIRED_BY_THE_TRANSLATOR`), in
        the catalogue's order. Example: ``required("heating_system")`` is
        ``("type_of_system",)``, ``required("external_doors")`` is
        ``("glazing_panes", "frame_material")``.

        Args:
            measure_id: A catalogue id.

        Returns:
            The option names; empty for a measure that requires none.

        Raises:
            KeyError: When the id is not in the catalogue.
        """
        needed = cls.REQUIRED_BY_THE_TRANSLATOR.get(measure_id, ())
        return tuple(option.name for option in cls.BY_ID[measure_id] if option.name in needed)

    @classmethod
    def required_fields(cls, measure_id: str, option: str) -> Tuple[str, ...]:
        """Return the fields every record of one array option must state (:attr:`REQUIRED_RECORD_FIELDS`).

        Example: ``required_fields("air_conditioners", "cooling_rating_points")`` is
        ``("outdoor_temperature_in_celsius", "efficiency", "capacity_in_watt")``;
        ``required_fields("photovoltaic_system", "faces")`` is ``()``: :meth:`SemanticChecks._record_powers`
        refuses a face record without its power, on the building as in a plan.
        """
        return cls.REQUIRED_RECORD_FIELDS.get(f"{measure_id}.{option}", ())

    @classmethod
    def options_of(cls, measure_id: str) -> Tuple[OptionSpec, ...]:
        """Return one measure's options, in the catalogue's order.

        Args:
            measure_id: A catalogue id.

        Returns:
            The option specifications; an empty tuple for a measure with no options.

        Raises:
            KeyError: When the id is not in the catalogue, which the semantic checks refuse
                before anything asks for its options.
        """
        return cls.BY_ID[measure_id]

    @classmethod
    def option(cls, measure_id: str, name: str) -> Optional[OptionSpec]:
        """Return one named option of one measure, or ``None`` when the measure has no such option."""
        for option in cls.BY_ID.get(measure_id, ()):
            if option.name == name:
                return option
        return None

    @classmethod
    def material_option(cls, measure_id: str) -> Optional[OptionSpec]:
        """Return the option of one measure whose value names a material row, or ``None``.

        "Is this the material option" is decided in one way everywhere in the package:
        ``spec.value_type is ValueType.MATERIAL``, never by the option's name. T-CAT asserts that
        every such option is named :attr:`MATERIAL`, so the type and the name cannot drift apart.
        """
        for option in cls.BY_ID.get(measure_id, ()):
            if option.value_type is ValueType.MATERIAL:
                return option
        return None


class SchemaProblems:
    """Turns the JSON Schema validator's errors into the contract's problem codes.

    ``jsonschema`` reports a keyword and a path; the contract reports a code and a path. This
    class is the whole translation between the two, in one place, so that adding a keyword to the
    schema is a line here rather than a surprise in a message. Errors are collected with
    ``iter_errors``, so a document with five faults produces five problems.
    """

    #: The message ``required`` produces, whose quoted property name is the missing key.
    REQUIRED_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"^'(?P<name>[^']+)' is a required property")

    #: Validator keyword -> problem code, for the keywords whose mapping needs no context.
    BY_KEYWORD: ClassVar[Dict[str, ProblemCode]] = {
        "type": ProblemCode.TYPE_INVALID,
        "pattern": ProblemCode.TYPE_INVALID,
        "propertyNames": ProblemCode.TYPE_INVALID,
        "enum": ProblemCode.ENUM_UNKNOWN,
        "minimum": ProblemCode.RANGE_EXCEEDED,
        "maximum": ProblemCode.RANGE_EXCEEDED,
        "exclusiveMinimum": ProblemCode.RANGE_EXCEEDED,
        "exclusiveMaximum": ProblemCode.RANGE_EXCEEDED,
        "maxLength": ProblemCode.RANGE_EXCEEDED,
        "minLength": ProblemCode.RANGE_EXCEEDED,
        "oneOf": ProblemCode.ONEOF_VIOLATED,
        "anyOf": ProblemCode.TYPE_INVALID,
    }

    #: Why a required key is required, for the keys whose bare ``required.missing`` message would
    #: not tell the frontend what it forgot to ask: the applicant block and its ``main_residence``
    #: are required since the shared schema of 2026-09-24 (renovisorissues !19, §3.5 of schema
    #: version 2), because several subsidy bonuses depend on the answer and a request that does not
    #: give it is refused rather than priced on an assumption.
    REQUIRED_REASONS: ClassVar[Dict[str, str]] = {
        "applicant": (
            "the request must say who applies for the subsidies, at least whether the dwelling is "
            "their main residence (§3.5)"
        ),
        "applicant.main_residence": (
            "several subsidy bonuses depend on whether the dwelling is the applicant's main "
            "residence, so the request must say (§3.5)"
        ),
    }

    #: The message of ``unevaluatedProperties``, whose quoted names are the unknown keys. The
    #: inventory's top level is closed that way (``HomeInventoryInput``), not by
    #: ``additionalProperties``, so the keys cannot be read off the schema's ``properties``.
    QUOTED_NAME: ClassVar["re.Pattern[str]"] = re.compile(r"'([^']+)'")

    #: How many of its alternatives a choice between required keys asks for, by keyword.
    CHOICE_WORDING: ClassVar[Dict[str, str]] = {"oneOf": "exactly one", "anyOf": "at least one"}

    #: The sentence a ``type`` error on an integral float adds to its message (contract ``a2dc2f4``).
    DECIMAL_POINT_REASON: ClassVar[str] = (
        "an integer is written without a decimal point, 2 and never 2.0 (homeinventory.yaml, contract a2dc2f4)"
    )

    @staticmethod
    def is_integer(instance: Any) -> bool:
        """Return whether one JSON value is an integer as the contract spells one: a JSON integer.

        JSON Schema counts ``2.0`` as an integer, and the P1 engine refuses it: since contract
        ``a2dc2f4`` "every value has one spelling", so ``2`` is an integer and ``2.0`` is not. A
        boolean is no integer either, though Python's ``bool`` is a subclass of ``int``.
        Example: ``is_integer(2)`` is true, ``is_integer(2.0)`` and ``is_integer(True)`` are false.
        """
        return isinstance(instance, int) and not isinstance(instance, bool)

    @classmethod
    @functools.lru_cache(maxsize=1)
    def validator_class(cls) -> Any:
        """Return Draft 2020-12 with the contract's integer rule, the class both request schemas are validated with.

        It is ``Draft202012Validator`` whose ``integer`` type is :meth:`is_integer`, so a value of
        ``type: integer`` written as ``2.0`` is ``type.invalid`` in the wrapper and in the home inventory
        alike, as the P1 engine refuses it. Built once per process.
        """
        checker = Draft202012Validator.TYPE_CHECKER.redefine("integer", lambda _checker, instance: cls.is_integer(instance))
        return validators.extend(Draft202012Validator, type_checker=checker)

    @classmethod
    def validator(cls) -> Validator:
        """Return a validator over the vendored request schema.

        Returns:
            A Draft 2020-12 validator with the contract's integer rule (:meth:`validator_class`);
            building one is cheap and a fresh one cannot carry state from a previous document.
        """
        return cls.validator_class()(ContractFiles.request_schema())

    @classmethod
    def of(
        cls, document: Any, validator: Optional[Validator] = None, prefix: str = ""
    ) -> Tuple[Problem, ...]:
        """Return every structural problem of one document, in path order.

        Args:
            document: The parsed request, as JSON or YAML produced it, or one block of it.
            validator: The validator to run; the wrapper schema's when omitted.
            prefix: The request path of *document*, which every problem path is prefixed with:
                ``""`` for the request itself, ``home_inventory`` for the inventory.

        Returns:
            One :class:`Problem` per fault; an empty tuple for a document the schema accepts.
        """
        problems: List[Problem] = []
        checker = validator if validator is not None else cls.validator()
        for error in sorted(checker.iter_errors(document), key=lambda item: [str(part) for part in item.absolute_path]):
            problems.extend(cls._of_error(error, prefix))
        return tuple(problems)

    @classmethod
    def _of_error(cls, error: SchemaValidationError, prefix: str = "") -> List[Problem]:
        """Return the problems of one validator error; more than one for a set of unknown keys."""
        path = cls.join(prefix, cls.path_of(error.absolute_path)) if prefix else cls.path_of(error.absolute_path)
        keyword = str(error.validator)
        if keyword in ("additionalProperties", "unevaluatedProperties"):
            names = cls._unexpected(error) if keyword == "additionalProperties" else tuple(
                sorted(cls.QUOTED_NAME.findall(error.message))
            )
            return [
                Problem(
                    path=cls.join(path, name),
                    code=ProblemCode.KEY_UNKNOWN,
                    message=f"'{name}' is not a field of this object",
                )
                for name in names
            ]
        if keyword == "oneOf" and InventorySchema.is_occurrence_choice(error):
            return InventorySchema.occurrence_problems(error, prefix)
        if keyword == "required":
            name = cls._missing(error)
            missing = cls.join(path, name)
            reason = cls.REQUIRED_REASONS.get(missing)
            return [
                Problem(
                    path=missing,
                    code=ProblemCode.REQUIRED_MISSING,
                    message=f"'{name}' is required and the request does not carry it"
                    + (f": {reason}" if reason else ""),
                )
            ]
        choice = cls._required_choice(error)
        if choice is not None:
            return [
                Problem(
                    path=path,
                    code=ProblemCode.ONEOF_VIOLATED,
                    message=f"{cls.CHOICE_WORDING[keyword]} of {', '.join(repr(name) for name in choice)} "
                    "is required",
                )
            ]
        if keyword == "const":
            return [
                Problem(
                    path=path,
                    code=ProblemCode.SCHEMA_VERSION_UNSUPPORTED
                    if path == InventoryPaths.SCHEMA_VERSION
                    else ProblemCode.ENUM_UNKNOWN,
                    message=error.message,
                    accepted=(error.validator_value,),
                )
            ]
        code = cls.BY_KEYWORD.get(keyword, ProblemCode.TYPE_INVALID)
        accepted = (
            tuple(error.validator_value)
            if code is ProblemCode.ENUM_UNKNOWN and isinstance(error.validator_value, list)
            else None
        )
        message = error.message
        if keyword == "type" and cls._integer_with_decimal_point(error.instance, error.validator_value):
            message = f"{message}: {cls.DECIMAL_POINT_REASON}"
        return [Problem(path=path, code=code, message=message, accepted=accepted)]

    @staticmethod
    def _integer_with_decimal_point(instance: Any, types: Any) -> bool:
        """Return whether a ``type`` error is an integer written as a float: ``2.0`` where ``integer`` is the type.

        Example: ``(2.0, ["integer", "null"])`` is true, ``(2.5, "integer")`` and ``(2.0, "string")`` are false.
        """
        named = types if isinstance(types, list) else [types]
        return isinstance(instance, float) and instance.is_integer() and "integer" in named

    @classmethod
    def _unexpected(cls, error: SchemaValidationError) -> Tuple[str, ...]:
        """Return the keys an object carries that its schema does not declare."""
        instance = error.instance
        declared = set(error.schema.get("properties", {})) if isinstance(error.schema, Mapping) else set()
        if not isinstance(instance, Mapping):
            return ()
        return tuple(sorted(str(key) for key in instance if key not in declared))

    @classmethod
    def _required_choice(cls, error: SchemaValidationError) -> Optional[Tuple[str, ...]]:
        """Return the keys a failed choice between required keys names, or ``None`` for any other error.

        A measure's ``cost`` block is a ``oneOf`` whose every branch is a bare ``required``: one pair
        of prices, per square metre or per kWp. That is ``oneof.violated``, the code the shared spec
        names for it (§6 step 1); an ``anyOf`` over types stays ``type.invalid``.
        """
        if error.validator not in cls.CHOICE_WORDING or not isinstance(error.validator_value, list):
            return None
        names: List[str] = []
        for branch in error.validator_value:
            if not isinstance(branch, Mapping) or set(branch) != {"required"}:
                return None
            names.extend(str(name) for name in branch["required"])
        return tuple(names)

    @classmethod
    def _missing(cls, error: SchemaValidationError) -> str:
        """Return the name of the required property one ``required`` error is about."""
        match = cls.REQUIRED_PATTERN.match(error.message)
        if match is not None:
            return match.group("name")
        return "?"

    @classmethod
    def path_of(cls, parts: Any) -> str:
        """Return the dotted path of a validator's ``absolute_path``.

        Args:
            parts: The deque of keys and list indices the validator carries.

        Returns:
            ``home_inventory.location.country_code`` for object keys, ``package.measures[2].id`` for
            list indices; the empty string for the document itself.
        """
        path = ""
        for part in parts:
            if isinstance(part, int):
                path = f"{path}[{part}]"
            else:
                path = f"{path}.{part}" if path else str(part)
        return path

    @classmethod
    def join(cls, path: str, name: str) -> str:
        """Return *path* extended by one object key, handling the document root and an empty key.

        Example: ``join("home_inventory", "id")`` is ``home_inventory.id``; ``join("home_inventory", "")``
        is ``home_inventory``, the path of the block itself.
        """
        if not name:
            return path
        return f"{path}.{name}" if path else name

    @classmethod
    def first_version_problem(cls, document: Any) -> Optional[Problem]:
        """Return the one problem of a body whose ``schema_version`` is not the one this release reads.

        Example: a v1 body (``schema_version: 1``, with ``house`` and ``location``) is refused with
        ``schema_version.unsupported`` at ``schema_version`` alone, rather than with that and a
        dozen unknown and missing keys that only restate the version.

        Args:
            document: The parsed body.

        Returns:
            The problem, or ``None`` when the body states version 2 or no version at all (the
            wrapper schema then reports the missing key).
        """
        if not isinstance(document, Mapping) or InventoryPaths.SCHEMA_VERSION not in document:
            return None
        stated = document[InventoryPaths.SCHEMA_VERSION]
        if stated == Request.SCHEMA_VERSION and not isinstance(stated, bool):
            return None
        return Problem(
            path=InventoryPaths.SCHEMA_VERSION,
            code=ProblemCode.SCHEMA_VERSION_UNSUPPORTED,
            message=(
                f"this release reads calculation requests of schema version {Request.SCHEMA_VERSION} only, "
                f"and the body states {stated!r}: a v1 body (house, location, measures) has to be rebuilt "
                "as home_inventory, package and contract (calculation-request.md §12.2)"
            ),
            accepted=(Request.SCHEMA_VERSION,),
        )


class InventorySchema:
    """The home inventory's own schema: the resolver's document of the vendored contract (§6 step 2).

    The request's wrapper schema only requires an object at ``home_inventory``; what it may hold is
    ``components.schemas.HomeInventoryInput`` of ``homeinventory.resolved.yaml``, which the vendored
    resolver writes from the vendored ``homeinventory.yaml`` and ``measures.yaml``. Its violations
    are reported under the wrapper's codes, with ``home_inventory.`` in front of the path. One kind
    needs translating: every ``already_performed_measures`` key is a ``oneOf`` of the measure's
    occurrence, ``none`` and null, and a bare "is not valid under any of the given schemas" would
    tell the frontend nothing, so an object's problems are the occurrence branch's own
    (:meth:`occurrence_problems`).
    """

    #: The schema a body is validated against, inside the resolved document (the resolver's own
    #: ``validator_for``).
    INPUT: ClassVar[str] = "urn:homeinventory#/components/schemas/HomeInventoryInput"

    #: The annotation the resolver puts on every occurrence schema, naming its measure.
    OCCURRENCE_MARK: ClassVar[str] = "x-measure"

    #: The one string an occurrence key takes in place of an occurrence, every key but the five the
    #: inventory requires (contract ``7df3b02``): the building does not have it.
    NOT_PERFORMED: ClassVar[str] = "none"

    @classmethod
    @functools.lru_cache(maxsize=1)
    def validator(cls) -> Validator:
        """Return a validator over ``HomeInventoryInput`` of the resolved document, built once per process.

        It has the contract's integer rule (:meth:`SchemaProblems.validator_class`): ``residents_count: 3.0``
        is ``type.invalid``.
        """
        registry: Registry = Registry().with_resource(
            "urn:homeinventory", DRAFT202012.create_resource(ContractFiles.resolved_inventory())
        )
        return SchemaProblems.validator_class()({"$ref": cls.INPUT}, registry=registry)

    @classmethod
    def problems(cls, inventory: Any) -> Tuple[Problem, ...]:
        """Return every problem of one ``home_inventory`` block against the resolved document."""
        return SchemaProblems.of(inventory, cls.validator(), InventoryPaths.ROOT)

    @classmethod
    def is_occurrence_choice(cls, error: SchemaValidationError) -> bool:
        """Return whether one ``oneOf`` error is an ``already_performed_measures`` key's choice."""
        branches = error.validator_value if isinstance(error.validator_value, list) else []
        return bool(branches) and isinstance(branches[0], Mapping) and cls.OCCURRENCE_MARK in branches[0]

    @classmethod
    def occurrence_problems(cls, error: SchemaValidationError, prefix: str) -> List[Problem]:
        """Return the problems of a value no branch of an occurrence key accepts.

        An object is held to the occurrence branch, so a misspelled option is ``key.unknown`` at its
        own path and a wrong value ``enum.unknown`` there. Any other value is ``enum.unknown`` when it
        is a string (``none`` and null are the only words, where the measure takes ``none``) and
        ``type.invalid`` otherwise.

        Args:
            error: The ``oneOf`` error of the key.
            prefix: The request path of the validated block.

        Returns:
            One problem per fault inside the occurrence, or the one problem of the key.
        """
        path = SchemaProblems.join(prefix, SchemaProblems.path_of(error.absolute_path))
        branches = list(error.validator_value)
        takes_none = any(isinstance(branch, Mapping) and "$ref" in branch for branch in branches)
        if isinstance(error.instance, Mapping):
            inside = [child for child in error.context or () if child.relative_schema_path and child.relative_schema_path[0] == 0]
            problems: List[Problem] = []
            for child in sorted(inside, key=lambda item: [str(part) for part in item.absolute_path]):
                problems.extend(SchemaProblems._of_error(child, prefix))  # pylint: disable=protected-access
            if problems:
                return problems
        words = "an occurrence object, 'none' or null" if takes_none else "an occurrence object or null"
        if isinstance(error.instance, str):
            return [
                Problem(
                    path=path,
                    code=ProblemCode.ENUM_UNKNOWN,
                    message=f"{error.instance!r} is not a statement this key takes: it takes {words}",
                    accepted=(cls.NOT_PERFORMED,) if takes_none else (),
                )
            ]
        return [Problem(path=path, code=ProblemCode.TYPE_INVALID, message=f"{error.instance!r} is not {words}")]


class MaterialTable:
    """The rows of the vendored ``materials.yaml``, as the translator reads a material named by its ``asp_id``.

    A request names a material by its row's ``asp_id``, at the revision ``contract.materials_version``
    states, which the contract check has pinned to the one vendored here (rule 5 of the spec). A row
    may name the measure in its ``measures`` list only (``material.unknown`` otherwise). Its
    properties are read by one rule, the frontend's of v1 (renovisorissues ``cc54813``, §4.3): a
    scalar verbatim, a ``{min, max}`` range as its midpoint, and an open-ended range
    (``max: .inf``) has no midpoint, so the property is unknown. Applied to ``eps_rigid_board`` it
    gives the conductivity 0.0355 W/(m·K), the density 20.5 kg/m³ and the lifespan 57.5 years v1's
    mockup carried.
    """

    #: The row's id, which a request names.
    ID: ClassVar[str] = "asp_id"

    #: The row's list of the measures it may go into.
    MEASURES: ClassVar[str] = "measures"

    #: The physical properties the translator reads, in v1's order; only the conductivity reaches the physics.
    PROPERTIES: ClassVar[Tuple[str, ...]] = (
        "thermal_conductivity_w_mk",
        "heat_capacity_j_kgk",
        "density_kg_m3",
        "co2_footprint_a1_a3_c3_c4_kg_m2",
        "lifespan_years",
    )

    @classmethod
    @functools.lru_cache(maxsize=1)
    def rows(cls) -> Tuple[Mapping[str, Any], ...]:
        """Return every row of the vendored ``materials.yaml`` in file order, read once per process."""
        return tuple(ContractFiles.materials()["materials"])

    @classmethod
    def row(cls, asp_id: str) -> Optional[Mapping[str, Any]]:
        """Return the row with one ``asp_id``, or ``None`` when the file has none."""
        return next((row for row in cls.rows() if row.get(cls.ID) == asp_id), None)

    @classmethod
    def ids_for(cls, measure_id: str) -> Tuple[str, ...]:
        """Return the ``asp_id`` of every row naming one measure, in file order: the values its ``material`` takes."""
        return tuple(str(row[cls.ID]) for row in cls.rows() if measure_id in (row.get(cls.MEASURES) or []))

    @classmethod
    def value(cls, raw: Any, where: str) -> Optional[float]:
        """Return one property's number: a scalar verbatim, a range's midpoint, ``None`` for an open range or none.

        Raises:
            ValueError: When *raw* is neither a finite number, a ``{min, max}`` mapping of numbers nor
                absent; *where* names the row and the property.
        """
        if raw is None:
            return None
        if isinstance(raw, Mapping):
            ends = (raw.get("min"), raw.get("max"))
            if set(raw) != {"min", "max"} or not all(_is_number(end) for end in ends):
                raise ValueError(f"{where} is a range {dict(raw)!r}, not {{min, max}} of numbers")
            low, high = float(ends[0]), float(ends[1])  # type: ignore[arg-type]
            return (low + high) / 2 if math.isfinite(low) and math.isfinite(high) else None
        if _is_number(raw) and math.isfinite(raw):
            return float(raw)
        raise ValueError(f"{where} is {raw!r}, neither a finite number nor a {{min, max}} range")


@dataclass(frozen=True)
class Material:
    """The physical properties of one insulation material, read from its ``materials.yaml`` row.

    ``asp_id`` names the row. Only ``thermal_conductivity_w_mk`` reaches the physics; the other four
    are recorded in the mapping report, and ``co2_footprint_a1_a3_c3_c4_kg_m2`` feeds the embodied
    carbon of ``result.json``.

    Args:
        asp_id: The row's id, as the request names it.
        thermal_conductivity_w_mk: Lambda in W/(m·K): the occurrence's declared conductivity where it
            states one, else the row's; the only property the U-value arithmetic uses.
        heat_capacity_j_kgk: Specific heat capacity in J/(kg·K), recorded only.
        density_kg_m3: Density in kg/m³, the midpoint of the row's range, recorded only.
        co2_footprint_a1_a3_c3_c4_kg_m2: EN 15804+A2 footprint per square metre.
        lifespan_years: Expected service life, recorded only.
        conductivity_declared: Whether the conductivity is the occurrence's declared one.
    """

    asp_id: str
    thermal_conductivity_w_mk: float
    heat_capacity_j_kgk: Optional[float] = None
    density_kg_m3: Optional[float] = None
    co2_footprint_a1_a3_c3_c4_kg_m2: Optional[float] = None
    lifespan_years: Optional[float] = None
    conductivity_declared: bool = False

    @classmethod
    def of(cls, asp_id: str, declared_conductivity_in_w_per_m_k: Optional[float] = None) -> "Material":
        """Build the material one request names, from its row and an optional declared conductivity.

        Example: ``Material.of("eps_rigid_board")`` has the conductivity 0.0355 W/(m·K);
        ``Material.of("eps_rigid_board", 0.031)`` has 0.031, as the catalogue says a declared
        conductivity overrides the material's typical one.

        Args:
            asp_id: The row's id, which the request validation has checked names a row.
            declared_conductivity_in_w_per_m_k: The occurrence's ``declared_thermal_conductivity_in_w_per_m_k``.

        Returns:
            The material.

        Raises:
            KeyError: When no row has the id, or the row states no finite conductivity and none was
                declared; a validated request cannot produce either.
        """
        row = MaterialTable.row(asp_id)
        if row is None:
            raise KeyError(f"{ContractFiles.MATERIALS_FILENAME} has no row {asp_id!r}")
        values = {name: MaterialTable.value(row.get(name), f"{asp_id}.{name}") for name in MaterialTable.PROPERTIES}
        conductivity = (
            float(declared_conductivity_in_w_per_m_k)
            if declared_conductivity_in_w_per_m_k is not None
            else values["thermal_conductivity_w_mk"]
        )
        if conductivity is None:
            raise KeyError(f"the row {asp_id!r} states no finite thermal_conductivity_w_mk")
        return cls(
            asp_id=asp_id,
            thermal_conductivity_w_mk=conductivity,
            heat_capacity_j_kgk=values["heat_capacity_j_kgk"],
            density_kg_m3=values["density_kg_m3"],
            co2_footprint_a1_a3_c3_c4_kg_m2=values["co2_footprint_a1_a3_c3_c4_kg_m2"],
            lifespan_years=values["lifespan_years"],
            conductivity_declared=declared_conductivity_in_w_per_m_k is not None,
        )

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Material":
        """Build a material from the object the house model stores under ``added_insulation``."""
        return cls(
            asp_id=str(raw["asp_id"]),
            thermal_conductivity_w_mk=float(raw["thermal_conductivity_w_mk"]),
            heat_capacity_j_kgk=_optional_float(raw.get("heat_capacity_j_kgk")),
            density_kg_m3=_optional_float(raw.get("density_kg_m3")),
            co2_footprint_a1_a3_c3_c4_kg_m2=_optional_float(raw.get("co2_footprint_a1_a3_c3_c4_kg_m2")),
            lifespan_years=_optional_float(raw.get("lifespan_years")),
        )


@dataclass(frozen=True)
class Layer:
    """One insulation layer a measure added to one envelope element.

    Only the house model carries layers -- ``apply`` writes one per insulation measure of the
    package, as a list, because two measures on one element are two real layers and the second is
    applied to the result of the first (calculation-request.md §7.6).

    Args:
        placement: The ``building_components`` vocabulary value naming where the layer sits.
            Provenance in this release: it does not enter the arithmetic.
        thickness_in_mm: The layer's thickness.
        material: Its material's properties.
    """

    placement: str
    thickness_in_mm: int
    material: Material

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Layer":
        """Build a layer from one ``added_insulation`` object of the renovated house."""
        return cls(
            placement=str(raw["placement"]),
            thickness_in_mm=int(raw["thickness_in_mm"]),
            material=Material.from_dict(raw["material"]),
        )


@dataclass(frozen=True)
class Element:
    """One of the five envelope elements, as the renovated house carries it.

    Every field is optional, and several belong to one element only. An absent
    ``u_value_in_watt_per_m2_per_kelvin`` keeps the U-value of the TABULA row of the variant
    ``retrofit_status`` selects (§3.3.3); an absent ``area_in_m2`` keeps the archetype's area,
    scaled to the conditioned floor area.

    Args:
        u_value_in_watt_per_m2_per_kelvin: W/(m²·K) of the element as it stands after the measures,
            or ``None`` to leave it to the TABULA row.
        area_in_m2: The element's area, or ``None`` to leave it to the TABULA row.
        added_insulation: The layers the measures added, in the order they were added.
        shape: ``roof`` only: pitched or flat, which sets the photovoltaic tilt.
        glazing_panes: ``window`` (1, 2, 3) and ``door`` (0, 2, 3) only.
        frame_material: ``window`` and ``door`` only; no HiSim parameter.
        low_emissivity_coating: ``window`` only; it enters the replacement's U-value table.
        outside_shading: ``window`` only; no HiSim parameter.
        thermocover: ``window`` only; no HiSim parameter.
    """

    u_value_in_watt_per_m2_per_kelvin: Optional[float] = None
    area_in_m2: Optional[float] = None
    added_insulation: Tuple[Layer, ...] = ()
    shape: Optional[RoofShape] = None
    glazing_panes: Optional[int] = None
    frame_material: Optional[FrameMaterial] = None
    low_emissivity_coating: Optional[bool] = None
    outside_shading: Optional[bool] = None
    thermocover: Optional[bool] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Element":
        """Build one element from its block of the renovated house."""
        layers = raw.get("added_insulation") or []
        if isinstance(layers, Mapping):
            layers = [layers]
        return cls(
            u_value_in_watt_per_m2_per_kelvin=(
                None
                if raw.get("u_value_in_watt_per_m2_per_kelvin") is None
                else float(raw["u_value_in_watt_per_m2_per_kelvin"])
            ),
            area_in_m2=None if raw.get("area_in_m2") is None else float(raw["area_in_m2"]),
            added_insulation=tuple(Layer.from_dict(layer) for layer in layers),
            shape=_member(RoofShape, raw.get("shape")),
            glazing_panes=None if raw.get("glazing_panes") is None else int(raw["glazing_panes"]),
            frame_material=_member(FrameMaterial, raw.get("frame_material")),
            low_emissivity_coating=_boolean(raw.get("low_emissivity_coating")),
            outside_shading=_boolean(raw.get("outside_shading")),
            thermocover=_boolean(raw.get("thermocover")),
        )


@dataclass(frozen=True)
class Building:
    """The building block of the house: the archetype, the geometry and the five elements.

    Args:
        tabula_building_type: The TABULA typology the inventory states, taken verbatim.
        construction_year: The year the TABULA age band is chosen by.
        absolute_conditioned_floor_area_in_m2: Heated floor area; scales every TABULA area.
        set_heating_temperature_in_celsius: The room set point, which the translator writes on the
            house's room thermostat; ``None`` when the inventory states none (the thermostat's own
            then stands, reported ``defaulted``).
        roof, facade, floor, window, door: The five envelope elements.
        number_of_storeys: Recorded; the archetype's own storey count is used.
        retrofit_status: Which TABULA variant the archetype is; ``None`` when the inventory leaves
            it out (``unrenovated``).
    """

    tabula_building_type: TabulaBuildingType
    construction_year: int
    absolute_conditioned_floor_area_in_m2: float
    roof: Element
    facade: Element
    floor: Element
    window: Element
    door: Element
    set_heating_temperature_in_celsius: Optional[float] = None
    number_of_storeys: Optional[int] = None
    retrofit_status: Optional[RetrofitStatus] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Building":
        """Build the building block from the house model."""
        storeys = raw.get("number_of_storeys")
        return cls(
            tabula_building_type=TabulaBuildingType(raw["tabula_building_type"]),
            construction_year=int(raw["construction_year"]),
            absolute_conditioned_floor_area_in_m2=float(raw["absolute_conditioned_floor_area_in_m2"]),
            roof=Element.from_dict(raw.get("roof") or {}),
            facade=Element.from_dict(raw.get("facade") or {}),
            floor=Element.from_dict(raw.get("floor") or {}),
            window=Element.from_dict(raw.get("window") or {}),
            door=Element.from_dict(raw.get("door") or {}),
            set_heating_temperature_in_celsius=_optional_float(raw.get("set_heating_temperature_in_celsius")),
            number_of_storeys=None if storeys is None else int(storeys),
            retrofit_status=_member(RetrofitStatus, raw.get("retrofit_status")),
        )


@dataclass(frozen=True)
class Occupancy:
    """Who lives in the dwelling, and how they use it.

    In the MVP none of it reaches the simulation: every household is the predefined CHR01 couple
    (decision D-C). ``pv_self_consumption_optimised`` is written by a measure only: the inventory
    has no key for it (calculation-request.md §5, item 3).

    Args:
        number_of_residents: How many people live there, the inventory's ``residents_count``.
        pv_self_consumption_optimised: Whether the household shifts loads into the sunshine.
    """

    number_of_residents: int
    pv_self_consumption_optimised: Optional[bool] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Occupancy":
        """Build the occupancy block from the house model."""
        return cls(
            number_of_residents=int(raw["number_of_residents"]),
            pv_self_consumption_optimised=_boolean(raw.get("pv_self_consumption_optimised")),
        )


@dataclass(frozen=True)
class Heating:
    """The heat generator and what is known about it.

    ``flow_temperature_in_celsius`` and the ratings describe the generator the dwelling has; a
    ``heating_system`` measure removes them, because they described the machine it replaced, and
    writes the ratings it states for the new one.

    Args:
        type_of_system: The generator, which selects the base file.
        flow_temperature_in_celsius: The heating circuit's design flow temperature, the inventory's
            ``heat_distribution_system.design_flow_temperature_in_celsius``.
        heatpump_scop_en14825_w35: The heat pump's rated SCOP for the low-temperature application.
        heatpump_scop_en14825_w55: The same for the medium-temperature application.
        power_in_watt: The rated thermal output of a generator that is no heat pump, in W.
        power_w35_in_watt: A heat pump's rated heat output at -10 °C outside and 35 °C water, in W.
        power_w55_in_watt: The same at 55 °C water, in W.
        buffer_storage_volume_in_liter: The space-heating buffer's volume, ``heating_system``'s
            ``storage_volume_in_liter``, in l.
        electric_backup_heater: Whether an electric backup heater stands beside the generator.
    """

    type_of_system: HeatGenerator
    flow_temperature_in_celsius: Optional[float] = None
    heatpump_scop_en14825_w35: Optional[float] = None
    heatpump_scop_en14825_w55: Optional[float] = None
    power_in_watt: Optional[float] = None
    power_w35_in_watt: Optional[float] = None
    power_w55_in_watt: Optional[float] = None
    buffer_storage_volume_in_liter: Optional[float] = None
    electric_backup_heater: Optional[bool] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Heating":
        """Build the heating block from the house model."""
        return cls(
            type_of_system=HeatGenerator(raw["type_of_system"]),
            flow_temperature_in_celsius=_optional_float(raw.get("flow_temperature_in_celsius")),
            heatpump_scop_en14825_w35=_optional_float(raw.get("heatpump_scop_en14825_w35")),
            heatpump_scop_en14825_w55=_optional_float(raw.get("heatpump_scop_en14825_w55")),
            power_in_watt=_optional_float(raw.get("power_in_watt")),
            power_w35_in_watt=_optional_float(raw.get("power_w35_in_watt")),
            power_w55_in_watt=_optional_float(raw.get("power_w55_in_watt")),
            buffer_storage_volume_in_liter=_optional_float(raw.get("buffer_storage_volume_in_liter")),
            electric_backup_heater=_boolean(raw.get("electric_backup_heater")),
        )


@dataclass(frozen=True)
class HotWater:
    """How domestic hot water is made and stored.

    A ``hot_water_system`` type the house model has no supply for (a gas storage heater, say) and
    the ``hot_water_tank_and_pipe_insulation`` measure on a house without a stated hot-water system
    both leave a block without a supply. ``None`` there means the translator's own default, and the
    report says so.

    Args:
        supply: Which machine makes it, or ``None`` when only a measure created the block.
        volume_heating_water_storage_in_liter: The storage volume; ``None`` leaves HiSim's own law.
        tank_and_pipe_insulated: Whether the tank and its pipes were insulated by a measure.
    """

    supply: Optional[HotWaterSupply] = None
    volume_heating_water_storage_in_liter: Optional[float] = None
    tank_and_pipe_insulated: Optional[bool] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "HotWater":
        """Build the hot-water block from the renovated house."""
        volume = raw.get("volume_heating_water_storage_in_liter")
        return cls(
            supply=_member(HotWaterSupply, raw.get("supply")),
            volume_heating_water_storage_in_liter=None if volume is None else float(volume),
            tank_and_pipe_insulated=_boolean(raw.get("tank_and_pipe_insulated")),
        )


@dataclass(frozen=True)
class PvSystem:
    """A photovoltaic installation, sized by the summed power of its face records.

    Several records of ``photovoltaic_system.faces`` are one installation of their summed power, with
    the orientation of the largest record that names a face, until the twins carry one ``PVSystem``
    per face (calculation-request.md §3.3.6, bead hisim-pv-system-per-array-3e71).

    Args:
        power_in_watt: The installation's rated peak power, which pins it; ``None`` for a building
            whose occurrence states no records, which HiSim's roof-area law sizes.
        azimuth: Degrees clockwise from north, 180 being south; ``None`` faces it south.
        tilt: Degrees from horizontal; ``None`` lays it at the roof's tilt.
    """

    power_in_watt: Optional[float] = None
    azimuth: Optional[float] = None
    tilt: Optional[float] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "PvSystem":
        """Build the photovoltaic block from the renovated house."""
        return cls(
            power_in_watt=None if raw.get("power_in_watt") is None else float(raw["power_in_watt"]),
            azimuth=None if raw.get("azimuth") is None else float(raw["azimuth"]),
            tilt=None if raw.get("tilt") is None else float(raw["tilt"]),
        )


@dataclass(frozen=True)
class Battery:
    """A household battery, sized either by its capacity or by the days it should cover.

    The ``battery_system`` occurrence -- the house's or a measure's -- writes the capacity and the
    power it states; one that states neither is sized by ``days_to_cover``, one day of the simulated
    household's electricity (calculation-request.md §3.3.6).

    Args:
        custom_battery_capacity_generic_in_kilowatt_hour: The battery's rated capacity, the size bought
            and priced; a stated state of health scales it to the usable capacity the simulation runs with.
        days_to_cover: How many days of household electricity a battery sized by days should hold.
        power_in_watt: The battery's charging and discharging power, when the house or a measure
            states it; 0.5 C of the capacity otherwise.
        state_of_health_in_percent: The usable capacity as a percent of the rated capacity, which
            the capacity or the days to cover state; ``None`` for a battery as new (100).
    """

    custom_battery_capacity_generic_in_kilowatt_hour: Optional[float] = None
    days_to_cover: Optional[int] = None
    power_in_watt: Optional[float] = None
    state_of_health_in_percent: Optional[float] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Battery":
        """Build the battery block from the renovated house."""
        capacity = raw.get("custom_battery_capacity_generic_in_kilowatt_hour")
        days = raw.get("days_to_cover")
        power = raw.get("power_in_watt")
        return cls(
            custom_battery_capacity_generic_in_kilowatt_hour=None if capacity is None else float(capacity),
            days_to_cover=None if days is None else int(days),
            power_in_watt=None if power is None else float(power),
            state_of_health_in_percent=_optional_float(raw.get("state_of_health_in_percent")),
        )


@dataclass(frozen=True)
class SolarThermal:
    """A solar thermal collector and the storage it feeds.

    Its store is the hot-water system's (``hot_water.volume_heating_water_storage_in_liter``).

    Args:
        supplies: What the collector feeds; ``None`` when the occurrence does not say, which every
            solar-thermal twin wires as hot water only.
        collector_type: Flat plate or evacuated tube; no contract field states it (§5, item 10).
        area_m2: The absorber area; HiSim's own field name, without the ``_in_``.
        azimuth: Degrees clockwise from north, 180 being south; ``None`` faces the collector south.
        tilt: Degrees from horizontal; ``None`` lays the collector at the roof's tilt.
    """

    supplies: Optional[SolarThermalSupplies] = None
    collector_type: Optional[CollectorType] = None
    area_m2: Optional[float] = None
    azimuth: Optional[float] = None
    tilt: Optional[float] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "SolarThermal":
        """Build the solar-thermal block from the house model."""
        return cls(
            supplies=_member(SolarThermalSupplies, raw.get("supplies")),
            collector_type=_member(CollectorType, raw.get("collector_type")),
            area_m2=_optional_float(raw.get("area_m2")),
            azimuth=_optional_float(raw.get("azimuth")),
            tilt=_optional_float(raw.get("tilt")),
        )


@dataclass(frozen=True)
class House:
    """The whole dwelling, typed, as it stands after the measures were applied.

    An absent optional block is ``None`` rather than an empty object, because "no battery" and
    "a battery nobody said anything about" are different houses and the switch table of §7.4 of
    the spec reads the difference. It is HiSim's model of the house, built from the inventory by
    :class:`hisim.renovisor.apply.InventoryHouse`; the request's paths are :class:`InventoryPaths`'.

    Args:
        building: The archetype, the geometry and the five envelope elements.
        occupancy: Who lives there.
        heating: The heat generator.
        heat_distribution: How the heat reaches the rooms; ``None`` for a house without a water
            circuit (``heat_distribution_system: none`` beside electric heating) or one whose
            inventory says nothing (null), which the translator defaults.
        hot_water: How hot water is made; ``None`` means the translator's own default applies.
        ventilation, temperature_control, appliances: The three optional blocks that carry one or
            two fields each; the inventory states the ventilation type, a measure writes the rest.
        pv_system, battery, solar_thermal_system: The three optional devices. The household's cars
            (``vehicles``) reach no part of the house model: HiSim simulates no car yet.
    """

    building: Building
    occupancy: Occupancy
    heating: Heating
    heat_distribution: Optional[HeatDistributionType] = None
    hot_water: Optional[HotWater] = None
    ventilation_type: Optional[VentilationType] = None
    air_tightness: Optional[AirTightness] = None
    temperature_control: Optional[TemperatureControl] = None
    white_appliances: Optional[WhiteAppliances] = None
    pv_system: Optional[PvSystem] = None
    battery: Optional[Battery] = None
    solar_thermal_system: Optional[SolarThermal] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "House":
        """Build the typed house from the renovated house dictionary.

        Args:
            raw: The house model of a validated request, after ``apply`` has written the measures
                into a copy of it.

        Returns:
            The typed view every later step reads. Nothing is defaulted here: an absent block
            stays absent, and :mod:`hisim.renovisor.translate` is what names the defaults and
            reports them.
        """
        ventilation = raw.get("ventilation") or {}
        control = raw.get("temperature_control") or {}
        appliances = raw.get("appliances") or {}
        return cls(
            building=Building.from_dict(raw["building"]),
            occupancy=Occupancy.from_dict(raw["occupancy"]),
            heating=Heating.from_dict(raw["heating"]),
            heat_distribution=_member(HeatDistributionType, (raw.get("heat_distribution") or {}).get("type_of_system")),
            hot_water=cls._block(HotWater, raw.get("hot_water")),
            ventilation_type=_member(VentilationType, ventilation.get("type_of_system")),
            air_tightness=_member(AirTightness, ventilation.get("air_tightness")),
            temperature_control=_member(TemperatureControl, control.get("type_of_system")),
            white_appliances=_member(WhiteAppliances, appliances.get("white_appliances")),
            pv_system=cls._block(PvSystem, raw.get("pv_system")),
            battery=cls._block(Battery, raw.get("battery")),
            solar_thermal_system=cls._block(SolarThermal, raw.get("solar_thermal_system")),
        )

    @classmethod
    def _block(cls, kind: Any, raw: Any) -> Any:
        """Build one optional block, or return ``None`` when the request does not carry it."""
        return None if raw is None else kind.from_dict(raw)

    def element(self, name: str) -> Element:
        """Return one envelope element by its request name.

        Args:
            name: ``roof``, ``facade``, ``floor``, ``window`` or ``door``.

        Returns:
            The element block.

        Raises:
            AttributeError: When the name is not one of the five.
        """
        element: Element = getattr(self.building, name)
        return element


@dataclass(frozen=True)
class Measure:
    """One catalogue measure occurrence of a package, or of a house's ``already_performed_measures``.

    Args:
        id: The catalogue id.
        options: The option values by name, with a ``material`` option already built into a
            :class:`Material` from its row (and the occurrence's declared conductivity, where it
            states one).
        stage_zero: Whether the occurrence describes what the building already has, rather than
            what a plan installs; the measure functions read some options differently for the two
            (:class:`hisim.renovisor.apply.MeasureRegistry`).
    """

    id: str
    options: Mapping[str, Any]
    stage_zero: bool = False

    #: The option that overrides the conductivity of the material row the ``material`` option names.
    DECLARED_CONDUCTIVITY: ClassVar[str] = "declared_thermal_conductivity_in_w_per_m_k"

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Measure":
        """Build one planned measure from its package entry, expanding a material option."""
        return cls.of_occurrence(str(raw["id"]), raw.get("options") or {}, stage_zero=False)

    @classmethod
    def of_occurrence(cls, measure_id: str, options: Mapping[str, Any], stage_zero: bool) -> "Measure":
        """Build one occurrence from its options, dropping unstated (null) ones and expanding a material.

        Example: ``of_occurrence("external_insulation", {"material": "eps_rigid_board", "thickness_in_mm": 120},
        stage_zero=False)`` carries a :class:`Material` of conductivity 0.0355 W/(m·K).

        Args:
            measure_id: The catalogue id.
            options: The occurrence's options as the request states them; a null option is not
                stated (rule 3).
            stage_zero: Whether it is an ``already_performed_measures`` occurrence.

        Returns:
            The occurrence.
        """
        built: Dict[str, Any] = {}
        declared = options.get(cls.DECLARED_CONDUCTIVITY)
        for name, value in options.items():
            if value is None:
                continue
            spec = CatalogueTable.option(measure_id, str(name))
            if spec is not None and spec.value_type is ValueType.MATERIAL and isinstance(value, str):
                built[str(name)] = Material.of(value, None if declared is None else float(declared))
            else:
                built[str(name)] = value
        return cls(id=measure_id, options=built, stage_zero=stage_zero)


@dataclass(frozen=True)
class Request:
    """One validated calculation request: where the house is, what it is, and what to do to it.

    Args:
        schema_version: The request schema version; ``2``.
        country: The country the dwelling stands in.
        postcode: Recorded in the mapping report; there is one weather station per country.
        house: The house as the inventory states it, typed: before the package.
        measures: The package, in the order it is applied.
        document: The validated body as it arrived, which the content hash is computed over and the
            mapping report accounts for leaf by leaf.
        house_document: The house model as plain dictionaries, which ``apply`` deep-copies and every
            later step reads (:class:`hisim.renovisor.apply.InventoryHouse`).
    """

    schema_version: int
    country: Country
    postcode: Optional[str]
    house: House
    measures: Tuple[Measure, ...]
    document: Mapping[str, Any]
    house_document: Mapping[str, Any]

    #: The one schema version this release reads (decision of 2026-12-04: no v1 beside v2).
    SCHEMA_VERSION: ClassVar[int] = 2

    @classmethod
    def parse(cls, document: Any) -> "Request":
        """Validate one document and return the typed request.

        Args:
            document: The parsed request, as JSON or YAML produced it.

        Returns:
            The typed request.

        Raises:
            RequestError: With every problem of every step that ran (§6). A step runs only when the
                ones before it found nothing, because a check reading a value an earlier step refused
                would report the same fault twice in different words: the wrapper (and the schema
                version alone, for a body of another version), the contract triple, the inventory's
                schema, then the cross-statement rules and the semantic checks together.
        """
        from hisim.renovisor.apply import InventoryHouse  # pylint: disable=import-outside-toplevel

        version = SchemaProblems.first_version_problem(document)
        if version is not None:
            raise RequestError([version], structural=True)
        structural = SchemaProblems.of(document)
        if structural:
            raise RequestError(structural, structural=True)
        contract = ContractVersion.problems(document[InventoryPaths.CONTRACT])
        if contract:
            raise RequestError(contract)
        inventory = InventorySchema.problems(document[InventoryPaths.ROOT])
        if inventory:
            raise RequestError(inventory, structural=True)
        semantic = InventoryRules.of(document[InventoryPaths.ROOT]) + SemanticChecks.of(document)
        if semantic:
            raise RequestError(semantic)
        location = document[InventoryPaths.ROOT].get("location") or {}
        postcode = location.get("eircode_or_postcode")
        house_document = InventoryHouse.of(document[InventoryPaths.ROOT])
        return cls(
            schema_version=int(document[InventoryPaths.SCHEMA_VERSION]),
            country=Country(location["country_code"]),
            postcode=None if postcode is None else str(postcode),
            house=House.from_dict(house_document),
            measures=tuple(Measure.from_dict(entry) for entry in document[InventoryPaths.PACKAGE]["measures"]),
            document=document,
            house_document=house_document,
        )

    def content_hash(self) -> str:
        """Return the first 16 hexadecimal characters of the SHA-256 of the canonical request.

        Canonical means object keys sorted recursively, no insignificant whitespace and UTF-8 --
        the same recipe the backend uses for the job id (§2.2), so the energy-system file's name is
        recognisable in a job directory and two requests differing only in key order produce the
        same file.

        Returns:
            Sixteen lowercase hexadecimal characters.
        """
        return self.hash_of(self.document)

    @staticmethod
    def hash_of(document: Any) -> str:
        """Return :meth:`content_hash` of a raw document, valid or not.

        The one place the recipe is written, so a document the validation refuses -- which the
        path-verification harness caches by the same key -- has a key as well.

        Args:
            document: The request body.

        Returns:
            Sixteen lowercase hexadecimal characters.
        """
        import hashlib  # pylint: disable=import-outside-toplevel

        canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class ContractVersion:
    """The ``contract`` block against the contract triple this release vendors (§3.2, §6 step 1).

    A release implements exactly one revision of the three contract files, recorded in
    ``PINNED.yaml``; a body written against another is refused, never read against a neighbouring
    revision (the contract's ``MaterialsVersion`` rule).
    """

    @classmethod
    def problems(cls, contract: Mapping[str, Any]) -> Tuple[Problem, ...]:
        """Return one ``contract.version.unsupported`` problem per field that differs from the vendored triple.

        Args:
            contract: The request's ``contract`` block, structurally valid.

        Returns:
            The problems, each naming the field, the stated hash and the one this release implements.
        """
        implemented = ContractFiles.contract_versions()
        commit = ContractFiles.contract_commit()
        return tuple(
            Problem(
                path=f"{InventoryPaths.CONTRACT}.{name}",
                code=ProblemCode.CONTRACT_VERSION_UNSUPPORTED,
                message=(
                    f"this release implements the contract files of renovisor-api-contract {commit[:7]}, whose "
                    f"{name} is {implemented[name]}; the body states {contract.get(name)!r}. The implemented "
                    "triple is " + ", ".join(f"{field}={value}" for field, value in implemented.items())
                ),
                accepted=(implemented[name],),
            )
            for name in implemented
            if contract.get(name) != implemented[name]
        )


def _member(vocabulary: Any, raw: Any) -> Any:
    """Return the member of *vocabulary* whose value is *raw*, or ``None`` when *raw* is absent."""
    return None if raw is None else vocabulary(raw)


def _optional_float(raw: Any) -> Optional[float]:
    """Return a stated number as a float, or ``None`` when the request leaves it out."""
    return None if raw is None else float(raw)


def _boolean(raw: Any) -> Optional[bool]:
    """Return a boolean as itself, or ``None`` when the request did not carry the field."""
    return None if raw is None else bool(raw)


def _is_number(value: Any) -> bool:
    """Return whether a value is an int or a float, a boolean never being one."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _as_float(value: Union[int, float]) -> float:
    """Return a number of the request as a float, an integer too large for one as infinity of its sign.

    Example: ``_as_float(3)`` is ``3.0``, ``_as_float(-10**400)`` is ``-inf``.
    Python reads any number of digits into an ``int``, and ``float()`` raises ``OverflowError`` on one
    of more than about 308 digits; the checks that read a number refuse a non-finite one instead.
    """
    try:
        return float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf


@dataclass(frozen=True)
class Bound:
    """One numeric bound of HiSim's own table, with the reason it is there.

    Args:
        low: The lowest accepted value, or ``None`` for no lower bound.
        high: The highest accepted value, or ``None`` for no upper bound.
        low_exclusive: Whether *low* itself is refused (a U-value above 0).
        high_exclusive: Whether *high* itself is refused.
        origin: Where the bound comes from, in a phrase: a catalogue note, v1's request schema,
            an owner decision.
    """

    low: Optional[float]
    high: Optional[float]
    low_exclusive: bool = False
    high_exclusive: bool = False
    origin: str = "v1's request schema"

    def holds(self, value: Union[int, float]) -> bool:
        """Return whether a number lies within the bound.

        Infinity, ``NaN`` and an integer too large for a float never do: none of them is a number the
        translator can compute with, whatever the bound.
        """
        value = _as_float(value)
        if not math.isfinite(value):
            return False
        if self.low is not None and (value < self.low or (self.low_exclusive and value == self.low)):
            return False
        if self.high is not None and (value > self.high or (self.high_exclusive and value == self.high)):
            return False
        return True

    def describe(self) -> str:
        """Return the bound as a person reads it, e.g. ``0 < x <= 10`` or ``x >= 1``."""
        parts: List[str] = []
        if self.low is not None:
            parts.append(f"{self.low:g} {'<' if self.low_exclusive else '<='} ")
        parts.append("x")
        if self.high is not None:
            parts.append(f" {'<' if self.high_exclusive else '<='} {self.high:g}")
        return "".join(parts)

    def published(self) -> Dict[str, float]:
        """Return the bound as the capability document publishes it: JSON Schema's four keywords.

        Example: ``Bound(0, 10, low_exclusive=True).published()`` is ``{"exclusiveMinimum": 0, "maximum": 10}``.
        """
        bounds: Dict[str, float] = {}
        if self.low is not None:
            bounds["exclusiveMinimum" if self.low_exclusive else "minimum"] = self.low
        if self.high is not None:
            bounds["exclusiveMaximum" if self.high_exclusive else "maximum"] = self.high
        return bounds


class Bounds:
    """HiSim's table of numeric bounds (calculation-request.md §6 step 4), enforced and published.

    The contract states most numeric bounds in its notes only -- every measure option's -- so HiSim
    keeps its own table: the catalogue's prose bound where a note states one, v1's request-schema
    bound otherwise. A value outside is ``range.exceeded``. The schemas carry a few bounds of their
    own, which steps 1 and 2 enforce before this table is read: the wrapper bounds the applicant's
    household size and income and the cost-band ends, the resolved inventory the number of storeys,
    the facade's cavity width and the fields of the roof's faces. The capability document
    publishes this table and, where it has no entry, those schema bounds (§9,
    :meth:`hisim.renovisor.capabilities.Aggregation.field_bound`).

    Two halves. :attr:`BY_PATH` bounds the inventory leaves outside ``already_performed_measures``,
    by request path (``[]`` standing for every record of a list). :attr:`BY_ITEM` bounds measure
    options by measure item (``measure.option`` or ``measure.option.field`` for a record field): a
    stage-0 occurrence and a planned measure are one object (route E), so one bound holds for both,
    except where :attr:`STAGE_ZERO_ITEM` gives the building's occurrence its own (an existing
    insulation layer may be 1 mm thick, a planned one at least 10 mm).
    """

    #: Every installation year: v1's bound.
    YEAR: ClassVar[Bound] = Bound(1900, 2100)

    #: A U-value: above 0, at most 10 W/(m²K).
    U_VALUE: ClassVar[Bound] = Bound(0, 10, low_exclusive=True)

    #: An area: not negative.
    AREA: ClassVar[Bound] = Bound(0, None)

    #: A percentage of 0 to 100.
    PERCENT: ClassVar[Bound] = Bound(0, 100)

    #: The inventory leaves outside ``already_performed_measures``.
    BY_PATH: ClassVar[Dict[str, Bound]] = {
        InventoryPaths.CONSTRUCTION_YEAR: Bound(1700, 2100),
        # The conditioned floor areas HiSim simulates, both ends inclusive and for every typology
        # (renovisorissues #75, owner decisions of 2026-09-28 and 2026-09-29): outside it the
        # generator and the hot-water storage sized from the area leave what their models hold for.
        InventoryPaths.CONDITIONED_FLOOR_AREA: Bound(20, 1000, origin="renovisorissues #75"),
        InventoryPaths.NUMBER_OF_STOREYS: Bound(1, 6),
        # A dwelling nobody lives in states 0 since contract a2dc2f4; every household HiSim simulates has
        # at least one resident, so 0 stays refused.
        InventoryPaths.RESIDENTS: Bound(1, 12, origin="v1's request schema; HiSim simulates an occupied dwelling"),
        **{
            f"{InventoryPaths.ENVELOPE}.{block}.u_value_in_watt_per_m2_per_kelvin": Bound(0, 10, low_exclusive=True)
            for block in ("roof", "facade", "floor")
        },
        **{f"{InventoryPaths.ENVELOPE}.{block}.installation_year": Bound(1900, 2100) for block in ("roof", "facade", "floor")},
        **{
            f"{InventoryPaths.ENVELOPE}.{block}.area_in_m2": Bound(0, None)
            for block in ("roof", "facade", "floor", "window", "door")
        },
    }

    #: The measures whose layer goes on an envelope element and whose thickness the table bounds.
    INSULATION_MEASURES: ClassVar[Tuple[str, ...]] = (
        "external_insulation", "internal_dry_lining_insulation", "internal_thermal_plaster_insulation",
        "cavity_wall_insulation", "basement_ceiling_insulation", "basement_internal_insulation",
        "basement_external_insulation", "external_foundation_insulation", "solid_ground_floor_insulation",
        "suspended_ground_floor_insulation", "warm_roof_insulation", "rafter_insulation", "room_in_roof_insulation",
        "rolled_out_attic_insulation", "top_floor_ceiling_insulation",
    )

    #: The insulation measures that state a layer's thickness: all but the cavity fill, whose
    #: thickness is the cavity's width times its ``fill_extent_in_percent`` (contract ``7df3b02``).
    LAYER_THICKNESS_MEASURES: ClassVar[Tuple[str, ...]] = tuple(
        measure_id for measure_id in INSULATION_MEASURES if measure_id != "cavity_wall_insulation"
    )

    #: The measures whose ``faces`` records name a face of ``roof.faces`` (contract ``a2dc2f4``).
    FACE_MEASURES: ClassVar[Tuple[str, ...]] = ("photovoltaic_system", "solar_thermal_system")

    #: A face record's azimuth, from the catalogue's note: from 0 to below 360 degrees.
    FACE_AZIMUTH: ClassVar[Bound] = Bound(0, 360, high_exclusive=True, origin="the catalogue's note")

    #: A face record's tilt, from the catalogue's note: from 0 (flat) to 90 degrees.
    FACE_TILT: ClassVar[Bound] = Bound(0, 90, origin="the catalogue's note")

    #: A face record's share of its face's area, from the catalogue's note: from 0.1 to 100 percent.
    FACE_SHARE: ClassVar[Bound] = Bound(0.1, 100, origin="the catalogue's note")

    #: One photovoltaic face record's peak power, and the summed power of an installation's records:
    #: the assembly range of ``pv/array.power_in_watt``, whose lower end keeps the battery AUTO
    #: sizing laws (0.5 W/Wp and 1 kWh/kWp) inside their assembly ranges (D35).
    PV_FACE_POWER_IN_WATT: ClassVar[Bound] = Bound(
        200,
        100000,
        origin="the catalogue's note; the array assembly's power box keeps battery AUTO sizing in range (D35)",
    )

    #: The collector area a set of collector face records derives (each record's share of its face's
    #: area, summed): the assembly range of ``heating/solar_thermal.area_in_m2`` (D35). A face's
    #: area has no positive maximum in the contract, so the derived sum is validated here.
    COLLECTOR_AREA_IN_M2: ClassVar[Bound] = Bound(
        0.01,
        100,
        origin="measured against the collector assembly's area range (D35)",
    )

    #: Measure options, for the building's occurrences and the plan's alike.
    BY_ITEM: ClassVar[Dict[str, Bound]] = {
        **{
            f"{measure_id}.thickness_in_mm": Bound(10, 500)
            for measure_id in LAYER_THICKNESS_MEASURES
        },
        **{
            f"{measure_id}.declared_thermal_conductivity_in_w_per_m_k": Bound(
                0, None, low_exclusive=True, origin="the catalogue's note"
            )
            for measure_id in INSULATION_MEASURES
        },
        "cavity_wall_insulation.fill_extent_in_percent": Bound(0, 100, low_exclusive=True, origin="the catalogue's note"),
        "windows.u_value_in_watt_per_m2_per_kelvin": U_VALUE,
        "external_doors.u_value_in_watt_per_m2_per_kelvin": U_VALUE,
        "temperature_setpoints.heating_setpoint_in_celsius": Bound(12, 28),
        "heat_distribution_system.design_flow_temperature_in_celsius": Bound(20, 90),
        "heating_system.scop_en14825_w35": Bound(2.5, 10, origin="measured against the W35 assembly range (D35)"),
        "heating_system.scop_en14825_w55": Bound(2.0, 10, origin="measured against the W55 assembly range (D35)"),
        "heating_system.power_in_watt": Bound(2000, 40000, origin="HiSim: tested at the request's generator-power edges (D35)"),
        **{
            f"heating_system.{name}": Bound(
                1,
                40000,
                origin="HiSim: tested at the request's heat-pump power edges (D35)",
            )
            for name in ("power_w35_in_watt", "power_w55_in_watt")
        },
        "heating_system.storage_volume_in_liter": Bound(50, 1000, origin="HiSim: tested at the request's buffer-volume edges (D35)"),
        "hot_water_system.storage_volume_in_liter": Bound(5, 500, origin="the catalogue's note"),
        "ventilation_system.heat_recovery_efficiency_in_percent": Bound(0, 100, origin="the catalogue's note"),
        "photovoltaic_system.faces.azimuth_in_degree": FACE_AZIMUTH,
        "photovoltaic_system.faces.tilt_in_degree": FACE_TILT,
        "photovoltaic_system.faces.used_area_in_percent": FACE_SHARE,
        "solar_thermal_system.faces.azimuth_in_degree": FACE_AZIMUTH,
        "solar_thermal_system.faces.tilt_in_degree": FACE_TILT,
        "solar_thermal_system.faces.used_area_in_percent": FACE_SHARE,
        "photovoltaic_system.faces.power_in_watt": PV_FACE_POWER_IN_WATT,
        "photovoltaic_system.faces.remaining_performance_in_percent": Bound(0, 100, low_exclusive=True, origin="the catalogue's note"),
        "battery_system.capacity_in_kwh": Bound(0.2, 200, origin="HiSim: tested at the request's capacity edges (D35)"),
        "battery_system.power_in_watt": Bound(100, 100000, origin="HiSim: tested at the request's power edges (D35)"),
        "battery_system.state_of_health_in_percent": Bound(
            4,
            100,
            origin="HiSim: keeps a rated 0.2 kWh battery's usable capacity at the measured 0.008 kWh minimum (D35)",
        ),
        "solar_thermal_system.faces.power_in_watt": Bound(1, None, origin="the catalogue's note"),
        "air_conditioners.cooling_rating_points.capacity_in_watt": Bound(0, 50000),
        "air_conditioners.heating_rating_points.capacity_in_watt": Bound(0, 50000),
        "vehicles.cars.construction_year": YEAR,
    }

    #: The building's occurrences where its bound differs from the plan's.
    STAGE_ZERO_ITEM: ClassVar[Dict[str, Bound]] = {
        f"{measure_id}.thickness_in_mm": Bound(1, None, origin="the catalogue's note")
        for measure_id in LAYER_THICKNESS_MEASURES
    }

    @classmethod
    def of_item(cls, item: str, stage_zero: bool) -> Optional[Bound]:
        """Return the bound of one measure item, or ``None`` when the table has none.

        Every ``installation_year`` (an option or a record field) is bounded by :attr:`YEAR`.

        Args:
            item: ``measure.option`` or ``measure.option.field``.
            stage_zero: Whether the value is the building's occurrence rather than the plan's.
        """
        if stage_zero and item in cls.STAGE_ZERO_ITEM:
            return cls.STAGE_ZERO_ITEM[item]
        if item.endswith(".installation_year"):
            return cls.YEAR
        return cls.BY_ITEM.get(item)

    @classmethod
    def of_path(cls, path: str) -> Optional[Bound]:
        """Return the bound of one inventory path outside ``already_performed_measures``, or ``None``."""
        return cls.BY_PATH.get(InventoryPaths.INDEX.sub("[]", path))

    @classmethod
    def problems(cls, document: Mapping[str, Any]) -> List[Problem]:
        """Return one ``range.exceeded`` problem per number of the inventory and the package outside its bound.

        Args:
            document: The request, structurally valid.

        Returns:
            The problems, in path order: the inventory's, then the package's.
        """
        problems: List[Problem] = []
        for path, value in _leaves(document[InventoryPaths.ROOT], InventoryPaths.ROOT):
            if not _is_number(value):
                continue
            item = InventoryPaths.measure_item(path)
            bound = cls.of_item(item, stage_zero=True) if item is not None else cls.of_path(path)
            problems.extend(cls._check(path, value, bound))
        for index, entry in enumerate(document[InventoryPaths.PACKAGE]["measures"]):
            prefix = f"{InventoryPaths.package_measure(index)}.options"
            for path, value in _leaves(entry.get("options") or {}, prefix):
                if not _is_number(value):
                    continue
                item = InventoryPaths.INDEX.sub("", f"{entry['id']}.{path[len(prefix) + 1:]}")
                problems.extend(cls._check(path, value, cls.of_item(item, stage_zero=False)))
        return problems

    @classmethod
    def _check(cls, path: str, value: Union[int, float], bound: Optional[Bound]) -> List[Problem]:
        """Return the one problem of a number outside its bound or not finite, or nothing.

        A number that is infinite or ``NaN``, or an integer too large for a float (more than about
        308 digits), is refused whether or not its leaf has a bound: no bound can be compared with
        it, and the translator computes in floats.
        Example: a ``construction_year`` of ``10**400`` and an area of ``1.0e+400``, which YAML reads
        as infinity, are both ``range.exceeded``.

        Args:
            path: The request path of the number.
            value: The number, an ``int`` or a ``float`` as the parser read it.
            bound: The leaf's bound, or ``None`` when the table has none.

        Returns:
            The one ``range.exceeded`` problem, or an empty list.
        """
        number = _as_float(value)
        if not math.isfinite(number):
            described = "an integer too large for a floating-point number" if isinstance(value, int) else f"{number}"
            return [Problem(path=path, code=ProblemCode.RANGE_EXCEEDED, message=f"{path} is {described}; HiSim accepts only finite numbers")]
        if bound is None or bound.holds(number):
            return []
        return [
            Problem(
                path=path,
                code=ProblemCode.RANGE_EXCEEDED,
                message=f"{path} is {number:g}, outside HiSim's bound {bound.describe()} ({bound.origin})",
            )
        ]


class FaceRecords:
    """The face records of ``photovoltaic_system`` and ``solar_thermal_system`` against the roof's faces (contract ``a2dc2f4``).

    A record names a face of ``building_config.envelope_details.roof.faces`` by its azimuth and tilt,
    or names none (an installation known only by its power). The translator orients each system by
    the face its largest record names and takes a collector's area as its record's share of the face's
    ``area_in_m2`` (:class:`hisim.renovisor.apply.MeasureRegistry`), so it needs the face a record
    names to be one face it can find. Of the contract's refusals on faces this class implements the
    ones that make that lookup fail or the collector's area unknowable; the rest are left to the
    backend's contract validation (calculation-request.md §6, where each is listed with its reason).
    Example: a plan's ``faces: [{azimuth_in_degree: 90, tilt_in_degree: 30, ...}]`` on a roof whose
    only face is ``{azimuth_in_degree: 180, tilt_in_degree: 30}`` is ``inventory.contradiction``.
    """

    #: The two fields that name a face, stated together or not at all.
    ORIENTATION: ClassVar[Tuple[str, str]] = ("azimuth_in_degree", "tilt_in_degree")

    #: The record field stating the share of its face's area the record covers.
    SHARE: ClassVar[str] = "used_area_in_percent"

    #: The roof face's field the share is a share of.
    FACE_AREA: ClassVar[str] = "area_in_m2"

    #: The measures whose share the translator reads against the face's area: a collector's area is
    #: its record's share of the face (:meth:`hisim.renovisor.apply.MeasureRegistry.solar_thermal_system`).
    #: A PV record's power is stated, so its share has no target.
    AREA_MEASURES: ClassVar[Tuple[str, ...]] = ("solar_thermal_system",)

    @classmethod
    def face_of(cls, record: Mapping[str, Any]) -> Optional[Tuple[float, float]]:
        """Return the ``(azimuth, tilt)`` a record names, or ``None`` when it does not state both as numbers.

        Example: ``face_of({"azimuth_in_degree": 180, "tilt_in_degree": 30})`` is ``(180.0, 30.0)``;
        the record of an installation known only by its power, ``{"power_in_watt": 2400}``, gives ``None``.
        """
        azimuth, tilt = (record.get(name) for name in cls.ORIENTATION)
        if not (_is_number(azimuth) and _is_number(tilt)):
            return None
        return _as_float(cast(float, azimuth)), _as_float(cast(float, tilt))

    @classmethod
    def roof_faces(cls, inventory: Mapping[str, Any]) -> List[Mapping[str, Any]]:
        """Return the roof faces one inventory lists, every entry that is an object; an empty list when it lists none."""
        faces = _read(inventory, "building_config.envelope_details.roof.faces")
        return [face for face in faces if isinstance(face, Mapping)] if isinstance(faces, list) else []

    @classmethod
    def find(cls, faces: Sequence[Mapping[str, Any]], record: Mapping[str, Any]) -> Optional[int]:
        """Return the position in *faces* of the face a record names, or ``None`` when it names none or none listed.

        Example: with ``faces = [{"azimuth_in_degree": 90, "tilt_in_degree": 30}, {"azimuth_in_degree": 180,
        "tilt_in_degree": 30}]``, the record ``{"azimuth_in_degree": 180.0, "tilt_in_degree": 30}`` gives 1.
        """
        named = cls.face_of(record)
        if named is None:
            return None
        return next((index for index, face in enumerate(faces) if cls.face_of(face) == named), None)

    @classmethod
    def duplicate_faces(cls, inventory: Mapping[str, Any]) -> List[Problem]:
        """Refuse a second roof face with the azimuth and tilt of an earlier one: the face a record names would be ambiguous.

        The contract refuses it too ("surfaces facing the same way are one face"). The problem is
        ``inventory.contradiction`` at the later entry, naming the earlier one.
        """
        problems: List[Problem] = []
        seen: Dict[Tuple[float, float], int] = {}
        for index, face in enumerate(cls.roof_faces(inventory)):
            named = cls.face_of(face)
            if named is None:
                continue
            if named in seen:
                problems.append(
                    Problem(
                        path=f"{InventoryPaths.ROOF_FACES}[{index}]",
                        code=ProblemCode.INVENTORY_CONTRADICTION,
                        message=(
                            f"two roof faces face azimuth {named[0]:g}°, tilt {named[1]:g}°, and surfaces facing the same way are "
                            f"one face (beside {InventoryPaths.ROOF_FACES}[{seen[named]}])"
                        ),
                    )
                )
            else:
                seen[named] = index
        return problems

    @classmethod
    def problems(cls, inventory: Mapping[str, Any], measure_id: str, records: Any, path: str) -> List[Problem]:
        """Return the problems of one occurrence's face records against the inventory's roof faces.

        Per record: an azimuth without a tilt, or a tilt without an azimuth, is ``measure.option.missing``
        at the missing field; a face the roof does not list is ``inventory.contradiction``. For a
        collector (:attr:`AREA_MEASURES`), whose area is its share of the face, a share on a record that
        names no face is ``measure.option.missing`` at its azimuth, and a share of a face whose area is 0
        is ``inventory.contradiction``. The collector's known areas are summed as the translator sums
        them and refused with ``range.exceeded`` when the total leaves :attr:`Bounds.COLLECTOR_AREA_IN_M2`.

        Args:
            inventory: The request's ``home_inventory``.
            measure_id: ``photovoltaic_system`` or ``solar_thermal_system``.
            records: The occurrence's ``faces``; anything but a list of objects is refused elsewhere.
            path: The request path of the ``faces`` option.

        Returns:
            The problems, record by record.
        """
        if not isinstance(records, list):
            return []
        faces = cls.roof_faces(inventory)
        problems: List[Problem] = []
        for index, record in enumerate(records):
            if not isinstance(record, Mapping):
                continue
            where = f"{path}[{index}]"
            stated = [name for name in cls.ORIENTATION if name in record]
            if len(stated) == 1:
                missing = next(name for name in cls.ORIENTATION if name not in record)
                problems.append(
                    Problem(
                        path=f"{where}.{missing}",
                        code=ProblemCode.MEASURE_OPTION_MISSING,
                        message=f"a record of 'faces' of '{measure_id}' names its face by azimuth and tilt together, or names none",
                    )
                )
                continue
            named = cls.face_of(record)
            found = cls.find(faces, record)
            if named is not None and found is None:
                problems.append(
                    Problem(
                        path=where,
                        code=ProblemCode.INVENTORY_CONTRADICTION,
                        message=(
                            f"the record names the face azimuth {named[0]:g}°, tilt {named[1]:g}°, which the roof does not list "
                            f"(beside {InventoryPaths.ROOF_FACES})"
                        ),
                    )
                )
            if measure_id not in cls.AREA_MEASURES or cls.SHARE not in record:
                continue
            if named is None:
                problems.append(
                    Problem(
                        path=f"{where}.{cls.ORIENTATION[0]}",
                        code=ProblemCode.MEASURE_OPTION_MISSING,
                        message=f"a record stating '{cls.SHARE}' names the face it is a share of: the collector's area is that share of the face",
                    )
                )
            elif found is not None and faces[found].get(cls.FACE_AREA) == 0:
                problems.append(
                    Problem(
                        path=f"{where}.{cls.SHARE}",
                        code=ProblemCode.INVENTORY_CONTRADICTION,
                        message=f"a share of a face that can carry no collector (beside {InventoryPaths.ROOF_FACES}[{found}].{cls.FACE_AREA} = 0)",
                    )
                )
        if measure_id in cls.AREA_MEASURES:
            problems.extend(cls._derived_area_problems(faces, records, path))
        return problems

    @classmethod
    def _derived_area_problems(cls, faces: Sequence[Mapping[str, Any]], records: Any, path: str) -> List[Problem]:
        """Refuse a collector's summed face-record area outside the solar-thermal assembly's area range.

        The translator sums each record's share of its face's ``area_in_m2`` into one collector area
        (``MeasureRegistry.collector_faces``); a face's area has no positive maximum in the contract,
        so a sum of valid individual records can still leave the assembly range. A record whose
        share names no face, states no share, or whose face states no positive finite area adds no
        known area here, as it adds none to the translator's sum; its own problem is reported above.
        """
        if not isinstance(records, list):
            return []
        areas: List[float] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            share = record.get(cls.SHARE)
            found = cls.find(faces, record)
            if not _is_number(share) or found is None:
                continue
            share_in_percent = _as_float(cast(Union[int, float], share))
            if not Bounds.FACE_SHARE.holds(share_in_percent):
                continue
            area = faces[found].get(cls.FACE_AREA)
            if not _is_number(area):
                continue
            area_in_m2 = _as_float(cast(Union[int, float], area))
            if not math.isfinite(area_in_m2) or area_in_m2 <= 0.0:
                continue
            areas.append(share_in_percent / 100.0 * area_in_m2)
        if not areas:
            return []
        total_in_m2 = math.fsum(areas)
        bound = Bounds.COLLECTOR_AREA_IN_M2
        if bound.holds(total_in_m2):
            return []
        return [
            Problem(
                path=path,
                code=ProblemCode.RANGE_EXCEEDED,
                message=(
                    f"the collector's face records cover {total_in_m2:g} m2, outside HiSim's bound "
                    f"{bound.describe()} ({bound.origin})"
                ),
            )
        ]


class InventoryRules:
    """The contract's cross-statement rules on a home inventory (§6 step 3), ``inventory.contradiction``.

    ``homeinventory.yaml`` (contract ``7df3b02``) lists them in the description of
    ``already_performed_measures`` and of the facade, and ``measures.yaml`` in the notes of
    ``cavity_wall_insulation``, ``hot_water_system`` and ``air_conditioners``. Each is one method here,
    and each problem names both statements. What the inventory leaves unstated contradicts nothing.
    The rules the contract leaves open are implemented as written: "without emitters" is
    ``heat_distribution_system: none`` (not null), and only the hot-water options say which kind they
    apply to. Which generator a combi sits beside is no rule here since ``7df3b02``: the contract
    leaves it to the feasibility rules, and the translator models a combi as a cylinder its
    generator heats, whatever the generator.
    """

    #: An insulation measure on the building -> (the inventory path the building states, the values
    #: that contradict it, the phrase the message uses). Contract: "A measure also has to fit the
    #: building as stated".
    FITS: ClassVar[Dict[str, Tuple[str, Tuple[Any, ...], str]]] = {
        "rafter_insulation": ("building_config.envelope_details.roof.shape", ("flat",), "a roof that is not flat"),
        "rolled_out_attic_insulation": (
            "building_config.general.attic", ("none", "conditioned"), "an attic that is unconditioned",
        ),
        "top_floor_ceiling_insulation": ("building_config.general.attic", ("conditioned",), "an attic that is not conditioned"),
        "basement_ceiling_insulation": (
            "building_config.general.basement", ("none", "conditioned"), "a basement that is unconditioned",
        ),
        "basement_internal_insulation": (
            "building_config.general.basement", ("none", "unconditioned"), "a basement that is conditioned",
        ),
        "basement_external_insulation": (
            "building_config.general.basement", ("none", "unconditioned"), "a basement that is conditioned",
        ),
        "external_foundation_insulation": (
            "building_config.general.basement", ("unconditioned", "conditioned"), "no basement",
        ),
        "suspended_ground_floor_insulation": (
            "building_config.envelope_details.floor.suspended", (False,), "a floor that is not stated as solid",
        ),
        "solid_ground_floor_insulation": (
            "building_config.envelope_details.floor.suspended", (True,), "a floor that is not stated as suspended",
        ),
    }

    #: The measures whose ``installation_year`` may not precede the construction year (contract:
    #: "of an insulation measure, of the shading and of the window covers").
    DATED_AFTER_CONSTRUCTION: ClassVar[Tuple[str, ...]] = (*Bounds.INSULATION_MEASURES, "window_shading", "window_thermal_covers")

    #: The hot-water types the generator heats, which need a generator stated as an object.
    FROM_SPACE_HEATING: ClassVar[Tuple[str, ...]] = ("from_space_heating_combi", "from_space_heating_cylinder")

    #: The ventilation an exhaust-air heat pump water heater needs.
    EXTRACT_VENTILATION: ClassVar[Tuple[str, ...]] = (
        "mechanical_extract", "demand_controlled_extract", "mechanical_ventilation_with_heat_recovery",
    )

    #: A hot-water option -> the types it may be stated for (``measures.yaml``'s notes; "the backend
    #: refuses an option stated where it does not apply"), or the types it may not be stated for.
    HOT_WATER_OPTION_TYPES: ClassVar[Dict[str, Tuple[bool, Tuple[str, ...]]]] = {
        "storage_volume_in_liter": (
            False, ("electric_instantaneous_water_heater", "gas_instantaneous_water_heater", "lpg_instantaneous_water_heater"),
        ),
        "immersion_backup": (
            True, (
                "from_space_heating_cylinder", "outdoor_air_heat_pump_water_heater", "indoor_air_heat_pump_water_heater",
                "exhaust_air_heat_pump_water_heater",
            ),
        ),
        "installation_year": (False, ("from_space_heating_combi",)),
        "condition": (False, ("from_space_heating_combi",)),
    }

    @classmethod
    def of(cls, inventory: Mapping[str, Any]) -> Tuple[Problem, ...]:
        """Return every contradiction of one structurally valid inventory, rule by rule."""
        measures = inventory.get("already_performed_measures") or {}
        problems: List[Problem] = []
        problems.extend(cls._fits(inventory, measures))
        problems.extend(cls._cavity(inventory, measures))
        problems.extend(cls._years(inventory, measures))
        problems.extend(cls._hot_water(measures))
        problems.extend(cls._rating_points(measures))
        problems.extend(cls._faces(inventory, measures))
        return tuple(problems)

    @classmethod
    def _faces(cls, inventory: Mapping[str, Any], measures: Mapping[str, Any]) -> List[Problem]:
        """Refuse two roof faces facing one way and a building's face record the roof cannot resolve (:class:`FaceRecords`)."""
        problems = FaceRecords.duplicate_faces(inventory)
        for measure_id in Bounds.FACE_MEASURES:
            occurrence = measures.get(measure_id)
            if isinstance(occurrence, Mapping):
                path = InventoryPaths.occurrence_option(measure_id, "faces")
                problems.extend(FaceRecords.problems(inventory, measure_id, occurrence.get("faces"), path))
        return problems

    @classmethod
    def _problem(cls, path: str, other: str, message: str) -> Problem:
        """Return one contradiction at *path*, naming the other statement."""
        return Problem(path=path, code=ProblemCode.INVENTORY_CONTRADICTION, message=f"{message} (beside {other})")

    @classmethod
    def _fits(cls, inventory: Mapping[str, Any], measures: Mapping[str, Any]) -> List[Problem]:
        """Refuse an insulation occurrence the stated building contradicts."""
        problems: List[Problem] = []
        for measure_id, (where, contradicting, needs) in cls.FITS.items():
            if not isinstance(measures.get(measure_id), Mapping):
                continue
            stated = _read(inventory, where)
            if stated is not None and stated in contradicting:
                problems.append(
                    cls._problem(
                        InventoryPaths.occurrence(measure_id),
                        f"{InventoryPaths.ROOT}.{where} = {stated!r}",
                        f"{measure_id} needs {needs}",
                    )
                )
        return problems

    @classmethod
    def _cavity(cls, inventory: Mapping[str, Any], measures: Mapping[str, Any]) -> List[Problem]:
        """Refuse a cavity fill without a stated cavity wall or beside a width of 0, and a cavity wall stated not to exist."""
        facade = _read(inventory, "building_config.envelope_details.facade") or {}
        facade_path = f"{InventoryPaths.ENVELOPE}.facade"
        problems: List[Problem] = []
        if facade.get("wall_type") == "cavity_wall" and facade.get("cavity_wall_exists") is False:
            problems.append(
                cls._problem(
                    f"{facade_path}.cavity_wall_exists", f"{facade_path}.wall_type = 'cavity_wall'",
                    "a cavity wall cannot be stated not to exist",
                )
            )
        if not isinstance(measures.get("cavity_wall_insulation"), Mapping):
            return problems
        path = InventoryPaths.occurrence("cavity_wall_insulation")
        if not (facade.get("cavity_wall_exists") is True or facade.get("wall_type") == "cavity_wall"):
            problems.append(
                cls._problem(
                    path, f"{facade_path}.cavity_wall_exists / wall_type",
                    "a cavity fill needs a cavity wall stated (cavity_wall_exists true or wall_type cavity_wall)",
                )
            )
        if facade.get("cavity_width_in_mm") == 0:
            problems.append(cls._problem(path, f"{facade_path}.cavity_width_in_mm = 0", "a filled cavity has a width"))
        return problems

    @classmethod
    def _years(cls, inventory: Mapping[str, Any], measures: Mapping[str, Any]) -> List[Problem]:
        """Refuse an insulation, shading or window-cover year before the stated construction year."""
        built = _read(inventory, "building_config.general.construction_year")
        if not _is_number(built):
            return []
        problems: List[Problem] = []
        for measure_id in cls.DATED_AFTER_CONSTRUCTION:
            occurrence = measures.get(measure_id)
            year = occurrence.get("installation_year") if isinstance(occurrence, Mapping) else None
            if _is_number(year) and year < built:
                problems.append(
                    cls._problem(
                        InventoryPaths.occurrence_option(measure_id, "installation_year"),
                        f"{InventoryPaths.CONSTRUCTION_YEAR} = {built}",
                        f"{measure_id} cannot be installed in {year}, before the building was built",
                    )
                )
        return problems

    @classmethod
    def _hot_water(cls, measures: Mapping[str, Any]) -> List[Problem]:
        """Refuse the hot-water statements that depend on others the inventory contradicts."""
        problems: List[Problem] = []
        hot_water = measures.get("hot_water_system")
        heating = measures.get("heating_system")
        emitters = measures.get("heat_distribution_system")
        ventilation = measures.get("ventilation_system")
        path = InventoryPaths.occurrence("hot_water_system")
        generator = heating.get("type_of_system") if isinstance(heating, Mapping) else None
        if not isinstance(hot_water, Mapping):
            for key in ("solar_thermal_system", "hot_water_tank_and_pipe_insulation"):
                if isinstance(measures.get(key), Mapping):
                    problems.append(
                        cls._problem(InventoryPaths.occurrence(key), f"{path} = {hot_water!r}", f"{key} needs a hot-water system")
                    )
            return problems
        kind = hot_water.get("type_of_system")
        kind_path = f"{path}.type_of_system"
        heating_path = InventoryPaths.occurrence_option("heating_system", "type_of_system")
        if kind in cls.FROM_SPACE_HEATING:
            if not isinstance(heating, Mapping):
                problems.append(cls._problem(kind_path, InventoryPaths.occurrence("heating_system"), f"{kind} needs a heat generator stated"))
            elif generator == "electric_storage_heater" or (generator == "electric_heating" and emitters == "none"):
                problems.append(
                    cls._problem(kind_path, f"{heating_path} = {generator!r}", f"{kind} needs a generator with a water circuit")
                )
        if kind == "exhaust_air_heat_pump_water_heater":
            extract = ventilation.get("type_of_system") if isinstance(ventilation, Mapping) else None
            if extract not in cls.EXTRACT_VENTILATION:
                problems.append(
                    cls._problem(
                        kind_path, InventoryPaths.occurrence("ventilation_system"),
                        "an exhaust-air heat pump water heater needs mechanical extract ventilation",
                    )
                )
        for option, (only, kinds) in cls.HOT_WATER_OPTION_TYPES.items():
            if hot_water.get(option) is None or kind is None:
                continue
            if (kind in kinds) != only:
                problems.append(cls._problem(f"{path}.{option}", f"{kind_path} = {kind!r}", f"{option} does not apply to {kind}"))
        return problems

    @classmethod
    def _rating_points(cls, measures: Mapping[str, Any]) -> List[Problem]:
        """Refuse a rating point that lacks a field, and two rating points of one mode at one outdoor temperature.

        ``measures.yaml`` (``7df3b02``): "The backend refuses a rating point that lacks its
        temperature, its efficiency or its capacity" (:meth:`CatalogueTable.required_fields`), which
        is ``measure.option.missing`` at the missing field.
        """
        unit = measures.get("air_conditioners")
        if not isinstance(unit, Mapping):
            return []
        problems: List[Problem] = []
        for option in ("cooling_rating_points", "heating_rating_points"):
            seen: Dict[Any, int] = {}
            for index, point in enumerate(unit.get(option) or []):
                where = f"{InventoryPaths.occurrence_option('air_conditioners', option)}[{index}]"
                problems.extend(
                    Problem(
                        path=f"{where}.{name}",
                        code=ProblemCode.MEASURE_OPTION_MISSING,
                        message=f"every record of '{option}' of 'air_conditioners' states '{name}'",
                    )
                    for name in CatalogueTable.required_fields("air_conditioners", option)
                    if isinstance(point, Mapping) and name not in point
                )
                temperature = point.get("outdoor_temperature_in_celsius") if isinstance(point, Mapping) else None
                if temperature is None:
                    continue
                path = f"{where}.outdoor_temperature_in_celsius"
                if temperature in seen:
                    problems.append(
                        cls._problem(path, f"{option}[{seen[temperature]}]", f"two {option} at {temperature} °C")
                    )
                seen.setdefault(temperature, index)
        return problems


def emitter_type_written_by_plan(planned_emitter: Any, house_emitter: Any) -> Any:
    """Return the emitter type a plan writes: one HiSim does not model keeps the house's emitter.

    The modelled emitter vocabulary is :class:`HeatDistributionType` (each member naming its HiSim
    :class:`HeatDistributionSystemType` via :attr:`~HeatDistributionType.hisim_member`); a catalogue
    emitter outside it, such as ``warm_air_heating``, has no HiSim emitter model, so a plan renews
    the emitters the house already has rather than writing a value the house model cannot hold
    (:class:`hisim.renovisor.apply.MeasureRegistry`).

    Args:
        planned_emitter: The plan's stated ``heat_distribution_system.type_of_system`` value.
        house_emitter: The emitter type the house already has.

    Returns:
        The emitter type the plan writes into the house.
    """
    if isinstance(planned_emitter, str) and planned_emitter in {member.value for member in HeatDistributionType}:
        return planned_emitter
    return house_emitter


class SemanticChecks:
    """HiSim's own checks of a request, the ones neither schema can express (§6 step 4).

    Each check maps to exactly one code of §6 so that a frontend can act on the answer without
    reading the message. Every check runs, and every problem is collected: a request with a wrong
    country and two duplicate measures reports three problems, not one.
    """

    #: The leaves the simulation cannot start without and no typology default stands in for (§3.3).
    REQUIRED_PATHS: ClassVar[Tuple[str, ...]] = (
        InventoryPaths.COUNTRY,
        InventoryPaths.TABULA_BUILDING_TYPE,
        InventoryPaths.CONSTRUCTION_YEAR,
        InventoryPaths.CONDITIONED_FLOOR_AREA,
        InventoryPaths.RESIDENTS,
    )

    #: The fuel and the boiler type of the ``GenericBoiler`` each boiler generator runs: the
    #: twin's preset (``BaseFiles.BY_GENERATOR``) with the re-typing of ``BaseFiles.BOILER_TYPE``.
    #: ``tests/renovisor/test_translate.py`` pins this table to the translated twins;
    #: ``translate._boiler_installation_year`` reads the fuel.
    BOILER_FUEL_AND_TYPE: ClassVar[Dict[HeatGenerator, Tuple[lt.LoadTypes, BoilerType]]] = {
        HeatGenerator.CONDENSING_GAS_HEATING: (lt.LoadTypes.GAS, BoilerType.CONDENSING),
        HeatGenerator.CONVENTIONAL_GAS_HEATING: (lt.LoadTypes.GAS, BoilerType.CONVENTIONAL),
        HeatGenerator.CONVENTIONAL_LPG_HEATING: (lt.LoadTypes.GAS, BoilerType.CONVENTIONAL),
        HeatGenerator.CONDENSING_LPG_HEATING: (lt.LoadTypes.GAS, BoilerType.CONDENSING),
        HeatGenerator.CONVENTIONAL_OIL_HEATING: (lt.LoadTypes.OIL, BoilerType.CONVENTIONAL),
        HeatGenerator.CONDENSING_OIL_HEATING: (lt.LoadTypes.OIL, BoilerType.CONDENSING),
        HeatGenerator.HVO_HEATING: (lt.LoadTypes.OIL, BoilerType.CONVENTIONAL),
        HeatGenerator.PELLET_HEATING: (lt.LoadTypes.PELLETS, BoilerType.CONVENTIONAL),
        HeatGenerator.BIOMASS_HEATING: (lt.LoadTypes.PELLETS, BoilerType.CONVENTIONAL),
        HeatGenerator.WOODCHIP_HEATING: (lt.LoadTypes.WOOD_CHIPS, BoilerType.CONVENTIONAL),
        HeatGenerator.HYDROGEN_HEATING: (lt.LoadTypes.GREEN_HYDROGEN, BoilerType.CONDENSING),
    }

    #: The ``heating_system`` values HiSim has no generator for and no neighbour that would stand in
    #: for it, each with the reason its refusal gives (``heating.type_of_system.unsupported``), on the
    #: building and in a plan alike. A gas boiler would stand in for a micro CHP's heat and leave out
    #: the electricity, which is what a micro CHP is bought for.
    UNSUPPORTED_GENERATORS: ClassVar[Dict[str, str]] = {
        "micro_chp": (
            "HiSim has no micro CHP: a boiler standing in for it would leave out the electricity it "
            "generates, so a house or a plan with one cannot be calculated yet"
        ),
    }

    #: The ``heat_distribution_system`` values a building cannot state yet
    #: (``heat_distribution.type_of_system.unsupported``, the spec's recommendation, §6): HiSim has
    #: no warm-air emitter. A plan installing warm-air heating gets new emitters of the type the
    #: house has, listed (``MeasureRegistry.heat_distribution_system``), unless no water circuit feeds
    #: them (:meth:`_emitters_without_water_circuit`); a building has no type to fall back to.
    UNSUPPORTED_EMITTERS: ClassVar[Dict[str, str]] = {
        "warm_air_heating": "HiSim has no warm-air emitter, and a house heated by warm air has no water circuit to model",
    }

    #: The ``heating_system`` values whose house has no water circuit: beside them ``heat_distribution_system: none``
    #: is the house without emitters, and a plan cannot install emitters (:meth:`_emitters_without_water_circuit`).
    #: They are :meth:`HeatGenerator.without_water_circuit` and the stand-ins written as one of them
    #: (``MeasureRegistry.GENERATOR_STAND_INS``: ``electric_storage_heater``); ``tests/renovisor/test_request.py``
    #: pins the three to each other.
    WITHOUT_WATER_CIRCUIT: ClassVar[Tuple[str, ...]] = ("electric_heating", "electric_storage_heater")

    #: The states a building may have under the contract that v1 could not express and HiSim has no
    #: model for, each with its reason (``inventory.state.unsupported``, the spec's recommendation).
    UNSUPPORTED_STATES: ClassVar[Dict[str, str]] = {
        "heating_system": "a house without a heat generator cannot be simulated",
        "hot_water_system": "every twin has a hot-water storage heated by its generator; a house without hot water cannot be simulated yet",
        "heat_distribution_system": "a generator with a water circuit needs emitters, and HiSim has no model for one without them",
    }

    #: The measure that installs a heat generator, and its option naming the generator; pinned to
    #: :class:`CatalogueTable` by ``tests/renovisor/test_request.py``.
    HEATING_MEASURE: ClassVar[Tuple[str, str]] = ("heating_system", "type_of_system")

    #: The measure whose option writes the heating setpoint, and the option's name.
    #: ``tests/renovisor/test_request.py`` asserts that :class:`CatalogueTable` declares the pair.
    ROOM_TEMPERATURE_MEASURE: ClassVar[Tuple[str, str]] = ("temperature_setpoints", "heating_setpoint_in_celsius")

    #: The measure whose option installs new emitters, and the option's name; pinned to
    #: :class:`CatalogueTable` by the same test.
    EMITTER_MEASURE: ClassVar[Tuple[str, str]] = ("heat_distribution_system", "type_of_system")

    #: The generators whose twin has no water circuit: direct electric heating heats the room air, so
    #: the house has no emitters whose design return bounds the room set point
    #: (:meth:`_set_point_below_emitter_return`). The check runs before anything is translated, so it
    #: cannot read the twin; the set is :meth:`HeatGenerator.without_water_circuit`, which
    #: ``tests/renovisor/test_translate.py`` pins to the translated twins' heat distribution controllers.
    GENERATORS_WITHOUT_WATER_CIRCUIT: ClassVar[FrozenSet[HeatGenerator]] = frozenset(HeatGenerator.without_water_circuit())

    #: The measure, its record option and the record field every record states, on the building and in
    #: the plan (:meth:`_record_powers`). The catalogue requires ``power_in_watt`` only on the record
    #: whose face is unknown; HiSim refuses every record without it (owner decisions of 2026-12-05 and
    #: 2026-12-14), because the records' summed power is what pins the simulated PV system, and a record
    #: without one would leave that sum unknown.
    PHOTOVOLTAIC_RECORD_POWER: ClassVar[Tuple[str, str, str]] = ("photovoltaic_system", "faces", "power_in_watt")

    #: The per-measure price block and its two pairs (§3.4): euro per square metre on every measure
    #: but the array, euro per kWp on the array. Spelled here as well as on the translator's
    #: :class:`~hisim.renovisor.economics.EconomicContextBuilder` because the check runs before
    #: anything is translated; ``tests/renovisor/test_request.py`` pins the spellings to each other.
    COST_KEY: ClassVar[str] = "cost"
    COST_MINIMUM_KEY: ClassVar[str] = "min_in_euro_per_m2"
    COST_MAXIMUM_KEY: ClassVar[str] = "max_in_euro_per_m2"
    COST_PAIRS: ClassVar[Tuple[Tuple[str, str, str], ...]] = (
        ("min_in_euro_per_m2", "max_in_euro_per_m2", "euro per square metre"),
        ("min_in_euro_per_kwp", "max_in_euro_per_kwp", "euro per kWp"),
    )

    #: The two rated-SCOP options of ``heating_system``, low- then medium-temperature application.
    SCOP_KEYS: ClassVar[Tuple[str, str]] = ("scop_en14825_w35", "scop_en14825_w55")

    #: A heat pump's two ratings of one quantity, low- then medium-temperature application, whose W55
    #: value cannot lie above the W35 value: the problem code and why, by quantity. At one outdoor
    #: temperature a unit heating water to 55 °C works against a larger temperature lift than one
    #: heating it to 35 °C, so it delivers less heat at a lower COP; a W55 value above the W35 one is
    #: a swapped pair.
    W55_NOT_ABOVE_W35: ClassVar[Tuple[Tuple[str, str, ProblemCode, str], ...]] = (
        (
            "scop_en14825_w35", "scop_en14825_w55", ProblemCode.HEATING_SCOP_W55_ABOVE_W35,
            "a unit rated for 55 °C water cannot outperform its 35 °C rating",
        ),
        (
            "power_w35_in_watt", "power_w55_in_watt", ProblemCode.HEATING_POWER_W55_ABOVE_W35,
            "at -10 °C outside a unit delivers less heat into 55 °C water than into 35 °C water",
        ),
    )

    @classmethod
    def of(cls, document: Mapping[str, Any]) -> Tuple[Problem, ...]:
        """Return every semantic problem of one request whose wrapper, contract and inventory are valid.

        Args:
            document: The request.

        Returns:
            One :class:`Problem` per fault, in the order the checks run.
        """
        inventory = document[InventoryPaths.ROOT]
        measures = document[InventoryPaths.PACKAGE]["measures"]
        problems: List[Problem] = []
        problems.extend(cls._required(inventory))
        problems.extend(Bounds.problems(document))
        problems.extend(cls._country(inventory))
        problems.extend(cls._states(inventory))
        problems.extend(cls._unsupported(inventory, measures))
        problems.extend(cls._heat_pump_ratings(inventory, measures))
        problems.extend(cls._inventory_materials(inventory))
        problems.extend(cls._measures(measures))
        problems.extend(cls._record_powers(inventory, measures))
        problems.extend(cls._package_faces(inventory, measures))
        problems.extend(cls._cost_bands(measures))
        problems.extend(cls._set_point_below_emitter_return(inventory, measures))
        problems.extend(cls._emitters_without_water_circuit(inventory, measures))
        if not problems:
            problems.extend(cls._tabula(inventory))
        return tuple(problems)

    @classmethod
    def _set_point_below_emitter_return(cls, inventory: Mapping[str, Any], measures: Sequence[Any]) -> List[Problem]:
        """Refuse a room set point not below the design return of the emitters that heat the room.

        Emitters give heat only from water warmer than the room, and the emitter law HiSim sizes and runs them by
        (EN 442-2, :meth:`EmitterDesign.log_mean_excess_in_kelvin`) is undefined when the design return is not above
        the room: floor heating returning at 28 °C cannot heat a room at 28 °C. The translation, and the run, would
        stop on it with exit 5 (owner decision of 2026-12-08: refuse it as a request problem instead).

        Two houses are translated, and each is checked: the building as the inventory states it, which the
        translation runs as the base case of a package and as itself without one, and the building after the
        package, whose set point a ``temperature_setpoints`` measure, whose emitters a ``heat_distribution_system``
        measure and whose generator a ``heating_system`` measure replaces, as :func:`~hisim.renovisor.apply.apply`
        writes them. A planned catalogue emitter outside :class:`HeatDistributionType` (such as ``warm_air_heating``)
        keeps the house's own emitter type via :func:`emitter_type_written_by_plan`, matching what ``apply`` writes;
        a planned value outside the catalogue is left to its own check. The building states the three in its
        occurrences of the same measures under
        ``already_performed_measures`` (route E). A building that states no heating setpoint runs at its typology's
        (the twin's recorded ``Building`` value), which is below every design return, and is not checked; neither is
        a house whose generator has no water circuit (:attr:`GENERATORS_WITHOUT_WATER_CIRCUIT`, and
        ``electric_storage_heater``, which is written as direct electric heating and is no :class:`HeatGenerator`).
        The emitters are the ones the translator writes, after its substitution
        (:class:`~hisim.renovisor.translate.EmitterSubstitution`: a low-temperature radiator runs as floor heating),
        and the design return is that emitter's at the design point the translator gives it
        (:class:`~hisim.renovisor.emitters.EmitterDesignPoint`, emitter spec §4.8.4): under the class of the house's
        own generator for the building as stated and for new emitters, under the stated generator's for emitters a
        package keeps. The design return is the lower one for a heat pump: radiators return at 55 °C designed for a
        boiler and at 45 °C for a heat pump. Only floor heating, returning at 28 °C under both, is reachable inside the
        bounds' set points of 12 to 28 °C. For example, surface heating at 28 °C is refused on
        ``home_inventory.already_performed_measures.temperature_setpoints.heating_setpoint_in_celsius``; at 27 °C, or
        radiators at 28 °C, it passes.

        Args:
            inventory: The request's home inventory, as its schema accepted it.
            measures: The request's package, as the schema accepted it.

        Returns:
            One problem per refused set point, on the leaf that states it: the building's occurrence, or the
            measure's option when a measure sets it. A set point both houses refuse on the same leaf is reported once.
        """
        # Function-local: the translator and the emitters import this module, and the substitution is the
        # translator's, the design point per origin the emitters'.
        # pylint: disable=import-outside-toplevel
        from hisim.renovisor.emitters import EmitterDesignPoint, EmitterOrigin, EmitterRating
        from hisim.renovisor.translate import EmitterSubstitution

        occurrences = inventory.get("already_performed_measures") or {}
        stated_set_point = cls._occurrence_option(occurrences, cls.ROOM_TEMPERATURE_MEASURE)
        stated_emitter = cls._occurrence_option(occurrences, cls.EMITTER_MEASURE)[1]
        stated_generator = cls._occurrence_option(occurrences, cls.HEATING_MEASURE)[1]
        houses = [(stated_set_point, stated_emitter, stated_generator, EmitterOrigin.OWN)]
        if measures:
            set_point = cls._measure_option(measures, cls.ROOM_TEMPERATURE_MEASURE) or stated_set_point
            emitter = cls._measure_option(measures, cls.EMITTER_MEASURE)
            generator = cls._measure_option(measures, cls.HEATING_MEASURE)
            planned_emitter = stated_emitter
            if emitter is not None:
                planned_emitter = emitter[1]
                if isinstance(planned_emitter, str) and planned_emitter in cls.catalogue_emitters():
                    planned_emitter = emitter_type_written_by_plan(planned_emitter, stated_emitter)
            houses.append(
                (
                    set_point,
                    planned_emitter,
                    stated_generator if generator is None else generator[1],
                    EmitterRating.origin(
                        own_base_case=False,
                        emitter_measure=emitter is not None,
                        base_case_has_water_circuit=cls._has_water_circuit(stated_generator),
                    ),
                )
            )
        problems: Dict[str, Problem] = {}
        for (path, set_point_in_celsius), emitter_value, generator_value, origin in houses:
            # A value outside its vocabulary or range is refused by its own check; this one does not guess.
            if not isinstance(emitter_value, str) or emitter_value not in {member.value for member in HeatDistributionType}:
                continue
            if not isinstance(generator_value, str) or generator_value not in {member.value for member in HeatGenerator}:
                continue
            if HeatGenerator(generator_value) in cls.GENERATORS_WITHOUT_WATER_CIRCUIT:
                continue
            if not _is_number(set_point_in_celsius):
                continue
            bound = Bounds.of_item(".".join(cls.ROOM_TEMPERATURE_MEASURE), stage_zero=path.startswith(InventoryPaths.MEASURES))
            if bound is not None and not bound.holds(set_point_in_celsius):
                continue
            requested = HeatDistributionType(emitter_value)
            written = EmitterSubstitution.written_as(requested)
            design_point = EmitterDesignPoint.of(
                origin,
                house_generator=HeatGenerator(generator_value),
                base_case_generator=HeatGenerator(stated_generator) if origin is EmitterOrigin.KEPT else None,
            )
            design_return_in_celsius = design_point.design(written.hisim_member).maximal_return_temperature_in_celsius
            if set_point_in_celsius < design_return_in_celsius or path in problems:
                continue
            simulated_as = "" if written is requested else f", simulated as {written.value}"
            problems[path] = Problem(
                path=path,
                code=ProblemCode.HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN,
                message=(
                    f"the room set point of {set_point_in_celsius:g} °C is not below the design return of "
                    f"{design_return_in_celsius:g} °C of the {requested.value} emitters{simulated_as}: emitters "
                    "heat a room only from water warmer than the room, so state a set point below "
                    f"{design_return_in_celsius:g} °C or other emitters"
                ),
            )
        return list(problems.values())

    @classmethod
    def _emitters_without_water_circuit(cls, inventory: Mapping[str, Any], measures: Sequence[Any]) -> List[Problem]:
        """Refuse a plan that installs emitters in a house no water circuit heats after the package.

        Emitters give off the heat of the water a generator heats. Direct electric heating and electric storage
        heaters (:attr:`WITHOUT_WATER_CIRCUIT`) heat the room air, and their twin has no water circuit, so new
        emitters beside them would carry nothing: the measure could be neither simulated nor priced (owner decision
        of 2026-12-14, bead hisim-renovisor-translator-epc.32). The generator after the package is the one a
        ``heating_system`` measure installs, else the one the building states. For example, the package
        ``[heating_system: electric_heating, heat_distribution_system: conventional_radiator]`` is refused on
        ``package.measures[1].options.type_of_system``, and so is the emitter measure alone in a house that states
        ``electric_heating``; with ``heating_system: air_source_heat_pump`` beside it the heat pump brings the water
        circuit and the plan passes. A package without the emitter measure is not checked here, nor is a generator
        or emitter its own check refuses (an unknown value, a missing ``type_of_system``).

        Args:
            inventory: The request's home inventory, as its schema accepted it.
            measures: The request's package, as the schema accepted it.

        Returns:
            One problem on the emitter measure's ``type_of_system``, or none.
        """
        emitter = cls._measure_option(measures, cls.EMITTER_MEASURE)
        if emitter is None or not isinstance(emitter[1], str) or emitter[1] not in cls.catalogue_emitters():
            return []
        planned = cls._measure_option(measures, cls.HEATING_MEASURE)
        if planned is None and any(str(entry.get("id")) == cls.HEATING_MEASURE[0] for entry in measures):
            return []
        occurrences = inventory.get("already_performed_measures") or {}
        generator = planned[1] if planned is not None else cls._occurrence_option(occurrences, cls.HEATING_MEASURE)[1]
        if generator not in cls.WITHOUT_WATER_CIRCUIT:
            return []
        if planned is not None:
            source = "the package installs"
            remedy = "replace the heating_system measure's generator with one that heats water"
        else:
            source = "the building states, and the package keeps,"
            remedy = "add a heating_system measure whose generator heats water"
        return [
            Problem(
                path=emitter[0],
                code=ProblemCode.HEAT_DISTRIBUTION_NO_WATER_CIRCUIT,
                message=(
                    f"the heat_distribution_system measure installs {emitter[1]} emitters, but no water circuit feeds them: "
                    f"{source} {generator}, which heats the room air directly; {remedy}, "
                    "such as a heat pump or a boiler, or leave the emitter measure out"
                ),
            )
        ]

    @classmethod
    def _has_water_circuit(cls, generator_value: Any) -> bool:
        """Return whether a stated generator heats through a water circuit, so a package without new emitters keeps them.

        For example, ``condensing_gas_heating`` does and ``electric_heating`` does not
        (:attr:`GENERATORS_WITHOUT_WATER_CIRCUIT`); neither does ``electric_storage_heater``, which is written as
        direct electric heating and is no :class:`HeatGenerator`, nor a value outside the vocabulary, which its own
        check refuses.

        Args:
            generator_value: The building's stated ``heating_system.type_of_system``, as the schema accepted it.

        Returns:
            Whether the generator is a :class:`HeatGenerator` with a water circuit.
        """
        if not isinstance(generator_value, str) or generator_value not in {member.value for member in HeatGenerator}:
            return False
        return HeatGenerator(generator_value) not in cls.GENERATORS_WITHOUT_WATER_CIRCUIT

    @staticmethod
    def _occurrence_option(occurrences: Mapping[str, Any], pair: Tuple[str, str]) -> Tuple[str, Any]:
        """Return the path and the value of one option of the building's occurrence of a measure.

        For example, ``("heat_distribution_system", "type_of_system")`` of a building with floor heating gives
        ``("home_inventory.already_performed_measures.heat_distribution_system.type_of_system", "surface_heating")``.
        The value is ``None`` when the building leaves the occurrence or the option out, or states the occurrence
        as ``none``.

        Args:
            occurrences: The inventory's ``already_performed_measures``, as its schema accepted it.
            pair: The measure id and the option's name.

        Returns:
            The option's request path and value.
        """
        measure_id, option = pair
        occurrence = occurrences.get(measure_id)
        value = occurrence.get(option) if isinstance(occurrence, Mapping) else None
        return InventoryPaths.occurrence_option(measure_id, option), value

    @staticmethod
    def _measure_option(measures: Sequence[Any], pair: Tuple[str, str]) -> Optional[Tuple[str, Any]]:
        """Return the path and the value of one measure's option in the package, or ``None`` without it.

        For example, ``("temperature_setpoints", "heating_setpoint_in_celsius")`` of a package whose third
        entry sets 24 °C gives ``("package.measures[2].options.heating_setpoint_in_celsius", 24)``. A duplicated
        measure is refused by :meth:`_measures`; the first one is read.

        Args:
            measures: The request's package, as the schema accepted it.
            pair: The measure id and the option's name.

        Returns:
            The option's request path and value, or ``None`` when no entry of the package states it.
        """
        measure_id, option = pair
        for index, entry in enumerate(measures):
            options = entry.get("options") or {}
            if str(entry.get("id")) == measure_id and option in options:
                return f"{InventoryPaths.package_measure(index)}.options.{option}", options[option]
        return None

    @classmethod
    def _required(cls, inventory: Mapping[str, Any]) -> List[Problem]:
        """Refuse an inventory without one of HiSim's required leaves, or without the type of its heat generator.

        The generator selects the base file and no typology supplies one, so the building's
        ``heating_system`` must be stated with its ``type_of_system``. Since contract ``7df3b02`` the
        key may be left out (the same statement as null) and an occurrence may be ``{}``; HiSim
        refuses both, at the key and at ``type_of_system``. ``none`` is refused as a state HiSim has
        no model for (:attr:`UNSUPPORTED_STATES`).
        """
        problems = [
            Problem(
                path=path,
                code=ProblemCode.REQUIRED_MISSING,
                message=f"'{path}' is required: the simulation cannot start without it and no typology default stands in",
            )
            for path in cls.REQUIRED_PATHS
            if _read(inventory, path[len(InventoryPaths.ROOT) + 1:]) is None
        ]
        heating = (inventory.get("already_performed_measures") or {}).get(cls.HEATING_MEASURE[0])
        if heating is None:
            problems.append(
                Problem(
                    path=InventoryPaths.occurrence(cls.HEATING_MEASURE[0]),
                    code=ProblemCode.REQUIRED_MISSING,
                    message="the heat generator has to be stated: the base file is selected by it, and no typology default stands in",
                )
            )
        elif isinstance(heating, Mapping) and heating.get(cls.HEATING_MEASURE[1]) is None:
            problems.append(
                Problem(
                    path=InventoryPaths.occurrence_option(*cls.HEATING_MEASURE),
                    code=ProblemCode.REQUIRED_MISSING,
                    message="the heat generator's type has to be stated: the base file is selected by it, and no typology default stands in",
                )
            )
        return problems

    @classmethod
    def accepted_countries(cls) -> Tuple[str, ...]:
        """Return the countries a request may name: a TABULA ``.N.`` typology, a design temperature and a weather station."""
        from hisim.renovisor.constants import DesignTemperatures  # pylint: disable=import-outside-toplevel
        from hisim.renovisor.tabula import TabulaIndex  # pylint: disable=import-outside-toplevel

        return tuple(
            sorted(
                member.value
                for member in Country
                if member.value in TabulaIndex.countries() and member.value in DesignTemperatures.BY_COUNTRY
            )
        )

    @classmethod
    def _country(cls, inventory: Mapping[str, Any]) -> List[Problem]:
        """Refuse a country HiSim has no TABULA typology, design temperature or weather station for."""
        country = _read(inventory, "location.country_code")
        if country is None or country in cls.accepted_countries():
            return []
        return [
            Problem(
                path=InventoryPaths.COUNTRY,
                code=ProblemCode.LOCATION_COUNTRY_UNSUPPORTED,
                message=cls.unsupported_country_message(str(country)),
                accepted=cls.accepted_countries(),
            )
        ]

    @staticmethod
    def unsupported_country_message(country: str) -> str:
        """Return why a country the request schema admits is refused, the sentence of its ``location.country.unsupported``.

        The refurbishment-variants document names each such country with the same sentence, so the
        two say the same thing. Example: for ``"ES"`` it begins ``'ES' has no TABULA '.N.' building typology``.
        """
        return (
            f"'{country}' has no TABULA '.N.' building typology, reviewed design temperature or weather "
            "station in HiSim, so no archetype can be chosen for a dwelling there"
        )

    @classmethod
    def _states(cls, inventory: Mapping[str, Any]) -> List[Problem]:
        """Refuse a ``none`` the contract admits and HiSim has no model for (§3.3.6)."""
        measures = inventory.get("already_performed_measures") or {}
        heating = measures.get("heating_system")
        generator = heating.get("type_of_system") if isinstance(heating, Mapping) else None
        problems: List[Problem] = []
        for key, reason in cls.UNSUPPORTED_STATES.items():
            if measures.get(key) != InventorySchema.NOT_PERFORMED:
                continue
            if key == "heat_distribution_system" and (generator is None or generator in cls.WITHOUT_WATER_CIRCUIT):
                continue
            problems.append(
                Problem(
                    path=InventoryPaths.occurrence(key),
                    code=ProblemCode.INVENTORY_STATE_UNSUPPORTED,
                    message=f"'{key}: none' cannot be simulated: {reason}",
                )
            )
        return problems

    @classmethod
    def _unsupported(cls, inventory: Mapping[str, Any], measures: Sequence[Mapping[str, Any]]) -> List[Problem]:
        """Refuse a generator or an emitter HiSim cannot simulate, on the building or in the plan.

        A planned ``type_of_system`` that is no string (``[{}]``, which the wrapper schema admits for
        any option) is skipped here: :meth:`_options` refuses it by name with ``type.invalid``.
        """
        stated = inventory.get("already_performed_measures") or {}
        problems: List[Problem] = []
        found: List[Tuple[str, Any, Dict[str, str], ProblemCode, str]] = []
        for key, table, code in (
            ("heating_system", cls.UNSUPPORTED_GENERATORS, ProblemCode.HEATING_TYPE_UNSUPPORTED),
            ("heat_distribution_system", cls.UNSUPPORTED_EMITTERS, ProblemCode.HEAT_DISTRIBUTION_TYPE_UNSUPPORTED),
        ):
            occurrence = stated.get(key)
            if isinstance(occurrence, Mapping):
                found.append((InventoryPaths.occurrence_option(key, "type_of_system"), occurrence.get("type_of_system"), table, code, key))
        measure_id, option = cls.HEATING_MEASURE
        for index, entry in enumerate(measures):
            if str(entry.get("id")) == measure_id:
                found.append(
                    (
                        f"{InventoryPaths.package_measure(index)}.options.{option}",
                        (entry.get("options") or {}).get(option),
                        cls.UNSUPPORTED_GENERATORS,
                        ProblemCode.HEATING_TYPE_UNSUPPORTED,
                        measure_id,
                    )
                )
        for path, value, table, code, key in found:
            if not isinstance(value, str) or value not in table:
                continue
            spec = CatalogueTable.option(key, "type_of_system")
            accepted = tuple(item for item in (spec.values if spec is not None and spec.values else ()) if item not in table)
            problems.append(Problem(path=path, code=code, message=f"'{value}' cannot be simulated yet: {table[value]}", accepted=accepted))
        return problems

    @classmethod
    def _heat_pump_ratings(cls, inventory: Mapping[str, Any], measures: Sequence[Any]) -> List[Problem]:
        """Refuse a SCOP that is not a finite number, one on a generator that is no heat pump, and a W55 rating above W35.

        The first is a hole JSON leaves open: Python's ``json`` reads ``NaN``, and every comparison
        with it is false. The others are contradictions inside the occurrence (renovisorissues
        #8): a SCOP rates a heat pump, and a unit rated for 55 °C water can neither outperform its
        own 35 °C rating nor deliver more heat into it (:attr:`W55_NOT_ABOVE_W35`). The building's
        generator and a planned one are checked alike, since the translator rates the heat pump
        with either (:class:`hisim.renovisor.apply.GeneratorRatings`).
        """
        statements: List[Tuple[Mapping[str, Any], str]] = []
        heating = (inventory.get("already_performed_measures") or {}).get("heating_system")
        if isinstance(heating, Mapping):
            statements.append((heating, InventoryPaths.occurrence("heating_system")))
        for index, measure in enumerate(measures):
            if isinstance(measure, Mapping) and measure.get("id") == "heating_system" and isinstance(measure.get("options"), Mapping):
                statements.append((measure["options"], f"{InventoryPaths.package_measure(index)}.options"))
        problems: List[Problem] = []
        for options, prefix in statements:
            problems.extend(cls._ratings_of(options, prefix))
        return problems

    @staticmethod
    def catalogue_generators() -> Tuple[str, ...]:
        """Return every catalogue value of ``heating_system.type_of_system``, the ones HiSim refuses included.

        Example: ``air_source_heat_pump``, ``electric_storage_heater`` and ``micro_chp`` are among them,
        ``air_source_heat_pmp`` is not.
        """
        spec = CatalogueTable.option("heating_system", "type_of_system")
        return tuple(str(value) for value in (spec.values if spec is not None and spec.values else ()))

    @classmethod
    def catalogue_emitters(cls) -> Tuple[str, ...]:
        """Return every catalogue value of ``heat_distribution_system.type_of_system``, warm air included.

        Example: ``conventional_radiator`` and ``warm_air_heating`` are among them, ``none`` is not.
        """
        spec = CatalogueTable.option(*cls.EMITTER_MEASURE)
        return tuple(str(value) for value in (spec.values if spec is not None and spec.values else ()))

    @classmethod
    def _ratings_of(cls, options: Mapping[str, Any], prefix: str) -> List[Problem]:
        """Return the rating problems of one ``heating_system`` occurrence, its options' paths under *prefix*.

        A planned measure's options are type-checked only later (:meth:`_measures`), so a value of the
        wrong type is left to that check: a SCOP or an output that is no number is not read here, and
        a ``type_of_system`` that is no string (``[{}]``, which the wrapper schema admits for any
        option) skips the occurrence, as :meth:`_unsupported` skips it. Both are then refused with
        ``type.invalid``, not with a traceback. So is a ``type_of_system`` that is missing or no
        catalogue value (``air_source_heat_pmp``): the option check refuses it by name
        (``measure.option.missing``, ``measure.option.value.unknown``), and a rating beside it gets no
        second problem saying the generator is no heat pump. A number too large for a float is read
        as infinity (:func:`_as_float`), so a SCOP of ``10**400`` is ``heating.scop.not_finite``.
        """
        generator = options.get("type_of_system")
        if generator not in cls.catalogue_generators():
            return []
        stated = [key for key in cls.SCOP_KEYS if _is_number(options.get(key))]
        problems = [
            Problem(
                path=f"{prefix}.{key}",
                code=ProblemCode.HEATING_SCOP_NOT_FINITE,
                message=f"a rated SCOP is a finite number, and {key} is {options[key]!r}",
            )
            for key in stated
            if not math.isfinite(_as_float(options[key]))
        ]
        if generator not in {member.value for member in HeatGenerator.heat_pumps()}:
            return problems + [
                Problem(
                    path=f"{prefix}.{key}",
                    code=ProblemCode.HEATING_SCOP_NOT_A_HEAT_PUMP,
                    message=(
                        f"a rated SCOP describes a heat pump, and the generator is {generator!r}; leave it out, "
                        "or state the heat pump"
                    ),
                )
                for key in stated
            ]
        if problems:
            return problems
        return [problem for pair in cls.W55_NOT_ABOVE_W35 for problem in cls._w55_above_w35(options, prefix, *pair)]

    @staticmethod
    def _w55_above_w35(options: Mapping[str, Any], prefix: str, w35_key: str, w55_key: str, code: ProblemCode, reason: str) -> List[Problem]:
        """Return the problem of one W35/W55 pair of a heat pump whose W55 value lies above the W35 one, or nothing.

        Example: ``power_w35_in_watt: 8000`` with ``power_w55_in_watt: 12000`` is
        ``heating.power.w55_above_w35`` at the W55 option; either value alone, a value that is no
        finite number (``10**400``, which its bound or ``heating.scop.not_finite`` refuses), and W55
        equal to W35 are no problem here.
        """
        w35: Any = options.get(w35_key)
        w55: Any = options.get(w55_key)
        if not (_is_number(w35) and _is_number(w55)):
            return []
        w35_value, w55_value = _as_float(w35), _as_float(w55)
        if not (math.isfinite(w35_value) and math.isfinite(w55_value) and w55_value > w35_value):
            return []
        return [
            Problem(
                path=f"{prefix}.{w55_key}",
                code=code,
                message=f"the W55 rating {w55} is above the W35 rating {w35}; {reason}, so the two are likely swapped",
            )
        ]

    @classmethod
    def _inventory_materials(cls, inventory: Mapping[str, Any]) -> List[Problem]:
        """Refuse a stage-0 occurrence whose ``material`` names no row of ``materials.yaml`` for its measure."""
        problems: List[Problem] = []
        for measure_id, occurrence in (inventory.get("already_performed_measures") or {}).items():
            spec = CatalogueTable.material_option(str(measure_id))
            if spec is None or not isinstance(occurrence, Mapping) or occurrence.get(spec.name) is None:
                continue
            problems.extend(
                cls._material(str(measure_id), occurrence[spec.name], InventoryPaths.occurrence_option(str(measure_id), spec.name))
            )
        return problems

    @classmethod
    def _measures(cls, measures: Sequence[Mapping[str, Any]]) -> List[Problem]:
        """Check every planned measure against the frozen catalogue table and the material database."""
        problems: List[Problem] = []
        seen: Dict[str, int] = {}
        for index, entry in enumerate(measures):
            measure_id = str(entry["id"])
            path = InventoryPaths.package_measure(index)
            if measure_id not in CatalogueTable.BY_ID:
                problems.append(
                    Problem(
                        path=f"{path}.id",
                        code=ProblemCode.MEASURE_UNKNOWN,
                        message=f"'{measure_id}' is not a measure of the catalogue",
                        accepted=CatalogueTable.ids(),
                    )
                )
                continue
            if measure_id in seen:
                problems.append(
                    Problem(
                        path=f"{path}.id",
                        code=ProblemCode.MEASURE_DUPLICATE,
                        message=(
                            f"'{measure_id}' appears twice, at {InventoryPaths.package_measure(seen[measure_id])} and "
                            f"at {path}; one package applies each measure at most once"
                        ),
                    )
                )
                continue
            seen[measure_id] = index
            problems.extend(cls._options(measure_id, entry.get("options") or {}, path))
        return problems

    @classmethod
    def _package_faces(cls, inventory: Mapping[str, Any], measures: Sequence[Mapping[str, Any]]) -> List[Problem]:
        """Check the face records of every planned PV system and collector against the inventory's roof faces (:class:`FaceRecords`).

        A plan's record names a face of the building's ``roof.faces``, as the building's own records do
        (:meth:`InventoryRules._faces`), so one rule set holds for both.
        """
        problems: List[Problem] = []
        for index, entry in enumerate(measures):
            measure_id = str(entry.get("id"))
            if measure_id in Bounds.FACE_MEASURES:
                path = f"{InventoryPaths.package_measure(index)}.options.faces"
                problems.extend(FaceRecords.problems(inventory, measure_id, (entry.get("options") or {}).get("faces"), path))
        return problems

    @classmethod
    def _record_powers(cls, inventory: Mapping[str, Any], measures: Sequence[Mapping[str, Any]]) -> List[Problem]:
        """Refuse a photovoltaic face record that states no power, on the building or in the plan.

        The records of ``faces`` are simulated as one PV system of their summed power
        (:meth:`hisim.renovisor.apply.MeasureRegistry.photovoltaic_system`), so every record has to
        state ``power_in_watt`` (:attr:`PHOTOVOLTAIC_RECORD_POWER`). Example: a plan with
        ``faces: [{power_in_watt: 4000}, {azimuth_in_degree: 180, tilt_in_degree: 30, used_area_in_percent: 50}]``
        is refused with ``measure.option.missing`` at ``package.measures[i].options.faces[1].power_in_watt``.
        A record that is not an object is refused elsewhere (by the resolved inventory schema on the
        building, by :meth:`_records` in the plan) and skipped here.

        Args:
            inventory: The request's ``home_inventory``.
            measures: The package's measures.

        Returns:
            One ``measure.option.missing`` problem per record without a power, and one
            ``range.exceeded`` problem when an installation's legal record powers sum past the array range.
        """
        measure_id, option, field_name = cls.PHOTOVOLTAIC_RECORD_POWER
        found: List[Tuple[str, Any]] = []
        occurrence = (inventory.get("already_performed_measures") or {}).get(measure_id)
        if isinstance(occurrence, Mapping):
            found.append((InventoryPaths.occurrence_option(measure_id, option), occurrence.get(option)))
        for index, entry in enumerate(measures):
            if str(entry.get("id")) == measure_id:
                found.append((f"{InventoryPaths.package_measure(index)}.options.{option}", (entry.get("options") or {}).get(option)))
        problems = [
            Problem(
                path=f"{path}[{index}].{field_name}",
                code=ProblemCode.MEASURE_OPTION_MISSING,
                message=(
                    f"every record of '{option}' of '{measure_id}' states '{field_name}': the records are simulated as one "
                    "PV system of their summed power, which a record without one leaves unknown"
                ),
            )
            for path, records in found
            if isinstance(records, list)
            for index, record in enumerate(records)
            if isinstance(record, Mapping) and field_name not in record
        ]
        problems.extend(cls._photovoltaic_sum_problems(found, field_name))
        return problems

    @classmethod
    def _photovoltaic_sum_problems(cls, found: Sequence[Tuple[str, Any]], field_name: str) -> List[Problem]:
        """Refuse a photovoltaic installation whose face records' powers sum outside the array range.

        The translator writes the records' summed power into ``pv/array.power_in_watt``
        (:meth:`hisim.renovisor.apply.MeasureRegistry.photovoltaic_system`). Each record's own bound
        leaves a legal sum above the assembly maximum (two 60 kW records make 120 kW); the assembly
        range is the bound for the sum. A missing or individually out-of-bound power is reported on its
        own record and is not summed here, so one fault does not also produce a sum problem.
        """
        bound = Bounds.PV_FACE_POWER_IN_WATT
        problems: List[Problem] = []
        for path, records in found:
            if not isinstance(records, list) or not records:
                continue
            powers: List[float] = []
            for record in records:
                if not isinstance(record, Mapping):
                    powers = []
                    break
                power = record.get(field_name)
                if not _is_number(power):
                    powers = []
                    break
                value_in_watt = _as_float(cast(Union[int, float], power))
                if not bound.holds(value_in_watt):
                    powers = []
                    break
                powers.append(value_in_watt)
            if not powers:
                continue
            total_in_watt = math.fsum(powers)
            if bound.holds(total_in_watt):
                continue
            problems.append(
                Problem(
                    path=path,
                    code=ProblemCode.RANGE_EXCEEDED,
                    message=(
                        f"the photovoltaic face records sum to {total_in_watt:g} W, outside HiSim's bound "
                        f"{bound.describe()} ({bound.origin})"
                    ),
                )
            )
        return problems

    @classmethod
    def _options(cls, measure_id: str, options: Mapping[str, Any], path: str) -> List[Problem]:
        """Check one measure's options: unknown names, missing required options, bad values.

        An option is required when :meth:`CatalogueTable.required` names it: the translator reads it
        to act.
        """
        problems: List[Problem] = []
        specs = {option.name: option for option in CatalogueTable.options_of(measure_id)}
        for name, value in options.items():
            spec = specs.get(str(name))
            if spec is None:
                problems.append(
                    Problem(
                        path=f"{path}.options.{name}",
                        code=ProblemCode.MEASURE_OPTION_UNKNOWN,
                        message=f"'{measure_id}' has no option '{name}'",
                        accepted=tuple(specs),
                    )
                )
                continue
            problems.extend(cls._value(measure_id, spec, value, f"{path}.options.{name}"))
        for name in CatalogueTable.required(measure_id):
            if name in options:
                continue
            problems.append(
                Problem(
                    path=f"{path}.options.{name}",
                    code=ProblemCode.MEASURE_OPTION_MISSING,
                    message=(
                        f"'{name}' is an option of '{measure_id}' the translator needs, and every request that "
                        "carries the measure has to state it"
                    ),
                )
            )
        return problems

    #: The Python types that satisfy each plain value type, with the words the message uses.
    PYTHON_TYPES: ClassVar[Dict[ValueType, Tuple[Union[type, Tuple[type, ...]], str]]] = {
        ValueType.BOOLEAN: (bool, "a boolean"),
        ValueType.INTEGER: (int, "an integer"),
        ValueType.NUMBER: ((int, float), "a number"),
        ValueType.ENUM: (str, "a string"),
    }

    @classmethod
    def _value(cls, measure_id: str, spec: OptionSpec, value: Any, path: str) -> List[Problem]:
        """Check one option value against its declared type and, where it has one, its value list.

        A material names a row (:meth:`_material`), a list of records is checked record by record
        (:meth:`_records`), a value outside the option's list is unknown, and any other value must be
        of the Python type :attr:`PYTHON_TYPES` names for its value type. The values an unknown
        value's problem offers leave out the ones a later check refuses (:attr:`UNSUPPORTED_GENERATORS`).
        """
        if spec.value_type is ValueType.MATERIAL:
            return cls._material(measure_id, value, path)
        if spec.value_type is ValueType.ARRAY:
            return cls._records(measure_id, spec, value, path)
        accepted, description = cls.PYTHON_TYPES.get(spec.value_type, (object, "any value"))
        wrong_type = cls._of_type(measure_id, spec, value, path, accepted, description)
        if wrong_type:
            return wrong_type
        if spec.values is not None and value not in spec.values:
            refused = cls.UNSUPPORTED_GENERATORS if (measure_id, spec.name) == cls.HEATING_MEASURE else {}
            return [
                Problem(
                    path=path,
                    code=ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN,
                    message=f"'{value}' is not a value of '{spec.name}' of '{measure_id}'",
                    accepted=tuple(accepted for accepted in spec.values if accepted not in refused),
                )
            ]
        return []

    @classmethod
    def _records(cls, measure_id: str, spec: OptionSpec, value: Any, path: str) -> List[Problem]:
        """Check the records of one array option: their fields, the required ones, and every value."""
        if not isinstance(value, list) or not value:
            return [Problem(path=path, code=ProblemCode.TYPE_INVALID, message=f"'{spec.name}' of '{measure_id}' is a non-empty list of records")]
        fields = {field.name: field for field in spec.fields or ()}
        problems: List[Problem] = []
        for index, record in enumerate(value):
            where = f"{path}[{index}]"
            if not isinstance(record, Mapping):
                problems.append(Problem(path=where, code=ProblemCode.TYPE_INVALID, message="a record is an object"))
                continue
            for name, field_value in record.items():
                field = fields.get(str(name))
                if field is None:
                    problems.append(
                        Problem(
                            path=f"{where}.{name}",
                            code=ProblemCode.MEASURE_OPTION_UNKNOWN,
                            message=f"a record of '{spec.name}' of '{measure_id}' has no field '{name}'",
                            accepted=tuple(fields),
                        )
                    )
                    continue
                problems.extend(cls._value(measure_id, field, field_value, f"{where}.{name}"))
            for name in CatalogueTable.required_fields(measure_id, spec.name):
                if name not in record:
                    problems.append(
                        Problem(
                            path=f"{where}.{name}",
                            code=ProblemCode.MEASURE_OPTION_MISSING,
                            message=f"every record of '{spec.name}' of '{measure_id}' states '{name}'",
                        )
                    )
        return problems

    @classmethod
    def _of_type(
        cls,
        measure_id: str,
        spec: OptionSpec,
        value: Any,
        path: str,
        accepted: Union[type, Tuple[type, ...]],
        description: str,
    ) -> List[Problem]:
        """Report one ``TYPE_INVALID`` problem when a value is not of the type its option declares.

        Args:
            measure_id: The catalogue id of the measure the option belongs to, for the message.
            spec: The option's specification; only its name reaches the message.
            value: The value the request sent.
            path: The request path the problem is reported against.
            accepted: The Python type, or tuple of types, that satisfies the declared type.
            description: The declared type as the message spells it, e.g. ``"an integer"``.

        Returns:
            An empty list when the value is of the accepted type, otherwise the one problem. A
            boolean is no number and no integer, and ``120.0`` is no integer (contract ``a2dc2f4``:
            an integer is written without a decimal point), which the message says.
        """
        if isinstance(value, accepted) and not (isinstance(value, bool) and accepted is not bool):
            return []
        message = f"'{spec.name}' of '{measure_id}' is {description} and the request sends {value!r}"
        if spec.value_type is ValueType.INTEGER and isinstance(value, float) and value.is_integer():
            message = f"{message}: {SchemaProblems.DECIMAL_POINT_REASON}"
        return [Problem(path=path, code=ProblemCode.TYPE_INVALID, message=message)]

    @classmethod
    def _material(cls, measure_id: str, value: Any, path: str) -> List[Problem]:
        """Refuse a ``material`` that names no ``materials.yaml`` row naming the measure (``material.unknown``).

        Example: ``eps_rigid_board`` is a material of ``external_insulation`` and not of
        ``cavity_wall_insulation``, so ``cavity_wall_insulation: {material: eps_rigid_board}`` is refused,
        with the ``asp_id`` of every row that names the measure.
        """
        if not isinstance(value, str):
            return [Problem(path=path, code=ProblemCode.TYPE_INVALID, message=f"a material is the asp_id of a materials.yaml row, not {value!r}")]
        accepted = MaterialTable.ids_for(measure_id)
        if value in accepted:
            return []
        return [
            Problem(
                path=path,
                code=ProblemCode.MATERIAL_UNKNOWN,
                message=(
                    f"'{value}' is no row of materials.yaml (contract {ContractFiles.contract_versions()['materials_version']}) "
                    f"that names {measure_id}"
                ),
                accepted=accepted,
            )
        ]

    @classmethod
    def _cost_bands(cls, measures: Sequence[Mapping[str, Any]]) -> List[Problem]:
        """Refuse a ``package.measures[i].cost`` block whose price band is not a price band.

        The frontend copies two prices out of the contract's material table into the measure (§3.4):
        euro per square metre, or euro per kWp for the array. A minimum above the maximum, a negative
        price or a value that is not finite is a request problem and not something to price around:
        an inverted band is refused by :class:`~hisim.economics.uncertainty.UncertainValue` in the
        middle of a build, and a negative one would publish a renovation that pays the owner. Every
        measure is checked, so a request with two bad blocks reports two problems.

        Args:
            measures: The package, structurally valid.

        Returns:
            One problem per measure whose block is present and unusable.
        """
        problems: List[Problem] = []
        for index, entry in enumerate(measures):
            block = entry.get(cls.COST_KEY)
            if not isinstance(block, Mapping):
                continue
            for low_key, high_key, unit in cls.COST_PAIRS:
                low, high = block.get(low_key), block.get(high_key)
                if not (_is_number(low) and _is_number(high)):
                    continue
                fault = cls._band_fault(_as_float(cast(float, low)), _as_float(cast(float, high)))
                if fault is None:
                    continue
                problems.append(
                    Problem(
                        path=f"{InventoryPaths.package_measure(index)}.{cls.COST_KEY}",
                        code=ProblemCode.MEASURE_COST_BAND_INVALID,
                        message=f"'{entry.get('id')}' states a price band of {low} to {high} {unit}, and {fault}",
                    )
                )
        return problems

    @classmethod
    def _band_fault(cls, minimum: float, maximum: float) -> Optional[str]:
        """What is wrong with one price band, or ``None`` when nothing is.

        Args:
            minimum: The cheap end.
            maximum: The expensive end.

        Returns:
            The half-sentence the problem message ends with, or ``None``.
        """
        if not math.isfinite(minimum) or not math.isfinite(maximum):
            return "a price has to be a finite number"
        if minimum < 0 or maximum < 0:
            return "a price cannot be negative"
        if minimum > maximum:
            return "the cheap end of a band cannot be above the expensive end"
        return None

    @classmethod
    def missing_row_message(cls, generator: HeatGenerator, lacking: str) -> str:
        """Return the translator's reason for a generator a per-generator table has no row for.

        Args:
            generator: The generator the table was asked for.
            lacking: What the table does not have for it, e.g. ``"no base twin"``.

        Returns:
            One sentence naming the generator: every member of :class:`HeatGenerator` is one a request
            may state, so the table lacks a row.
        """
        return f"the heat generator '{generator.value}' has {lacking}: the table lacks a row for it"

    @classmethod
    def _tabula(cls, inventory: Mapping[str, Any]) -> List[Problem]:
        """Refuse a dwelling the TABULA index cannot place: a typology the country has no rows of.

        It runs only on a request with no other problem, since it reads the required leaves and the
        country as valid.
        """
        from hisim.renovisor.tabula import (  # pylint: disable=import-outside-toplevel
            BuildingCodeSelector,
            TabulaUnresolvable,
        )

        general = _read(inventory, "building_config.general") or {}
        status = general.get("retrofit_status")
        try:
            BuildingCodeSelector.select(
                country=str(_read(inventory, "location.country_code")),
                tabula_building_type=TabulaBuildingType(general["tabula_building_type"]),
                construction_year=int(general["construction_year"]),
                retrofit_status=None if status is None else RetrofitStatus(status),
            )
        except TabulaUnresolvable as error:
            return [Problem(path=InventoryPaths.TABULA_BUILDING_TYPE, code=ProblemCode.TABULA_UNRESOLVABLE, message=str(error))]
        return []


def _read(document: Any, path: str) -> Any:
    """Return the value at one dotted path of a nested mapping, or ``None`` when it is absent or null."""
    current: Any = document
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _leaves(value: Any, prefix: str) -> Iterator[Tuple[str, Any]]:
    """Yield ``(path, value)`` for every leaf of a nested JSON-like structure, ``[i]`` for list indices."""
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield from _leaves(child, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{prefix}[{index}]")
    else:
        yield prefix, value

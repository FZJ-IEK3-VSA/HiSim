"""The calculation request: what a valid one is, and the typed view the rest of the layer reads.

One request is one house inventory plus one list of catalogue measures, and this module is the
only place that decides whether a document is one. It answers in two steps, and reports every
problem it finds rather than the first::

    request = Request.parse(document)        # raises RequestError with every problem at once
    request.house.heating.type_of_system     # HeatGenerator.CONVENTIONAL_GAS_HEATING

**Structural validation** runs the vendored ``calculation-request.schema.json`` itself, through
``jsonschema``'s Draft 2020-12 validator, rather than a hand-written mirror of it. The frontend
side's spec expected a pydantic mirror plus a test (T-SCHEMA) proving the mirror and the schema
agree; using the schema directly leaves nothing to prove, so the test became "the vendored mockup
validates, and a corpus of one-key mutations of it is rejected with the expected code and path"
(step 8 §3.1).

**Semantic validation** is everything the schema cannot express: that a measure id is one of the
catalogue's 50, that an option belongs to its measure, that an option the translator needs is present,
that the country has a TABULA typology, that two blocks do not state two different hot-water
storage volumes, that a TABULA row can be found, and that every room the translation heats through
a water circuit is colder than its emitters' design return. The catalogue facts those checks need are a
frozen table in this module (:class:`CatalogueTable`), not a YAML read at request time, so a
catalogue edit fails the build by name (T-CAT) and never a user's request.

Rule 5 of the contract is why no material database is read here: the request carries the physical
*properties* of a material, and its ``asp_id`` travels as provenance only. The only thing checked
about a material is that its conductivity is a positive number, which the schema already says.
"""

import json
import math
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple, Union

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaValidationError

from hisim import loadtypes as lt
from hisim.components.generic_boiler import BoilerEfficiencySources, BoilerType
from hisim.components.heating_curve import EmitterDesign
from hisim.renovisor.constants import BoilerEfficiency
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.vocabulary import (
    AirTightness,
    BuildingType,
    CollectorType,
    Country,
    FrameMaterial,
    HeatDistributionType,
    HeatGenerator,
    HotWaterSupply,
    RetrofitStatus,
    RoofShape,
    SolarThermalSupplies,
    TemperatureControl,
    VentilationType,
    WhiteAppliances,
)


class ProblemCode(str, Enum):
    """The codes ``problems.json`` carries, verbatim from §7 of the contract.

    They are deliberately dotted strings rather than ``UPPER_SNAKE`` reason codes: the frontend
    matches on them and the contract spells them this way. The first seven come out of the schema
    (:class:`SchemaProblems`), the rest out of the semantic checks (:class:`SemanticChecks`).
    """

    KEY_UNKNOWN = "key.unknown"
    TYPE_INVALID = "type.invalid"
    ENUM_UNKNOWN = "enum.unknown"
    RANGE_EXCEEDED = "range.exceeded"
    REQUIRED_MISSING = "required.missing"
    ONEOF_VIOLATED = "oneof.violated"
    SCHEMA_VERSION_UNSUPPORTED = "schema_version.unsupported"
    MEASURE_UNKNOWN = "measure.unknown"
    MEASURE_DUPLICATE = "measure.duplicate"
    MEASURE_OPTION_UNKNOWN = "measure.option.unknown"
    MEASURE_OPTION_MISSING = "measure.option.missing"
    MEASURE_OPTION_VALUE_UNKNOWN = "measure.option.value.unknown"
    ADDED_INSULATION_NOT_ALLOWED = "added_insulation.not_allowed"
    LOCATION_COUNTRY_UNSUPPORTED = "location.country.unsupported"
    HOT_WATER_CONFLICTING_VOLUMES = "hot_water.conflicting_volumes"
    TABULA_UNRESOLVABLE = "tabula.unresolvable"
    TABULA_VARIANT_CONFLICT = "tabula.variant_conflict"
    MEASURE_COST_BAND_INVALID = "measure.cost.band_invalid"
    HEATING_SCOP_NOT_A_HEAT_PUMP = "heating.scop.not_a_heat_pump"
    HEATING_SCOP_W55_ABOVE_W35 = "heating.scop.w55_above_w35"
    HEATING_SCOP_NOT_FINITE = "heating.scop.not_finite"
    HEATING_TYPE_UNSUPPORTED = "heating.type_of_system.unsupported"
    HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN = "heating.set_point.not_below_emitter_return"


@dataclass(frozen=True)
class Problem:
    """One reason a request was refused, at one path.

    Args:
        path: The dotted path of the offending value, with ``[i]`` for list indices, e.g.
            ``house.heating.type_of_system`` or ``measures[2].options.type_of_system``.
        code: Which kind of problem it is.
        message: One sentence a person can read, naming the value and what is wrong with it.
        accepted: For an unknown enum value, an unsupported country and an unsupported heat
            generator, the values that would have been accepted; ``None`` for every other code.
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
        structural: Whether the document is refused for its structure -- by the JSON Schema
            (:class:`SchemaProblems`), or because it cannot be read at all -- rather than by a
            semantic check (:class:`SemanticChecks`). The two never mix: the semantic checks run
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
    """Who the frontend shows an option to, as the catalogue's ``access_level`` says.

    ``EVERYONE`` options are the ones the fine-tuning page shows every user, ``EXPERTS`` options
    the ones it shows experts. Since route E (contract ``12da9bb``) the level no longer says whether
    a request must state the option -- the catalogue's ``required_when_stated`` and the translator's
    own needs do (:meth:`CatalogueTable.required`) -- but it still decides a measure's status: a
    measure is ``used`` when every ``everyone`` option it carries is (:class:`hisim.renovisor.apply.MeasureStatusRules`),
    as ``measure-capabilities.openapi.yaml`` defines it. An absent ``experts`` option the translator has a
    default for (an insulation's ``thickness_in_mm``) takes it and gets a ``defaulted`` line; any other absent
    option gets no line.
    """

    EVERYONE = "everyone"
    EXPERTS = "experts"


class ValueType(str, Enum):
    """What kind of value an option carries, as ``measures.yaml`` declares it.

    ``ENUM`` values are checked against the option's own ``values`` list. ``MATERIAL`` is the
    ``material`` option, which the catalogue declares with a name and an access level only: its
    values are generated from the ``materials.yaml`` rows whose ``measures`` name the measure
    (contract PR #10), and its request value is the material *object* of the schema, the row's
    properties copied by the frontend (rule 5). The catalogue writes no ``value_type`` for it;
    the member is HiSim's name for that shape. ``ARRAY`` is an option whose value is a list of
    records, each with the fields the catalogue's ``items`` declare (``photovoltaic_system.arrays``,
    the rating points of ``air_conditioners``; contract ``12da9bb``). The vendored request schema
    admits no list as an option value, so no request can carry one yet (:attr:`SemanticChecks.ARRAY_REFUSAL`).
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
        access_level: Who the frontend shows it to. It no longer says whether a request must carry
            the option (:meth:`CatalogueTable.required` does), but an ``everyone`` option still
            decides whether its measure is reported ``used`` (:class:`AccessLevel`).
        value_type: What kind of value it carries.
        values: The accepted values for an enum or a closed integer option; ``None`` for a free
            number or integer, and for a boolean.
        required_when_stated: The catalogue's ``required_when_stated``: an occurrence of the measure,
            or every record of an array option, must state it. Every such option is one the
            semantic checks require (:meth:`CatalogueTable.required`).
        plan_only: The catalogue's ``plan_only``: a stage-0 occurrence (what a building already
            has) does not take the option. Recorded for the table's equality with the catalogue;
            the request carries plans only.
        fields: For an ``ARRAY`` option, the fields of one record, in the catalogue's order;
            ``None`` for every other option.
    """

    name: str
    access_level: AccessLevel
    value_type: ValueType
    values: Optional[Tuple[Any, ...]] = None
    required_when_stated: bool = False
    plan_only: bool = False
    fields: Optional[Tuple["OptionSpec", ...]] = None


class CatalogueTable:
    """The 50 measures of the 2026-12-04 catalogue revision (contract ``12da9bb``, route E), frozen as code.

    The semantic checks need the ids, the option names, their access levels, their value lists and
    the catalogue's ``required_when_stated`` and ``plan_only`` flags, and reading ``measures.yaml``
    at request time would turn a catalogue edit into a refused user request. So the facts live here
    and the ``capabilities`` command's first job is to assert that this table equals the vendored
    file (T-CAT): a catalogue edit then fails the build, by name, before an image is ever published.
    The measure-level keys of route E (``stage_zero``, ``stage_zero_note``, ``envelope_element``)
    and every ``note`` are not frozen: they describe what a building already has, which the request
    does not carry yet (bead hisim-route-e-request-wrapper-16cb).

    The measures whose entry is an empty tuple carry no options at all -- the catalogue writes
    ``options: []`` for them, and a request may send no ``options`` key or an empty one.
    """

    #: The ``experts`` option most measures share and no HiSim parameter receives.
    INSTALLATION_YEAR: ClassVar[str] = "installation_year"

    #: The option whose request value is the material object of the schema rather than one of the
    #: catalogue's class names; rule 5 of the contract moved the resolution to the frontend.
    MATERIAL: ClassVar[str] = "material"

    #: measure id -> its options, in the order the catalogue declares them.
    BY_ID: ClassVar[Dict[str, Tuple[OptionSpec, ...]]] = {
        "external_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "internal_dry_lining_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "internal_thermal_plaster_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "cavity_wall_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER, plan_only=True),
            OptionSpec("fill_extent_in_percent", AccessLevel.EVERYONE, ValueType.NUMBER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "windows": (
            OptionSpec("glazing_panes", AccessLevel.EVERYONE, ValueType.INTEGER, values=(1, 2, 3)),
            OptionSpec("frame_material", AccessLevel.EVERYONE, ValueType.ENUM, values=("wood", "plastic", "metal", "composite")),
            OptionSpec("low_emissivity_coating", AccessLevel.EVERYONE, ValueType.BOOLEAN),
            OptionSpec("u_value_in_watt_per_m2_per_kelvin", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "window_shading": (
            OptionSpec(
                "type_of_system",
                AccessLevel.EVERYONE,
                ValueType.ENUM,
                values=(
                    "outside_automated_exterior", "outside_automated_in_wall", "outside_automated_in_wall_insulated", "outside_manual_exterior",
                    "outside_manual_in_wall", "outside_manual_in_wall_insulated", "inside_permanent", "inside_manual", "inside_automatic",
                ),
            ),
            OptionSpec("solar_transmittance", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("area_in_m2", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "external_doors": (
            OptionSpec("glazing_panes", AccessLevel.EVERYONE, ValueType.INTEGER, values=(0, 1, 2, 3)),
            OptionSpec("frame_material", AccessLevel.EVERYONE, ValueType.ENUM, values=("wood", "plastic", "metal", "composite")),
            OptionSpec("u_value_in_watt_per_m2_per_kelvin", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "facade_surface": (
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec(
                "finish",
                AccessLevel.EXPERTS,
                ValueType.ENUM,
                values=(
                    "impervious_cladding_full_height", "impervious_cladding_above_facing_masonry", "render_full_height", "render_above_facing_masonry",
                    "facing_masonry_tooled_flush_joints", "facing_masonry_recessed_joints", "facing_masonry_flush_sills_and_copings", "ventilated_facade",
                ),
            ),
            OptionSpec("hydrophobic_coating", AccessLevel.EXPERTS, ValueType.BOOLEAN),
        ),
        "basement_ceiling_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "basement_internal_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "basement_external_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "external_foundation_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "solid_ground_floor_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "suspended_ground_floor_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "warm_roof_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "rafter_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "room_in_roof_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "rolled_out_attic_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "top_floor_ceiling_insulation": (
            OptionSpec("material", AccessLevel.EVERYONE, ValueType.MATERIAL),
            OptionSpec("thickness_in_mm", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("declared_thermal_conductivity_in_w_per_m_k", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "roof_covering": (
            OptionSpec(
                "type_of_system",
                AccessLevel.EVERYONE,
                ValueType.ENUM,
                values=("concrete_tiles", "clay_tiles", "slate", "metal", "bitumen_membrane", "green_roof"),
            ),
            OptionSpec("reflective_paint", AccessLevel.EXPERTS, ValueType.BOOLEAN),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "chimney_removal": (
            OptionSpec("extent", AccessLevel.EVERYONE, ValueType.ENUM, values=("complete", "internal")),
        ),
        "ventilation_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.EVERYONE,
                ValueType.ENUM,
                values=(
                    "mechanical_extract", "demand_controlled_extract", "intermittent_extract_ventilation", "mechanical_ventilation_with_heat_recovery",
                    "window_trickle_vent", "passive_stack_ventilation",
                ),
                required_when_stated=True,
            ),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("heat_recovery_efficiency_in_percent", AccessLevel.EXPERTS, ValueType.NUMBER),
        ),
        "dehumidifier": (
            OptionSpec("type_of_system", AccessLevel.EVERYONE, ValueType.ENUM, values=("stand_alone_dehumidifier", "ventilating_dehumidifier")),
        ),
        "shallow_air_tightness_measures": (),
        "hot_water_tank_and_pipe_insulation": (),
        "hydraulic_balancing": (),
        "radiator_reflector_panels": (),
        "low_energy_lighting": (),
        "heating_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.EVERYONE,
                ValueType.ENUM,
                values=(
                    "air_source_heat_pump", "ground_source_heat_pump", "hybrid_heat_pump", "electric_heating", "electric_storage_heater", "micro_chp",
                    "biomass_heating", "pellet_heating", "woodchip_heating", "district_heating", "hvo_heating", "hydrogen_heating", "conventional_gas_heating",
                    "conventional_oil_heating", "conventional_lpg_heating", "condensing_gas_heating", "condensing_oil_heating", "condensing_lpg_heating",
                ),
                required_when_stated=True,
            ),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("storage_volume_in_liter", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("electric_backup_heater", AccessLevel.EXPERTS, ValueType.BOOLEAN),
            OptionSpec("power_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("power_w35_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("power_w55_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("scop_en14825_w35", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("scop_en14825_w55", AccessLevel.EXPERTS, ValueType.NUMBER),
        ),
        "heat_distribution_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.EVERYONE,
                ValueType.ENUM,
                values=("surface_heating", "low_temperature_radiator", "conventional_radiator", "warm_air_heating"),
                required_when_stated=True,
            ),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("design_flow_temperature_in_celsius", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("duct_insulation", AccessLevel.EXPERTS, ValueType.BOOLEAN),
        ),
        "air_conditioners": (
            OptionSpec("type_of_system", AccessLevel.EVERYONE, ValueType.ENUM, values=("split", "multi_split", "vrf", "evaporative_cooling")),
            OptionSpec(
                "cooling_rating_points",
                AccessLevel.EXPERTS,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("outdoor_temperature_in_celsius", AccessLevel.EXPERTS, ValueType.NUMBER, required_when_stated=True),
                    OptionSpec("efficiency", AccessLevel.EXPERTS, ValueType.NUMBER, required_when_stated=True),
                    OptionSpec("capacity_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER, required_when_stated=True),
                ),
            ),
            OptionSpec(
                "heating_rating_points",
                AccessLevel.EXPERTS,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("outdoor_temperature_in_celsius", AccessLevel.EXPERTS, ValueType.NUMBER, required_when_stated=True),
                    OptionSpec("efficiency", AccessLevel.EXPERTS, ValueType.NUMBER, required_when_stated=True),
                    OptionSpec("capacity_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER, required_when_stated=True),
                ),
            ),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
        ),
        "hot_water_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.EVERYONE,
                ValueType.ENUM,
                values=(
                    "from_space_heating_combi", "from_space_heating_cylinder", "electric_storage_water_heater", "gas_storage_water_heater",
                    "oil_storage_water_heater", "electric_instantaneous_water_heater", "gas_instantaneous_water_heater", "lpg_instantaneous_water_heater",
                    "outdoor_air_heat_pump_water_heater", "indoor_air_heat_pump_water_heater", "exhaust_air_heat_pump_water_heater", "district_heating",
                ),
                required_when_stated=True,
            ),
            OptionSpec("storage_volume_in_liter", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("immersion_backup", AccessLevel.EXPERTS, ValueType.BOOLEAN),
            OptionSpec("electric_showers", AccessLevel.EVERYONE, ValueType.INTEGER, values=(0, 1, 2, 3, 4)),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("shower_waste_water_heat_recovery", AccessLevel.EXPERTS, ValueType.BOOLEAN),
            OptionSpec("cylinder_thermostat", AccessLevel.EXPERTS, ValueType.BOOLEAN),
            OptionSpec("low_flow_fixtures", AccessLevel.EXPERTS, ValueType.BOOLEAN),
        ),
        "temperature_control_system": (
            OptionSpec(
                "type_of_system",
                AccessLevel.EVERYONE,
                ValueType.ENUM,
                values=("traditional_thermostats", "smart_heating_control_system", "energy_management_system"),
            ),
        ),
        "white_appliances": (),
        "consumer_unit": (),
        "photovoltaic_system": (
            OptionSpec("size_in_percent_of_roof_area", AccessLevel.EVERYONE, ValueType.INTEGER),
            OptionSpec(
                "arrays",
                AccessLevel.EVERYONE,
                ValueType.ARRAY,
                fields=(
                    OptionSpec("power_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER),
                    OptionSpec("azimuth_in_degree", AccessLevel.EXPERTS, ValueType.NUMBER),
                    OptionSpec("tilt_in_degree", AccessLevel.EXPERTS, ValueType.NUMBER),
                    OptionSpec("shading_losses_in_percent", AccessLevel.EXPERTS, ValueType.NUMBER),
                    OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
                    OptionSpec("remaining_performance_in_percent", AccessLevel.EXPERTS, ValueType.NUMBER),
                    OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
                ),
            ),
        ),
        "battery_system": (
            OptionSpec("capacity_in_kwh", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("power_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("state_of_health_in_percent", AccessLevel.EXPERTS, ValueType.NUMBER),
        ),
        "solar_thermal_system": (
            OptionSpec("supplies", AccessLevel.EVERYONE, ValueType.ENUM, values=("dhw_only", "dhw_and_space_heating")),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
            OptionSpec("condition", AccessLevel.EXPERTS, ValueType.ENUM, values=("good", "medium", "bad")),
            OptionSpec("collector_area_in_m2", AccessLevel.EVERYONE, ValueType.NUMBER),
            OptionSpec("azimuth_in_degree", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("tilt_in_degree", AccessLevel.EXPERTS, ValueType.NUMBER),
        ),
        "other_electricity_generation": (
            OptionSpec("rated_power_wind_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("rated_power_hydro_in_watt", AccessLevel.EXPERTS, ValueType.NUMBER),
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "electric_vehicle": (
            OptionSpec("number", AccessLevel.EVERYONE, ValueType.INTEGER),
        ),
        "temperature_setpoints": (
            OptionSpec("heating_setpoint_in_celsius", AccessLevel.EVERYONE, ValueType.NUMBER),
            OptionSpec("cooling_setpoint_in_celsius", AccessLevel.EVERYONE, ValueType.NUMBER),
        ),
        "diy_sealing_of_air_leaks": (),
        "window_thermal_covers": (
            OptionSpec("installation_year", AccessLevel.EXPERTS, ValueType.INTEGER),
        ),
        "optimize_behaviour_for_self_consumption_of_pv": (),
        "hygrothermal_assessment": (
            OptionSpec("includes_mould_growth", AccessLevel.EXPERTS, ValueType.BOOLEAN),
        ),
        "ventilation_concept": (),
        "wooden_beam_end_survey": (),
        "airtightness_test": (),
        "overheating_risk_assessment": (),
        "electrical_grid_capacity_check": (),
    }

    #: measure id -> the options a package entry of it must state, beyond the catalogue's
    #: ``required_when_stated`` ones (:meth:`required`). Since route E (contract ``12da9bb``) an
    #: ``everyone`` option is one the frontend shows every user, not one every request states: the
    #: notes let a plan leave a setpoint, a collector's ``supplies`` or a cavity's
    #: ``fill_extent_in_percent`` unset. These are the ``everyone`` options HiSim refused a package
    #: without before route E, under their route E names, because the translator reads each of them
    #: to act and the catalogue says nothing about their absence: the material of the twelve
    #: insulation measures it models, the panes, frame and coating of a window, the panes and frame
    #: of a door, a temperature control's type, the roof share of an array and the number of cars.
    #: A measure HiSim does not act on
    #: requires nothing of its own. Two former entries follow an absence rule of the catalogue
    #: instead: an unset ``supplies`` is read as ``dhw_only``, and an unset
    #: ``heating_setpoint_in_celsius`` keeps the house's setpoint (:class:`hisim.renovisor.apply.MeasureRegistry`).
    REQUIRED_BY_THE_TRANSLATOR: ClassVar[Dict[str, Tuple[str, ...]]] = {
        **{
            measure_id: ("material",)
            for measure_id in (
                "external_insulation",
                "internal_dry_lining_insulation",
                "cavity_wall_insulation",
                "basement_ceiling_insulation",
                "basement_internal_insulation",
                "basement_external_insulation",
                "solid_ground_floor_insulation",
                "suspended_ground_floor_insulation",
                "warm_roof_insulation",
                "rafter_insulation",
                "rolled_out_attic_insulation",
                "top_floor_ceiling_insulation",
            )
        },
        "windows": ("glazing_panes", "frame_material", "low_emissivity_coating"),
        "external_doors": ("glazing_panes", "frame_material"),
        "temperature_control_system": ("type_of_system",),
        "photovoltaic_system": ("size_in_percent_of_roof_area",),
        "electric_vehicle": ("number",),
    }

    @classmethod
    def ids(cls) -> Tuple[str, ...]:
        """Return every catalogue id, in the catalogue's own order."""
        return tuple(cls.BY_ID)

    @classmethod
    def required(cls, measure_id: str) -> Tuple[str, ...]:
        """Return the options a package entry of one measure must state, in the catalogue's order.

        They are the catalogue's ``required_when_stated`` options and the ones the translator needs
        to act (:attr:`REQUIRED_BY_THE_TRANSLATOR`). Example: ``required("heating_system")`` is
        ``("type_of_system",)``, ``required("external_doors")`` is
        ``("glazing_panes", "frame_material")``.

        Args:
            measure_id: A catalogue id.

        Returns:
            The option names; empty for a measure that requires none.

        Raises:
            KeyError: When the id is not in the catalogue.
        """
        extra = cls.REQUIRED_BY_THE_TRANSLATOR.get(measure_id, ())
        return tuple(
            option.name for option in cls.BY_ID[measure_id] if option.required_when_stated or option.name in extra
        )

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
        """Return the option of one measure whose request value is a material object, or ``None``.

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
    #: are required since the shared schema of 2026-09-24 (renovisorissues !19, §3.17), because
    #: several subsidy bonuses depend on the answer and a request that does not give it is refused
    #: rather than priced on an assumption.
    REQUIRED_REASONS: ClassVar[Dict[str, str]] = {
        "applicant": (
            "the request must say who applies for the subsidies, at least whether the dwelling is "
            "their main residence (§3.17)"
        ),
        "applicant.main_residence": (
            "several subsidy bonuses depend on whether the dwelling is the applicant's main "
            "residence, so the request must say (§3.17)"
        ),
    }

    #: How many of its alternatives a choice between required keys asks for, by keyword.
    CHOICE_WORDING: ClassVar[Dict[str, str]] = {"oneOf": "exactly one", "anyOf": "at least one"}

    @classmethod
    def validator(cls) -> Draft202012Validator:
        """Return a validator over the vendored request schema.

        Returns:
            A Draft 2020-12 validator; building one is cheap and a fresh one cannot carry state
            from a previous document.
        """
        return Draft202012Validator(ContractFiles.request_schema())

    @classmethod
    def of(cls, document: Any) -> Tuple[Problem, ...]:
        """Return every structural problem of one document, in path order.

        Args:
            document: The parsed request, as JSON or YAML produced it.

        Returns:
            One :class:`Problem` per fault; an empty tuple for a document the schema accepts.
        """
        problems: List[Problem] = []
        for error in sorted(cls.validator().iter_errors(document), key=lambda item: list(item.absolute_path)):
            problems.extend(cls._of_error(error))
        return tuple(problems)

    @classmethod
    def _of_error(cls, error: SchemaValidationError) -> List[Problem]:
        """Return the problems of one validator error; more than one for a set of unknown keys."""
        path = cls.path_of(error.absolute_path)
        keyword = str(error.validator)
        if keyword == "additionalProperties":
            return [
                Problem(
                    path=cls.join(path, name),
                    code=ProblemCode.KEY_UNKNOWN,
                    message=f"'{name}' is not a field of this object",
                )
                for name in cls._unexpected(error)
            ]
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
                    if path == "schema_version"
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
        return [Problem(path=path, code=code, message=error.message, accepted=accepted)]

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

        ``house.battery`` is a ``oneOf`` and ``house.pv_system`` an ``anyOf`` whose every branch is
        a bare ``required``: which way a device is sized. Both are ``oneof.violated``, the code the
        shared spec names for either (translator-implementation-spec §3); an ``anyOf`` over types
        stays ``type.invalid``.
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
            ``house.building.roof.shape`` for object keys, ``measures[2].id`` for list indices;
            the empty string for the document itself.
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
        """Return *path* extended by one object key, handling the document root."""
        return f"{path}.{name}" if path else name


@dataclass(frozen=True)
class Material:
    """The physical properties of one insulation material, as the request carries them.

    Field names are ``materials.yaml``'s verbatim, because the frontend copies the row and the
    backend reads no catalogue (rule 5). ``asp_id`` is provenance: it is reported and never
    looked up. Only ``thermal_conductivity_w_mk`` reaches the physics; the other three are
    recorded in the mapping report, and ``co2_footprint_a1_a3_c3_c4_kg_m2`` feeds the embodied
    carbon of ``result.json``.

    Args:
        asp_id: The materials database's own id of the row the frontend copied.
        thermal_conductivity_w_mk: Lambda in W/(m·K); the only property the U-value arithmetic uses.
        heat_capacity_j_kgk: Specific heat capacity in J/(kg·K), recorded only.
        density_kg_m3: Density in kg/m³, the midpoint of the file's range, recorded only.
        co2_footprint_a1_a3_c3_c4_kg_m2: EN 15804+A2 footprint per square metre.
        lifespan_years: Expected service life, recorded only.
    """

    asp_id: str
    thermal_conductivity_w_mk: float
    heat_capacity_j_kgk: Optional[float] = None
    density_kg_m3: Optional[float] = None
    co2_footprint_a1_a3_c3_c4_kg_m2: Optional[float] = None
    lifespan_years: Optional[float] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Material":
        """Build a material from one request object, ignoring nothing and inventing nothing."""
        return cls(
            asp_id=str(raw["asp_id"]),
            thermal_conductivity_w_mk=float(raw["thermal_conductivity_w_mk"]),
            heat_capacity_j_kgk=cls._number(raw.get("heat_capacity_j_kgk")),
            density_kg_m3=cls._number(raw.get("density_kg_m3")),
            co2_footprint_a1_a3_c3_c4_kg_m2=cls._number(raw.get("co2_footprint_a1_a3_c3_c4_kg_m2")),
            lifespan_years=cls._number(raw.get("lifespan_years")),
        )

    @classmethod
    def _number(cls, value: Any) -> Optional[float]:
        """Return a number as a float, or ``None`` when the request did not carry the field."""
        return None if value is None else float(value)


@dataclass(frozen=True)
class Layer:
    """One insulation layer a measure added to one envelope element.

    The schema's ``added_insulation`` is a single object because one layer is the common case;
    the internal model stores a list, because two measures on one element are two real layers and
    the second is applied to the result of the first (F-spec §4.2).

    Args:
        placement: The ``building_components`` vocabulary value naming where the layer sits.
            Provenance in this release: it does not enter the arithmetic.
        thickness_in_mm: The layer's thickness.
        material: Its material's properties.
        air_barrier: Whether an air barrier was installed with it; no HiSim parameter.
    """

    placement: str
    thickness_in_mm: int
    material: Material
    air_barrier: Optional[bool] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Layer":
        """Build a layer from one ``added_insulation`` object of the renovated house."""
        barrier = raw.get("air_barrier")
        return cls(
            placement=str(raw["placement"]),
            thickness_in_mm=int(raw["thickness_in_mm"]),
            material=Material.from_dict(raw["material"]),
            air_barrier=None if barrier is None else bool(barrier),
        )


@dataclass(frozen=True)
class Element:
    """One of the five envelope elements, as the renovated house carries it.

    Every field is optional, and several belong to one element only. An absent
    ``u_value_in_watt_per_m2_per_kelvin`` keeps the U-value of the TABULA row of the variant
    ``building.retrofit_status`` selects (§3.4); an absent ``area_in_m2`` keeps the archetype's
    area, scaled to the conditioned floor area.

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
        building_type: The homeowner's answer, which selects the TABULA typology.
        construction_year: The year the TABULA age band is chosen by.
        absolute_conditioned_floor_area_in_m2: Heated living area; scales every TABULA area.
        set_heating_temperature_in_celsius: The room set point, which propagates to the heat
            distribution controller.
        roof, facade, floor, window, door: The five envelope elements.
        number_of_storeys: Recorded; the archetype's own storey count is used.
        tabula_building_code: The expert override that skips the derivation entirely.
        retrofit_status: Which TABULA variant the archetype is; ``None`` when the request leaves
            it out (``unrenovated``, or a stated code's own variant).
    """

    building_type: BuildingType
    construction_year: int
    absolute_conditioned_floor_area_in_m2: float
    set_heating_temperature_in_celsius: float
    roof: Element
    facade: Element
    floor: Element
    window: Element
    door: Element
    number_of_storeys: Optional[int] = None
    tabula_building_code: Optional[str] = None
    retrofit_status: Optional[RetrofitStatus] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Building":
        """Build the building block from the renovated house."""
        storeys = raw.get("number_of_storeys")
        code = raw.get("tabula_building_code")
        return cls(
            building_type=BuildingType(raw["building_type"]),
            construction_year=int(raw["construction_year"]),
            absolute_conditioned_floor_area_in_m2=float(raw["absolute_conditioned_floor_area_in_m2"]),
            set_heating_temperature_in_celsius=float(raw["set_heating_temperature_in_celsius"]),
            roof=Element.from_dict(raw["roof"]),
            facade=Element.from_dict(raw["facade"]),
            floor=Element.from_dict(raw["floor"]),
            window=Element.from_dict(raw["window"]),
            door=Element.from_dict(raw["door"]),
            number_of_storeys=None if storeys is None else int(storeys),
            tabula_building_code=None if code is None else str(code),
            retrofit_status=_member(RetrofitStatus, raw.get("retrofit_status")),
        )


@dataclass(frozen=True)
class Occupancy:
    """Who lives in the dwelling, and how they use it.

    In the MVP none of it reaches the simulation: every household is the predefined CHR01 couple
    (decision D-C). ``pv_self_consumption_optimised`` is the one field a measure writes.

    Args:
        number_of_residents: How many people live there.
        home_office_days_per_week: How many working days are spent at home.
        pv_self_consumption_optimised: Whether the household shifts loads into the sunshine.
    """

    number_of_residents: int
    home_office_days_per_week: Optional[float] = None
    pv_self_consumption_optimised: Optional[bool] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Occupancy":
        """Build the occupancy block from the renovated house."""
        days = raw.get("home_office_days_per_week")
        return cls(
            number_of_residents=int(raw["number_of_residents"]),
            home_office_days_per_week=None if days is None else float(days),
            pv_self_consumption_optimised=_boolean(raw.get("pv_self_consumption_optimised")),
        )


@dataclass(frozen=True)
class Heating:
    """The heat generator and what is known about it.

    ``flow_temperature_in_celsius`` and ``seasonal_efficiency_in_percent`` describe the generator
    the dwelling has; a ``heating_system`` measure removes both, because they described the
    machine it replaced.

    Args:
        type_of_system: The generator, which selects the base file.
        cooking_range: Whether the generator is a range cooker; no HiSim component.
        secondary: A second heat source; no HiSim component.
        flow_temperature_in_celsius: The heating circuit's design flow temperature.
        seasonal_efficiency_in_percent: The generator's seasonal efficiency.
        heatpump_scop_en14825_w35: The heat pump's rated SCOP for the low-temperature application.
        heatpump_scop_en14825_w55: The same for the medium-temperature application.
    """

    type_of_system: HeatGenerator
    cooking_range: Optional[bool] = None
    secondary: Optional[str] = None
    flow_temperature_in_celsius: Optional[float] = None
    seasonal_efficiency_in_percent: Optional[float] = None
    heatpump_scop_en14825_w35: Optional[float] = None
    heatpump_scop_en14825_w55: Optional[float] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Heating":
        """Build the heating block from the renovated house."""
        flow = raw.get("flow_temperature_in_celsius")
        efficiency = raw.get("seasonal_efficiency_in_percent")
        secondary = raw.get("secondary")
        return cls(
            type_of_system=HeatGenerator(raw["type_of_system"]),
            cooking_range=_boolean(raw.get("cooking_range")),
            secondary=None if secondary is None else str(secondary),
            flow_temperature_in_celsius=None if flow is None else float(flow),
            seasonal_efficiency_in_percent=None if efficiency is None else float(efficiency),
            heatpump_scop_en14825_w35=_optional_float(raw.get("heatpump_scop_en14825_w35")),
            heatpump_scop_en14825_w55=_optional_float(raw.get("heatpump_scop_en14825_w55")),
        )


@dataclass(frozen=True)
class HotWater:
    """How domestic hot water is made and stored.

    The schema requires ``supply`` of a request that carries the block at all, but the
    ``hot_water_tank_and_pipe_insulation`` measure creates the block on a house that had none,
    so the renovated house can carry a block without a supply. ``None`` there means the
    translator's own default, and the report says so.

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
    """A photovoltaic array, sized by its power, by the share of roof it covers, or by both.

    With both (shared schema of 2026-09-25, §3.13) the power sizes the array and the share is
    recorded. The block's ``shading_losses_in_percent`` is not read: ``PVSystem`` has no shading
    loss, and the leaf is reported ``not_implemented_yet``.

    Args:
        power_in_watt: The array's installed peak power, which pins it when stated.
        size_in_percent_of_roof_area: The share of the usable roof the array covers.
        azimuth: Degrees, 180 being south.
        tilt: Degrees from horizontal.
    """

    power_in_watt: Optional[float] = None
    size_in_percent_of_roof_area: Optional[int] = None
    azimuth: Optional[float] = None
    tilt: Optional[float] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "PvSystem":
        """Build the photovoltaic block from the renovated house."""
        share = raw.get("size_in_percent_of_roof_area")
        return cls(
            power_in_watt=None if raw.get("power_in_watt") is None else float(raw["power_in_watt"]),
            size_in_percent_of_roof_area=None if share is None else int(share),
            azimuth=None if raw.get("azimuth") is None else float(raw["azimuth"]),
            tilt=None if raw.get("tilt") is None else float(raw["tilt"]),
        )


@dataclass(frozen=True)
class Battery:
    """A household battery, sized either by its capacity or by the days it should cover.

    The request schema's ``house.battery`` offers the capacity or the legacy ``days_to_cover``, with
    an optional ``power_in_watt`` beside either (shared schema of 2026-09-25, §3.14); the
    ``battery_system`` measure writes the same power from its own option (contract 882a8c1).

    Args:
        custom_battery_capacity_generic_in_kilowatt_hour: The battery's usable capacity.
        days_to_cover: How many days of household electricity a battery sized by days should hold.
        power_in_watt: The battery's charging and discharging power, when the house or a measure
            states it; 0.5 C of the capacity otherwise.
    """

    custom_battery_capacity_generic_in_kilowatt_hour: Optional[float] = None
    days_to_cover: Optional[int] = None
    power_in_watt: Optional[float] = None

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
        )


@dataclass(frozen=True)
class SolarThermal:
    """A solar thermal collector and the storage it feeds.

    Args:
        supplies: What the collector feeds.
        collector_type: Flat plate or evacuated tube.
        area_m2: The absorber area; HiSim's own field name, without the ``_in_``.
        storage_volume_in_liter: The hot-water storage volume, the same storage as ``hot_water``.
    """

    supplies: SolarThermalSupplies
    collector_type: Optional[CollectorType] = None
    area_m2: Optional[float] = None
    storage_volume_in_liter: Optional[float] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "SolarThermal":
        """Build the solar-thermal block from the renovated house."""
        volume = raw.get("storage_volume_in_liter")
        return cls(
            supplies=SolarThermalSupplies(raw["supplies"]),
            collector_type=_member(CollectorType, raw.get("collector_type")),
            area_m2=None if raw.get("area_m2") is None else float(raw["area_m2"]),
            storage_volume_in_liter=None if volume is None else float(volume),
        )


@dataclass(frozen=True)
class ElectricVehicles:
    """The home-charged electric cars, which are the only vehicles that touch the simulation.

    Args:
        number: How many cars are charged at the dwelling; one or two.
        commuting_distance_in_km: The one-way commute the driving profile is built from.
        charging_power_in_watt: The wallbox's power.
    """

    number: int
    commuting_distance_in_km: Optional[int] = None
    charging_power_in_watt: Optional[int] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ElectricVehicles":
        """Build the vehicle block from the renovated house."""
        distance = raw.get("commuting_distance_in_km")
        power = raw.get("charging_power_in_watt")
        return cls(
            number=int(raw["number"]),
            commuting_distance_in_km=None if distance is None else int(distance),
            charging_power_in_watt=None if power is None else int(power),
        )


@dataclass(frozen=True)
class House:
    """The whole dwelling, typed, as it stands after the measures were applied.

    An absent optional block is ``None`` rather than an empty object, because "no battery" and
    "a battery nobody said anything about" are different houses and the switch table of §5.4 of
    the contract reads the difference.

    Args:
        building: The archetype, the geometry and the five envelope elements.
        occupancy: Who lives there.
        heating: The heat generator.
        heat_distribution: How the heat reaches the rooms.
        hot_water: How hot water is made; ``None`` means the translator's own default applies.
        ventilation, temperature_control, air_conditioning, appliances: The four optional blocks
            that carry one or two fields each.
        pv_system, battery, solar_thermal_system, electric_vehicles: The four optional devices.
    """

    building: Building
    occupancy: Occupancy
    heating: Heating
    heat_distribution: HeatDistributionType
    hot_water: Optional[HotWater] = None
    ventilation_type: Optional[VentilationType] = None
    air_tightness: Optional[AirTightness] = None
    temperature_control: Optional[TemperatureControl] = None
    air_conditioning_power_in_watt: Optional[int] = None
    white_appliances: Optional[WhiteAppliances] = None
    pv_system: Optional[PvSystem] = None
    battery: Optional[Battery] = None
    solar_thermal_system: Optional[SolarThermal] = None
    electric_vehicles: Optional[ElectricVehicles] = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "House":
        """Build the typed house from the renovated house dictionary.

        Args:
            raw: The ``house`` block of a validated request, after ``apply`` has written the
                measures into a copy of it.

        Returns:
            The typed view every later step reads. Nothing is defaulted here: an absent block
            stays absent, and :mod:`hisim.renovisor.translate` is what names the defaults and
            reports them.
        """
        ventilation = raw.get("ventilation") or {}
        control = raw.get("temperature_control") or {}
        conditioning = raw.get("air_conditioning") or {}
        appliances = raw.get("appliances") or {}
        return cls(
            building=Building.from_dict(raw["building"]),
            occupancy=Occupancy.from_dict(raw["occupancy"]),
            heating=Heating.from_dict(raw["heating"]),
            heat_distribution=HeatDistributionType(raw["heat_distribution"]["type_of_system"]),
            hot_water=cls._block(HotWater, raw.get("hot_water")),
            ventilation_type=_member(VentilationType, ventilation.get("type_of_system")),
            air_tightness=_member(AirTightness, ventilation.get("air_tightness")),
            temperature_control=_member(TemperatureControl, control.get("type_of_system")),
            air_conditioning_power_in_watt=(
                None if conditioning.get("power_in_watt") is None else int(conditioning["power_in_watt"])
            ),
            white_appliances=_member(WhiteAppliances, appliances.get("white_appliances")),
            pv_system=cls._block(PvSystem, raw.get("pv_system")),
            battery=cls._block(Battery, raw.get("battery")),
            solar_thermal_system=cls._block(SolarThermal, raw.get("solar_thermal_system")),
            electric_vehicles=cls._block(ElectricVehicles, raw.get("electric_vehicles")),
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
    """One catalogue measure of a package, as the request carries it.

    Args:
        id: The catalogue id.
        options: The option values by name, with a ``material`` option already built into a
            :class:`Material`.
    """

    id: str
    options: Mapping[str, Any]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Measure":
        """Build one measure from its request object, expanding a material option."""
        measure_id = str(raw["id"])
        options: Dict[str, Any] = {}
        for name, value in (raw.get("options") or {}).items():
            spec = CatalogueTable.option(measure_id, str(name))
            is_material = spec is not None and spec.value_type is ValueType.MATERIAL
            options[str(name)] = Material.from_dict(value) if is_material and isinstance(value, Mapping) else value
        return cls(id=measure_id, options=options)


@dataclass(frozen=True)
class Request:
    """One validated calculation request: where the house is, what it is, and what to do to it.

    Args:
        schema_version: The request schema version; ``1`` today.
        country: The country the dwelling stands in.
        postcode: Recorded in the mapping report; there is one weather station per country.
        house: The house as the request describes it, before the measures.
        measures: The package, in the order it is applied.
        document: The validated document itself, which ``apply`` deep-copies and the content
            hash is computed over.
    """

    schema_version: int
    country: Country
    postcode: Optional[str]
    house: House
    measures: Tuple[Measure, ...]
    document: Mapping[str, Any]

    @classmethod
    def parse(cls, document: Any) -> "Request":
        """Validate one document and return the typed request.

        Args:
            document: The parsed request, as JSON or YAML produced it.

        Returns:
            The typed request.

        Raises:
            RequestError: With every structural and semantic problem the document has. Semantic
                checks run only when the structure is sound, because a check reading a field the
                schema rejected would report the same fault twice in different words.
        """
        structural = SchemaProblems.of(document)
        if structural:
            raise RequestError(structural, structural=True)
        semantic = SemanticChecks.of(document)
        if semantic:
            raise RequestError(semantic)
        location = document["location"]
        postcode = location.get("postcode")
        return cls(
            schema_version=int(document["schema_version"]),
            country=Country(location["country"]),
            postcode=None if postcode is None else str(postcode),
            house=House.from_dict(document["house"]),
            measures=tuple(Measure.from_dict(entry) for entry in document["measures"]),
            document=document,
        )

    def content_hash(self) -> str:
        """Return the first 16 hexadecimal characters of the SHA-256 of the canonical request.

        Canonical means object keys sorted recursively, no insignificant whitespace and UTF-8 --
        the same recipe the backend uses for the job id, so the energy-system file's name is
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
        import hashlib

        canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _member(vocabulary: Any, raw: Any) -> Any:
    """Return the member of *vocabulary* whose value is *raw*, or ``None`` when *raw* is absent."""
    return None if raw is None else vocabulary(raw)


def _optional_float(raw: Any) -> Optional[float]:
    """Return a stated number as a float, or ``None`` when the request leaves it out."""
    return None if raw is None else float(raw)


def _boolean(raw: Any) -> Optional[bool]:
    """Return a boolean as itself, or ``None`` when the request did not carry the field."""
    return None if raw is None else bool(raw)


class SemanticChecks:
    """Everything a valid request must satisfy that the JSON Schema cannot say.

    The schema knows the shape of a measure entry but not the catalogue; it knows the range of
    ``electric_vehicles.number`` but not that a measure may raise it past two; it knows the three
    countries but not which of them has a TABULA typology. Those are the checks here, and each of
    them maps to exactly one code of §7 of the contract so that a frontend can act on the answer
    without reading the message.

    Every check runs, and every problem is collected: a request with a wrong country and two
    duplicate measures reports three problems, not one.
    """

    #: The most electric vehicles the request may end up with after the measures.
    MAXIMUM_VEHICLES: ClassVar[int] = 2

    #: The heating setpoint the ``temperature_setpoints`` measure must stay inside, which is the
    #: range the schema enforces on ``building.set_heating_temperature_in_celsius``.
    ROOM_TEMPERATURE_RANGE: ClassVar[Tuple[int, int]] = (12, 28)

    #: The conditioned floor areas HiSim simulates, in m², both ends inclusive and for every
    #: building type (renovisorissues #75, owner decisions of 2026-09-28 and 2026-09-29). The
    #: conditioned floor area scales every TABULA area and so sizes the generator and the hot-water
    #: storage; outside the range those leave what their models hold for -- a 9,999 m² house
    #: overheated its DHW storage to 106 °C -- so a request is refused with the range rather than
    #: crash in a component. The capability document publishes it as the field's bounds. The living
    #: area sizes nothing the simulation runs and is bounded only by the conditioned area
    #: (:meth:`_floor_areas`).
    FLOOR_AREA_RANGE: ClassVar[Tuple[int, int]] = (20, 1000)

    #: The highest seasonal efficiency a boiler house may state, in percent: the Ecodesign ``eta_s``
    #: on the gross calorific value is the active-mode efficiency, at most 100 %, less the 3 %
    #: temperature-control correction F(1) (Commission communication 2014/C 207/02, point 4.4(a);
    #: Regulation (EU) 2015/1189, Annex IV, point 4(a)). ``GenericBoilerConfig`` refuses more.
    BOILER_SEASONAL_EFFICIENCY_MAXIMUM_IN_PERCENT: ClassVar[float] = 97.0

    #: The fuel and the boiler type of the ``GenericBoiler`` each boiler generator runs: the
    #: twin's preset (``BaseFiles.BY_GENERATOR``) with the re-typing of ``BaseFiles.BOILER_TYPE``.
    #: The check runs before anything is translated, so it cannot read the twin;
    #: ``tests/renovisor/test_translate.py`` pins this table to the translated twins.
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

    #: The boiler power, in W, at which a non-condensing boiler's ceiling
    #: (:meth:`BoilerEfficiencySources.highest_seasonal_efficiency`) is checked: 1 kW, below every
    #: household boiler. The twin sizes the boiler only when it runs, so the check cannot know its
    #: power; the ceiling of the IWU rows whose two test points differ rises with the power (IWU
    #: 2002 eq. 2-1), so a figure at or below the 1 kW ceiling stays below it at every larger size.
    #: Product rows do not depend on the size, so for a boiler with no year or one from 2000 on,
    #: for pellets and for wood chips the check refuses exactly what the boiler's build refuses; for
    #: a conventional gas boiler of the 1970s it refuses up to 0.1 points more than a 20 kW boiler
    #: would take.
    BOILER_POWER_OF_THE_CEILING_CHECK_IN_WATT: ClassVar[float] = 1000.0

    #: The ``house.building`` field :attr:`FLOOR_AREA_RANGE` bounds, the heated floor area the
    #: simulation runs.
    FLOOR_AREA_KEY: ClassVar[str] = "absolute_conditioned_floor_area_in_m2"

    #: The ``house.building`` field the cost lines scale with, which may not exceed :attr:`FLOOR_AREA_KEY`.
    LIVING_AREA_KEY: ClassVar[str] = "living_area_in_m2"

    #: The generators a request may name as the house's existing one but HiSim cannot simulate
    #: yet, each with the reason its refusal gives. ``solid_fuel_heating`` (peat, coal) ran on the
    #: pellet twin and was priced as wood chips, so its fuel, cost and CO2 were a wood boiler's
    #: (renovisorissues #76); until a coal/peat carrier exists (bead hisim-renovisor-not-modelled-vsq0.2) it is refused by
    #: name (``heating.type_of_system.unsupported``) instead of answered wrongly.
    UNSUPPORTED_GENERATORS: ClassVar[Dict[HeatGenerator, str]] = {
        HeatGenerator.SOLID_FUEL_HEATING: (
            "HiSim has no coal or peat fuel, so neither the boiler's fuel use nor its cost and CO2 "
            "could be this house's; a heating_system measure replacing the boiler is not supported "
            "either, until a coal/peat carrier exists (bead hisim-renovisor-not-modelled-vsq0.2)"
        ),
    }

    #: The values of the ``heating_system`` measure HiSim has no generator for and no neighbour
    #: that would stand in for it, each with the reason its refusal gives
    #: (``heating.type_of_system.unsupported``). The catalogue added ``micro_chp`` with contract
    #: ``12da9bb``: a gas boiler would stand in for the heat and leave out the electricity, which
    #: is what a micro CHP is bought for, so a plan installing one is refused rather than answered
    #: with a boiler's figures.
    UNSUPPORTED_MEASURE_GENERATORS: ClassVar[Dict[str, str]] = {
        "micro_chp": (
            "HiSim has no micro CHP: a boiler standing in for it would leave out the electricity it "
            "generates, so a plan installing one cannot be calculated yet"
        ),
    }

    #: The measure that installs a heat generator, and its option naming the generator; pinned to
    #: :class:`CatalogueTable` by ``tests/renovisor/test_request.py``.
    HEATING_MEASURE: ClassVar[Tuple[str, str]] = ("heating_system", "type_of_system")

    #: The measure whose option writes the heating setpoint, and the option's name.
    #: ``tests/renovisor/test_request.py`` asserts that :class:`CatalogueTable` declares the pair.
    ROOM_TEMPERATURE_MEASURE: ClassVar[Tuple[str, str]] = (
        "temperature_setpoints",
        "heating_setpoint_in_celsius",
    )

    #: Why an option whose value is a list of records is refused. The vendored request schema
    #: (renovisorissues 15bf576) admits a string, a number, a boolean or a material object as an
    #: option value, so the schema refuses such a list before this check runs; the check exists so
    #: that a schema admitting lists cannot hand the translator records nobody maps
    #: (bead hisim-route-e-request-wrapper-16cb).
    ARRAY_REFUSAL: ClassVar[str] = (
        "'{option}' of '{measure_id}' is a list of records, which this translator does not read yet"
    )

    #: The measure whose option writes the number of vehicles, and the option's name; pinned to
    #: :class:`CatalogueTable` by the same test.
    VEHICLE_MEASURE: ClassVar[Tuple[str, str]] = ("electric_vehicle", "number")

    #: The measure whose option installs new emitters, and the option's name; pinned to
    #: :class:`CatalogueTable` by the same test.
    EMITTER_MEASURE: ClassVar[Tuple[str, str]] = ("heat_distribution_system", "type_of_system")

    #: The request path of the house's room set point, which a ``temperature_setpoints`` measure
    #: (:attr:`ROOM_TEMPERATURE_MEASURE`) replaces.
    SET_POINT_PATH: ClassVar[str] = "house.building.set_heating_temperature_in_celsius"

    #: The generators whose twin has no water circuit: direct electric heating heats the room air, so
    #: the house has no emitters whose design return bounds the room set point
    #: (:meth:`_set_point_below_emitter_return`). The check runs before anything is translated, so it
    #: cannot read the twin; ``tests/renovisor/test_translate.py`` pins this set to the translated
    #: twins' heat distribution controllers.
    GENERATORS_WITHOUT_WATER_CIRCUIT: ClassVar[FrozenSet[HeatGenerator]] = frozenset({HeatGenerator.ELECTRIC_HEATING})

    #: The per-measure price block of E-spec §7 and its two price fields. They are spelled here
    #: as well as on the translator's :class:`~hisim.renovisor.economics.EconomicContextBuilder`
    #: because the check has to run before anything is translated, and
    #: ``tests/renovisor/test_request.py`` pins the two spellings to each other.
    COST_KEY: ClassVar[str] = "cost"
    COST_MINIMUM_KEY: ClassVar[str] = "min_in_euro_per_m2"
    COST_MAXIMUM_KEY: ClassVar[str] = "max_in_euro_per_m2"

    @classmethod
    def of(cls, document: Mapping[str, Any]) -> Tuple[Problem, ...]:
        """Return every semantic problem of one structurally valid document.

        Args:
            document: A request the schema has already accepted.

        Returns:
            One :class:`Problem` per fault, in the order the checks run.
        """
        problems: List[Problem] = []
        house = document["house"]
        problems.extend(cls._country(document["location"]))
        problems.extend(cls._added_insulation(house))
        problems.extend(cls._hot_water_volumes(house))
        problems.extend(cls._heat_pump_scop(house))
        problems.extend(cls._floor_areas(house))
        problems.extend(cls._boiler_seasonal_efficiency(house))
        problems.extend(cls._unsupported_generator(house))
        problems.extend(cls._measures(document["measures"], house))
        problems.extend(cls._unsupported_measure_generator(document["measures"]))
        problems.extend(cls._cost_bands(document["measures"]))
        problems.extend(cls._set_point_below_emitter_return(document["measures"], house))
        problems.extend(cls._tabula(document))
        return tuple(problems)

    @classmethod
    def _set_point_below_emitter_return(cls, measures: Sequence[Any], house: Mapping[str, Any]) -> List[Problem]:
        """Refuse a room set point not below the design return of the emitters that heat the room.

        Emitters give heat only from water warmer than the room, and the emitter law HiSim sizes and runs them by
        (EN 442-2, :meth:`EmitterDesign.log_mean_excess_in_kelvin`) is undefined when the design return is not above
        the room: floor heating returning at 28 °C cannot heat a room at 28 °C. The translation, and the run, would
        stop on it with exit 5 (owner decision of 2026-12-08: refuse it as a request problem instead).

        Two houses are translated, and each is checked: the house as the request states it, which the translation
        runs as the base case of a package and as itself without one, and the house after the package, whose set
        point a ``temperature_setpoints`` measure, whose emitters a ``heat_distribution_system`` measure and whose
        generator a ``heating_system`` measure replaces, as :func:`~hisim.renovisor.apply.apply` writes them. A house
        whose generator has no water circuit (:attr:`GENERATORS_WITHOUT_WATER_CIRCUIT`) has no emitters and is not
        checked. The emitters are the ones the translator writes, after its substitution
        (:class:`~hisim.renovisor.translate.EmitterSubstitution`: a low-temperature radiator runs as floor heating),
        and the design return is that emitter's :meth:`EmitterDesign.for_type`. Only floor heating, returning at
        28 °C, is reachable inside the schema's set points of 12 to 28 °C. For example, surface heating at 28 °C is
        refused on ``house.building.set_heating_temperature_in_celsius``; at 27 °C, or radiators at 28 °C, it passes.

        Args:
            measures: The request's package, as the schema accepted it.
            house: The request's house, as the schema accepted it.

        Returns:
            One problem per refused set point, on the leaf that states it: the inventory field, or the measure's
            option when a measure sets it. A set point both houses refuse on the same leaf is reported once.
        """
        # Function-local: the translator imports this module, and the substitution is the translator's.
        from hisim.renovisor.translate import EmitterSubstitution  # pylint: disable=import-outside-toplevel

        stated_set_point = (cls.SET_POINT_PATH, house["building"]["set_heating_temperature_in_celsius"])
        stated_emitter = house["heat_distribution"]["type_of_system"]
        stated_generator = house["heating"]["type_of_system"]
        houses = [(stated_set_point, stated_emitter, stated_generator)]
        if measures:
            set_point = cls._measure_option(measures, cls.ROOM_TEMPERATURE_MEASURE) or stated_set_point
            emitter = cls._measure_option(measures, cls.EMITTER_MEASURE)
            generator = cls._measure_option(measures, cls.HEATING_MEASURE)
            houses.append(
                (
                    set_point,
                    stated_emitter if emitter is None else emitter[1],
                    stated_generator if generator is None else generator[1],
                )
            )
        problems: Dict[str, Problem] = {}
        for (path, set_point_in_celsius), emitter_value, generator_value in houses:
            # A value outside its vocabulary or range is refused by its own check; this one does not guess.
            if emitter_value not in {member.value for member in HeatDistributionType}:
                continue
            if generator_value not in {member.value for member in HeatGenerator}:
                continue
            if HeatGenerator(generator_value) in cls.GENERATORS_WITHOUT_WATER_CIRCUIT:
                continue
            if not isinstance(set_point_in_celsius, (int, float)) or isinstance(set_point_in_celsius, bool):
                continue
            requested = HeatDistributionType(emitter_value)
            written = EmitterSubstitution.written_as(requested)
            design_return_in_celsius = EmitterDesign.for_type(written.hisim_member).maximal_return_temperature_in_celsius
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

    @staticmethod
    def _measure_option(measures: Sequence[Any], pair: Tuple[str, str]) -> Optional[Tuple[str, Any]]:
        """Return the path and the value of one measure's option in the package, or ``None`` without it.

        For example, ``("temperature_setpoints", "heating_setpoint_in_celsius")`` of a package whose third
        entry sets 24 °C gives ``("measures[2].options.heating_setpoint_in_celsius", 24)``. A duplicated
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
            if str(entry["id"]) == measure_id and option in options:
                return f"measures[{index}].options.{option}", options[option]
        return None

    @classmethod
    def _cost_bands(cls, measures: Sequence[Any]) -> List[Problem]:
        """Refuse a ``measures[i].cost`` block whose price band is not a price band.

        The frontend copies two euro-per-square-metre figures out of the contract's material table
        into the measure (E-spec §7), and the translator multiplies them by the element's area to
        get the subject's investment band. A minimum above the maximum, a negative price or a
        value that is not finite is a request problem and not something to price around: an
        inverted band is refused by :class:`~hisim.economics.uncertainty.UncertainValue` in the
        middle of a build, and a negative one would publish a renovation that pays the owner.

        Every measure is checked, so a request with two bad blocks reports two problems.

        Args:
            measures: The request's ``measures`` array, already known to be well shaped.

        Returns:
            One problem per measure whose block is present and unusable; an absent or incomplete
            block is not a problem, because the measure is then simply unpriced.
        """
        problems: List[Problem] = []
        for index, entry in enumerate(measures):
            block = entry.get(cls.COST_KEY) if isinstance(entry, Mapping) else None
            if not isinstance(block, Mapping):
                continue
            low = block.get(cls.COST_MINIMUM_KEY)
            high = block.get(cls.COST_MAXIMUM_KEY)
            if any(
                not isinstance(value, (int, float)) or isinstance(value, bool) for value in (low, high)
            ):
                continue
            minimum, maximum = float(low), float(high)  # type: ignore[arg-type]
            fault = cls._band_fault(minimum, maximum)
            if fault is None:
                continue
            problems.append(
                Problem(
                    path=f"measures[{index}].{cls.COST_KEY}",
                    code=ProblemCode.MEASURE_COST_BAND_INVALID,
                    message=(
                        f"'{entry.get('id')}' states a price band of {minimum} to {maximum} "
                        f"euro per square metre, and {fault}"
                    ),
                )
            )
        return problems

    @classmethod
    def _band_fault(cls, minimum: float, maximum: float) -> Optional[str]:
        """What is wrong with one price band, or ``None`` when nothing is.

        Args:
            minimum: The cheap end, in euro per square metre.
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
    def _country(cls, location: Mapping[str, Any]) -> List[Problem]:
        """Refuse a country the TABULA table has no ``.N.`` typology for."""
        from hisim.renovisor.tabula import TabulaIndex

        country = str(location["country"])
        if country in TabulaIndex.countries():
            return []
        return [
            Problem(
                path="location.country",
                code=ProblemCode.LOCATION_COUNTRY_UNSUPPORTED,
                message=(
                    f"'{country}' has no TABULA '.N.' building typology in the processed table, "
                    "so no archetype can be chosen for a dwelling there"
                ),
                accepted=tuple(sorted(TabulaIndex.countries() & {member.value for member in Country})),
            )
        ]

    @classmethod
    def _added_insulation(cls, house: Mapping[str, Any]) -> List[Problem]:
        """Refuse an ``added_insulation`` block the frontend sent; only ``apply`` may write one."""
        problems: List[Problem] = []
        building = house.get("building") or {}
        for name in ("roof", "facade", "floor"):
            element = building.get(name)
            if isinstance(element, Mapping) and element.get("added_insulation") is not None:
                problems.append(
                    Problem(
                        path=f"house.building.{name}.added_insulation",
                        code=ProblemCode.ADDED_INSULATION_NOT_ALLOWED,
                        message=(
                            "added_insulation is written by the translator when a measure adds a "
                            "layer; a request states the element's U-value instead"
                        ),
                    )
                )
        return problems

    @classmethod
    def _hot_water_volumes(cls, house: Mapping[str, Any]) -> List[Problem]:
        """Refuse two different volumes for the one hot-water storage the house has."""
        hot_water = house.get("hot_water") or {}
        solar = house.get("solar_thermal_system") or {}
        first = hot_water.get("volume_heating_water_storage_in_liter")
        second = solar.get("storage_volume_in_liter")
        if first is None or second is None or float(first) == float(second):
            return []
        return [
            Problem(
                path="house.solar_thermal_system.storage_volume_in_liter",
                code=ProblemCode.HOT_WATER_CONFLICTING_VOLUMES,
                message=(
                    f"the house has one hot-water storage and the request gives it two volumes: "
                    f"{first} l under house.hot_water and {second} l under "
                    "house.solar_thermal_system"
                ),
            )
        ]

    @classmethod
    def _floor_areas(cls, house: Mapping[str, Any]) -> List[Problem]:
        """Refuse a conditioned floor area outside :attr:`FLOOR_AREA_RANGE` and a living area above it.

        The JSON Schema has run before and types both fields as numbers, and the conditioned floor
        area is required, so a missing value is the only case left to skip. The living area keeps
        the schema's ``> 0`` and nothing else: it scales no simulated area, only the cost lines.
        """
        building = house.get("building") or {}
        area = building.get(cls.FLOOR_AREA_KEY)
        if area is None:
            return []
        low, high = cls.FLOOR_AREA_RANGE
        problems: List[Problem] = []
        if not low <= area <= high:
            problems.append(
                Problem(
                    path=f"house.building.{cls.FLOOR_AREA_KEY}",
                    code=ProblemCode.RANGE_EXCEEDED,
                    message=(
                        f"HiSim simulates a dwelling of {low} to {high} m²; "
                        f"house.building.{cls.FLOOR_AREA_KEY} is {area:g} m²"
                    ),
                )
            )
        living = building.get(cls.LIVING_AREA_KEY)
        if living is not None and living > area:
            problems.append(
                Problem(
                    path=f"house.building.{cls.LIVING_AREA_KEY}",
                    code=ProblemCode.RANGE_EXCEEDED,
                    message=(
                        f"house.building.{cls.LIVING_AREA_KEY} is {living:g} m², more than the "
                        f"{area:g} m² of house.building.{cls.FLOOR_AREA_KEY}; the living area scales "
                        "the cost lines (the modernisation-levy cap, the €/m² figures) and cannot "
                        "exceed the heated floor area the simulation runs"
                    ),
                )
            )
        return problems

    @classmethod
    def _boiler_seasonal_efficiency(cls, house: Mapping[str, Any]) -> List[Problem]:
        """Refuse a boiler's seasonal efficiency the boiler cannot reach on the basis its fuel is booked on.

        The stated figure is the Ecodesign seasonal space heating efficiency ``eta_s`` of the
        boiler's energy label, on the gross calorific value. Two limits apply, and a figure above
        either is refused here with the reason instead of failing inside the simulation (exit 5):

        - every boiler: at most :attr:`BOILER_SEASONAL_EFFICIENCY_MAXIMUM_IN_PERCENT`. A larger one
          is no such figure -- a German datasheet's 104 % for a condensing boiler is on the net
          calorific value -- and ``GenericBoilerConfig`` refuses it.
        - a boiler whose efficiency curve is on the net calorific value (conventional gas, LPG, oil and HVO, pellets,
          logs and wood chips): at most its own ceiling,
          :meth:`BoilerEfficiencySources.highest_seasonal_efficiency` at the stated installation
          year and :attr:`BOILER_POWER_OF_THE_CEILING_CHECK_IN_WATT`. Above it the scaled curve
          exceeds 1 on the net calorific value: the boiler would make more heat than the fuel it
          burns, and its combustion loss would turn negative. For example, a current conventional
          gas boiler takes at most 86.82 %, so the frontend's 90 % default is refused for it (owner
          decision of 2026-10-21). The boiler's build refuses the same, the backstop. A condensing
          gas, oil or hydrogen boiler, whose curve is on the gross value, is checked by its build only
          (owner decision of 2026-10-21).

        The house's boiler is checked as stated, as the 97 % limit is, whether or not a measure
        replaces it. Other generators list the figure and are not checked.

        Example: ``{"type_of_system": "pellet_heating", "seasonal_efficiency_in_percent": 90}`` is
        refused, naming the ceiling 86.78 %; 86 % passes.
        """
        heating = house.get("heating") or {}
        stated = heating.get("seasonal_efficiency_in_percent")
        generator = heating.get("type_of_system")
        boilers = {member.value: member for member in HeatGenerator.boilers()}
        if stated is None or generator not in boilers:
            return []
        path = "house.heating.seasonal_efficiency_in_percent"
        maximum = cls.BOILER_SEASONAL_EFFICIENCY_MAXIMUM_IN_PERCENT
        if stated > maximum:
            return [
                Problem(
                    path=path,
                    code=ProblemCode.RANGE_EXCEEDED,
                    message=(
                        f"a boiler's seasonal efficiency is the Ecodesign eta_s of its energy label on the gross "
                        f"calorific value, at most {maximum:g} %; {path} is {stated:g} %, which is no such figure "
                        "(a value on the net calorific value?)"
                    ),
                )
            ]
        energy_carrier, boiler_type = cls.BOILER_FUEL_AND_TYPE[boilers[generator]]
        if BoilerEfficiencySources.curve_basis(energy_carrier, boiler_type) != lt.CalorificBasis.NET:
            return []
        installation_year = heating.get("installation_year")
        ceiling = BoilerEfficiencySources.highest_seasonal_efficiency(
            energy_carrier=energy_carrier,
            boiler_type=boiler_type,
            installation_year=installation_year,
            maximal_power_in_watt=cls.BOILER_POWER_OF_THE_CEILING_CHECK_IN_WATT,
        )
        # The translator writes stated / PERCENT, the boiler's build compares that with the ceiling.
        if stated / BoilerEfficiency.PERCENT <= ceiling:
            return []
        # Rounded down, so the figure the message names is itself accepted.
        ceiling_in_percent = math.floor(ceiling * BoilerEfficiency.PERCENT * 100.0) / 100.0
        vintage = f"installed in {installation_year}" if installation_year is not None else "with no installation year"
        return [
            Problem(
                path=path,
                code=ProblemCode.RANGE_EXCEEDED,
                message=(
                    f"a {generator} boiler {vintage} does not condense, so its efficiency curve is stated on the net "
                    f"calorific value, on which it cannot exceed 100 %: it takes a seasonal "
                    f"efficiency of at most {ceiling_in_percent:.2f} % (eta_s, gross calorific value); {path} is "
                    f"{stated:g} %"
                ),
            )
        ]

    @classmethod
    def _unsupported_generator(cls, house: Mapping[str, Any]) -> List[Problem]:
        """Refuse an existing generator the request may name but HiSim cannot simulate yet."""
        stated = (house.get("heating") or {}).get("type_of_system")
        if stated is None:
            return []
        # The schema has refused every value outside the vocabulary before this check runs.
        reason = cls.UNSUPPORTED_GENERATORS.get(HeatGenerator(stated))
        if reason is None:
            return []
        return [
            Problem(
                path="house.heating.type_of_system",
                code=ProblemCode.HEATING_TYPE_UNSUPPORTED,
                message=f"'{stated}' cannot be simulated yet: {reason}",
                accepted=tuple(
                    member.value for member in HeatGenerator if member not in cls.UNSUPPORTED_GENERATORS
                ),
            )
        ]

    @classmethod
    def _unsupported_measure_generator(cls, measures: Sequence[Any]) -> List[Problem]:
        """Refuse a ``heating_system`` measure installing a generator HiSim cannot simulate.

        Example: ``{"id": "heating_system", "options": {"type_of_system": "micro_chp"}}`` at
        ``measures[0]`` is refused at ``measures[0].options.type_of_system`` with
        ``heating.type_of_system.unsupported`` and every value the option accepts.

        Args:
            measures: The request's package, structurally valid.

        Returns:
            One problem per such measure, carrying :attr:`UNSUPPORTED_MEASURE_GENERATORS`' reason.
        """
        measure_id, option = cls.HEATING_MEASURE
        spec = CatalogueTable.option(measure_id, option)
        accepted = tuple(
            value for value in (spec.values if spec is not None and spec.values else ())
            if value not in cls.UNSUPPORTED_MEASURE_GENERATORS
        )
        problems: List[Problem] = []
        for index, entry in enumerate(measures):
            value = (entry.get("options") or {}).get(option)
            if str(entry["id"]) != measure_id or value not in cls.UNSUPPORTED_MEASURE_GENERATORS:
                continue
            problems.append(
                Problem(
                    path=f"measures[{index}].options.{option}",
                    code=ProblemCode.HEATING_TYPE_UNSUPPORTED,
                    message=f"{value}: {cls.UNSUPPORTED_MEASURE_GENERATORS[value]}",
                    accepted=accepted,
                )
            )
        return problems

    @classmethod
    def missing_row_message(cls, generator: HeatGenerator, lacking: str) -> str:
        """Return the translator's reason for a generator a per-generator table has no row for.

        Args:
            generator: The generator the table was asked for.
            lacking: What the table does not have for it, e.g. ``"no base twin"``.

        Returns:
            One sentence naming the generator, which tells a generator the request validation
            refuses (:attr:`UNSUPPORTED_GENERATORS`) -- so the request reached the translator without
            :meth:`Request.parse` -- from one the table simply lacks.
        """
        if generator in cls.UNSUPPORTED_GENERATORS:
            return (
                f"the heat generator '{generator.value}' has {lacking}: the request validation refuses it, "
                "so the request reached the translator without Request.parse"
            )
        return f"the heat generator '{generator.value}' has {lacking}: the table lacks a row for it"

    #: The two rated-SCOP fields of ``house.heating``, low- then medium-temperature application.
    SCOP_KEYS: ClassVar[Tuple[str, str]] = ("heatpump_scop_en14825_w35", "heatpump_scop_en14825_w55")

    @classmethod
    def _heat_pump_scop(cls, house: Mapping[str, Any]) -> List[Problem]:
        """Refuse a SCOP that is not a finite number, one on a heating that is not a heat pump, and a W55 above W35.

        The first is a hole in the schema: its bounds cannot refuse ``NaN``, because every
        comparison with ``NaN`` is false, so it passes ``exclusiveMinimum`` and ``maximum`` alike.
        ``Infinity`` is above the ``maximum`` today and is refused here as well, so the check does
        not lean on that bound. The other two are contradictions inside the request
        (renovisorissues #8): a SCOP rates a heat pump, and a unit rated for 55 °C water cannot
        outperform its own 35 °C rating. A value that is not finite takes no part in that
        comparison.
        """
        heating = house.get("heating") or {}
        w35_key, w55_key = cls.SCOP_KEYS
        stated = [key for key in cls.SCOP_KEYS if heating.get(key) is not None]
        if not stated:
            return []
        problems = [
            Problem(
                path=f"house.heating.{key}",
                code=ProblemCode.HEATING_SCOP_NOT_FINITE,
                message=f"a rated SCOP is a finite number, and house.heating.{key} is {heating[key]!r}",
            )
            for key in stated
            if not math.isfinite(float(heating[key]))
        ]
        generator = heating.get("type_of_system")
        if generator not in {member.value for member in HeatGenerator.heat_pumps()}:
            return problems + [
                Problem(
                    path=f"house.heating.{key}",
                    code=ProblemCode.HEATING_SCOP_NOT_A_HEAT_PUMP,
                    message=(
                        f"a rated SCOP describes a heat pump, and house.heating.type_of_system is "
                        f"{generator!r}; leave it out, or state the heat pump the house has"
                    ),
                )
                for key in stated
            ]
        w35, w55 = heating.get(w35_key), heating.get(w55_key)
        if problems or w35 is None or w55 is None:
            return problems
        if float(w55) > float(w35):
            return [
                Problem(
                    path=f"house.heating.{w55_key}",
                    code=ProblemCode.HEATING_SCOP_W55_ABOVE_W35,
                    message=(
                        f"the W55 rating {w55} is above the W35 rating {w35}; a unit rated for 55 °C "
                        "water cannot outperform its 35 °C rating, so the two are likely swapped"
                    ),
                )
            ]
        return []

    @classmethod
    def _measures(cls, measures: Sequence[Any], house: Mapping[str, Any]) -> List[Problem]:
        """Check every measure against the frozen catalogue table, and the two ranges a measure moves."""
        problems: List[Problem] = []
        seen: Dict[str, int] = {}
        for index, entry in enumerate(measures):
            measure_id = str(entry["id"])
            path = f"measures[{index}]"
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
                            f"'{measure_id}' appears twice, at measures[{seen[measure_id]}] and "
                            f"at {path}; one package applies each measure at most once"
                        ),
                    )
                )
                continue
            seen[measure_id] = index
            problems.extend(cls._options(measure_id, entry.get("options") or {}, path))
        problems.extend(cls._ranges(measures, house))
        return problems

    @classmethod
    def _options(cls, measure_id: str, options: Mapping[str, Any], path: str) -> List[Problem]:
        """Check one measure's options: unknown names, missing required options, bad values.

        An option is required when :meth:`CatalogueTable.required` names it: the catalogue marks it
        ``required_when_stated``, or the translator reads it to act.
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
            if name not in options:
                problems.append(
                    Problem(
                        path=f"{path}.options.{name}",
                        code=ProblemCode.MEASURE_OPTION_MISSING,
                        message=(
                            f"'{name}' is an option of '{measure_id}' the translator needs, and every "
                            "request that carries the measure has to state it"
                        ),
                    )
                )
        return problems

    #: The Python types that satisfy each plain value type, with the words the message uses.
    PYTHON_TYPES: ClassVar[Dict[ValueType, Tuple[Union[type, Tuple[type, ...]], str]]] = {
        ValueType.BOOLEAN: (bool, "a boolean"),
        ValueType.INTEGER: (int, "an integer"),
        ValueType.NUMBER: ((int, float), "a number"),
    }

    @classmethod
    def _value(cls, measure_id: str, spec: OptionSpec, value: Any, path: str) -> List[Problem]:
        """Check one option value against its declared type and, where it has one, its value list.

        A material is checked as an object (:meth:`_material`), a list of records is refused
        (:attr:`ARRAY_REFUSAL`), a value outside the option's list is unknown, and any other value
        must be of the Python type :attr:`PYTHON_TYPES` names for its value type. The values an unknown
        value's problem offers leave out the ones a later check refuses (:attr:`UNSUPPORTED_MEASURE_GENERATORS`).
        """
        if spec.value_type is ValueType.MATERIAL:
            return cls._material(value, path)
        if spec.value_type is ValueType.ARRAY:
            return [
                Problem(
                    path=path,
                    code=ProblemCode.TYPE_INVALID,
                    message=cls.ARRAY_REFUSAL.format(option=spec.name, measure_id=measure_id),
                )
            ]
        if spec.values is not None and value not in spec.values:
            refused = cls.UNSUPPORTED_MEASURE_GENERATORS if (measure_id, spec.name) == cls.HEATING_MEASURE else {}
            return [
                Problem(
                    path=path,
                    code=ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN,
                    message=f"'{value}' is not a value of '{spec.name}' of '{measure_id}'",
                    accepted=tuple(accepted for accepted in spec.values if accepted not in refused),
                )
            ]
        accepted, description = cls.PYTHON_TYPES.get(spec.value_type, (object, "any value"))
        return cls._of_type(measure_id, spec, value, path, accepted, description)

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
            An empty list when the value is of the accepted type, otherwise the one problem.
        """
        if isinstance(value, accepted):
            return []
        return [
            Problem(
                path=path,
                code=ProblemCode.TYPE_INVALID,
                message=f"'{spec.name}' of '{measure_id}' is {description} and the request sends {value!r}",
            )
        ]

    @classmethod
    def _material(cls, value: Any, path: str) -> List[Problem]:
        """Check the one property of a material the physics needs: a positive conductivity.

        The ``asp_id`` is provenance and is not looked up anywhere (rule 5 of the contract), so
        a material the database has never heard of is accepted with its numbers.
        """
        if not isinstance(value, Mapping):
            return [
                Problem(
                    path=path,
                    code=ProblemCode.TYPE_INVALID,
                    message="a material option carries the material's properties as an object",
                )
            ]
        conductivity = value.get("thermal_conductivity_w_mk")
        if isinstance(conductivity, (int, float)) and not isinstance(conductivity, bool) and conductivity > 0:
            return []
        return [
            Problem(
                path=f"{path}.thermal_conductivity_w_mk",
                code=ProblemCode.TYPE_INVALID,
                message=(
                    "the material's thermal conductivity has to be a positive number of W/(m·K); "
                    f"the request sends {conductivity!r}"
                ),
            )
        ]

    @classmethod
    def _ranges(cls, measures: Sequence[Any], house: Mapping[str, Any]) -> List[Problem]:
        """Refuse the two values a measure can push outside the range the request schema enforces."""
        problems: List[Problem] = []
        vehicle_id, vehicle_option = cls.VEHICLE_MEASURE
        room_id, room_option = cls.ROOM_TEMPERATURE_MEASURE
        low, high = cls.ROOM_TEMPERATURE_RANGE
        for index, entry in enumerate(measures):
            options = entry.get("options") or {}
            path = f"measures[{index}].options"
            if str(entry["id"]) == vehicle_id:
                number = options.get(vehicle_option)
                if isinstance(number, int) and not isinstance(number, bool) and number > cls.MAXIMUM_VEHICLES:
                    problems.append(
                        Problem(
                            path=f"{path}.{vehicle_option}",
                            code=ProblemCode.RANGE_EXCEEDED,
                            message=(
                                f"a dwelling charges at most {cls.MAXIMUM_VEHICLES} electric cars; "
                                f"the measure asks for {number}"
                            ),
                        )
                    )
            if str(entry["id"]) == room_id:
                temperature = options.get(room_option)
                if isinstance(temperature, (int, float)) and not low <= temperature <= high:
                    problems.append(
                        Problem(
                            path=f"{path}.{room_option}",
                            code=ProblemCode.RANGE_EXCEEDED,
                            message=(
                                f"the heating setpoint has to be between {low} and {high} degrees "
                                f"Celsius; the measure asks for {temperature}"
                            ),
                        )
                    )
        del house
        return problems

    @classmethod
    def _tabula(cls, document: Mapping[str, Any]) -> List[Problem]:
        """Refuse a dwelling the TABULA index cannot place, and a code that contradicts the retrofit status.

        Both are faults no later step could recover from. A ``tabula_building_code`` whose variant
        (its last three digits) is not the one a stated ``retrofit_status`` selects is refused on
        ``house.building.retrofit_status`` with both named (§5.3); with the status absent the
        code's variant stands.
        """
        from hisim.renovisor.tabula import (  # pylint: disable=import-outside-toplevel
            BuildingCodeSelector,
            TabulaIndex,
            TabulaUnresolvable,
            TabulaVariantConflict,
        )

        building = document["house"]["building"]
        country = str(document["location"]["country"])
        if country not in TabulaIndex.countries():
            return []
        status = building.get("retrofit_status")
        try:
            BuildingCodeSelector.select(
                country=country,
                building_type=BuildingType(building["building_type"]),
                construction_year=int(building["construction_year"]),
                requested_code=building.get("tabula_building_code"),
                retrofit_status=None if status is None else RetrofitStatus(status),
            )
        except TabulaUnresolvable as error:
            return [
                Problem(
                    path="house.building.tabula_building_code"
                    if building.get("tabula_building_code") is not None
                    else "house.building.construction_year",
                    code=ProblemCode.TABULA_UNRESOLVABLE,
                    message=str(error),
                )
            ]
        except TabulaVariantConflict as error:
            return [
                Problem(
                    path="house.building.retrofit_status",
                    code=ProblemCode.TABULA_VARIANT_CONFLICT,
                    message=str(error),
                )
            ]
        return []

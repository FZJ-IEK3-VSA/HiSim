"""T-SCHEMA, T-VAL and T-CAT: what a valid calculation request of schema version 2 is, and how it is refused.

A request is a thin wrapper around the RenoVisor contract: ``schema_version``, the ``contract`` triple
it is written against, the contract's ``home_inventory``, the plan's ``package`` and the ``applicant``.
It is validated in four steps, each running only when the ones before it found nothing: the wrapper
schema (and the schema version alone, for a body of another version), the contract triple, the
inventory against the resolved inventory document, then the contract's cross-statement rules and
HiSim's own checks together.

Three things are proved here. **T-SCHEMA**: the vendored mockup validates, and one-key mutations of
it are refused with the expected code at the expected path. **T-VAL**: every problem code has a
request producing it, all problems of a step are reported at once, and every cross-statement rule
has one refused and one accepted request. **T-CAT**: the frozen catalogue table in
:mod:`hisim.renovisor.request` equals the vendored ``measures.yaml``.
"""

import copy
import json
import math
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Tuple

import pytest

from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.capabilities import _declared_value_type, assert_catalogue_matches
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import EconomicContextBuilder
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import (
    AccessLevel,
    Bound,
    Bounds,
    CatalogueTable,
    ContractVersion,
    FaceRecords,
    InventoryRules,
    InventorySchema,
    Material,
    MaterialTable,
    Measure,
    OptionSpec,
    ProblemCode,
    Request,
    RequestError,
    SchemaProblems,
    SemanticChecks,
    ValueType,
    _as_float,
)
from hisim.renovisor.vocabulary import HeatGenerator, TabulaBuildingType


def mockup() -> Dict[str, Any]:
    """Return a fresh copy of the vendored v2 mockup."""
    return copy.deepcopy(ContractFiles.request_mockup())


def stage_zero(document: Dict[str, Any]) -> Dict[str, Any]:
    """Return the ``already_performed_measures`` block of a request, for patching one occurrence."""
    block: Dict[str, Any] = document["home_inventory"]["already_performed_measures"]
    return block


def codes_of(document: Any) -> List[Tuple[str, str]]:
    """Return ``(path, code)`` for every problem of one document, or an empty list when valid."""
    try:
        Request.parse(document)
    except RequestError as error:
        return [(problem.path, problem.code.value) for problem in error.problems]
    return []


def refusal_of(document: Any) -> RequestError:
    """Return the refusal of one document that must be refused."""
    with pytest.raises(RequestError) as caught:
        Request.parse(document)
    return caught.value


def set_at(document: Dict[str, Any], path: str, value: Any) -> Dict[str, Any]:
    """Set one dotted path of a request (object keys only) and return the request.

    Example: ``set_at(mockup(), "home_inventory.location.country_code", "ES")``. A missing object on
    the way is created, so a test can state a block the mockup leaves out.
    """
    node: Any = document
    parts = path.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    return document


def patched(changes: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """Return the mockup with each ``(path below home_inventory, value)`` written into its inventory."""
    document = mockup()
    for path, value in changes:
        set_at(document, f"home_inventory.{path}", value)
    return document


#: The package entries the set-point checks combine.
HEAT_PUMP: Dict[str, Any] = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}
FLOOR_HEATING: Dict[str, Any] = {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}}
RADIATORS: Dict[str, Any] = {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator"}}
WARM_AIR: Dict[str, Any] = {"id": "heat_distribution_system", "options": {"type_of_system": "warm_air_heating"}}

#: Where the building states its room set point: its ``temperature_setpoints`` occurrence.
SET_POINT_PATH: str = InventoryPaths.occurrence_option(*SemanticChecks.ROOM_TEMPERATURE_MEASURE)


def room_temperature(set_point: float) -> Dict[str, Any]:
    """Return a ``temperature_setpoints`` entry to *set_point*, in °C."""
    return {"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": set_point}}


def house_heated_to(set_point: float, emitters: str, generator: str, measures: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the mockup whose building states the given set point, emitters and generator, with the given package."""
    document = mockup()
    set_at(document, SET_POINT_PATH, set_point)
    set_at(document, InventoryPaths.occurrence_option(*SemanticChecks.EMITTER_MEASURE), emitters)
    set_at(document, InventoryPaths.occurrence_option(*SemanticChecks.HEATING_MEASURE), generator)
    document["package"]["measures"] = copy.deepcopy(measures)
    return document


def refused_message(document: Any) -> str:
    """Return the message of the one problem of a refused document."""
    (problem,) = refusal_of(document).problems
    return problem.message


@pytest.mark.base
class TestTheWrapper:
    """T-SCHEMA: the mockup validates, and the wrapper schema refuses a malformed body by name."""

    def test_the_vendored_mockup_is_a_valid_request(self) -> None:
        """The one example both sides of the contract point at has to be one, and its house is built from the inventory."""
        request = Request.parse(mockup())

        assert request.schema_version == 2
        assert request.country.value == "IE"
        assert request.postcode is None
        assert len(request.measures) == 5
        assert request.house.heating.type_of_system is HeatGenerator.CONVENTIONAL_GAS_HEATING
        assert request.document == mockup()

    @pytest.mark.parametrize("key", ["schema_version", "contract", "home_inventory", "package", "applicant"])
    def test_deleting_a_top_level_key_is_refused_by_name(self, key: str) -> None:
        """Every key of the wrapper is required; a body without one is ``required.missing`` at that key alone."""
        document = mockup()
        del document[key]

        assert codes_of(document) == [(key, ProblemCode.REQUIRED_MISSING.value)]

    @pytest.mark.parametrize(
        "parent",
        ["", "contract", "package", "package.measures[0]", "package.measures[2].cost", "applicant"],
    )
    def test_an_unknown_key_at_a_wrapper_object_is_refused_at_that_object(self, parent: str) -> None:
        """``additionalProperties: false`` throughout the wrapper; the path names the key, not its parent."""
        document = mockup()
        node: Any = document
        for part in [item for item in parent.replace("[", ".").replace("]", "").split(".") if item]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        node["nonsense_key"] = 1

        expected = f"{parent}.nonsense_key" if parent else "nonsense_key"
        assert (expected, ProblemCode.KEY_UNKNOWN.value) in codes_of(document)

    @pytest.mark.parametrize("version", [1, 3, "2", True])
    def test_a_body_of_another_schema_version_is_refused_by_its_version_alone(self, version: Any) -> None:
        """A v1 body is told to be rebuilt, not handed a dozen unknown and missing keys that restate its version."""
        document = mockup()
        document["schema_version"] = version
        document["house"] = {"building": {}}

        refusal = refusal_of(document)

        assert refusal.structural
        assert [(problem.path, problem.code, problem.accepted) for problem in refusal.problems] == [
            ("schema_version", ProblemCode.SCHEMA_VERSION_UNSUPPORTED, (2,))
        ]

    def test_the_first_version_problem_is_none_for_version_two_and_for_no_version(self) -> None:
        """A version-2 body, a body without a version and no object at all are left to the wrapper schema."""
        assert SchemaProblems.first_version_problem(mockup()) is None
        assert SchemaProblems.first_version_problem({"home_inventory": {}}) is None
        assert SchemaProblems.first_version_problem([1, 2]) is None
        problem = SchemaProblems.first_version_problem({"schema_version": 1})
        assert problem is not None and problem.code is ProblemCode.SCHEMA_VERSION_UNSUPPORTED

    def test_a_contract_field_that_is_no_file_hash_is_a_type_fault(self) -> None:
        """A contract field is ``sha256:`` and 64 hex digits; anything else is refused before the triple is compared."""
        document = mockup()
        document["contract"]["measures_version"] = "sha256:xyz"

        refusal = refusal_of(document)

        assert refusal.structural
        assert [(problem.path, problem.code) for problem in refusal.problems] == [
            ("contract.measures_version", ProblemCode.TYPE_INVALID)
        ]

    def test_an_any_of_over_types_stays_a_type_fault(self) -> None:
        """Only a choice between required keys is ``oneof.violated``; an option value of no admitted type is not."""
        document = mockup()
        document["package"]["measures"] = [{"id": "window_shading", "options": {"colour": None}}]

        assert ("package.measures[0].options.colour", ProblemCode.TYPE_INVALID.value) in codes_of(document)

    def test_a_cost_block_mixing_the_two_price_pairs_violates_its_choice(self) -> None:
        """A price band is per square metre or per kWp, never one end of each (``oneof.violated``)."""
        document = mockup()
        document["package"]["measures"][2]["cost"] = {
            "min_in_euro_per_m2": 50, "max_in_euro_per_kwp": 70, "source": "materials.yaml measure_costs IE, EWI / EPS",
        }

        assert ("package.measures[2].cost", ProblemCode.ONEOF_VIOLATED.value) in codes_of(document)

    def test_a_material_stated_as_an_object_is_a_type_fault(self) -> None:
        """Since schema version 2 a material is its ``asp_id``; v1's resolved row object is refused by the wrapper."""
        document = mockup()
        document["package"]["measures"][2]["options"]["material"] = {"asp_id": "eps_rigid_board", "thermal_conductivity_w_mk": 0.0355}

        assert codes_of(document) == [("package.measures[2].options.material", ProblemCode.TYPE_INVALID.value)]

    def test_the_path_of_a_validator_error_spells_keys_and_indices(self) -> None:
        """``path_of`` dots object keys and brackets list indices; the document itself is the empty path."""
        assert SchemaProblems.path_of(["package", "measures", 2, "id"]) == "package.measures[2].id"
        assert SchemaProblems.path_of([]) == ""
        assert SchemaProblems.join("", "applicant") == "applicant"
        assert SchemaProblems.join("home_inventory", "location") == "home_inventory.location"


@pytest.mark.base
class TestTheContractVersion:
    """A body written against another revision of the three contract files is refused, field by field."""

    #: A well-formed hash no contract file has.
    FOREIGN: ClassVar[str] = "sha256:" + "0" * 64

    def test_the_implemented_triple_has_no_problem(self) -> None:
        """The mockup states the triple PINNED.yaml records, which is the one this release reads."""
        assert not ContractVersion.problems(mockup()["contract"])
        assert mockup()["contract"] == ContractFiles.contract_versions()

    def test_one_differing_field_is_one_problem_accepting_the_implemented_hash(self) -> None:
        """The problem names the field, the stated hash and the implemented triple, and accepts the one hash."""
        document = mockup()
        document["contract"]["materials_version"] = self.FOREIGN

        refusal = refusal_of(document)

        [problem] = refusal.problems
        assert (problem.path, problem.code) == ("contract.materials_version", ProblemCode.CONTRACT_VERSION_UNSUPPORTED)
        assert problem.accepted == (ContractFiles.contract_versions()["materials_version"],)
        assert self.FOREIGN in problem.message
        assert all(value in problem.message for value in ContractFiles.contract_versions().values())

    def test_every_differing_field_is_named_and_nothing_else_is_reported(self) -> None:
        """Only the contract's problems: an inventory read against another revision would report faults of the wrong revision."""
        document = mockup()
        document["contract"]["home_inventory_version"] = self.FOREIGN
        document["contract"]["measures_version"] = self.FOREIGN
        document["home_inventory"]["building_config"]["general"]["tabula_building_type"] = "castle"
        document["package"]["measures"] = [{"id": "install_a_wind_turbine"}]

        assert codes_of(document) == [
            ("contract.home_inventory_version", ProblemCode.CONTRACT_VERSION_UNSUPPORTED.value),
            ("contract.measures_version", ProblemCode.CONTRACT_VERSION_UNSUPPORTED.value),
        ]


@pytest.mark.base
class TestTheInventorySchema:
    """The home inventory against the resolved inventory document, reported under the wrapper's codes."""

    def test_a_misspelled_option_inside_an_occurrence_is_an_unknown_key_at_its_own_path(self) -> None:
        """An occurrence is held to its measure's options, not refused as a whole with "no branch matched"."""
        document = mockup()
        stage_zero(document)["heating_system"]["typ_of_system"] = "air_source_heat_pump"

        assert codes_of(document) == [
            ("home_inventory.already_performed_measures.heating_system.typ_of_system", ProblemCode.KEY_UNKNOWN.value)
        ]

    def test_a_bad_value_inside_an_occurrence_is_an_unknown_enum_value_with_the_accepted_list(self) -> None:
        """A frontend that sends a stale vocabulary is told which words this build knows."""
        document = mockup()
        stage_zero(document)["heating_system"]["type_of_system"] = "coal_fired_dragon"

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == (
            "home_inventory.already_performed_measures.heating_system.type_of_system", ProblemCode.ENUM_UNKNOWN
        )
        # Since contract 7df3b02 no option is required, so the resolved document's enum admits null (not stated) too.
        assert problem.accepted == (*CatalogueTable.option("heating_system", "type_of_system").values, None)  # type: ignore[union-attr, misc]

    def test_a_word_other_than_none_is_an_unknown_enum_value_accepting_none(self) -> None:
        """An occurrence key takes an object, ``none`` or null; another string names the one word it takes."""
        document = mockup()
        stage_zero(document)["heating_system"] = "nothing"

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code, problem.accepted) == (
            "home_inventory.already_performed_measures.heating_system", ProblemCode.ENUM_UNKNOWN, ("none",)
        )

    def test_a_number_for_an_occurrence_is_a_type_fault(self) -> None:
        """A value that is neither an object nor a string is a type fault at the key."""
        document = mockup()
        stage_zero(document)["heating_system"] = 5

        assert codes_of(document) == [("home_inventory.already_performed_measures.heating_system", ProblemCode.TYPE_INVALID.value)]

    @pytest.mark.parametrize(
        "path, value",
        [
            ("home_inventory.building_config.general.tabula_building_type", "castle"),
            ("home_inventory.building_config.envelope_details.roof.shape", "domed"),
            ("home_inventory.building_config.general.retrofit_status", "half_done"),
        ],
    )
    def test_an_unknown_enum_value_of_the_inventory_is_refused_with_the_accepted_list(self, path: str, value: str) -> None:
        """The inventory's own enums are the resolved document's, and the refusal lists them."""
        [problem] = refusal_of(set_at(mockup(), path, value)).problems

        assert (problem.path, problem.code) == (path, ProblemCode.ENUM_UNKNOWN)
        assert problem.accepted

    def test_a_wrong_type_is_refused_as_a_type(self) -> None:
        """A string where a number belongs is a type fault, not an out-of-range number."""
        document = set_at(mockup(), "home_inventory.building_config.general.construction_year", "nineteen seventy five")

        assert codes_of(document) == [("home_inventory.building_config.general.construction_year", ProblemCode.TYPE_INVALID.value)]

    def test_an_unknown_key_at_the_top_of_the_inventory_is_refused_at_its_path(self) -> None:
        """The backend stores the inventory with an ``id`` the request must not carry: ``key.unknown`` at ``home_inventory.id``."""
        document = mockup()
        document["home_inventory"]["id"] = "inventory-1"

        assert codes_of(document) == [("home_inventory.id", ProblemCode.KEY_UNKNOWN.value)]

    def test_an_unknown_key_inside_an_inventory_block_is_refused_at_that_block(self) -> None:
        """A v1 leaf put where v2 has no place for it is named, not ignored."""
        document = mockup()
        document["home_inventory"]["building_config"]["general"]["heatpump_scop_en14825_w35"] = 3.4
        document["home_inventory"]["occupancy_config"]["installation_year"] = 2003

        assert codes_of(document) == [
            ("home_inventory.building_config.general.heatpump_scop_en14825_w35", ProblemCode.KEY_UNKNOWN.value),
            ("home_inventory.occupancy_config.installation_year", ProblemCode.KEY_UNKNOWN.value),
        ]

    def test_an_occurrence_key_the_contract_requires_may_not_be_absent(self) -> None:
        """The eleven keys of ``already_performed_measures`` are present even when null; leaving one out is refused."""
        document = mockup()
        del stage_zero(document)["windows"]

        assert codes_of(document) == [("home_inventory.already_performed_measures.windows", ProblemCode.REQUIRED_MISSING.value)]

    def test_every_problem_of_the_inventory_is_reported_at_once(self) -> None:
        """Three faults in three blocks are three problems, so a frontend fixes the form in one round trip."""
        document = mockup()
        document["home_inventory"]["building_config"]["general"]["tabula_building_type"] = "castle"
        stage_zero(document)["heating_system"]["typ_of_system"] = "x"
        stage_zero(document)["battery_system"] = 5

        assert {path for path, _code in codes_of(document)} == {
            "home_inventory.building_config.general.tabula_building_type",
            "home_inventory.already_performed_measures.heating_system.typ_of_system",
            "home_inventory.already_performed_measures.battery_system",
        }

    def test_an_occurrence_choice_is_told_by_the_resolvers_mark(self) -> None:
        """Only an ``already_performed_measures`` key's ``oneOf`` is held to its occurrence branch; a cost block's is not."""
        inventory = mockup()["home_inventory"]
        inventory["already_performed_measures"]["heating_system"] = 5
        [occurrence] = [error for error in InventorySchema.validator().iter_errors(inventory) if error.validator == "oneOf"]
        document = mockup()
        document["package"]["measures"][2]["cost"] = {"source": "materials.yaml measure_costs IE, EWI / EPS"}
        costs = [error for error in SchemaProblems.validator().iter_errors(document) if error.validator == "oneOf"]

        assert InventorySchema.is_occurrence_choice(occurrence)
        assert costs and not any(InventorySchema.is_occurrence_choice(error) for error in costs)


@pytest.mark.base
class TestTheInventoryRules:
    """T-VAL: each cross-statement rule of the contract refuses what breaks it and accepts what keeps to it."""

    #: One cross-statement rule of the contract per entry: a patch that breaks it, a patch that keeps to it and the
    #: path the refusal names, with the rule as the test id. A patch is a list of (path below ``home_inventory``, value).
    CONTRADICTIONS: ClassVar[List[Any]] = [
        pytest.param(
            [("building_config.envelope_details.roof.shape", "flat"), ("already_performed_measures.rafter_insulation", {"thickness_in_mm": 100})],
            [("already_performed_measures.rafter_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.rafter_insulation",
            id="rafter insulation needs a roof that is not flat",
        ),
        pytest.param(
            [("building_config.general.attic", "none"), ("already_performed_measures.rolled_out_attic_insulation", {"thickness_in_mm": 100})],
            [("building_config.general.attic", "unconditioned"), ("already_performed_measures.rolled_out_attic_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.rolled_out_attic_insulation",
            id="rolled-out attic insulation needs an unconditioned attic",
        ),
        pytest.param(
            [("building_config.general.attic", "conditioned"), ("already_performed_measures.top_floor_ceiling_insulation", {"thickness_in_mm": 100})],
            [("building_config.general.attic", "none"), ("already_performed_measures.top_floor_ceiling_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.top_floor_ceiling_insulation",
            id="top-floor ceiling insulation needs an attic that is not conditioned",
        ),
        pytest.param(
            [("building_config.general.basement", "none"), ("already_performed_measures.basement_ceiling_insulation", {"thickness_in_mm": 100})],
            [("building_config.general.basement", "unconditioned"), ("already_performed_measures.basement_ceiling_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.basement_ceiling_insulation",
            id="basement ceiling insulation needs an unconditioned basement",
        ),
        pytest.param(
            [("building_config.general.basement", "unconditioned"), ("already_performed_measures.basement_internal_insulation", {"thickness_in_mm": 100})],
            [("building_config.general.basement", "conditioned"), ("already_performed_measures.basement_internal_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.basement_internal_insulation",
            id="basement internal insulation needs a conditioned basement",
        ),
        pytest.param(
            [("building_config.general.basement", "none"), ("already_performed_measures.basement_external_insulation", {"thickness_in_mm": 100})],
            [("building_config.general.basement", "conditioned"), ("already_performed_measures.basement_external_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.basement_external_insulation",
            id="basement external insulation needs a conditioned basement",
        ),
        pytest.param(
            [("building_config.general.basement", "conditioned"), ("already_performed_measures.external_foundation_insulation", {"thickness_in_mm": 100})],
            [("building_config.general.basement", "none"), ("already_performed_measures.external_foundation_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.external_foundation_insulation",
            id="external foundation insulation needs no basement",
        ),
        pytest.param(
            [("building_config.envelope_details.floor.suspended", False), ("already_performed_measures.suspended_ground_floor_insulation", {"thickness_in_mm": 100})],
            [("building_config.envelope_details.floor.suspended", True), ("already_performed_measures.suspended_ground_floor_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.suspended_ground_floor_insulation",
            id="suspended floor insulation needs a floor not stated as solid",
        ),
        pytest.param(
            [("building_config.envelope_details.floor.suspended", True), ("already_performed_measures.solid_ground_floor_insulation", {"thickness_in_mm": 100})],
            [("building_config.envelope_details.floor.suspended", False), ("already_performed_measures.solid_ground_floor_insulation", {"thickness_in_mm": 100})],
            "already_performed_measures.solid_ground_floor_insulation",
            id="solid floor insulation needs a floor not stated as suspended",
        ),
        pytest.param(
            [("building_config.envelope_details.facade.wall_type", "cavity_wall"), ("building_config.envelope_details.facade.cavity_wall_exists", False)],
            [("building_config.envelope_details.facade.wall_type", "cavity_wall"), ("building_config.envelope_details.facade.cavity_wall_exists", True)],
            "building_config.envelope_details.facade.cavity_wall_exists",
            id="a cavity wall cannot be stated not to exist",
        ),
        pytest.param(
            [("already_performed_measures.cavity_wall_insulation", {"fill_extent_in_percent": 100})],
            [
                ("building_config.envelope_details.facade.wall_type", "cavity_wall"),
                ("already_performed_measures.cavity_wall_insulation", {"fill_extent_in_percent": 100}),
            ],
            "already_performed_measures.cavity_wall_insulation",
            id="a cavity fill needs a cavity wall stated",
        ),
        pytest.param(
            [
                ("building_config.envelope_details.facade.cavity_wall_exists", True),
                ("building_config.envelope_details.facade.cavity_width_in_mm", 0),
                ("already_performed_measures.cavity_wall_insulation", {"fill_extent_in_percent": 100}),
            ],
            [
                ("building_config.envelope_details.facade.cavity_wall_exists", True),
                ("building_config.envelope_details.facade.cavity_width_in_mm", 50),
                ("already_performed_measures.cavity_wall_insulation", {"fill_extent_in_percent": 100}),
            ],
            "already_performed_measures.cavity_wall_insulation",
            id="a filled cavity has a width",
        ),
        pytest.param(
            [("already_performed_measures.external_insulation", {"thickness_in_mm": 50, "installation_year": 1960})],
            [("already_performed_measures.external_insulation", {"thickness_in_mm": 50, "installation_year": 1990})],
            "already_performed_measures.external_insulation.installation_year",
            id="an insulation year cannot precede the construction year",
        ),
        pytest.param(
            [("already_performed_measures.heating_system", None)],
            [],
            "already_performed_measures.hot_water_system.type_of_system",
            id="a cylinder heated by the generator needs a generator stated",
        ),
        pytest.param(
            [("already_performed_measures.heating_system", {"type_of_system": "electric_storage_heater"})],
            [
                ("already_performed_measures.heating_system", {"type_of_system": "electric_storage_heater"}),
                ("already_performed_measures.hot_water_system", {"type_of_system": "electric_storage_water_heater"}),
            ],
            "already_performed_measures.hot_water_system.type_of_system",
            id="hot water from the space heating needs a water circuit",
        ),
        pytest.param(
            [("already_performed_measures.hot_water_system", {"type_of_system": "exhaust_air_heat_pump_water_heater"})],
            [
                ("already_performed_measures.hot_water_system", {"type_of_system": "exhaust_air_heat_pump_water_heater"}),
                ("already_performed_measures.ventilation_system", {"type_of_system": "mechanical_extract"}),
            ],
            "already_performed_measures.hot_water_system.type_of_system",
            id="an exhaust-air heat pump water heater needs extract ventilation",
        ),
        pytest.param(
            [("already_performed_measures.hot_water_system", {"type_of_system": "gas_instantaneous_water_heater", "storage_volume_in_liter": 100})],
            [("already_performed_measures.hot_water_system", {"type_of_system": "electric_storage_water_heater", "storage_volume_in_liter": 100})],
            "already_performed_measures.hot_water_system.storage_volume_in_liter",
            id="an instantaneous water heater has no storage volume",
        ),
        pytest.param(
            [("already_performed_measures.hot_water_system", {"type_of_system": "electric_storage_water_heater", "immersion_backup": True})],
            [("already_performed_measures.hot_water_system", {"type_of_system": "from_space_heating_cylinder", "immersion_backup": True})],
            "already_performed_measures.hot_water_system.immersion_backup",
            id="an immersion backup sits in a cylinder",
        ),
        pytest.param(
            [("already_performed_measures.hot_water_system", {"type_of_system": "from_space_heating_combi", "installation_year": 2000})],
            [("already_performed_measures.hot_water_system", {"type_of_system": "from_space_heating_cylinder", "installation_year": 2000})],
            "already_performed_measures.hot_water_system.installation_year",
            id="a combi's hot water has no year of its own",
        ),
        pytest.param(
            [("already_performed_measures.hot_water_system", {"type_of_system": "from_space_heating_combi", "condition": "good"})],
            [("already_performed_measures.hot_water_system", {"type_of_system": "from_space_heating_cylinder", "condition": "good"})],
            "already_performed_measures.hot_water_system.condition",
            id="a combi's hot water has no condition of its own",
        ),
        pytest.param(
            [("already_performed_measures.hot_water_system", None), ("already_performed_measures.solar_thermal_system", {"supplies": "dhw_only"})],
            [("already_performed_measures.solar_thermal_system", {"supplies": "dhw_only"})],
            "already_performed_measures.solar_thermal_system",
            id="a solar-thermal collector needs a hot-water system",
        ),
        pytest.param(
            [("already_performed_measures.air_conditioners", {"cooling_rating_points": [
                {"outdoor_temperature_in_celsius": 35, "efficiency": 3.0, "capacity_in_watt": 3000},
                {"outdoor_temperature_in_celsius": 35, "efficiency": 3.2, "capacity_in_watt": 3100},
            ]})],
            [("already_performed_measures.air_conditioners", {"cooling_rating_points": [
                {"outdoor_temperature_in_celsius": 35, "efficiency": 3.0, "capacity_in_watt": 3000},
                {"outdoor_temperature_in_celsius": 27, "efficiency": 3.2, "capacity_in_watt": 3100},
            ]})],
            "already_performed_measures.air_conditioners.cooling_rating_points[1].outdoor_temperature_in_celsius",
            id="two rating points of one mode at one temperature",
        ),
    ]

    @pytest.mark.parametrize("broken, kept, path", CONTRADICTIONS)
    def test_a_rule_refuses_the_contradiction_and_accepts_the_agreement(
        self, broken: List[Tuple[str, Any]], kept: List[Tuple[str, Any]], path: str
    ) -> None:
        """``inventory.contradiction`` at the statement the rule is about, naming the other one; the agreeing inventory passes."""
        problems = [problem for problem in refusal_of(patched(broken)).problems if problem.code is ProblemCode.INVENTORY_CONTRADICTION]

        assert [problem.path for problem in problems] == [f"home_inventory.{path}"]
        assert "(beside home_inventory." in problems[0].message or "(beside cooling_rating_points" in problems[0].message
        assert codes_of(patched(kept)) == []

    @pytest.mark.parametrize(
        "generator", ["air_source_heat_pump", "ground_source_heat_pump", "hybrid_heat_pump", "district_heating"]
    )
    def test_a_combi_beside_any_generator_is_left_to_the_feasibility_rules(self, generator: str) -> None:
        """Contract 7df3b02: which generator a combi sits beside is no refusal of the backend's, so none of HiSim's either."""
        document = patched(
            [
                ("already_performed_measures.heating_system", {"type_of_system": generator}),
                ("already_performed_measures.hot_water_system", {"type_of_system": "from_space_heating_combi"}),
            ]
        )

        assert ("home_inventory.already_performed_measures.hot_water_system.type_of_system", ProblemCode.INVENTORY_CONTRADICTION.value) not in codes_of(document)

    def test_a_rating_point_without_its_three_fields_is_refused_at_each_missing_one(self) -> None:
        """measures.yaml: the backend refuses a rating point that lacks its temperature, its efficiency or its capacity."""
        document = patched([("already_performed_measures.air_conditioners", {"cooling_rating_points": [{"efficiency": 3.5}]})])

        point = "home_inventory.already_performed_measures.air_conditioners.cooling_rating_points[0]"
        assert codes_of(document) == [
            (f"{point}.outdoor_temperature_in_celsius", ProblemCode.MEASURE_OPTION_MISSING.value),
            (f"{point}.capacity_in_watt", ProblemCode.MEASURE_OPTION_MISSING.value),
        ]

    def test_an_inventory_that_states_nothing_contradicts_nothing(self) -> None:
        """What the inventory leaves unstated is never read as a contradiction."""
        assert not InventoryRules.of({})
        assert not InventoryRules.of(mockup()["home_inventory"])

    def test_every_rule_runs_and_every_contradiction_is_reported(self) -> None:
        """Two broken rules are two problems: the rules do not stop at the first."""
        document = patched(self.CONTRADICTIONS[0].values[0] + self.CONTRADICTIONS[12].values[0])

        assert [path for path, code in codes_of(document) if code == ProblemCode.INVENTORY_CONTRADICTION.value] == [
            "home_inventory.already_performed_measures.rafter_insulation",
            "home_inventory.already_performed_measures.external_insulation.installation_year",
        ]


@pytest.mark.base
class TestTheRequiredLeavesAndStates:
    """HiSim's required leaves and the states the contract admits that HiSim cannot simulate."""

    @pytest.mark.parametrize("path", SemanticChecks.REQUIRED_PATHS)
    def test_a_leaf_hisim_cannot_start_without_is_required(self, path: str) -> None:
        """No typology default stands in for the country, the typology, the year, the floor area or the residents."""
        document = mockup()
        parent, key = path.rsplit(".", 1)
        node: Any = document
        for part in parent.split("."):
            node = node[part]
        del node[key]

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == (path, ProblemCode.REQUIRED_MISSING)
        assert "no typology default stands in" in problem.message

    def test_an_unstated_heat_generator_is_required(self) -> None:
        """A null ``heating_system`` says nobody knows the generator, and the base file is chosen by it."""
        document = mockup()
        stage_zero(document)["heating_system"] = None
        stage_zero(document)["hot_water_system"] = {"type_of_system": "electric_storage_water_heater"}

        assert codes_of(document) == [("home_inventory.already_performed_measures.heating_system", ProblemCode.REQUIRED_MISSING.value)]

    @pytest.mark.parametrize(
        "key, others",
        [
            ("heating_system", {"hot_water_system": {"type_of_system": "electric_storage_water_heater"}}),
            ("hot_water_system", {}),
            ("heat_distribution_system", {}),
        ],
    )
    def test_a_none_hisim_has_no_model_for_is_an_unsupported_state(self, key: str, others: Dict[str, Any]) -> None:
        """A house without a generator, without hot water, or a wet generator without emitters cannot be simulated."""
        document = mockup()
        stage_zero(document).update(others)
        stage_zero(document)[key] = "none"

        problems = refusal_of(document).problems

        assert [(problem.path, problem.code) for problem in problems if problem.code is ProblemCode.INVENTORY_STATE_UNSUPPORTED] == [
            (f"home_inventory.already_performed_measures.{key}", ProblemCode.INVENTORY_STATE_UNSUPPORTED)
        ]

    @pytest.mark.parametrize("generator", SemanticChecks.WITHOUT_WATER_CIRCUIT)
    def test_no_emitters_beside_a_dry_generator_are_accepted(self, generator: str) -> None:
        """Direct electric heating and storage heaters have no water circuit, so they need no emitters."""
        document = mockup()
        stage_zero(document)["heating_system"] = {"type_of_system": generator}
        stage_zero(document)["heat_distribution_system"] = "none"
        stage_zero(document)["hot_water_system"] = {"type_of_system": "electric_storage_water_heater"}

        assert codes_of(document) == []

    @pytest.mark.parametrize("generator", [member.value for member in HeatGenerator if member is not HeatGenerator.CONVENTIONAL_GAS_HEATING])
    def test_every_generator_of_the_vocabulary_is_accepted_on_the_building(self, generator: str) -> None:
        """Only the listed generators are refused; every member of the vocabulary goes through."""
        document = mockup()
        stage_zero(document)["heating_system"] = {"type_of_system": generator}

        assert codes_of(document) == []

    def test_a_micro_chp_on_the_building_and_in_the_plan_is_refused_by_name(self) -> None:
        """No generator stands in for a micro CHP's electricity: ``heating.type_of_system.unsupported`` at both."""
        document = mockup()
        stage_zero(document)["heating_system"] = {"type_of_system": "micro_chp"}
        document["package"]["measures"][0]["options"]["type_of_system"] = "micro_chp"

        problems = refusal_of(document).problems

        assert [(problem.path, problem.code) for problem in problems] == [
            ("home_inventory.already_performed_measures.heating_system.type_of_system", ProblemCode.HEATING_TYPE_UNSUPPORTED),
            ("package.measures[0].options.type_of_system", ProblemCode.HEATING_TYPE_UNSUPPORTED),
        ]
        for problem in problems:
            assert problem.accepted is not None and "micro_chp" not in problem.accepted
            assert "electric_storage_heater" in problem.accepted

    def test_warm_air_emitters_on_the_building_are_refused_by_name(self) -> None:
        """There is no warm-air emitter in HiSim, and a house heated by warm air has no water circuit to model."""
        document = mockup()
        stage_zero(document)["heat_distribution_system"] = {"type_of_system": "warm_air_heating"}

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == (
            "home_inventory.already_performed_measures.heat_distribution_system.type_of_system",
            ProblemCode.HEAT_DISTRIBUTION_TYPE_UNSUPPORTED,
        )
        assert problem.accepted == ("surface_heating", "low_temperature_radiator", "conventional_radiator")

    def test_warm_air_emitters_in_a_plan_are_accepted(self) -> None:
        """A plan's warm-air emitters are new emitters of the house's own type, listed rather than refused."""
        document = mockup()
        document["package"]["measures"][1]["options"]["type_of_system"] = "warm_air_heating"

        assert codes_of(document) == []

    @pytest.mark.parametrize("country", ["ES", "DE"])
    def test_a_country_without_typology_design_temperature_and_weather_is_refused(self, country: str) -> None:
        """Spain is a data gap, and Germany has a typology but no design temperature or weather station yet."""
        document = set_at(mockup(), "home_inventory.location.country_code", country)

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == ("home_inventory.location.country_code", ProblemCode.LOCATION_COUNTRY_UNSUPPORTED)
        assert problem.accepted == SemanticChecks.accepted_countries() == ("IE", "NL")

    def test_a_typology_the_country_has_no_rows_of_is_unresolvable(self) -> None:
        """Ireland has no MFH rows; the request is refused, not run on another typology."""
        document = set_at(mockup(), "home_inventory.building_config.general.tabula_building_type", TabulaBuildingType.MFH.value)

        assert codes_of(document) == [("home_inventory.building_config.general.tabula_building_type", ProblemCode.TABULA_UNRESOLVABLE.value)]

    def test_the_tabula_check_runs_only_on_an_otherwise_valid_request(self) -> None:
        """It reads the country and the year as valid, so beside another problem it says nothing."""
        document = set_at(mockup(), "home_inventory.building_config.general.tabula_building_type", TabulaBuildingType.MFH.value)
        set_at(document, "home_inventory.occupancy_config.residents_count", 13)

        assert codes_of(document) == [("home_inventory.occupancy_config.residents_count", ProblemCode.RANGE_EXCEEDED.value)]

    def test_every_element_u_value_may_be_left_out(self) -> None:
        """An element the household cannot describe takes the TABULA variant's U-value."""
        document = mockup()
        for block in document["home_inventory"]["building_config"]["envelope_details"].values():
            block.pop("u_value_in_watt_per_m2_per_kelvin", None)
        for key in ("windows", "external_doors"):
            stage_zero(document)[key].pop("u_value_in_watt_per_m2_per_kelvin")

        request = Request.parse(document)
        assert request.house.building.facade.u_value_in_watt_per_m2_per_kelvin is None
        assert request.house.building.window.u_value_in_watt_per_m2_per_kelvin is None


@pytest.mark.base
class TestTheBounds:
    """HiSim's own table of numeric bounds: the inventory leaves, the building's occurrences and the plan's options."""

    def test_a_bound_holds_inside_and_not_outside_and_never_for_nan_or_infinity(self) -> None:
        """Both ends inclusive unless stated exclusive; NaN compares false with everything and infinity is no number to compute with."""
        bound = Bound(0, 10, low_exclusive=True)
        assert bound.holds(10) and bound.holds(0.001)
        assert not bound.holds(0) and not bound.holds(10.5) and not bound.holds(math.nan)
        assert not Bound(0, None).holds(math.inf) and not Bound(None, 0).holds(-math.inf) and not Bound(0, None).holds(10**400)
        assert Bound(None, 2).holds(-100) and not Bound(None, 2).holds(3)
        assert Bound(1, None).holds(1e9) and not Bound(1, 5, high_exclusive=True).holds(5)

    def test_a_number_too_large_for_a_float_reads_as_infinity_of_its_sign(self) -> None:
        """``float()`` raises on an integer of more than about 308 digits; the checks read it as infinite and refuse it."""
        assert _as_float(3) == 3.0 and _as_float(2.5) == 2.5
        assert _as_float(10**400) == math.inf and _as_float(-(10**400)) == -math.inf

    def test_a_bound_is_described_as_a_reader_writes_it(self) -> None:
        """``0 < x <= 10``, ``x <= 2`` and ``1 <= x``: the message names the bound, not the keywords."""
        assert Bound(0, 10, low_exclusive=True).describe() == "0 < x <= 10"
        assert Bound(None, 2).describe() == "x <= 2"
        assert Bound(1, None).describe() == "1 <= x"
        assert Bound(1, 5, high_exclusive=True).describe() == "1 <= x < 5"

    def test_a_bound_is_published_with_json_schemas_keywords(self) -> None:
        """The capability document publishes the table in the four keywords a JSON Schema reader knows."""
        assert Bound(0, 10, low_exclusive=True).published() == {"exclusiveMinimum": 0, "maximum": 10}
        assert Bound(20, 1000).published() == {"minimum": 20, "maximum": 1000}
        assert Bound(None, 2, high_exclusive=True).published() == {"exclusiveMaximum": 2}
        assert not Bound(None, None).published()

    def test_an_insulation_thickness_is_bounded_differently_on_the_building_and_in_the_plan(self) -> None:
        """An existing layer may be 1 mm thick, a planned one at least 10 mm; every installation year is 1900-2100."""
        assert Bounds.of_item("external_insulation.thickness_in_mm", stage_zero=True) == Bound(1, None, origin="the catalogue's note")
        assert Bounds.of_item("external_insulation.thickness_in_mm", stage_zero=False) == Bound(10, 500)
        assert Bounds.of_item("photovoltaic_system.faces.installation_year", stage_zero=False) == Bounds.YEAR
        assert Bounds.of_item("heating_system.condition", stage_zero=True) is None

    def test_a_path_bound_reads_every_record_of_a_list_alike(self) -> None:
        """A list index stands for every record: ``[3]`` and ``[]`` find the same entry."""
        assert Bounds.of_path(InventoryPaths.CONSTRUCTION_YEAR) == Bound(1700, 2100)
        assert Bounds.of_path("home_inventory.building_config.envelope_details.window.area_in_m2") == Bounds.AREA
        assert Bounds.of_path("home_inventory.location.country_code") is None

    @pytest.mark.parametrize(
        "path, value, refused",
        [
            ("home_inventory.building_config.general.construction_year", 1600, True),
            ("home_inventory.building_config.general.construction_year", 2200, True),
            ("home_inventory.building_config.general.conditioned_floor_area_in_m2", 19, True),
            ("home_inventory.building_config.general.conditioned_floor_area_in_m2", 20, False),
            ("home_inventory.building_config.general.conditioned_floor_area_in_m2", 1000, False),
            ("home_inventory.building_config.general.conditioned_floor_area_in_m2", 1001, True),
            ("home_inventory.already_performed_measures.temperature_setpoints.heating_setpoint_in_celsius", 11, True),
            ("home_inventory.already_performed_measures.temperature_setpoints.heating_setpoint_in_celsius", 29, True),
            ("home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin", 0, True),
            ("home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin", 11, True),
            ("home_inventory.already_performed_measures.windows.u_value_in_watt_per_m2_per_kelvin", 11, True),
            ("home_inventory.occupancy_config.residents_count", 13, True),
            ("home_inventory.already_performed_measures.heating_system.installation_year", 1899, True),
            ("home_inventory.already_performed_measures.heating_system.installation_year", 2101, True),
        ],
    )
    def test_an_inventory_number_past_its_bound_is_refused_with_the_bound(self, path: str, value: Any, refused: bool) -> None:
        """A refusal, not a clamp: the message names the value, the bound and where the bound comes from."""
        document = set_at(mockup(), path, value)

        if not refused:
            assert codes_of(document) == []
            return
        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == (path, ProblemCode.RANGE_EXCEEDED)
        assert f"is {value:g}, outside HiSim's bound" in problem.message

    @pytest.mark.parametrize(
        "path, value, message",
        [
            ("home_inventory.building_config.general.construction_year", 10**400, "an integer too large for a floating-point number"),
            ("home_inventory.building_config.envelope_details.facade.area_in_m2", math.inf, "is inf; HiSim accepts only finite numbers"),
            (
                "home_inventory.already_performed_measures.temperature_setpoints.heating_setpoint_in_celsius",
                10**400,
                "an integer too large for a floating-point number",
            ),
        ],
    )
    def test_a_number_that_is_not_finite_as_a_float_is_refused_at_its_leaf(self, path: str, value: Any, message: str) -> None:
        """A 400-digit integer used to crash the bound check and the set-point check, and an infinite area passed its open-ended bound."""
        [problem] = refusal_of(set_at(mockup(), path, value)).problems

        assert (problem.path, problem.code) == (path, ProblemCode.RANGE_EXCEEDED)
        assert message in problem.message

    @pytest.mark.parametrize("typology", ["SFH", "TH", "AB"])
    def test_the_floor_area_range_holds_for_every_typology(self, typology: str) -> None:
        """The range is the dwelling's, not an archetype's (renovisorissues #75)."""
        document = set_at(mockup(), "home_inventory.building_config.general.tabula_building_type", typology)
        set_at(document, "home_inventory.building_config.general.conditioned_floor_area_in_m2", 1001)

        assert codes_of(document) == [("home_inventory.building_config.general.conditioned_floor_area_in_m2", ProblemCode.RANGE_EXCEEDED.value)]

    @pytest.mark.parametrize("thickness_in_mm, refused", [(0, True), (1, False), (5, False)])
    def test_an_existing_insulation_layer_takes_the_buildings_bound(self, thickness_in_mm: int, refused: bool) -> None:
        """A layer the building already has may be thinner than any a plan installs, but it has a thickness."""
        document = mockup()
        stage_zero(document)["external_insulation"] = {"thickness_in_mm": thickness_in_mm, "material": "eps_rigid_board"}

        expected = [("home_inventory.already_performed_measures.external_insulation.thickness_in_mm", ProblemCode.RANGE_EXCEEDED.value)]
        assert codes_of(document) == (expected if refused else [])

    def test_a_planned_insulation_layer_takes_the_plans_bound(self) -> None:
        """5 mm is an existing layer's thickness, not one a plan installs."""
        document = mockup()
        document["package"]["measures"][2]["options"]["thickness_in_mm"] = 5

        assert codes_of(document) == [("package.measures[2].options.thickness_in_mm", ProblemCode.RANGE_EXCEEDED.value)]

    def test_a_measure_pushing_a_value_past_its_range_is_refused(self) -> None:
        """Cars, the set point, a face record's share and a declared conductivity: each option has its bound."""
        document = mockup()
        face = {"azimuth_in_degree": 180, "tilt_in_degree": 30}
        document["package"]["measures"] = [
            {"id": "vehicles", "options": {"cars": [{"drivetrain": "electric", "construction_year": 1800}]}},
            {"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": 40}},
            {"id": "photovoltaic_system", "options": {"faces": [{**face, "used_area_in_percent": 0.05, "power_in_watt": 4000}]}},
            {"id": "external_insulation", "options": {"material": "eps_rigid_board", "declared_thermal_conductivity_in_w_per_m_k": 0}},
        ]

        assert codes_of(document) == [
            ("package.measures[0].options.cars[0].construction_year", ProblemCode.RANGE_EXCEEDED.value),
            ("package.measures[1].options.heating_setpoint_in_celsius", ProblemCode.RANGE_EXCEEDED.value),
            ("package.measures[2].options.faces[0].used_area_in_percent", ProblemCode.RANGE_EXCEEDED.value),
            ("package.measures[3].options.declared_thermal_conductivity_in_w_per_m_k", ProblemCode.RANGE_EXCEEDED.value),
        ]

    def test_a_record_field_past_its_bound_is_refused_at_the_record(self) -> None:
        """A face record's remaining performance and power are bounded per record, on the building and in the plan."""
        document = mockup()
        stage_zero(document)["photovoltaic_system"] = {
            "faces": [{"power_in_watt": 4000}, {"power_in_watt": 1000, "azimuth_in_degree": 180, "tilt_in_degree": 30, "remaining_performance_in_percent": 0}]
        }
        document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 0}]}}

        assert codes_of(document) == [
            ("home_inventory.already_performed_measures.photovoltaic_system.faces[1].remaining_performance_in_percent", ProblemCode.RANGE_EXCEEDED.value),
            ("package.measures[3].options.faces[0].power_in_watt", ProblemCode.RANGE_EXCEEDED.value),
        ]

    def test_a_face_records_azimuth_of_360_is_refused_and_one_just_below_accepted(self) -> None:
        """The catalogue's note: from 0 to below 360, so 360 itself is the same face as 0 and refused."""
        assert Bounds.of_item("photovoltaic_system.faces.azimuth_in_degree", stage_zero=False) == Bounds.FACE_AZIMUTH
        assert not Bounds.FACE_AZIMUTH.holds(360) and Bounds.FACE_AZIMUTH.holds(359.9) and Bounds.FACE_AZIMUTH.holds(0)
        assert Bounds.of_item("solar_thermal_system.faces.used_area_in_percent", stage_zero=True) == Bounds.FACE_SHARE

    def test_any_number_of_cars_is_accepted_while_cars_are_not_simulated(self) -> None:
        """Cars are listed ``not_implemented_yet`` (owner, 2026-12-11), so no number of them is refused, electric or not.

        Contract 7df3b02: ``vehicles.cars`` holds every car. HiSim simulates none from the request, so it sets no
        limit on them; the work that models cars decides its own.
        """
        electric = {"drivetrain": "electric", "charging_location": "home"}
        document = mockup()
        stage_zero(document)["vehicles"] = {"cars": [electric, electric, electric, {"drivetrain": "diesel"}]}
        document["package"]["measures"] = [{"id": "vehicles", "options": {"cars": [electric, electric, electric]}}]

        assert codes_of(document) == []


@pytest.mark.base
class TestTheHeatPumpRating:
    """The rated SCOP and output pairs on the building's and a planned heat generator (renovisorissues #8), and the outputs' bounds."""

    @staticmethod
    def _with_heating(**options: Any) -> Dict[str, Any]:
        """The mockup with its building's generator replaced by one occurrence of the given options."""
        document = mockup()
        stage_zero(document)["heating_system"] = dict(options)
        return document

    def test_a_scop_pair_on_a_heat_pump_is_accepted(self) -> None:
        """The two EN 14825 ratings, on a heat pump, W55 at or below W35."""
        document = self._with_heating(type_of_system="air_source_heat_pump", scop_en14825_w35=4.6, scop_en14825_w55=3.4)

        assert codes_of(document) == []

    @pytest.mark.parametrize("option, low, high", [("scop_en14825_w35", 2.5, 10.0), ("scop_en14825_w55", 2.0, 10.0)])
    def test_a_scop_outside_its_range_is_refused(self, option: str, low: float, high: float) -> None:
        """Each SCOP is bounded by its measured assembly box: [2.5, 10] for W35 and [2, 10] for W55."""
        path = f"home_inventory.already_performed_measures.heating_system.{option}"
        for value in (low, high):
            assert codes_of(self._with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [], (option, value)
        for value in (low - 0.01, high + 0.01):
            assert codes_of(self._with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [
                (path, ProblemCode.RANGE_EXCEEDED.value)
            ], (option, value)

    @pytest.mark.parametrize(
        "option, low, high",
        [
            ("power_in_watt", 2000, 40000),
            ("power_w35_in_watt", 1, 40000),
            ("power_w55_in_watt", 1, 40000),
            ("storage_volume_in_liter", 50, 1000),
        ],
    )
    def test_the_rated_output_and_buffer_bounds_accept_their_ends_and_refuse_outside(
        self, option: str, low: float, high: float
    ) -> None:
        """The published generator-power and buffer boxes admit both ends and refuse one step beyond each."""
        path = f"home_inventory.already_performed_measures.heating_system.{option}"
        for value in (low, high):
            assert codes_of(self._with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [], (option, value)
        for value in (low - 1, high + 1):
            assert codes_of(self._with_heating(type_of_system="air_source_heat_pump", **{option: value})) == [
                (path, ProblemCode.RANGE_EXCEEDED.value)
            ], (option, value)

    @pytest.mark.parametrize(
        "option, low, high",
        [("capacity_in_kwh", 0.2, 200), ("power_in_watt", 100, 100000), ("state_of_health_in_percent", 4, 100)],
    )
    def test_the_battery_bounds_accept_their_ends_and_refuse_outside(
        self, option: str, low: float, high: float
    ) -> None:
        """The battery capacity, power and state-of-health boxes admit both ends and refuse one step beyond each."""
        path = f"home_inventory.already_performed_measures.battery_system.{option}"
        for value in (low, high):
            document = mockup()
            stage_zero(document)["battery_system"] = {option: value}
            assert codes_of(document) == [], (option, value)
        for value in (low - (0.01 if low < 1 else 1), high + 1):
            document = mockup()
            stage_zero(document)["battery_system"] = {option: value}
            assert codes_of(document) == [(path, ProblemCode.RANGE_EXCEEDED.value)], (option, value)

    def test_a_scop_on_a_boiler_is_refused_by_name(self) -> None:
        """The mockup heats with gas: a SCOP there contradicts the inventory, and the problem says which field."""
        document = mockup()
        stage_zero(document)["heating_system"]["scop_en14825_w55"] = 3.4

        assert codes_of(document) == [
            ("home_inventory.already_performed_measures.heating_system.scop_en14825_w55", ProblemCode.HEATING_SCOP_NOT_A_HEAT_PUMP.value)
        ]

    def test_a_planned_generators_scop_is_checked_as_the_buildings(self) -> None:
        """The translator calibrates a planned heat pump too, so a SCOP on a planned boiler or a swapped pair is refused."""
        document = mockup()
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating", "scop_en14825_w35": 4.0}},
        ]
        swapped = mockup()
        swapped["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "scop_en14825_w35": 3.4, "scop_en14825_w55": 4.6}},
        ]

        assert codes_of(document) == [("package.measures[0].options.scop_en14825_w35", ProblemCode.HEATING_SCOP_NOT_A_HEAT_PUMP.value)]
        assert codes_of(swapped) == [("package.measures[0].options.scop_en14825_w55", ProblemCode.HEATING_SCOP_W55_ABOVE_W35.value)]

    @pytest.mark.parametrize("option", ["power_in_watt", "power_w35_in_watt", "power_w55_in_watt", "storage_volume_in_liter"])
    def test_a_rated_output_or_buffer_of_zero_is_refused(self, option: str) -> None:
        """The generators and the buffer of HiSim refuse no power and no volume, so the request is refused before the run."""
        document = self._with_heating(type_of_system="air_source_heat_pump", **{option: 0})

        assert codes_of(document) == [(f"home_inventory.already_performed_measures.heating_system.{option}", ProblemCode.RANGE_EXCEEDED.value)]

    @pytest.mark.parametrize(
        "generator, option, value",
        [
            ("air_source_heat_pump", "power_w55_in_watt", 0.5),
            ("air_source_heat_pump", "power_w35_in_watt", float("inf")),
            ("condensing_gas_heating", "power_in_watt", float("inf")),
            ("condensing_gas_heating", "power_in_watt", float("-inf")),
        ],
    )
    def test_a_rating_hisim_cannot_run_is_refused_before_the_run(self, generator: str, option: str, value: float) -> None:
        """The heat pump takes at least 1 W, and no bound admits an infinite value: refused with exit 2, not failing the run with exit 5."""
        document = self._with_heating(type_of_system=generator, **{option: value})

        assert codes_of(document) == [(f"home_inventory.already_performed_measures.heating_system.{option}", ProblemCode.RANGE_EXCEEDED.value)]

    def test_a_w55_rating_above_w35_is_refused_by_name(self) -> None:
        """A unit rated for 55 °C water cannot outperform its 35 °C rating; the pair is swapped."""
        document = self._with_heating(type_of_system="hybrid_heat_pump", scop_en14825_w35=3.4, scop_en14825_w55=4.6)

        assert codes_of(document) == [
            ("home_inventory.already_performed_measures.heating_system.scop_en14825_w55", ProblemCode.HEATING_SCOP_W55_ABOVE_W35.value)
        ]

    @pytest.mark.parametrize("value", [float("nan"), float("inf")])
    @pytest.mark.parametrize("key", SemanticChecks.SCOP_KEYS)
    def test_a_scop_that_is_not_finite_is_refused_by_the_bound_and_by_name(self, key: str, value: float) -> None:
        """Python's json reads NaN and Infinity; the bound refuses both and the SCOP check names them on its own as well."""
        document = self._with_heating(type_of_system="air_source_heat_pump", **{key: value})
        path = f"home_inventory.already_performed_measures.heating_system.{key}"

        assert codes_of(document) == [(path, ProblemCode.RANGE_EXCEEDED.value), (path, ProblemCode.HEATING_SCOP_NOT_FINITE.value)]
        # pylint: disable=protected-access
        assert [(problem.path, problem.code) for problem in SemanticChecks._heat_pump_ratings(document["home_inventory"], document["package"]["measures"])] == [
            (path, ProblemCode.HEATING_SCOP_NOT_FINITE)
        ]

    def test_a_planned_heat_pumps_valid_scop_is_accepted(self) -> None:
        """A plan's SCOP on a heat pump is checked as the building's and, valid, accepted: the translator calibrates the COP law to it."""
        document = mockup()
        document["package"]["measures"][0]["options"]["scop_en14825_w35"] = 4.0

        assert codes_of(document) == []

    @pytest.mark.parametrize(
        "options",
        [
            {"type_of_system": "air_source_heat_pump", "scop_en14825_w35": "high"},
            {"type_of_system": "air_source_heat_pump", "power_w35_in_watt": "big", "power_w55_in_watt": 9000},
        ],
    )
    def test_a_planned_rating_of_the_wrong_type_is_refused_by_the_option_check(self, options: Dict[str, Any]) -> None:
        """The plan's options are type-checked after the rating checks, which leave a value of the wrong type to that check."""
        document = mockup()
        document["package"]["measures"] = [{"id": "heating_system", "options": options}]

        codes = codes_of(document)
        assert codes and {code for _path, code in codes} == {ProblemCode.TYPE_INVALID.value}

    def test_a_planned_generator_of_the_wrong_type_skips_the_rating_checks(self) -> None:
        """``type_of_system: [{}]`` beside a SCOP is left to the option check, as the unsupported-generator lookup leaves it."""
        measures = [{"id": "heating_system", "options": {"type_of_system": [{}], "scop_en14825_w35": 4.0}}]

        # pylint: disable=protected-access
        assert not SemanticChecks._heat_pump_ratings({}, measures)

    @pytest.mark.parametrize("where", ["building", "plan"])
    def test_a_w55_output_above_the_w35_output_is_refused_by_name(self, where: str) -> None:
        """At -10 °C outside a unit delivers less heat into 55 °C water than into 35 °C water: the pair is swapped."""
        ratings = {"type_of_system": "air_source_heat_pump", "power_w35_in_watt": 8000, "power_w55_in_watt": 12000}
        if where == "building":
            document = self._with_heating(**ratings)
            path = "home_inventory.already_performed_measures.heating_system.power_w55_in_watt"
        else:
            document = mockup()
            document["package"]["measures"] = [{"id": "heating_system", "options": ratings}]
            path = "package.measures[0].options.power_w55_in_watt"

        assert codes_of(document) == [(path, ProblemCode.HEATING_POWER_W55_ABOVE_W35.value)]

    def test_equal_w35_and_w55_outputs_are_accepted(self) -> None:
        """Only a W55 output above the W35 one is a contradiction."""
        document = self._with_heating(type_of_system="air_source_heat_pump", power_w35_in_watt=9000, power_w55_in_watt=9000)

        assert codes_of(document) == []

    @pytest.mark.parametrize("where", ["building", "plan"])
    @pytest.mark.parametrize(
        "options, codes",
        [
            ({"power_in_watt": 10**400}, [("power_in_watt", ProblemCode.RANGE_EXCEEDED)]),
            ({"power_w35_in_watt": 10**400, "power_w55_in_watt": 9000}, [("power_w35_in_watt", ProblemCode.RANGE_EXCEEDED)]),
            ({"power_w35_in_watt": 9000, "power_w55_in_watt": 10**400}, [("power_w55_in_watt", ProblemCode.RANGE_EXCEEDED)]),
            (
                {"scop_en14825_w35": 10**400},
                [("scop_en14825_w35", ProblemCode.RANGE_EXCEEDED), ("scop_en14825_w35", ProblemCode.HEATING_SCOP_NOT_FINITE)],
            ),
        ],
        ids=["power", "w35 output", "w55 output", "scop"],
    )
    def test_a_rating_of_400_digits_is_refused_rather_than_crashing(self, where: str, options: Dict[str, Any], codes: List[Any]) -> None:
        """No float holds such a number: its bound refuses it, a SCOP is named not finite, and no W55 comparison is made."""
        generator = "condensing_gas_heating" if "power_in_watt" in options else "air_source_heat_pump"
        ratings = {"type_of_system": generator, **options}
        if where == "building":
            document = self._with_heating(**ratings)
            prefix = "home_inventory.already_performed_measures.heating_system"
        else:
            document = mockup()
            document["package"]["measures"] = [{"id": "heating_system", "options": ratings}]
            prefix = "package.measures[0].options"

        assert codes_of(document) == [(f"{prefix}.{key}", code.value) for key, code in codes]

    @pytest.mark.parametrize(
        "options, generator",
        [({"type_of_system": "air_source_heat_pmp"}, "air_source_heat_pmp"), ({}, None)],
        ids=["misspelled", "missing"],
    )
    def test_a_planned_rating_beside_no_catalogue_generator_is_left_to_the_option_check(self, options: Dict[str, Any], generator: Optional[str]) -> None:
        """A misspelled or missing type_of_system is refused by the option check alone, not also as a generator that is no heat pump."""
        document = mockup()
        document["package"]["measures"] = [{"id": "heating_system", "options": {**options, "scop_en14825_w35": 4.0}}]

        codes = {code for _path, code in codes_of(document)}
        assert ProblemCode.HEATING_SCOP_NOT_A_HEAT_PUMP.value not in codes
        assert codes == {ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN.value if generator else ProblemCode.MEASURE_OPTION_MISSING.value}

    def test_the_catalogue_generators_are_the_catalogues_values(self) -> None:
        """Every catalogue value of type_of_system, the refused micro_chp and the stand-in electric_storage_heater among them."""
        generators = SemanticChecks.catalogue_generators()
        spec = CatalogueTable.option("heating_system", "type_of_system")

        assert spec is not None and generators == tuple(spec.values or ())
        assert {"air_source_heat_pump", "electric_storage_heater", "micro_chp"} <= set(generators)
        assert "air_source_heat_pmp" not in generators

    @pytest.mark.parametrize(
        "w35, w55, swapped",
        [(8000, 12000, True), (9000, 9000, False), (12000, 8000, False), (9000, 10**400, False), (10**400, 9000, False), (9000, None, False), (9000, "big", False)],
    )
    def test_a_w55_value_above_the_w35_value_is_one_problem(self, w35: Any, w55: Any, swapped: bool) -> None:
        """Only two finite numbers with W55 above W35 are a problem; a number no float holds is left to its bound."""
        options = {"power_w35_in_watt": w35, "power_w55_in_watt": w55}

        # pylint: disable=protected-access
        problems = SemanticChecks._w55_above_w35(
            options, "prefix", "power_w35_in_watt", "power_w55_in_watt", ProblemCode.HEATING_POWER_W55_ABOVE_W35, "a reason"
        )
        assert [(problem.path, problem.code) for problem in problems] == ([("prefix.power_w55_in_watt", ProblemCode.HEATING_POWER_W55_ABOVE_W35)] if swapped else [])


@pytest.mark.base
class TestTheMaterials:
    """A material is its materials.yaml ``asp_id``, whose row the translator reads."""

    def test_an_asp_id_resolves_to_its_rows_properties(self) -> None:
        """``eps_rigid_board``: 0.0355 W/(m·K), the midpoint density 20.5 kg/m³ and lifespan 57.5 years v1's mockup carried."""
        material = Material.of("eps_rigid_board")

        assert material.thermal_conductivity_w_mk == pytest.approx(0.0355)
        assert material.density_kg_m3 == pytest.approx(20.5)
        assert material.lifespan_years == pytest.approx(57.5)
        assert material.co2_footprint_a1_a3_c3_c4_kg_m2 == pytest.approx(21.207108)
        assert not material.conductivity_declared

    def test_a_declared_conductivity_overrides_the_rows(self) -> None:
        """The catalogue: a declared conductivity replaces the material's typical one; the other properties stay the row's."""
        material = Material.of("eps_rigid_board", 0.031)

        assert material.thermal_conductivity_w_mk == 0.031
        assert material.conductivity_declared
        assert material.density_kg_m3 == pytest.approx(20.5)

    def test_an_asp_id_no_row_carries_is_a_key_error(self) -> None:
        """A validated request cannot name one, so reaching ``Material.of`` with one is a translator fault."""
        with pytest.raises(KeyError, match="unicorn_wool"):
            Material.of("unicorn_wool")

    def test_a_property_is_a_scalar_a_ranges_midpoint_or_unknown(self) -> None:
        """One rule for every property: a number verbatim, ``{min, max}`` its midpoint, an open range unknown."""
        assert MaterialTable.value(0.04, "x") == 0.04
        assert MaterialTable.value({"min": 11, "max": 30}, "x") == 20.5
        assert MaterialTable.value({"min": 40, "max": float("inf")}, "x") is None
        assert MaterialTable.value(None, "x") is None

    @pytest.mark.parametrize("raw", [{"min": 1}, {"min": "a", "max": 2}, "0.04", float("nan"), True])
    def test_a_property_of_no_known_form_is_refused_naming_the_row(self, raw: Any) -> None:
        """A row the reader cannot read fails loudly, naming the row and the property, rather than reading as unknown."""
        with pytest.raises(ValueError, match="eps.density"):
            MaterialTable.value(raw, "eps.density")

    def test_the_materials_of_a_measure_are_the_rows_naming_it(self) -> None:
        """``eps_rigid_board`` goes on a facade, not into a cavity, which takes ``eps_beads``."""
        assert "eps_rigid_board" in MaterialTable.ids_for("external_insulation")
        assert "eps_rigid_board" not in MaterialTable.ids_for("cavity_wall_insulation")
        assert "eps_beads" in MaterialTable.ids_for("cavity_wall_insulation")
        assert MaterialTable.row("eps_rigid_board") is not None and MaterialTable.row("unicorn_wool") is None

    def test_an_occurrence_drops_its_null_options_and_builds_its_material(self) -> None:
        """A null option is unstated, and a material option becomes the row's material with the declared conductivity."""
        measure = Measure.of_occurrence(
            "external_insulation",
            {"material": "eps_rigid_board", "thickness_in_mm": 120, "installation_year": None, "declared_thermal_conductivity_in_w_per_m_k": 0.031},
            stage_zero=True,
        )

        assert set(measure.options) == {"material", "thickness_in_mm", "declared_thermal_conductivity_in_w_per_m_k"}
        assert measure.options["material"] == Material.of("eps_rigid_board", 0.031)
        assert measure.stage_zero
        assert not Measure.from_dict({"id": "external_insulation", "options": {"material": "eps_rigid_board"}}).stage_zero

    @pytest.mark.parametrize("where", ["inventory", "package"])
    def test_a_material_no_row_lists_for_the_measure_is_unknown_with_the_accepted_rows(self, where: str) -> None:
        """``material.unknown`` on the building and in the plan alike, accepting every row that names the measure."""
        document = mockup()
        if where == "inventory":
            stage_zero(document)["external_insulation"] = {"thickness_in_mm": 50, "material": "eps_beads"}
            path = "home_inventory.already_performed_measures.external_insulation.material"
        else:
            document["package"]["measures"][2]["options"]["material"] = "eps_beads"
            path = "package.measures[2].options.material"

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == (path, ProblemCode.MATERIAL_UNKNOWN)
        assert problem.accepted == MaterialTable.ids_for("external_insulation")
        assert ContractFiles.contract_versions()["materials_version"] in problem.message

    def test_a_material_the_database_has_never_heard_of_is_unknown(self) -> None:
        """Since schema version 2 the backend reads the material catalogue; an invented row is refused."""
        document = mockup()
        document["package"]["measures"][2]["options"]["material"] = "unicorn_wool"

        assert codes_of(document) == [("package.measures[2].options.material", ProblemCode.MATERIAL_UNKNOWN.value)]


@pytest.mark.base
class TestThePackage:
    """T-VAL: the plan's measures against the frozen catalogue table."""

    def test_an_unknown_measure_is_refused_with_the_catalogue(self) -> None:
        """A measure id the catalogue does not have is a refusal naming the 50 that it does."""
        document = mockup()
        document["package"]["measures"] = [{"id": "install_a_wind_turbine"}]

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == ("package.measures[0].id", ProblemCode.MEASURE_UNKNOWN)
        assert problem.accepted is not None and len(problem.accepted) == 50

    @pytest.mark.parametrize(
        "old_id, options",
        [
            ("window_replacement", {"glazing_panes": 2, "frame_material": "wood", "low_emissivity_coating": True}),
            ("door_replacement", {"glazing_panes": 0, "frame_material": "wood"}),
            ("heating_installation", {"type_of_system": "conventional_radiator"}),
            ("change_room_temperature", {"new_room_temperature_in_celsius": 20}),
            ("replace_white_appliances", {}),
            ("thermocover_for_the_windows", {}),
            ("outside_shading", {}),
        ],
    )
    def test_a_measure_id_from_before_route_e_is_refused_as_unknown(self, old_id: str, options: Dict[str, Any]) -> None:
        """Contract 12da9bb renamed seven ids, outside_shading to window_shading among them; no old id is an alias."""
        document = mockup()
        document["package"]["measures"] = [{"id": old_id, "options": options}]

        assert codes_of(document) == [("package.measures[0].id", ProblemCode.MEASURE_UNKNOWN.value)]

    def test_an_option_from_before_route_e_is_refused_as_unknown(self) -> None:
        """The array's power moved into its records and the hot-water ``supply`` became ``type_of_system``."""
        document = mockup()
        document["package"]["measures"] = [
            {"id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 4000}], "power_in_watt": 4000}},
            {"id": "hot_water_system", "options": {"supply": "together_with_heating_system"}},
        ]

        problems = codes_of(document)

        assert ("package.measures[0].options.power_in_watt", ProblemCode.MEASURE_OPTION_UNKNOWN.value) in problems
        assert ("package.measures[1].options.supply", ProblemCode.MEASURE_OPTION_UNKNOWN.value) in problems
        assert ("package.measures[1].options.type_of_system", ProblemCode.MEASURE_OPTION_MISSING.value) in problems

    def test_an_unknown_generator_is_refused_without_offering_micro_chp(self) -> None:
        """Catches an unknown value's accepted list that offers micro_chp, which the next check refuses."""
        document = mockup()
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "cast_iron"}}]

        [problem] = refusal_of(document).problems
        assert problem.code is ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN
        assert problem.accepted is not None and "micro_chp" not in problem.accepted
        assert "electric_storage_heater" in problem.accepted

    def test_one_measure_twice_is_refused_naming_both_positions(self) -> None:
        """A package applies each measure at most once; two of them is a contradiction."""
        document = mockup()
        document["package"]["measures"] = [{"id": "window_shading"}, {"id": "window_shading"}]

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == ("package.measures[1].id", ProblemCode.MEASURE_DUPLICATE)
        assert "package.measures[0]" in problem.message

    def test_an_option_the_measure_does_not_have_is_refused(self) -> None:
        """The frozen table knows every option of every measure, so a typo is named."""
        document = mockup()
        document["package"]["measures"] = [{"id": "window_shading", "options": {"colour": "blue"}}]

        assert codes_of(document) == [("package.measures[0].options.colour", ProblemCode.MEASURE_OPTION_UNKNOWN.value)]

    def test_a_missing_required_option_is_refused(self) -> None:
        """A ``required_when_stated`` option, or one the translator needs to act, may not be absent."""
        document = mockup()
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {}},
            {"id": "external_doors", "options": {"glazing_panes": 2}},
        ]

        problems = codes_of(document)

        assert ("package.measures[0].options.type_of_system", ProblemCode.MEASURE_OPTION_MISSING.value) in problems
        assert ("package.measures[1].options.frame_material", ProblemCode.MEASURE_OPTION_MISSING.value) in problems

    def test_an_option_the_catalogue_gives_an_absence_rule_may_be_absent(self) -> None:
        """An unset ``supplies`` reads as ``dhw_only``, an unset heating setpoint is kept: neither is refused."""
        document = mockup()
        document["package"]["measures"] = [
            {"id": "solar_thermal_system", "options": {}},
            {"id": "temperature_setpoints", "options": {"cooling_setpoint_in_celsius": 25}},
        ]

        assert codes_of(document) == []

    def test_a_basic_option_the_translator_does_not_need_may_be_absent(self) -> None:
        """``basic`` says who can state an option: a plan may leave the cooling setpoint unset."""
        document = mockup()
        document["package"]["measures"] = [
            {"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": 20.5}},
            {"id": "window_shading", "options": {}},
        ]

        assert codes_of(document) == []

    def test_an_option_value_outside_the_catalogue_is_refused_with_the_list(self) -> None:
        """The catalogue's ``values`` are the accepted set, and the answer says what they are."""
        document = mockup()
        document["package"]["measures"] = [{"id": "heat_distribution_system", "options": {"type_of_system": "cast_iron"}}]

        [problem] = refusal_of(document).problems
        assert problem.code is ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN
        assert problem.accepted == ("surface_heating", "low_temperature_radiator", "conventional_radiator", "warm_air_heating")

    @pytest.mark.parametrize("measure_id", ["cavity_wall_insulation", "basement_internal_insulation", "top_floor_ceiling_insulation"])
    def test_an_insulation_measure_without_its_material_is_refused(self, measure_id: str) -> None:
        """Every insulation measure declares ``material`` (``advanced`` since contract a2dc2f4), and the translator needs it for the layer."""
        document = mockup()
        document["package"]["measures"] = [{"id": measure_id, "options": {}}]

        assert (f"package.measures[0].options.{CatalogueTable.MATERIAL}", ProblemCode.MEASURE_OPTION_MISSING.value) in codes_of(document)

    def test_a_planned_pv_system_states_its_faces(self) -> None:
        """Without ``faces`` the plan states no power to simulate: ``measure.option.missing`` at ``faces``."""
        document = mockup()
        document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {}}

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == ("package.measures[3].options.faces", ProblemCode.MEASURE_OPTION_MISSING)
        document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 4000}]}}
        assert codes_of(document) == []

    @pytest.mark.parametrize("name, value", [("arrays", [{"power_in_watt": 4000}]), ("size_in_percent_of_roof_area", 60)])
    def test_the_options_contract_a2dc2f4_removed_are_refused_without_an_alias(self, name: str, value: Any) -> None:
        """``arrays`` and the roof share became ``faces`` records; a request still stating them is refused, not translated."""
        document = mockup()
        document["package"]["measures"][3]["options"][name] = value

        assert codes_of(document) == [(f"package.measures[3].options.{name}", ProblemCode.MEASURE_OPTION_UNKNOWN.value)]

    @pytest.mark.parametrize(
        "records, path, code",
        [
            ("not a list", "faces", ProblemCode.TYPE_INVALID),
            ([{"power_in_watt": 4000, "colour": "blue"}], "faces[0].colour", ProblemCode.MEASURE_OPTION_UNKNOWN),
            ([{"power_in_watt": "big"}], "faces[0].power_in_watt", ProblemCode.TYPE_INVALID),
            ([{"power_in_watt": 4000, "condition": "broken"}], "faces[0].condition", ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN),
        ],
    )
    def test_a_face_record_is_checked_field_by_field(self, records: Any, path: str, code: ProblemCode) -> None:
        """A list option is a non-empty list of records, each field known, typed and in its value list."""
        document = mockup()
        document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {"faces": records}}

        assert codes_of(document) == [(f"package.measures[3].options.{path}", code.value)]

    def test_every_pv_face_record_states_its_power_on_the_building_and_in_the_plan(self) -> None:
        """A record without ``power_in_watt`` is ``measure.option.missing`` at the record's power, wherever it sits.

        The catalogue requires the power only on the record that names no face; HiSim refuses every
        record without it, because the records' summed power pins the simulated PV system (owner
        decisions of 2026-12-05 and 2026-12-14).
        """
        document = mockup()
        face = {"azimuth_in_degree": 180, "tilt_in_degree": 30}
        stage_zero(document)["photovoltaic_system"] = {"faces": [{**face, "used_area_in_percent": 20}]}
        document["package"]["measures"][3] = {
            "id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 4000}, {**face, "used_area_in_percent": 50}]},
        }

        assert codes_of(document) == [
            ("home_inventory.already_performed_measures.photovoltaic_system.faces[0].power_in_watt", ProblemCode.MEASURE_OPTION_MISSING.value),
            ("package.measures[3].options.faces[1].power_in_watt", ProblemCode.MEASURE_OPTION_MISSING.value),
        ]
        stage_zero(document)["photovoltaic_system"]["faces"][0]["power_in_watt"] = 3000
        document["package"]["measures"][3]["options"]["faces"][1]["power_in_watt"] = 1000
        assert codes_of(document) == []

    def test_a_planned_heat_generator_that_is_no_string_is_refused_rather_than_crashing(self) -> None:
        """``type_of_system: [{}]`` passes the wrapper schema, which admits records for any option; the check names it."""
        document = mockup()
        document["package"]["measures"][0]["options"]["type_of_system"] = [{}]

        assert codes_of(document) == [("package.measures[0].options.type_of_system", ProblemCode.TYPE_INVALID.value)]

    def test_a_record_without_a_field_every_record_states_is_refused(self) -> None:
        """A rating point states its temperature, efficiency and capacity; one stating only its temperature is refused twice."""
        document = mockup()
        document["package"]["measures"] = [
            {"id": "air_conditioners", "options": {"cooling_rating_points": [{"outdoor_temperature_in_celsius": 35}]}}
        ]

        assert codes_of(document) == [
            ("package.measures[0].options.cooling_rating_points[0].efficiency", ProblemCode.MEASURE_OPTION_MISSING.value),
            ("package.measures[0].options.cooling_rating_points[0].capacity_in_watt", ProblemCode.MEASURE_OPTION_MISSING.value),
        ]

    def test_every_problem_is_reported_at_once(self) -> None:
        """A frontend fixing one field per round trip is the slow way to learn a form is wrong."""
        document = set_at(mockup(), "home_inventory.location.country_code", "ES")
        set_at(document, "home_inventory.building_config.general.construction_year", 1600)
        document["package"]["measures"] = [{"id": "no_such_measure"}, {"id": "window_shading"}, {"id": "window_shading"}]

        assert codes_of(document) == [
            ("home_inventory.building_config.general.construction_year", ProblemCode.RANGE_EXCEEDED.value),
            ("home_inventory.location.country_code", ProblemCode.LOCATION_COUNTRY_UNSUPPORTED.value),
            ("package.measures[0].id", ProblemCode.MEASURE_UNKNOWN.value),
            ("package.measures[2].id", ProblemCode.MEASURE_DUPLICATE.value),
        ]

    def test_the_problems_document_is_the_shape_the_contract_names(self) -> None:
        """``{"problems": [{"path", "code", "message", "accepted"?}]}`` and nothing else."""
        document = mockup()
        stage_zero(document)["heating_system"]["type_of_system"] = "coal_fired_dragon"

        body = refusal_of(document).to_json()

        assert set(body) == {"problems"}
        assert set(body["problems"][0]) == {"path", "code", "message", "accepted"}
        assert json.dumps(body)

    @pytest.mark.parametrize(
        "set_point, emitters, generator, measures, path",
        [
            (28, "surface_heating", "conventional_gas_heating", [], SET_POINT_PATH),
            (28, "surface_heating", "air_source_heat_pump", [], SET_POINT_PATH),
            (28, "surface_heating", "district_heating", [], SET_POINT_PATH),
            (28, "low_temperature_radiator", "conventional_gas_heating", [], SET_POINT_PATH),
            (28, "surface_heating", "conventional_gas_heating", [HEAT_PUMP], SET_POINT_PATH),
            (28, "conventional_radiator", "conventional_gas_heating", [HEAT_PUMP, FLOOR_HEATING],
             SET_POINT_PATH),
            (28, "surface_heating", "conventional_gas_heating", [RADIATORS], SET_POINT_PATH),
            (28, "surface_heating", "conventional_gas_heating", [room_temperature(21)], SET_POINT_PATH),
            (28, "surface_heating", "electric_heating", [HEAT_PUMP], SET_POINT_PATH),
            (21, "conventional_radiator", "conventional_gas_heating", [HEAT_PUMP, FLOOR_HEATING, room_temperature(28)],
             "package.measures[2].options.heating_setpoint_in_celsius"),
            (28, "surface_heating", "conventional_gas_heating", [WARM_AIR], SET_POINT_PATH),
            (21, "low_temperature_radiator", "conventional_gas_heating", [WARM_AIR, room_temperature(28)],
             "package.measures[1].options.heating_setpoint_in_celsius"),
            (21, "surface_heating", "conventional_gas_heating", [WARM_AIR, room_temperature(28)],
             "package.measures[1].options.heating_setpoint_in_celsius"),
        ],
        ids=[
            "own floor heating, gas",
            "own floor heating, heat pump",
            "own floor heating, district heating",
            "own low-temperature radiators, simulated as floor heating",
            "kept floor heating",
            "new floor heating",
            "floor heating of the base case, replaced by radiators",
            "floor heating of the base case, set point lowered by a measure",
            "the first water circuit of an electrically heated house",
            "a measure raising the set point over new floor heating",
            "floor heating kept beside planned warm-air heating",
            "low-temperature radiators kept beside planned warm-air heating and a measure raising the set point",
            "floor heating kept beside planned warm-air heating and a measure raising the set point",
        ],
    )
    def test_a_set_point_not_below_the_emitters_design_return_is_refused(
        self, set_point: float, emitters: str, generator: str, measures: List[Dict[str, Any]], path: str
    ) -> None:
        """Floor heating returning at 28 °C cannot heat a 28 °C room, in the house as stated or after the package.

        Owner decision 2026-12-08: a request problem (exit 2), not a ValueError of the emitter law at exit 5.
        """
        document = house_heated_to(set_point, emitters, generator, measures)

        problems = codes_of(document)

        assert problems == [(path, ProblemCode.HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN.value)]
        message = refused_message(document)
        assert "the room set point of 28 °C is not below the design return of 28 °C" in message
        assert "surface_heating emitters" in message or "low_temperature_radiator emitters, simulated as surface_heating" in message

    @pytest.mark.parametrize(
        "set_point, emitters, generator, measures",
        [
            (27, "surface_heating", "conventional_gas_heating", []),
            (27, "surface_heating", "air_source_heat_pump", [room_temperature(27)]),
            (28, "conventional_radiator", "air_source_heat_pump", []),
            (28, "conventional_radiator", "conventional_gas_heating", [HEAT_PUMP]),
            (28, "surface_heating", "electric_heating", []),
            (27, "surface_heating", "conventional_gas_heating", [WARM_AIR]),
            (28, "conventional_radiator", "conventional_gas_heating", [WARM_AIR]),
        ],
        ids=[
            "floor heating at 27 °C",
            "floor heating with a measure to 27 °C",
            "radiators at 28 °C",
            "kept radiators at 28 °C",
            "floor heating stated in an electrically heated house, which runs no water circuit",
            "floor heating at 27 °C kept beside planned warm-air heating",
            "radiators at 28 °C kept beside planned warm-air heating",
        ],
    )
    def test_a_room_colder_than_the_emitters_design_return_passes(
        self, set_point: float, emitters: str, generator: str, measures: List[Dict[str, Any]]
    ) -> None:
        """Below the design return, or without a water circuit, the check says nothing."""
        problems = codes_of(house_heated_to(set_point, emitters, generator, measures))

        assert problems == []

    def test_a_non_catalogue_planned_emitter_is_left_to_its_own_check(self) -> None:
        """A planned emitter outside the catalogue is refused by the option check, not mapped back onto floor heating."""
        bogus_emitter = {"id": "heat_distribution_system", "options": {"type_of_system": "bogus_emitter"}}
        document = house_heated_to(21, "surface_heating", "conventional_gas_heating", [bogus_emitter, room_temperature(28)])

        problems = codes_of(document)

        assert problems == [
            ("package.measures[0].options.type_of_system", ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN.value)
        ]

    def test_every_generator_but_direct_electric_heating_runs_a_water_circuit(self) -> None:
        """Only the generators the check lists skip it; the twins are pinned by test_translate.py."""
        assert SemanticChecks.GENERATORS_WITHOUT_WATER_CIRCUIT == frozenset({HeatGenerator.ELECTRIC_HEATING})

    @pytest.mark.parametrize(
        "generator_value, has_water_circuit",
        [
            ("condensing_gas_heating", True),
            ("air_source_heat_pump", True),
            ("district_heating", True),
            ("electric_heating", False),
            ("electric_storage_heater", False),
            ("no_such_generator", False),
            (None, False),
        ],
    )
    def test_a_stated_generator_has_a_water_circuit_unless_it_heats_the_air(self, generator_value: Any, has_water_circuit: bool) -> None:
        """Decides whether a package without the emitter measure keeps the building's emitters with their design point."""
        assert SemanticChecks._has_water_circuit(generator_value) is has_water_circuit  # pylint: disable=protected-access

    def test_a_measure_option_is_found_with_its_path(self) -> None:
        """The first entry of the package that states the option, and None when none does."""
        measures = [HEAT_PUMP, room_temperature(24)]

        assert SemanticChecks._measure_option(  # pylint: disable=protected-access
            measures, SemanticChecks.ROOM_TEMPERATURE_MEASURE
        ) == ("package.measures[1].options.heating_setpoint_in_celsius", 24)
        assert SemanticChecks._measure_option(  # pylint: disable=protected-access
            measures, SemanticChecks.EMITTER_MEASURE
        ) is None

    def test_an_occurrence_option_is_found_with_its_path(self) -> None:
        """The building's occurrence gives its option's path and value, and None for an occurrence it leaves out or states as none."""
        occurrences = {"heat_distribution_system": {"type_of_system": "surface_heating"}, "heating_system": "none"}

        assert SemanticChecks._occurrence_option(  # pylint: disable=protected-access
            occurrences, SemanticChecks.EMITTER_MEASURE
        ) == ("home_inventory.already_performed_measures.heat_distribution_system.type_of_system", "surface_heating")
        assert SemanticChecks._occurrence_option(  # pylint: disable=protected-access
            occurrences, SemanticChecks.HEATING_MEASURE
        ) == ("home_inventory.already_performed_measures.heating_system.type_of_system", None)
        assert SemanticChecks._occurrence_option(  # pylint: disable=protected-access
            occurrences, SemanticChecks.ROOM_TEMPERATURE_MEASURE
        ) == (SET_POINT_PATH, None)

    def test_a_building_without_a_stated_set_point_is_checked_only_where_a_measure_sets_one(self) -> None:
        """The typology's set point, which a building without one runs at, is below every design return.

        A ``temperature_setpoints`` measure that sets 28 °C over floor heating is still refused, on its option.
        """
        document = house_heated_to(21, "surface_heating", "conventional_gas_heating", [])
        stage_zero(document)["temperature_setpoints"] = {}

        assert codes_of(document) == []

        document["package"]["measures"] = [room_temperature(28)]

        assert codes_of(document) == [
            ("package.measures[0].options.heating_setpoint_in_celsius", ProblemCode.HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN.value)
        ]


def emitter_plan(generator: Optional[str], emitter: str, building: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return the mockup whose package installs *emitter*, beside a planned *generator* unless it is ``None``.

    *building* overwrites occurrences of ``already_performed_measures`` first, e.g. ``{"heating_system":
    {"type_of_system": "electric_heating"}}``.
    """
    document = mockup()
    stage_zero(document).update(copy.deepcopy(building or {}))
    planned = [] if generator is None else [{"id": "heating_system", "options": {"type_of_system": generator}}]
    document["package"]["measures"] = [*planned, {"id": "heat_distribution_system", "options": {"type_of_system": emitter}}]
    return document


@pytest.mark.base
class TestTheEmittersWithoutAWaterCircuit:
    """Owner decision 2026-12-14 (bead hisim-renovisor-translator-epc.32): a plan cannot install emitters no water circuit feeds.

    Direct electric heating and storage heaters heat the room air, so new emitters beside them would be neither
    simulated nor priced. Such a plan is refused with ``heat_distribution.no_water_circuit`` at the emitter measure's
    ``type_of_system``; it used to end at exit 3.
    """

    #: The building of the third route: it already heats directly with electricity. Its hot water is an
    #: immersion heater, because the mockup's cylinder heated from space heating needs a water circuit.
    ELECTRIC_HOUSE: ClassVar[Dict[str, Any]] = {
        "heating_system": {"type_of_system": "electric_heating"},
        "hot_water_system": {"type_of_system": "electric_storage_water_heater"},
    }

    #: Every emitter value of the catalogue; each is refused, warm air included.
    EMITTERS: ClassVar[Tuple[str, ...]] = SemanticChecks.catalogue_emitters()

    @pytest.mark.parametrize("emitter", EMITTERS)
    @pytest.mark.parametrize("generator", ["electric_heating", "electric_storage_heater"])
    def test_a_planned_generator_without_a_water_circuit_refuses_the_emitter_measure(self, generator: str, emitter: str) -> None:
        """Routes 1, 2 and 4: the package installs the generator and the emitters together, on the mockup's gas house."""
        document = emitter_plan(generator, emitter)

        assert codes_of(document) == [("package.measures[1].options.type_of_system", ProblemCode.HEAT_DISTRIBUTION_NO_WATER_CIRCUIT.value)]
        message = refused_message(document)
        assert f"the heat_distribution_system measure installs {emitter} emitters, but no water circuit feeds them" in message
        assert f"the package installs {generator}" in message
        assert "replace the heating_system measure's generator with one that heats water" in message

    @pytest.mark.parametrize("building_generator", ["electric_heating", "electric_storage_heater"])
    @pytest.mark.parametrize("emitters", [{"type_of_system": "conventional_radiator"}, "none", {}], ids=["radiators", "none", "{}"])
    @pytest.mark.parametrize("emitter", EMITTERS)
    def test_the_emitter_measure_alone_in_an_electrically_heated_house_is_refused(
        self, building_generator: str, emitter: str, emitters: Any
    ) -> None:
        """Route 3: the building heats directly with electricity and the package keeps it, whatever emitters it states."""
        building = {
            **self.ELECTRIC_HOUSE,
            "heating_system": {"type_of_system": building_generator},
            "heat_distribution_system": emitters,
        }
        document = emitter_plan(None, emitter, building)

        assert codes_of(document) == [("package.measures[0].options.type_of_system", ProblemCode.HEAT_DISTRIBUTION_NO_WATER_CIRCUIT.value)]
        message = refused_message(document)
        assert f"the building states, and the package keeps, {building_generator}" in message
        assert "add a heating_system measure whose generator heats water" in message

    @pytest.mark.parametrize(
        "generator, building",
        [
            ("air_source_heat_pump", ELECTRIC_HOUSE),
            ("condensing_gas_heating", ELECTRIC_HOUSE),
            ("district_heating", ELECTRIC_HOUSE),
            (None, {}),
            ("air_source_heat_pump", {}),
        ],
        ids=[
            "a heat pump brings an electric house its first water circuit",
            "so does a boiler",
            "so does district heating",
            "the mockup's gas house keeps its boiler",
            "a heat pump replaces the gas boiler",
        ],
    )
    def test_a_generator_that_heats_water_keeps_the_emitter_measure(self, generator: Optional[str], building: Dict[str, Any]) -> None:
        """The measure stays used and priced wherever a water circuit feeds it after the package."""
        assert codes_of(emitter_plan(generator, "surface_heating", building)) == []

    def test_a_package_without_the_emitter_measure_is_not_this_checks_concern(self) -> None:
        """Bead hisim-renovisor-electric-house-no-emitters-heat-pump-a9e2 is another case: no emitter measure, a heat pump."""
        document = mockup()
        stage_zero(document).update({**copy.deepcopy(self.ELECTRIC_HOUSE), "heat_distribution_system": "none"})
        document["package"]["measures"] = [HEAT_PUMP]

        assert ProblemCode.HEAT_DISTRIBUTION_NO_WATER_CIRCUIT.value not in [code for _path, code in codes_of(document)]

    def test_a_heating_measure_without_its_type_is_left_to_its_own_check(self) -> None:
        """The generator after the package is unknown, so this check says nothing; the missing option is refused anyway."""
        document = emitter_plan(None, "conventional_radiator", self.ELECTRIC_HOUSE)
        document["package"]["measures"].insert(0, {"id": "heating_system", "options": {}})

        assert codes_of(document) == [("package.measures[0].options.type_of_system", ProblemCode.MEASURE_OPTION_MISSING.value)]

    @pytest.mark.parametrize("unknown_emitter", ["none", "conventional_radiators"])
    def test_an_unknown_emitter_value_is_left_to_its_own_check(self, unknown_emitter: str) -> None:
        """An emitter string outside the catalogue is refused by the option check alone, not a second time here."""
        document = emitter_plan("electric_heating", unknown_emitter)

        assert codes_of(document) == [("package.measures[1].options.type_of_system", ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN.value)]

    def test_the_generators_without_a_water_circuit_are_the_vocabularys_and_their_stand_ins(self) -> None:
        """The spelled tuple is :meth:`HeatGenerator.without_water_circuit` plus every stand-in written as one of them."""
        without = {generator.value for generator in HeatGenerator.without_water_circuit()}
        stand_ins = {stand_in for stand_in, written in MeasureRegistry.GENERATOR_STAND_INS.items() if written in without}

        assert set(SemanticChecks.WITHOUT_WATER_CIRCUIT) == without | stand_ins
        assert len(SemanticChecks.WITHOUT_WATER_CIRCUIT) == len(without | stand_ins)


@pytest.mark.base
class TestTheFrozenCatalogue:
    """T-CAT: the table in code equals the vendored file, or the build fails by name."""

    def test_the_frozen_table_equals_the_vendored_measures_file(self) -> None:
        """Ids, option names, access levels and value lists, all four."""
        assert_catalogue_matches()

    def test_a_catalogue_that_drifted_fails_by_name(self, tmp_path: Path) -> None:
        """The check is the whole reason the table is frozen rather than read at request time."""
        import yaml

        catalogue = copy.deepcopy(ContractFiles.measures())
        catalogue["measures"].append({"id": "a_new_measure", "options": []})
        path = tmp_path / "measures.yaml"
        path.write_text(yaml.safe_dump(catalogue), encoding="utf-8")

        with pytest.raises(AssertionError) as raised:
            assert_catalogue_matches(path)
        assert "a_new_measure" in str(raised.value)

    def test_only_a_material_option_may_leave_its_value_type_out(self, tmp_path: Path) -> None:
        """The catalogue writes no ``value_type`` for ``material``; anywhere else that is drift.

        Reading an absent type as a material everywhere would let a catalogue that lost the key on
        ``thickness_in_mm`` pass T-CAT, so the tolerance is tied to the option's name. Both halves
        are asserted: a ``material`` option without a type reads as a material (and the vendored
        file, whose material options all lack the key, matches), and any other option without a
        type reads as missing -- which an implementation ignoring the name would get wrong.
        """
        import yaml

        catalogue = copy.deepcopy(ContractFiles.measures())
        materials = [
            option
            for entry in catalogue["measures"]
            for option in entry.get("options") or []
            if option["name"] == CatalogueTable.MATERIAL
        ]
        assert materials and all("value_type" not in option for option in materials)
        assert_catalogue_matches()
        assert _declared_value_type({"name": CatalogueTable.MATERIAL}) == ValueType.MATERIAL.value
        assert _declared_value_type({"name": "thickness_in_mm"}) == "<missing>"

        external = next(entry for entry in catalogue["measures"] if entry["id"] == "external_insulation")
        thickness = next(option for option in external["options"] if option["name"] == "thickness_in_mm")
        del thickness["value_type"]
        path = tmp_path / "measures.yaml"
        path.write_text(yaml.safe_dump(catalogue), encoding="utf-8")

        with pytest.raises(AssertionError) as raised:
            assert_catalogue_matches(path)
        assert "external_insulation" in str(raised.value)

    def test_a_material_typed_option_must_be_named_material(self) -> None:
        """The code tells a material option by its type and the catalogue by its name.

        T-CAT therefore refuses a frozen table that types an option of any other name as a
        material, so the two ways of telling cannot drift apart.
        """
        table = dict(CatalogueTable.BY_ID)
        table["external_insulation"] = (
            OptionSpec("insulant", AccessLevel.ADVANCED, ValueType.MATERIAL, None),
            *table["external_insulation"][1:],
        )

        with pytest.raises(AssertionError) as raised:
            assert_catalogue_matches(frozen_table=table)
        assert "external_insulation.insulant" in str(raised.value)

    @pytest.mark.parametrize(
        "pair",
        [
            SemanticChecks.ROOM_TEMPERATURE_MEASURE,
            SemanticChecks.EMITTER_MEASURE,
            SemanticChecks.HEATING_MEASURE,
        ],
    )
    def test_the_measure_option_pairs_the_checks_name_are_in_the_table(self, pair: Tuple[str, str]) -> None:
        """A renamed option, like ``heating_setpoint_in_celsius`` in contract 12da9bb, fails here."""
        assert CatalogueTable.option(*pair) is not None

    def test_every_catalogue_id_has_options_of_the_three_access_levels_only(self) -> None:
        """``basic``, ``advanced`` and ``expert`` are the whole vocabulary since contract a2dc2f4; a fourth would be silent."""
        assert {level.value for level in AccessLevel} == {"basic", "advanced", "expert"}
        for measure_id in CatalogueTable.ids():
            for option in CatalogueTable.options_of(measure_id):
                assert option.access_level in tuple(AccessLevel)
                assert option.value_type in tuple(ValueType)

    def test_every_option_the_translator_requires_is_one_the_catalogue_declares(self) -> None:
        """A renamed option in ``REQUIRED_BY_THE_TRANSLATOR`` would require nothing, silently.

        The access level says nothing about it: since contract a2dc2f4 an insulation's ``material`` and a
        window's ``low_emissivity_coating`` are ``advanced`` options the translator still needs.
        """
        for measure_id, names in CatalogueTable.REQUIRED_BY_THE_TRANSLATOR.items():
            for name in names:
                assert CatalogueTable.option(measure_id, name) is not None, (measure_id, name)

    def test_the_required_options_are_the_catalogues_and_the_translators(self) -> None:
        """Example values: the generator's type is required by the catalogue, a window's panes by the translator."""
        assert CatalogueTable.required("heating_system") == ("type_of_system",)
        assert CatalogueTable.required("windows") == ("glazing_panes", "frame_material", "low_emissivity_coating")
        assert not CatalogueTable.required("temperature_setpoints")
        assert not CatalogueTable.required("solar_thermal_system")
        assert CatalogueTable.required("cavity_wall_insulation") == ("material",)
        assert not CatalogueTable.required("chimney_removal")


@pytest.mark.base
class TestTheContentHash:
    """The file name is the content, so two identical requests are one file."""

    def test_key_order_does_not_change_the_hash(self) -> None:
        """The canonical body sorts keys recursively, so formatting cannot split one job in two."""
        first = Request.parse(mockup())
        reordered = json.loads(json.dumps(mockup(), sort_keys=True))
        second = Request.parse(reordered)

        assert first.content_hash() == second.content_hash()

    def test_a_different_house_is_a_different_hash(self) -> None:
        """One changed number is one different calculation."""
        first = Request.parse(mockup())
        other = set_at(mockup(), "home_inventory.building_config.general.conditioned_floor_area_in_m2", 141)

        assert Request.parse(other).content_hash() != first.content_hash()

    def test_the_hash_is_sixteen_hexadecimal_characters(self) -> None:
        """The first 16 hex of the SHA-256, which is what the backend's job id is built from."""
        content_hash = Request.parse(mockup()).content_hash()

        assert len(content_hash) == 16
        assert all(character in "0123456789abcdef" for character in content_hash)
        assert Request.hash_of(mockup()) == content_hash


@pytest.mark.base
class TestTheMeasurePriceBand:
    """T-VAL: a ``package.measures[i].cost`` block that is not a price band is a request problem.

    The frontend copies two prices out of the contract's material table into a measure: euro per
    square metre, or euro per kWp for the array. An inverted band raises out of the middle of a
    translation and a negative one prices a renovation that pays the owner, so both are refused
    before anything is translated, with exit 2 and a ``problems.json``. The schema refuses a negative
    price on its own; the semantic checks are driven directly here so their half is proved too.
    """

    #: A source string of the form the request schema requires.
    SOURCE: ClassVar[str] = "materials.yaml measure_costs IE, External Wall Insulation / EPS boards"

    @classmethod
    def _with_cost(cls, block: Dict[str, Any], index: int = 2) -> Dict[str, Any]:
        """The mockup with one price block on one of its measures, the facade insulation by default."""
        document = mockup()
        document["package"]["measures"][index]["cost"] = dict(block, source=cls.SOURCE)
        return document

    def test_a_valid_band_is_accepted(self) -> None:
        """The ordinary case: a cheap end, an expensive end, and nothing to say about them."""
        assert codes_of(self._with_cost({"min_in_euro_per_m2": 100.0, "max_in_euro_per_m2": 200.0})) == []
        assert codes_of(self._with_cost({"min_in_euro_per_kwp": 1000.0, "max_in_euro_per_kwp": 1500.0}, index=3)) == []

    @pytest.mark.parametrize(
        "block, index, unit",
        [
            ({"min_in_euro_per_m2": 200.0, "max_in_euro_per_m2": 100.0}, 2, "euro per square metre"),
            ({"min_in_euro_per_kwp": 1500.0, "max_in_euro_per_kwp": 1000.0}, 3, "euro per kWp"),
        ],
        ids=["per square metre", "per kWp"],
    )
    def test_a_band_whose_cheap_end_is_above_its_expensive_end_is_refused(self, block: Dict[str, Any], index: int, unit: str) -> None:
        """``UncertainValue`` refuses it mid-translation; the request says so first, in either pair."""
        [problem] = refusal_of(self._with_cost(block, index)).problems

        assert (problem.path, problem.code) == (f"package.measures[{index}].cost", ProblemCode.MEASURE_COST_BAND_INVALID)
        assert "cheap end" in problem.message and unit in problem.message

    @pytest.mark.parametrize(
        "block",
        [{"min_in_euro_per_m2": -10.0, "max_in_euro_per_m2": 200.0}, {"min_in_euro_per_m2": 100.0, "max_in_euro_per_m2": -200.0}],
        ids=["negative minimum", "negative maximum"],
    )
    def test_a_negative_price_is_refused(self, block: Dict[str, Any]) -> None:
        """A renovation that pays the owner per square metre is not a price band; the schema and the check both say so."""
        document = self._with_cost(block)
        problems = SemanticChecks.of(document)

        assert [problem.code for problem in problems] == [ProblemCode.MEASURE_COST_BAND_INVALID]
        assert "negative" in problems[0].message
        assert [code for _path, code in codes_of(document)] == [ProblemCode.RANGE_EXCEEDED.value]

    @pytest.mark.parametrize("price", [float("inf"), 10**400], ids=["infinity", "400 digits"])
    def test_a_non_finite_price_is_refused(self, price: Any) -> None:
        """``inf`` survives JSON in Python and would make every total infinite; a 400-digit integer is no float either."""
        problems = SemanticChecks.of(self._with_cost({"min_in_euro_per_m2": 0.0, "max_in_euro_per_m2": price}))

        assert [problem.code for problem in problems] == [ProblemCode.MEASURE_COST_BAND_INVALID]
        assert "finite" in problems[0].message

    def test_every_bad_band_is_reported_at_once(self) -> None:
        """A frontend fixing one measure per round trip is the slow way to fix a form."""
        document = self._with_cost({"min_in_euro_per_m2": 5.0, "max_in_euro_per_m2": 1.0}, index=0)
        document["package"]["measures"][1]["cost"] = {"min_in_euro_per_m2": 3.0, "max_in_euro_per_m2": 1.0, "source": self.SOURCE}

        assert codes_of(document) == [
            ("package.measures[0].cost", ProblemCode.MEASURE_COST_BAND_INVALID.value),
            ("package.measures[1].cost", ProblemCode.MEASURE_COST_BAND_INVALID.value),
        ]

    def test_a_band_fault_names_the_first_thing_wrong(self) -> None:
        """Not finite before negative before inverted; a sound band has no fault."""
        # pylint: disable=protected-access
        assert SemanticChecks._band_fault(1.0, 2.0) is None
        assert SemanticChecks._band_fault(2.0, 2.0) is None
        assert "finite" in str(SemanticChecks._band_fault(-1.0, float("nan")))
        assert "negative" in str(SemanticChecks._band_fault(-1.0, -2.0))
        assert "cheap end" in str(SemanticChecks._band_fault(3.0, 2.0))

    def test_a_cost_block_without_its_source_is_refused(self) -> None:
        """The band without its provenance is a number nobody can trace, so the block is whole."""
        document = mockup()
        del document["package"]["measures"][2]["cost"]["source"]

        assert codes_of(document) == [("package.measures[2].cost.source", ProblemCode.REQUIRED_MISSING.value)]

    def test_the_two_sides_spell_the_block_the_same_way(self) -> None:
        """The check and the reader of the block are in two modules and must agree on three keys."""
        assert SemanticChecks.COST_KEY == EconomicContextBuilder.COST_KEY
        assert SemanticChecks.COST_MINIMUM_KEY == EconomicContextBuilder.COST_MINIMUM_KEY
        assert SemanticChecks.COST_MAXIMUM_KEY == EconomicContextBuilder.COST_MAXIMUM_KEY


@pytest.mark.base
class TestTheInstallationYearsAndTheApplicant:
    """The economics-only leaves: the stated installation years and the ``applicant`` block."""

    @pytest.mark.parametrize(
        "path, occurrence",
        [
            ("home_inventory.already_performed_measures.heating_system.installation_year", None),
            ("home_inventory.building_config.envelope_details.roof.installation_year", None),
            ("home_inventory.building_config.envelope_details.facade.installation_year", None),
            ("home_inventory.building_config.envelope_details.floor.installation_year", None),
            ("home_inventory.already_performed_measures.windows.installation_year", None),
            ("home_inventory.already_performed_measures.external_doors.installation_year", None),
            ("home_inventory.already_performed_measures.battery_system.installation_year", ("battery_system", {"capacity_in_kwh": 8})),
        ],
    )
    def test_an_installation_year_is_accepted_on_every_dated_block(self, path: str, occurrence: Optional[Tuple[str, Dict[str, Any]]]) -> None:
        """The heat generator, the five envelope elements and the devices; the register reads them all."""
        document = mockup()
        if occurrence is not None:
            stage_zero(document)[occurrence[0]] = dict(occurrence[1])

        assert codes_of(set_at(document, path, 2003)) == []

    def test_an_installation_year_is_accepted_on_every_face_record(self) -> None:
        """Each PV and collector face record states its own year (contract a2dc2f4); the oldest dates the asset."""
        document = mockup()
        stage_zero(document)["photovoltaic_system"] = {
            "faces": [
                {"power_in_watt": 3000, "installation_year": 2010},
                {"power_in_watt": 1000, "azimuth_in_degree": 180, "tilt_in_degree": 30, "installation_year": 2020},
            ]
        }
        stage_zero(document)["solar_thermal_system"] = {
            "supplies": "dhw_only", "faces": [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 5, "installation_year": 2003}],
        }

        assert codes_of(document) == []

    @pytest.mark.parametrize("year", [2003.5, "2003"])
    def test_an_installation_year_that_is_no_integer_is_a_type_fault(self, year: Any) -> None:
        """An integer, or nothing: a fraction or a string is refused by the inventory's own schema."""
        document = mockup()
        stage_zero(document)["heating_system"]["installation_year"] = year

        assert codes_of(document) == [("home_inventory.already_performed_measures.heating_system.installation_year", ProblemCode.TYPE_INVALID.value)]

    def test_an_applicant_block_validates_with_every_key_but_main_residence_optional(self) -> None:
        """The block stating main_residence alone is the otherwise undetermined questionnaire, and it is legal."""
        document = mockup()
        document["applicant"] = {"main_residence": False}

        assert not codes_of(document)

        document["applicant"] = {
            "role": "landlord",
            "receives_means_tested_benefit": True,
            "first_time_buyer": False,
            "managed_full_retrofit": True,
            "taxable_household_income_in_euro": 61000.0,
            "household_size": 4,
            "main_residence": True,
        }

        assert not codes_of(document)

    def test_a_request_without_an_applicant_block_is_refused_by_name(self) -> None:
        """hisim-snt9 (renovisorissues !19): the block is required, and the problem says why."""
        document = mockup()
        del document["applicant"]

        (problem,) = refusal_of(document).problems
        assert (problem.path, problem.code) == ("applicant", ProblemCode.REQUIRED_MISSING)
        assert "main residence" in problem.message

    def test_an_applicant_block_without_main_residence_is_refused_by_name(self) -> None:
        """hisim-snt9: several bonuses depend on the answer, so the request is refused rather than priced on a guess."""
        document = mockup()
        document["applicant"] = {"role": "owner_occupier", "household_size": 2}

        (problem,) = refusal_of(document).problems
        assert (problem.path, problem.code) == ("applicant.main_residence", ProblemCode.REQUIRED_MISSING)
        assert "subsidy bonuses" in problem.message

    def test_an_applicant_role_outside_the_vocabulary_is_refused(self) -> None:
        """Four roles; the engine's catalogue conditions name no fifth."""
        document = mockup()
        document["applicant"] = {"role": "housing_cooperative", "main_residence": True}

        assert codes_of(document) == [("applicant.role", ProblemCode.ENUM_UNKNOWN.value)]

    def test_a_negative_household_income_is_refused(self) -> None:
        """An income below zero is a form error, not a poor applicant."""
        document = mockup()
        document["applicant"] = {"taxable_household_income_in_euro": -1, "main_residence": True}

        assert codes_of(document) == [("applicant.taxable_household_income_in_euro", ProblemCode.RANGE_EXCEEDED.value)]

    def test_an_applicant_block_answers_no_house_leaf(self) -> None:
        """The block sits beside the inventory, so an inventory key inside it is refused at it."""
        document = mockup()
        document["applicant"] = {"construction_year": 1975, "main_residence": True}

        assert codes_of(document) == [("applicant.construction_year", ProblemCode.KEY_UNKNOWN.value)]


#: The mockup's one roof face, which its package's PV record names (contract a2dc2f4).
SOUTH = {"azimuth_in_degree": 180, "tilt_in_degree": 30}


@pytest.mark.base
class TestTheFaceRecords:
    """The face records of the PV system and the collector against the roof's faces (contract a2dc2f4, :class:`FaceRecords`)."""

    def test_a_record_names_a_face_only_by_both_its_azimuth_and_its_tilt(self) -> None:
        """``face_of`` gives the pair as floats, and ``None`` for a record naming no face or half of one."""
        assert FaceRecords.face_of({"azimuth_in_degree": 180, "tilt_in_degree": 30, "power_in_watt": 1}) == (180.0, 30.0)
        assert FaceRecords.face_of({"power_in_watt": 2400}) is None
        assert FaceRecords.face_of({"azimuth_in_degree": 180}) is None
        assert FaceRecords.face_of({"azimuth_in_degree": True, "tilt_in_degree": 30}) is None

    def test_the_roof_faces_are_the_listed_objects_and_none_where_the_roof_lists_none(self) -> None:
        """An inventory without ``roof.faces`` has no faces; an entry that is no object is skipped."""
        inventory = mockup()["home_inventory"]
        assert FaceRecords.roof_faces(inventory) == [{**SOUTH, "area_in_m2": 76.0}]
        del inventory["building_config"]["envelope_details"]["roof"]["faces"]
        assert FaceRecords.roof_faces(inventory) == []
        inventory["building_config"]["envelope_details"]["roof"]["faces"] = ["not a face", SOUTH]
        assert FaceRecords.roof_faces(inventory) == [SOUTH]

    def test_a_record_finds_its_face_whatever_the_number_type(self) -> None:
        """``180`` and ``180.0`` are one azimuth; a record naming no face, or an unlisted one, finds none."""
        faces = [{"azimuth_in_degree": 90, "tilt_in_degree": 30}, SOUTH]
        assert FaceRecords.find(faces, {"azimuth_in_degree": 180.0, "tilt_in_degree": 30}) == 1
        assert FaceRecords.find(faces, {"azimuth_in_degree": 270, "tilt_in_degree": 30}) is None
        assert FaceRecords.find(faces, {"power_in_watt": 2400}) is None

    def test_two_roof_faces_facing_one_way_are_a_contradiction_at_the_later_one(self) -> None:
        """Surfaces facing the same way are one face (the contract); the record naming it would be ambiguous."""
        document = mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"].append({**SOUTH, "area_in_m2": 10.0})

        assert codes_of(document) == [("home_inventory.building_config.envelope_details.roof.faces[1]", ProblemCode.INVENTORY_CONTRADICTION.value)]
        assert FaceRecords.duplicate_faces(document["home_inventory"])[0].message.endswith("(beside home_inventory.building_config.envelope_details.roof.faces[0])")

    def test_a_record_naming_half_a_face_misses_the_other_half(self) -> None:
        """An azimuth without a tilt is ``measure.option.missing`` at the tilt, on the building and in the plan."""
        document = mockup()
        stage_zero(document)["photovoltaic_system"] = {"faces": [{"power_in_watt": 3000, "tilt_in_degree": 30}]}
        document["package"]["measures"][3]["options"]["faces"] = [{"power_in_watt": 3000, "azimuth_in_degree": 180}]

        assert codes_of(document) == [
            ("home_inventory.already_performed_measures.photovoltaic_system.faces[0].azimuth_in_degree", ProblemCode.MEASURE_OPTION_MISSING.value),
            ("package.measures[3].options.faces[0].tilt_in_degree", ProblemCode.MEASURE_OPTION_MISSING.value),
        ]

    def test_a_record_naming_a_face_the_roof_does_not_list_contradicts_the_roof(self) -> None:
        """The face is the one the orientation and a collector's area are looked up in, so it must exist."""
        document = mockup()
        east = {"azimuth_in_degree": 90, "tilt_in_degree": 30}
        stage_zero(document)["solar_thermal_system"] = {"faces": [{**east, "used_area_in_percent": 10}]}
        document["package"]["measures"][3]["options"]["faces"] = [{**east, "power_in_watt": 3000}]

        assert codes_of(document) == [
            ("home_inventory.already_performed_measures.solar_thermal_system.faces[0]", ProblemCode.INVENTORY_CONTRADICTION.value),
            ("package.measures[3].options.faces[0]", ProblemCode.INVENTORY_CONTRADICTION.value),
        ]

    def test_a_collectors_share_needs_a_face_that_has_an_area(self) -> None:
        """A collector's area is its share of the face: a share naming no face, or of a face of 0 m², is refused."""
        document = mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"][0]["area_in_m2"] = 0
        document["package"]["measures"] = [
            {"id": "solar_thermal_system", "options": {"faces": [{**SOUTH, "used_area_in_percent": 10}, {"used_area_in_percent": 5, "power_in_watt": 2000}]}},
        ]

        assert codes_of(document) == [
            ("package.measures[0].options.faces[0].used_area_in_percent", ProblemCode.INVENTORY_CONTRADICTION.value),
            ("package.measures[0].options.faces[1].azimuth_in_degree", ProblemCode.MEASURE_OPTION_MISSING.value),
        ]

    def test_a_pv_records_share_is_left_to_the_backend(self) -> None:
        """A PV record's share has no target, so neither a share without a face nor one of a 0 m² face is HiSim's to refuse."""
        document = mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"][0]["area_in_m2"] = 0
        document["package"]["measures"][3]["options"]["faces"] = [
            {**SOUTH, "used_area_in_percent": 10, "power_in_watt": 3000},
            {"used_area_in_percent": 5, "power_in_watt": 1000},
        ]

        assert codes_of(document) == []

    @pytest.mark.parametrize("where", ["building", "plan"])
    def test_a_photovoltaic_installation_whose_records_sum_past_the_array_range_is_refused(self, where: str) -> None:
        """Each record's bound is legal, but the translator sums them into one PV array: 60 + 60 kW exceeds 100 kW."""
        faces = [{**SOUTH, "power_in_watt": 60000}, {**SOUTH, "power_in_watt": 60000}]
        document = mockup()
        if where == "building":
            stage_zero(document)["photovoltaic_system"] = {"faces": faces}
            path = "home_inventory.already_performed_measures.photovoltaic_system.faces"
        else:
            document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {"faces": faces}}
            path = "package.measures[3].options.faces"

        assert codes_of(document) == [(path, ProblemCode.RANGE_EXCEEDED.value)]

    @pytest.mark.parametrize("where", ["building", "plan"])
    def test_a_photovoltaic_installation_whose_records_sum_to_the_array_maximum_is_accepted(self, where: str) -> None:
        """Two legal records whose powers sum to the array's 100 kW top are one valid PV system."""
        faces = [{**SOUTH, "power_in_watt": 50000}, {**SOUTH, "power_in_watt": 50000}]
        document = mockup()
        if where == "building":
            stage_zero(document)["photovoltaic_system"] = {"faces": faces}
        else:
            document["package"]["measures"][3] = {"id": "photovoltaic_system", "options": {"faces": faces}}

        assert codes_of(document) == []

    @pytest.mark.parametrize("where", ["building", "plan"])
    def test_a_collectors_derived_area_outside_its_assembly_range_is_refused(self, where: str) -> None:
        """A face of 400 m2 at 100 % would write a 400 m2 collector, past the assembly's 100 m2 maximum."""
        document = mockup()
        document["home_inventory"]["building_config"]["envelope_details"]["roof"]["faces"][0]["area_in_m2"] = 400.0
        faces = [{**SOUTH, "used_area_in_percent": 100}]
        if where == "building":
            stage_zero(document)["solar_thermal_system"] = {"supplies": "dhw_only", "faces": faces}
            path = "home_inventory.already_performed_measures.solar_thermal_system.faces"
        else:
            document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only", "faces": faces}}]
            path = "package.measures[0].options.faces"

        assert codes_of(document) == [(path, ProblemCode.RANGE_EXCEEDED.value)]

    def test_a_collectors_derived_area_inside_its_assembly_range_is_accepted(self) -> None:
        """The contract's smallest share on the mockup's 76 m2 face derives 0.076 m2, inside the assembly's floor."""
        document = mockup()
        document["package"]["measures"] = [
            {"id": "solar_thermal_system", "options": {"supplies": "dhw_only", "faces": [{**SOUTH, "used_area_in_percent": 0.1}]}},
        ]

        assert codes_of(document) == []

    def test_the_problems_of_records_that_are_no_list_are_left_to_the_type_checks(self) -> None:
        """``problems`` reads a list of objects; anything else is refused by the schema or by the option checks."""
        inventory = mockup()["home_inventory"]
        assert not FaceRecords.problems(inventory, "photovoltaic_system", "not a list", "x.faces")
        assert not FaceRecords.problems(inventory, "photovoltaic_system", ["not a record"], "x.faces")


@pytest.mark.base
class TestIntegersWithoutADecimalPoint:
    """Contract a2dc2f4: a value of ``type: integer`` is written ``2``, never ``2.0``; the P1 engine refuses the float, and so does HiSim."""

    def test_an_integer_is_a_json_integer_and_no_boolean(self) -> None:
        """``is_integer`` is the rule both validators type ``integer`` with."""
        assert SchemaProblems.is_integer(2) and SchemaProblems.is_integer(0)
        assert not SchemaProblems.is_integer(2.0)
        assert not SchemaProblems.is_integer(True)
        assert not SchemaProblems.is_integer("2")

    def test_the_validator_class_refuses_an_integral_float_where_an_integer_is_typed(self) -> None:
        """Draft 2020-12 would accept ``2.0`` as an integer; the class HiSim validates with does not."""
        validator = SchemaProblems.validator_class()({"type": ["integer", "null"]})
        assert [error.validator for error in validator.iter_errors(2.0)] == ["type"]
        assert not list(validator.iter_errors(2)) and not list(validator.iter_errors(None))
        assert not list(SchemaProblems.validator_class()({"type": "number"}).iter_errors(2.0))

    def test_an_integer_written_with_a_decimal_point_is_named_so(self) -> None:
        """``_integer_with_decimal_point`` picks the type errors whose message says why."""
        assert SchemaProblems._integer_with_decimal_point(2.0, ["integer", "null"])  # pylint: disable=protected-access
        assert SchemaProblems._integer_with_decimal_point(1975.0, "integer")  # pylint: disable=protected-access
        assert not SchemaProblems._integer_with_decimal_point(2.5, "integer")  # pylint: disable=protected-access
        assert not SchemaProblems._integer_with_decimal_point(2.0, "string")  # pylint: disable=protected-access

    def test_the_inventorys_integers_written_as_floats_are_refused(self) -> None:
        """A year, a count and a record's power: each is ``type.invalid`` with the contract's reason in the message."""
        document = mockup()
        document["home_inventory"]["occupancy_config"]["residents_count"] = 3.0
        stage_zero(document)["heating_system"]["installation_year"] = 2008.0
        stage_zero(document)["photovoltaic_system"] = {"faces": [{"power_in_watt": 3000.0}]}

        problems = refusal_of(document).problems
        assert [(problem.path, problem.code) for problem in problems] == [
            ("home_inventory.already_performed_measures.heating_system.installation_year", ProblemCode.TYPE_INVALID),
            ("home_inventory.already_performed_measures.photovoltaic_system.faces[0].power_in_watt", ProblemCode.TYPE_INVALID),
            ("home_inventory.occupancy_config.residents_count", ProblemCode.TYPE_INVALID),
        ]
        assert all(problem.message.endswith(SchemaProblems.DECIMAL_POINT_REASON) for problem in problems)

    def test_a_package_integer_written_as_a_float_is_refused(self) -> None:
        """A planned layer's thickness of ``120.0`` is ``type.invalid``, a number option's ``20.0`` is not."""
        document = mockup()
        document["package"]["measures"][2]["options"]["thickness_in_mm"] = 120.0
        document["package"]["measures"].append({"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": 20.0}})

        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == ("package.measures[2].options.thickness_in_mm", ProblemCode.TYPE_INVALID)
        assert problem.message.endswith(SchemaProblems.DECIMAL_POINT_REASON)


@pytest.mark.base
class TestNobodyLivesThere:
    """Contract a2dc2f4 admits ``residents_count: 0``; HiSim simulates an occupied dwelling and refuses it."""

    def test_zero_residents_pass_the_contracts_schema_and_hit_hisims_bound(self) -> None:
        """The inventory schema accepts 0, so the refusal is HiSim's ``range.exceeded``, which the capability document publishes as the minimum 1."""
        document = mockup()
        document["home_inventory"]["occupancy_config"]["residents_count"] = 0

        assert not InventorySchema.problems(document["home_inventory"])
        [problem] = refusal_of(document).problems
        assert (problem.path, problem.code) == (InventoryPaths.RESIDENTS, ProblemCode.RANGE_EXCEEDED)
        assert "occupied dwelling" in problem.message
        bound = Bounds.of_path(InventoryPaths.RESIDENTS)
        assert bound is not None and bound.published() == {"minimum": 1, "maximum": 12}

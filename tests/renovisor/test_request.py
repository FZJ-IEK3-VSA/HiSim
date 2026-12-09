"""T-SCHEMA, T-VAL and T-CAT: what a valid calculation request is, and how it is refused.

Three things are proved here. **T-SCHEMA**: the vendored mockup validates against the vendored
schema, and a generated corpus of one-key mutations of it -- each key deleted, each enum swapped
for a wrong value, each number pushed past each bound, an unknown key added at each object -- is
refused with the expected code at the expected path. The frontend side's spec expected a
pydantic mirror and a test proving the mirror agrees with the schema; validating against the
schema itself leaves nothing to prove, so the corpus is what the test became.

**T-VAL**: every code of §7 of the contract has a request producing it, all problems are
reported at once, and ``validate`` and ``run`` agree. **T-CAT**: the frozen catalogue table in
:mod:`hisim.renovisor.request` equals the vendored ``measures.yaml``.
"""

import copy
import json
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from hisim.renovisor.capabilities import _declared_value_type, assert_catalogue_matches
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import EconomicContextBuilder
from hisim.renovisor.request import (
    AccessLevel,
    CatalogueTable,
    OptionSpec,
    ProblemCode,
    Request,
    RequestError,
    SemanticChecks,
    ValueType,
)
from hisim.renovisor.vocabulary import HeatGenerator


def mockup() -> Dict[str, Any]:
    """Return a fresh copy of the vendored mockup."""
    return copy.deepcopy(ContractFiles.request_mockup())


def codes_of(document: Any) -> List[Tuple[str, str]]:
    """Return ``(path, code)`` for every problem of one document, or an empty list when valid."""
    try:
        Request.parse(document)
    except RequestError as error:
        return [(problem.path, problem.code.value) for problem in error.problems]
    return []


#: The package entries the set-point checks combine.
HEAT_PUMP: Dict[str, Any] = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}
FLOOR_HEATING: Dict[str, Any] = {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}}
RADIATORS: Dict[str, Any] = {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator"}}


def room_temperature(set_point: float) -> Dict[str, Any]:
    """Return a ``temperature_setpoints`` entry to *set_point*, in °C."""
    return {"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": set_point}}


def house_heated_to(set_point: float, emitters: str, generator: str, measures: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the mockup with the given set point, emitters, generator and package."""
    document = mockup()
    document["house"]["building"]["set_heating_temperature_in_celsius"] = set_point
    document["house"]["heat_distribution"] = {"type_of_system": emitters}
    document["house"]["heating"] = {"type_of_system": generator}
    document["measures"] = copy.deepcopy(measures)
    return document


def refused_message(document: Any) -> str:
    """Return the message of the one problem of a refused document."""
    with pytest.raises(RequestError) as caught:
        Request.parse(document)
    (problem,) = caught.value.problems
    return problem.message


def objects_of(document: Any, prefix: str = "") -> Iterator[Tuple[str, Dict[str, Any]]]:
    """Yield every object of a document with its dotted path, for the mutation corpus."""
    if isinstance(document, dict):
        yield prefix, document
        for key, value in document.items():
            yield from objects_of(value, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(document, list):
        for index, item in enumerate(document):
            yield from objects_of(item, f"{prefix}[{index}]")


@pytest.mark.base
class TestTheSchemaIsTheTruth:
    """T-SCHEMA: the mockup validates, and one-key mutations of it do not."""

    def test_the_vendored_mockup_is_a_valid_request(self) -> None:
        """The one example both sides of the contract point at has to be one."""
        request = Request.parse(mockup())

        assert request.schema_version == 1
        assert request.country.value == "IE"
        assert len(request.measures) == 5

    def test_deleting_any_required_key_is_refused_by_name(self) -> None:
        """Every required leaf of the mockup, removed one at a time, is ``required.missing``."""
        required = [
            ("house.building", "building_type"),
            ("house.building", "construction_year"),
            ("house.building", "absolute_conditioned_floor_area_in_m2"),
            ("house.building", "set_heating_temperature_in_celsius"),
            ("house.occupancy", "number_of_residents"),
            ("house.heating", "type_of_system"),
            ("house.heat_distribution", "type_of_system"),
        ]
        for parent, key in required:
            document = mockup()
            node: Any = document
            for part in parent.split("."):
                node = node[part]
            del node[key]

            problems = codes_of(document)

            assert (f"{parent}.{key}", ProblemCode.REQUIRED_MISSING.value) in problems

    def test_an_unknown_key_at_any_object_is_refused_at_that_object(self) -> None:
        """``additionalProperties: false`` throughout; the path names the key, not its parent."""
        for path, _ in objects_of(mockup()):
            if path.startswith("measures"):
                continue  # a measure's options are an open map by design
            document = mockup()
            node: Any = document
            for part in [item for item in path.split(".") if item]:
                node = node[part]
            node["nonsense_key"] = 1

            problems = codes_of(document)

            expected = f"{path}.nonsense_key" if path else "nonsense_key"
            assert (expected, ProblemCode.KEY_UNKNOWN.value) in problems, path

    @pytest.mark.parametrize(
        "path, value",
        [
            ("house.heating.type_of_system", "coal_fired_dragon"),
            ("house.heat_distribution.type_of_system", "steel_panel_radiators"),
            ("house.building.building_type", "castle"),
            ("house.building.roof.shape", "domed"),
        ],
    )
    def test_an_unknown_enum_value_is_refused_with_the_accepted_list(
        self, path: str, value: str
    ) -> None:
        """A frontend that sends a stale vocabulary is told which words this build knows."""
        document = mockup()
        node: Any = document
        parts = path.split(".")
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value

        try:
            Request.parse(document)
            raise AssertionError("expected a refusal")
        except RequestError as error:
            problem = next(item for item in error.problems if item.path == path)
            assert problem.code is ProblemCode.ENUM_UNKNOWN
            assert problem.accepted

    @pytest.mark.parametrize(
        "path, value",
        [
            ("house.building.construction_year", 1600),
            ("house.building.construction_year", 2200),
            ("house.building.set_heating_temperature_in_celsius", 11),
            ("house.building.set_heating_temperature_in_celsius", 29),
            ("house.building.absolute_conditioned_floor_area_in_m2", 0),
            ("house.building.facade.u_value_in_watt_per_m2_per_kelvin", 11),
            ("house.occupancy.number_of_residents", 13),
        ],
    )
    def test_a_number_past_a_bound_is_refused_at_that_bound(self, path: str, value: Any) -> None:
        """Every ``minimum``/``maximum`` of the schema is a refusal, not a clamp."""
        document = mockup()
        node: Any = document
        parts = path.split(".")
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value

        assert (path, ProblemCode.RANGE_EXCEEDED.value) in codes_of(document)

    def test_a_wrong_type_is_refused_as_a_type(self) -> None:
        """A string where a number belongs is a type fault, not an out-of-range number."""
        document = mockup()
        document["house"]["building"]["construction_year"] = "nineteen seventy five"

        assert (
            "house.building.construction_year",
            ProblemCode.TYPE_INVALID.value,
        ) in codes_of(document)

    def test_an_unsupported_schema_version_is_named_as_such(self) -> None:
        """The release implements one version, and says which when it is handed another."""
        document = mockup()
        document["schema_version"] = 2

        assert ("schema_version", ProblemCode.SCHEMA_VERSION_UNSUPPORTED.value) in codes_of(document)

    def test_a_battery_sized_two_ways_at_once_violates_its_choice(self) -> None:
        """``battery`` is sized by exactly one of capacity and days_to_cover, never both."""
        document = mockup()
        document["house"]["battery"] = {"custom_battery_capacity_generic_in_kilowatt_hour": 8, "days_to_cover": 2}

        assert ("house.battery", ProblemCode.ONEOF_VIOLATED.value) in codes_of(document)

    def test_an_array_may_state_its_power_and_its_roof_share_together(self) -> None:
        """§3.13 since 2026-09-25: at least one of the two, and both are allowed."""
        document = mockup()
        document["house"]["pv_system"] = {"power_in_watt": 4000, "size_in_percent_of_roof_area": 60}

        assert not codes_of(document)

    def test_an_array_with_neither_power_nor_share_names_both_in_its_choice(self) -> None:
        """A failed ``anyOf`` of bare ``required`` branches is ``oneof.violated``, naming the fields (hisim-wevr)."""
        document = mockup()
        document["house"]["pv_system"] = {"tilt": 30}

        with pytest.raises(RequestError) as refusal:
            Request.parse(document)
        (problem,) = [problem for problem in refusal.value.problems if problem.path == "house.pv_system"]
        assert problem.code is ProblemCode.ONEOF_VIOLATED
        assert "at least one of 'power_in_watt', 'size_in_percent_of_roof_area'" in problem.message

    def test_an_any_of_over_types_stays_a_type_fault(self) -> None:
        """Only a choice between required keys is ``oneof.violated``; an option value of no admitted type is not."""
        document = mockup()
        document["measures"] = [{"id": "window_shading", "options": {"colour": None}}]

        assert ("measures[0].options.colour", ProblemCode.TYPE_INVALID.value) in codes_of(document)


@pytest.mark.base
class TestTheSemanticChecks:
    """T-VAL: every code of §7 is reachable, and all of them are reported at once."""

    def test_an_unknown_measure_is_refused_with_the_catalogue(self) -> None:
        """A measure id the catalogue does not have is a refusal naming the 50 that it does."""
        document = mockup()
        document["measures"] = [{"id": "install_a_wind_turbine"}]

        try:
            Request.parse(document)
            raise AssertionError("expected a refusal")
        except RequestError as error:
            problem = error.problems[0]
            assert problem.code is ProblemCode.MEASURE_UNKNOWN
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
        document["measures"] = [{"id": old_id, "options": options}]

        assert codes_of(document) == [("measures[0].id", ProblemCode.MEASURE_UNKNOWN.value)]

    def test_an_option_from_before_route_e_is_refused_as_unknown(self) -> None:
        """The array's power moved into ``arrays`` and the hot-water ``supply`` became ``type_of_system``."""
        document = mockup()
        document["measures"] = [
            {"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 60, "power_in_watt": 4000}},
            {"id": "hot_water_system", "options": {"supply": "together_with_heating_system"}},
        ]

        problems = codes_of(document)

        assert ("measures[0].options.power_in_watt", ProblemCode.MEASURE_OPTION_UNKNOWN.value) in problems
        assert ("measures[1].options.supply", ProblemCode.MEASURE_OPTION_UNKNOWN.value) in problems
        assert ("measures[1].options.type_of_system", ProblemCode.MEASURE_OPTION_MISSING.value) in problems

    def test_a_micro_chp_plan_is_refused_by_name(self) -> None:
        """No generator stands in for a micro CHP's electricity, so the plan is refused (contract 12da9bb)."""
        document = mockup()
        document["measures"] = [{"id": "heating_system", "options": {"type_of_system": "micro_chp"}}]

        try:
            Request.parse(document)
            raise AssertionError("expected a refusal")
        except RequestError as error:
            [problem] = error.problems
            assert (problem.path, problem.code) == (
                "measures[0].options.type_of_system",
                ProblemCode.HEATING_TYPE_UNSUPPORTED,
            )
            assert problem.accepted is not None and "micro_chp" not in problem.accepted
            assert "electric_storage_heater" in problem.accepted

    def test_an_unknown_generator_is_refused_without_offering_micro_chp(self) -> None:
        """Catches an unknown value's accepted list that offers micro_chp, which the next check refuses."""
        document = mockup()
        document["measures"] = [{"id": "heating_system", "options": {"type_of_system": "cast_iron"}}]

        try:
            Request.parse(document)
            raise AssertionError("expected a refusal")
        except RequestError as error:
            [problem] = error.problems
            assert problem.code is ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN
            assert problem.accepted is not None and "micro_chp" not in problem.accepted
            assert "electric_storage_heater" in problem.accepted

    def test_a_list_of_records_never_reaches_the_translator(self) -> None:
        """The schema refuses a list as an option value, and the semantic check would refuse it as well."""
        document = mockup()
        document["measures"] = [
            {"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 60, "arrays": [{"power_in_watt": 4000}]}}
        ]

        with pytest.raises(RequestError) as raised:
            Request.parse(document)

        assert raised.value.structural
        problems = [problem for problem in SemanticChecks.of(document) if problem.path == "measures[0].options.arrays"]
        assert [(problem.code, problem.message) for problem in problems] == [(
            ProblemCode.TYPE_INVALID,
            SemanticChecks.ARRAY_REFUSAL.format(option="arrays", measure_id="photovoltaic_system"),
        )]

    def test_one_measure_twice_is_refused_naming_both_positions(self) -> None:
        """A package applies each measure at most once; two of them is a contradiction."""
        document = mockup()
        document["measures"] = [
            {"id": "window_shading"},
            {"id": "window_shading"},
        ]

        problems = codes_of(document)

        assert ("measures[1].id", ProblemCode.MEASURE_DUPLICATE.value) in problems

    def test_an_option_the_measure_does_not_have_is_refused(self) -> None:
        """The frozen table knows every option of every measure, so a typo is named."""
        document = mockup()
        document["measures"] = [{"id": "window_shading", "options": {"colour": "blue"}}]

        assert (
            "measures[0].options.colour",
            ProblemCode.MEASURE_OPTION_UNKNOWN.value,
        ) in codes_of(document)

    def test_a_missing_required_option_is_refused(self) -> None:
        """A ``required_when_stated`` option, or one the translator needs to act, may not be absent."""
        document = mockup()
        document["measures"] = [
            {"id": "heating_system", "options": {}},
            {"id": "external_doors", "options": {"glazing_panes": 2}},
        ]

        problems = codes_of(document)

        assert ("measures[0].options.type_of_system", ProblemCode.MEASURE_OPTION_MISSING.value) in problems
        assert ("measures[1].options.frame_material", ProblemCode.MEASURE_OPTION_MISSING.value) in problems

    def test_an_option_the_catalogue_gives_an_absence_rule_may_be_absent(self) -> None:
        """An unset ``supplies`` reads as ``dhw_only``, an unset heating setpoint is kept: neither is refused."""
        document = mockup()
        document["measures"] = [
            {"id": "solar_thermal_system", "options": {}},
            {"id": "temperature_setpoints", "options": {"cooling_setpoint_in_celsius": 25}},
        ]

        assert codes_of(document) == []

    def test_an_everyone_option_the_translator_does_not_need_may_be_absent(self) -> None:
        """Since route E ``everyone`` says who sees an option: a plan may leave the cooling setpoint unset."""
        document = mockup()
        document["measures"] = [
            {"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": 20.5}},
            {"id": "window_shading", "options": {}},
        ]

        assert codes_of(document) == []

    def test_an_option_value_outside_the_catalogue_is_refused_with_the_list(self) -> None:
        """The catalogue's ``values`` are the accepted set, and the answer says what they are."""
        document = mockup()
        document["measures"] = [
            {"id": "heat_distribution_system", "options": {"type_of_system": "cast_iron"}}
        ]

        try:
            Request.parse(document)
            raise AssertionError("expected a refusal")
        except RequestError as error:
            problem = error.problems[0]
            assert problem.code is ProblemCode.MEASURE_OPTION_VALUE_UNKNOWN
            assert problem.accepted == (
                "surface_heating", "low_temperature_radiator", "conventional_radiator", "warm_air_heating",
            )

    def test_added_insulation_in_a_request_is_refused(self) -> None:
        """``added_insulation`` is written by ``apply``; a request states the U-value instead."""
        document = mockup()
        document["house"]["building"]["facade"]["added_insulation"] = {
            "placement": "external_wall_external",
            "thickness_in_mm": 100,
            "material": {"asp_id": "x", "thermal_conductivity_w_mk": 0.04},
        }

        assert (
            "house.building.facade.added_insulation",
            ProblemCode.ADDED_INSULATION_NOT_ALLOWED.value,
        ) in codes_of(document)

    def test_a_country_with_no_tabula_typology_is_refused(self) -> None:
        """Spain is a data gap, not a feature gap, and stays a refusal until a typology is chosen."""
        document = mockup()
        document["location"]["country"] = "ES"

        assert (
            "location.country",
            ProblemCode.LOCATION_COUNTRY_UNSUPPORTED.value,
        ) in codes_of(document)

    def test_two_volumes_for_one_storage_are_refused(self) -> None:
        """The house has one hot-water storage; two different volumes describe two houses."""
        document = mockup()
        document["house"]["hot_water"] = {
            "supply": "together_with_heating_system",
            "volume_heating_water_storage_in_liter": 300,
        }
        document["house"]["solar_thermal_system"] = {"supplies": "dhw_only", "storage_volume_in_liter": 500}

        assert (
            "house.solar_thermal_system.storage_volume_in_liter",
            ProblemCode.HOT_WATER_CONFLICTING_VOLUMES.value,
        ) in codes_of(document)

    def test_the_same_two_volumes_are_accepted(self) -> None:
        """Agreeing twice is not a contradiction."""
        document = mockup()
        document["house"]["hot_water"] = {
            "supply": "together_with_heating_system",
            "volume_heating_water_storage_in_liter": 300,
        }
        document["house"]["solar_thermal_system"] = {"supplies": "dhw_only", "storage_volume_in_liter": 300}

        assert codes_of(document) == []

    def test_a_code_the_table_does_not_carry_is_refused(self) -> None:
        """An override still has to name a row the index carries."""
        document = mockup()
        document["house"]["building"]["tabula_building_code"] = "IE.N.SFH.99.Gen.ReEx.001.001"

        assert (
            "house.building.tabula_building_code",
            ProblemCode.TABULA_UNRESOLVABLE.value,
        ) in codes_of(document)

    def test_every_element_u_value_may_be_left_out(self) -> None:
        """Since the retrofit status (§3.4), an element the household cannot describe takes the variant's U-value."""
        document = mockup()
        for element in ("roof", "facade", "floor", "window", "door"):
            del document["house"]["building"][element]["u_value_in_watt_per_m2_per_kelvin"]

        assert codes_of(document) == []
        assert Request.parse(document).house.building.facade.u_value_in_watt_per_m2_per_kelvin is None

    def test_a_code_whose_variant_contradicts_the_stated_retrofit_status_is_refused(self) -> None:
        """``tabula.variant_conflict`` on the status, naming both variants (§5.3)."""
        document = mockup()
        document["house"]["building"]["tabula_building_code"] = "IE.N.SFH.05.Gen.ReEx.001.002"
        document["house"]["building"]["retrofit_status"] = "advanced_refurb"

        problems = SemanticChecks.of(document)

        assert [(problem.path, problem.code.value) for problem in problems] == [
            ("house.building.retrofit_status", ProblemCode.TABULA_VARIANT_CONFLICT.value)
        ]
        assert "002" in problems[0].message and "003" in problems[0].message

    def test_a_code_agreeing_with_the_stated_retrofit_status_is_accepted(self) -> None:
        """Stating both is allowed when they name the same variant."""
        document = mockup()
        document["house"]["building"]["tabula_building_code"] = "IE.N.SFH.05.Gen.ReEx.001.002"
        document["house"]["building"]["retrofit_status"] = "usual_refurb"

        assert codes_of(document) == []

    def test_a_code_without_a_stated_retrofit_status_keeps_its_own_variant(self) -> None:
        """With the status absent there is nothing to contradict."""
        document = mockup()
        document["house"]["building"]["tabula_building_code"] = "IE.N.SFH.05.Gen.ReEx.001.003"

        assert codes_of(document) == []

    def test_a_variant_conflict_is_reported_beside_the_other_problems(self) -> None:
        """All problems are reported, not just the first."""
        document = mockup()
        document["house"]["building"]["tabula_building_code"] = "IE.N.SFH.05.Gen.ReEx.001.001"
        document["house"]["building"]["retrofit_status"] = "usual_refurb"
        document["measures"] = [{"id": "electric_vehicle", "options": {"number": 5}}]

        problems = codes_of(document)

        assert ("house.building.retrofit_status", ProblemCode.TABULA_VARIANT_CONFLICT.value) in problems
        assert ("measures[0].options.number", ProblemCode.RANGE_EXCEEDED.value) in problems

    def test_a_measure_pushing_a_value_past_its_range_is_refused(self) -> None:
        """Two ranges a measure can break that the schema cannot see: cars and the set point."""
        document = mockup()
        document["measures"] = [
            {"id": "electric_vehicle", "options": {"number": 5}},
            {"id": "temperature_setpoints", "options": {"heating_setpoint_in_celsius": 40}},
        ]

        problems = codes_of(document)

        assert ("measures[0].options.number", ProblemCode.RANGE_EXCEEDED.value) in problems
        assert (
            "measures[1].options.heating_setpoint_in_celsius",
            ProblemCode.RANGE_EXCEEDED.value,
        ) in problems

    @pytest.mark.parametrize(
        "measure_id",
        ["cavity_wall_insulation", "basement_internal_insulation", "top_floor_ceiling_insulation"],
    )
    def test_an_insulation_measure_without_its_material_is_refused(self, measure_id: str) -> None:
        """Since contract PR #10 every insulation measure declares ``material`` for everyone.

        These three had no ``material`` option before (``cavity_wall_insulation`` had only
        ``thickness_in_mm``) and the translator picked their material; a request naming one of
        them without a material is now refused like any other missing option.
        """
        document = mockup()
        document["measures"] = [{"id": measure_id, "options": {}}]

        assert (
            f"measures[0].options.{CatalogueTable.MATERIAL}",
            ProblemCode.MEASURE_OPTION_MISSING.value,
        ) in codes_of(document)

    def test_a_material_without_a_positive_conductivity_is_refused(self) -> None:
        """The one thing checked about a material is the one thing the physics needs."""
        document = mockup()
        document["measures"] = [
            {
                "id": "external_insulation",
                "options": {"material": {"asp_id": "stub", "thermal_conductivity_w_mk": 0}},
            }
        ]

        problems = codes_of(document)

        assert any(code == ProblemCode.TYPE_INVALID.value for _, code in problems)

    def test_a_material_the_database_has_never_heard_of_is_accepted(self) -> None:
        """Rule 5: ``asp_id`` is provenance, and the backend reads no material catalogue."""
        document = mockup()
        document["measures"] = [
            {
                "id": "external_insulation",
                "options": {
                    "material": {"asp_id": "unicorn_wool", "thermal_conductivity_w_mk": 0.031}
                },
            }
        ]

        assert codes_of(document) == []

    def test_every_problem_is_reported_at_once(self) -> None:
        """A frontend fixing one field per round trip is the slow way to learn a form is wrong."""
        document = mockup()
        document["location"]["country"] = "ES"
        document["measures"] = [{"id": "no_such_measure"}, {"id": "window_shading"}, {"id": "window_shading"}]

        problems = codes_of(document)
        codes = {code for _, code in problems}

        assert ProblemCode.LOCATION_COUNTRY_UNSUPPORTED.value in codes
        assert ProblemCode.MEASURE_UNKNOWN.value in codes
        assert ProblemCode.MEASURE_DUPLICATE.value in codes

    def test_the_problems_document_is_the_shape_the_contract_names(self) -> None:
        """``{"problems": [{"path", "code", "message", "accepted"?}]}`` and nothing else."""
        document = mockup()
        document["house"]["heating"]["type_of_system"] = "coal_fired_dragon"

        try:
            Request.parse(document)
            raise AssertionError("expected a refusal")
        except RequestError as error:
            body = error.to_json()
            assert set(body) == {"problems"}
            first = body["problems"][0]
            assert set(first) >= {"path", "code", "message"}
            assert json.dumps(body)

    @pytest.mark.parametrize("area, refused", [(19, True), (20, False), (1000, False), (1001, True), (9999, True)])
    def test_a_conditioned_floor_area_outside_what_hisim_simulates_is_refused_with_the_range(
        self, area: float, refused: bool
    ) -> None:
        """From 20 to 1000 m², both ends inclusive, named rather than crashed on (renovisorissues #75)."""
        path = f"house.building.{SemanticChecks.FLOOR_AREA_KEY}"
        document = mockup()
        document["house"]["building"][SemanticChecks.FLOOR_AREA_KEY] = area

        problems = codes_of(document)

        assert ((path, ProblemCode.RANGE_EXCEEDED.value) in problems) is refused
        if not refused:
            assert not problems
            return
        with pytest.raises(RequestError) as caught:
            Request.parse(document)
        problem = next(item for item in caught.value.problems if item.path == path)
        assert "20 to 1000 m²" in problem.message and f"{area} m²" in problem.message
        assert problem.accepted is None

    @pytest.mark.parametrize(
        "generator, stated, refused",
        [
            ("condensing_gas_heating", 90, False),
            ("condensing_gas_heating", 97, False),  # above the boiler's own ceiling: its build refuses it (exit 5)
            ("conventional_gas_heating", 97.5, True),
            ("condensing_oil_heating", 104, True),  # a German datasheet's figure on the net calorific value
            ("pellet_heating", 400, True),
            ("air_source_heat_pump", 300, False),  # a heat pump lists the figure; it is not checked
            ("district_heating", 104, False),
        ],
    )
    def test_a_boilers_seasonal_efficiency_above_97_percent_is_refused(
        self, generator: str, stated: float, refused: bool
    ) -> None:
        """hisim-component-physics-4g9.66: a boiler's figure is eta_s on the GCV, at most 100 % less F(1) = 3 %."""
        path = "house.heating.seasonal_efficiency_in_percent"
        document = mockup()
        document["measures"] = []
        document["house"]["heating"] = {"type_of_system": generator, "seasonal_efficiency_in_percent": stated}

        problems = codes_of(document)

        assert ((path, ProblemCode.RANGE_EXCEEDED.value) in problems) is refused
        if refused:
            with pytest.raises(RequestError) as caught:
                Request.parse(document)
            problem = next(item for item in caught.value.problems if item.path == path)
            assert "at most 97 %" in problem.message and "gross calorific value" in problem.message

    def test_the_boiler_maximum_is_the_boilers_own(self) -> None:
        """The request refuses exactly what GenericBoilerConfig refuses: 100 % less the F(1) correction."""
        from hisim.components.generic_boiler import (  # pylint: disable=import-outside-toplevel
            BoilerEfficiencySources,
        )

        correction = BoilerEfficiencySources.TEMPERATURE_CONTROL_CORRECTION
        assert SemanticChecks.BOILER_SEASONAL_EFFICIENCY_MAXIMUM_IN_PERCENT == pytest.approx(100 * (1 - correction))

    @pytest.mark.parametrize(
        "generator, installation_year, ceiling_in_percent",
        [
            ("conventional_gas_heating", None, 86.82),
            ("conventional_lpg_heating", None, 86.82),
            ("conventional_oil_heating", None, 90.49),
            ("hvo_heating", None, 90.49),
            ("pellet_heating", None, 86.78),
            ("biomass_heating", None, 86.78),
            ("woodchip_heating", None, 86.23),
            ("conventional_gas_heating", 1995, 87.14),
            ("conventional_gas_heating", 1975, 82.53),
            ("conventional_oil_heating", 1985, 89.91),
        ],
    )
    def test_a_non_condensing_boiler_is_refused_above_its_own_ceiling(
        self, generator: str, installation_year: Any, ceiling_in_percent: float
    ) -> None:
        """Owner decision of 2026-10-21: above its ceiling the boiler's curve exceeds 1 on the NCV, its curve basis.

        The ceiling the message names (rounded down to a hundredth) passes, a hundredth more is refused, and the
        frontend's 90 % default is refused for every one of them but oil, whose ceiling is 90.49 %.
        """
        path = "house.heating.seasonal_efficiency_in_percent"

        def problems_at(stated: float) -> List[Any]:
            document = mockup()
            document["measures"] = []
            heating: Dict[str, Any] = {"type_of_system": generator, "seasonal_efficiency_in_percent": stated}
            if installation_year is not None:
                heating["installation_year"] = installation_year
            document["house"]["heating"] = heating
            try:
                Request.parse(document)
            except RequestError as error:
                return [problem for problem in error.problems if problem.path == path]
            return []

        assert problems_at(ceiling_in_percent) == []
        refused = problems_at(round(ceiling_in_percent + 0.01, 2))
        assert [problem.code for problem in refused] == [ProblemCode.RANGE_EXCEEDED]
        assert f"at most {ceiling_in_percent:.2f} %" in refused[0].message
        assert generator in refused[0].message and "net calorific value" in refused[0].message
        assert (problems_at(90) == []) is (ceiling_in_percent >= 90)

    @pytest.mark.parametrize("generator", ["condensing_gas_heating", "condensing_oil_heating", "hydrogen_heating"])
    def test_a_condensing_boiler_is_left_to_its_build(self, generator: str) -> None:
        """Owner decision of 2026-10-21: a boiler whose curve is on the GCV is refused above its ceiling by its build only."""
        document = mockup()
        document["measures"] = []
        document["house"]["heating"] = {"type_of_system": generator, "seasonal_efficiency_in_percent": 96.5}

        assert codes_of(document) == []

    @pytest.mark.parametrize(
        "generator, installation_year",
        [("conventional_gas_heating", None), ("pellet_heating", None), ("conventional_gas_heating", 1975)],
    )
    def test_the_request_ceiling_is_the_boilers_own(self, generator: str, installation_year: Any) -> None:
        """Just below the ceiling the request and the boiler's curve pass, just above both refuse.

        The check runs at 1 kW, where a 1970s row's ceiling is lowest; a product row does not depend on the size.
        """
        from hisim.components.generic_boiler import (  # pylint: disable=import-outside-toplevel
            BoilerEfficiencySources,
        )

        path = "house.heating.seasonal_efficiency_in_percent"
        energy_carrier, boiler_type = SemanticChecks.BOILER_FUEL_AND_TYPE[HeatGenerator(generator)]
        power_in_watt = SemanticChecks.BOILER_POWER_OF_THE_CEILING_CHECK_IN_WATT
        ceiling = BoilerEfficiencySources.highest_seasonal_efficiency(
            energy_carrier=energy_carrier,
            boiler_type=boiler_type,
            installation_year=installation_year,
            maximal_power_in_watt=power_in_watt,
        )
        for seasonal_efficiency, refused in ((ceiling - 1e-9, False), (ceiling + 1e-9, True)):
            document = mockup()
            document["measures"] = []
            heating: Dict[str, Any] = {
                "type_of_system": generator,
                "seasonal_efficiency_in_percent": seasonal_efficiency * 100,
            }
            if installation_year is not None:
                heating["installation_year"] = installation_year
            document["house"]["heating"] = heating
            assert ((path, ProblemCode.RANGE_EXCEEDED.value) in codes_of(document)) is refused
            stated = heating["seasonal_efficiency_in_percent"] / 100
            arguments: Dict[str, Any] = {
                "energy_carrier": energy_carrier,
                "boiler_type": boiler_type,
                "installation_year": installation_year,
                "maximal_power_in_watt": power_in_watt,
                "seasonal_efficiency": stated,
            }
            if refused:
                with pytest.raises(ValueError, match="net calorific value"):
                    BoilerEfficiencySources.curve(**arguments)
            else:
                assert BoilerEfficiencySources.curve(**arguments).highest_efficiency() <= 1.0

    def test_every_boiler_generator_names_its_fuel_and_type(self) -> None:
        """The ceiling check reads the table; a boiler generator missing from it would fail every request."""
        assert set(SemanticChecks.BOILER_FUEL_AND_TYPE) == set(HeatGenerator.boilers())

    @pytest.mark.parametrize("living", [15, 300])
    def test_a_living_area_up_to_the_conditioned_floor_area_is_accepted(self, living: float) -> None:
        """The living area keeps the schema's ``> 0``: 15 m² passes, below the conditioned area's own range."""
        document = mockup()
        document["house"]["building"].update(
            {SemanticChecks.FLOOR_AREA_KEY: 300, SemanticChecks.LIVING_AREA_KEY: living}
        )

        assert not codes_of(document)

    def test_an_absent_living_area_is_accepted(self) -> None:
        """The conditioned floor area stands in for it; there is nothing to compare."""
        document = mockup()
        document["house"]["building"].pop(SemanticChecks.LIVING_AREA_KEY, None)

        assert not codes_of(document)

    def test_a_living_area_above_the_conditioned_floor_area_is_refused_on_its_own_path(self) -> None:
        """It scales the cost lines, so it cannot exceed the heated floor area the simulation runs."""
        document = mockup()
        document["house"]["building"].update(
            {SemanticChecks.FLOOR_AREA_KEY: 300, SemanticChecks.LIVING_AREA_KEY: 301}
        )

        with pytest.raises(RequestError) as caught:
            Request.parse(document)

        [problem] = caught.value.problems
        assert (problem.path, problem.code) == (
            f"house.building.{SemanticChecks.LIVING_AREA_KEY}", ProblemCode.RANGE_EXCEEDED
        )
        assert "301 m²" in problem.message and "300 m²" in problem.message
        assert "modernisation-levy cap" in problem.message
        assert problem.accepted is None

    @pytest.mark.parametrize("building_type", ["detached_sfh", "terraced_sfh", "apartment", "bungalow"])
    def test_the_floor_area_range_holds_for_every_building_type(self, building_type: str) -> None:
        """The range is the dwelling's, not an archetype's."""
        document = mockup()
        document["house"]["building"].update(
            {"building_type": building_type, "absolute_conditioned_floor_area_in_m2": 1001}
        )

        assert (
            "house.building.absolute_conditioned_floor_area_in_m2", ProblemCode.RANGE_EXCEEDED.value
        ) in codes_of(document)

    def test_solid_fuel_heating_is_refused_by_name(self) -> None:
        """No coal or peat carrier, so the request is refused, not run as pellets (renovisorissues #76)."""
        document = mockup()
        document["house"]["heating"]["type_of_system"] = "solid_fuel_heating"

        with pytest.raises(RequestError) as caught:
            Request.parse(document)

        assert not caught.value.structural
        [problem] = caught.value.problems
        assert (problem.path, problem.code) == (
            "house.heating.type_of_system", ProblemCode.HEATING_TYPE_UNSUPPORTED
        )
        assert "coal or peat" in problem.message
        assert problem.accepted is not None and "solid_fuel_heating" not in problem.accepted
        assert "biomass_heating" in problem.accepted

    def test_every_other_generator_passes_the_check(self) -> None:
        """Only the listed generators are refused; logs, pellets and the rest go through."""
        for generator in HeatGenerator:
            document = mockup()
            document["house"]["heating"]["type_of_system"] = generator.value
            refused = (
                "house.heating.type_of_system", ProblemCode.HEATING_TYPE_UNSUPPORTED.value
            ) in codes_of(document)
            assert refused is (generator in SemanticChecks.UNSUPPORTED_GENERATORS), generator

    @pytest.mark.parametrize(
        "set_point, emitters, generator, measures, path",
        [
            (28, "surface_heating", "conventional_gas_heating", [], SemanticChecks.SET_POINT_PATH),
            (28, "surface_heating", "air_source_heat_pump", [], SemanticChecks.SET_POINT_PATH),
            (28, "surface_heating", "district_heating", [], SemanticChecks.SET_POINT_PATH),
            (28, "low_temperature_radiator", "conventional_gas_heating", [], SemanticChecks.SET_POINT_PATH),
            (28, "surface_heating", "conventional_gas_heating", [HEAT_PUMP], SemanticChecks.SET_POINT_PATH),
            (28, "conventional_radiator", "conventional_gas_heating", [HEAT_PUMP, FLOOR_HEATING],
             SemanticChecks.SET_POINT_PATH),
            (28, "surface_heating", "conventional_gas_heating", [RADIATORS], SemanticChecks.SET_POINT_PATH),
            (28, "surface_heating", "conventional_gas_heating", [room_temperature(21)], SemanticChecks.SET_POINT_PATH),
            (28, "surface_heating", "electric_heating", [HEAT_PUMP], SemanticChecks.SET_POINT_PATH),
            (21, "conventional_radiator", "conventional_gas_heating", [HEAT_PUMP, FLOOR_HEATING, room_temperature(28)],
             "measures[2].options.heating_setpoint_in_celsius"),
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
        ],
        ids=[
            "floor heating at 27 °C",
            "floor heating with a measure to 27 °C",
            "radiators at 28 °C",
            "kept radiators at 28 °C",
            "floor heating stated in an electrically heated house, which runs no water circuit",
        ],
    )
    def test_a_room_colder_than_the_emitters_design_return_passes(
        self, set_point: float, emitters: str, generator: str, measures: List[Dict[str, Any]]
    ) -> None:
        """Below the design return, or without a water circuit, the check says nothing."""
        problems = codes_of(house_heated_to(set_point, emitters, generator, measures))

        assert ProblemCode.HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN.value not in [code for _path, code in problems]

    def test_every_generator_but_direct_electric_heating_runs_a_water_circuit(self) -> None:
        """Only the generators the check lists skip it; the twins are pinned by test_translate.py."""
        assert SemanticChecks.GENERATORS_WITHOUT_WATER_CIRCUIT == frozenset({HeatGenerator.ELECTRIC_HEATING})

    def test_a_measure_option_is_found_with_its_path(self) -> None:
        """The first entry of the package that states the option, and None when none does."""
        measures = [HEAT_PUMP, room_temperature(24)]

        assert SemanticChecks._measure_option(  # pylint: disable=protected-access
            measures, SemanticChecks.ROOM_TEMPERATURE_MEASURE
        ) == ("measures[1].options.heating_setpoint_in_celsius", 24)
        assert SemanticChecks._measure_option(  # pylint: disable=protected-access
            measures, SemanticChecks.EMITTER_MEASURE
        ) is None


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
            OptionSpec("insulant", AccessLevel.EVERYONE, ValueType.MATERIAL, None),
            *table["external_insulation"][1:],
        )

        with pytest.raises(AssertionError) as raised:
            assert_catalogue_matches(frozen_table=table)
        assert "external_insulation.insulant" in str(raised.value)

    @pytest.mark.parametrize(
        "pair",
        [
            SemanticChecks.ROOM_TEMPERATURE_MEASURE,
            SemanticChecks.VEHICLE_MEASURE,
            SemanticChecks.EMITTER_MEASURE,
            SemanticChecks.HEATING_MEASURE,
        ],
    )
    def test_the_measure_option_pairs_the_checks_name_are_in_the_table(self, pair: Tuple[str, str]) -> None:
        """A renamed option, like ``heating_setpoint_in_celsius`` in contract 12da9bb, fails here."""
        assert CatalogueTable.option(*pair) is not None

    def test_every_catalogue_id_has_options_of_the_two_access_levels_only(self) -> None:
        """``everyone`` and ``experts`` are the whole vocabulary; a third would be silent."""
        for measure_id in CatalogueTable.ids():
            for option in CatalogueTable.options_of(measure_id):
                assert option.access_level in (AccessLevel.EVERYONE, AccessLevel.EXPERTS)
                assert option.value_type in tuple(ValueType)

    def test_every_option_the_translator_requires_is_one_the_catalogue_declares(self) -> None:
        """A renamed option in ``REQUIRED_BY_THE_TRANSLATOR`` would require nothing, silently."""
        for measure_id, names in CatalogueTable.REQUIRED_BY_THE_TRANSLATOR.items():
            for name in names:
                spec = CatalogueTable.option(measure_id, name)
                assert spec is not None, (measure_id, name)
                assert spec.access_level is AccessLevel.EVERYONE, (measure_id, name)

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
        other = mockup()
        other["house"]["building"]["absolute_conditioned_floor_area_in_m2"] = 141

        assert Request.parse(other).content_hash() != first.content_hash()

    def test_the_hash_is_sixteen_hexadecimal_characters(self) -> None:
        """The first 16 hex of the SHA-256, which is what the backend's job id is built from."""
        content_hash = Request.parse(mockup()).content_hash()

        assert len(content_hash) == 16
        assert all(character in "0123456789abcdef" for character in content_hash)


@pytest.mark.base
class TestTheMeasurePriceBand:
    """T-VAL: a ``measures[i].cost`` block that is not a price band is a request problem.

    The block is the E-spec §7 proposal the vendored schema has not adopted yet (findings
    F7/F10), so a request carrying one does not get past the schema; the semantic checks are
    therefore driven directly here, which is the same way the economic-context tests exercise the
    other unadopted field. What the checks decide is what happens the day the schema grows the
    block: an inverted band raises out of the middle of a translation and a negative one prices a
    renovation that pays the owner, so both are refused before anything is translated, with exit 2
    and a ``problems.json``.
    """

    @staticmethod
    def _with_cost(block: Dict[str, Any]) -> Dict[str, Any]:
        """The mockup with one price block on its first measure."""
        document = mockup()
        document["measures"] = [dict(document["measures"][0], cost=block)]
        return document

    def test_a_valid_band_is_accepted(self) -> None:
        """The ordinary case: a cheap end, an expensive end, and nothing to say about them."""
        problems = SemanticChecks.of(
            self._with_cost({"min_in_euro_per_m2": 100.0, "max_in_euro_per_m2": 200.0})
        )

        assert [problem for problem in problems if problem.code is ProblemCode.MEASURE_COST_BAND_INVALID] == []

    def test_a_band_whose_cheap_end_is_above_its_expensive_end_is_refused(self) -> None:
        """``UncertainValue`` refuses it mid-translation; the request says so first."""
        problems = SemanticChecks.of(
            self._with_cost({"min_in_euro_per_m2": 200.0, "max_in_euro_per_m2": 100.0})
        )

        assert len(problems) == 1
        assert problems[0].code is ProblemCode.MEASURE_COST_BAND_INVALID
        assert problems[0].path == "measures[0].cost"
        assert "cheap end" in problems[0].message

    @pytest.mark.parametrize(
        "block",
        [
            {"min_in_euro_per_m2": -10.0, "max_in_euro_per_m2": 200.0},
            {"min_in_euro_per_m2": 100.0, "max_in_euro_per_m2": -200.0},
        ],
        ids=["negative minimum", "negative maximum"],
    )
    def test_a_negative_price_is_refused(self, block: Dict[str, Any]) -> None:
        """A renovation that pays the owner per square metre is not a price band."""
        problems = SemanticChecks.of(self._with_cost(block))

        assert [problem.code for problem in problems] == [ProblemCode.MEASURE_COST_BAND_INVALID]
        assert "negative" in problems[0].message

    def test_a_non_finite_price_is_refused(self) -> None:
        """``inf`` survives JSON in Python and would make every total infinite."""
        problems = SemanticChecks.of(
            self._with_cost({"min_in_euro_per_m2": 0.0, "max_in_euro_per_m2": float("inf")})
        )

        assert [problem.code for problem in problems] == [ProblemCode.MEASURE_COST_BAND_INVALID]
        assert "finite" in problems[0].message

    def test_every_bad_band_is_reported_at_once(self) -> None:
        """A frontend fixing one measure per round trip is the slow way to fix a form."""
        document = mockup()
        document["measures"] = [
            dict(document["measures"][0], cost={"min_in_euro_per_m2": 5.0, "max_in_euro_per_m2": 1.0}),
            dict(document["measures"][1], cost={"min_in_euro_per_m2": -1.0, "max_in_euro_per_m2": 1.0}),
        ]
        problems = SemanticChecks.of(document)

        assert [problem.path for problem in problems] == ["measures[0].cost", "measures[1].cost"]

    def test_a_measure_without_a_block_is_not_a_problem(self) -> None:
        """An absent price makes the measure unpriced, which the document states rather than hides."""
        assert not SemanticChecks.of(mockup())

    def test_the_two_sides_spell_the_block_the_same_way(self) -> None:
        """The check and the reader of the block are in two modules and must agree on three keys."""
        assert SemanticChecks.COST_KEY == EconomicContextBuilder.COST_KEY
        assert SemanticChecks.COST_MINIMUM_KEY == EconomicContextBuilder.COST_MINIMUM_KEY
        assert SemanticChecks.COST_MAXIMUM_KEY == EconomicContextBuilder.COST_MAXIMUM_KEY


@pytest.mark.base
class TestTheAdditiveRequestFields:
    """T-SCHEMA: the four E-spec §7 fields the schema adopted (hisim-renovisor-translator-epc.14).

    They were read before they were accepted — the readers exist, the schema did not carry the
    blocks — so a real request could not reach them. The cases here are the schema's own: a
    well-formed field is accepted at its place, and every way a field can be malformed is refused
    at the object it was sent to, with the path naming the leaf.
    """

    @staticmethod
    def _at(document: Dict[str, Any], path: str) -> Any:
        """The object a dotted path names, for setting and deleting one key."""
        node: Any = document
        for part in [item for item in path.split(".") if item]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        return node

    def test_the_mockups_cost_block_and_dated_boiler_validate(self) -> None:
        """The vendored example carries a price band and an installation year, and is one request."""
        document = mockup()

        assert not codes_of(document)

    def test_a_cost_block_without_its_source_is_refused(self) -> None:
        """The band without its provenance is a number nobody can trace, so the block is whole."""
        document = mockup()
        del self._at(document, "measures.2.cost")["source"]

        assert ("measures[2].cost.source", ProblemCode.REQUIRED_MISSING.value) in codes_of(document)

    def test_a_negative_price_inside_a_cost_block_is_refused_by_the_schema(self) -> None:
        """The schema's own ``minimum: 0`` says it before the semantic checks do."""
        document = mockup()
        self._at(document, "measures.2.cost")["min_in_euro_per_m2"] = -5

        assert ("measures[2].cost.min_in_euro_per_m2", ProblemCode.RANGE_EXCEEDED.value) in codes_of(
            document
        )

    def test_an_installation_year_is_accepted_on_every_dated_block(self) -> None:
        """Four house blocks and five envelope elements; the register reads all nine."""
        places = [
            "house.heating",
            "house.building.roof",
            "house.building.facade",
            "house.building.floor",
            "house.building.window",
            "house.building.door",
        ]
        optional = {
            "house.pv_system": {"power_in_watt": 4000},
            "house.battery": {"days_to_cover": 2},
            "house.solar_thermal_system": {"supplies": "dhw_only"},
        }
        for parent in places + list(optional):
            document = mockup()
            if parent in optional:
                document["house"][parent.rsplit(".", 1)[1]] = optional[parent]
            self._at(document, parent)["installation_year"] = 2003

            assert not codes_of(document), parent

    @pytest.mark.parametrize("year", [1899, 2101, 2003.5, "2003"])
    def test_a_malformed_installation_year_is_refused(self, year: Any) -> None:
        """An integer between 1900 and 2100, or nothing."""
        document = mockup()
        self._at(document, "house.heating")["installation_year"] = year

        assert (
            "house.heating.installation_year",
            ProblemCode.RANGE_EXCEEDED.value if year in (1899, 2101) else ProblemCode.TYPE_INVALID.value,
        ) in codes_of(document)

    def test_a_living_area_is_accepted_and_a_fictitious_one_is_refused(self) -> None:
        """A positive number scales the cost lines; zero or less sizes nothing."""
        document = mockup()
        self._at(document, "house.building")["living_area_in_m2"] = 132.5

        assert not codes_of(document)

        self._at(document, "house.building")["living_area_in_m2"] = 0
        assert ("house.building.living_area_in_m2", ProblemCode.RANGE_EXCEEDED.value) in codes_of(
            document
        )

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

        with pytest.raises(RequestError) as refusal:
            Request.parse(document)
        (problem,) = refusal.value.problems
        assert (problem.path, problem.code) == ("applicant", ProblemCode.REQUIRED_MISSING)
        assert "main residence" in problem.message

    def test_an_applicant_block_without_main_residence_is_refused_by_name(self) -> None:
        """hisim-snt9: several bonuses depend on the answer, so the request is refused rather than priced on a guess."""
        document = mockup()
        document["applicant"] = {"role": "owner_occupier", "household_size": 2}

        with pytest.raises(RequestError) as refusal:
            Request.parse(document)
        (problem,) = refusal.value.problems
        assert (problem.path, problem.code) == ("applicant.main_residence", ProblemCode.REQUIRED_MISSING)
        assert "subsidy bonuses" in problem.message

    def test_an_applicant_role_outside_the_vocabulary_is_refused(self) -> None:
        """Four roles; the engine's catalogue conditions name no fifth."""
        document = mockup()
        document["applicant"] = {"role": "housing_cooperative", "main_residence": True}

        assert ("applicant.role", ProblemCode.ENUM_UNKNOWN.value) in codes_of(document)

    def test_a_negative_household_income_is_refused(self) -> None:
        """An income below zero is a form error, not a poor applicant."""
        document = mockup()
        document["applicant"] = {"taxable_household_income_in_euro": -1, "main_residence": True}

        assert ("applicant.taxable_household_income_in_euro", ProblemCode.RANGE_EXCEEDED.value) in codes_of(
            document
        )

    def test_an_applicant_block_answers_no_house_leaf(self) -> None:
        """The block sits beside the house, so an inventory key inside it is refused at it."""
        document = mockup()
        document["applicant"] = {"construction_year": 1975, "main_residence": True}

        assert ("applicant.construction_year", ProblemCode.KEY_UNKNOWN.value) in codes_of(document)

    def test_a_heat_pump_scop_pair_is_accepted(self) -> None:
        """The two EN 14825 ratings of renovisorissues #8, on a heat pump, W55 at or below W35."""
        document = mockup()
        heating = self._at(document, "house.heating")
        heating.update(
            {
                "type_of_system": "air_source_heat_pump",
                "heatpump_scop_en14825_w35": 4.6,
                "heatpump_scop_en14825_w55": 3.4,
            }
        )

        assert not codes_of(document)

    def test_a_scop_outside_its_range_is_refused(self) -> None:
        """A SCOP is above 1 and at most 10; 1 and below is no heat pump at all."""
        document = mockup()
        heating = self._at(document, "house.heating")
        heating.update({"type_of_system": "air_source_heat_pump", "heatpump_scop_en14825_w35": 1})

        assert ("house.heating.heatpump_scop_en14825_w35", ProblemCode.RANGE_EXCEEDED.value) in codes_of(document)

    def test_a_scop_on_a_boiler_is_refused_by_name(self) -> None:
        """The mockup heats with gas: a SCOP there contradicts the request, and it says which field."""
        document = mockup()
        self._at(document, "house.heating")["heatpump_scop_en14825_w55"] = 3.4

        assert (
            "house.heating.heatpump_scop_en14825_w55",
            ProblemCode.HEATING_SCOP_NOT_A_HEAT_PUMP.value,
        ) in codes_of(document)

    def test_a_w55_rating_above_w35_is_refused_by_name(self) -> None:
        """A unit rated for 55 °C water cannot outperform its 35 °C rating; the pair is swapped."""
        document = mockup()
        heating = self._at(document, "house.heating")
        heating.update(
            {"type_of_system": "hybrid_heat_pump", "heatpump_scop_en14825_w35": 3.4, "heatpump_scop_en14825_w55": 4.6}
        )

        assert (
            "house.heating.heatpump_scop_en14825_w55",
            ProblemCode.HEATING_SCOP_W55_ABOVE_W35.value,
        ) in codes_of(document)

    @pytest.mark.parametrize("key", ["heatpump_scop_en14825_w35", "heatpump_scop_en14825_w55"])
    def test_a_nan_scop_is_refused_by_name(self, key: str) -> None:
        """The schema's bounds let NaN through, because every comparison with NaN is false."""
        document = mockup()
        heating = self._at(document, "house.heating")
        heating.update({"type_of_system": "air_source_heat_pump", key: float("nan")})

        assert codes_of(document) == [(f"house.heating.{key}", ProblemCode.HEATING_SCOP_NOT_FINITE.value)]

    @pytest.mark.parametrize("key", ["heatpump_scop_en14825_w35", "heatpump_scop_en14825_w55"])
    def test_an_infinite_scop_is_refused_by_the_schema_and_by_name(self, key: str) -> None:
        """Infinity is above the schema's maximum; the semantic check refuses it on its own as well.

        The check does not lean on the bound: both halves are asserted, so a schema that loses its
        maximum still refuses the value by name.
        """
        document = mockup()
        heating = self._at(document, "house.heating")
        heating.update({"type_of_system": "air_source_heat_pump", key: float("inf")})

        assert (f"house.heating.{key}", ProblemCode.RANGE_EXCEEDED.value) in codes_of(document)
        # pylint: disable=protected-access
        problems = SemanticChecks._heat_pump_scop(document["house"])
        assert [(problem.path, problem.code) for problem in problems] == [
            (f"house.heating.{key}", ProblemCode.HEATING_SCOP_NOT_FINITE)
        ]

    def test_every_new_leaf_is_refused_at_an_unknown_place(self) -> None:
        """The blocks are where the specification puts them; nowhere else accepts the names."""
        document = mockup()
        self._at(document, "house.building")["heatpump_scop_en14825_w35"] = 3.4
        self._at(document, "house.occupancy")["installation_year"] = 2003

        problems = codes_of(document)
        assert ("house.building.heatpump_scop_en14825_w35", ProblemCode.KEY_UNKNOWN.value) in problems
        assert ("house.occupancy.installation_year", ProblemCode.KEY_UNKNOWN.value) in problems

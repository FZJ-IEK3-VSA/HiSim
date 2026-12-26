"""T-NIY and T-CAP: the list is honest in both directions, and the document says what runs do.

**T-NIY** is the fail-loud rule of §1.6 in test form. Over the whole probe set: every
``not_implemented_yet`` report line carries a note (which can only come from an entry, because
the only way to write such a line is to ask the list for one), and every entry of
``not_implemented_yet.yaml`` is reached by at least one probe. An entry nothing reaches is
either an omission somebody has since implemented -- delete it -- or a sentence about a request
nobody can send, which is a promise no run can keep.

**T-CAP** is the tally: the document's measure-level counts, computed from the probes rather
than declared, compared against the frontend side's §4.2 table adjusted for decision D-D. D-D
moves five measures the spec counted as implemented onto the list, because the recorded twins
had no night-setback group, no air conditioner and no energy management system without a
battery.
"""

from typing import Any, ClassVar, Dict, List, Optional, Set

import copy
import dataclasses
import pytest

from hisim.renovisor.capabilities import (
    Aggregation,
    CapabilityDocument,
    ConditionLevel,
    Conditions,
    FieldShape,
    Probe,
    ProbeKind,
    ProbeResult,
    ProbeRunner,
    ProbeSet,
    Refusals,
    SchemaLeaves,
    value_key,
)
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import (
    Bound,
    Bounds,
    CatalogueTable,
    InventorySchema,
    ProblemCode,
    Request,
    RequestError,
    ValueType,
)
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus

#: The tally of §4.2 as decision D-D leaves it. The frontend side's spec counted 16 / 9 / 7;
#: `air_conditioners`, `temperature_control_system` and
#: `optimize_behaviour_for_self_consumption_of_pv` move to the list because the twins have no
#: group for them, which is three measures off `supported` and one off `approximated`. Contract
#: PR #10 (2026-09-22) then gave `cavity_wall_insulation`, `basement_internal_insulation` and
#: `top_floor_ceiling_insulation` a `material` option: the translator stopped picking their
#: material itself, and the three move from `approximated` to `supported` (15 / 7 became 18 / 4).
#: hisim-7hq9 and hisim-l56w (2026-09-26) then reported `hot_water_system.supply` and
#: `solar_thermal_system.supplies` honestly: every twin makes the hot water on its generator and
#: feeds the collector into the hot-water storage alone, so no value of either option selects
#: anything and both measures move from `supported` to `approximated` (18 / 4 became 16 / 6).
#: Contract 12da9bb (route E, 2026-12-04) renamed seven measures, outside_shading to window_shading
#: among them, and added eighteen more, every one of them on the list (10 became 28). Two
#: measures gained an `everyone` option HiSim does not read -- cavity_wall_insulation its
#: `fill_extent_in_percent`, temperature_setpoints its `cooling_setpoint_in_celsius` -- so a request
#: stating it gets an approximated measure, and both move from `supported` to `approximated`
#: (16 / 6 became 14 / 8). The two basement wall measures keep their layer on the floor, since neither
#: the catalogue (`envelope_element: none`) nor HiSim's building has a basement-wall element, and
#: say so: both move from `supported` to `approximated` (14 / 8 became 12 / 10). Route E step 4e
#: (2026-12-05) reads a planned cavity fill's extent, and cavity_wall_insulation moves back to
#: `supported` (12 / 10 became 13 / 9). Step 4g models two of route E's new insulation measures:
#: internal_thermal_plaster_insulation is `supported`, a layer like the dry lining's, and
#: room_in_roof_insulation `approximated`, one layer on the whole roof (13 / 9 / 28 became 14 / 10 / 26);
#: external_foundation_insulation stays on the list. Contract 7df3b02 (2026-12-10) replaced
#: electric_vehicle by vehicles, every car of the household, which is on the list as its
#: predecessor was (14 / 10 / 26 unchanged). Contract a2dc2f4 (2026-12-14) made `solar_thermal_system.supplies`
#: an `advanced` option, and only `basic` options decide a measure's status (owner decision of 2026-12-14), so the
#: `dhw_only` the twins wire whatever the request says no longer approximates the collector, which moves from
#: `approximated` to `supported` (14 / 10 / 26 became 15 / 9 / 26). The five assessments with Irish cost rows
#: (batch 2026-12-21_ie_assessments) left the list and are `supported` (15 / 9 / 26 became 20 / 9 / 21).
#: The heating controls and the radiator reflector panels got Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 9 / 21 became 20 / 11 / 19).
#: The white appliances got Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 11 / 19 became 20 / 12 / 18).
#: The cars, priced as their home charger, got Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 12 / 18 became 20 / 13 / 17).
#: Air tightness measures and foundation insulation got researched Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 13 / 17 became 20 / 15 / 15).
#: The facade finishes and the roof coverings got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 15 / 15 became 20 / 17 / 13).
#: The window shading and the removable window covers got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 17 / 13 became 20 / 19 / 11).
#: The ventilation systems and the sealing of air leaks by the household got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 19 / 11 became 20 / 21 / 9).
#: The dehumidifiers and the air conditioners got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 21 / 9 became 20 / 23 / 7).
#: The air conditioners are simulated since, and stay `approximated`: an evaporative cooler is only priced, and a unit with
#: several indoor units is simulated as one.
#: Hydraulic balancing, LED lighting and the small wind and hydro generators got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 23 / 7 became 20 / 26 / 4).
#: The removal of a chimney got Irish cost rows and is `approximated`,
#: since its effect is not simulated (20 / 26 / 4 became 20 / 27 / 3).
#: The consumer unit and the survey of wooden beam ends got Irish cost rows and are `supported`,
#: since they change no energy use (20 / 27 / 3 became 22 / 27 / 1).
EXPECTED_TALLY: Dict[str, int] = {"supported": 22, "approximated": 27, "not_implemented_yet": 1}

#: The measures the list carries at measure level, which is what the tally above counts.
EXPECTED_NOT_IMPLEMENTED = {
    "optimize_behaviour_for_self_consumption_of_pv",
    # Contract 12da9bb's measures HiSim has no model for, economics-only (EconomicsOnly.SPECS) and listed until priced.
}


def _missing_options(measure_id: str, options: Dict[str, Any]) -> Set[str]:
    """Return the options the validation names ``measure.option.missing`` for a package of one measure stating *options*."""
    request = ProbeSet.anchor()
    request["package"] = {"measures": [{"id": measure_id, "options": options}]}
    try:
        Request.parse(request)
    except RequestError as error:
        prefix = "package.measures[0].options."
        return {
            problem.path[len(prefix):]
            for problem in error.problems
            if problem.code is ProblemCode.MEASURE_OPTION_MISSING and problem.path.startswith(prefix) and "." not in problem.path[len(prefix):]
        }
    return set()


def _published(document: CapabilityDocument) -> List[str]:
    """Return the varied request paths some probe of the document's run translated, cost lines aside.

    Those are the paths the document has to carry an entry for: a leaf all of whose probes the
    request's checks refused never reached a mapping report.
    """
    translated = {
        str(result.probe.subject) for result in document.results
        if result.probe.kind is ProbeKind.FIELD and not result.refused
    }
    return [
        path for path in ProbeSet.varied_fields()
        if path in translated and not path.startswith(Aggregation.PACKAGE_PREFIX)
    ]


def _bound_of(path: str) -> Dict[str, Any]:
    """Return the bound one request path publishes, in the document's keywords: HiSim's table, else the schema leaf's.

    An occurrence option is bounded by its measure item as the building's (``Bounds.of_item`` with
    ``stage_zero``), any other inventory leaf by its path. Where the table has no entry, the bound
    keywords of the leaf as :meth:`SchemaLeaves.settable` enumerates it stand -- the walker that
    lists the fields, not the one :meth:`Aggregation.field_bound` reads; a leaf neither bounds gives ``{}``.
    """
    item = InventoryPaths.measure_item(path)
    bound = Bounds.of_item(item, stage_zero=True) if item is not None else Bounds.of_path(path)
    if bound is not None:
        return bound.published()
    leaf = dict(SchemaLeaves.settable()).get(path, {})
    return {keyword: leaf[keyword] for keyword in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum") if keyword in leaf}


def _refused_values(document: CapabilityDocument) -> Dict[str, List[Any]]:
    """Return, per field, the values whose field probe the request validation refused."""
    refused: Dict[str, List[Any]] = {}
    for result in document.results:
        if result.probe.kind is ProbeKind.FIELD and result.refused:
            refused.setdefault(str(result.probe.subject), []).append(value_key(result.probe.value))
    return refused


class TestNumericOptionsProbes:
    """A numeric option publishes the inclusive ends of HiSim's bound for a planned measure, never a probe point."""

    @pytest.mark.renovisor_probes
    def test_an_option_publishes_the_inclusive_ends_of_its_bound(self, document: CapabilityDocument) -> None:
        """T-CAP: an option's minimum and maximum are its bound's inclusive ends; an exclusive or open end publishes nothing."""
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            for option in entry["options"]:
                spec = CatalogueTable.option(measure_id, option["name"])
                assert spec is not None
                bound = Bounds.of_item(f"{measure_id}.{spec.name}", stage_zero=False)
                numeric = spec.values is None and spec.value_type in (ValueType.INTEGER, ValueType.NUMBER)
                expected = {
                    key: value for key, value in (bound.published() if bound is not None and numeric else {}).items()
                    if key in ("minimum", "maximum")
                }
                assert {key: option[key] for key in ("minimum", "maximum") if key in option} == expected, (measure_id, spec.name)

    @pytest.mark.renovisor_probes
    def test_a_private_probe_point_never_reaches_the_document(self, document: CapabilityDocument) -> None:
        """An option the table leaves open at an end is probed at points of HiSim's choosing, which publish nothing."""
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}

        def option(qualified: str) -> Dict[str, Any]:
            measure_id, name = qualified.split(".")
            return dict(next(entry for entry in measures[measure_id]["options"] if entry["name"] == name))

        assert not {"minimum", "maximum"} & set(option("window_shading.area_in_m2"))
        assert {"minimum": 16, "maximum": 35}.items() <= option("temperature_setpoints.cooling_setpoint_in_celsius").items()


class TestNumericFieldsProbes:
    """A numeric field publishes HiSim's own bounds table, else the schemas' bounds, never its probe points (PR #807)."""

    @pytest.mark.renovisor_probes
    def test_a_numeric_field_publishes_exactly_the_bounds_table(self, document: CapabilityDocument) -> None:
        """T-CAP: each bound keyword of the table's entry, under its own name; nothing invented, no ``values``."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        shapes = ProbeSet.field_shapes()  # about 3 s a call: read once, not per path
        numeric = [path for path in _published(document) if shapes.get(path) is FieldShape.NUMERIC and path in fields]
        assert numeric
        for path in numeric:
            entry = fields[path]
            assert "values" not in entry, path
            published = {key: entry[key] for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum") if key in entry}
            assert published == _bound_of(path) == Aggregation.field_bound(path), path

    @pytest.mark.renovisor_probes
    def test_the_exclusive_bounds_of_the_table_are_published(self, document: CapabilityDocument) -> None:
        """A U-value is published with exclusiveMinimum 0; finite D35 bounds are pinned in ``test_request_bounds``."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}

        assert fields["home_inventory.building_config.envelope_details.roof.u_value_in_watt_per_m2_per_kelvin"]["exclusiveMinimum"] == 0

    @pytest.mark.renovisor_probes
    def test_only_a_probed_numeric_field_carries_bounds(self, document: CapabilityDocument) -> None:
        """A bound on any other entry would be one nobody derived from the table."""
        numeric = {path for path, shape in ProbeSet.field_shapes().items() if shape is FieldShape.NUMERIC}
        for entry in document.body["fields"]:
            if set(entry) & {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}:
                assert entry["path"] in numeric, entry["path"]

    @pytest.mark.renovisor_probes
    def test_an_enumerated_field_lists_every_value_but_the_refused_ones(self, document: CapabilityDocument) -> None:
        """Every value of an enumerated field is listed in the plan's order, a value the validation refused as ``unsupported`` (0.6.0)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        refused = _refused_values(document)
        for path, (values, shape) in ProbeSet.field_plan().items():
            if shape is not FieldShape.ENUMERATED or path not in fields or "values" not in fields[path]:
                continue
            assert [value_key(value["value"]) for value in fields[path]["values"]] == [value_key(value) for value in values], path
            unsupported = [value_key(value["value"]) for value in fields[path]["values"] if value["status"] == "unsupported"]
            assert sorted(map(str, unsupported)) == sorted(map(str, refused.get(path, []))), path
            assert "minimum" not in fields[path] and "maximum" not in fields[path], path

    @pytest.mark.renovisor_probes
    def test_every_enum_declared_inventory_field_is_probed_per_value(self, document: CapabilityDocument) -> None:
        """An inventory enum the document lists without ``values`` would hide which values run."""
        enums = {ProbeSet.concrete(path): leaf for path, leaf in SchemaLeaves.settable() if "enum" in leaf}
        shapes = ProbeSet.field_shapes()
        for entry in document.body["fields"]:
            leaf = enums.get(entry["path"])
            if leaf is not None:
                assert shapes.get(entry["path"]) is FieldShape.ENUMERATED, entry["path"]
                accepted = [value["value"] for value in entry["values"]]
                assert accepted == [value for value in leaf["enum"] if value in accepted], entry["path"]

    @pytest.mark.renovisor_probes
    def test_a_country_without_a_typology_is_listed_unsupported(
        self, document: CapabilityDocument
    ) -> None:
        """``ES`` is refused (``location.country.unsupported``): listed with that code beside the two that run (0.6.0)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        values = {value["value"]: value for value in fields["home_inventory.location.country_code"]["values"]}

        assert list(values) == ["IE", "NL", "ES"]
        assert (values["ES"]["status"], values["ES"]["problem_code"]) == ("unsupported", "location.country.unsupported")

    @pytest.mark.renovisor_probes
    def test_a_free_text_field_publishes_neither_values_nor_bounds(self, document: CapabilityDocument) -> None:
        """The postcode is a string: its probe counts towards the field's status and nothing else."""
        entry = {entry["path"]: entry for entry in document.body["fields"]}["home_inventory.location.eircode_or_postcode"]

        assert entry["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert not set(entry) & {"values", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}

    @pytest.mark.renovisor_probes
    def test_every_varied_leaf_some_probe_translated_is_in_the_document(self, document: CapabilityDocument) -> None:
        """Only a leaf whose every probe was refused is absent; a list is published per record; a cost line never shows.

        A leaf the report accounts for by its occurrence's own line (an unsized battery's) has no entry of its
        own; that gap is pinned by :meth:`test_a_stated_battery_health_has_an_entry_of_its_own`.
        """
        fields = {entry["path"] for entry in document.body["fields"]}

        def covered(path: str) -> bool:
            if any(field == path or field.startswith(f"{path}[") for field in fields):
                return True
            parent = path.rsplit(".", 1)[0]
            return parent.startswith("home_inventory.already_performed_measures.") and parent in fields

        assert [path for path in _published(document) if not covered(path)] == []
        assert not {path for path in fields if path.startswith(Aggregation.PACKAGE_PREFIX)}

    @pytest.mark.renovisor_probes
    def test_a_stated_battery_health_has_an_entry_of_its_own(self, document: CapabilityDocument) -> None:
        """A stated leaf is accounted for by a line about itself, not by its occurrence's line about another value."""
        fields = {entry["path"] for entry in document.body["fields"]}

        assert "home_inventory.already_performed_measures.battery_system.state_of_health_in_percent" in fields

    @pytest.mark.renovisor_probes
    def test_the_conditioned_floor_area_publishes_the_range_hisim_simulates(
        self, document: CapabilityDocument
    ) -> None:
        """The table's 20-1000 m² (renovisorissues #75), both ends inclusive and nothing else."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        conditioned = fields[InventoryPaths.CONDITIONED_FLOOR_AREA]

        assert Bounds.of_path(InventoryPaths.CONDITIONED_FLOOR_AREA) == Bound(20, 1000, origin="renovisorissues #75")
        assert (conditioned["minimum"], conditioned["maximum"]) == (20, 1000)
        assert "exclusiveMinimum" not in conditioned and "exclusiveMaximum" not in conditioned


class TestTheVersionSixDocumentProbes:
    """What measure-capabilities 0.6.0 adds (beads hisim-capability-refused-values-d3a8, hisim-capability-option-scope-27c4)."""

    @pytest.mark.renovisor_probes
    def test_every_option_says_its_access_level_and_whether_a_request_must_state_it(self, document: CapabilityDocument) -> None:
        """``access_level`` is the catalogue's; ``required`` is what the validation refuses a measure without.

        Read from the validation, not from the expression the document is built with: a package
        stating exactly what the document asks for is accepted, and one that leaves out a
        ``required`` option is refused for it.
        """
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            specs = {spec.name: spec for spec in CatalogueTable.options_of(measure_id)}
            for option in entry["options"]:
                assert option["access_level"] == specs[option["name"]].access_level.value
            required = [str(option["name"]) for option in entry["options"] if option["required"]]
            complete = {name: ProbeSet.first_value(measure_id, specs[name]) for name in required}
            assert not _missing_options(measure_id, complete), measure_id
            for name in required:
                assert name in _missing_options(measure_id, {key: value for key, value in complete.items() if key != name}), (measure_id, name)

    @pytest.mark.renovisor_probes
    def test_a_required_option_hisim_does_not_act_on_says_so_in_its_note(self, document: CapabilityDocument) -> None:
        """0.6.0: a ``required`` and ``not_implemented_yet`` option's note says it is required; a window's frame material is one."""
        flagged = [
            (entry["measure_id"], option["name"])
            for entry in document.body["measures"]
            for option in entry["options"]
            if option["required"] and option["status"] == "not_implemented_yet"
        ]
        options = {(entry["measure_id"], option["name"]): option for entry in document.body["measures"] for option in entry["options"]}

        assert ("windows", "frame_material") in flagged and ("external_doors", "frame_material") in flagged
        assert all(options[key]["note"].endswith(Aggregation.REQUIRED_ANYWAY) for key in flagged)
        assert not any(
            option.get("note", "").endswith(Aggregation.REQUIRED_ANYWAY) for key, option in options.items() if key not in flagged
        )

    @pytest.mark.renovisor_probes
    def test_a_planned_pv_system_states_its_faces_and_no_measure_has_an_either_or_group(self, document: CapabilityDocument) -> None:
        """Contract a2dc2f4 took the roof share away, so the face records are ``required``; ``required_one_of`` is gone (owner, 2026-12-14)."""
        [entry] = [entry for entry in document.body["measures"] if entry["measure_id"] == "photovoltaic_system"]
        options = {option["name"]: option for option in entry["options"]}

        assert set(options) == {"faces"} and options["faces"]["required"]
        assert all("required_one_of" not in other for other in document.body["measures"])

    @pytest.mark.renovisor_probes
    def test_every_refused_value_is_listed_with_its_problem_code(self, document: CapabilityDocument) -> None:
        """The country ES, the building's unsupported states and generators each carry the code the validation refuses them with."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        expected = {
            ("home_inventory.location.country_code", "ES"): "location.country.unsupported",
            ("home_inventory.already_performed_measures.heating_system.type_of_system", "micro_chp"): "heating.type_of_system.unsupported",
            ("home_inventory.already_performed_measures.heat_distribution_system.type_of_system", "warm_air_heating"): (
                "heat_distribution.type_of_system.unsupported"
            ),
            ("home_inventory.already_performed_measures.heating_system", "none"): "inventory.state.unsupported",
            ("home_inventory.already_performed_measures.hot_water_system", "none"): "inventory.state.unsupported",
        }
        for (path, value), code in expected.items():
            [listed] = [item for item in fields[path]["values"] if item["value"] == value]
            assert (listed["status"], listed["problem_code"], listed["substitution"]) == ("unsupported", code, False)

    @pytest.mark.renovisor_probes
    @pytest.mark.parametrize("key", ["scop_en14825_w35", "scop_en14825_w55"])
    def test_a_rated_scop_is_announced_unsupported_beside_every_generator_that_is_no_heat_pump(
        self, document: CapabilityDocument, key: str
    ) -> None:
        """Both SCOP keys carry ``heating.scop.not_a_heat_pump`` beside each of the fifteen generators the validation refuses them on."""
        generator = "home_inventory.already_performed_measures.heating_system.type_of_system"
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        refused_beside = {
            term["in"][0]
            for condition in fields[f"home_inventory.already_performed_measures.heating_system.{key}"]["conditions"]
            if (condition["status"], condition.get("problem_code")) == ("unsupported", "heating.scop.not_a_heat_pump")
            for term in condition["when"]
            if term["path"] == generator
        }
        heat_pumps = {member.value for member in HeatGenerator.heat_pumps()}

        assert refused_beside == set(ProbeSet.field_plan()[generator][0]) - heat_pumps
        assert len(refused_beside) == 15

    @pytest.mark.renovisor_probes
    def test_a_refusal_that_depends_on_two_values_is_announced_nowhere(self, document: CapabilityDocument) -> None:
        """A W55 SCOP or output above W35 and a set point at the emitters' return are problems only: nothing announces them.

        No entry, condition or bound carries their codes, on the building's generator or a planned one.
        A term states one value, so the document cannot say "below the other leaf's value" (owner
        decision 2026-12-09, bead hisim-capability-relational-rules-9ba5).
        """
        relational = {
            ProblemCode.HEATING_SCOP_W55_ABOVE_W35.value,
            ProblemCode.HEATING_POWER_W55_ABOVE_W35.value,
            ProblemCode.HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN.value,
        }
        codes: Set[Any] = set()
        bounded: List[Dict[str, Any]] = []
        for entry in [*document.body["fields"], *document.body["measures"]]:
            nested = [entry, *entry.get("values", [])]
            for option in entry.get("options", []):
                nested.extend([option, *option.get("values", [])])
            for item in nested:
                for announcement in [item, *item.get("conditions", [])]:
                    codes.add(announcement.get("problem_code"))
                bounded.extend(condition for condition in item.get("conditions", []) if "minimum" in condition or "maximum" in condition)

        assert not codes & relational
        assert not bounded

    @pytest.mark.renovisor_probes
    def test_every_value_a_schema_enum_declares_is_listed_null_included(self, document: CapabilityDocument) -> None:
        """0.6.0: a declared value missing from ``values`` makes the document invalid, so ``climate_type`` lists null as well."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        missing: List[Any] = []
        nullable: List[str] = []
        for generic, leaf in SchemaLeaves.settable():
            if "enum" not in leaf or "x-occurrence" in leaf or "x-option" in leaf:
                continue
            path = ProbeSet.concrete(generic)
            listed = {value_key(item["value"]) for item in fields[path].get("values", [])}
            missing.extend((path, value) for value in leaf["enum"] if value_key(value) not in listed)
            if None in leaf["enum"]:
                nullable.append(path.rsplit(".", 1)[1])

        assert not missing
        assert {"climate_type", "attic", "basement", "shape", "wall_type", "travel_route_set"} <= set(nullable)
        assert len(nullable) == 9


class TestAnUnsupportedValueIsRefusedInEveryRequestProbes:
    """``unsupported`` is a value the validation refuses whatever else a request states (owner decision 2026-12-05)."""

    #: The two values refused beside the anchor only, each with the change beside which it is accepted.
    CONDITIONAL: ClassVar[Dict[str, Any]] = {
        "MFH on a Dutch house": (
            "home_inventory.building_config.general.tabula_building_type", "MFH", "home_inventory.location.country_code", "NL",
        ),
        "no emitters beside direct electric heating": (
            "home_inventory.already_performed_measures.heat_distribution_system", InventorySchema.NOT_PERFORMED,
            "home_inventory.already_performed_measures.heating_system.type_of_system", "electric_heating",
        ),
    }

    @pytest.mark.renovisor_probes
    @pytest.mark.parametrize("case", sorted(CONDITIONAL))
    def test_the_document_lists_it_as_an_accepted_value(self, document: CapabilityDocument, case: str) -> None:
        """MFH and a house without emitters carry the status their probe was translated with, never ``unsupported``."""
        path, value, _, _ = self.CONDITIONAL[case]
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        [listed] = [item for item in fields[path]["values"] if item["value"] == value]

        assert listed["status"] != "unsupported" and "problem_code" not in listed


@pytest.mark.renovisor_probes
class TestEveryConditionHolds:
    """Each announced condition is what a request stating its terms gets, and needs every term it names.

    For each condition the request is the probe the document measured the entry with -- the field's
    or option's value probe, the measure's probe -- with the condition's terms written on top, and
    nothing else but what makes a term's value legal at all, the setup a pair states for it
    (:attr:`Probe.setup`: ``electric_storage_heater`` is stated with its own hot water, which no term
    names). An option whose condition names the option's own value (a boolean, which has no value
    entries) is measured with its probe of another value, so that the term is written over it; a
    condition on an occurrence key, whose listed values are none and null, with the occurrence ``{}``. The
    pipeline is the probe set's (validation, apply, translate). A condition holds when that request
    is refused with its ``problem_code`` at the entry's leaf (``unsupported``), or translated with
    the entry's line in its status and note. With any one term left out, the condition must no
    longer hold: a term that changes nothing, such as a key the probe set only states to make the
    other change legal, would narrow the announcement to requests that state it.
    """

    @staticmethod
    def _cases(document: CapabilityDocument) -> List[Any]:
        """Return ``(probe, level, leaf, condition)`` per announced condition, the probe the entry was measured with."""
        probes = list(ProbeSet.build())

        def field_probe(subject: str, value: Any = None, other_than: Optional[List[Any]] = None) -> Probe:
            return next(
                probe for probe in probes
                if probe.kind in (ProbeKind.FIELD, ProbeKind.OPTION) and probe.subject == subject
                and (value is None or value_key(probe.value) == value_key(value))
                and (other_than is None or value_key(probe.value) != value_key(other_than[0]))
            )

        cases: List[Any] = []
        occurrence_prefix = f"{InventoryPaths.MEASURES}."
        for entry in document.body["fields"]:
            path = str(entry["path"])
            is_occurrence = path.startswith(occurrence_prefix) and "." not in path[len(occurrence_prefix):]
            for condition in entry.get("conditions", []):
                probe = field_probe(path)
                if is_occurrence and entry.get("values"):
                    # A condition on an occurrence key holds for {} (which has no value entry of its own; the
                    # probe set states an occurrence key only as none and null, both listed), on the anchor
                    # (none's probe states electric heating first, which would be a term).
                    key = path[len(ProbeSet.INVENTORY_PREFIX):]
                    probe = dataclasses.replace(probe, name=f"field:{key}={{}}", inventory={key: {}}, setup=())
                cases.append((probe, ConditionLevel.OPTION, (path, None), condition))
            for item in entry.get("values", []):
                for condition in item.get("conditions", []):
                    cases.append((field_probe(path, item["value"]), ConditionLevel.VALUE, (path, None), condition))
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            measure = next(probe for probe in probes if probe.name == f"measure:{measure_id}")
            for condition in entry.get("conditions", []):
                cases.append((measure, ConditionLevel.MEASURE, (measure_id, None), condition))
            for option in entry["options"]:
                subject = f"{measure_id}.{option['name']}"
                own = f"{Conditions.MEASURE_PREFIX}{measure_id}].options.{option['name']}"
                for condition in option.get("conditions", []):
                    stated = next((term["in"] for term in condition["when"] if term["path"] == own), None)
                    cases.append((field_probe(subject, other_than=stated), ConditionLevel.OPTION, (measure_id, option["name"]), condition))
                for item in option.get("values", []):
                    for condition in item.get("conditions", []):
                        cases.append((field_probe(subject, item["value"]), ConditionLevel.VALUE, (measure_id, option["name"]), condition))
        return cases

    @staticmethod
    def _with_terms(probe: Probe, terms: List[Dict[str, Any]]) -> Probe:
        """Return *probe* with each term's value written on top: an inventory leaf by its path, a package option in its entry.

        An inventory term's value comes with its setup, what :meth:`ProbeSet.prelude` states first for
        it and neither the probe nor another term states, as a pair carries it (:attr:`Probe.setup`).
        """
        inventory = dict(probe.inventory)
        measures = [copy.deepcopy(dict(entry)) for entry in probe.measures or []]
        leaves = {str(term["path"])[len(ProbeSet.INVENTORY_PREFIX):] for term in terms}
        for term in terms:
            if str(term["path"]).startswith(ProbeSet.INVENTORY_PREFIX):
                setup = ProbeSet.prelude(str(term["path"]), term["in"][0]).inventory
                inventory.update({key: value for key, value in setup.items() if key not in probe.inventory and key not in leaves})
        for term in terms:
            path, value = str(term["path"]), term["in"][0]
            if path.startswith(Conditions.MEASURE_PREFIX):
                measure_id, _, rest = path[len(Conditions.MEASURE_PREFIX):].partition("]")
                entry = next((entry for entry in measures if entry["id"] == measure_id), None)
                if entry is None:
                    entry = ProbeSet.package(measure_id)
                    measures.append(entry)
                entry["options"][rest[len(".options."):]] = value
            else:
                inventory[path[len(ProbeSet.INVENTORY_PREFIX):]] = value
        return dataclasses.replace(probe, name=f"{probe.name}+terms", inventory=inventory, measures=measures or probe.measures)

    @staticmethod
    def _holds(result: ProbeResult, level: ConditionLevel, leaf: Any, condition: Dict[str, Any]) -> bool:
        """Return whether one request's outcome is what *condition* announces for the entry at *leaf*."""
        owner, option = leaf
        if condition["status"] == Refusals.UNSUPPORTED:
            path = f".options.{option}" if option is not None else owner
            return any(
                code == condition["problem_code"] and (problem_path.endswith(path) if option is not None else problem_path == path)
                for problem_path, code, _ in result.refusals
            )
        if result.refused:
            return False
        if level is ConditionLevel.MEASURE:
            status, note = result.measures[owner][:2]
        elif option is not None:
            status, note = result.measures[owner][2][option]
        else:
            status, note = result.fields[owner]
        word = level.word(status)
        return bool(word == condition["status"] and (note or f"{word} when the request also states {Conditions.describe(condition['when'])}") == condition["note"])

    def test_every_condition_holds_for_its_terms_and_needs_each_of_them(self, document: CapabilityDocument) -> None:
        """Every condition holds on the probe it qualifies plus its terms, and none holds with a term left out."""
        runner = ProbeRunner()
        measured = {result.probe.name: result for result in document.results}
        failures = []
        cases = self._cases(document)
        for probe, level, leaf, condition in cases:
            terms = list(condition["when"])
            [stated] = runner.run([self._with_terms(probe, terms)])
            if not self._holds(stated, level, leaf, condition):
                failures.append(("does not hold", probe.name, condition))
            for index, term in enumerate(terms):
                rest = terms[:index] + terms[index + 1:]
                # Recorded probes must be looked up in measured (so a missing/renamed probe raises KeyError);
                # only the synthetic {} occurrence probe has no recorded entry and runs fresh.
                if not rest and not probe.name.endswith("={}"):
                    [without] = [measured[probe.name]]
                else:
                    [without] = runner.run([self._with_terms(probe, rest)])
                if self._holds(without, level, leaf, condition):
                    failures.append((f"holds without {term}", probe.name, condition))

        assert len(cases) == 214
        assert not failures

"""The air conditioner of a RenoVisor house: whether it is simulated, how large and efficient it is, and what the report says.

A unit with a refrigerant is written as the assembly ``cooling/air_conditioner``. An evaporative cooler is priced and
not simulated. The last tests simulate a summer day and a winter day.
"""

import copy
import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pandas as pd
import pytest

from hisim.components.air_conditioner import AirConditionerConfig
from hisim.config import ComponentID
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.bridge import _merge_context
from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.energy_system.executor import run_energy_system
from hisim.loadtypes import AirConditionerType
from hisim.renovisor.cooling import AirConditioning
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import ProblemCode, Request, RequestError
from hisim.renovisor.run import Calculation, ExitCode
from hisim.renovisor.simulation import Period
from hisim.renovisor.translate import TranslatedSystem
from hisim.renovisor.translate_editor import default_assembly_resolver
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus
from hisim.subcomponents.air_conditioner_rating import AirConditionerRatingPoint
from tests.renovisor.test_translate import baseline, config_of, translate


class Units:
    """Air conditioners as a request states them, and the houses that have them."""

    #: The name of the unit in the translated file.
    UNIT: ClassVar[str] = "cooling-AirConditioner"
    #: Where the inventory states the house's own unit.
    OCCURRENCE: ClassVar[str] = "already_performed_measures.air_conditioners"
    SET_POINTS: ClassVar[str] = "already_performed_measures.temperature_setpoints"
    GENERATOR: ClassVar[str] = "already_performed_measures.heating_system.type_of_system"

    @staticmethod
    def point(outdoor_temperature_in_celsius: float, efficiency: float, capacity_in_watt: float) -> Dict[str, float]:
        """Return one rating point."""
        return {
            "outdoor_temperature_in_celsius": outdoor_temperature_in_celsius, "efficiency": efficiency, "capacity_in_watt": capacity_in_watt,
        }

    @classmethod
    def house(cls, options: Optional[Mapping[str, Any]], changes: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """Return the mockup's house with the unit, or without one for None, and with further inventory keys changed."""
        return baseline({cls.OCCURRENCE: options, **(changes or {})})

    @staticmethod
    def planned(options: Mapping[str, Any], document: Mapping[str, Any]) -> Dict[str, Any]:
        """Return a document whose package plans the unit."""
        with_plan = copy.deepcopy(dict(document))
        with_plan["package"]["measures"].append({"id": "air_conditioners", "options": copy.deepcopy(dict(options))})
        return with_plan

    @staticmethod
    def option_line(system: TranslatedSystem, option: str) -> Tuple[ReportStatus, Optional[str]]:
        """Return the status and the note of one option of the planned unit."""
        measure = next(line for line in system.report.measures() if line["id"] == "air_conditioners")
        found = next(line for line in measure["options"] if line["name"] == option)
        return ReportStatus(found["status"]), found.get("note")

    @classmethod
    def purchases(cls, system: TranslatedSystem) -> Dict[str, ComponentCostFacts]:
        """Return the cost facts of every air conditioner the engine prices, by subject, as a run merges them."""
        assert system.economic_context is not None
        twin = RealizedTwin.of(system.model)
        facts = {name: twin.facts_of_component(name) for name, _, _ in twin.components}
        inputs = EvaluationInputs(
            simulation_year=2026, simulated_period_fraction=1.0,
            cost_facts=[SubjectCostFacts(name, found) for name, found in facts.items() if found is not None],
        )
        _merge_context(inputs, copy.deepcopy(system.economic_context))
        found_units = [item for item in inputs.cost_facts if "air_conditioners" in item.subject or item.subject == cls.UNIT]
        assert len({item.subject for item in found_units}) == len(found_units)
        return {item.subject: item.facts for item in found_units}


@pytest.mark.base
class TestCoolingUnit:
    """What HiSim reads out of an occurrence's options."""

    @pytest.mark.parametrize(
        "options, expected",
        [
            (None, (False, False)),
            ({"type_of_system": "evaporative_cooling"}, (False, False)),
            ({"type_of_system": "evaporative_cooling", "cooling_rating_points": [Units.point(35, 12.0, 4000)]}, (False, False)),
            ({"type_of_system": "split", "heating_rating_points": [Units.point(7, 4.0, 4000)]}, (True, True)),
            ({}, (True, True)),
            ({"type_of_system": "vrf", "cooling_rating_points": [Units.point(35, 3.0, 7000)]}, (True, False)),
            ({"cooling_rating_points": [Units.point(35, 3.0, 3500)], "heating_rating_points": [Units.point(7, 4.0, 4000)]}, (True, False)),
        ],
        ids=["no unit", "evaporative", "evaporative with a point", "heating points only", "nothing stated", "vrf", "cools and heats"],
    )
    def test_every_unit_with_a_refrigerant_is_simulated(self, options: Optional[Mapping[str, Any]], expected: Tuple[bool, bool]) -> None:
        """Whether the unit is simulated and whether it is sized for the house: heating points do not say how much a unit cools."""
        assert (CoolingUnit.is_simulated(options), CoolingUnit.is_sized_for_the_house(options)) == expected

    def test_a_stated_point_is_the_unit(self) -> None:
        """Its capacity and efficiency at 35 °C are taken unchanged; without a point there is no stated unit."""
        options = {"cooling_rating_points": [Units.point(35, 3.2, 3300)]}
        unit = CoolingUnit.stated(options)
        assert (unit.nominal_cooling_power_in_watt, unit.cooling_points, unit.design_load_in_watt) == (3300.0, (Units.point(35.0, 3.2, 3300.0),), None)
        assert (CoolingUnit.stated_capacity_in_watt(options), CoolingUnit.stated_capacity_in_watt({})) == (3300.0, None)
        with pytest.raises(ValueError, match="states no cooling_rating_points"):
            CoolingUnit.stated({})

    @pytest.mark.parametrize(
        "load_in_watt, expected_in_watt",
        [
            (0.0, 2000.0), (2000.0, 2000.0), (2000.1, 2500.0), (3430.0, 3500.0), (4254.0, 5000.0), (5000.1, 7100.0), (7100.0, 7100.0),
            (7100.1, 7500.0), (7500.0, 7500.0), (7500.1, 8000.0), (49800.0, 50000.0), (65210.0, 50000.0),
        ],
    )
    def test_the_smallest_size_that_covers_the_load_is_taken(self, load_in_watt: float, expected_in_watt: float) -> None:
        """Above 7.1 kW the sizes go in steps of 0.5 kW, up to the 50 kW HiSim simulates."""
        unit = CoolingUnit.for_load(load_in_watt, AirConditionerType.VRF)
        assert (unit.nominal_cooling_power_in_watt, unit.design_load_in_watt) == (expected_in_watt, load_in_watt)

    @pytest.mark.parametrize("temperatures, chosen", [((20, 30, 40), 40), ((20, 33, 40), 33), ((25,), 25), ((46, 35), 35)])
    def test_the_point_nearest_35_degrees_counts(self, temperatures: Tuple[int, ...], chosen: int) -> None:
        """At the same distance the warmer point counts."""
        point = CoolingUnit.nominal_point({"cooling_rating_points": [Units.point(value, 3.0, 1000 + value) for value in temperatures]})
        assert point is not None and point["outdoor_temperature_in_celsius"] == chosen

    @pytest.mark.parametrize("outdoor_in_celsius, efficiency, expected", [(35, 3.0, 3.0), (25, 5.0, 10.0 / 3.0), (45, 3.0, 4.0)])
    def test_the_efficiency_is_converted_to_35_degrees(self, outdoor_in_celsius: float, efficiency: float, expected: float) -> None:
        """The refrigerant is lifted by 20 K at 25 °C, 30 K at 35 °C and 40 K at 45 °C; the efficiency is inversely proportional to that."""
        assert CoolingUnit.rated_efficiency(Units.point(outdoor_in_celsius, efficiency, 2000)) == pytest.approx(expected)

    def test_the_smallest_unit_is_the_default_of_the_assembly(self) -> None:
        """A house without a cooling load gets the unit the assembly describes when nothing is written into it."""
        parameters = default_assembly_resolver().resolve("cooling/air_conditioner", "test").model.parameters
        unit = CoolingUnit.for_load(0.0, AirConditionerType.SPLIT)
        assert parameters["cooling_points"].default == [*unit.cooling_points]
        assert (parameters["minimum_power_share"].default, unit.minimum_power_share) == ("AUTO", pytest.approx(0.36))

    @pytest.mark.parametrize(
        "kind, size_in_watt, expected_in_watt",
        [("split", 3500, 913.5), ("split", 4250, 1085.875), ("multi_split", 5000, 1250), ("vrf", 7100, 1625.9), ("vrf", 20000, 4580), ("split", 500, 180)],
    )
    def test_the_smallest_power_is_the_usual_one_of_the_size(self, kind: str, size_in_watt: float, expected_in_watt: float) -> None:
        """Every kind counts as one outdoor unit; between two sizes the share lies between theirs, above 7.1 kW the share stays 0.229, below 2.5 kW 0.36."""
        unit = CoolingUnit.stated({"type_of_system": kind, "cooling_rating_points": [Units.point(35, 3.0, size_in_watt)]})
        assert unit.minimum_power_share * size_in_watt == pytest.approx(expected_in_watt)

    def test_the_points_of_a_full_power_data_sheet_are_taken_unchanged(self) -> None:
        """They are only put in rising order, and a smaller capacity above 35 °C stays, since a unit cools less in hotter air."""
        points = [Units.point(35.0, 4.0, 3500.0), Units.point(23.0, 5.45, 4200.0), Units.point(46.0, 3.0, 2900.0)]
        options = {"cooling_rating_points": points}
        assert CoolingUnit.stated(options).cooling_points == (points[1], points[0], points[2])
        assert not CoolingUnit.changed_temperatures(options, CoolingUnit.CAPACITY) and not CoolingUnit.changed_temperatures(options, CoolingUnit.EFFICIENCY)

    def test_the_points_of_a_part_load_data_sheet_get_the_size_of_the_unit(self) -> None:
        """1100 W at 20 and 25 °C are part load of a unit of 2500 W; 20.3 at 20 °C is above the 19.2 of a loss-free cycle."""
        points = [Units.point(20, 20.3, 1100), Units.point(25, 12.7, 1100), Units.point(30, 8.0, 1800), Units.point(35, 5.15, 2500)]
        options = {"cooling_rating_points": points}
        simulated = CoolingUnit.stated(options).cooling_points
        assert [point["capacity_in_watt"] for point in simulated] == [2500.0] * 4
        assert [point["efficiency"] for point in simulated] == pytest.approx([288.15 / 15.0, 12.7, 8.0, 5.15])
        assert [point.get("power_share", 1.0) for point in simulated] == pytest.approx([0.44, 0.44, 0.72, 1.0])
        assert CoolingUnit.changed_temperatures(options, CoolingUnit.CAPACITY) == [20.0, 25.0, 30.0]
        assert CoolingUnit.changed_temperatures(options, CoolingUnit.EFFICIENCY) == [20.0]

    @pytest.mark.parametrize("outdoor_in_celsius, expected", [(35, 288.15 / 30), (25, 288.15 / 20), (15, 288.15 / 10)])
    def test_the_greatest_efficiency_is_that_of_a_loss_free_cycle(self, outdoor_in_celsius: float, expected: float) -> None:
        """The refrigerant evaporates at 15 °C and condenses 10 K above the outdoor air."""
        assert CoolingUnit.greatest_efficiency(outdoor_in_celsius) == pytest.approx(expected)

    def test_the_component_takes_an_efficiency_lowered_to_the_greatest(self) -> None:
        """It refuses an efficiency above that of a loss-free cycle, so the limit must not lie above it by a rounding error at any temperature."""
        for tenths in range(150, 551):
            too_efficient = Units.point(tenths / 10, 30.0, 2000)
            (point,) = CoolingUnit.stated({"cooling_rating_points": [too_efficient]}).cooling_points
            AirConditionerConfig(ComponentID("unit"), cooling_points=[AirConditionerRatingPoint(**point)], minimum_cooling_power_share=0.5)

    @pytest.mark.parametrize("temperatures, size_in_kilowatt", [((30, 40), 5.0), ((20, 30), 6.0), ((25, 33, 46), 5.7), ((35, 30), 5.5)])
    def test_the_component_has_the_size_of_the_request(self, temperatures: Tuple[int, ...], size_in_kilowatt: float) -> None:
        """The price follows the component, so its size is the capacity of the point the request is judged and reported by."""
        options = {"cooling_rating_points": [Units.point(value, 3.0, 9000 - 100 * value) for value in temperatures]}
        system = translate(Units.house({"type_of_system": "split", **options}))
        assert CoolingUnit.stated_capacity_in_watt(options) == pytest.approx(1000 * size_in_kilowatt)
        assert Units.purchases(system)["existing_air_conditioners"].size == pytest.approx(size_in_kilowatt)


@pytest.mark.base
class TestTheRequest:
    """A size or an efficiency the simulation cannot take is refused where it is stated."""

    IMPOSSIBLE: ClassVar[Dict[str, Any]] = {"cooling_rating_points": [Units.point(25, 5.0, 3000), Units.point(40, 14.0, 3000)]}

    @pytest.mark.parametrize("capacity_in_watt, is_accepted", [(0, False), (499, False), (500, True), (50000, True), (50001, False)])
    def test_a_stated_size_lies_between_500_watt_and_50_kilowatt(self, capacity_in_watt: float, is_accepted: bool) -> None:
        """Both limits are accepted."""
        document = Units.house({"cooling_rating_points": [Units.point(35, 3.0, capacity_in_watt)]})
        if is_accepted:
            Request.parse(document)
            return
        with pytest.raises(RequestError) as refused:
            Request.parse(document)
        assert [problem.code for problem in refused.value.problems] == [ProblemCode.RANGE_EXCEEDED]

    @pytest.mark.parametrize(
        "options",
        [
            {"type_of_system": "split", "cooling_rating_points": [Units.point(20, 9.0, 450), Units.point(35, 3.0, 2000)]},
            {"type_of_system": "evaporative_cooling", "cooling_rating_points": [Units.point(35, 12.0, 300)]},
        ],
        ids=["a small point beside the one that gives the size", "an evaporative cooler"],
    )
    @pytest.mark.parametrize("is_planned", [True, False])
    def test_only_the_point_that_gives_the_size_needs_500_watt(self, options: Mapping[str, Any], is_planned: bool) -> None:
        """A data sheet states little cooling at 20 °C, where the unit runs at part load, and an evaporative cooler is not simulated."""
        Request.parse(Units.planned(options, Units.house(None)) if is_planned else Units.house(options))

    @pytest.mark.parametrize("points, place", [([(35, 3.0, 450)], 0), ([(20, 9.0, 2000), (35, 3.0, 450)], 1)], ids=["the only point", "the second point"])
    def test_a_size_below_500_watt_is_refused_where_it_is_stated(self, points: List[Tuple[float, float, float]], place: int) -> None:
        """The problem names the capacity of the point nearest 35 °C."""
        with pytest.raises(RequestError) as refused:
            Request.parse(Units.house({"cooling_rating_points": [Units.point(*point) for point in points]}))
        assert [(problem.path, problem.code, problem.message) for problem in refused.value.problems] == [
            (f"{InventoryPaths.occurrence('air_conditioners')}.cooling_rating_points[{place}].capacity_in_watt", ProblemCode.RANGE_EXCEEDED, CoolingUnit.TOO_SMALL)
        ]

    @pytest.mark.parametrize("efficiency, is_accepted", [(0.99, False), (1.0, True), (9.5, True), (9.51, False)])
    def test_an_efficiency_at_35_degrees_lies_between_1_and_9_5(self, efficiency: float, is_accepted: bool) -> None:
        """At 35 °C nothing is converted, so the limits are 1 and 9.5 themselves."""
        options = {"cooling_rating_points": [Units.point(35, efficiency, 3000)]}
        assert CoolingUnit.refusals({}, [{"id": "air_conditioners", "options": options}]) == (
            [] if is_accepted else [("package.measures[0].options.cooling_rating_points[0].efficiency", CoolingUnit.IMPOSSIBLE)]
        )

    @pytest.mark.parametrize("efficiency, is_accepted", [(-1.0, False), (0.0, False), (1.49, False), (1.51, True)])
    def test_every_point_needs_an_efficiency_of_1_at_35_degrees(self, efficiency: float, is_accepted: bool) -> None:
        """Every point is simulated, so 1.49 at 25 °C, which is 0.99 at 35 °C, is refused beside a point at 35 °C."""
        options = {"cooling_rating_points": [Units.point(35, 3.0, 3000), Units.point(25, efficiency, 1100)]}
        assert CoolingUnit.refusals({}, [{"id": "air_conditioners", "options": options}]) == (
            [] if is_accepted else [("package.measures[0].options.cooling_rating_points[1].efficiency", CoolingUnit.IMPOSSIBLE)]
        )

    @pytest.mark.parametrize("set_point_in_celsius, is_accepted", [(15.9, False), (16, True), (35, True), (35.1, False)])
    @pytest.mark.parametrize("is_planned", [True, False])
    def test_a_cooling_set_point_lies_between_16_and_35_degrees(self, set_point_in_celsius: float, is_accepted: bool, is_planned: bool) -> None:
        """Both limits are accepted, in the house and in the plan, and the problem names the value and the range."""
        document = Units.house({}, {} if is_planned else {Units.SET_POINTS: {"cooling_setpoint_in_celsius": set_point_in_celsius}})
        path = f"home_inventory.{Units.SET_POINTS}.cooling_setpoint_in_celsius"
        if is_planned:
            document["package"]["measures"].append({"id": "temperature_setpoints", "options": {"cooling_setpoint_in_celsius": set_point_in_celsius}})
            path = "package.measures[0].options.cooling_setpoint_in_celsius"
        self._assert_refused_only_for(document, path, set_point_in_celsius, "16 to 35 °C", is_accepted)

    @pytest.mark.parametrize("outdoor_in_celsius, is_accepted", [(14.9, False), (15, True), (55, True), (55.1, False)])
    @pytest.mark.parametrize("kind", ["split", "evaporative_cooling"])
    @pytest.mark.parametrize("is_planned", [True, False])
    def test_a_cooling_point_is_rated_at_15_to_55_degrees_outdoors(
        self, outdoor_in_celsius: float, is_accepted: bool, kind: str, is_planned: bool
    ) -> None:
        """Every point is checked, for every type of unit, and its efficiency adds no second problem."""
        efficiency = 8.0 if outdoor_in_celsius < 35 else 2.0
        options = {"type_of_system": kind, "cooling_rating_points": [Units.point(outdoor_in_celsius, efficiency, 3000)]}
        document = Units.planned(options, Units.house(None)) if is_planned else Units.house(options)
        occurrence = "package.measures[0].options" if is_planned else f"home_inventory.{Units.OCCURRENCE}"
        path = f"{occurrence}.cooling_rating_points[0].outdoor_temperature_in_celsius"
        self._assert_refused_only_for(document, path, outdoor_in_celsius, "15 to 55 °C", is_accepted)

    def test_a_point_that_does_not_give_the_size_is_checked_for_its_temperature_too(self) -> None:
        """The point at 10 °C is refused beside one at 35 °C."""
        points = [Units.point(35, 3.0, 3000), Units.point(10, 9.0, 3000)]
        path = f"home_inventory.{Units.OCCURRENCE}.cooling_rating_points[1].outdoor_temperature_in_celsius"
        self._assert_refused_only_for(Units.house({"cooling_rating_points": points}), path, 10, "15 to 55 °C", False)

    def test_an_efficiency_outside_the_range_of_the_conversion_adds_no_problem(self) -> None:
        """At 14 °C an efficiency of 1.5 would convert to less than 1; only the temperature is refused."""
        path = f"home_inventory.{Units.OCCURRENCE}.cooling_rating_points[0].outdoor_temperature_in_celsius"
        self._assert_refused_only_for(Units.house({"cooling_rating_points": [Units.point(14, 1.5, 3000)]}), path, 14, "15 to 55 °C", False)

    @staticmethod
    def _assert_refused_only_for(document: Mapping[str, Any], path: str, value: float, accepted_range: str, is_accepted: bool) -> None:
        """Check that a request is accepted, or refused with the one problem that names a value and the accepted range."""
        if is_accepted:
            Request.parse(document)
            return
        with pytest.raises(RequestError) as refused:
            Request.parse(document)
        assert [(problem.path, problem.code) for problem in refused.value.problems] == [(path, ProblemCode.RANGE_EXCEEDED)]
        assert f"is {value:g}, " in refused.value.problems[0].message and accepted_range in refused.value.problems[0].message

    @pytest.mark.parametrize("field", ["outdoor_temperature_in_celsius", "efficiency", "capacity_in_watt"])
    @pytest.mark.parametrize("number", [float("nan"), float("inf"), 10**400], ids=["nan", "infinity", "an integer of 401 digits"])
    def test_a_number_that_is_not_finite_is_one_problem(self, field: str, number: float) -> None:
        """The check of the efficiency and the size adds none of its own and does not fail on a number it cannot compute with."""
        with pytest.raises(RequestError) as refused:
            Request.parse(Units.house({"cooling_rating_points": [{**Units.point(35, 3.0, 3000), field: number}]}))
        assert [(problem.path, problem.code) for problem in refused.value.problems] == [
            (f"{InventoryPaths.occurrence('air_conditioners')}.cooling_rating_points[0].{field}", ProblemCode.RANGE_EXCEEDED)
        ]

    @pytest.mark.parametrize("option", ["cooling_rating_points", "heating_rating_points"])
    def test_a_planned_unit_with_two_points_at_one_temperature_is_refused(self, option: str) -> None:
        """The order of the points has no meaning, so nothing says whether the unit has 3 or 4 kW."""
        points = [Units.point(35, 3.0, 3000), Units.point(20, 5.0, 3000), Units.point(35, 3.0, 4000)]
        with pytest.raises(RequestError) as refused:
            Request.parse(Units.planned({"type_of_system": "split", option: points}, Units.house(None)))
        assert [(problem.path, problem.code) for problem in refused.value.problems] == [
            (f"package.measures[0].options.{option}[2].outdoor_temperature_in_celsius", ProblemCode.INVENTORY_CONTRADICTION)
        ]
        assert f"two {option} at 35 °C (beside {option}[0])" == refused.value.problems[0].message

    @pytest.mark.parametrize("point, is_accepted", [((55, 9.0, 3000), False), ((25, 12.0, 3000), True)])
    def test_the_efficiency_is_judged_after_its_conversion_to_35_degrees(self, point: Tuple[float, float, float], is_accepted: bool) -> None:
        """9.0 at 55 °C is 15 at 35 °C, more than a unit can reach, and 12.0 at 25 °C is 8.0, which is accepted."""
        problems = CoolingUnit.refusals({}, [{"id": "air_conditioners", "options": {"cooling_rating_points": [Units.point(*point)]}}])
        assert [reason for _path, reason in problems] == ([] if is_accepted else [CoolingUnit.IMPOSSIBLE])

    def test_an_impossible_efficiency_is_refused_in_the_house_and_in_the_plan(self) -> None:
        """An efficiency of 14 at 40 °C is above the Carnot process; both statements are named by their path."""
        with pytest.raises(RequestError) as refused:
            Request.parse(Units.planned(self.IMPOSSIBLE, Units.house(self.IMPOSSIBLE)))
        assert [(problem.path, problem.code) for problem in refused.value.problems] == [
            (f"{InventoryPaths.occurrence('air_conditioners')}.cooling_rating_points[1].efficiency", ProblemCode.RANGE_EXCEEDED),
            ("package.measures[0].options.cooling_rating_points[1].efficiency", ProblemCode.RANGE_EXCEEDED),
        ]

    def test_a_data_sheet_with_part_load_efficiencies_is_accepted(self) -> None:
        """The four values of a unit on sale are all simulated; 20.3 at 20 °C would be 10.2 at 35 °C, but only the one at 35 °C is judged as too high."""
        points = [Units.point(20, 20.3, 1100), Units.point(25, 12.7, 1100), Units.point(30, 8.0, 1800), Units.point(35, 5.15, 2500)]
        system = translate(Units.house({"type_of_system": "split", "cooling_rating_points": points}))
        simulated = config_of(system, Units.UNIT)["cooling_points"]
        assert [point["efficiency"] for point in simulated] == pytest.approx([19.21, 12.7, 8.0, 5.15])
        assert [point.get("power_share", 1.0) for point in simulated] == pytest.approx([0.44, 0.44, 0.72, 1.0])

    def test_a_unit_with_an_incomplete_point_is_refused_for_that_point_only(self) -> None:
        """Which point gives the size is not known while one lacks a number."""
        points = [{"outdoor_temperature_in_celsius": 35, "capacity_in_watt": 3000}, Units.point(20, 20.3, 1100)]
        with pytest.raises(RequestError) as refused:
            Request.parse(Units.house({"cooling_rating_points": points}))
        assert [problem.path for problem in refused.value.problems] == [f"{InventoryPaths.occurrence('air_conditioners')}.cooling_rating_points[0].efficiency"]

    def test_an_evaporative_cooler_may_have_it(self) -> None:
        """It uses only a fan and a pump, so its efficiency is far above that of a unit with a refrigerant."""
        Request.parse(Units.house({"type_of_system": "evaporative_cooling", **self.IMPOSSIBLE}))


@pytest.mark.base
class TestTheTranslatedHouse:
    """What the translator writes and reports."""

    def test_the_house_s_own_unit_is_written_and_reported(self) -> None:
        """The stated point is written unchanged, with the smallest power of its size, and the occupants may open the windows as in the house without a unit."""
        document = Units.house({"type_of_system": "split", "cooling_rating_points": [Units.point(25, 5.0, 3500)]})
        system = translate(document)

        system.report.assert_complete(document)
        config = config_of(system, Units.UNIT)
        assert config["cooling_points"] == [Units.point(25.0, 5.0, 3500.0)]
        assert config["minimum_cooling_power_share"] == pytest.approx(0.261)
        assert config_of(system, "Building")["enable_opening_windows"] is True
        for option, parameter in (("type_of_system", "air_conditioner_type"), ("cooling_rating_points", "cooling_points")):
            line = system.report.line(f"home_inventory.{Units.OCCURRENCE}.{option}")
            assert line is not None and line.status is ReportStatus.USED and parameter in str(line.target), option

    def test_an_evaporative_cooler_changes_no_component(self) -> None:
        """The energy system is that of the house without a unit, and the report says that the unit is priced and not simulated."""
        options = {"type_of_system": "evaporative_cooling"}
        without = translate(Units.house(None))
        own, planned = translate(Units.house(options)), translate(Units.planned(options, Units.house(None)))

        for system in (own, planned):
            assert (system.model.components, system.model.imports) == (without.model.components, without.model.imports)
        line = own.report.line(f"home_inventory.{Units.OCCURRENCE}.type_of_system")
        assert line is not None and (line.status, line.note) == (ReportStatus.APPROXIMATED, AirConditioning.NOT_SIMULATED_NOTE)
        assert planned.report.to_json()["energy_effect_not_simulated"] == ["air_conditioners"]
        measure = next(line for line in planned.report.measures() if line["id"] == "air_conditioners")
        assert measure["note"] == AirConditioning.PRICED_ONLY_NOTE

    @pytest.mark.parametrize("plan", [None, {"type_of_system": "vrf"}], ids=["no plan", "replaced by the plan"])
    def test_a_type_of_null_is_a_type_that_is_not_stated(self, plan: Optional[Mapping[str, Any]]) -> None:
        """The inventory may write null for what nobody knows; the unit is then a split unit, and the report says so."""
        points = [Units.point(35, 3.0, 3500)]
        with_null, without = (Units.house({**kind, "cooling_rating_points": points}) for kind in ({"type_of_system": None}, {}))
        if plan is not None:
            with_null, without = Units.planned(plan, with_null), Units.planned(plan, without)
        stated_null, unstated = translate(with_null), translate(without)

        stated_null.report.assert_complete(with_null)
        assert stated_null.model.imports == unstated.model.imports
        line = stated_null.report.line(f"home_inventory.{Units.OCCURRENCE}.type_of_system")
        assert line is not None and (line.status, line.value, line.note) == (ReportStatus.DEFAULTED, "split", AirConditioning.DEFAULT_TYPE_NOTE)
        assert unstated.report.line(f"home_inventory.{Units.OCCURRENCE}.type_of_system") == line

    @pytest.mark.parametrize("kind", [{}, {"type_of_system": None}], ids=["left out", "null"])
    def test_an_unstated_type_of_the_simulated_unit_is_reported_with_the_unit(self, kind: Mapping[str, Any]) -> None:
        """Without a plan the house's own unit is the simulated one, so the line names its place in the energy system."""
        document = Units.house({**kind, "cooling_rating_points": [Units.point(35, 3.0, 3500)]})
        system = translate(document)

        system.report.assert_complete(document)
        line = system.report.line(f"home_inventory.{Units.OCCURRENCE}.type_of_system")
        assert line is not None and (line.status, line.value, line.note) == (ReportStatus.DEFAULTED, "split", AirConditioning.DEFAULT_TYPE_NOTE)
        assert "imports.cooling" in str(line.target)

    @pytest.mark.parametrize(
        "old_unit",
        [
            {"type_of_system": "evaporative_cooling", "cooling_rating_points": [Units.point(35, 14.0, 4000)]},
            {"type_of_system": "evaporative_cooling", "cooling_rating_points": [Units.point(35, 5.0, 4000)]},
            {"type_of_system": "split", "heating_rating_points": [Units.point(7, 4.0, 4000)]},
            {"type_of_system": "split", "cooling_rating_points": [Units.point(35, 3.0, 5000)]},
        ],
        ids=["cooler with 14", "cooler with 5", "split with heating points", "split of 5 kW"],
    )
    @pytest.mark.parametrize(
        "plan",
        [{"type_of_system": "split"}, {"type_of_system": "multi_split", "heating_rating_points": [Units.point(7, 4.0, 4000)]}],
        ids=["no points", "heating points only"],
    )
    def test_a_planned_unit_takes_nothing_over_from_the_old_one(self, old_unit: Mapping[str, Any], plan: Mapping[str, Any]) -> None:
        """A plan without cooling points is sized for the house, 2 kW in Dublin, simulated and priced, whatever unit it replaces."""
        system = translate(Units.planned(plan, Units.house(old_unit)))

        parameters = system.model.imports["cooling"].parameters
        assert (parameters["cooling_points"], parameters["minimum_power_share"]) == ([Units.point(35.0, 4.099, 2000.0)], pytest.approx(0.36))
        status, note = Units.option_line(system, "cooling_rating_points")
        assert status is ReportStatus.DEFAULTED and "heating points do not say how much a unit cools" in str(note)
        assert not system.report.to_json()["energy_effect_not_simulated"]
        assert Units.purchases(system)["air_conditioners"].size == 2.0

    def test_the_type_of_a_planned_unit_counts(self) -> None:
        """A multi-split unit in place of a split unit is reported as approximated, because it is simulated as one unit.

        The note also says where its smallest power comes from.
        """
        system = translate(Units.planned({"type_of_system": "multi_split"}, Units.house({"type_of_system": "split"})))
        assert Units.option_line(system, "type_of_system") == (
            ReportStatus.APPROXIMATED,
            "simulated as one unit that cools the whole house; the price is that of the stated type. The request states no smallest power, so it "
            "is the one of a single outdoor unit of the whole size, typical of 32 split units of 8 makers, none of them a multi-split or VRF system",
        )

    def test_the_assumed_size_is_reported(self) -> None:
        """A plan without points for a house without a unit gets the size the house needs, and the report states it."""
        system = translate(Units.planned({"type_of_system": "split"}, Units.house(None)))

        assert system.model.imports["cooling"].parameters["cooling_points"] == [Units.point(35.0, 4.099, 2000.0)]
        status, note = Units.option_line(system, "cooling_rating_points")
        assert status is ReportStatus.DEFAULTED and "2000 W" in str(note) and "4.099" in str(note)

    def test_the_assumed_size_of_the_house_s_own_unit_is_reported(self) -> None:
        """A unit of the house that states only heating points is sized for the house, and the report says why."""
        document = Units.house({"type_of_system": "split", "heating_rating_points": [Units.point(7, 4.0, 4000)]})
        system = translate(document)

        system.report.assert_complete(document)
        line = system.report.line(f"home_inventory.{Units.OCCURRENCE}.cooling_rating_points")
        assert line is not None and (line.status, line.value) == (ReportStatus.DEFAULTED, [Units.point(35.0, 4.099, 2000.0)])
        assert "heating points do not say how much a unit cools" in str(line.note)

    @pytest.mark.parametrize(
        "cooler_points, status, parts_of_the_note",
        [
            ([(20, 4.0, 4100)], ReportStatus.USED, []),
            ([(20, 9.0, 1100)], ReportStatus.APPROXIMATED, ["at 20 °C the unit is rated at part load", "3500 W"]),
            ([(20, 20.3, 4100)], ReportStatus.APPROXIMATED, ["the efficiency at 20 °C is above"]),
            ([(20, 20.3, 1100)], ReportStatus.APPROXIMATED, ["at 20 °C the unit is rated at part load", "the efficiency at 20 °C is above"]),
            ([(25, 9.0, 1100), (20, 9.0, 1100)], ReportStatus.APPROXIMATED, ["at 20, 25 °C the unit is rated at part load"]),
        ],
        ids=["full power", "part load", "too efficient", "both", "two at part load"],
    )
    def test_several_points_are_reported_with_what_is_changed(
        self, cooler_points: List[Tuple[float, float, float]], status: ReportStatus, parts_of_the_note: List[str]
    ) -> None:
        """Points at full power are used as stated; a note names every one that is simulated otherwise."""
        points = [Units.point(35, 3.0, 3500), *(Units.point(*point) for point in cooler_points)]
        system = translate(Units.planned({"type_of_system": "split", "cooling_rating_points": points}, Units.house(None)))
        found, note = Units.option_line(system, "cooling_rating_points")
        assert found is status and (note is None) == (not parts_of_the_note)
        assert all(part in str(note) for part in parts_of_the_note)

    @pytest.mark.parametrize(
        "planned, expected_in_celsius",
        [
            ({"heating_setpoint_in_celsius": 22, "cooling_setpoint_in_celsius": 24}, (22.0, 24.0)),
            ({"cooling_setpoint_in_celsius": 24}, (20.0, 24.0)), ({"heating_setpoint_in_celsius": 22}, (22.0, 26.0)),
        ],
        ids=["both", "cooling only", "heating only"],
    )
    def test_planned_set_points_reach_the_thermostat(self, planned: Mapping[str, Any], expected_in_celsius: Tuple[float, float]) -> None:
        """In a house heated to 20 °C and cooled to 26 °C a plan changes the set points it states and keeps the others."""
        document = Units.house({}, {Units.SET_POINTS: {"heating_setpoint_in_celsius": 20, "cooling_setpoint_in_celsius": 26}})
        document["package"]["measures"].append({"id": "temperature_setpoints", "options": dict(planned)})
        thermostat = config_of(translate(document), "RoomThermostat")
        assert (thermostat["set_heating_temperature_in_celsius"], thermostat["set_cooling_temperature_in_celsius"]) == expected_in_celsius

    def test_both_set_points_reach_the_thermostat(self) -> None:
        """Set points that overlap are accepted: the house is heated to 24 °C in winter and cooled to 23 °C in summer."""
        system = translate(Units.house({}, {Units.SET_POINTS: {"heating_setpoint_in_celsius": 24, "cooling_setpoint_in_celsius": 23}}))
        thermostat = config_of(system, "RoomThermostat")
        assert (thermostat["set_heating_temperature_in_celsius"], thermostat["set_cooling_temperature_in_celsius"]) == (24.0, 23.0)


class OneDay:
    """The results of a translated house on one day of 2019, in steps of 15 minutes, whose energy balance closes."""

    #: Divides a sum over the steps of a power in watt into kilowatt hours.
    WATT_STEPS_PER_KILOWATT_HOUR: ClassVar[float] = 4000.0

    def __init__(self, document: Mapping[str, Any], day: str, directory: Path) -> None:
        """Translate the request and run it from midnight to midnight; `day` is written as "2019-07-25"."""
        system = translate(document)
        energy_system = directory / system.file_name
        energy_system.write_text(system.yaml_text, encoding="utf-8")
        parameters = directory / "one_day.simulation.yaml"
        parameters.write_text(
            f"start_date: '{day}T00:00:00'\nend_date: '{pd.Timestamp(day) + pd.Timedelta(days=1):%Y-%m-%dT%H:%M:%S}'\n"
            "seconds_per_timestep: 900\ncountry: IE\nlogging_level: 1\npost_processing_options: [EXPORT_ENERGY_BALANCE]\n",
            encoding="utf-8",
        )
        results = directory / "results"
        self.results: pd.DataFrame = run_energy_system(energy_system, parameters, result_directory=str(results)).simulator.results_data_frame
        assert json.loads((results / "balance_report.json").read_text(encoding="utf-8"))["verdict"] == "closes"

    def series(self, component: str, output: str) -> "pd.Series[float]":
        """Return one output; its column is named "component - output [load type - unit]"."""
        columns: List[str] = [column for column in self.results.columns if column.startswith(f"{component} - {output} [")]
        assert len(columns) == 1, (component, output, columns)
        return self.results[columns[0]]

    def energy_in_kilowatt_hour(self, component: str, output: str) -> float:
        """Return the energy of a power output over the day."""
        return float(self.series(component, output).sum()) / self.WATT_STEPS_PER_KILOWATT_HOUR


@pytest.mark.system_setups
class TestASimulatedDay:
    """A house whose set points overlap, with a battery and an air conditioner beside its heat generator."""

    @staticmethod
    def house(generator: HeatGenerator) -> Dict[str, Any]:
        """Return the house: heated to 24 °C, cooled to 23 °C, with a unit of 3.5 kW."""
        return Units.house(
            {"cooling_rating_points": [Units.point(35, 3.0, 3500)]},
            {
                Units.GENERATOR: generator.value, "already_performed_measures.battery_system": {"capacity_in_kwh": 8},
                Units.SET_POINTS: {"heating_setpoint_in_celsius": 24, "cooling_setpoint_in_celsius": 23},
            },
        )

    @pytest.mark.parametrize(
        "generator", [HeatGenerator.CONDENSING_GAS_HEATING, HeatGenerator.DISTRICT_HEATING, HeatGenerator.ELECTRIC_HEATING], ids=lambda generator: generator.value
    )
    def test_a_warm_day_in_july(self, generator: HeatGenerator, tmp_path: Path) -> None:
        """At 24 °C outdoors the unit draws about 11 kWh from the rooms, and the energy manager counts its electricity.

        One house per site template. The energy manager's exchange with the grid equals the meter's; with the unit left out
        of its inputs it would leave the battery idle while the unit draws from the grid.
        """
        day = OneDay(self.house(generator), "2019-07-25", tmp_path)

        drawn = day.energy_in_kilowatt_hour(Units.UNIT, "HeatDrawnForCoolingInWatt")
        assert drawn == pytest.approx(11.4, abs=2.5)
        assert drawn / day.energy_in_kilowatt_hour(Units.UNIT, "ElectricalPowerConsumption") > 3.0
        meter = day.series("grid-ElectricityMeter", "ElectricityToGridInWatt") - day.series("grid-ElectricityMeter", "ElectricityFromGridInWatt")
        assert day.series("control-EMS", "TotalElectricityToOrFromGrid").to_numpy() == pytest.approx(meter.to_numpy(), abs=1.0)

    def test_a_planned_unit_is_bought_once(self, tmp_path: Path) -> None:
        """A whole calculation with its costs: a 5 kW multi-split unit in place of a 2.5 kW split unit is one investment.

        The simulated component would be priced as a split unit of its own if the costs did not know that the measure buys it.
        """
        points = [Units.point(35, 3.0, 5000)]
        document = Units.planned(
            {"type_of_system": "multi_split", "cooling_rating_points": points},
            Units.house({"type_of_system": "split", "cooling_rating_points": [Units.point(35, 3.0, 2500)]}),
        )
        request = tmp_path / "request.json"
        request.write_text(json.dumps(document), encoding="utf-8")
        assert Calculation(request_path=request, output_directory=tmp_path / "run", period=Period.ONE_DAY_15MIN).run() is ExitCode.FINISHED

        flows = pd.read_csv(tmp_path / "run" / "results" / "cash_flow_timeline.csv", sep=";")
        flows = flows[flows["perspective"] == "brownfield_gross"]
        cooling = flows[flows["subject"].str.contains("air_cond|cooling", case=False, regex=True)]
        assert set(cooling["subject"]) == {"air_conditioners"}
        bought = cooling[cooling["category"] == "INVESTMENT"]
        assert list(bought["year"]) == [0] and (bought["nominal_best_estimate"] > 0).all()

    def test_the_unit_rests_in_the_heating_season(self, tmp_path: Path) -> None:
        """On a day in January the boiler heats the rooms above the cooling set point, and the unit does not work against it."""
        day = OneDay(self.house(HeatGenerator.CONDENSING_GAS_HEATING), "2019-01-20", tmp_path)

        assert day.series("Building", "TemperatureIndoorAir").max() > 23.5
        assert day.energy_in_kilowatt_hour("heating-Boiler", "ThermalOutputPowerSh") > 10.0
        assert day.energy_in_kilowatt_hour(Units.UNIT, "HeatDrawnForCoolingInWatt") == 0.0

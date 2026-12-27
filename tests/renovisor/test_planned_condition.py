"""A planned measure that states nothing but a condition is refused, because it may be a service visit or a purchase."""

import copy
from typing import Any, Dict, List, Mapping, Tuple

import pytest

from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.planned_condition import PlannedCondition
from hisim.renovisor.request import CatalogueTable, ProblemCode, Request, RequestError


def problems_of(*measures: Mapping[str, Any]) -> List[Tuple[str, ProblemCode]]:
    """Return path and code of every problem of a valid house with a package of *measures*."""
    request = copy.deepcopy(ProbeSet.anchor())
    request["package"] = {"measures": list(measures)}
    try:
        Request.parse(request)
    except RequestError as error:
        return [(problem.path, problem.code) for problem in error.problems]
    return []


@pytest.mark.base
class TestThePlannedCondition:
    """What a planned measure has to state beside its condition."""

    @pytest.mark.parametrize("measure_id, options", [
        ("battery_system", {"condition": "good"}),
        ("battery_system", {"condition": "bad", "installation_year": 2027}),
        ("battery_system", {"condition": "good", "state_of_health_in_percent": 80}),
        ("solar_thermal_system", {"faces": [{"condition": "good"}, {"condition": "bad", "installation_year": 2027}]}),
    ])
    def test_a_condition_alone_is_refused(self, measure_id: str, options: Dict[str, Any]) -> None:
        """Neither the year of the work nor a battery's health says what is installed, and a collector's condition is in its records."""
        reason = PlannedCondition.refusal(measure_id, options)
        assert reason is not None and measure_id in reason

    @pytest.mark.parametrize("measure_id, options", [
        ("battery_system", {}),
        ("battery_system", {"installation_year": 2027}),
        ("battery_system", {"state_of_health_in_percent": 80}),
        ("battery_system", {"condition": "good", "capacity_in_kwh": 10.0}),
        ("solar_thermal_system", {"faces": [{"condition": "good"}, {"condition": "good", "power_in_watt": 3000}]}),
        ("solar_thermal_system", {"supplies": "dhw_only", "faces": [{"condition": "good"}]}),
        ("facade_surface", {"condition": "good"}),
    ])
    def test_a_purchase_and_a_repair_pass(self, measure_id: str, options: Dict[str, Any]) -> None:
        """A measure without a condition is a purchase, so is one that states a size or a use beside it, and the facade's is a repair."""
        assert PlannedCondition.refusal(measure_id, options) is None

    def test_the_request_is_refused_at_the_measures_options(self) -> None:
        """The validation of a whole request carries the refusal, at the measure that states only its condition."""
        measures = [{"id": "window_thermal_covers", "options": {}}, {"id": "air_conditioners", "options": {"condition": "good"}}]
        assert problems_of(*measures) == [("package.measures[1].options", ProblemCode.MEASURE_OPTION_MISSING)]

    def test_a_required_option_is_named_too(self) -> None:
        """A boiler planned with its condition only lacks its type, and is told that servicing is not calculated."""
        assert problems_of({"id": "heating_system", "options": {"condition": "good"}}) == [
            ("package.measures[0].options", ProblemCode.MEASURE_OPTION_MISSING),
            ("package.measures[0].options.type_of_system", ProblemCode.MEASURE_OPTION_MISSING),
        ]

    def test_a_measure_refused_for_another_reason_is_not_refused_for_its_condition(self) -> None:
        """An unknown measure, a duplicate and an option the measure does not have keep their own problem alone."""
        condition = {"condition": "good"}
        assert problems_of({"id": "no_such_measure", "options": condition}) == [("package.measures[0].id", ProblemCode.MEASURE_UNKNOWN)]
        assert problems_of({"id": "battery_system", "options": {"capacity_in_kwh": 10.0}}, {"id": "battery_system", "options": condition}) == [
            ("package.measures[1].id", ProblemCode.MEASURE_DUPLICATE)
        ]
        assert problems_of({"id": "window_thermal_covers", "options": condition}) == [("package.measures[0].options.condition", ProblemCode.MEASURE_OPTION_UNKNOWN)]

    def test_the_repairs_are_the_catalogues(self) -> None:
        """The measures that may state their condition alone are those of the catalogue's category `repair` that have one."""
        repairs = {measure["id"] for measure in ContractFiles.measures()["measures"] if measure["category"] == "repair"}
        assert PlannedCondition.REPAIRS == repairs & self.with_condition()

    def test_every_condition_is_probed_in_a_request_that_is_accepted(self) -> None:
        """The capability document tries each condition beside an option that says what is installed, and only where that is needed."""
        needed = {name for name in self.with_condition() - PlannedCondition.REPAIRS if not CatalogueTable.required(name)}
        assert set(PlannedCondition.PROBED_BESIDE) == {f"{name}.{PlannedCondition.CONDITION}" for name in needed}
        for name in sorted(needed):
            probed = ProbeSet.option_base(name, PlannedCondition.CONDITION)
            probed["options"][PlannedCondition.CONDITION] = "good"
            assert not problems_of(probed)

    @staticmethod
    def with_condition() -> "set[str]":
        """Return the measures whose own options hold a condition."""
        return {name for name in CatalogueTable.ids() if any(option.name == PlannedCondition.CONDITION for option in CatalogueTable.options_of(name))}

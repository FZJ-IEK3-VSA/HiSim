"""A planned measure that states nothing but a condition is refused, because it may be a service visit or a purchase."""

import copy
from typing import Any, Dict, List

import pytest

from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.planned_condition import PlannedCondition
from hisim.renovisor.request import CatalogueTable, ProblemCode, Request, RequestError


def refused(measures: List[Dict[str, Any]]) -> List[str]:
    """Return the paths of the measures the rule refuses."""
    return [path for path, _ in PlannedCondition.refusals(measures)]


@pytest.mark.base
class TestThePlannedCondition:
    """What a planned measure has to state beside its condition."""

    @pytest.mark.parametrize("options", [{"condition": "good"}, {"condition": "bad", "installation_year": 2027}, {"condition": "good", "capacity_in_kwh": None}])
    def test_a_condition_alone_is_refused_at_the_measure(self, options: Dict[str, Any]) -> None:
        """Neither the year of the work nor an option stated as null says what is installed."""
        measures = [{"id": "air_sealing", "options": {}}, {"id": "battery_system", "options": options}]
        [(path, reason)] = PlannedCondition.refusals(measures)
        assert path == "package.measures[1].options"
        assert reason.startswith("'battery_system' states only 'condition'")

    @pytest.mark.parametrize("options", [None, {}, {"installation_year": 2027}, {"condition": "good", "capacity_in_kwh": 10.0}, {"condition": None}])
    def test_a_purchase_passes(self, options: Any) -> None:
        """A measure without a condition is a purchase, and so is one that states a size beside it."""
        assert not refused([{"id": "battery_system", "options": options}])

    def test_a_repair_passes(self) -> None:
        """The facade's measure is a repair, so the condition it leaves is all there is to state."""
        assert not refused([{"id": "facade_surface", "options": {"condition": "good"}}])

    def test_the_request_is_refused_with_the_measures_path(self) -> None:
        """The validation of a whole request carries the refusal: an air conditioner planned with its condition only."""
        request = copy.deepcopy(ProbeSet.anchor())
        request["package"] = {"measures": [{"id": "air_conditioners", "options": {"condition": "good"}}]}
        with pytest.raises(RequestError) as error:
            Request.parse(request)
        assert [(problem.path, problem.code) for problem in error.value.problems] == [("package.measures[0].options", ProblemCode.MEASURE_OPTION_MISSING)]

    def test_the_names_are_the_catalogues(self) -> None:
        """Every measure with a condition is a repair, has a required option or is probed beside a type or size."""
        with_condition = {name for name in CatalogueTable.ids() if any(option.name == PlannedCondition.CONDITION for option in CatalogueTable.options_of(name))}
        probed = {name.split(".")[0] for name in PlannedCondition.PROBED_BESIDE}
        assert PlannedCondition.REPAIRS <= with_condition
        assert probed == {name for name in with_condition - PlannedCondition.REPAIRS if not CatalogueTable.required(name)}
        for name, options in PlannedCondition.PROBED_BESIDE.items():
            assert not refused([{"id": name.split(".")[0], "options": {"condition": "good", **options}}])

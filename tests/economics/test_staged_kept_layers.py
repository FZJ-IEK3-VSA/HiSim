"""A plan is refused when an insulation layer two stages share is another one in the later stage."""

from typing import Any, Dict, Optional

import pytest

from hisim.economics.evaluator import EvaluationInputs, SubjectCostFacts
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged import Stage, StagedEvaluationError, StagedEvaluator
from hisim.economics.staged_kept_layers import KeptLayers
from hisim.loadtypes import ComponentType, Units
from tests.economics.synthetic_stages import SyntheticPlan, brownfield_perspective, inventory_register, write_database

pytestmark = pytest.mark.base


def stage(from_year: int, resistance: Optional[float], asset_class: ComponentType = ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION) -> Stage:
    """Return a state of the house whose floor has one layer; without a resistance the layer states none."""
    attributes: Dict[str, Any] = {} if resistance is None else {KeptLayers.RESISTANCE_ATTRIBUTE: resistance}
    facts = ComponentCostFacts(asset_class=asset_class, size=100.0, size_unit=Units.SQUARE_METER, technical_attributes=attributes)
    return Stage(
        inputs=EvaluationInputs(
            simulation_year=SyntheticPlan.YEAR, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("basement_ceiling_insulation", facts)],
            billing=[], existing_assets=inventory_register(), annual_heat_demand_in_kwh=11000.0, component_sources={},
        ),
        from_year=from_year, label=f"year {from_year}", measures=("basement_ceiling_insulation",),
    )


class TestKeptLayers:
    """What counts as a change of a layer that nobody pays for."""

    def test_a_layer_that_changes_is_named_with_its_stage_and_both_resistances(self) -> None:
        """100 mm of PIR first, 130 mm once underfloor heating follows."""
        problem = KeptLayers.problem([stage(0, None), stage(0, 4.545455), stage(5, 5.909091)])

        assert problem is not None
        assert "stages[2] ('year 5')" in problem and "'basement_ceiling_insulation'" in problem
        assert "5.90909 m2K/W instead of 4.54545" in problem and "thickness_in_mm" in problem
        assert "declared_thermal_conductivity_in_w_per_m_k" in problem

    @pytest.mark.parametrize(
        "later",
        [stage(5, 4.5), stage(5, None), stage(5, 6.0, ComponentType.WALL_EXTERNAL_INSULATION)],
        ids=["the same layer", "no resistance stated", "another class, which the stage buys anew"],
    )
    def test_nothing_is_wrong_with(self, later: Stage) -> None:
        """Only a layer both stages have, with two known resistances, can disagree."""
        assert KeptLayers.problem([stage(0, 4.5), later]) is None

    def test_the_evaluator_refuses_the_plan(self, tmp_path) -> None:
        """The calculation stops instead of pricing the thicker layer as paid."""
        parameters = EconomicParameters(country=SyntheticPlan.COUNTRY, price_basis_year=SyntheticPlan.YEAR, apply_subsidies=False)
        with pytest.raises(StagedEvaluationError, match="keeps the insulation 'basement_ceiling_insulation'"):
            StagedEvaluator(write_database(tmp_path)).evaluate([stage(0, 4.5), stage(5, 5.9)], parameters, brownfield_perspective())

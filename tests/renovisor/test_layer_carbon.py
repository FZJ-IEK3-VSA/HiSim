"""The economics book an insulation layer's own embodied CO2, the figure result.json states."""

import copy
from typing import Any, Optional

import pytest

from hisim.economics.provenance import ParameterOrigin
from hisim.renovisor.apply import AddedLayer
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.layers import ElementAreas, EnvelopeLayer, EnvelopeLayers, LayerCarbon
from hisim.renovisor.request import Material
from hisim.renovisor.vocabulary import ThermalElement

from tests.renovisor.test_economics_context import _building, _built, _mockup

pytestmark = pytest.mark.base


def layer_of(asp_id: str, thickness_in_mm: int = 120) -> AddedLayer:
    """One layer on the facade."""
    return AddedLayer(ThermalElement.FACADE, "external_wall_external", thickness_in_mm, Material.of(asp_id), "external_insulation")


class TestTheCarbonOfOneLayer:
    """`LayerCarbon.of`: the material's footprint at the installed thickness, over the area the cost covers."""

    def test_it_is_the_figure_of_result_json(self) -> None:
        """Both read `EnvelopeLayer.footprint_of`, so the two cannot part."""
        addition = layer_of("eps_rigid_board")
        areas = ElementAreas({ThermalElement.FACADE: 140.0}, {})
        result_json = EnvelopeLayers.of([addition], areas, {"external_insulation": "package.measures[0]"}).total_embodied_co2_in_kg()
        assert LayerCarbon.of(addition, 140.0).mass_in_kg == pytest.approx(result_json) and result_json == pytest.approx(3010.8, abs=0.1)

    def test_it_states_where_it_comes_from(self) -> None:
        """The ledger records a computation of the translator, which names the material, the thickness and the area."""
        statement = LayerCarbon.of(layer_of("eps_rigid_board"), 140.0).stated[LayerCarbon.FIELD]
        assert statement.origin is ParameterOrigin.CONFIG_OVERRIDE
        assert "eps_rigid_board's co2_footprint_a1_a3_c3_c4_kg_m2 x 12 cm installed" in str(statement.source_text)
        assert statement.detail == "21.2071 kg/m2 x 12 cm / 11.8333 cm x 140.0 m2 = 3010.8 kg"

    def test_it_says_that_render_and_lining_are_not_in_it(self) -> None:
        """The figure covers the material alone, which a reader cannot see from the number."""
        assert LayerCarbon.of(layer_of("eps_rigid_board"), 140.0).note == LayerCarbon.MATERIAL_ONLY_NOTE
        assert "without render, plasterboard or fixings" in LayerCarbon.MATERIAL_ONLY_NOTE

    @pytest.mark.parametrize("asp_id", ["flax_flexible_insulation_blankets", "cellulose_flexible_insulation_blankets", "hemp_lime_blown_in_insulation"])
    def test_a_material_without_a_footprint_leaves_the_cost_class(self, asp_id: str) -> None:
        """No mass, no statement, and a note that says whose figure stands."""
        carbon = LayerCarbon.of(layer_of(asp_id), 140.0)
        assert (carbon.mass_in_kg, dict(carbon.stated)) == (None, {})
        assert str(carbon.note).endswith(f"states no co2_footprint_a1_a3_c3_c4_kg_m2, or not the thickness_for_u_0_3_cm it holds for, for {asp_id}")

    def test_only_those_three_materials_have_none(self) -> None:
        """A contract refresh that adds or loses a footprint shows here."""
        without = {
            row["asp_id"] for row in ContractFiles.materials()["materials"] if EnvelopeLayer.footprint_of(Material.of(row["asp_id"]), 100.0) is None
        }
        assert without == {"flax_flexible_insulation_blankets", "cellulose_flexible_insulation_blankets", "hemp_lime_blown_in_insulation"}

    def test_a_unit_replacement_has_no_layer(self) -> None:
        """A window's CO2 is its cost class's, and nothing needs saying."""
        assert LayerCarbon.of(None, 20.0) == LayerCarbon(None, {}, None)

    @pytest.mark.parametrize("before, expected", [(None, "b"), ("a", "a; b")])
    def test_its_note_follows_the_one_before(self, before: Optional[str], expected: str) -> None:
        """The measure's note keeps what it said."""
        assert LayerCarbon(None, {}, "b").note_beside(before) == expected
        assert LayerCarbon(None, {}).note_beside(before) == before


class TestTheBuiltContext:
    """The cost facts of the contract's mockup, whose facade gets 120 mm of EPS."""

    @staticmethod
    def facade(material: str = "eps_rigid_board", priced: bool = True) -> Any:
        """Return the facade measure's cost facts and the built result, on 173 m2 of facade."""
        document = copy.deepcopy(_mockup())
        measure = next(item for item in document["package"]["measures"] if item["id"] == "external_insulation")
        measure["options"]["material"] = material
        if not priced:
            del measure["cost"]
        result = _built(document, _building(facade_area_in_m2=173.0))
        return next(item.facts for item in result.context.extra_cost_facts if item.subject == "external_insulation"), result

    def test_a_priced_layer_books_its_own_carbon(self) -> None:
        """21.2 kg/m2 at 11.83 cm, at 12 cm over 173 m2."""
        facts, result = self.facade()
        assert facts.embodied_co2_override_in_kg == pytest.approx(21.207108 * 12.0 / 11.833333 * 173.0)
        assert LayerCarbon.MATERIAL_ONLY_NOTE in result.subject_notes["external_insulation"]
        assert LayerCarbon.FIELD in facts.stated_provenance

    def test_the_record_of_the_carbon_does_not_speak_of_the_price(self) -> None:
        """The price's origin is the detail of every override that states none, and this one states its own."""
        facts, _result = self.facade()
        price, carbon = (facts.override_record("external_insulation", field, 1.0) for field in ("investment_cost_override_in_euro", LayerCarbon.FIELD))
        assert "EUR/m2" in str(price.detail)
        assert "EUR" not in str(carbon.detail) and "x 173.0 m2 = 3720.5 kg" in str(carbon.detail)

    def test_a_basement_layer_books_the_carbon_of_the_area_it_is_assumed_to_cover(self) -> None:
        """Walls and floor of the basement, not the ground floor's area the simulation puts the layer on."""
        document = copy.deepcopy(_mockup())
        band = {"min_in_euro_per_m2": 50.0, "max_in_euro_per_m2": 70.0, "source": "materials.yaml measure_costs IE, a test / a band"}
        document["package"]["measures"] = [
            {"id": "basement_internal_insulation", "options": {"material": "xps_rigid_board", "thickness_in_mm": 80}, "cost": band}
        ]
        result = _built(document, _building(floor_area_in_m2=60.0))
        facts = next(item.facts for item in result.context.extra_cost_facts if item.subject == "basement_internal_insulation")

        assert facts.size == pytest.approx(190.54, abs=0.01)
        per_square_metre = EnvelopeLayer.footprint_of(Material.of("xps_rigid_board"), 80.0)
        assert per_square_metre and facts.embodied_co2_override_in_kg == pytest.approx(per_square_metre * facts.size)

    def test_an_unpriced_layer_still_books_none(self) -> None:
        """An unpriced measure is left out of every total, its carbon too."""
        facts, _result = self.facade(priced=False)
        assert facts.embodied_co2_override_in_kg == 0.0 and LayerCarbon.FIELD not in facts.stated_provenance

    def test_a_material_without_a_footprint_says_so_in_the_result(self) -> None:
        """Flax keeps the cost class's figure and the note names the reason."""
        facts, result = self.facade("flax_flexible_insulation_blankets")
        assert facts.embodied_co2_override_in_kg is None
        assert LayerCarbon.NO_FOOTPRINT_NOTE.format(asp_id="flax_flexible_insulation_blankets") in result.subject_notes["external_insulation"]

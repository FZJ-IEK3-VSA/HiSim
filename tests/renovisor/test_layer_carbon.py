"""The economics book an insulation layer's own embodied CO2, the figure result.json states."""

import copy
from typing import Any, ClassVar, Dict, Mapping, Optional

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin
from hisim.loadtypes import ComponentType
from hisim.renovisor.apply import AddedLayer
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics_only_costs import EconomicsOnlyCosts
from hisim.renovisor.layers import ElementAreas, EnvelopeLayer, EnvelopeLayers, LayerCarbon
from hisim.renovisor.request import CatalogueTable, Material, MaterialTable, Measure
from hisim.renovisor.vocabulary import ThermalElement
from tests.renovisor import test_economics_only_costs as only_costs  # its Test class by name here would run its tests twice
from tests.renovisor.test_economics_context import _building, _built, _mockup
from tests.renovisor.test_economics_only_costs import House, RowsFor, built, request_with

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


class TestTheFoundationInsulation:
    """The insulated strip along the outer walls, which is priced and not simulated: 59.34 m2 of the mockup's Irish house."""

    MEASURE: ClassVar[str] = "external_foundation_insulation"
    EXISTING: ClassVar[str] = "existing_external_foundation_insulation"
    XPS_100_MM: ClassVar[Dict[str, Any]] = {"material": "xps_rigid_board", "thickness_in_mm": 100}
    #: 25.6837 kg/m2 at 11.6667 cm are 25.6837 x 10 / 11.6667 = 22.0146 kg/m2 at 10 cm, and 22.0146 x 59.34 m2 = 1306.3 kg.
    XPS_100_MM_IN_KG: ClassVar[float] = 1306.3
    #: The Irish row's 13 kg/m2 x 59.34 m2.
    CLASS_FIGURE_IN_KG: ClassVar[float] = 771.4

    @staticmethod
    def booked_in_kg(facts: ComponentCostFacts) -> float:
        """Return the embodied CO2 the engine books for the facts, from the shipped Irish data."""
        return float(only_costs.TestTheEngine().resolve("strip", facts).embodied_co2_kg)

    @classmethod
    def planned(cls, options: Mapping[str, Any], **changes: Any) -> Any:
        """Return the planned strip's cost facts and its note."""
        facts, _assets, result = built(request_with({"id": cls.MEASURE, "options": options}, **changes))
        return facts[cls.MEASURE], result.subject_notes.get(cls.MEASURE)

    @pytest.mark.parametrize(
        "options, mass_in_kg",
        [
            (XPS_100_MM, XPS_100_MM_IN_KG),
            # Twice as thick, twice the mass.
            ({"material": "xps_rigid_board", "thickness_in_mm": 200}, 2612.6),
            # 7.64 kg/m2 at 8 cm are 9.55 kg/m2 at 10 cm: less than the class's figure.
            ({"material": "pir_rigid_board", "thickness_in_mm": 100}, 566.7),
        ],
    )
    def test_a_stated_material_and_thickness_book_that_layer(self, options: Dict[str, Any], mass_in_kg: float) -> None:
        """The figure is the material's at the thickness over the strip, and the note says it is the material alone."""
        facts, note = self.planned(options)

        assert facts.size == pytest.approx(59.34, abs=0.01)
        assert self.booked_in_kg(facts) == pytest.approx(mass_in_kg, abs=0.2)
        assert note == LayerCarbon.MATERIAL_ONLY_NOTE

    @pytest.mark.parametrize("options", [{}, {"material": "xps_rigid_board"}, {"thickness_in_mm": 100}])
    def test_without_both_the_class_s_figure_stays(self, options: Dict[str, Any]) -> None:
        """Nothing says what is installed, so neither the figure nor the note changes, also beside a strip of the house that states both."""
        for house in ({}, {"stage_zero": {self.MEASURE: self.XPS_100_MM}}):
            facts, note = self.planned(options, **house)

            assert facts.embodied_co2_override_in_kg is None and LayerCarbon.FIELD not in facts.stated_provenance
            assert self.booked_in_kg(facts) == pytest.approx(self.CLASS_FIGURE_IN_KG, abs=0.2)
            assert note is None

    def test_the_price_does_not_change(self) -> None:
        """The row's 100, 200 and 380 EUR/m2 hold for every material and thickness, and stay a price of the cost database."""
        with_layer, without = self.planned(self.XPS_100_MM)[0], self.planned({})[0]

        assert with_layer.investment_cost_override_in_euro is None
        assert only_costs.TestTheEngine().resolve("strip", with_layer).device_cost == only_costs.TestTheEngine().resolve("strip", without).device_cost

    def test_the_record_names_the_material_and_the_thickness(self) -> None:
        """The ledger states the computation and its numbers, and the facts name a source for their one override."""
        facts, _note = self.planned(self.XPS_100_MM)
        record = facts.override_record(self.MEASURE, LayerCarbon.FIELD, 1.0)

        assert record.origin is ParameterOrigin.CONFIG_OVERRIDE
        assert "xps_rigid_board's co2_footprint_a1_a3_c3_c4_kg_m2 x 10 cm installed" in str(record.source_text)
        assert record.detail == "25.6837 kg/m2 x 10 cm / 11.6667 cm x 59.3 m2 = 1306.3 kg"
        assert facts.override_source == record.source_text

    def test_a_price_of_the_request_keeps_its_own_source(self) -> None:
        """A band prices the strip, the layer states its CO2, and neither speaks of the other."""
        facts, _assets, _result = built(request_with({"id": self.MEASURE, "options": self.XPS_100_MM, "cost": House.BAND}))
        strip = facts[self.MEASURE]

        assert self.booked_in_kg(strip) == pytest.approx(self.XPS_100_MM_IN_KG, abs=0.2)
        assert str(strip.override_source).startswith("the request's measures[external_foundation_insulation].cost block")
        assert "EUR" not in str(strip.override_record(self.MEASURE, LayerCarbon.FIELD, 1.0).detail)

    @pytest.mark.parametrize("cost, unpriced", [({}, True), ({"cost": House.BAND}, False)])
    def test_without_a_row_of_the_class_it_books_exactly_zero(self, cost: Dict[str, Any], unpriced: bool) -> None:
        """The note calls the CO2 of a class without a row unknown, so no figure stands beside it, priced by a band or not."""
        facts, _assets, result = built(request_with({"id": self.MEASURE, "options": self.XPS_100_MM, **cost}), RowsFor())
        strip = facts[self.MEASURE]

        assert (strip.price_is_unknown, strip.embodied_co2_override_in_kg) == (unpriced, 0.0)
        assert LayerCarbon.FIELD not in strip.stated_provenance
        assert LayerCarbon.MATERIAL_ONLY_NOTE not in result.subject_notes[self.MEASURE]

    def test_a_material_without_a_footprint_keeps_the_class_s_figure_and_says_so(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The contract names no such material for the strip today; flax stands in for one it may name later."""
        flax = "flax_flexible_insulation_blankets"
        monkeypatch.setattr(MaterialTable, "ids_for", lambda measure_id: (flax, "eps_rigid_board"))
        facts, note = self.planned({"material": flax, "thickness_in_mm": 100})

        assert self.booked_in_kg(facts) == pytest.approx(self.CLASS_FIGURE_IN_KG, abs=0.2)
        assert note == LayerCarbon.NO_FOOTPRINT_NOTE.format(asp_id=flax)

    def test_the_strip_the_house_has_is_renewed_with_its_own_layer(self) -> None:
        """No measure renews it: its renewal books the inventory's XPS, or the class's figure when the inventory leaves the thickness open."""
        for stated, mass_in_kg, says_so in ((self.XPS_100_MM, self.XPS_100_MM_IN_KG, True), ({"material": "xps_rigid_board"}, self.CLASS_FIGURE_IN_KG, False)):
            facts, _assets, result = built(request_with(stage_zero={self.MEASURE: stated}))

            assert self.booked_in_kg(facts[self.EXISTING]) == pytest.approx(mass_in_kg, abs=0.2)
            assert (LayerCarbon.MATERIAL_ONLY_NOTE in result.subject_notes[self.EXISTING]) is says_so

    def test_a_new_strip_books_its_own_layer_and_not_the_old_one_s(self) -> None:
        """A plan of 100 mm XPS that replaces 100 mm of PIR books the XPS."""
        facts, _note = self.planned(self.XPS_100_MM, stage_zero={self.MEASURE: {"material": "pir_rigid_board", "thickness_in_mm": 100}})

        assert self.booked_in_kg(facts) == pytest.approx(self.XPS_100_MM_IN_KG, abs=0.2)

    def test_a_part_that_is_no_layer_has_none(self) -> None:
        """The rule hangs on the part, not on the options: a render of the same options keeps its class's figure."""
        occurrence = Measure.of_occurrence(self.MEASURE, self.XPS_100_MM, stage_zero=False)
        [strip], render = EconomicsOnlyCosts.COSTS[self.MEASURE].parts, EconomicsOnlyCosts.COSTS["facade_surface"].parts[0]

        assert strip.choice.default is ComponentType.GROUND_EXTERNAL_INSULATION
        assert EconomicsOnlyCosts.layer_carbon(occurrence, strip, 10.0).mass_in_kg == pytest.approx(220.15, abs=0.01)
        assert EconomicsOnlyCosts.layer_carbon(occurrence, render, 10.0) == LayerCarbon(None, {})

    def test_every_layer_states_a_material_and_a_thickness_and_is_sized_in_m2(self) -> None:
        """A part marked as a layer whose measure lacks one of the options would keep its class's figure for ever."""
        for measure_id, cost in EconomicsOnlyCosts.COSTS.items():
            for part in cost.parts:
                if part.is_insulation_layer:
                    assert part.size in EconomicsOnlyCosts.AREA_BASES
                    assert all(CatalogueTable.option(measure_id, name) for name in (EconomicsOnlyCosts.MATERIAL_OPTION, EconomicsOnlyCosts.THICKNESS_OPTION))

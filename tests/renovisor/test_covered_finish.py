"""A finish beside insulation whose price holds one costs only what it adds, and only at the first purchase."""

import copy
from dataclasses import replace
from typing import Any, ClassVar, Dict, List, Mapping, Sequence, Tuple

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.catalog_entries import DeviceEntry
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import SubjectCostFacts
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.apply import apply
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.covered_finish import CoveredFinish
from hisim.renovisor.economics import EconomicContextBuilder
from hisim.renovisor.request import Request
from tests.renovisor.test_economics_only_costs import House, acting_on

pytestmark = pytest.mark.base


class Prices:
    """The Dutch rows the rule compares, in euro per m2."""

    @staticmethod
    def of(asset_class: ComponentType) -> float:
        """Return the best price of one class for the year a RenoVisor run is priced at."""
        return UnknownAge.database().get_device_entry(asset_class, UnknownAge.price_basis_year("NL"), "NL").specific_investment.best_estimate


class TestTheShare:
    """`CoveredFinish.share_of`: the finish's price less that of the finish in the insulation's price."""

    @staticmethod
    def share(measure_id: str, asset_class: ComponentType) -> float:
        """Return the Dutch share of one finish."""
        return CoveredFinish.share_of(measure_id, asset_class, "NL", UnknownAge.database())

    def test_new_render_adds_nothing(self) -> None:
        """The insulation's price ends with new render."""
        assert self.share("facade_surface", ComponentType.FACADE_RENDER) == 0.0

    def test_a_cheaper_finish_takes_nothing_back(self) -> None:
        """Pointing brickwork costs less than render; the insulation does not get cheaper by it."""
        assert Prices.of(ComponentType.FACADE_FACING_MASONRY) < Prices.of(ComponentType.FACADE_RENDER)
        assert self.share("facade_surface", ComponentType.FACADE_FACING_MASONRY) == 0.0

    def test_a_dearer_finish_costs_the_difference(self) -> None:
        """Cladding over render."""
        cladding, render = Prices.of(ComponentType.FACADE_IMPERVIOUS_CLADDING), Prices.of(ComponentType.FACADE_RENDER)
        assert 0.0 < self.share("facade_surface", ComponentType.FACADE_IMPERVIOUS_CLADDING) == pytest.approx((cladding - render) / cladding)

    def test_new_tiles_cost_what_they_add_to_the_old_ones_laid_again(self) -> None:
        """The same insulation with new and with old tiles are two cost classes; slate adds its own surplus over concrete."""
        new_tiles = Prices.of(ComponentType.ROOF_INSULATION_OVER_JOISTS) - Prices.of(ComponentType.WARM_ROOF_INSULATION)
        concrete, slate = Prices.of(ComponentType.ROOF_COVERING_CONCRETE_TILES), Prices.of(ComponentType.ROOF_COVERING_SLATE)
        assert self.share("roof_covering", ComponentType.ROOF_COVERING_CONCRETE_TILES) * concrete == pytest.approx(new_tiles) and new_tiles > 0.0
        assert self.share("roof_covering", ComponentType.ROOF_COVERING_SLATE) * slate == pytest.approx(new_tiles + slate - concrete)


class TestTheUpkeep:
    """`CoveredFinish.without_upkeep_of_the_finish`: insulation above the rafters with and without a slate covering on it."""

    INSULATION: ClassVar[SubjectCostFacts] = SubjectCostFacts(
        "warm_roof_insulation", ComponentCostFacts(asset_class=ComponentType.ROOF_INSULATION_OVER_JOISTS, size=93.0, size_unit=Units.SQUARE_METER)
    )
    COVERING: ClassVar[SubjectCostFacts] = SubjectCostFacts(
        "roof_covering", ComponentCostFacts(asset_class=ComponentType.ROOF_COVERING_SLATE, size=93.0, size_unit=Units.SQUARE_METER)
    )

    @staticmethod
    def rows() -> List[DeviceEntry]:
        """Return the Dutch rows of the shipped cost database."""
        return UnknownAge.database().devices["NL"]

    @classmethod
    def kept(cls, insulation: SubjectCostFacts, finishes: List[SubjectCostFacts], rows: List[DeviceEntry], notes: Dict[str, str]) -> SubjectCostFacts:
        """Return the insulation beside the finishes in the Netherlands, where the cost database holds *rows*."""
        database: CostDatabase = copy.copy(UnknownAge.database())
        database.devices = {"NL": rows}
        return CoveredFinish.without_upkeep_of_the_finish([insulation], finishes, "NL", database, notes)[0]

    def test_the_sentence_joins_the_note_the_insulation_has(self) -> None:
        """What the note said before, here on the CO2, would be lost if the sentence took its place."""
        notes = {"warm_roof_insulation": "its embodied CO2 is the material's alone"}
        rate = self.kept(self.INSULATION, [self.COVERING], self.rows(), notes).facts.maintenance_rate_override
        assert rate == UncertainValue.exact(0.0)
        assert notes == {"warm_roof_insulation": f"its embodied CO2 is the material's alone; {CoveredFinish.UPKEEP_NOTE.format(finish='roof_covering')}"}

    def test_a_rate_above_zero_in_its_dear_case_alone_is_left_out_too(self) -> None:
        """A band from 0 to 0.6 % still books money in its dear case, which the covering books already."""
        band = UncertainValue(best_estimate=0.0, minimum=0.0, maximum=0.006)
        rows = [
            replace(row, maintenance_rate_per_year=band) if row.component_type is ComponentType.ROOF_INSULATION_OVER_JOISTS else row for row in self.rows()
        ]
        notes: Dict[str, str] = {}
        assert self.kept(self.INSULATION, [self.COVERING], rows, notes).facts.maintenance_rate_override == UncertainValue.exact(0.0)
        assert "roof_covering" in notes["warm_roof_insulation"]


class TestThePackage:
    """The finish's cost subject in a package with and without insulation of its element."""

    INSULATION: ClassVar[Mapping[str, Any]] = {"id": "external_insulation", "options": {"material": "eps_rigid_board", "thickness_in_mm": 120}}

    @staticmethod
    def facts(measures: List[Mapping[str, Any]], country: str = "NL", kept: Sequence[str] = ()) -> Tuple[Dict[str, ComponentCostFacts], Dict[str, str]]:
        """Return the cost facts by subject and the subject notes of the mockup's house in one country, with some of the parts it *kept*."""
        document: Dict[str, Any] = copy.deepcopy(ContractFiles.request_mockup())
        document["home_inventory"]["location"]["country_code"] = country
        document["package"]["measures"] = list(measures)
        request, whitelist = Request.parse(document), acting_on(*(measure["id"] for measure in measures), *kept)
        applied = apply(request, request.measures, whitelist)
        building = {
            "building_code": applied.code.code, "absolute_conditioned_floor_area_in_m2": House.FLOOR_AREA_IN_M2, "number_of_apartments": 1,
            "facade_area_in_m2": 173.0,
        }
        result = EconomicContextBuilder(request, applied, building, heating_reference_temperature_in_celsius=-3.0, whitelist=whitelist).build()
        return {item.subject: item.facts for item in result.context.extra_cost_facts}, result.subject_notes

    @staticmethod
    def finish(value: str, **entry: Any) -> Dict[str, Any]:
        """Return the facade measure with one finish."""
        return {"id": "facade_surface", "options": {"finish": value}, **entry}

    def test_beside_insulation_the_finish_costs_its_extra(self) -> None:
        """Render is free, cladding costs its difference; the price itself stays whole, for the renewals."""
        render, notes = self.facts([self.INSULATION, self.finish("render_full_height")])
        assert render["facade_surface"].purchase_share == 0.0
        assert "holds new render and the scaffold" in notes["facade_surface"] and "0 instead of 110 EUR/m2" in notes["facade_surface"]
        cladding = self.facts([self.INSULATION, self.finish("impervious_cladding_full_height")])[0]["facade_surface"]
        assert cladding.purchase_share == pytest.approx(40.0 / 150.0) and cladding.share_is_beside_subject == "external_insulation"
        assert cladding.investment_cost_override_in_euro is None and cladding.embodied_co2_override_in_kg is None
        assert cladding.stated_provenance["purchase_share"].origin is ParameterOrigin.CONFIG_OVERRIDE

    def test_the_note_of_a_price_the_request_states_names_that_price(self) -> None:
        """The request's 120 EUR/m2 at the share 0.27 are 32; the database's 150 are not what is paid."""
        cost = {"min_in_euro_per_m2": 100.0, "max_in_euro_per_m2": 140.0, "source": "materials.yaml measure_costs NL, Facade / Cladding"}
        facts, notes = self.facts([self.INSULATION, self.finish("impervious_cladding_full_height", cost=cost)])
        assert facts["facade_surface"].purchase_share == pytest.approx(40.0 / 150.0)
        assert facts["facade_surface"].stated_provenance["investment_cost_override_in_euro"].origin is ParameterOrigin.REQUEST
        assert "32 instead of 120 EUR/m2" in notes["facade_surface"]

    def test_beside_insulation_without_a_price_the_finish_keeps_its_price(self) -> None:
        """Ireland has no price for outer insulation: its zero pays for no render."""
        facts, notes = self.facts([self.INSULATION, self.finish("render_full_height")], country="IE")
        assert facts["external_insulation"].is_unpriced()
        assert facts["facade_surface"].purchase_share == 1.0 and not facts["facade_surface"].is_unpriced()
        assert "external_insulation has no price" in notes["facade_surface"]

    def test_beside_insulation_the_request_prices_the_finish_keeps_its_price(self) -> None:
        """Such a price does not say whether it holds a finish, some are below render alone; the note names the doubt."""
        facts, notes = self.facts([{**self.INSULATION, "cost": House.BAND}, self.finish("render_full_height")])
        assert facts["facade_surface"].purchase_share == 1.0
        assert "the request's price for external_insulation does not say whether it holds a finish" in notes["facade_surface"]

    def test_a_covering_beside_insulation_above_the_rafters_costs_its_extra(self) -> None:
        """The insulation is priced with the old tiles laid again, 244 EUR/m2 for EPS of 130 mm; slate costs 50 + 55 more."""
        insulation = {"id": "warm_roof_insulation", "options": {"material": "eps_rigid_board", "thickness_in_mm": 130}}
        facts, notes = self.facts([insulation, {"id": "roof_covering", "options": {"type_of_system": "slate"}}])

        price = facts["warm_roof_insulation"].investment_cost_override_in_euro
        assert price is not None and price.best_estimate / facts["warm_roof_insulation"].size == pytest.approx(244.0)
        covering = facts["roof_covering"]
        assert covering.purchase_share == pytest.approx(105.0 / 180.0) and covering.share_is_beside_subject == "warm_roof_insulation"
        assert "holds taking off the old tiles and laying them again" in notes["roof_covering"] and "105 instead of 180 EUR/m2" in notes["roof_covering"]

    @pytest.mark.parametrize("covering", ["roof_covering", "existing_roof_covering"])
    def test_the_upkeep_of_an_insulated_roof_is_that_of_its_covering(self, covering: str) -> None:
        """Tiles, lead and gutters are looked after once, whether the covering is new or the one the house keeps."""
        insulation = {"id": "warm_roof_insulation", "options": {"material": "eps_rigid_board", "thickness_in_mm": 130}}
        new = [{"id": "roof_covering", "options": {"type_of_system": "slate"}}] if covering == "roof_covering" else []

        facts, notes = self.facts([insulation, *new], kept=["roof_covering"])

        rate = facts["warm_roof_insulation"].maintenance_rate_override
        assert rate is not None and (rate.minimum, rate.best_estimate, rate.maximum) == (0.0, 0.0, 0.0)
        assert facts["warm_roof_insulation"].stated_provenance["maintenance_rate_override"].origin is ParameterOrigin.CONFIG_OVERRIDE
        assert facts[covering].maintenance_rate_override is None
        assert "no yearly upkeep of its own" in notes["warm_roof_insulation"] and f"on it, {covering}," in notes["warm_roof_insulation"]

    @pytest.mark.parametrize(("insulation_is_priced", "covering_is_priced", "has_a_row"), [
        (True, True, True), (False, True, True), (True, False, True), (True, True, False),
    ])
    def test_the_insulation_keeps_an_upkeep_nobody_else_books(
        self, monkeypatch: pytest.MonkeyPatch, insulation_is_priced: bool, covering_is_priced: bool, has_a_row: bool
    ) -> None:
        """A covering without a price or without a row in the country books none; insulation without a price has none to leave out."""
        def subject(name: str, asset_class: ComponentType, is_priced: bool) -> SubjectCostFacts:
            """Return one subject of 100 m2."""
            return SubjectCostFacts(name, ComponentCostFacts(
                asset_class=asset_class, size=100.0, size_unit=Units.SQUARE_METER, count=1, price_is_unknown=not is_priced,
            ))

        insulation = subject("warm_roof_insulation", ComponentType.ROOF_INSULATION_OVER_JOISTS, insulation_is_priced)
        covering = subject("roof_covering", ComponentType.ROOF_COVERING_SLATE, covering_is_priced)
        database, notes = UnknownAge.database(), {}  # type: Any, Dict[str, str]
        monkeypatch.setattr(CostDatabase, "has_device_entry", lambda _database, asset_class, country: has_a_row)

        kept = CoveredFinish.without_upkeep_of_the_finish([insulation], [covering], "NL", database, notes)[0]

        is_left_out = insulation_is_priced and covering_is_priced and has_a_row
        assert (kept.facts.maintenance_rate_override is not None) is is_left_out and bool(notes) is is_left_out

    def test_the_insulation_of_a_wall_has_no_upkeep_to_leave_out(self) -> None:
        """Its cost class books none, so nothing is stated and nothing is said."""
        facts, notes = self.facts([self.INSULATION, self.finish("render_full_height")])
        assert facts["external_insulation"].maintenance_rate_override is None
        assert "upkeep" not in notes.get("external_insulation", "")

    def test_without_insulation_the_finish_costs_its_whole_price(self) -> None:
        """Then nothing else pays for the scaffold; the part the house keeps is no finish of the package either."""
        facts, _notes = self.facts([self.finish("render_full_height")])
        assert facts["facade_surface"].purchase_share == 1.0
        assert all(item.purchase_share == 1.0 for item in self.facts([self.INSULATION])[0].values())

    def test_a_coating_is_no_finish_in_the_insulations_price(self) -> None:
        """A water-repellent coating comes on top of the render, whoever pays for that."""
        facts, _notes = self.facts([self.INSULATION, {"id": "facade_surface", "options": {"finish": "render_full_height", "hydrophobic_coating": True}}])
        assert facts["facade_surface.hydrophobic_coating"].purchase_share == 1.0

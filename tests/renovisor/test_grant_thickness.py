"""An insulation layer whose thickness the request leaves open is as thick as the country's grant needs."""

from typing import Any, Dict, Optional

import pytest

from hisim.economics.staged_kept_layers import KeptLayers
from hisim.loadtypes import ComponentType
from hisim.renovisor.apply import MeasureRegistry, apply
from hisim.renovisor.constants import LayerDefaults
from hisim.renovisor.economics_assets import EnvelopeAssets
from hisim.renovisor.envelope import LayerAttributes
from hisim.renovisor.grant_thickness import GrantDoor, GrantMinimums, GrantThickness, LayerLimits
from hisim.renovisor.report import ReportStatus
from hisim.renovisor.request import Material, Request
from hisim.renovisor.vocabulary import Country, ThermalElement
from hisim.renovisor.whitelist import Whitelist
from tests.economics.test_grant_technical_minimums import GrantCase
from tests.renovisor.test_economics_context import _built, _mockup

pytestmark = pytest.mark.base


class TestTheNumbersAreTheCatalogues:
    """The rule and the shipped catalogue ask for the same."""

    @staticmethod
    def grants(country: Country, measure_id: str, u_value: float, resistance: float, *beside: ComponentType) -> Dict[str, float]:
        """Return the grants of 60 m2 of one measure bought with *beside*: SEAI's or the ISDE's schemes, by id."""
        placement = MeasureRegistry.INSULATION[measure_id].placement
        attributes = {LayerAttributes.PLACEMENT: placement, LayerAttributes.RESISTANCE: resistance, GrantCase.U_VALUE: u_value}
        decision = GrantCase.decision(country.value, EnvelopeAssets.BY_PLACEMENT[placement], attributes, *beside)
        return {award.scheme_id: award.upfront_amount.best_estimate for award in decision.applied if "SEAI" in award.scheme_id or "ISDE" in award.scheme_id}

    @pytest.mark.parametrize("measure_id, highest_u_value", GrantMinimums.HIGHEST_U_VALUE_IRELAND.items())
    def test_ireland(self, measure_id: str, highest_u_value: float) -> None:
        """SEAI pays at the rule's U-value and not above it."""
        assert self.grants(Country.IE, measure_id, highest_u_value, 1.0)
        assert not self.grants(Country.IE, measure_id, highest_u_value + 0.001, 9.0)

    @pytest.mark.parametrize("measure_id", sorted(GrantMinimums.FLOOR_MEASURES))
    def test_an_irish_floor_beside_new_floor_heating(self, measure_id: str) -> None:
        """The rule holds the stricter U-value SEAI asks for."""
        highest_u_value = GrantMinimums.HIGHEST_FLOOR_U_VALUE_BESIDE_FLOOR_HEATING
        heating = ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING
        assert self.grants(Country.IE, measure_id, highest_u_value, 1.0, heating)
        assert not self.grants(Country.IE, measure_id, highest_u_value + 0.001, 9.0, heating)

    @pytest.mark.parametrize("measure_id, lowest_resistance", GrantMinimums.LOWEST_RESISTANCE_NETHERLANDS.items())
    def test_the_netherlands(self, measure_id: str, lowest_resistance: float) -> None:
        """The ISDE pays at the rule's R-value and not below it."""
        assert self.grants(Country.NL, measure_id, 0.5, lowest_resistance)
        assert not self.grants(Country.NL, measure_id, 0.1, lowest_resistance - 0.001)

    def test_every_open_layer_has_a_rule_or_is_known_to_have_none(self) -> None:
        """The cavity fill has no thickness of its own; the ISDE pays nothing for basement walls."""
        measures = set(LayerDefaults.BY_MEASURE) - {"cavity_wall_insulation"}
        assert set(GrantMinimums.HIGHEST_U_VALUE_IRELAND) == measures
        assert measures - set(GrantMinimums.LOWEST_RESISTANCE_NETHERLANDS) == {"basement_internal_insulation", "basement_external_insulation"}
        floors = {measure for measure in measures if MeasureRegistry.INSULATION[measure].element is ThermalElement.FLOOR}
        assert GrantMinimums.FLOOR_MEASURES == floors

    def test_roofs_and_ceilings_take_several_layers_and_walls_and_floors_one(self) -> None:
        """The measures of the roof element, and the ceiling of the basement, which is a floor element."""
        roofs = {measure for measure in LayerDefaults.BY_MEASURE if MeasureRegistry.INSULATION[measure].element is ThermalElement.ROOF}
        assert LayerLimits.TAKE_SEVERAL_LAYERS == roofs | {"basement_ceiling_insulation"}


class TestTheThickness:
    """What `default_for` answers on an old wall, roof or floor."""

    @pytest.mark.parametrize(
        "country, measure_id, asp_id, u_value_before, expected_in_mm",
        [
            # 1/0.27 - 1/1.78 = 3.142 m2K/W, times 0.022 W/(m K) is 69.1 mm, rounded up.
            (Country.IE, "internal_dry_lining_insulation", "pir_rigid_board", 1.78, 70),
            (Country.NL, "internal_dry_lining_insulation", "pir_rigid_board", 1.78, 80),
            (Country.NL, "external_insulation", "eps_rigid_board", 1.78, 130),
            # 100 mm of PIR outside is more than either grant asks for.
            (Country.IE, "external_insulation", "pir_rigid_board", 1.78, 100),
            (Country.NL, "external_insulation", "pir_rigid_board", 1.78, 100),
            # A wall that is good already keeps the usual thickness, never less.
            (Country.IE, "external_insulation", "eps_rigid_board", 0.25, 100),
            # The board ends at 180 mm; on an attic floor two layers cross.
            (Country.IE, "top_floor_ceiling_insulation", "flax_flexible_insulation_blankets", 2.0, 230),
            # Under a basement ceiling too: 75 mm is the thickest board of wood wool.
            (Country.NL, "basement_ceiling_insulation", "wood_wool_rigid_board", 1.2, 320),
            # 72.5 mm are needed, and the board ends at 75 mm before the next step of 10.
            (Country.IE, "internal_dry_lining_insulation", "wood_wool_rigid_board", 0.345, 75),
            # The ISDE pays nothing for the basement's walls, so nothing asks for 130 mm.
            (Country.NL, "basement_internal_insulation", "eps_rigid_board", 1.2, 80),
            (Country.NL, "basement_external_insulation", "eps_rigid_board", 1.2, 100),
        ],
    )
    def test_it_is_the_larger_of_the_usual_and_the_needed_one(
        self, country: Country, measure_id: str, asp_id: str, u_value_before: float, expected_in_mm: int
    ) -> None:
        """The usual layer, or a thicker one, rounded up to 10 mm but not beyond the thickest board."""
        thickness_in_mm, _ = GrantThickness(country).default_for(measure_id, Material.of(asp_id), u_value_before)
        assert thickness_in_mm == expected_in_mm

    def test_the_sentence_names_the_grant_and_the_arithmetic(self) -> None:
        """A reader sees the usual thickness, what the grant asks for and what was assumed."""
        _, note = GrantThickness(Country.IE).default_for("internal_dry_lining_insulation", Material.of("pir_rigid_board"), 1.78)
        assert note == (
            "absent from the request; the translator's default for internal_dry_lining_insulation is 60 mm, but SEAI's grant asks for a U-value of "
            "0.27 W/(m2K), from 1.78 W/(m2K) before, which takes 69 mm of pir_rigid_board at 0.022 W/(m K); 70 mm assumed"
        )

    @pytest.mark.parametrize(
        "measure_id, asp_id, reason",
        [
            ("external_insulation", "cork_rigid_board", "cork_rigid_board is made up to 100 mm thick"),
            ("internal_thermal_plaster_insulation", "lime_cork_clay_based_insulating_plaster", "is spread in coats of a few centimetres"),
            ("solid_ground_floor_insulation", "cement_based_insulating_screed_eps", "is spread in coats of a few centimetres"),
            ("solid_ground_floor_insulation", "cement_based_insulating_screed_perlite", "is spread in coats of a few centimetres"),
            ("solid_ground_floor_insulation", "cement_based_insulating_screed_vermiculite", "is spread in coats of a few centimetres"),
        ],
    )
    def test_a_material_that_cannot_be_so_thick_keeps_the_usual_layer(self, measure_id: str, asp_id: str, reason: str) -> None:
        """The layer is not made up; the sentence says why the grant is missed."""
        thickness_in_mm, note = GrantThickness(Country.NL).default_for(measure_id, Material.of(asp_id), 1.78)
        assert thickness_in_mm == LayerDefaults.thickness_of(measure_id)
        assert reason in note and note.endswith("so this layer alone does not reach it")

    @pytest.mark.parametrize("country", [Country.IE, Country.NL, Country.ES])
    @pytest.mark.parametrize("measure_id", ["external_insulation", "solid_ground_floor_insulation", "suspended_ground_floor_insulation", "basement_internal_insulation"])
    def test_the_usual_layer_is_no_thicker_than_its_board(self, country: Country, measure_id: str) -> None:
        """Wood wool ends at 75 mm, with a grant or without one."""
        thickness_in_mm, note = GrantThickness(country).default_for(measure_id, Material.of("wood_wool_rigid_board"), 1.78)
        assert thickness_in_mm == 75 and f"is {LayerDefaults.thickness_of(measure_id)} mm, but wood_wool_rigid_board is made up to 75 mm thick" in note

    @pytest.mark.parametrize(
        "measure_id, material, u_value_before, needed_in_mm",
        [
            ("top_floor_ceiling_insulation", Material.of("wood_wool_rigid_board"), 2.0, 520),
            ("rafter_insulation", Material.of("glass_wool", 0.12), 1.5, 520),
        ],
    )
    def test_no_layer_is_thicker_than_a_request_may_state(self, measure_id: str, material: Material, u_value_before: float, needed_in_mm: int) -> None:
        """A request may state 500 mm at most, so a poor material keeps the usual layer and the sentence says that the grant is missed."""
        thickness_in_mm, note = GrantThickness(Country.IE).default_for(measure_id, material, u_value_before)
        assert thickness_in_mm == LayerDefaults.thickness_of(measure_id)
        assert f"which would take {needed_in_mm} mm" in note and note.endswith("but no layer may be thicker than 500 mm, so this layer alone does not reach it")

    def test_a_layer_of_the_largest_thickness_a_request_may_state_is_assumed(self) -> None:
        """Wood wool on an attic floor of 1.4 W/(m2K) needs 498 mm."""
        thickness_in_mm, _ = GrantThickness(Country.IE).default_for("top_floor_ceiling_insulation", Material.of("wood_wool_rigid_board"), 1.4)
        assert thickness_in_mm == 500

    def test_a_needed_thickness_that_is_a_whole_step_is_not_rounded_up(self) -> None:
        """From 1.25 to 0.20 W/(m2K) takes 210 mm at 0.05 W/(m K); computed it is a hair more."""
        assert (1.0 / 0.20 - 1.0 / 1.25) * 0.05 * 1000.0 > 210.0
        thickness_in_mm, _ = GrantThickness(Country.IE).default_for("rafter_insulation", Material.of("wood_fiber_rigid_board", 0.05), 1.25)
        assert thickness_in_mm == 210

    def test_a_declared_conductivity_counts(self) -> None:
        """Grey EPS at 0.031 W/(m K) needs 108.5 mm where the typical one needs 124."""
        thickness_in_mm, _ = GrantThickness(Country.NL).default_for("external_insulation", Material.of("eps_rigid_board", 0.031), 1.78)
        assert thickness_in_mm == 110

    def test_a_floor_beside_new_floor_heating_needs_more_in_ireland(self) -> None:
        """0.15 instead of 0.36 W/(m2K)."""
        material = Material.of("pir_rigid_board")
        alone, _ = GrantThickness(Country.IE).default_for("basement_ceiling_insulation", material, 1.2)
        beside, _ = GrantThickness(Country.IE, installs_floor_heating=True).default_for("basement_ceiling_insulation", material, 1.2)
        assert (alone, beside) == (100, 130)

    def test_a_wall_beside_new_floor_heating_needs_no_more(self) -> None:
        """The stricter U-value is asked of floors only; it would take 140 mm."""
        thickness_in_mm, _ = GrantThickness(Country.IE, installs_floor_heating=True).default_for("external_insulation", Material.of("pir_rigid_board"), 1.78)
        assert thickness_in_mm == 100

    def test_no_limit_is_known_for_foam_boards(self) -> None:
        """A row without a largest thickness refuses nothing."""
        assert LayerLimits.refusal("external_insulation", "eps_rigid_board", 300) is None


class TestTheDoor:
    """A new door whose U-value the request leaves open."""

    @pytest.mark.parametrize(
        "country, glazing_panes, expected",
        [
            (Country.IE, 0, 1.4), (Country.IE, 1, 4.8), (Country.IE, 2, 1.4), (Country.IE, 3, 1.2),
            (Country.NL, 0, 1.4), (Country.NL, 1, 4.8), (Country.NL, 2, 1.8), (Country.NL, 3, 1.2),
        ],
    )
    def test_only_the_irish_door_with_two_panes_changes(self, country: Country, glazing_panes: int, expected: float) -> None:
        """Two panes get SEAI's value; a single pane cannot, and the others are good enough."""
        assert GrantDoor.u_value_of(country, glazing_panes)[0] == expected

    def test_the_sentence_names_the_usual_value_and_the_grants(self) -> None:
        """The reader sees both; elsewhere the table stands alone."""
        table = "the whole-door U-value of a 2-pane door, 1.8 W/(m2K), comes from the translator's table"
        assert GrantDoor.u_value_of(Country.IE, 2)[1] == f"{table}, but SEAI's grant asks for 1.4 W/(m2K), which is assumed"
        assert GrantDoor.u_value_of(Country.NL, 2)[1] == table

    @pytest.mark.parametrize("country, u_value_in_watt_per_m2_per_kelvin", [("IE", 1.4), ("NL", 1.8)])
    def test_a_package_gives_the_door_the_value_of_the_houses_country(self, country: str, u_value_in_watt_per_m2_per_kelvin: float) -> None:
        """A Dutch house with the Irish value would lose less heat through its door than the door that is bought."""
        document = _mockup()
        document["home_inventory"]["location"]["country_code"] = country
        document["package"]["measures"] = [{"id": "external_doors", "options": {"glazing_panes": 2, "frame_material": "wood"}}]
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())
        assert applied.house["building"]["door"]["u_value_in_watt_per_m2_per_kelvin"] == u_value_in_watt_per_m2_per_kelvin

    def test_the_grant_is_paid_at_the_assumed_value(self) -> None:
        """The rule and the shipped catalogue ask for the same."""
        decision = GrantCase.decision("IE", ComponentType.EXTERIOR_DOOR, {GrantCase.U_VALUE: GrantDoor.HIGHEST_U_VALUE_IRELAND})
        assert GrantCase.status(decision, "IE_SEAI_EXTERNAL_DOORS") == "awarded"


class TestThePackage:
    """The rule in a translated request."""

    @staticmethod
    def document_of(country: str, options: Dict[str, Any], *others: Dict[str, Any], measure_id: str = "external_insulation") -> Dict[str, Any]:
        """Return the request of one insulation measure on the mockup's house, whose wall has 1.78 and whose floor 1.2 W/(m2K)."""
        document = _mockup()
        document["home_inventory"]["location"]["country_code"] = country
        document["home_inventory"]["building_config"]["envelope_details"] = {
            "facade": {"u_value_in_watt_per_m2_per_kelvin": 1.78}, "floor": {"u_value_in_watt_per_m2_per_kelvin": 1.2},
        }
        document["package"]["measures"] = [*others, {"id": measure_id, "options": options}]
        return document

    @classmethod
    def layer_of(cls, country: str, options: Dict[str, Any], *others: Dict[str, Any]) -> Any:
        """Return the outer wall's layer and thickness line for one package."""
        return cls.layer_in(cls.document_of(country, options, *others), "external_insulation")

    @staticmethod
    def layer_in(document: Dict[str, Any], measure_id: str) -> Any:
        """Return the layer and the thickness line of one insulation measure of a request."""
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())
        layer = next(layer for layer in applied.layers if layer.measure_id == measure_id)
        line: Optional[Any] = next(
            (option for measure in applied.measures if measure.id == measure_id for option in measure.options if option.name == "thickness_in_mm"), None
        )
        return layer, line

    @pytest.mark.parametrize("country, thickness_in_mm", [("IE", 120), ("NL", 130)])
    def test_an_open_thickness_follows_the_country(self, country: str, thickness_in_mm: int) -> None:
        """EPS outside: 111.5 mm in Ireland and 124.3 mm in the Netherlands, rounded up."""
        layer, line = self.layer_of(country, {"material": "eps_rigid_board"})
        assert (layer.thickness_in_mm, layer.thickness_defaulted) == (thickness_in_mm, True)
        assert line.status is ReportStatus.DEFAULTED and line.note.endswith(f"{thickness_in_mm} mm assumed")

    def test_a_stated_thickness_never_changes(self) -> None:
        """50 mm stay 50 mm, with or without a grant."""
        layer, line = self.layer_of("NL", {"material": "eps_rigid_board", "thickness_in_mm": 50})
        assert (layer.thickness_in_mm, layer.thickness_defaulted) == (50, False)
        assert line.status is ReportStatus.USED

    @pytest.mark.parametrize(
        "house_emitter, emitter, thickness_in_mm",
        [
            ("conventional_radiator", "surface_heating", 130),
            ("conventional_radiator", "low_temperature_radiator", 100),
            ("surface_heating", "low_temperature_radiator", 100),
            # HiSim has no warm-air heating: the plan buys the emitters of the house anew.
            ("surface_heating", "warm_air_heating", 130),
            ("conventional_radiator", "warm_air_heating", 100),
        ],
    )
    def test_a_floor_follows_the_emitters_the_package_buys(self, house_emitter: str, emitter: str, thickness_in_mm: int) -> None:
        """PIR under the floor: 128.3 mm for 0.15 W/(m2K) beside new underfloor heating, the usual 100 mm beside radiators."""
        heating = {"id": "heat_distribution_system", "options": {"type_of_system": emitter}}
        document = self.document_of("IE", {"material": "pir_rigid_board"}, heating, measure_id="basement_ceiling_insulation")
        document["home_inventory"]["already_performed_measures"]["heat_distribution_system"]["type_of_system"] = house_emitter
        layer, _ = self.layer_in(document, "basement_ceiling_insulation")
        assert layer.thickness_in_mm == thickness_in_mm

    def test_an_insulated_floor_is_not_beside_new_floor_heating_when_the_house_only_has_it(self) -> None:
        """Underfloor heating the package leaves alone is not installed by it."""
        document = self.document_of("IE", {"material": "pir_rigid_board"}, measure_id="basement_ceiling_insulation")
        document["home_inventory"]["already_performed_measures"]["heat_distribution_system"]["type_of_system"] = "surface_heating"
        assert self.layer_in(document, "basement_ceiling_insulation")[0].thickness_in_mm == 100

    def test_the_economics_state_the_resistance_the_stages_of_a_plan_are_compared_by(self) -> None:
        """100 mm of PIR at 0.022 W/(m K). Without it a layer that changes between two stages would go unnoticed."""
        document = self.document_of("IE", {"material": "pir_rigid_board", "thickness_in_mm": 100})
        attributes = _built(document).context.technical_attributes_by_subject["external_insulation"]
        assert attributes[KeptLayers.RESISTANCE_ATTRIBUTE] == pytest.approx(4.545455)

    def test_another_layer_of_the_package_does_not_change_it(self) -> None:
        """The layer is the one of the package without the cavity fill, so a plan may add the fill in a later stage."""
        fill = {"id": "cavity_wall_insulation", "options": {"material": "eps_beads"}}
        beside, _ = self.layer_of("IE", {"material": "eps_rigid_board"}, fill)
        alone, _ = self.layer_of("IE", {"material": "eps_rigid_board"})
        assert beside.thickness_in_mm == alone.thickness_in_mm == 120

"""What an air conditioner costs in a translated house: a simulated one is priced as its component, an evaporative cooler from the request."""

from typing import Any, Dict, List, Mapping, Optional, Tuple

import pytest

from hisim.economics.facts import InstallationYearOrigin
from hisim.economics.provenance import ParameterOrigin
from hisim.loadtypes import AirConditionerType, ComponentType
from hisim.renovisor.air_conditioner_costs import AirConditionerCosts
from hisim.renovisor.cooling_unit import CoolingUnit
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.economics_only_costs import EconomicsOnlyCosts
from hisim.renovisor.report import ReportStatus
from hisim.renovisor.simulated_purchases import PurchasePlace, PurchasePlaces, SimulatedPurchases
from hisim.renovisor.translate import TranslatedSystem
from hisim.renovisor.whitelist import TranslatorError
from tests.renovisor.test_air_conditioning import Units
from tests.renovisor.test_translate import baseline, translate

pytestmark = pytest.mark.base


class Houses:
    """The unit a house has and the unit a plan buys, as requests state them, and what both come to."""

    SPLIT, MULTI_SPLIT = ComponentType.AIR_CONDITIONER_SPLIT, ComponentType.AIR_CONDITIONER_MULTI_SPLIT
    VRF, COOLER = ComponentType.AIR_CONDITIONER_VRF, ComponentType.EVAPORATIVE_COOLER

    @staticmethod
    def unit(kind: Optional[str], capacity_in_kilowatt: Optional[float], **options: Any) -> Dict[str, Any]:
        """Return a unit's options; None leaves the type or the cooling point out."""
        stated: Dict[str, Any] = {} if kind is None else {"type_of_system": kind}
        if capacity_in_kilowatt is not None:
            stated["cooling_rating_points"] = [Units.point(35, 3.0, capacity_in_kilowatt * 1000.0)]
        return {**stated, **options}

    @staticmethod
    def translated(old: Optional[Mapping[str, Any]], new: Optional[Mapping[str, Any]]) -> TranslatedSystem:
        """Return the house with the old unit and the plan with the new one, each None for no unit."""
        return translate(Units.house(old) if new is None else Units.planned(new, Units.house(old)))

    @staticmethod
    def registered(system: TranslatedSystem) -> List[Tuple[Optional[str], ComponentType, float, List[ComponentType]]]:
        """Return the subject, the class, the size and the successors of every air conditioner the house is registered with."""
        assert system.economic_context is not None and system.economic_context.existing_assets is not None
        return [
            (asset.subject, asset.asset_class, asset.size, asset.replaced_by_asset_classes)
            for asset in system.economic_context.existing_assets.assets if "air_conditioners" in str(asset.subject)
        ]


class TestThePriceIsThatOfTheSimulatedUnit:
    """The class and the size that are paid for are those of the component."""

    @pytest.mark.parametrize(
        "old, new, bought, registered",
        [
            (None, ("split", 7.0), (Houses.SPLIT, 7.0), None),
            (None, ("multi_split", 7.0), (Houses.MULTI_SPLIT, 7.0), None),
            (None, ("vrf", 7.0), (Houses.VRF, 7.0), None),
            (None, ("vrf", None), (Houses.VRF, 2.0), None),
            (None, ("evaporative_cooling", 4.0), (Houses.COOLER, 4.0), None),
            (("split", 5.0), ("split", 7.0), (Houses.SPLIT, 7.0), (Houses.SPLIT, 5.0)),
            (("split", 5.0), ("vrf", 7.0), (Houses.VRF, 7.0), (Houses.SPLIT, 5.0)),
            ((None, 5.0), ("vrf", 7.0), (Houses.VRF, 7.0), (Houses.SPLIT, 5.0)),
            (("evaporative_cooling", 4.0), ("split", 7.0), (Houses.SPLIT, 7.0), (Houses.COOLER, 4.0)),
            (("evaporative_cooling", 4.0), (None, 4.0), (Houses.SPLIT, 4.0), (Houses.COOLER, 4.0)),
            (("evaporative_cooling", None), ("split", 7.0), (Houses.SPLIT, 7.0), (Houses.COOLER, 7.0)),
            (("vrf", 5.0), ("evaporative_cooling", 4.0), (Houses.COOLER, 4.0), (Houses.VRF, 5.0)),
            (("split", None), ("vrf", 7.0), (Houses.VRF, 7.0), (Houses.SPLIT, 2.0)),
            (("evaporative_cooling", 4.0), ("evaporative_cooling", 5.0), (Houses.COOLER, 5.0), (Houses.COOLER, 4.0)),
        ],
    )
    def test_a_plan_buys_one_unit_and_replaces_the_one_the_house_has(
        self, old: Optional[Tuple[Optional[str], Optional[float]]], new: Tuple[Optional[str], float], bought: Tuple[ComponentType, float],
        registered: Optional[Tuple[ComponentType, float]],
    ) -> None:
        """The type a request leaves out is a split unit in both houses, whatever stands or stood there."""
        system = Houses.translated(None if old is None else Houses.unit(*old), Houses.unit(*new))

        purchases = {subject: (facts.asset_class, facts.size) for subject, facts in Units.purchases(system).items()}
        assert purchases == {"air_conditioners": bought}
        assert Houses.registered(system) == ([] if registered is None else [("air_conditioners", *registered, [bought[0]])])
        report = system.report.to_json()
        assert report["subjects"]["air_conditioners"] == "air_conditioners"
        assert report["replaces_subjects"]["air_conditioners"] == ([] if old is None else ["existing_air_conditioners"])
        assert Units.UNIT not in report["subjects"] and "air_conditioners" not in report["unpriced_subjects"]

    @pytest.mark.parametrize(
        "kind, asset_class",
        [
            ("split", Houses.SPLIT), (None, Houses.SPLIT), ("multi_split", Houses.MULTI_SPLIT), ("vrf", Houses.VRF),
            ("evaporative_cooling", Houses.COOLER),
        ],
    )
    def test_a_unit_the_house_keeps_is_registered_as_what_it_is(self, kind: Optional[str], asset_class: ComponentType) -> None:
        """Without a plan for it the unit keeps the name of a part of the house and is replaced by nothing."""
        system = Houses.translated(Houses.unit(kind, 5.0), None)

        assert {subject: (facts.asset_class, facts.size) for subject, facts in Units.purchases(system).items()} == {
            "existing_air_conditioners": (asset_class, 5.0)
        }
        assert Houses.registered(system) == [("existing_air_conditioners", asset_class, 5.0, [])]
        assert system.report.to_json()["subjects"]["existing_air_conditioners"] is None
        assert EconomicsOnlyCosts.EXISTING_PART_NOTE in system.report.to_json()["subject_notes"]["existing_air_conditioners"]

    def test_a_house_without_a_unit_buys_and_keeps_none(self) -> None:
        """Neither a purchase nor a register entry nor a subject."""
        system = Houses.translated(None, None)

        assert Units.purchases(system) == {} and Houses.registered(system) == []
        assert not [subject for subject in system.report.to_json()["subjects"] if "air_conditioners" in subject]

    @pytest.mark.parametrize("new", [None, ("vrf", 7.0)], ids=["kept", "replaced"])
    def test_the_assumed_size_of_an_old_unit_is_an_approximated_line(self, new: Optional[Tuple[str, float]]) -> None:
        """The register entry has the size of the simulated unit, and the report says that nobody stated it."""
        system = Houses.translated(Houses.unit("split", None), None if new is None else Houses.unit(*new))
        line = system.report.line(f"home_inventory.{Units.OCCURRENCE}.cooling_rating_points")

        assert line is not None and line.status in (ReportStatus.APPROXIMATED, ReportStatus.DEFAULTED) and line.note
        assert Houses.registered(system)[0][2] == 2.0

    def test_the_component_says_what_it_is(self) -> None:
        """The type stands in the energy system, so the price needs no second look at the request."""
        for kind, expected in (("vrf", "VRF"), (None, "SPLIT")):
            system = Houses.translated(None, Houses.unit(kind, 7.0))
            assert system.model.imports["cooling"].parameters["air_conditioner_type"] == expected
            write = next(entry for entry in system.report.to_json()["writes"] if entry["field"] == "imports.cooling.parameters.air_conditioner_type")
            assert write["origin"] == ("request_default" if kind is None else "request_converted")

    def test_an_old_unit_gets_no_entry_when_its_successor_has_no_price(self) -> None:
        """An evaporative cooler without a cooling point is unpriced, so nothing could be compared with the old unit."""
        system = Houses.translated(Houses.unit("split", 5.0), Houses.unit("evaporative_cooling", None))

        assert Houses.registered(system) == []
        report = system.report.to_json()
        assert "air_conditioners" in report["unpriced_subjects"]
        assert report["replaces_subjects"]["air_conditioners"] == ["existing_air_conditioners"]

    def test_the_year_of_an_old_unit_is_the_stated_one_or_half_its_life(self) -> None:
        """An undated unit is taken to be at half its life, and the entry says that nobody stated the year."""
        years = {}
        for name, old in (("stated", Houses.unit("split", 5.0, installation_year=2012)), ("unstated", Houses.unit(None, 5.0))):
            context = Houses.translated(old, Houses.unit("vrf", 7.0)).economic_context
            assert context is not None and context.existing_assets is not None
            entry = next(asset for asset in context.existing_assets.assets if asset.subject == "air_conditioners")
            years[name] = (entry.installation_year, entry.installation_year_origin)
        assert years == {"stated": (2012, InstallationYearOrigin.REQUEST), "unstated": (2018, InstallationYearOrigin.MID_LIFE_DEFAULT)}


class TestWhereTheSizeComesFrom:
    """The record of a price names the cooling point of the request, or the translator that sized the unit."""

    @pytest.mark.parametrize("is_planned, pointer", [
        (True, "/package/measures/0/options/cooling_rating_points"),
        (False, "/home_inventory/already_performed_measures/air_conditioners/cooling_rating_points"),
    ])
    def test_a_stated_size_points_at_the_request(self, is_planned: bool, pointer: str) -> None:
        """The planned unit's point stands in the package, the house's own in the inventory."""
        options = Houses.unit("split", 5.0)
        system = Houses.translated(None, options) if is_planned else Houses.translated(options, None)
        origin = next(iter(Units.purchases(system).values())).stated_provenance["size"]

        assert (origin.origin, origin.request_pointer, origin.detail) == (ParameterOrigin.REQUEST, pointer, AirConditionerCosts.STATED_CAPACITY)

    def test_a_size_nobody_stated_is_the_translator_s(self) -> None:
        """The note of the row says so too."""
        system = Houses.translated(None, Houses.unit("split", None))
        origin = Units.purchases(system)["air_conditioners"].stated_provenance["size"]

        assert origin.origin is ParameterOrigin.CONFIG_OVERRIDE
        assert "so the unit is of 2 kW, sized for the house" in system.report.to_json()["subject_notes"]["air_conditioners"]


class TestTheTypeOfAUnit:
    """One function fills a type that the request leaves out."""

    @pytest.mark.parametrize("stated, expected", [(None, "SPLIT"), ("split", "SPLIT"), ("multi_split", "MULTI_SPLIT"), ("vrf", "VRF")])
    def test_the_type_is_the_stated_one_or_split(self, stated: Optional[str], expected: str) -> None:
        """Null and a missing key are the same."""
        assert CoolingUnit.type_of({"type_of_system": stated}) is AirConditionerType[expected]
        assert CoolingUnit.type_of({}) is AirConditionerType.SPLIT

    def test_an_evaporative_cooler_is_no_type_of_a_simulated_unit(self) -> None:
        """It would otherwise be simulated as something it is not."""
        with pytest.raises(KeyError):
            CoolingUnit.type_of({"type_of_system": "evaporative_cooling"})


class TestTheMark:
    """A measure is marked when a component stands for its purchase."""

    @staticmethod
    def marks(document: Mapping[str, Any], *measure_ids: str) -> SimulatedPurchases:
        """Return the marks of the given measures in a translated house."""
        system = translate(document)
        return SimulatedPurchases.of_house(
            measure_ids, RealizedTwin.of(system.model), system.names, system.names.generator, (), {}, None
        )

    def test_the_mark_is_decided_per_occurrence(self) -> None:
        """A split unit is a component of the house, and an evaporative cooler is none."""
        split, cooler = (self.marks(Units.house(Houses.unit(kind, 5.0)), "air_conditioners") for kind in ("split", "evaporative_cooling"))

        assert split.measure_of_component == {Units.UNIT: "air_conditioners"} and cooler.measure_of_component == {}
        facts = split.facts_of("air_conditioners")
        assert facts is not None and (facts.asset_class, facts.size) == (Houses.SPLIT, 5.0)
        assert cooler.facts_of("air_conditioners") is None

    def test_a_change_of_a_loss_is_no_purchase(self) -> None:
        """The insulation of the hot-water tank halves a loss of the tank, but no component is that insulation."""
        assert self.marks(baseline({}), "hot_water_tank_and_pipe_insulation").measures() == frozenset()

    def test_a_measure_with_several_components_is_marked_with_each(self) -> None:
        """A new heating system brings its generator and the buffer, and nothing of the measures that were not asked for."""
        marks = self.marks(Units.house(Houses.unit("split", 5.0)), "heating_system")

        assert marks.measures() == {"heating_system"} and len(marks.measure_of_component) > 1

    def test_a_part_of_another_purchase_is_no_mark(self) -> None:
        """A heating control that is an energy management system brings the simulated energy manager, but is itself priced from the request."""
        system = translate(baseline({
            Units.GENERATOR: "air_source_heat_pump", "already_performed_measures.photovoltaic_system": {},
            "already_performed_measures.optimize_behaviour_for_self_consumption_of_pv": {},
        }))
        marks = SimulatedPurchases.of_house(
            ["temperature_control_system"], RealizedTwin.of(system.model), system.names, None, (), {},
            {"type_of_system": "energy_management_system"},
        )

        assert marks.measure_of_component == {} and list(marks.measure_of_part.values()) == ["temperature_control_system"]

    def test_the_request_prices_no_simulated_kind_of_unit(self) -> None:
        """The table of the request's prices has a class for the evaporative cooler alone."""
        assert [part.choice.classes() for part in EconomicsOnlyCosts.COSTS["air_conditioners"].parts] == [[Houses.COOLER]]


class TestEveryMeasureIsPricedOnce:
    """The translation refuses a measure whose price is read at two places, or at none."""

    @staticmethod
    def check(*places: PurchasePlace, subject: Optional[str] = "air_conditioners") -> None:
        """Check a package with one measure that is priced at the given places."""
        noted = PurchasePlaces()
        for place in places:
            noted.add("air_conditioners", place)
        noted.assert_every_measure_is_priced_once(["air_conditioners"], {} if subject is None else {subject: "air_conditioners"})

    @pytest.mark.parametrize("place", list(PurchasePlace))
    def test_one_place_is_enough(self, place: PurchasePlace) -> None:
        """Several subjects may be priced there: the second time counts as the same place."""
        self.check(place, place)

    def test_two_places_are_refused_with_both_names(self) -> None:
        """The message names the measure and where it is priced."""
        with pytest.raises(TranslatorError, match="'air_conditioners' is priced as a component of the simulated house and as the request"):
            self.check(PurchasePlace.REQUEST, PurchasePlace.COMPONENT)

    def test_the_translator_asks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """With no place noted, the translation of a planned unit is refused."""
        monkeypatch.setattr(PurchasePlaces, "add", lambda *_: None)
        with pytest.raises(TranslatorError, match="acts on air_conditioners"):
            Houses.translated(None, Houses.unit("split", 5.0))

    @pytest.mark.parametrize("subject", [None, "air_conditioners"])
    def test_no_place_is_refused(self, subject: Optional[str]) -> None:
        """A subject alone is not enough: nobody would know its price."""
        with pytest.raises(TranslatorError, match="acts on air_conditioners"):
            self.check(subject=subject)

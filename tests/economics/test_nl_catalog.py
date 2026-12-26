"""The Dutch catalogue is a marked placeholder that computes the amounts RVO's pages state.

`hisim/subsidy_catalog/NL.json` holds the ISDE for owner-occupiers, transcribed by an AI agent from RVO's pages and the
regulation; no person has checked it. The tests hold the marking and the amounts, two of them RVO's own worked examples,
against the shipped file. The Irish catalogue has the same tests in `test_ie_catalog.py`.
"""

import dataclasses
from typing import Any, Dict, Iterable, Optional

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.subsidies import (
    ApplicantActor,
    ApplicantProfile,
    MeasureForSubsidy,
    SubsidyBuildingContext,
    SubsidyCatalog,
    SubsidyContext,
    SubsidyPackageContext,
    solve_cumulation,
)
from hisim.economics.timeline import CostCategory
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.validation import validate_subsidy_catalog
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


class DutchCase:
    """One measure of an owner-occupier in a house of 1975, and what the shipped catalogue awards for it."""

    MARKER = " [AI draft — needs examination]"
    LEGAL_BASIS_PREFIX = "AI-GENERATED PLACEHOLDER (2026-12-22), NEEDS TO BE EXAMINED — "
    U_VALUE = "achieved_u_value_in_watt_per_m2_per_kelvin"
    RESISTANCE = "layer_resistance_in_m2_kelvin_per_watt"

    @classmethod
    def awards(
        cls,
        asset_class: ComponentType,
        size: float,
        unit: Units,
        beside: Iterable[ComponentType] = (),
        attributes: Optional[Dict[str, Any]] = None,
        year: int = 2026,
        applicant: Optional[ApplicantProfile] = None,
        construction_year: int = 1975,
    ) -> Dict[str, float]:
        """Return scheme id -> euro for a measure of the given size, bought beside the given classes for 100,000 EUR."""
        measure = MeasureForSubsidy(
            subject=asset_class.value,
            facts=ComponentCostFacts(asset_class=asset_class, size=size, size_unit=unit, technical_attributes=dict(attributes or {})),
            measure_kind="INSTALL",
            cost_by_category={
                CostCategory.INVESTMENT: UncertainValue.exact(100000.0),
                CostCategory.PLANNING: UncertainValue.exact(0.0),
                CostCategory.REMOVAL: UncertainValue.exact(0.0),
            },
            vat_rate=0.0,
        )
        context = SubsidyContext(
            applicant=applicant or ApplicantProfile(),
            building=SubsidyBuildingContext(construction_year=construction_year),
            package=SubsidyPackageContext(installed_asset_classes=tuple(sorted(item.value for item in {asset_class, *beside}))),
        )
        decision = solve_cumulation(SubsidyCatalog.load("NL"), measure, context, year, lambda _: 1.0)
        return {award.scheme_id: award.upfront_amount.best_estimate for award in decision.applied}


class TestTheMarking:
    """The file says that it is a draft wherever a reader could look, and passes the repository's own check."""

    def test_every_scheme_is_marked_and_the_file_validates(self) -> None:
        """An unmarked scheme would show a user an amount nobody has checked as if it were settled."""
        for scheme in SubsidyCatalog.load("NL").schemes:
            assert scheme.display_name is not None and scheme.display_name.endswith(DutchCase.MARKER), scheme.id
            assert scheme.legal_basis.startswith(DutchCase.LEGAL_BASIS_PREFIX), scheme.id
        assert validate_subsidy_catalog("NL").errors == []


class TestTheAmounts:
    """What the solver awards for a plan made after the budget of 2026 was spent."""

    @pytest.mark.parametrize("year", [2026, 2027])
    def test_a_heat_pump_gets_its_fixed_part_and_its_part_per_kw(self, year: int) -> None:
        """The example RVO gives of 4 kW for 2027, 1,025 + 4 x 120, without its two bonuses. A plan at price year 2026 gets it too."""
        awards = DutchCase.awards(ComponentType.HEAT_PUMP, 4.0, Units.KILOWATT, year=year)
        assert awards == {"NL_ISDE_HEAT_PUMP_BASE_2027": 1025.0, "NL_ISDE_HEAT_PUMP_PER_KW_2027": 480.0}

    def test_the_closed_amounts_of_2026_are_kept_and_not_offered(self) -> None:
        """The example RVO gives of 4 kW for 2026, 1,025 + 4 x 225, can be read from the file; the names say which year is which."""
        schemes = {scheme.id: scheme for scheme in SubsidyCatalog.load("NL").schemes}
        base, per_kw = schemes["NL_ISDE_HEAT_PUMP_BASE_2026"], schemes["NL_ISDE_HEAT_PUMP_PER_KW_2026"]
        assert base.benefit.value_estimate(100000.0, 4.0) + per_kw.benefit.value_estimate(100000.0, 4.0) == 1925.0
        for ident, scheme in schemes.items():
            phrase = "closed since December 2026" if ident.endswith("_2026") else "applications from 5 January 2027"
            assert scheme.display_name is not None and phrase in scheme.display_name, ident

    def test_insulation_doubles_beside_a_heat_pump(self) -> None:
        """The example RVO gives: 36 m2 of roof at 16.25 EUR are 585 EUR, and as much again beside a heat pump."""
        roof = {DutchCase.RESISTANCE: 3.5}
        assert sum(DutchCase.awards(ComponentType.ROOF_INSULATION_OVER_JOISTS, 36.0, Units.SQUARE_METER, attributes=roof).values()) == 585.0
        doubled = DutchCase.awards(ComponentType.ROOF_INSULATION_OVER_JOISTS, 36.0, Units.SQUARE_METER, [ComponentType.HEAT_PUMP], roof)
        assert sum(doubled.values()) == 1170.0

    def test_ventilation_needs_insulation_and_does_not_double_it(self) -> None:
        """400 EUR beside insulation, nothing alone; the insulation keeps its single amount."""
        facade = {DutchCase.RESISTANCE: 3.5, "placement": "external_wall_external"}
        assert not DutchCase.awards(ComponentType.VENTILATION_SYSTEM, 1.0, Units.ANY)
        beside = [ComponentType.WALL_EXTERNAL_INSULATION]
        assert list(DutchCase.awards(ComponentType.VENTILATION_SYSTEM, 1.0, Units.ANY, beside).values()) == [400.0]
        facade_beside_ventilation = DutchCase.awards(ComponentType.WALL_EXTERNAL_INSULATION, 100.0, Units.SQUARE_METER, [ComponentType.VENTILATION_SYSTEM], facade)
        assert sum(facade_beside_ventilation.values()) == 2025.0

    @pytest.mark.parametrize("area_in_m2, amount_in_euro", [(9.0, 0.0), (100.0, 2025.0), (170.0, 3442.5), (300.0, 3442.5)])
    def test_the_facade_has_a_least_and_a_largest_area(self, area_in_m2: float, amount_in_euro: float) -> None:
        """Nothing below 10 m2, and no more than for 170 m2."""
        awards = DutchCase.awards(
            ComponentType.WALL_EXTERNAL_INSULATION, area_in_m2, Units.SQUARE_METER, attributes={DutchCase.RESISTANCE: 3.5, "placement": "external_wall_external"}
        )
        assert sum(awards.values()) == pytest.approx(amount_in_euro)

    @pytest.mark.parametrize("placement, resistance, scheme", [("external_wall_cavity", 1.1, "CAVITY_WALL"), ("external_wall_internal", 3.5, "FACADE")])
    def test_a_cavity_fill_and_a_dry_lining_get_different_grants(self, placement: str, resistance: float, scheme: str) -> None:
        """Both are one asset class; the placement tells them apart."""
        awards = DutchCase.awards(ComponentType.WALL_INTERNAL_INSULATION, 50.0, Units.SQUARE_METER, attributes={DutchCase.RESISTANCE: resistance, "placement": placement})
        assert set(awards) == {f"NL_ISDE_{scheme}_2027"}

    @pytest.mark.parametrize("u_value, per_m2", [(0.9, 55.0), (1.3, 30.0), (1.9, 0.0)])
    def test_the_glass_grant_follows_the_u_value(self, u_value: float, per_m2: float) -> None:
        """Good triple windows and HR++ glass have amounts of their own."""
        awards = DutchCase.awards(ComponentType.WINDOWS_TRIPLE_GLAZED, 20.0, Units.SQUARE_METER, attributes={DutchCase.U_VALUE: u_value})
        assert sum(awards.values()) == pytest.approx(20.0 * per_m2)

    def test_a_heat_network_gets_a_lump_sum(self) -> None:
        """3,775 EUR for the connection."""
        assert list(DutchCase.awards(ComponentType.DISTRICT_HEATING, 10.0, Units.KILOWATT).values()) == [3775.0]


class TestWhoGetsIt:
    """The ISDE for homes is for owners who live there, in houses built before 2019."""

    def test_a_landlord_and_a_new_house_get_nothing(self) -> None:
        """Landlords have a programme of their own, which is not in the file."""
        landlord = ApplicantProfile(actor=ApplicantActor.LANDLORD)
        assert not DutchCase.awards(ComponentType.HEAT_PUMP, 8.0, Units.KILOWATT, applicant=landlord)
        assert not DutchCase.awards(ComponentType.HEAT_PUMP, 8.0, Units.KILOWATT, construction_year=2019)


@pytest.mark.parametrize("snapshot, year, offered", [("2026-12-22", 2026, False), ("2026-12-01", 2026, True), (None, 2026, True), ("2026-12-22", 2025, True)])
def test_a_scheme_that_ended_before_the_snapshot_is_not_offered_in_that_year(snapshot: Optional[str], year: int, offered: bool) -> None:
    """A budget spent on 18 December pays nobody who plans on 22 December; other years compare by the year alone."""
    catalog = SubsidyCatalog.load("NL")
    ended = dataclasses.replace(catalog.schemes[0], valid_from="2025-01-01", valid_to="2026-12-18")
    catalog.schemes, catalog.snapshot_date = [ended], snapshot
    assert bool(catalog.candidate_schemes(ended.asset_classes[0], ended.measure_kinds[0], None, year)) is offered

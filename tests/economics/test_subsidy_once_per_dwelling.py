"""The shipped catalogs' grants a dwelling gets only once, shared out over several measures and stages.

Outer wall insulation and dry lining qualify for one Dutch facade grant, three roof layers for one roof grant, five floor
layers for Ireland's one floor grant of 3,500 EUR. A share of the cost (Germany's BEG EM, Ireland's Warmer Homes) and a
grant shared by size (Ireland's solar grant) are paid on every measure. The rules themselves, on schemes made up for the
purpose, are tested in ``test_dwelling_subsidies.py``.
"""

import json
import os
from typing import Any, Dict, Iterable, Optional

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import ExistingAsset
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.subsidies import (
    ApplicantProfile,
    DwellingType,
    EarlierGrants,
    MeasureForSubsidy,
    StagePurchases,
    SubsidyBuildingContext,
    SubsidyCatalog,
    SubsidyContext,
    SubsidyDecision,
    SubsidyPackageContext,
    solve_dwelling_cumulation,
)
from hisim.economics.timeline import CostCategory
from hisim.economics.validation import validate_all
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base

U_VALUE = "achieved_u_value_in_watt_per_m2_per_kelvin"
RESISTANCE = "layer_resistance_in_m2_kelvin_per_watt"


def _measure(
    subject: str,
    asset_class: ComponentType,
    size: float,
    unit: Units,
    cost_in_euro: float = 20000.0,
    attributes: Optional[Dict[str, Any]] = None,
    measure_kind: str = "INSTALL",
) -> MeasureForSubsidy:
    """Build one `MeasureForSubsidy` with year-0 investment cost and technical attributes."""
    return MeasureForSubsidy(
        subject=subject,
        facts=ComponentCostFacts(
            asset_class=asset_class,
            size=size,
            size_unit=unit,
            technical_attributes=dict(attributes or {}),
        ),
        measure_kind=measure_kind,
        cost_by_category={
            CostCategory.INVESTMENT: UncertainValue.exact(cost_in_euro),
            CostCategory.PLANNING: UncertainValue.exact(0.0),
            CostCategory.REMOVAL: UncertainValue.exact(0.0),
        },
        vat_rate=0.0,
    )


def _nl_context(installed: Iterable[ComponentType]) -> SubsidyContext:
    """Owner-occupier context for a 1975 Dutch house installing `installed`."""
    return SubsidyContext(
        applicant=ApplicantProfile(),
        building=SubsidyBuildingContext(construction_year=1975),
        package=SubsidyPackageContext(installed_asset_classes=tuple(sorted({item.value for item in installed}))),
    )


def _ie_context(
    installed: Iterable[ComponentType],
    *,
    managed_full_retrofit: bool = True,
    first_time_buyer: Optional[bool] = None,
    receives_means_tested_benefit: Optional[bool] = None,
    construction_year: int = 1990,
) -> SubsidyContext:
    """Owner-occupier context for a detached Irish house installing `installed`."""
    return SubsidyContext(
        applicant=ApplicantProfile(
            managed_full_retrofit=managed_full_retrofit,
            first_time_buyer=first_time_buyer,
            receives_means_tested_benefit=receives_means_tested_benefit,
        ),
        building=SubsidyBuildingContext(
            construction_year=construction_year,
            dwelling_type=DwellingType.DETACHED,
        ),
        package=SubsidyPackageContext(installed_asset_classes=tuple(sorted({item.value for item in installed}))),
    )


def _awarded_by_subject(decisions) -> Dict[str, Dict[str, float]]:
    """Return subject -> {scheme_id: best-estimate upfront euro} for all decisions."""
    return {
        decision.measure_subject: {
            award.scheme_id: award.upfront_amount.best_estimate for award in decision.applied
        }
        for decision in decisions
    }


def _reason(decision: SubsidyDecision, scheme_id: str) -> str:
    """Return why one measure does not get one scheme; fails when the scheme is not among the rejected ones."""
    return next(str(row["reason"]) for row in decision.rejected if row["scheme_id"] == scheme_id)


class TestCatalogOncePerDwellingSchema:
    """Which shipped schemes are marked `once_per_dwelling`."""

    def test_shipped_catalogs_mark_once_per_dwelling_cleanly_and_validate(self) -> None:
        """AT, IE lump sums, and NL ISDE schemes declare once_per_dwelling; DE shares and IE shared/loan schemes do not."""
        assert validate_all().errors == []

        at_catalog = SubsidyCatalog.load("AT")
        assert all(scheme.once_per_dwelling for scheme in at_catalog.schemes)

        de_catalog = SubsidyCatalog.load("DE")
        assert not any(scheme.once_per_dwelling for scheme in de_catalog.schemes)

        ie_catalog = SubsidyCatalog.load("IE")
        not_once = {scheme.id for scheme in ie_catalog.schemes if not scheme.once_per_dwelling}
        assert not_once == {"IE_SEAI_SOLAR_PV", "IE_SEAI_WARMER_HOMES", "IE_HEULS_LOAN"}

        nl_catalog = SubsidyCatalog.load("NL")
        assert {scheme.id for scheme in nl_catalog.schemes if not scheme.once_per_dwelling} == {
            f"NL_ISDE_{name}_{year}"
            for year in (2026, 2027)
            for name in (
                "HEAT_PUMP_PER_KW", "GLASS_NEW_FRAMES", "GLASS_NEW_FRAMES_DOUBLED", "GLASS_HR", "GLASS_HR_DOUBLED",
                "DOOR_1_0", "DOOR_1_0_DOUBLED", "DOOR_1_5", "DOOR_1_5_DOUBLED",
            )
        }

    @pytest.mark.parametrize("country", ["AT", "DE", "IE", "NL"])
    def test_every_fixed_amount_says_whether_it_is_paid_again(self, country: str) -> None:
        """A scheme without the key is paid to every measure, so a fixed amount has to state it, also when it is false."""
        with open(os.path.join(SubsidyCatalog.DEFAULT_PATH, f"{country}.json"), encoding="utf-8") as file:
            schemes = json.load(file)["schemes"]
        silent = [
            item["id"]
            for item in schemes
            if item["benefit"]["kind"] in ("LUMP_SUM", "PER_UNIT", "TIERED_PER_UNIT")
            and not {"once_per_dwelling", "aggregate_over_subjects_in_stage"} & set(item)
        ]
        assert not silent


class TestDutchOncePerDwelling:
    """RVO ISDE grants pay once per dwelling even when multiple measures target the same element."""

    def test_facade_outer_and_dry_lining_receive_grant_once_and_higher_area_wins(self) -> None:
        """Outer insulation (120 m2) and dry lining (80 m2) must not both collect the facade grant.

        Dry lining is placed first in the list to prove the higher-value outer measure wins
        regardless of input ordering, taking both base and doubled schemes while dry lining is held back.
        """
        catalog = SubsidyCatalog.load("NL")
        dry_lining = _measure(
            "facade_internal",
            ComponentType.WALL_INTERNAL_INSULATION,
            80.0,
            Units.SQUARE_METER,
            attributes={RESISTANCE: 3.5, "placement": "external_wall_internal"},
        )
        outer_wall = _measure(
            "facade_external",
            ComponentType.WALL_EXTERNAL_INSULATION,
            120.0,
            Units.SQUARE_METER,
            attributes={RESISTANCE: 3.5, "placement": "external_wall_external"},
        )
        heat_pump = _measure("heat_pump", ComponentType.HEAT_PUMP, 6.0, Units.KILOWATT)
        context = _nl_context([ComponentType.WALL_INTERNAL_INSULATION, ComponentType.WALL_EXTERNAL_INSULATION, ComponentType.HEAT_PUMP])

        decisions = solve_dwelling_cumulation(catalog, [dry_lining, outer_wall, heat_pump], context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        assert awarded["facade_external"] == {
            "NL_ISDE_FACADE_2027": pytest.approx(120.0 * 20.25),
            "NL_ISDE_FACADE_DOUBLED_2027": pytest.approx(120.0 * 20.25),
        }
        assert awarded["facade_internal"] == {}
        assert decisions[0].discounted_support_in_euro == 0.0
        for scheme_id in ("NL_ISDE_FACADE_2027", "NL_ISDE_FACADE_DOUBLED_2027"):
            assert "facade_external" in _reason(decisions[0], scheme_id)

    def test_cavity_fill_and_outer_wall_remain_separate_schemes_and_both_are_paid(self) -> None:
        """Cavity wall and facade insulation are distinct RVO measure types and must both still pay."""
        catalog = SubsidyCatalog.load("NL")
        cavity = _measure(
            "wall_cavity",
            ComponentType.WALL_INTERNAL_INSULATION,
            80.0,
            Units.SQUARE_METER,
            attributes={RESISTANCE: 1.1, "placement": "external_wall_cavity"},
        )
        outer = _measure(
            "wall_outer",
            ComponentType.WALL_EXTERNAL_INSULATION,
            100.0,
            Units.SQUARE_METER,
            attributes={RESISTANCE: 3.5, "placement": "external_wall_external"},
        )
        context = _nl_context([ComponentType.WALL_INTERNAL_INSULATION, ComponentType.WALL_EXTERNAL_INSULATION])

        decisions = solve_dwelling_cumulation(catalog, [cavity, outer], context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        assert awarded["wall_cavity"]["NL_ISDE_CAVITY_WALL_2027"] == pytest.approx(80.0 * 6.0)
        assert awarded["wall_outer"]["NL_ISDE_FACADE_2027"] == pytest.approx(100.0 * 20.25)

    def test_three_roof_measures_receive_roof_grant_once(self) -> None:
        """Between-joists, over-joists and warm roof all match NL_ISDE_ROOF_2027; only one wins."""
        catalog = SubsidyCatalog.load("NL")
        measures = [
            _measure("roof_between", ComponentType.ROOF_INSULATION_BETWEEN_JOISTS, 60.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5}),
            _measure("roof_over", ComponentType.ROOF_INSULATION_OVER_JOISTS, 100.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5}),
            _measure("roof_warm", ComponentType.WARM_ROOF_INSULATION, 100.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5}),
        ]
        context = _nl_context([m.facts.asset_class for m in measures])

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        assert awarded["roof_over"] == {"NL_ISDE_ROOF_2027": pytest.approx(100.0 * 16.25)}
        assert awarded["roof_between"] == {}
        assert awarded["roof_warm"] == {}
        assert "roof_over" in _reason(decisions[0], "NL_ISDE_ROOF_2027")
        assert "roof_over" in _reason(decisions[2], "NL_ISDE_ROOF_2027")

    def test_two_floor_measures_receive_floor_grant_once(self) -> None:
        """Basement ceiling and ground floor both map to BASEMENT_CEILING_BOTTOM_INSULATION; only one wins."""
        catalog = SubsidyCatalog.load("NL")
        measures = [
            _measure("floor_basement", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 50.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5}),
            _measure("floor_ground", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 80.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5}),
        ]
        context = _nl_context([ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION])

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        assert awarded["floor_ground"] == {"NL_ISDE_FLOOR_2027": pytest.approx(80.0 * 5.5)}
        assert awarded["floor_basement"] == {}

    def test_second_heat_pump_receives_the_amount_per_kilowatt_only(self) -> None:
        """Two heat pumps both get the amount per kW; the fixed part (1,025 EUR) goes to the larger one alone."""
        catalog = SubsidyCatalog.load("NL")
        small = _measure("hp_small", ComponentType.HEAT_PUMP, 4.0, Units.KILOWATT)
        large = _measure("hp_large", ComponentType.HEAT_PUMP, 10.0, Units.KILOWATT)
        context = _nl_context([ComponentType.HEAT_PUMP])

        decisions = solve_dwelling_cumulation(catalog, [small, large], context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        assert awarded["hp_large"] == {
            "NL_ISDE_HEAT_PUMP_BASE_2027": pytest.approx(1025.0),
            "NL_ISDE_HEAT_PUMP_PER_KW_2027": pytest.approx(1200.0),
        }
        assert awarded["hp_small"] == {"NL_ISDE_HEAT_PUMP_PER_KW_2027": pytest.approx(480.0)}

    def test_window_measures_of_one_stage_share_the_45_square_metres(self) -> None:
        """Three window measures of 30 m2 get 30 EUR on 45 m2 together, 450 EUR each; 30 m2 alone get 900 EUR, also after an earlier stage."""
        catalog = SubsidyCatalog.load("NL")
        context = _nl_context([ComponentType.WINDOWS_TRIPLE_GLAZED])
        windows = [
            _measure(name, ComponentType.WINDOWS_TRIPLE_GLAZED, 30.0, Units.SQUARE_METER, attributes={U_VALUE: 1.3}) for name in ("front", "back", "side")
        ]
        key = (ComponentType.WINDOWS_TRIPLE_GLAZED, Units.SQUARE_METER)

        together = solve_dwelling_cumulation(catalog, windows, context, 2026, lambda _: 1.0, stage_purchases=StagePurchases({key: 90.0}, {key: 90.0}))
        later = solve_dwelling_cumulation(
            catalog, windows[:1], context, 2026, lambda _: 1.0, earlier_grants=EarlierGrants({"NL_ISDE_GLASS_HR_2027": "back (stage 1)"})
        )

        assert _awarded_by_subject(together) == {name: {"NL_ISDE_GLASS_HR_2027": pytest.approx(450.0)} for name in ("front", "back", "side")}
        assert _awarded_by_subject(later) == {"front": {"NL_ISDE_GLASS_HR_2027": pytest.approx(900.0)}}

    @pytest.mark.parametrize(
        "received, asset_class",
        [("NL_ISDE_ROOF_2027", ComponentType.WARM_ROOF_INSULATION), ("NL_ISDE_ATTIC_FLOOR_2027", ComponentType.WARM_ROOF_INSULATION),
         ("NL_ISDE_ROOF_2027", ComponentType.TOP_CEILING_UPPER_INSULATION)],
    )
    def test_a_later_stage_gets_no_second_grant_of_a_type_nor_its_doubling(self, received: str, asset_class: ComponentType) -> None:
        """Roof and attic floor are one type of insulation; a heat pump beside the second measure does not bring the doubling alone."""
        catalog = SubsidyCatalog.load("NL")
        second = _measure("second", asset_class, 80.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5})
        context = _nl_context([asset_class, ComponentType.HEAT_PUMP])

        assert len(solve_dwelling_cumulation(catalog, [second], context, 2026, lambda _: 1.0)[0].applied) == 2
        decision = solve_dwelling_cumulation(catalog, [second], context, 2026, lambda _: 1.0, earlier_grants=EarlierGrants({received: "first (stage 1)"}))[0]
        assert not decision.applied


class TestIrishOncePerDwelling:
    """SEAI fixed grants pay once per dwelling across competing measures and excluded variants."""

    def test_five_floor_measures_receive_floor_grant_once_and_undetermined_edge_is_held_back(self) -> None:
        """Five floor layers get 3,500 EUR once, not 17,500 EUR; full-value beats cost-clamped; undetermined drops."""
        catalog = SubsidyCatalog.load("IE")
        measures = [
            # Cost-clamped measure placed first (2,000 EUR < 3,500 EUR) must lose to a full 3,500 EUR measure.
            _measure("floor_clamped", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 40.0, Units.SQUARE_METER, cost_in_euro=2000.0, attributes={U_VALUE: 0.25}),
            _measure("floor_ceiling", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 80.0, Units.SQUARE_METER, cost_in_euro=8000.0, attributes={U_VALUE: 0.25}),
            _measure("floor_basement_in", ComponentType.BASEMENT_WALLS_INTERNAL_INSULATION, 60.0, Units.SQUARE_METER, cost_in_euro=7000.0, attributes={U_VALUE: 0.25}),
            _measure("floor_basement_out", ComponentType.GROUND_EXTERNAL_INSULATION, 60.0, Units.SQUARE_METER, cost_in_euro=9000.0, attributes={U_VALUE: 0.25}),
            # Foundation edge has no simulated U-value (normally UNDETERMINED for IE_SEAI_OSS_FLOOR).
            _measure("floor_foundation_edge", ComponentType.GROUND_EXTERNAL_INSULATION, 30.0, Units.SQUARE_METER, cost_in_euro=5000.0, attributes={}),
        ]
        context = _ie_context([m.facts.asset_class for m in measures], receives_means_tested_benefit=False)

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        total_floor_grant = sum(grants.get("IE_SEAI_OSS_FLOOR", 0.0) for grants in awarded.values())
        assert total_floor_grant == pytest.approx(3500.0)
        assert awarded["floor_ceiling"] == {"IE_SEAI_OSS_FLOOR": pytest.approx(3500.0)}
        for loser in ("floor_clamped", "floor_basement_in", "floor_basement_out", "floor_foundation_edge"):
            assert "IE_SEAI_OSS_FLOOR" not in awarded[loser]
        # Undetermined foundation edge must no longer promise another 3,500 EUR.
        edge_decision = decisions[4]
        assert not any(item["scheme_id"] == "IE_SEAI_OSS_FLOOR" for item in edge_decision.undetermined)
        assert "floor_ceiling" in _reason(edge_decision, "IE_SEAI_OSS_FLOOR")
        assert edge_decision.undetermined_upper_bound_in_euro == 0.0

    def test_three_roof_measures_receive_rafter_grant_once(self) -> None:
        """All three roof asset classes map to IE_SEAI_OSS_RAFTER_HOUSE; only one receives 3,000 EUR."""
        catalog = SubsidyCatalog.load("IE")
        measures = [
            _measure("roof_between", ComponentType.ROOF_INSULATION_BETWEEN_JOISTS, 80.0, Units.SQUARE_METER, attributes={U_VALUE: 0.18}),
            _measure("roof_over", ComponentType.ROOF_INSULATION_OVER_JOISTS, 80.0, Units.SQUARE_METER, attributes={U_VALUE: 0.18}),
            _measure("roof_warm", ComponentType.WARM_ROOF_INSULATION, 80.0, Units.SQUARE_METER, attributes={U_VALUE: 0.18}),
        ]
        context = _ie_context([m.facts.asset_class for m in measures], receives_means_tested_benefit=False)

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        total_rafter = sum(grants.get("IE_SEAI_OSS_RAFTER_HOUSE", 0.0) for grants in awarded.values())
        assert total_rafter == pytest.approx(3000.0)
        assert awarded["roof_between"]["IE_SEAI_OSS_RAFTER_HOUSE"] == pytest.approx(3000.0)
        assert "IE_SEAI_OSS_RAFTER_HOUSE" not in awarded["roof_over"]
        assert "IE_SEAI_OSS_RAFTER_HOUSE" not in awarded["roof_warm"]

    def test_two_attic_measures_with_enhanced_grant_do_not_fall_back_to_standard_grant(self) -> None:
        """Awarding IE_SEAI_ATTIC_ENHANCED_DETACHED must also block its excluded standard variant on a second attic."""
        catalog = SubsidyCatalog.load("IE")
        measures = [
            _measure("attic_main", ComponentType.TOP_CEILING_UPPER_INSULATION, 70.0, Units.SQUARE_METER, attributes={U_VALUE: 0.16}),
            _measure("attic_extension", ComponentType.TOP_CEILING_UPPER_INSULATION, 40.0, Units.SQUARE_METER, attributes={U_VALUE: 0.16}),
        ]
        context = _ie_context([ComponentType.TOP_CEILING_UPPER_INSULATION], managed_full_retrofit=False, first_time_buyer=True, construction_year=2008)

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        assert awarded["attic_main"] == {"IE_SEAI_ATTIC_ENHANCED_DETACHED": pytest.approx(2500.0)}
        assert awarded["attic_extension"] == {}
        for scheme_id in ("IE_SEAI_ATTIC_ENHANCED_DETACHED", "IE_SEAI_ATTIC_DETACHED"):
            assert "attic_main" in _reason(decisions[1], scheme_id)

    def test_a_later_stage_gets_no_second_attic_grant_of_the_other_variant(self) -> None:
        """After the enhanced attic grant of an earlier stage the standard one is not paid either."""
        attic = _measure("attic", ComponentType.TOP_CEILING_UPPER_INSULATION, 70.0, Units.SQUARE_METER, attributes={U_VALUE: 0.16})
        context = _ie_context([ComponentType.TOP_CEILING_UPPER_INSULATION], first_time_buyer=False, receives_means_tested_benefit=False)
        earlier = EarlierGrants({"IE_SEAI_ATTIC_ENHANCED_DETACHED": "attic_main (stage 1)"})

        decision = solve_dwelling_cumulation(SubsidyCatalog.load("IE"), [attic], context, 2026, lambda _: 1.0, earlier_grants=earlier)[0]

        assert not decision.applied
        assert "attic_main (stage 1)" in _reason(decision, "IE_SEAI_ATTIC_DETACHED")

    def test_the_order_of_wall_grants_over_stages_follows_seai(self) -> None:
        """After a cavity grant the two others are paid, after dry lining only external insulation, after external insulation none."""
        catalog = SubsidyCatalog.load("IE")
        grants = {"cavity": "IE_SEAI_CAVITY_WALL_DETACHED", "internal": "IE_SEAI_INTERNAL_WALL_DETACHED", "external": "IE_SEAI_EXTERNAL_WALL_DETACHED"}
        walls = [
            _measure(name, asset_class, 100.0, Units.SQUARE_METER, attributes={U_VALUE: 0.2, "placement": f"external_wall_{name}"})
            for name, asset_class in (
                ("cavity", ComponentType.WALL_INTERNAL_INSULATION),
                ("internal", ComponentType.WALL_INTERNAL_INSULATION),
                ("external", ComponentType.WALL_EXTERNAL_INSULATION),
            )
        ]
        context = _ie_context([wall.facts.asset_class for wall in walls], receives_means_tested_benefit=False)

        def paid_after(earlier: EarlierGrants) -> set:
            """Return which walls are paid when an earlier stage received the given grants."""
            decisions = solve_dwelling_cumulation(catalog, walls, context, 2026, lambda _: 1.0, earlier_grants=earlier)
            return {decision.measure_subject for decision in decisions if decision.applied}

        assert paid_after(EarlierGrants()) == {"cavity", "internal", "external"}
        assert paid_after(EarlierGrants({grants["cavity"]: "first"})) == {"internal", "external"}
        assert paid_after(EarlierGrants({grants["internal"]: "first"})) == {"external"}
        assert paid_after(EarlierGrants({grants["external"]: "first"})) == set()

    def test_central_heating_grant_paid_once_across_radiators_and_floor_heating(self) -> None:
        """Radiators and underfloor heating beside a heat pump share IE_SEAI_HEAT_PUMP_CENTRAL_HEATING_HOUSE; paid once."""
        catalog = SubsidyCatalog.load("IE")
        measures = [
            _measure("radiators", ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR, 1.0, Units.ANY, cost_in_euro=6000.0, measure_kind="REPLACE"),
            _measure("underfloor", ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING, 1.0, Units.ANY, cost_in_euro=8000.0, measure_kind="REPLACE"),
        ]
        context = SubsidyContext(
            applicant=ApplicantProfile(receives_means_tested_benefit=False),
            building=SubsidyBuildingContext(
                construction_year=1990,
                dwelling_type=DwellingType.DETACHED,
                existing_heating=ExistingAsset(
                    asset_class=ComponentType.OIL_HEATER,
                    size=15.0,
                    size_unit=Units.KILOWATT,
                    installation_year=1995,
                    energy_carrier=EnergyCarrier.HEATING_OIL,
                ),
            ),
            package=SubsidyPackageContext(
                installed_asset_classes=tuple(
                    sorted(
                        {
                            ComponentType.HEAT_PUMP.value,
                            ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR.value,
                            ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING.value,
                        }
                    )
                )
            ),
        )

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        total = sum(grants.get("IE_SEAI_HEAT_PUMP_CENTRAL_HEATING_HOUSE", 0.0) for grants in awarded.values())
        assert total == pytest.approx(2000.0)
        assert awarded["radiators"] == {"IE_SEAI_HEAT_PUMP_CENTRAL_HEATING_HOUSE": pytest.approx(2000.0)}
        assert awarded["underfloor"] == {}

    def test_ineligible_second_measure_keeps_its_own_condition_rejection_reason(self) -> None:
        """A measure that fails its own technical U-value limit reports that failure, not once-per-dwelling."""
        catalog = SubsidyCatalog.load("IE")
        good = _measure("floor_good", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 80.0, Units.SQUARE_METER, attributes={U_VALUE: 0.25})
        poor = _measure("floor_poor", ComponentType.GROUND_EXTERNAL_INSULATION, 80.0, Units.SQUARE_METER, attributes={U_VALUE: 0.50})
        context = _ie_context([ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, ComponentType.GROUND_EXTERNAL_INSULATION])

        decisions = solve_dwelling_cumulation(catalog, [good, poor], context, 2026, lambda _: 1.0)

        assert _reason(decisions[1], "IE_SEAI_OSS_FLOOR").startswith("condition not met:")


class TestUnaffectedSchemesAndNormalPlans:
    """Measures that share no once-per-dwelling grant are each paid in full, and so are shares of the cost."""

    def test_one_measure_per_element_gets_every_grant_and_its_doubling(self) -> None:
        """100 m2 of facade at 20.25 EUR, 80 m2 of roof at 16.25 EUR and 60 m2 of floor at 5.50 EUR, each doubled beside the others."""
        catalog = SubsidyCatalog.load("NL")
        measures = [
            _measure("facade", ComponentType.WALL_EXTERNAL_INSULATION, 100.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5, "placement": "external_wall_external"}),
            _measure("roof", ComponentType.WARM_ROOF_INSULATION, 80.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5}),
            _measure("floor", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 60.0, Units.SQUARE_METER, attributes={RESISTANCE: 3.5}),
        ]
        context = _nl_context([m.facts.asset_class for m in measures])

        assert _awarded_by_subject(solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)) == {
            "facade": {"NL_ISDE_FACADE_2027": 2025.0, "NL_ISDE_FACADE_DOUBLED_2027": 2025.0},
            "roof": {"NL_ISDE_ROOF_2027": 1300.0, "NL_ISDE_ROOF_DOUBLED_2027": 1300.0},
            "floor": {"NL_ISDE_FLOOR_2027": 330.0, "NL_ISDE_FLOOR_DOUBLED_2027": 330.0},
        }

    def test_german_beg_em_envelope_still_pays_on_every_envelope_measure(self) -> None:
        """Percentage-of-cost schemes (DE_BEG_EM_ENVELOPE_2024) are not once_per_dwelling."""
        catalog = SubsidyCatalog.load("DE")
        measures = [
            _measure("wall_ext", ComponentType.WALL_EXTERNAL_INSULATION, 100.0, Units.SQUARE_METER, cost_in_euro=10000.0, attributes={"u_value": 0.18}),
            _measure("wall_int", ComponentType.WALL_INTERNAL_INSULATION, 80.0, Units.SQUARE_METER, cost_in_euro=8000.0, attributes={"u_value": 0.18}),
        ]
        context = SubsidyContext(
            applicant=ApplicantProfile(),
            building=SubsidyBuildingContext(
                construction_year=1985,
                residential_floor_area_in_m2=150.0,
                commercial_floor_area_in_m2=0.0,
                has_renovation_roadmap=True,
            ),
        )
        discount = EconomicParameters(price_basis_year=2024).discount_factor

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2024, discount)
        awarded = _awarded_by_subject(decisions)

        assert awarded["wall_ext"]["DE_BEG_EM_ENVELOPE_2024"] == pytest.approx(1500.0)
        assert awarded["wall_ext"]["DE_BEG_EM_ENVELOPE_ISFP_2024"] == pytest.approx(500.0)
        assert awarded["wall_int"]["DE_BEG_EM_ENVELOPE_2024"] == pytest.approx(1200.0)
        assert awarded["wall_int"]["DE_BEG_EM_ENVELOPE_ISFP_2024"] == pytest.approx(400.0)

    def test_irish_warmer_homes_still_pays_100_percent_on_every_measure(self) -> None:
        """Warmer Homes is a whole-dwelling share scheme and must still fund every eligible measure."""
        catalog = SubsidyCatalog.load("IE")
        measures = [
            _measure("floor_1", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, 60.0, Units.SQUARE_METER, cost_in_euro=6000.0, attributes={U_VALUE: 0.25}),
            _measure("floor_2", ComponentType.GROUND_EXTERNAL_INSULATION, 50.0, Units.SQUARE_METER, cost_in_euro=5000.0, attributes={U_VALUE: 0.25}),
        ]
        context = _ie_context([ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, ComponentType.GROUND_EXTERNAL_INSULATION], receives_means_tested_benefit=True)

        decisions = solve_dwelling_cumulation(catalog, measures, context, 2026, lambda _: 1.0)
        awarded = _awarded_by_subject(decisions)

        assert awarded["floor_1"] == {"IE_SEAI_WARMER_HOMES": pytest.approx(6000.0)}
        assert awarded["floor_2"] == {"IE_SEAI_WARMER_HOMES": pytest.approx(5000.0)}

    def test_irish_solar_pv_still_aggregates_across_two_arrays(self) -> None:
        """IE_SEAI_SOLAR_PV uses aggregate_over_subjects_in_stage (not once_per_dwelling) to split 1,800 EUR across arrays."""
        catalog = SubsidyCatalog.load("IE")
        south = _measure("pv_south", ComponentType.PV, 2.0, Units.KILOWATT, cost_in_euro=4000.0)
        east = _measure("pv_east", ComponentType.PV, 2.0, Units.KILOWATT, cost_in_euro=4000.0)
        context = _ie_context([ComponentType.PV], managed_full_retrofit=False, receives_means_tested_benefit=False)
        purchases = StagePurchases(
            bought={(ComponentType.PV, Units.KILOWATT): 4.0},
            paid={(ComponentType.PV, Units.KILOWATT): 4.0},
        )

        decisions = solve_dwelling_cumulation(
            catalog, [south, east], context, 2026, lambda _: 1.0, stage_purchases=purchases
        )
        awarded = _awarded_by_subject(decisions)

        assert awarded["pv_south"] == {"IE_SEAI_SOLAR_PV": pytest.approx(900.0)}
        assert awarded["pv_east"] == {"IE_SEAI_SOLAR_PV": pytest.approx(900.0)}


class TestEvaluator:
    """The evaluator books what the solver decided."""

    def test_evaluator_books_dutch_facade_grant_once_on_timeline(self) -> None:
        """EconomicEvaluator with outer insulation and dry lining books one facade grant, not two."""
        database = CostDatabase()
        catalog = SubsidyCatalog.load("NL")
        inputs = EvaluationInputs(
            simulation_year=2026,
            simulated_period_fraction=1.0,
            cost_facts=[
                SubjectCostFacts(
                    "facade_outer",
                    ComponentCostFacts(
                        asset_class=ComponentType.WALL_EXTERNAL_INSULATION,
                        size=100.0,
                        size_unit=Units.SQUARE_METER,
                        investment_cost_override_in_euro=UncertainValue.exact(20000.0),
                        lifetime_override_in_years=40.0,
                        override_source="test",
                        technical_attributes={RESISTANCE: 3.5, "placement": "external_wall_external"},
                    ),
                ),
                SubjectCostFacts(
                    "facade_dry_lining",
                    ComponentCostFacts(
                        asset_class=ComponentType.WALL_INTERNAL_INSULATION,
                        size=80.0,
                        size_unit=Units.SQUARE_METER,
                        investment_cost_override_in_euro=UncertainValue.exact(12000.0),
                        lifetime_override_in_years=40.0,
                        override_source="test",
                        technical_attributes={RESISTANCE: 3.5, "placement": "external_wall_internal"},
                    ),
                ),
            ],
            subsidy_context=SubsidyContext(
                applicant=ApplicantProfile(),
                building=SubsidyBuildingContext(construction_year=1975),
            ),
        )
        perspective = Perspective(
            id="nl_full",
            installation_context=InstallationContext.GREENFIELD,
            actor_scope=ActorScope.SYSTEM,
            subsidy_mode=SubsidyMode.full(),
        )
        result = EconomicEvaluator(database, EconomicParameters(country="NL", price_basis_year=2026), catalog).evaluate(inputs, perspective)

        subsidy_entries = [entry for entry in result.timeline.entries if entry.category is CostCategory.SUBSIDY]
        assert len(subsidy_entries) == 1
        assert subsidy_entries[0].subject == "facade_outer"
        assert subsidy_entries[0].subsidy_scheme_id == "NL_ISDE_FACADE_2027"
        assert subsidy_entries[0].amount_in_euro.best_estimate == pytest.approx(-100.0 * 20.25)

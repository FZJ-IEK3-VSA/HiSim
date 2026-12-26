"""A grant with a technical minimum is paid for work that reaches it and refused, with the reason, for work that does not."""

from typing import Any, Dict

import pytest

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.subsidies import (
    ApplicantProfile,
    DwellingType,
    MeasureForSubsidy,
    SubsidyBuildingContext,
    SubsidyCatalog,
    SubsidyContext,
    SubsidyDecision,
    SubsidyPackageContext,
    solve_cumulation,
)
from hisim.economics.timeline import CostCategory
from hisim.contracts.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units

pytestmark = pytest.mark.base


class GrantCase:
    """One insulated element of a detached house of 1975 whose owner lives in it."""

    #: The attribute with the element's U-value after the work.
    U_VALUE = "achieved_u_value_in_watt_per_m2_per_kelvin"

    #: The attribute with the thermal resistance of the new layer.
    RESISTANCE = "layer_resistance_in_m2_kelvin_per_watt"

    @classmethod
    def decision(cls, country: str, asset_class: ComponentType, attributes: Dict[str, Any], *installed: ComponentType) -> SubsidyDecision:
        """Return what the shipped catalogue decides for 60 m2 of the measure, bought beside `installed`."""
        measure = MeasureForSubsidy(
            subject=asset_class.value,
            facts=ComponentCostFacts(asset_class=asset_class, size=60.0, size_unit=Units.SQUARE_METER, technical_attributes=attributes),
            measure_kind="INSTALL",
            cost_by_category={CostCategory.INVESTMENT: UncertainValue.exact(20000.0)},
            vat_rate=0.0,
        )
        context = SubsidyContext(
            applicant=ApplicantProfile(managed_full_retrofit=True, receives_means_tested_benefit=False, first_time_buyer=False),
            building=SubsidyBuildingContext(construction_year=1975, dwelling_type=DwellingType.DETACHED),
            package=SubsidyPackageContext(installed_asset_classes=tuple(sorted(item.value for item in (asset_class, *installed)))),
        )
        return solve_cumulation(SubsidyCatalog.load(country), measure, context, 2026, lambda year: 1.0)

    @classmethod
    def status(cls, decision: SubsidyDecision, scheme_id: str) -> str:
        """Return "awarded", "ineligible" or "undetermined" for one scheme."""
        found = [
            *("awarded" for award in decision.applied if award.scheme_id == scheme_id),
            *("ineligible" for row in decision.rejected if row["scheme_id"] == scheme_id),
            *("undetermined" for row in decision.undetermined if row["scheme_id"] == scheme_id),
        ]
        assert len(found) == 1, (scheme_id, found)
        return found[0]


class TestIreland:
    """SEAI's highest U-values, from its Domestic Technical Standards and Specifications."""

    @pytest.mark.parametrize(
        "scheme_id, asset_class, placement, highest_u_value",
        [
            ("IE_SEAI_EXTERNAL_WALL_DETACHED", ComponentType.WALL_EXTERNAL_INSULATION, "external_wall_external", 0.27),
            ("IE_SEAI_INTERNAL_WALL_DETACHED", ComponentType.WALL_INTERNAL_INSULATION, "external_wall_internal", 0.27),
            ("IE_SEAI_CAVITY_WALL_DETACHED", ComponentType.WALL_INTERNAL_INSULATION, "external_wall_cavity", 0.35),
            ("IE_SEAI_ATTIC_DETACHED", ComponentType.TOP_CEILING_UPPER_INSULATION, "top_floor_ceiling", 0.16),
            ("IE_SEAI_OSS_RAFTER_HOUSE", ComponentType.ROOF_INSULATION_BETWEEN_JOISTS, "roof_between_rafter", 0.20),
            ("IE_SEAI_OSS_FLOOR", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, "basement_ceiling", 0.36),
            ("IE_SEAI_EXTERNAL_DOORS", ComponentType.EXTERIOR_DOOR, None, 1.4),
        ],
    )
    def test_the_element_has_to_reach_the_u_value(self, scheme_id: str, asset_class: ComponentType, placement: Any, highest_u_value: float) -> None:
        """At the limit the grant is paid, a hundredth above it is refused with the reason, and without a U-value it stays open."""
        where = {} if placement is None else {"placement": placement}
        reached = GrantCase.decision("IE", asset_class, {**where, GrantCase.U_VALUE: highest_u_value})
        missed = GrantCase.decision("IE", asset_class, {**where, GrantCase.U_VALUE: highest_u_value + 0.01})
        unknown = GrantCase.decision("IE", asset_class, where)

        assert GrantCase.status(reached, scheme_id) == "awarded"
        assert GrantCase.status(missed, scheme_id) == "ineligible"
        assert GrantCase.status(unknown, scheme_id) == "undetermined"
        (reason,) = [str(row["reason"]) for row in missed.rejected if row["scheme_id"] == scheme_id]
        assert GrantCase.U_VALUE in reason

    @pytest.mark.parametrize("u_value, status", [(0.15, "awarded"), (0.16, "ineligible")])
    def test_a_floor_with_new_floor_heating_has_the_stricter_limit(self, u_value: float, status: str) -> None:
        """0.15 instead of 0.36 where the same package installs underfloor heating."""
        decision = GrantCase.decision(
            "IE", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, {"placement": "basement_ceiling", GrantCase.U_VALUE: u_value},
            ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING,
        )
        assert GrantCase.status(decision, "IE_SEAI_OSS_FLOOR") == status


class TestTheNetherlands:
    """The ISDE's lowest R-values of the new layer, from article 4.5.2 of the regulation."""

    @pytest.mark.parametrize(
        "scheme_id, asset_class, placement, lowest_resistance",
        [
            ("NL_ISDE_FACADE_2027", ComponentType.WALL_EXTERNAL_INSULATION, "external_wall_external", 3.5),
            ("NL_ISDE_FACADE_2027", ComponentType.WALL_INTERNAL_INSULATION, "external_wall_internal", 3.5),
            ("NL_ISDE_CAVITY_WALL_2027", ComponentType.WALL_INTERNAL_INSULATION, "external_wall_cavity", 1.1),
            ("NL_ISDE_ROOF_2027", ComponentType.ROOF_INSULATION_BETWEEN_JOISTS, "roof_between_rafter", 3.5),
            ("NL_ISDE_ATTIC_FLOOR_2027", ComponentType.TOP_CEILING_UPPER_INSULATION, "top_floor_ceiling", 3.5),
            ("NL_ISDE_FLOOR_2027", ComponentType.BASEMENT_CEILING_BOTTOM_INSULATION, "basement_ceiling", 3.5),
        ],
    )
    def test_the_new_layer_has_to_reach_the_r_value(self, scheme_id: str, asset_class: ComponentType, placement: str, lowest_resistance: float) -> None:
        """At the limit the grant is paid; a hundredth below it is refused, however good the element's U-value is."""
        reached = GrantCase.decision("NL", asset_class, {"placement": placement, GrantCase.RESISTANCE: lowest_resistance, GrantCase.U_VALUE: 0.5})
        missed = GrantCase.decision("NL", asset_class, {"placement": placement, GrantCase.RESISTANCE: lowest_resistance - 0.01, GrantCase.U_VALUE: 0.1})

        assert GrantCase.status(reached, scheme_id) == "awarded"
        assert GrantCase.status(missed, scheme_id) == "ineligible"
        (reason,) = [str(row["reason"]) for row in missed.rejected if row["scheme_id"] == scheme_id]
        assert GrantCase.RESISTANCE in reason

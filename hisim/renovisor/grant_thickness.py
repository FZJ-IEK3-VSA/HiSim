"""How thick an insulation layer is when the request states no thickness: as thick as the country's grant needs. A door likewise.

An installer working under a grant builds what the grant asks for, so a plan that leaves the thickness open is simulated
and priced that way. A stated thickness never reaches this module.

Ireland and the Netherlands ask for different things. SEAI wants the element to reach a U-value, so the layer depends on
the wall it goes onto; the ISDE wants the new layer itself to have an R-value. Example: dry lining with PIR boards at
0.022 W/(m K) on a wall of 1.78 W/(m2K) needs 70 mm in Ireland and 80 mm in the Netherlands, not the usual 60 mm.

The element's U-value is the house's own, without the package's other layers. So a layer keeps its thickness when a later
stage of the plan adds another one to the same element.
"""

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import ClassVar, FrozenSet, Mapping, Optional, Sequence, Tuple

from hisim.renovisor.constants import LayerDefaults, OpeningUValues
from hisim.renovisor.envelope import UValueComposer
from hisim.renovisor.request import Material, MaterialTable, Measure, emitter_type_written_by_plan
from hisim.renovisor.request_bounds import BoundsTable
from hisim.renovisor.vocabulary import Country, HeatDistributionType


class GrantMinimums:
    """What the two countries' grants ask of each insulation measure, as `hisim/subsidy_catalog/` checks it.

    A measure without an entry keeps its usual thickness. The cavity fill has none although both countries ask something
    of it, because it is as thick as the cavity. The tests hold the numbers against the conditions of the shipped catalogues.
    """

    #: Who pays, as the mapping report names it.
    GRANT_NAMES: ClassVar[Mapping[Country, str]] = MappingProxyType({Country.IE: "SEAI's grant", Country.NL: "the ISDE"})

    #: The highest U-value in W/(m2K) the element may have after the work, in Ireland. SEAI, Domestic Technical Standards
    #: and Specifications, version 4.0 (July 2026), clauses 6.2 to 6.6.
    HIGHEST_U_VALUE_IRELAND: ClassVar[Mapping[str, float]] = MappingProxyType({
        "external_insulation": 0.27,
        "internal_dry_lining_insulation": 0.27,
        "internal_thermal_plaster_insulation": 0.27,
        "warm_roof_insulation": 0.20,
        "rafter_insulation": 0.20,
        "room_in_roof_insulation": 0.20,
        "rolled_out_attic_insulation": 0.16,
        "top_floor_ceiling_insulation": 0.16,
        "basement_ceiling_insulation": 0.36,
        "basement_internal_insulation": 0.36,
        "basement_external_insulation": 0.36,
        "solid_ground_floor_insulation": 0.36,
        "suspended_ground_floor_insulation": 0.36,
    })

    #: The U-value a floor has to reach in Ireland when the same package installs underfloor heating.
    HIGHEST_FLOOR_U_VALUE_BESIDE_FLOOR_HEATING: ClassVar[float] = 0.15

    #: The entries of the table above that are floors.
    FLOOR_MEASURES: ClassVar[FrozenSet[str]] = frozenset({
        "basement_ceiling_insulation", "basement_internal_insulation", "basement_external_insulation",
        "solid_ground_floor_insulation", "suspended_ground_floor_insulation",
    })

    #: The lowest R-value in m2K/W of the new layer, in the Netherlands. Article 4.5.2 of the regulation. The catalogue
    #: pays nothing for the two basement wall measures.
    LOWEST_RESISTANCE_NETHERLANDS: ClassVar[Mapping[str, float]] = MappingProxyType({
        "external_insulation": 3.5,
        "internal_dry_lining_insulation": 3.5,
        "internal_thermal_plaster_insulation": 3.5,
        "warm_roof_insulation": 3.5,
        "rafter_insulation": 3.5,
        "room_in_roof_insulation": 3.5,
        "rolled_out_attic_insulation": 3.5,
        "top_floor_ceiling_insulation": 3.5,
        "basement_ceiling_insulation": 3.5,
        "solid_ground_floor_insulation": 3.5,
        "suspended_ground_floor_insulation": 3.5,
    })


class GrantDoor:
    """The U-value of a new door whose request states none: no worse than the country's grant needs.

    Ireland asks 1.4 W/(m2K) of a door, and nobody who claims the grant buys a worse one. The Dutch grants start at 1.5
    and are left as they are.
    """

    #: The highest U-value in W/(m2K) of a new door, in Ireland, from the same document as the insulation's.
    HIGHEST_U_VALUE_IRELAND: ClassVar[float] = 1.4

    @classmethod
    def u_value_of(cls, country: Country, glazing_panes: int) -> Tuple[float, str]:
        """Return the whole-door U-value in W/(m2K) and where it comes from, for the mapping report.

        Example: a door with two panes has 1.4 instead of 1.8 W/(m2K) in Ireland; with three it keeps its 1.2. A
        single-glazed door reaches no such value, so it keeps its 4.8 and earns no grant.
        """
        usual = OpeningUValues.door(glazing_panes)
        table = f"the whole-door U-value of a {glazing_panes}-pane door, {usual:g} W/(m2K), comes from the translator's table"
        if country is not Country.IE or glazing_panes == 1 or usual <= cls.HIGHEST_U_VALUE_IRELAND:
            return usual, table
        grant = GrantMinimums.GRANT_NAMES[country]
        return cls.HIGHEST_U_VALUE_IRELAND, f"{table}, but {grant} asks for {cls.HIGHEST_U_VALUE_IRELAND:g} W/(m2K), which is assumed"


class LayerLimits:
    """How thick a layer of a material can be, where that is known."""

    #: Layers come in steps; a needed thickness is rounded up to the next one, in mm.
    STEP_IN_MM: ClassVar[int] = 10

    #: The decimals a needed thickness keeps, counted in steps, before it is rounded up.
    DECIMALS_OF_A_STEP: ClassVar[int] = 6

    #: Materials spread by hand in coats of a few centimetres. What a grant needs of them, often 200 mm and more, is no such layer.
    SPREAD_IN_COATS: ClassVar[FrozenSet[str]] = frozenset({
        "lime_cork_clay_based_insulating_plaster",
        "cement_based_insulating_screed_perlite",
        "cement_based_insulating_screed_eps",
        "cement_based_insulating_screed_vermiculite",
    })

    #: The roofs and ceilings: they take several layers of a material, so its largest thickness is no limit. A wall and a
    #: floor take one.
    TAKE_SEVERAL_LAYERS: ClassVar[FrozenSet[str]] = frozenset({
        "warm_roof_insulation", "rafter_insulation", "room_in_roof_insulation", "rolled_out_attic_insulation", "top_floor_ceiling_insulation",
        "basement_ceiling_insulation",
    })

    @classmethod
    def largest_in_mm(cls, measure_id: str, asp_id: str) -> Optional[float]:
        """Return the thickest layer of the material the measure can build, or ``None`` when nothing limits it.

        It is the upper end of the material row's ``max_thickness_mm``; a row that names none sets no limit. Example: cork
        boards end at 100 mm outside a wall, and on an attic floor two layers of them cross.
        """
        if measure_id in cls.TAKE_SEVERAL_LAYERS:
            return None
        largest: Optional[float] = ((MaterialTable.row(asp_id) or {}).get("max_thickness_mm") or {}).get("max")
        return largest

    @classmethod
    def refusal(cls, measure_id: str, asp_id: str, thickness_in_mm: int) -> Optional[str]:
        """Return why the material cannot be built that thick, or ``None`` when it can.

        Example: cork boards end at 100 mm, so 180 mm outside a wall is refused, and on an attic floor it is not. A
        layer thicker than a request may state is refused for every material.
        """
        if asp_id in cls.SPREAD_IN_COATS:
            return f"{asp_id} is spread in coats of a few centimetres"
        largest = cls.largest_in_mm(measure_id, asp_id)
        if largest is not None and thickness_in_mm > largest:
            return f"{asp_id} is made up to {largest:g} mm thick"
        most = BoundsTable.BY_ITEM[f"{measure_id}.thickness_in_mm"].high
        if most is not None and thickness_in_mm > most:
            return f"no layer may be thicker than {most:g} mm"
        return None


@dataclass(frozen=True)
class GrantThickness:
    """The thickness of the layers one package leaves open.

    Args:
        country: The country the house stands in.
        installs_floor_heating: Whether the package installs underfloor heating, for which SEAI asks more of a floor.
    """

    country: Country
    installs_floor_heating: bool = False

    @classmethod
    def of(cls, country: Country, measures: Sequence[Measure], house_emitter: Optional[str]) -> "GrantThickness":
        """Return the rule for one package on a house with the emitters *house_emitter*.

        Example: warm-air heating, which HiSim does not model, renews the emitters the house has. Where that is
        underfloor heating the package installs it, and the grant's stricter U-value holds.
        """
        return cls(country, any(
            measure.id == "heat_distribution_system"
            and emitter_type_written_by_plan(measure.options.get("type_of_system"), house_emitter) == HeatDistributionType.SURFACE_HEATING.value
            for measure in measures
        ))

    def _requirement(self, measure_id: str, u_value_before: float) -> Optional[Tuple[float, str]]:
        """Return the thermal resistance the layer needs in m2K/W and what the grant asks for in words, or ``None`` without a rule."""
        if self.country is Country.NL and measure_id in GrantMinimums.LOWEST_RESISTANCE_NETHERLANDS:
            lowest = GrantMinimums.LOWEST_RESISTANCE_NETHERLANDS[measure_id]
            return lowest, f"an R-value of {lowest:g} m2K/W for the layer"
        if self.country is Country.IE and measure_id in GrantMinimums.HIGHEST_U_VALUE_IRELAND:
            highest = GrantMinimums.HIGHEST_U_VALUE_IRELAND[measure_id]
            if self.installs_floor_heating and measure_id in GrantMinimums.FLOOR_MEASURES:
                highest = GrantMinimums.HIGHEST_FLOOR_U_VALUE_BESIDE_FLOOR_HEATING
            return 1.0 / highest - 1.0 / u_value_before, f"a U-value of {highest:g} W/(m2K), from {u_value_before:.4g} W/(m2K) before"
        return None

    def default_for(self, measure_id: str, material: Material, u_value_before: float) -> Tuple[int, str]:
        """Return the thickness of a layer the request leaves open, in mm, and the report's sentence about it.

        It is the usual thickness of :class:`LayerDefaults` or, where that is thinner, the one the grant needs, rounded up
        to the next step or to the material's largest thickness, whichever comes first.
        A material that cannot be built so thick keeps the usual thickness, and the sentence says that the grant's demand is
        missed. Where the material ends below the usual thickness, that end takes its place: 75 mm of wood-wool boards
        outside a wall instead of 100 mm.

        Args:
            measure_id: The insulation measure.
            material: The layer's material with the conductivity in use, the declared one where the request states it.
            u_value_before: The element's U-value in the house as it is, in W/(m2K), without any layer of the package.
        """
        usual = LayerDefaults.thickness_of(measure_id)
        note = f"absent from the request; the translator's default for {measure_id} is {usual} mm"
        largest = LayerLimits.largest_in_mm(measure_id, material.asp_id)
        if largest is not None and largest < usual:
            note = f"{note}, but {material.asp_id} is made up to {largest:g} mm thick"
            usual = int(largest)
        if measure_id in LayerDefaults.PROPOSED_FOR_REVIEW:
            note = f"{note} ({LayerDefaults.PROPOSED_FOR_REVIEW[measure_id]})"
        requirement = self._requirement(measure_id, u_value_before)
        if requirement is None:
            return usual, note
        resistance, asked = requirement
        needed = resistance * material.thermal_conductivity_w_mk * UValueComposer.MM_PER_M
        if needed <= usual:
            return usual, note
        layer = f"{material.asp_id} at {material.thermal_conductivity_w_mk:g} W/(m K)"
        grant = GrantMinimums.GRANT_NAMES[self.country]
        # Rounded first, since 3.5 m2K/W at 0.04 W/(m K) is a hair above 140 mm in floating point.
        thickness = math.ceil(round(needed / LayerLimits.STEP_IN_MM, LayerLimits.DECIMALS_OF_A_STEP)) * LayerLimits.STEP_IN_MM
        if largest is not None and needed <= largest:
            thickness = min(thickness, int(largest))
        refusal = LayerLimits.refusal(measure_id, material.asp_id, thickness)
        if refusal is not None:
            return usual, f"{note}; {grant} asks for {asked}, which would take {thickness} mm of {layer}, but {refusal}, so this layer alone does not reach it"
        return thickness, f"{note}, but {grant} asks for {asked}, which takes {needed:.0f} mm of {layer}; {thickness} mm assumed"

"""How old the unit of an old part is when a later stage of a plan replaces it, and over which service life it is written down.

The plan renews an old part until a stage replaces it. The unit that leaves the house is then the last one the plan paid
for, so its age is read from the renewals the earlier stages booked and is not computed a second time. Example: a gas
boiler of 2010 that lives 18 years is renewed in year 2 of a plan that starts in 2026. A heat pump of year 5 replaces a
boiler that is 3 years old. A part that is not renewed before it leaves, or never is (`ComponentCostFacts.one_off`), has
been growing older since its installation year.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Mapping, Optional, Sequence

from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ExistingAsset, InstallationYearOrigin
from hisim.economics.results import LifecycleCostResult
from hisim.economics.service_life import SubjectLife
from hisim.economics.staged_side_figures import PlanSideFigures


@dataclass(frozen=True)
class StandingUnits:
    """The units in the house just before a stage of a plan starts: when each was last renewed, and which the house had.

    The empty record is the house before the plan. Each evaluated stage gives the record for the next one (`after_stage`).

    Attributes:
        renewed_in_year: Subject -> the plan year of its last renewal; absent for a part that was not renewed since the
            house had it or the plan bought it.
        house_years: Subject -> the calendar year the house's inventory dates it to; absent for a part the plan bought.
    """

    renewed_in_year: Mapping[str, int] = field(default_factory=dict)
    house_years: Mapping[str, int] = field(default_factory=dict)

    def after_stage(
        self, result: LifecycleCostResult, index: int, from_year: int, charged: Mapping[str, float], lives: Mapping[str, SubjectLife], installed: Sequence[int]
    ) -> "StandingUnits":
        """Return the units in the house at the end of one stage.

        Example: stage 0 renews the boiler in year 2 and stage 1 of year 3 buys it anew: the boiler counts as not renewed.

        Args:
            result: The stage's evaluation.
            index: The stage's index.
            from_year: The year it starts in.
            charged: The subjects it pays for.
            lives: The service life and installation year of each of its parts.
            installed: The last stage installed in each horizon year (`StageYears.installed`).
        """
        renewed = {subject: year for subject, year in self.renewed_in_year.items() if subject not in charged}
        renewed.update((subject, year) for subject, year, _amount in PlanSideFigures.surviving_replacements(result, index, from_year, charged, installed))
        house_years = {subject: year for subject, year in self.house_years.items() if subject not in lives}
        house_years.update(
            (subject, life.installation_year) for subject, life in lives.items() if life.installation_year_origin is not InstallationYearOrigin.STAGE
        )
        return StandingUnits(renewed, house_years)

    def part_of(self, asset: ExistingAsset, parts: Sequence[SubjectCostFacts]) -> Optional[SubjectCostFacts]:
        """Return which of the parts that leave the house an entry of its inventory is, or None if none of them is.

        It is the part of the entry's asset class and installation year; of several, one of the entry's size, and of several
        alike the first. Example: two boilers of 2010 leave, of 10 and of 20 kW: the entry of 20 kW is the second. None means
        that the house has no cost subject for the asset, so the plan never renewed it.
        """
        alike = [part for part in parts if part.facts.asset_class is asset.asset_class and self.house_years.get(part.subject) == asset.installation_year]
        return min(alike, key=lambda part: part.facts.size != asset.size, default=None)

    def leaving(self, asset: ExistingAsset, part: Optional[SubjectCostFacts], year: int, plan_year_zero: int) -> ExistingAsset:
        """Return the register entry of a part that is replaced, with the age and the service life of the unit that leaves.

        Replaced in year 0, an entry of the house gets no stated age: its installation year says it already. A life of its
        own that the part's cost facts name is passed on in every year, and wins over one the entry states; the engine's
        fallback for a class without a row is not one.

        Args:
            asset: The entry: of the house's inventory, or of a part the plan bought (`PlannedPart.entry`).
            part: The part as the last stage that has it states it, or None for an entry no cost subject stood for, which
                the plan never renewed.
            year: The plan year the part is replaced in.
            plan_year_zero: The calendar year of plan year 0.
        """
        if part is not None and part.subject in self.renewed_in_year:
            asset = replace(asset, stated_age_in_years=year - self.renewed_in_year[part.subject])
        elif asset.stated_age_in_years is None and year > 0:
            asset = replace(asset, stated_age_in_years=asset.age_in_years(plan_year_zero + year))
        if part is None:
            return asset
        stated = None if part.facts.lifetime_is_engine_fallback else part.facts.lifetime_override_in_years
        if stated is None and part.facts.lifetime_of_asset_class is None:
            return asset
        return replace(asset, stated_service_life_in_years=stated, lifetime_of_asset_class=part.facts.lifetime_of_asset_class)

"""How old the unit of an old part is when a later stage of a plan replaces it, and on which service life it is renewed.

The plan renews an old part until a stage replaces it. The unit that leaves the house is then the last one the plan paid
for, so its age is read from the renewals the earlier stages booked and is not computed a second time. Example: a gas
boiler of 2010 that lives 18 years is renewed in year 2 of a plan that starts in 2026. A heat pump of year 5 replaces a
boiler that is 3 years old. A part that is never renewed (`ComponentCostFacts.one_off`) just grows older.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, Mapping, Optional, Sequence

from hisim.economics.evaluator import SubjectCostFacts
from hisim.economics.facts import ExistingAsset, InstallationYearOrigin
from hisim.economics.results import LifecycleCostResult
from hisim.economics.service_life import LifeOrigin, SubjectLife
from hisim.economics.staged_side_figures import PlanSideFigures


@dataclass(frozen=True)
class StandingUnits:
    """The renewals and service lives of the parts in the house just before one stage of a plan starts.

    Attributes:
        renewed_in_year: Subject -> the plan year of its last renewal; absent for a part that was not renewed since the
            house had it or the plan bought it.
        lives: Subject -> the service life and installation year the last stage that had the part was priced with.
    """

    renewed_in_year: Mapping[str, int] = field(default_factory=dict)
    lives: Mapping[str, SubjectLife] = field(default_factory=dict)

    @classmethod
    def before_stage(
        cls, per_stage: Sequence[LifecycleCostResult], from_years: Sequence[int], charged_by_stage: Sequence[Mapping[str, float]],
        lives_by_stage: Sequence[Mapping[str, SubjectLife]], installed: Sequence[int],
    ) -> "StandingUnits":
        """Return the units standing in the house after the stages evaluated so far.

        Example: stage 0 renews the boiler in year 2 and stage 1 of year 3 buys it anew: the boiler counts as not renewed.

        Args:
            per_stage: The evaluations of the stages before the one asked about, in stage order.
            from_years: The start year of each stage of the plan.
            charged_by_stage: The subjects each of the evaluated stages pays for.
            lives_by_stage: The service lives each of them was priced with.
            installed: The last stage installed in each horizon year (`StageYears.installed`).
        """
        renewed: Dict[str, int] = {}
        lives: Dict[str, SubjectLife] = {}
        for index, result in enumerate(per_stage):
            lives.update(lives_by_stage[index])
            for subject in charged_by_stage[index]:
                renewed.pop(subject, None)
            for subject, year, _amount in PlanSideFigures.surviving_replacements(result, index, from_years[index], charged_by_stage[index], installed):
                renewed[subject] = year
        return cls(renewed_in_year=renewed, lives=lives)

    def is_house_part(self, subject: str, asset: ExistingAsset) -> bool:
        """Return whether a part of the house was priced as this inventory entry, given that both are of one asset class.

        Two old parts of one class are told apart by their installation year. A part the plan bought is none of the
        house's, whatever its year.
        """
        life = self.lives.get(subject)
        return life is not None and life.installation_year_origin is not InstallationYearOrigin.STAGE and life.installation_year == asset.installation_year

    def leaving(self, asset: ExistingAsset, part: Optional[SubjectCostFacts], year: int, plan_year_zero: int) -> ExistingAsset:
        """Return the register entry of a part that is replaced, with the age and the service life of the unit that leaves.

        In year 0 an entry of the house keeps its installation year alone, which says its age already.

        Args:
            asset: The entry: of the house's inventory, or of a part the plan bought (`PlannedPart.entry`).
            part: The part as an earlier stage had it, or None for an entry no cost subject stood for, which the plan
                never renewed.
            year: The plan year the part is replaced in.
            plan_year_zero: The calendar year of plan year 0.
        """
        age = asset.stated_age_in_years
        if part is not None and part.subject in self.renewed_in_year:
            age = year - self.renewed_in_year[part.subject]
        elif age is None and year > 0:
            age = asset.age_in_years(plan_year_zero + year)
        life = self.lives.get(part.subject) if part is not None else None
        own_life: Optional[float] = None
        # The class's life, or the engine's fallback for it, is what a replaced asset is written down over anyway.
        if part is not None and life is not None and (life.service_life_origin is LifeOrigin.REQUEST or part.facts.lifetime_of_asset_class is not None):
            own_life = life.service_life_years
        return replace(asset, stated_age_in_years=age, stated_service_life_in_years=own_life)

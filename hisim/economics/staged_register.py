"""Which installed asset each part of a staged plan is, when one stage of the plan is evaluated.

A part is one cost subject, e.g. "facade_north" or "HeatPump". The engine decides from the register of existing assets
whether a part is kept, replaces something or is bought. The house's inventory names its assets by asset class only,
which is enough for the house before the plan. A plan can hold several parts of one class, bought in different years, so
the register of a later stage names for every entry the one part it belongs to (`ExistingAsset.subject`); a part without
an entry is bought.

Example: facade_north is insulated in year 1 and facade_south in year 4, both of the class WALL_EXTERNAL_INSULATION. The
register of year 4 holds one entry, bound to facade_north, so facade_south is bought.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Collection, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.evaluator import EvaluationInputs
from hisim.economics.facts import ExistingAsset, ExistingAssetRegister, InstallationYearOrigin, SubjectCostFacts
from hisim.economics.staged_standing_units import StandingUnits
from hisim.loadtypes import ComponentType


@dataclass(frozen=True)
class PlannedPart:
    """A part an earlier stage of the plan bought: its facts and the plan year it was bought in."""

    facts: ComponentCostFacts
    from_year: int

    def entry(self, subject: str, plan_year_zero: int, replaced_in_year: Optional[int] = None) -> ExistingAsset:
        """Return the register entry of this part, bound to the subject that keeps or replaces it.

        A kept part is aged at plan year 0, so its age is negative: bought in year 3 it is -3 years old and its first
        replacement falls one service life after year 3. A replaced part has the age it has reached in the year it is
        replaced if it was never renewed (`StandingUnits.leaving` counts from its last renewal), and all its units are
        written off.

        Args:
            subject: The part itself when it is kept, or the part that takes its place.
            plan_year_zero: The calendar year of plan year 0.
            replaced_in_year: The plan year it is replaced in, or None for a kept part.

        Returns:
            The entry, with the origin `InstallationYearOrigin.STAGE`.
        """
        replaced = replaced_in_year is not None
        return ExistingAsset(
            asset_class=self.facts.asset_class,
            size=self.facts.size,
            size_unit=self.facts.size_unit,
            installation_year=plan_year_zero + self.from_year,
            is_functional=True,
            replaced_by_asset_classes=[self.facts.asset_class] if replaced else [],
            installation_year_origin=InstallationYearOrigin.STAGE,
            stated_age_in_years=(replaced_in_year if replaced_in_year is not None else 0) - self.from_year,
            subject=subject,
            count=self.facts.count,
        )


class StagedRegister:
    """Builds the register of existing assets a later stage of a plan is evaluated with.

    The parts are matched by name, in this order:

    - A part the plan bought earlier and the stage still has is kept and ages from its own purchase.
    - A part the plan bought earlier and the stage no longer has is replaced by a new part of its class, if there is
      one: the new part is bought and the old one written off. One old part is replaced by one new part, in the order of
      the cost facts. Without a new part of the class it is removed.
    - A part the house had before the plan is answered by the inventory by asset class, as on the reference.
    - An inventory entry bound to a part by name answers that part and no other, until an earlier stage bought the part.
      Example: the house's old roof covering is bound to "roof_covering", the measure that replaces it.
    - A new part replaces the inventory entries that declare its class as their replacement. A kept inventory entry of
      its class answers it only if no other part has a claim to it (`unclaimed`); otherwise the new part is bought.
    """

    @classmethod
    def of_stage(
        cls,
        inputs: Sequence[EvaluationInputs],
        from_years: Sequence[int],
        charged_by_stage: Sequence[Mapping[str, float]],
        newly_replaced: FrozenSet[ComponentType],
        plan_year_zero: int,
        units: StandingUnits,
    ) -> ExistingAssetRegister:
        """Return the register the last of the given stages is evaluated with; every entry is bound to one part.

        Example: a controller bought in year 2 and kept, beside a house controller of 2018 and a new one, gives two
        entries: the planned one with the stated age -2 and the inventory's of 2018, each bound to its part.

        Args:
            inputs: The inputs of every stage up to and including the one asked about, at least two.
            from_years: The plan year each of them starts in.
            charged_by_stage: The subjects each of them pays for.
            newly_replaced: The asset classes the last stage's inventory declares as a replacement for the first time;
                an entry only these replace is still in the house.
            plan_year_zero: The calendar year of plan year 0, at which the engine ages the register.
            units: The renewals and service lives of the parts in the house just before the last stage. An entry that is
                replaced gets the age and the life of the unit that leaves.

        Returns:
            The register. An inventory entry that answers no part of the stage is not in it.
        """
        current = {part.subject: part.facts for part in inputs[-1].cost_facts}
        bought, installed_classes = cls._bought_earlier(inputs[:-1], from_years, charged_by_stage)
        kept = {subject for subject, part in bought.items() if subject in current and current[subject].asset_class is part.facts.asset_class}
        new_parts: Dict[ComponentType, List[str]] = defaultdict(list)
        for subject, facts in current.items():
            if subject in charged_by_stage[-1] and subject not in kept and not facts.own_register_entry:
                new_parts[facts.asset_class].append(subject)
        entries = [bought[subject].entry(subject, plan_year_zero) for subject in sorted(kept)]

        replacing: Dict[ComponentType, int] = defaultdict(int)
        for subject, part in bought.items():
            candidates = new_parts[part.facts.asset_class]
            # An increment leaves with the unit it enlarged and is not written off on its own.
            if subject in kept or part.facts.own_register_entry or not candidates:
                continue
            # More old parts than new ones: the last new one gets the rest, which `installation_verdict` refuses by name.
            successor = candidates[min(replacing[part.facts.asset_class], len(candidates) - 1)]
            replacing[part.facts.asset_class] += 1
            entry = part.entry(successor, plan_year_zero, replaced_in_year=from_years[-1])
            entries.append(units.leaving(entry, SubjectCostFacts(subject, part.facts), from_years[-1], plan_year_zero))

        register = inputs[-1].existing_assets
        inventory = register.assets if register is not None else []
        bound_by_house = {asset.subject for asset in inventory if asset.subject is not None}
        bought_before: Set[str] = set().union(*charged_by_stage[1:-1])
        answered_by_plan = {entry.subject for entry in entries}
        entries.extend(
            asset for asset in inventory
            if asset.subject in current and asset.subject not in bought_before and asset.subject not in answered_by_plan
        )
        answered = kept | {entry.subject for entry in entries}
        # What an earlier purchase replaced has left the house; a class declared only now has replaced nothing yet.
        unbound = [asset for asset in inventory if asset.subject is None]
        standing = [asset for asset in unbound if not installed_classes.intersection(asset.replaced_by_asset_classes) - newly_replaced]
        for asset_class in dict.fromkeys(facts.asset_class for facts in current.values()):
            declared = [asset for asset in standing if asset_class in asset.replaced_by_asset_classes]
            same_class = [asset for asset in standing if asset.asset_class is asset_class]
            free = cls.unclaimed(same_class, asset_class, inputs, bought)
            for subject, facts in current.items():
                if facts.asset_class is not asset_class or facts.own_register_entry or subject in answered:
                    continue
                if declared:
                    matches = declared
                elif subject not in new_parts[asset_class]:
                    # The house's own part: the first entry of its class, which is what the reference finds for it.
                    matches = same_class[:1]
                else:
                    matches, free = free[:1], free[1:]
                entries.extend(replace(asset, subject=subject) for asset in matches)
        # The parts that do not stay, each first as the last stage that had it states it; those of the stage before come first.
        leaving = [part for stage in reversed(inputs[:-1]) for part in stage.cost_facts if part.subject not in current or part.subject in charged_by_stage[-1]]
        for position, entry in enumerate(entries):
            # An entry that states its age is a part the plan bought; the house's own is replaced if it says so.
            if entry.stated_age_in_years is None and entry.subject in current and current[entry.subject].asset_class in entry.replaced_by_asset_classes:
                old = units.part_of(entry, leaving)
                entries[position] = units.leaving(entry, old, from_years[-1], plan_year_zero)
                if old is not None and entry.subject in bound_by_house:
                    # Every bound entry is another asset. An unbound one stands here once for each part it answers.
                    leaving = [part for part in leaving if part.subject != old.subject]
        return ExistingAssetRegister(assets=entries)

    @staticmethod
    def _bought_earlier(
        inputs: Sequence[EvaluationInputs], from_years: Sequence[int], charged_by_stage: Sequence[Mapping[str, float]]
    ) -> Tuple[Dict[str, PlannedPart], FrozenSet[ComponentType]]:
        """Return the parts the plan bought that are in the house in the last given stage, and every class it bought.

        Stage 0 is the house before the plan: what it charges is the reference's own year-0 booking, and its equipment is
        in the inventory with its real age, so it buys nothing here. A charged part of size 0 is declared but not
        installed, so it is not in the house either.
        """
        bought: Dict[str, PlannedPart] = {}
        classes: Set[ComponentType] = set()
        for stage in range(1, len(inputs)):
            present = {part.subject: part.facts for part in inputs[stage].cost_facts}
            bought = {subject: part for subject, part in bought.items() if subject in present and present[subject].asset_class is part.facts.asset_class}
            for subject in charged_by_stage[stage]:
                # A quoted measure without cost facts is charged and installs nothing the register knows.
                if subject in present and present[subject].size > 0.0:
                    bought[subject] = PlannedPart(present[subject], from_years[stage])
                    if not present[subject].own_register_entry:
                        classes.add(present[subject].asset_class)
        return bought, frozenset(classes)

    @staticmethod
    def unclaimed(kept_entries: Sequence[ExistingAsset], asset_class: ComponentType, inputs: Sequence[EvaluationInputs], bought: Collection[str]) -> List[ExistingAsset]:
        """Return the inventory entries of one class that a new part of the last stage may be, in register order.

        Every part of the class an earlier stage had claims one entry, also after it has left the house. An entry is free
        again only for a new part arriving in the very stage a house part leaves: nothing declares a replacement, so the
        house's part is kept under another name. Example: one controller entry and the house's controller in every stage
        leave nothing for a second controller, which is bought; two entries and one house controller leave one.

        Args:
            kept_entries: The inventory entries of the class that no measure replaced.
            asset_class: The class.
            inputs: The inputs of every stage up to and including the one asked about.
            bought: The subjects in the house just before the last stage that the plan bought.

        Returns:
            The free entries; empty when every entry has a part.
        """
        by_stage = [
            {part.subject for part in stage.cost_facts if part.facts.asset_class is asset_class and part.facts.size > 0.0 and not part.facts.own_register_entry}
            for stage in inputs
        ]
        claims: Set[str] = set().union(*by_stage[:-1])
        leaving = by_stage[-2] - by_stage[-1] - set(bought)
        taken = max(0, len(claims) - len(leaving))
        return list(kept_entries[taken:])

"""Which parts of the house without a plan the parts of a plan take the place of."""

from __future__ import annotations

from typing import Dict, List, Mapping, Optional

from hisim.economics.facts import ExistingAssetRegister
from hisim.loadtypes import ComponentType


class ReplacedSubjects:
    """Which subjects of the do-nothing reference a measure's subject replaces (hisim-ryw1).

    A plan row names the reference rows its subject takes over, so a reader sees that the external
    insulation replaces the facade's like-for-like renewal rather than coming on top of it. The
    answer is the translator's own ``replaced_by_asset_classes``, as the existing-asset register
    states it: a subject of asset class ``C`` replaces every register entry that names ``C``, and
    such an entry is, in the reference, the subject of the entry's own asset class -- an envelope
    element's ``envelope_<element>`` subject, a device's component (which may carry the same name
    as the plan's new one: a new ``PVSystem`` replaces the reference's ``PVSystem``). Nothing is
    inferred beyond it: a register entry the reference holds no subject for names none.

    The translator writes the result into the mapping report (``replaces_subjects``) and its
    economics stage record, from where the staged command reads it.
    """

    @staticmethod
    def derive(
        measure_subjects: Mapping[str, ComponentType],
        register: Optional[ExistingAssetRegister],
        reference_subjects: Mapping[str, ComponentType],
    ) -> Dict[str, List[str]]:
        """Each measure subject -> the reference subjects it replaces, sorted.

        Args:
            measure_subjects: The subjects a measure created -> their asset class.
            register: The existing-asset register of the calculation the subjects belong to.
            reference_subjects: The do-nothing reference's subjects -> their asset class.

        Returns:
            One entry per measure subject, an empty list for one that replaces nothing.
        """
        assets = list(register.assets) if register is not None else []
        replaced: Dict[str, List[str]] = {}
        for subject, asset_class in sorted(measure_subjects.items()):
            names = {
                name
                for asset in assets
                if asset_class in asset.replaced_by_asset_classes
                for name, reference_class in reference_subjects.items()
                if reference_class is asset.asset_class
            }
            replaced[subject] = sorted(names)
        return replaced

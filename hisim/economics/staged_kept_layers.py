"""The insulation a stage of a plan keeps from the stage before is the same layer in both.

A subject that two stages share is bought once, by the earlier one. Were the later stage simulated with a thicker layer,
the house would save energy with insulation nobody paid for. Each stage is a request of its own, so two requests that
leave the thickness open can end up with two thicknesses: SEAI asks more of a floor beside new underfloor heating.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Optional, Sequence

if TYPE_CHECKING:
    from hisim.economics.staged import Stage


class KeptLayers:
    """Finds an insulation layer that changes between two stages although no stage buys it anew."""

    #: The technical attribute that holds a layer's thermal resistance, which its thickness and its material make.
    RESISTANCE_ATTRIBUTE: ClassVar[str] = "layer_resistance_in_m2_kelvin_per_watt"

    #: The refusal of a plan whose stages disagree about one layer.
    CHANGED_LAYER_MESSAGE: ClassVar[str] = (
        "stages[{index}] ({label!r}) keeps the insulation {subject!r} of the stage before it, but with a thermal resistance of {after:g} m2K/W "
        "instead of {before:g}: another thickness, material or conductivity, which no stage pays for. State the same thickness_in_mm (for a cavity "
        "fill the same fill_extent_in_percent), material and declared_thermal_conductivity_in_w_per_m_k in every stage that carries this measure."
    )

    @classmethod
    def problem(cls, stages: Sequence[Stage]) -> Optional[str]:
        """Return the message about the first layer that changes while it is kept, or ``None`` when none does.

        Example: 100 mm of PIR under a floor in year 0 and 130 mm in year 5, when underfloor heating follows, is a
        problem. A subject that changes its asset class is bought anew, so it is none.
        """
        for index in range(1, len(stages)):
            before = {item.subject: item.facts for item in stages[index - 1].inputs.cost_facts}
            for item in stages[index].inputs.cost_facts:
                kept = before.get(item.subject)
                if kept is None or kept.asset_class != item.facts.asset_class:
                    continue
                old, new = (facts.technical_attributes.get(cls.RESISTANCE_ATTRIBUTE) for facts in (kept, item.facts))
                if old is not None and new is not None and old != new:
                    return cls.CHANGED_LAYER_MESSAGE.format(index=index, label=stages[index].label, subject=item.subject, before=old, after=new)
        return None

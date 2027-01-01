"""Tests for recording ``SIZED_TOGETHER`` sibling fields when one member is pinned."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Tuple

import pytest
from dataclasses_json import dataclass_json

from hisim.config import (
    ComponentID,
    ConfigBase,
    Many,
    Self,
    Sizable,
    Size,
    SizingContext,
    Sum,
    preset,
    sized_field,
)
from hisim.energy_system.recording import EntryConfigWriter
from tests.test_energy_system_recording import Sized, _RoofConfig


@dataclass_json
@dataclass
class _PairedBankConfig(ConfigBase):
    """A fixture consumer whose two sized fields are stated together, as the battery's are.

    The capacity sums a fact over every provider while the power follows the sibling capacity through
    ``Self``, so the capacity can be pinned to a subset of providers while the power law reads no fact
    of its own. Recording that pinned capacity without its sibling would write a twin that sizing
    refuses with "state both or neither".
    """

    component_id: ComponentID
    capacity: Sizable[float] = sized_field(rule=Sum(Many(Size.ROOF_AREA_IN_M2)))
    power_in_watt: Sizable[float] = sized_field(rule=Self("capacity") * 5.0)

    SIZED_TOGETHER: ClassVar[Tuple[Tuple[str, ...], ...]] = (("capacity", "power_in_watt"),)

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns a dummy classname, as the ConfigBase contract requires."""
        return "tests.test_energy_system_recording_sized_together._PairedBankConfig"

    @preset
    @classmethod
    def preset_paired(cls, name: str) -> "_PairedBankConfig":
        """The bank as the fixture's preset builds it, both sizes left to their laws.

        Args:
            name: The instance name, which becomes the configuration's identity.

        Returns:
            The unresolved configuration.
        """
        return cls(component_id=ComponentID(name=name))


@pytest.mark.base
def test_a_pinned_sized_together_field_pins_its_sibling_the_preset_could_otherwise_omit() -> None:
    """Catches a twin writing one member of a ``SIZED_TOGETHER`` group while leaving its sibling AUTO.

    The paired bank's capacity sums both roofs, so resolving it against one of the two providers pins
    the capacity; the power follows the sibling capacity and reads no fact, so the recorder would omit
    it and write a configuration that sizing refuses with "state both or neither". Both lines stay,
    the sibling naming the pinned field as the reason it stayed.
    """
    roofs = [Sized.observed(name, _RoofConfig(ComponentID(name=name))) for name in (Sized.ROOF, "OtherRoof")]
    bank = _PairedBankConfig.preset_paired("Bank").resolve(SizingContext(roof_area_in_m2=(100.0,)))

    written = Sized.writer(Sized.observed("Bank", bank), *roofs).fields("Bank", bank, "tests/synthetic.py")

    assert written.decisions
    assert {decision.field for decision in written.decisions} == {"capacity", "power_in_watt"}
    assert all(not decision.auto for decision in written.decisions)
    config_block = written.members[EntryConfigWriter.CONFIG_KEY]
    assert config_block["capacity"] == 100.0 and config_block["power_in_watt"] == 500.0
    sibling = next(decision for decision in written.decisions if decision.field == "power_in_watt")
    assert sibling.sources == ()
    assert sibling.comment() == "pinned: power_in_watt is sized together with capacity, which is pinned"

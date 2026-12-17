"""Participant canary for ``household_electric_heating_building_sizer``.

It grows the occupancy and both resistive draws, which no other setup in the fleet grows.

TEMPORARY — part of the P3 parity rig's tests and deleted with ``test_p3_parity.py`` when P6 retires
the rig (hisim-declarative-systems-b3b.22). The check itself lives there as ``check_participant_targets``; this module
exists only so that ``--dist loadfile`` can run this canary on another worker than its sibling
(hisim-ci-speed-60sv.10). ``test_every_participant_canary_has_its_own_module`` keeps one module per canary.
"""

from pathlib import Path

import pytest

from tests.test_p3_parity import check_participant_targets

#: The setup this module builds, a key of ``Rig.PARTICIPANT_CANARIES``.
STEM = "household_electric_heating_building_sizer"


# Builds a building sizer for real, load profile and all, so it belongs to a full-simulation shard;
# it is not simulated, only built far enough to name its ports. It exceeds 120 s in CI because the
# rig builds both paths with separate caches, and each side's prepare_calculation generates the
# household's whole calendar year with the local LoadProfileGenerator (about 90 s each); the period
# cannot be shortened because lpg_request_days always asks for the whole year. One module per
# canary lets the two participants run on different workers; P6 deletes this with the rig.
@pytest.mark.extendedbase
def test_the_table_still_spells_the_participant_targets_the_ems_sizers_actually_grow(tmp_path: Path) -> None:
    """Catches a table missing, or misspelling, a row for a dispatch output this sizer grows."""
    check_participant_targets(STEM, tmp_path)

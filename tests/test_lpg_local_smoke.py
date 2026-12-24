"""The one test that computes a household with the local LoadProfileGenerator.

What HiSim makes of a profile is tested without the generator, in ``tests/lpg/`` and ``tests/test_lpg_minute_profile_cache.py``.
This test shows that a machine can compute one at all. It takes about two to three minutes and 5 GB of disk.
"""

import pathlib

import pytest

from hisim.loadtypes import LpgSourceKind
from tests.lpg.real_households import RealHouseholds

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@pytest.mark.local_lpg
def test_the_local_load_profile_generator_computes_one_household(tmp_path: pathlib.Path) -> None:
    """Catches a pylpg that no longer installs, starts or finishes, a result file HiSim needs that it no longer writes, and another profile."""
    parameters = RealHouseholds.parameters(tmp_path, LpgSourceKind.LOCAL_PYLPG)

    [profile] = RealHouseholds.profiles(1, parameters)

    assert RealHouseholds.hash_of(profile) == RealHouseholds.FIRST_SHA256
    assert RealHouseholds.sources_counted(tmp_path) == ["LOCAL_PYLPG"]

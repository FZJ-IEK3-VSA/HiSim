"""The test that downloads households from the backend's pylpg service.

The client is tested against a stand-in in ``tests/lpg/test_service.py``. This test shows that the real service answers, that
the key is valid, and that HiSim can read what it sends. If the service is down, it fails.
"""

import os
import pathlib

import pytest

from hisim.loadtypes import LpgSourceKind
from hisim.lpg.service import LpgServiceClient
from tests.lpg.real_households import RealHouseholds

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@pytest.mark.local_lpg
@pytest.mark.skipif(
    not os.environ.get(LpgServiceClient.KEY_ENVIRONMENT_VARIABLE),
    reason=f"the pylpg service needs the key in {LpgServiceClient.KEY_ENVIRONMENT_VARIABLE}",
)
def test_the_service_delivers_two_different_households(tmp_path: pathlib.Path) -> None:
    """Catches a service that is down, refuses the key or sends what HiSim cannot read, and two equal households with one profile.

    The cache directory is empty, so both households are downloaded. They are equal but for their seeds, 1 and 2: they differ
    from minute to minute, their yearly sums lie close together (0.41 % apart for the electricity, measured with
    LoadProfileGenerator 11.0.0), and their common electricity peak lies below twice the single one.
    """
    parameters = RealHouseholds.parameters(tmp_path, LpgSourceKind.PYLPG_SERVICE)

    first, second = RealHouseholds.profiles(2, parameters)

    for name in ("electricity_per_minute_in_kwh", "warm_water_per_minute_in_liter", "inner_device_heat_gains_per_minute_in_kwh"):
        one, other = getattr(first, name), getattr(second, name)
        assert one != other, name
        assert sum(other) == pytest.approx(sum(one), rel=0.05), name
    together = [one + other for one, other in zip(first.electricity_per_minute_in_kwh, second.electricity_per_minute_in_kwh)]
    assert max(together) < 2 * max(first.electricity_per_minute_in_kwh)
    assert RealHouseholds.sources_counted(tmp_path) == ["PYLPG_SERVICE", "PYLPG_SERVICE"]

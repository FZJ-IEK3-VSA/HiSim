"""The household the tests of the two real sources ask for: the local LoadProfileGenerator and the backend's pylpg service."""

import hashlib
import json
import pathlib
from typing import ClassVar, List, Tuple, Union

from pylpg.lpgdata import Households

from hisim.components.lpg_household import LpgDataAcquisitionMode, LpgHouseholdConfig
from hisim.loadtypes import LpgSourceKind
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgHouseholdResult
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.step import FailedRequest
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class RealHouseholds:
    """The requests for CHR01 in 2021 from an empty cache, and the checks every real profile has to pass."""

    #: The hash of the first household's result, seed 1, with LoadProfileGenerator 11.0.0. The tests of both sources compare
    #: with it, so a service that runs another build than this machine is found. Another release or request moves it.
    FIRST_SHA256: ClassVar[str] = "89883b3918fc78a735a50dfeb0121bc111c9d798c92deb942bb2296595a1d625"

    #: The minutes a profile of 2021 holds: 1 January 2021 00:00 to 1 January 2022 23:59 on the wall clock.
    MINUTES: ClassVar[int] = 366 * 24 * 60

    #: The series of a profile that hold one value per minute.
    MINUTE_SERIES: ClassVar[Tuple[str, ...]] = (
        "persons_at_high_activity",
        "persons_at_low_activity",
        "electricity_per_minute_in_kwh",
        "electricity_without_flexible_appliances_per_minute_in_kwh",
        "warm_water_per_minute_in_liter",
        "inner_device_heat_gains_per_minute_in_kwh",
    )

    @staticmethod
    def parameters(cache_directory: pathlib.Path, source: LpgSourceKind) -> SimulationParameters:
        """Return the parameters of one day of 2021 with one cache directory; the whole year is computed for it."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        parameters.cache_directories = [str(cache_directory)]
        parameters.lpg_source = source
        return parameters

    @classmethod
    def profiles(cls, count: int, parameters: SimulationParameters) -> List[LpgHouseholdResult]:
        """Return the profiles of ``count`` equal households with the seeds 1, 2, ... a run gives them, each checked.

        Args:
            count: the number of households.
            parameters: the run's parameters, from :meth:`parameters`.

        Returns:
            List[LpgHouseholdResult]: one profile per household, in the order of the seeds.

        Raises:
            AssertionError: if a household failed, with the source's message, or if a series lacks a minute or is all zeros.
        """
        config = LpgHouseholdConfig.for_household(
            "Occupancy", [Households.CHR01_Couple_both_at_Work] * count, data_acquisition_mode=LpgDataAcquisitionMode.USE_COMPUTED_PROFILE
        )
        calcspecs = LpgCalcSpec.numbered(LpgHouseholdConfig.calcspecs_of_the_households(config, parameters))
        return [cls.checked(answer) for answer in PreparedDiskCache.resolve(LpgHouseholdConfig.PREPARATION_STEPS[0], calcspecs, parameters)]

    @classmethod
    def checked(cls, answer: Union[LpgHouseholdResult, FailedRequest]) -> LpgHouseholdResult:
        """Return the answer if it is a profile whose series all have a value for each minute and are more than zeros."""
        assert isinstance(answer, LpgHouseholdResult), str(answer)
        for name in cls.MINUTE_SERIES:
            series = getattr(answer, name)
            assert len(series) == cls.MINUTES, name
            assert sum(series) > 0, name
        return answer

    @staticmethod
    def hash_of(result: LpgHouseholdResult) -> str:
        """Return the hash of a household's result with all its records, written as JSON."""
        return hashlib.sha256(json.dumps(result, default=vars, separators=(",", ":")).encode("utf-8")).hexdigest()

    @staticmethod
    def sources_counted(cache_directory: pathlib.Path) -> List[str]:
        """Return the source of every household delivered into the cache directory, as HiSim counted them."""
        counts = cache_directory.joinpath(*LpgProfileStore.NEWLY_COMPUTED_DIRECTORY).iterdir()
        return [json.loads(line)["source"] for count in counts for line in count.read_text(encoding="utf-8").splitlines()]

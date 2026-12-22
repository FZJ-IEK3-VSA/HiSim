"""The per-car driving profiles the LoadProfileGenerator produces, and their hand-off.

A car in HiSim is driven by two full time series — where it is and how far it moved in every
minute of the year — that only exist once the LoadProfileGenerator has actually run for a
household. They are a *simulation result*, not a catalogue entry: no configuration file can carry
them, and no sizing law can derive them. The household's result holds them as one typed record per car
(:class:`hisim.lpg.household_result.LpgCarRecord`). This module names each record by its household and its
car, and it is the one place that hands them from the occupancy component to the car components through
the simulation repository.

The hand-off exists because :class:`~hisim.components.generic_car.Car` must be constructible from
``(my_simulation_parameters, config)`` like every other component, which rules out passing the
profile as a constructor argument. Instead the occupancy publishes every profile it produced
during its own ``i_prepare_simulation``, and each car looks its own profile up in the same phase,
identified by the household and car names its configuration carries. CLAUDE.md names exactly this
— "car location" — as the state the repository exists for.

The module is deliberately a leaf that neither the occupancy nor the car owns: from HiSim it imports
:mod:`hisim.sim_repository` and the household result's records, so that
``loadprofilegenerator_utsp_connector`` (the publisher) and ``generic_car`` (the consumer) can both
import it without the import cycle that keeping :class:`GenericCarInformation` in ``generic_car``
would create the moment the occupancy needed it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict, Mapping, Optional, Sequence, Union

from hisim.lpg.household_result import LpgCarRecord, LpgHouseholdResult
from hisim.sim_repository import SimRepository

__authors__ = "Johanna Ganglbauer"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt"]
__license__ = ""
__version__ = ""
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


@dataclass(frozen=True)
class CarProfileKey:
    """Which car of which household a published driving profile belongs to.

    The key is the pair rather than the household alone because a household may own several cars:
    keying by household would silently collapse them onto one profile, which is exactly the kind
    of quiet wrong answer this whole hand-off is written to avoid. It is frozen so it can be a
    dictionary key and so a published profile cannot be re-labelled after the fact.
    """

    #: Name of the LPG household the car belongs to, with spaces and punctuation normalised the
    #: way :meth:`GenericCarInformation.normalise` does.
    household_name: str

    #: Name of the car itself, normalised the same way; unique within its household.
    car_name: str

    def describe(self) -> str:
        """Renders the key the way an error message names a car the reader has to go and find."""
        return f"household '{self.household_name}', car '{self.car_name}'"


@dataclass(frozen=True)
class CarDrivingProfile:
    """One car's driving profile as the occupancy hands it to the car: the car's record and when it starts."""

    #: The wall-clock minute the record's series start at, ISO 8601 without a time zone, e.g. ``2021-01-01T00:00:00``.
    start_time: str

    #: The car's location and driven distance per minute, as the LoadProfileGenerator computed them.
    car: LpgCarRecord


class CarProfileNotPublishedError(ValueError):
    """Raised when a car cannot find the driving profile its configuration names.

    A dedicated type rather than a bare ``ValueError`` because the two ways to get here are worth
    telling apart in a test: no occupancy published anything at all (the car was registered before
    its occupancy, or the occupancy has no car data because it reads a predefined profile), or an
    occupancy published profiles but none under this car's identity (a misspelled household or car
    name in the configuration). A car that silently simulated a parked vehicle instead would
    corrupt every electricity KPI of the run without a single warning.
    """


class GenericCarInformation:
    """The cars of an occupancy's households, each driving profile under the name of its household and its car.

    It is used in two places and they want the same thing for different reasons. The occupancy
    builds one in order to publish every profile it holds; a setup building N cars in a loop
    builds one in order to learn what N is, because the number of cars is a property of the LPG
    result and never something a configuration could state.

    Example: a household ``CHR05 Family, 3 children, both with work HH1`` with two cars gives two profiles, both under the
    household name ``CHR05_Family_3_children_both_with_work_HH1``, each under its own car's name.
    """

    #: What :meth:`normalise` strips out of an LPG display name. Held here rather than rebuilt at
    #: every call so that the spelling a configuration must use is written down exactly once.
    NAME_REPLACEMENTS: ClassVar[Dict[str, Union[str, int, None]]] = {" ": "_", ",": "", "/": "", ".": ""}

    def __init__(self, household_results: Sequence[LpgHouseholdResult]) -> None:
        """Collect the cars of the households.

        Two households of one name have cars of the same names; the later household's profiles are kept.

        Args:
            household_results: The LoadProfileGenerator's results of the occupancy's households
                (``UtspLpgConnector.computed_household_results``).

        Raises:
            ValueError: If no household has a car; the message lists the reasons that cause it.
        """
        #: The driving profile of every car, the households in their order and the cars of each by name.
        self.driving_profiles: Dict[CarProfileKey, CarDrivingProfile] = {
            CarProfileKey(
                household_name=self.normalise(car.household_name), car_name=self.normalise(car.car_name)
            ): CarDrivingProfile(start_time=household_result.start_time, car=car)
            for household_result in household_results
            for car in household_result.cars
        }
        if not self.driving_profiles:
            raise ValueError(
                f"None of the occupancy's {len(household_results)} computed households has a car. "
                "This is likely caused by one of the following reasons: "
                "(1) You are using the predefined occupancy profile, no car data is currently available. "
                "(2) The household's transportation device set holds no car, or mobility is not configured. "
                "(3) USE_LOCAL_LPG is currently not supported on macOS (darwin). "
                "Please use USE_LOCAL_LPG with a household whose transportation device set holds a car."
            )

    @staticmethod
    def normalise(lpg_name: str) -> str:
        """Turns an LPG display name into the identifier a configuration and a component name use.

        The LoadProfileGenerator spells its households and cars with spaces, commas, slashes and
        full stops, none of which survive a component name or a YAML key comfortably. Stripping
        them here, once, is what lets a car's configuration name its household in exactly the
        spelling the published key uses.

        Args:
            lpg_name: The display name as the LoadProfileGenerator wrote it.

        Returns:
            The same name with spaces turned into underscores and punctuation removed.
        """
        return lpg_name.translate(str.maketrans(GenericCarInformation.NAME_REPLACEMENTS))


class CarProfileHandover:
    """Publishes the LPG driving profiles into the simulation repository, and reads them back.

    Both halves live together because the failure message of the lookup is only useful if it can
    say what *was* published, and that in turn only holds if there is exactly one repository entry
    that every occupancy of the run merges into. Keeping the key and the two operations in one
    class is what makes that single entry impossible to spell two ways.

    The repository is the per-simulation :class:`~hisim.sim_repository.SimRepository` rather than
    the process-wide singleton on purpose: a profile belongs to one run, and a stale profile
    surviving into the next simulation of the same interpreter — the recorder builds a system
    twice in one process — would be far harder to notice than a missing one.
    """

    #: The single repository entry every occupancy merges its profiles into. One entry rather than
    #: one per car so that a car that cannot find itself can list every car that does exist.
    REPOSITORY_KEY: ClassVar[str] = "lpg_car_driving_profiles"

    @classmethod
    def publish(cls, repository: SimRepository, profiles: Mapping[CarProfileKey, CarDrivingProfile]) -> None:
        """Merges one occupancy's profiles into the run's single profile entry.

        Merging rather than overwriting matters as soon as a system has two occupancies, each with
        its own households; a duplicate key means two occupancies claim the same car, which is a
        modelling error rather than something to resolve by last-writer-wins.

        Args:
            repository: The simulation repository of the run.
            profiles: The profiles this occupancy produced, keyed by household and car.

        Raises:
            ValueError: If a key is already published by another occupancy.
        """
        published: Dict[CarProfileKey, CarDrivingProfile] = (
            repository.get_entry(cls.REPOSITORY_KEY) if repository.entry_exists(cls.REPOSITORY_KEY) else {}
        )
        for key, profile in profiles.items():
            if key in published:
                raise ValueError(
                    f"Two occupancy components published a driving profile for {key.describe()}. "
                    "A car profile belongs to exactly one occupancy; rename the household or the "
                    "car so that the two can be told apart."
                )
            published[key] = profile
        repository.set_entry(cls.REPOSITORY_KEY, published)

    @classmethod
    def lookup(cls, repository: Optional[SimRepository], household_name: str, car_name: str) -> CarDrivingProfile:
        """Finds one car's driving profile, or explains loudly why it is not there.

        Args:
            repository: The simulation repository of the run, or None when the car was never
                registered with a simulator at all.
            household_name: The household the car's configuration names.
            car_name: The car the configuration names.

        Returns:
            The driving profile the occupancy published for that car.

        Raises:
            CarProfileNotPublishedError: If nothing was published yet, or nothing under this
                identity. The message names the car, says which of the two happened and lists the
                profiles that do exist.
        """
        wanted = CarProfileKey(household_name=household_name, car_name=car_name)
        if repository is None or not repository.entry_exists(cls.REPOSITORY_KEY):
            raise CarProfileNotPublishedError(
                f"No LoadProfileGenerator driving profile is available for {wanted.describe()}: "
                "no occupancy component has published any. Either the system has no occupancy "
                "reading car data (a predefined profile carries none — use USE_LOCAL_LPG), or the "
                "car was registered before its occupancy and is therefore prepared first. The occupancy must come before every car in the component order."
            )
        published: Dict[CarProfileKey, CarDrivingProfile] = repository.get_entry(cls.REPOSITORY_KEY)
        if wanted not in published:
            raise CarProfileNotPublishedError(
                f"No LoadProfileGenerator driving profile was published for {wanted.describe()}. "
                f"The occupancy published {len(published)} profile(s): {cls.render(published)}. "
                "Correct the household_name and car_name of the car's configuration to name one "
                "of them."
            )
        return published[wanted]

    @staticmethod
    def render(published: Mapping[CarProfileKey, CarDrivingProfile]) -> str:
        """Renders the published keys for an error message, in the order they were published.

        Args:
            published: The repository entry's contents.

        Returns:
            A readable, comma-separated list of the keys, or a phrase saying there are none.
        """
        if not published:
            return "(none)"
        return ", ".join(key.describe() for key in published)

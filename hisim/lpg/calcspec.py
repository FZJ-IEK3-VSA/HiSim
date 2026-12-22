"""The job description of one LoadProfileGenerator household: the calcspec.

An :class:`LpgCalcSpec` states everything a local or remote LoadProfileGenerator needs to compute one household's
profile, and nothing of the run that reads it: the catalogue household, the energy intensity, the three mobility sets,
the first and last day, the random seed and the LoadProfileGenerator release. It is the request of the profile store
(:class:`hisim.lpg.store.LpgProfileStore`), whose cache key is its canonical JSON plus the code fingerprint of the
reader. Equal calcspecs give equal profiles, so they share one cache
entry wherever they come from.
"""

import itertools
from dataclasses import dataclass, replace
from typing import Any, ClassVar, List, Optional, Sequence, Tuple

from pylpg.lpgdata import EnergyIntensityType
from pylpg.lpgpythonbindings import JsonReference, StrGuid

from hisim.caching.keys import CanonicalJson


@dataclass(frozen=True)
class LpgCatalogueReference:
    """One entry of the LoadProfileGenerator's catalogue, by its name and its guid: a household or a mobility set.

    pylpg's :class:`JsonReference` is mutable and holds its guid in a nested object; this record is frozen, so a
    calcspec can be a dictionary key, and its canonical JSON is two strings.

    Example: ``LpgCatalogueReference.of(Households.CHR01_Couple_both_at_Work)`` gives the name
    ``'CHR01 Couple both at Work'`` and the guid ``'516a33ab-79e1-4221-853b-967fc11cc85a'``.
    """

    #: The catalogue entry's name, unique within the catalogue.
    name: str
    #: The catalogue entry's guid, as the LoadProfileGenerator's database states it.
    guid: str

    @classmethod
    def of(cls, reference: JsonReference) -> "LpgCatalogueReference":
        """Return the record of a pylpg catalogue reference.

        Args:
            reference: a reference of :mod:`pylpg.lpgdata`, e.g. ``Households.CHR01_Couple_both_at_Work``.

        Returns:
            LpgCatalogueReference: its name and guid.

        Raises:
            ValueError: if the reference has no name or no guid, so it would not name one catalogue entry.
        """
        guid = reference.Guid.StrVal if reference.Guid is not None else None
        if not reference.Name or not guid:
            raise ValueError(
                f"The LoadProfileGenerator reference {reference!r} has no name or no guid; a calcspec names a catalogue "
                "entry by both, as the references of pylpg.lpgdata do."
            )
        return cls(name=reference.Name, guid=guid)

    def json_reference(self) -> JsonReference:
        """Return the pylpg reference a request names this entry with, equal to the one :meth:`of` was given.

        Returns:
            JsonReference: the reference.
        """
        return JsonReference(Name=self.name, Guid=StrGuid(StrVal=self.guid))


@dataclass(frozen=True)
class LpgCalcSpec:
    """The job description of one household's LoadProfileGenerator calculation, the request of the profile store.

    A run asks for the whole calendar year of its window (``first_day`` to ``last_day``), so every window and
    timestep of one year shares one calcspec. The random seed is always stated: an occupancy builds its calcspecs with
    pylpg's default, :attr:`UNSEEDED_RANDOM_SEED`, and the preparation phase numbers them (:meth:`numbered`).

    Example: CHR01 for any run of 2021 with the default settings is
    ``LpgCalcSpec(household=LpgCatalogueReference('CHR01 Couple both at Work', '516a33ab-...'),
    energy_intensity=EnergyIntensityType.Random, travel_route_set=None, transportation_device_set=None,
    charging_station_set=None, first_day='2021-01-01', last_day='2022-01-01', random_seed=0,
    lpg_release='LPG10.10.0')``.

    The three mobility sets are given together, for a household whose trips are computed, or not at all.
    """

    #: The seed a request carries when it sets none: pylpg's default of ``JsonCalcSpecification.RandomSeed``,
    #: which an unseeded request writes into its JSON (checked on a written request, 2026-12-21).
    UNSEEDED_RANDOM_SEED: ClassVar[int] = 0
    #: The seed of a calculation's first calcspec; the others count upwards from it.
    FIRST_RANDOM_SEED: ClassVar[int] = 1

    #: The fields that together describe a household's mobility.
    MOBILITY_SETS: ClassVar[Tuple[str, ...]] = ("travel_route_set", "transportation_device_set", "charging_station_set")

    #: The catalogue household.
    household: LpgCatalogueReference
    #: How energy-intensive the household's devices are.
    energy_intensity: EnergyIntensityType
    #: The travel routes of the household's mobility, or ``None``.
    travel_route_set: Optional[LpgCatalogueReference]
    #: The household's vehicles, or ``None``.
    transportation_device_set: Optional[LpgCatalogueReference]
    #: The household's charging stations, or ``None``.
    charging_station_set: Optional[LpgCatalogueReference]
    #: The first day the LoadProfileGenerator simulates, ISO 8601, e.g. ``2021-01-01``.
    first_day: str
    #: The last day the LoadProfileGenerator simulates, ISO 8601 and included, e.g. ``2022-01-01``.
    last_day: str
    #: The random seed of the calculation.
    random_seed: int
    #: The LoadProfileGenerator release that computes the profile, e.g. ``LPG10.10.0``.
    lpg_release: str

    def __post_init__(self) -> None:
        """Refuse a household with some of the mobility sets: the LoadProfileGenerator computes trips only from all three.

        Raises:
            ValueError: naming the sets that are given and those that are missing.
        """
        mobility_sets = {name: getattr(self, name) for name in self.MOBILITY_SETS}
        missing = [name for name, mobility_set in mobility_sets.items() if mobility_set is None]
        if missing and len(missing) < len(mobility_sets):
            given = [name for name in mobility_sets if name not in missing]
            raise ValueError(
                f"The household {self.household.name!r} states {', '.join(given)} but not {', '.join(missing)}. The "
                "LoadProfileGenerator computes a household's trips from all three mobility sets: state the missing ones, or "
                "none of the three for a household without mobility."
            )

    @property
    def has_mobility(self) -> bool:
        """Whether the household's trips are computed: its mobility sets are given."""
        return self.travel_route_set is not None

    def canonical_json(self) -> str:
        """Return the one JSON string that represents this calcspec: sorted keys, enums by their value.

        Example: ``'{"charging_station_set":null,"energy_intensity":"Random","first_day":"2021-01-01",...}'``.

        Returns:
            str: the canonical JSON (:class:`hisim.caching.keys.CanonicalJson`).
        """
        return CanonicalJson.dumps(self)

    @classmethod
    def numbered(cls, requests: Sequence[Any]) -> List[Any]:
        """Return the requests with the calcspecs among them seeded 1, 2, 3, ... in their order.

        Every calcspec is counted, equal ones too, so the profiles of one calculation are all different; any other
        request (a shipped profile) is returned as it is and not counted. The preparation phase hands over the
        calcspecs of every household configuration in the order of the energy-system file or of the setup's list, each
        configuration's household list from first to last. The same file therefore always gives the same seeds, and a
        calculation with one computed household always gives it seed 1.

        Example: ``numbered([chr01, shipped, chr01])`` gives ``[chr01 with seed 1, shipped, chr01 with seed 2]``.

        Args:
            requests: the requests of the kind, in plan order.

        Returns:
            List[Any]: the same requests, the calcspecs with their seeds.
        """
        seeds = itertools.count(cls.FIRST_RANDOM_SEED)
        return [replace(request, random_seed=next(seeds)) if isinstance(request, cls) else request for request in requests]

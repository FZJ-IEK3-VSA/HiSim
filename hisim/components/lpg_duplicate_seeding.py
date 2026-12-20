"""Deterministic local-LPG random seeding helpers for duplicated households (hisim-a07v).

When ``UtspLpgConnector`` runs in ``USE_LOCAL_LPG`` mode with duplicated household types, the first
occurrence of each household type keeps the generator's default seed (``None``) so single-household
profiles and cache keys stay bit-identical. Every later duplicate gets a stable non-negative 32-bit
seed derived from SHA-256 of its request guid so duplicates produce distinct, reproducible profiles
and separate minute-profile cache keys.
"""

from __future__ import annotations

import hashlib
from typing import Any, List, Optional, Sequence

from utspclient.helpers.lpgpythonbindings import JsonReference

#: Number of leading SHA-256 bytes reduced to a local duplicate's random seed.
LOCAL_LPG_SEED_HASH_BYTES: int = 4
#: Mask keeping a local duplicate's random seed in pylpg's non-negative signed 32-bit seed range.
LOCAL_LPG_SEED_MASK: int = 0x7FFFFFFF


def seed_of(guid: str) -> int:
    """Return a stable non-negative 32-bit random seed derived from a request guid.

    The seed is the first :data:`LOCAL_LPG_SEED_HASH_BYTES` bytes of the guid's SHA-256 digest, masked to
    pylpg's accepted non-negative signed 32-bit range (0..2**31 - 1). It never uses Python's salted
    ``hash()``, so equal guids give equal seeds in every process and cache run.

    Args:
        guid: the request guid.

    Returns:
        int: the seed in 0..2**31 - 1.
    """
    digest = hashlib.sha256(guid.encode("utf-8")).digest()
    seed = int.from_bytes(digest[:LOCAL_LPG_SEED_HASH_BYTES], "big")
    return seed & LOCAL_LPG_SEED_MASK


def local_lpg_random_seeds_of_households(
    households: Sequence[Any],
    guids: Sequence[str],
) -> List[Optional[int]]:
    """Return one stable local-LPG random seed per household, ``None`` for each type's first occurrence.

    The first occurrence of every household type in list order keeps the generator's default seed. A later
    duplicate gets :func:`seed_of` of its request guid; if that guid already appeared among earlier occurrences
    of the same household type (an explicit request guid repeated across the list), the seed is
    :func:`seed_of` of ``f"{guid}#{index}"`` so later duplicates stay distinct. Household equality is list
    equality, the same comparison the connector's guid variation uses.

    Args:
        households: the request's households, in list order.
        guids: one request guid per household, in the same order.

    Returns:
        List[Optional[int]]: one seed per household; ``None`` where the generator default applies.

    Raises:
        ValueError: if ``guids`` has a different length from ``households``.
    """
    if len(guids) != len(households):
        raise ValueError(f"Expected one guid per household: {len(households)} households but {len(guids)} guids.")
    seeds: List[Optional[int]] = []
    for index, (household, guid) in enumerate(zip(households, guids)):
        earlier_guids_of_the_type = [
            earlier_guid
            for earlier_household, earlier_guid in zip(households[:index], guids[:index])
            if earlier_household == household
        ]
        if not earlier_guids_of_the_type:
            seeds.append(None)
        elif guid in earlier_guids_of_the_type:
            seeds.append(seed_of(f"{guid}#{index}"))
        else:
            seeds.append(seed_of(guid))
    return seeds


def contains_duplicate_households(households: Sequence[Any]) -> bool:
    """Return whether a household list repeats an earlier household by equality.

    Args:
        households: the households in list order.

    Returns:
        bool: ``True`` when any household equals an earlier entry.
    """
    return any(
        earlier_household == household
        for index, household in enumerate(households)
        for earlier_household in households[:index]
    )


def resolve_local_lpg_seeds(
    lpg_households: Any,
    random_seeds: Optional[Sequence[Optional[int]]],
) -> List[Optional[int]]:
    """Validate and resolve per-household random seeds for a local-LPG request.

    Args:
        lpg_households: one ``JsonReference`` or a list of ``JsonReference``.
        random_seeds: explicit per-household seeds, or ``None`` for unseeded non-duplicate calls.

    Returns:
        List[Optional[int]]: one seed per household in request order.

    Raises:
        TypeError: if ``lpg_households`` is neither a ``JsonReference`` nor a ``list``.
        ValueError: if ``random_seeds`` has the wrong length, or if a list with duplicate household types
            omits ``random_seeds``.
    """
    if isinstance(lpg_households, JsonReference):
        if random_seeds is None:
            return [None]
        if len(random_seeds) != 1:
            raise ValueError(f"Expected 1 random seed for one household, got {len(random_seeds)}.")
        return [random_seeds[0]]
    if isinstance(lpg_households, list):
        if random_seeds is None:
            if contains_duplicate_households(lpg_households):
                raise ValueError(
                    "A local LPG request with duplicated household types needs explicit random_seeds; "
                    "refusing to give duplicates the same default seed."
                )
            return [None] * len(lpg_households)
        if len(random_seeds) != len(lpg_households):
            raise ValueError(
                f"Expected one random seed per household: {len(lpg_households)} households but {len(random_seeds)} seeds."
            )
        return list(random_seeds)
    raise TypeError(
        f"Type of lpg_households {type(lpg_households)} is invalid. It should be a JSONReference or a list of JSONReference."
    )


def local_lpg_seeds_for_config(household_config: Any) -> List[Optional[int]]:
    """Return the local-LPG random seeds corresponding to a request configuration.

    Args:
        household_config: one ``UtspLpgConnectorConfig`` request configuration.

    Returns:
        List[Optional[int]]: one seed per household in ``household_config.household``.
    """
    households = household_config.household
    if isinstance(households, list):
        return local_lpg_random_seeds_of_households(households, [household_config.guid] * len(households))
    single_seed: Optional[int] = getattr(household_config, "_local_lpg_random_seed", None)
    return [single_seed]


def local_lpg_seed_key_suffix(household_config: Any, *, is_local_lpg: bool) -> str:
    """Return the cache-key suffix naming any derived local-LPG duplicate seed(s), or ``""``.

    Args:
        household_config: one ``UtspLpgConnectorConfig`` request configuration.
        is_local_lpg: whether the configuration runs in ``USE_LOCAL_LPG`` mode.

    Returns:
        str: ``""`` when no duplicate seed applies; otherwise ``":local_lpg_random_seed=<seed>"`` or
        ``":local_lpg_random_seeds=<s0>,<s1>,..."``.
    """
    if not is_local_lpg:
        return ""
    local_seed: Optional[int] = getattr(household_config, "_local_lpg_random_seed", None)
    if local_seed is not None:
        return f":local_lpg_random_seed={local_seed}"
    households = household_config.household
    if isinstance(households, list):
        random_seeds = local_lpg_random_seeds_of_households(households, [household_config.guid] * len(households))
        if any(seed is not None for seed in random_seeds):
            return ":local_lpg_random_seeds=" + ",".join(str(seed) for seed in random_seeds)
    return ""

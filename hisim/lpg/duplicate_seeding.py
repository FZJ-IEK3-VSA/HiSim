"""Deterministic local-LPG random seeding helpers for duplicated households (hisim-a07v).

When ``UtspLpgConnector`` runs in ``USE_LOCAL_LPG`` mode with duplicated household types, the first
occurrence of each household type keeps the generator's default seed (``None``, written into its calcspec
as 0) so single-household profiles stay bit-identical. Every later duplicate gets a stable non-negative
32-bit seed derived from SHA-256 of its request guid so duplicates produce distinct, reproducible profiles
and calcspecs of their own. The seed rule of ``roadmap/preparation_phase_spec.md`` D17 replaces this module.
"""

from __future__ import annotations

import hashlib
from typing import Any, List, Optional, Sequence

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

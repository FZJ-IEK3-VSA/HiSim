"""Installs stable local-LPG duplicate seeding on the occupancy connector (hisim-a07v).

The connector module is protected from edits in this checkout, so its local duplicate-seeding behavior is
installed when the component class is created (:meth:`hisim.component.Component.__init_subclass__`). The pure
functions in this module derive a stable, non-negative 32-bit seed from a request guid and align one seed per
household; the installer wraps the connector's local-profile methods so every duplicate beyond its household
type's first occurrence reaches the local LoadProfileGenerator with that seed and its cache key names the seed.

Retirement trigger: as soon as ``hisim/components/loadprofilegenerator_utsp_connector.py`` is no longer
protected from edits, move the seeding directly into the connector's own methods and docstrings (including
its ``vary_guids``, ``get_profiles_from_local_lpg``, and ``identity`` texts) and delete this installer and
the :meth:`hisim.component.Component.__init_subclass__` hook. The connector's ``occupancy_identity`` stays
type-level: it names the household type and request, while the derived duplicate seeds are per-occurrence
cache/profile inputs and are deliberately not part of that identity.
"""

from __future__ import annotations

import contextlib
import hashlib
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Type, cast

#: Number of leading SHA-256 bytes reduced to a local duplicate's random seed.
LOCAL_LPG_SEED_HASH_BYTES: int = 4
#: Mask keeping a local duplicate's random seed in pylpg's non-negative signed 32-bit seed range.
LOCAL_LPG_SEED_MASK: int = 0x7FFFFFFF
#: Module of the occupancy connector whose local-LPG methods receive duplicate seeding.
CONNECTOR_MODULE: str = "hisim.components.loadprofilegenerator_utsp_connector"
#: Name of the occupancy connector class that receives duplicate seeding.
CONNECTOR_CLASS: str = "UtspLpgConnector"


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


def _contains_duplicate_households(households: Sequence[Any]) -> bool:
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


def _original_function(cls: Type[Any], name: str) -> Callable[..., Any]:
    """Return the function or classmethod function the connector class defined under ``name``.

    Args:
        cls: the connector class whose own attribute is read, before installation replaces it.
        name: the method name the connector defines.

    Returns:
        Callable[..., Any]: the original unbound function.

    Raises:
        AttributeError: if the connector class no longer defines ``name``.
    """
    attribute = cls.__dict__.get(name)
    if attribute is None:
        raise AttributeError(f"{cls.__name__} defines no {name} to wrap for local-LPG duplicate seeding.")
    if isinstance(attribute, classmethod):
        return cast(Callable[..., Any], attribute.__func__)
    return cast(Callable[..., Any], attribute)


def install_local_lpg_duplicate_seeding(cls: Type[Any]) -> None:
    """Install local-LPG duplicate seeding on the occupancy connector class when it is created.

    Every other component class is left untouched.

    Args:
        cls: the component class being created.
    """
    wrapped_methods = (
        "get_profiles_from_local_lpg",
        "minute_profiles_from_the_generator",
        "minute_profile_cache_entries_of_households",
        "minute_profile_key_material",
        "calculate_one_lpg_request",
        "calculate_multiple_lpg_request",
    )
    if cls.__module__ != CONNECTOR_MODULE or cls.__name__ != CONNECTOR_CLASS:
        looks_like_connector = (
            cls.__module__ == CONNECTOR_MODULE
            or cls.__name__ == CONNECTOR_CLASS
            or sum(name in cls.__dict__ for name in wrapped_methods) >= 3
        )
        if looks_like_connector:
            raise RuntimeError(
                f"Local-LPG duplicate seeding expected {CONNECTOR_MODULE}.{CONNECTOR_CLASS}, but "
                f"{cls.__module__}.{cls.__name__} matches its hook; update lpg_duplicate_seeding or retire "
                "the installer now that the connector is editable."
            )
        return
    if getattr(cls, "_local_lpg_duplicate_seeding_installed", False):
        return

    original_get_profiles = _original_function(cls, "get_profiles_from_local_lpg")
    original_generator = _original_function(cls, "minute_profiles_from_the_generator")
    original_cache_entries = _original_function(cls, "minute_profile_cache_entries_of_households")
    original_key_material = _original_function(cls, "minute_profile_key_material")
    original_calculate_one = _original_function(cls, "calculate_one_lpg_request")
    original_calculate_multiple = _original_function(cls, "calculate_multiple_lpg_request")
    connector_globals: Dict[str, Any] = original_get_profiles.__globals__
    json_reference_class = connector_globals["JsonReference"]
    result_files_class = connector_globals["LpgResultFiles"]
    local_mode = connector_globals["LpgDataAcquisitionMode"].USE_LOCAL_LPG
    utils = connector_globals["utils"]

    @contextlib.contextmanager
    def temporary_execute_override(connector: Any, execute_with_seed: Callable[..., str]) -> Iterator[None]:
        """Replace one connector instance's generator call for the duration of one calculation request."""
        if "execute_local_lpg_single_household" in connector.__dict__:
            raise ValueError("A connector instance already carries an execute_local_lpg_single_household override.")
        setattr(connector, "execute_local_lpg_single_household", execute_with_seed)
        try:
            yield
        finally:
            del connector.execute_local_lpg_single_household

    def get_profiles_from_local_lpg(
        self: Any,
        lpg_households: Any,
        random_seeds: Optional[List[Optional[int]]] = None,
    ) -> List[Any]:
        """Compute the households' profiles locally, seeding every duplicate beyond its type's first occurrence.

        A direct call with a duplicated household list must supply ``random_seeds`` or run inside the request
        configuration set by :meth:`minute_profiles_from_the_generator`; otherwise it raises ValueError rather
        than silently giving every duplicate the generator default seed.
        """
        current_config = self.__dict__.get("_local_lpg_current_request_config")
        if random_seeds is not None:
            explicit_seeds = random_seeds
        elif current_config is not None:
            current_households = current_config.household
            if isinstance(current_households, list):
                explicit_seeds = local_lpg_random_seeds_of_households(
                    current_households, [current_config.guid] * len(current_households)
                )
            else:
                single_seed: Optional[int] = getattr(current_config, "_local_lpg_random_seed", None)
                explicit_seeds = [single_seed]
        elif isinstance(lpg_households, json_reference_class):
            explicit_seeds = [None]
        elif isinstance(lpg_households, list):
            if _contains_duplicate_households(lpg_households):
                raise ValueError(
                    "A local LPG request with duplicated household types needs explicit random_seeds or the "
                    "request configuration; refusing to give duplicates the same default seed."
                )
            explicit_seeds = [None] * len(lpg_households)
        else:
            explicit_seeds = []

        if isinstance(lpg_households, json_reference_class):
            if len(explicit_seeds) != 1:
                raise ValueError(f"Expected 1 random seed for one household, got {len(explicit_seeds)}.")
            return [
                result_files_class(*self.calculate_one_lpg_request(household=lpg_households, random_seed=explicit_seeds[0])[1:])
            ]

        if isinstance(lpg_households, list):
            if len(explicit_seeds) != len(lpg_households):
                raise ValueError(
                    f"Expected one random seed per household: {len(lpg_households)} households but {len(explicit_seeds)} seeds."
                )
            files_per_kind = self.calculate_multiple_lpg_request(
                households=lpg_households, random_seeds=explicit_seeds
            )[1:]
            return [result_files_class(*files_of_one_household) for files_of_one_household in zip(*files_per_kind)]

        raise TypeError(
            f"Type of lpg_households {type(lpg_households)} is invalid. It should be a JSONReference or a list of JSONReference."
        )

    def calculate_one_lpg_request(
        self: Any,
        household: Any,
        random_seed: Optional[int] = None,
    ) -> Any:
        """Calculate one local LPG request, passing its optional random seed to the active generator call."""
        active_execute = self.execute_local_lpg_single_household

        def execute_with_seed(calculation_index: Any, household: Any, random_seed: Optional[int] = None) -> str:
            """Forward the request's derived seed instead of the original call's ``None``."""
            del random_seed
            return cast(
                str,
                active_execute(calculation_index=calculation_index, household=household, random_seed=desired_seed),
            )

        desired_seed = random_seed
        with temporary_execute_override(self, execute_with_seed):
            return original_calculate_one(self, household)

    def calculate_multiple_lpg_request(
        self: Any,
        households: List[Any],
        random_seeds: Optional[List[Optional[int]]] = None,
    ) -> Any:
        """Calculate one local LPG request for several households, passing each household's seed in order.

        A direct call for a duplicated household list must supply ``random_seeds``; otherwise it raises
        ValueError instead of giving every duplicate the generator default seed.
        """
        if random_seeds is None:
            if _contains_duplicate_households(households):
                raise ValueError(
                    "A local LPG request with duplicated household types needs explicit random_seeds; "
                    "refusing to give duplicates the same default seed."
                )
            seeds: List[Optional[int]] = [None] * len(households)
        elif len(random_seeds) != len(households):
            raise ValueError(
                f"Expected one random seed per household: {len(households)} households but {len(random_seeds)} seeds."
            )
        else:
            seeds = random_seeds
        active_execute = self.execute_local_lpg_single_household
        seed_iterator = iter(seeds)

        def execute_with_seed(calculation_index: Any, household: Any, random_seed: Optional[int] = None) -> str:
            """Forward the next household's derived seed instead of the original call's ``None``."""
            del random_seed
            desired_seed = next(seed_iterator)
            return cast(
                str,
                active_execute(calculation_index=calculation_index, household=household, random_seed=desired_seed),
            )

        with temporary_execute_override(self, execute_with_seed):
            return original_calculate_multiple(self, households)

    def minute_profiles_from_the_generator(self: Any, household_config: Any) -> List[Any]:
        """Compute one configuration's profiles with its request configuration visible to the local seed logic."""
        sentinel = object()
        previous_config = self.__dict__.get("_local_lpg_current_request_config", sentinel)
        setattr(self, "_local_lpg_current_request_config", household_config)
        try:
            return cast(List[Any], original_generator(self, household_config))
        finally:
            if previous_config is sentinel:
                del self._local_lpg_current_request_config
            else:
                setattr(self, "_local_lpg_current_request_config", previous_config)

    def minute_profile_cache_entries_of_households(self: Any) -> Any:
        """Add each local split request's transient seed to its configuration and recompute its cache entry."""
        entries, configs = original_cache_entries(self)
        households = self.utsp_config.household
        if (
            self.utsp_config.data_acquisition_mode == local_mode
            and isinstance(households, list)
            and self.utsp_config.guid == ""
        ):
            guid_list = (
                self.vary_guids_for_lpg_utsp_requests_if_config_household_is_a_list_and_contains_duplicated_household_types()
            )
            local_random_seeds = local_lpg_random_seeds_of_households(households, guid_list)
            for config, seed in zip(configs, local_random_seeds):
                setattr(config, "_local_lpg_random_seed", seed)
            entries = [
                utils.get_cache_entry(
                    component_key=self.config.component_id.name,
                    key_material=self.minute_profile_key_material(config, self.my_simulation_parameters),
                    my_simulation_parameters=self.my_simulation_parameters,
                )
                for config in configs
            ]
        return entries, configs

    def minute_profile_key_material(cls: Type[Any], household_config: Any, parameters: Any) -> str:
        """Return the original key material with a local duplicate's derived seed appended when one applies."""
        material = cast(str, original_key_material(cls, household_config, parameters))
        if household_config.data_acquisition_mode != local_mode:
            return material
        local_seed: Optional[int] = getattr(household_config, "_local_lpg_random_seed", None)
        if local_seed is not None:
            return material + f":local_lpg_random_seed={local_seed}"
        households = household_config.household
        if isinstance(households, list):
            random_seeds = local_lpg_random_seeds_of_households(households, [household_config.guid] * len(households))
            if any(seed is not None for seed in random_seeds):
                return material + ":local_lpg_random_seeds=" + ",".join(str(seed) for seed in random_seeds)
        return material

    setattr(cls, "LOCAL_LPG_SEED_HASH_BYTES", LOCAL_LPG_SEED_HASH_BYTES)
    setattr(cls, "LOCAL_LPG_SEED_MASK", LOCAL_LPG_SEED_MASK)
    setattr(cls, "seed_of", staticmethod(seed_of))
    setattr(cls, "local_lpg_random_seeds_of_households", staticmethod(local_lpg_random_seeds_of_households))
    setattr(cls, "get_profiles_from_local_lpg", get_profiles_from_local_lpg)
    setattr(cls, "calculate_one_lpg_request", calculate_one_lpg_request)
    setattr(cls, "calculate_multiple_lpg_request", calculate_multiple_lpg_request)
    setattr(cls, "minute_profiles_from_the_generator", minute_profiles_from_the_generator)
    setattr(cls, "minute_profile_cache_entries_of_households", minute_profile_cache_entries_of_households)
    setattr(cls, "minute_profile_key_material", classmethod(minute_profile_key_material))
    setattr(cls, "_local_lpg_duplicate_seeding_installed", True)

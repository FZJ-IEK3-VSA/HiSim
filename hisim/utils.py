""" Contains various utility functions and utility classes. """

import gc
import inspect
import json
import os
from functools import lru_cache
from functools import reduce as freduce
from functools import wraps
from timeit import default_timer as timer
from collections.abc import Iterator, MutableMapping
from typing import Any, ClassVar, Dict, List, Optional, Tuple
import copy

import psutil

from hisim import log
from hisim.cache_paths import (
    CACHE_DIRECTORIES_ENVIRONMENT_VARIABLE,
    DefaultCacheDirectoryError,
    default_cache_directory,
    parse_cache_directories,
)
from hisim.caching import CacheClient, CacheEntry
from hisim.simulationparameters import CacheLocations, SimulationParameters

__authors__ = "Noah Pflugradt, Vitor Hugo Bellotto Zago"
__copyright__ = "Copyright 2021-2022, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


def get_input_directory() -> str:
    """Gets the absolute path to the inputs directory.

    Returns:
        str: absolute path to the ``inputs`` subdirectory.
    """
    return os.path.join(hisim_abs_path, "inputs")


# Retrieves hisim directory absolute path
hisim_abs_path = os.path.dirname(os.path.abspath(inspect.getfile(inspect.currentframe())))  # type: ignore
hisim_inputs = os.path.join(hisim_abs_path, "inputs")
hisim_results = os.path.join(hisim_abs_path, "results")
hisim_postprocessing_img = os.path.join(hisim_abs_path, "postprocessing", "report")  # noqa


class _LazyCachePathDictionary(MutableMapping[str, Any]):
    """The shipped-path mapping, resolving the two cache entries lazily.

    The cache entries are looked up only when a caller accesses them, so importing ``hisim.utils``
    from an installed package without a checkout still succeeds; the refusal naming
    ``HISIM_CACHE_DIRECTORIES`` happens only when the default cache is actually asked for. The
    mapping implements the full mapping protocol, including the two lazy keys, so iteration,
    ``len``, ``keys``, ``items``, ``values`` and ``copy`` agree with membership.
    """

    CACHE_KEYS: ClassVar[Tuple[str, ...]] = ("cache_dir", "cache_indices")

    def __init__(self, values: Dict[str, Any]) -> None:
        """Store the eagerly known shipped paths; the cache entries stay lazy."""
        self._values: Dict[str, Any] = dict(values)

    @staticmethod
    def _cache_directory() -> str:
        """Return the first configured cache directory, else the checkout default."""
        configured_value = os.environ.get(CACHE_DIRECTORIES_ENVIRONMENT_VARIABLE, "").strip() or None
        configured = parse_cache_directories(configured_value)
        if configured:
            return configured[0]
        return default_cache_directory()

    def __getitem__(self, key: str) -> Any:
        """Resolve a stored path, or the lazy cache directory entries on access."""
        if key in self._values:
            return self._values[key]
        if key == "cache_dir":
            return self._cache_directory()
        if key == "cache_indices":
            return os.path.join(self._cache_directory(), "cache_indices.json")
        raise KeyError(key)

    def __setitem__(self, key: str, value: Any) -> None:
        """Store an override, as a monkeypatch of one shipped path does."""
        self._values[key] = value

    def __delitem__(self, key: str) -> None:
        """Delete a stored override."""
        del self._values[key]

    def __iter__(self) -> Iterator[str]:
        """Yield every key, including the lazy cache entries."""
        yield from self._values
        for key in self.CACHE_KEYS:
            if key not in self._values:
                yield key

    def __len__(self) -> int:
        """Return the number of stored paths plus the lazy cache entries."""
        return len(self._values) + sum(1 for key in self.CACHE_KEYS if key not in self._values)

    def __contains__(self, key: object) -> bool:
        """Report membership without resolving a lazy entry."""
        return key in self._values or key in self.CACHE_KEYS

    def get(self, key: str, default: Any = None) -> Any:
        """Look a key up, returning *default* when it is missing or its default cache is unavailable."""
        try:
            return self[key]
        except (KeyError, DefaultCacheDirectoryError):
            return default

    def copy(self) -> Dict[str, Any]:
        """Return a plain dict copy with every entry resolved."""
        return {key: self[key] for key in self}


_SHIPPED_PATHS: Dict[str, Any] = {
    "inputs": hisim_inputs,
    "cfg": os.path.join(hisim_abs_path, "inputs", "cfg.json"),
    "utsp_results": hisim_results,
    "housing": os.path.join(hisim_inputs, "housing", "data_processed", "episcope-tabula.csv"),
    "housing_reference_temperatures": os.path.join(
        hisim_inputs,
        "housing",
        "data_processed",
        "heating_reference_temperature_per_location.csv",
    ),
    "heater_efficiencies": os.path.join(
        hisim_inputs,
        "housing",
        "data_processed",
        "heater_efficiencies.csv",
    ),
    "fuel_costs": os.path.join(hisim_inputs, "costs_and_emissions", "why_project", "emission_factors_and_costs_fuels.csv"),
    "component_costs": os.path.join(hisim_inputs, "costs_and_emissions", "why_project", "emission_factors_and_costs_devices.csv"),
    "occupancy_scaling_factors_per_country": os.path.join(
        hisim_inputs, "loadprofiles", "WHY_reference_data", "scaling_factors_demand.csv"
    ),
    "occupancy": {
        "CHR01 Couple both at Work": {
            "number_of_residents": [
                os.path.join(
                    hisim_inputs,
                    "loadprofiles",
                    "predefined_lpg_household_chr01",
                    "data_processed",
                    "BodilyActivityLevel.High.HH1.json",
                ),
                os.path.join(
                    hisim_inputs,
                    "loadprofiles",
                    "predefined_lpg_household_chr01",
                    "data_processed",
                    "BodilyActivityLevel.Low.HH1.json",
                ),
            ],
            "electricity_consumption": os.path.join(
                hisim_inputs,
                "loadprofiles",
                "predefined_lpg_household_chr01",
                "data_processed",
                "SumProfiles.HH1.Electricity.csv",
            ),
            "electricity_consumption_without_washing_machine_and_dishwasher": os.path.join(
                hisim_inputs,
                "loadprofiles",
                "predefined_lpg_household_chr01",
                "data_processed",
                "SumProfiles.NoFlex.HH1.Electricity.csv",
            ),
            "heating_by_devices": os.path.join(
                hisim_inputs,
                "loadprofiles",
                "predefined_lpg_household_chr01",
                "data_processed",
                "SumProfiles.HH1.Inner Device Heat Gains.csv",
            ),
            "water_consumption": os.path.join(
                hisim_inputs,
                "loadprofiles",
                "predefined_lpg_household_chr01",
                "data_processed",
                "SumProfiles.HH1.Warm Water.csv",
            ),
        },
        "AVG": {
            "number_of_residents": [
                os.path.join(
                    hisim_inputs,
                    "loadprofiles",
                    "WHY_reference_data",
                    "BodilyActivityLevel.High.HH1.json",
                ),
                os.path.join(
                    hisim_inputs,
                    "loadprofiles",
                    "WHY_reference_data",
                    "BodilyActivityLevel.Low.HH1.json",
                ),
            ],
            "electricity_consumption": os.path.join(
                hisim_inputs,
                "loadprofiles",
                "WHY_reference_data",
                "AVG.csv",
            ),
            "water_consumption": os.path.join(
                hisim_inputs,
                "loadprofiles",
                "WHY_reference_data",
                "WarmWater.csv",
            ),
        },
    },
    "photovoltaic": {
        "sandia_modules_new": os.path.join(hisim_inputs, "photovoltaic", "data_processed", "sandia_modules_new.csv"),
        "sandia_modules": os.path.join(hisim_inputs, "photovoltaic", "data_processed", "sandia_modules.csv"),
        "sandia_inverters": os.path.join(hisim_inputs, "photovoltaic", "data_processed", "sandia_inverters.csv"),
        "cec_modules": os.path.join(hisim_inputs, "photovoltaic", "data_processed", "cec_modules.csv"),
        "cec_inverters": os.path.join(hisim_inputs, "photovoltaic", "data_processed", "cec_inverters.csv"),
    },
    "chp_system": os.path.join(hisim_inputs, "chp_system"),
    "smart_appliances": os.path.join(hisim_inputs, "smart_devices", "data_processed", "smart_devices.json"),
    "frank_data": os.path.join(
        hisim_inputs,
        "loadprofiles",
        "electrical-spaceheating-warmwater-photovoltaic_1-household",
        "data_raw",
        "VDI 4655",
    ),
    "report": os.path.join(hisim_abs_path, "results", "report.pdf"),
    "advanced_battery": {
        "parameter": os.path.join(hisim_abs_path, "inputs", "advanced_battery", "parameter", "PerModPAR.xlsx"),
        "reference_case": os.path.join(
            hisim_abs_path,
            "inputs",
            "advanced_battery",
            "reference_case",
            "ref_case_data.npz",
        ),
        "siemens_junelight": os.path.join(hisim_abs_path, "inputs", "advanced_battery", "Siemens_Junelight.npy"),
    },
    "LoadProfileGenerator_export_directory": os.path.join(os.path.join("D:", os.sep, "Work")),
    "bat_parameter": os.path.join(hisim_abs_path, "inputs", "advanced_battery", "Siemens_Junelight.npy"),
    "price_signal": {
        "PricePurchase": os.path.join(hisim_inputs, "price_signal", "PricePurchase.csv"),
        "FeedInTarrif": os.path.join(hisim_inputs, "price_signal", "FeedInTarrif.csv"),
    },
}
HISIMPATH: MutableMapping[str, Any] = _LazyCachePathDictionary(_SHIPPED_PATHS)  # pylint: disable=invalid-name


@lru_cache(maxsize=1)
def _load_smart_appliances_file() -> Dict[str, Any]:
    """Read and parse the smart-appliances JSON database once per process.

    The smart-devices file (``HISIMPATH["smart_appliances"]``) is static for the
    lifetime of a process, so the parsed dict is memoized to avoid repeated file
    I/O and JSON parsing across the many component initializations in a
    parametric study. The cache is never invalidated: if the underlying file
    changes on disk during a process, callers must explicitly call
    ``cache_clear()`` to pick up the new contents.

    Returns:
        The full JSON-decoded smart-appliances database keyed by appliance name.

    Raises:
        FileNotFoundError: if the smart-appliances file is missing.
        json.JSONDecodeError: if the file is not valid JSON.
        ValueError: if the decoded JSON is not a JSON object (dict) keyed by
            appliance name.
    """
    with open(HISIMPATH["smart_appliances"], encoding="utf-8") as filestream:
        data = json.load(filestream)
    # Validate the structure immediately so a malformed file fails loudly at the
    # source instead of surfacing as a confusing TypeError on the first lookup.
    # Caching an unvalidated structure would also hide the error behind the cache.
    if not isinstance(data, dict):
        raise ValueError(
            "Smart-appliances database at "
            f"{HISIMPATH['smart_appliances']} must be a JSON object keyed by "
            f"appliance name, got {type(data).__name__} instead."
        )
    return data


def load_smart_appliance(name: str) -> Any:  # noqa
    """Load a single smart appliance entry by name.

    The smart-devices database is parsed once per process (see
    :func:`_load_smart_appliances_file`); only the dict lookup runs per call.
    A deep copy of the looked-up entry is returned so every caller receives an
    independent object and cannot mutate the shared cache — preserving
    reproducible results across the repeated component initializations of a
    parametric study. The file read and full-file JSON parse (the expensive
    part) still happen only once; deep-copying a single appliance entry is
    comparatively cheap.

    Args:
        name: appliance entry name to look up in the smart-devices JSON.

    Returns:
        A deep copy of the JSON-decoded data for the requested appliance.

    Raises:
        KeyError: if ``name`` is not a key in the file.
    """
    return copy.deepcopy(_load_smart_appliances_file()[name])


def get_cache_entry(
    component_key: str,
    key_material: str,
    my_simulation_parameters: SimulationParameters,
    cache_dir_path: Optional[str] = None,
) -> CacheEntry:
    """Return the cache entry named after ``key_material``: where it is or will be, and whether a valid one exists.

    The entry's filename is ``<component_key>_<sha256 of key_material>.cache``; the lookup itself -- filename,
    validation of an existing entry against its ``.meta`` file -- is :meth:`hisim.caching.CacheClient.lookup_across`.
    This function decides which directories are read. For example, a run whose parameters list no cache
    directories and with no ``HISIM_CACHE_DIRECTORIES`` set reads and writes its ``cache_dir_path``
    (the checkout-root ``.hisim-cache`` by default, or a configured directory; an installed HiSim
    without a checkout refuses naming ``HISIM_CACHE_DIRECTORIES``).

    The locations are the ``cache_dir_path`` argument when it is given, else
    ``my_simulation_parameters.cache_locations()`` -- the parameters' own list, else the list in
    ``HISIM_CACHE_DIRECTORIES``, else the single ``cache_dir_path``, read in order and written to the first
    writable directory (hisim-renovisor-translator-epc.22). The argument wins over the environment so that a
    test pointing at its own directory keeps working on a machine where the variable is set.

    Args:
        component_key: filename prefix, today the component's instance name.
        key_material: the string that identifies what produced the entry; its hash names the file, and
            :meth:`hisim.caching.CacheEntry.writing` records it beside the entry.
        my_simulation_parameters: provides the default cache locations.
        cache_dir_path: optional directory override; see the order above.

    Returns:
        CacheEntry: the entry, with ``exists`` True only for a validated hit. Write it through
            :meth:`hisim.caching.CacheEntry.writing`, never to its path directly.
    """
    client = CacheClient.from_environment()
    # The explicit argument outranks the parameter list and the environment, which are then not
    # consulted. A test pointing at its own directory keeps working on a machine where
    # HISIM_CACHE_DIRECTORIES is set.
    locations = CacheLocations([cache_dir_path]) if cache_dir_path is not None else my_simulation_parameters.cache_locations()
    return client.lookup_across(component_key, key_material, locations)


def load_export_load_profile_generator(target: str) -> Dict[str, List[str]]:  # noqa
    """Returns the paths for the SQL exported files from the Load Profile Generator.

    Args:
        target: subdirectory name within the LPG export directory.

    Returns:
        Dict[str, List[str]]: mapping of output types to SQL file paths.

    Raises:
        ValueError: if the target directory does not exist.
    """
    targetpath = os.path.join(HISIMPATH["LoadProfileGenerator_export_directory"], target)
    if os.path.exists(targetpath):
        lpg_export_path = {
            "electric_vehicle": [
                os.path.join(targetpath, "Results.HH1.sqlite"),
                os.path.join(targetpath, "Results.General.sqlite"),
            ]
        }
        return lpg_export_path
    raise ValueError("Target export from Load Profile Generator does not exist")


def measure_execution_time(my_function):  # noqa
    """Utility function that works as decorator for measuring execution time.

    Args:
        my_function: function to wrap.

    Returns:
        wrapped callable.
    """

    @wraps(my_function)
    def function_wrapper_for_measuring_execution_time(*args, **kwargs):
        """Inner function for the time measuring utility decorator."""
        start = timer()
        result = my_function(*args, **kwargs)
        end = timer()
        diff_in_s = end - start
        log.profile(
            "Executing " + my_function.__module__ + "." + my_function.__name__ + " took " + f"{diff_in_s:1.2f}" + " seconds"
        )
        return result

    return function_wrapper_for_measuring_execution_time


def measure_memory_leak(my_function):  # noqa
    """Decorator that measures RSS memory delta before/after a call.

    Logs the difference in MB via ``log.trace``. Intended for profiling
    memory growth during simulation steps.

    Args:
        my_function: function to wrap.

    Returns:
        wrapped callable.
    """

    @wraps(my_function)
    def function_wrapper_for_measuring_memory_leak(*args, **kwargs):
        """Inner function for the memory leak measuring utility decorator."""
        process = psutil.Process(os.getpid())
        rss_by_psutil_start = process.memory_info().rss / (1024 * 1024)
        result = my_function(*args, **kwargs)
        rss_by_psutil_end = process.memory_info().rss / (1024 * 1024)
        gc.collect()
        diff = rss_by_psutil_end - rss_by_psutil_start
        log.trace(
            "Executing " + my_function.__module__ + "." + my_function.__name__ + " leaked " + f"{diff:1.2f}" + " MB"
        )
        return result

    return function_wrapper_for_measuring_memory_leak


def measure_memory_leak_with_error(my_function):  # noqa
    """Decorator that measures RSS memory delta and raises if it exceeds 100 MB.

    Logs the difference in MB via ``log.information`` and raises
    ``ValueError`` when the leaked memory surpasses 100 MB.

    Args:
        my_function: function to wrap.

    Returns:
        wrapped callable.

    Raises:
        ValueError: if the measured RSS memory delta exceeds 100 MB.
    """

    @wraps(my_function)
    def function_wrapper_for_measuring_memory_leak(*args, **kwargs):
        """Inner function for the memory leak measuring utility decorator."""
        process = psutil.Process(os.getpid())
        rss_by_psutil_start = process.memory_info().rss / (1024 * 1024)
        result = my_function(*args, **kwargs)
        rss_by_psutil_end = process.memory_info().rss / (1024 * 1024)
        gc.collect()
        diff = rss_by_psutil_end - rss_by_psutil_start
        log.information(
            "Executing " + my_function.__module__ + "." + my_function.__name__ + " leaked " + f"{diff:1.2f}" + " MB"
        )
        if diff > 100:
            raise ValueError("Lost over 100MB of memory during the function call")
        return result

    return function_wrapper_for_measuring_memory_leak


def deprecated(message):
    """Decorator for marking a function as deprecated.

    Args:
        message: deprecation notice shown in the warning.

    Returns:
        A decorator factory: calling it with a function returns the wrapped
        function that emits the deprecation warning before delegating.
    """

    def deprecated_decorator(func):
        """Decorator."""

        def deprecated_func(*args, **kwargs):
            """Core function."""
            log.warning(f"{func.__name__} is a deprecated function. {message}")
            return func(*args, **kwargs)

        return deprecated_func

    return deprecated_decorator


def rsetattr(obj, attr, val):
    """Recursive setattr for multi level attributes like `obj.attribute.subattribute`.

    Args:
        obj: object whose nested attribute should be set.
        attr: dotted attribute path such as ``attribute.subattribute``.
        val: value to assign to the final attribute.

    Returns:
        None (the return value of ``setattr``).
    """
    pre, _, post = attr.rpartition(".")
    return setattr(rgetattr(obj, pre) if pre else obj, post, val)


def rgetattr(obj, attr, *args):
    """Recursive getattr for multi level attributes like `obj.attribute.subattribute`.

    Args:
        obj: object whose nested attribute should be retrieved.
        attr: dotted attribute path such as ``attribute.subattribute``.
        *args: optional default value forwarded to ``getattr`` when the
            attribute is missing.

    Returns:
        The value of the nested attribute, or the default from ``*args``.
    """

    def _getattr(obj, attr):
        return getattr(obj, attr, *args)

    return freduce(_getattr, [obj] + attr.split("."))


def rhasattr(obj, attr):
    """Recursive hasattr for multi level attributes like `obj.attribute.subattribute`.

    Args:
        obj: object whose nested attribute should be checked.
        attr: dotted attribute path such as ``attribute.subattribute``.

    Returns:
        bool: ``True`` if the nested attribute exists, ``False`` otherwise.
    """
    pre, _, post = attr.rpartition(".")
    return hasattr(rgetattr(obj, pre) if pre else obj, post)


def set_attributes_of_dataclass_from_dict(dataclass_, dict_, nested=None):
    """Set values in a Dataclass from a dictionary.

    Args:
        dataclass_: dataclass instance to update.
        dict_: dictionary whose keys map to attributes; nested dicts traverse nested attributes.
        nested: internal recursion accumulator; callers omit.

    Raises:
        AttributeError: if a key has no matching attribute.
    """
    for key, value in dict_.items():
        if nested:
            path_list = nested + [key]
        else:
            path_list = [key]
        if isinstance(value, dict):
            set_attributes_of_dataclass_from_dict(dataclass_, value, path_list)
        else:
            attribute = ".".join(path_list)
            if rhasattr(dataclass_, attribute):
                rsetattr(dataclass_, attribute, value)
            else:
                raise AttributeError(
                    f"""Attribute `{attribute}` from JSON cannot be found
                    in `{dataclass_.__class__.__name__}`."""
                )

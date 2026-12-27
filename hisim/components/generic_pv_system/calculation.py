"""Produces the AC power ratio series that :mod:`hisim.components.generic_pv_system` simulates from.

What this module produces is one artifact: the AC power of the array divided by its peak power, one
value per simulated timestep, computed in a single vectorized pvlib run over the whole simulation
period; beside it the DC power of the modules after the system losses divided by the same peak power, the
power the inverter receives; and the solar power on the modules divided by the same peak power, which the component
publishes as the sun's input to the array's energy balance (complete Sankey spec, Q-D). All three come
from one plane-of-array irradiance: :func:`produce_pv_series` computes it once
(:func:`calculate_irradiance`), hands it to the performance model (:func:`simulate_cec` or
:func:`simulate_sandia`) for the DC and the AC power, and multiplies it by the module area for the solar
power. The system losses (dirt, shade, cables, faults) come off the DC power before the inverter converts or
limits it (:func:`dc_and_ac_power_ratios`). The component splits the array's loss with the three: the sun minus
the DC power is lost in the modules and to the system losses, the DC minus the AC power in the inverter. It is
the second producer under
``roadmap/cache_service_spec.md`` (§3, §12), after the weather series it consumes, which is why it is a
module of its own inside the component's package rather than a section of the component.

**The Merkle reference.** The PV series is a function of the weather series, and the spec's answer to
that (§3.1, "Upstream artifacts as references, not payloads") is a reference rather than a copy: the DTO
carries :attr:`PvSeriesInputs.weather_artifact_key` -- the digest of the key the weather series is filed
under, published by :class:`hisim.components.weather.Weather` -- as key material, and the eight series
themselves as a payload field that is excluded from hashing. The keys therefore chain: an edit to
the weather's producer, to a weather data file, or to the location moves the weather key, which moves
this key with it, without this module knowing anything about how the weather is computed. That is what
#628 was missing, where a corrected direct normal irradiance changed nothing in CI because the caches
were keyed on configuration JSON, which says nothing about the code that produced the numbers.

**The DTO contract.** :func:`produce_pv_series` takes exactly one argument, the frozen
:class:`PvSeriesInputs`, and is a pure function of it: everything the calculation depends on is a field
and nothing else is. The module and inverter databases are identified by the hash of their contents
rather than by their paths, so editing a bundled database changes the key and moving a checkout does not;
the paths travel as payload fields beside the hashes (spec §3.1, "Input data files by content hash"). The
array's peak power, the share of the rooftop potential it was sized with, its display and
identity fields are not fields here: the series is a *ratio*, which the component multiplies by the peak
power in ``i_simulate``, so repricing a fuel or renaming a component no longer invalidates a physics
result.

**The layering rule.** This module may import numpy, pandas, pvlib and plain values; it may not import
the component base class or the simulator (:class:`hisim.caching.keys.ProducerLayering`
checks it, and ``tests/test_pv_series_producer.py`` runs the check). Two reasons: the producer stays
callable without a running HiSim, so the prewarm CLI of the spec can fill the cache without simulating;
and every module in the closure is hashed into the key, so importing a frequently edited registry like
``loadtypes`` would throw the PV cache away on every enum addition. Anything a calculation needs from the
component's world is passed as a plain value through the DTO instead -- which is why
:class:`PVLibModuleAndInverterEnum` lives here rather than in ``config.py`` (whose ``hisim.config`` import
reaches the component machinery), and why the component, not this module, resolves a database enum to a
path under ``hisim/inputs``.

**The inverter.** The rooftop preset names the generic PVWatts inverter (:class:`GenericInverter`), not a
database row: pvlib's PVWatts V5 model (:func:`pvwatts_ac_power_ratios`) on the *array's* DC power, sized at
a fixed DC/AC ratio (:class:`PvWattsInverter`). The model's output divided by the array's peak power is the
same for every array size, so the series stays a ratio, arrays of all sizes share one cache entry, and the
yield per kWp does not step with the array size as a catalogue choice of inverters would (owner decision of
2026-12-14 on PR #1378). A configuration that names one database row instead names a microinverter, one per
module -- for example the Sandia setup of ``air_conditioned_house`` -- and keeps the per-module Sandia
inverter model; a row far larger than one module is refused
(:func:`refuse_a_named_row_larger_than_a_microinverter`).
"""

import hashlib
import os
from dataclasses import dataclass, field
from enum import Enum, unique
from typing import Any, BinaryIO, ClassVar, Dict, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd
import pvlib

from hisim.caching.keys import KeyMaterial

__authors__ = "Vitor Hugo Bellotto Zago, Kristina Dabrock"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt", "Kristina Dabrock"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Kristina Dabrock"
__email__ = "k.dabrock@fz-juelich.de"
__status__ = "development"

"""
The functions in this module are to some degree based on the tsib project:

[tsib-kotzur]:
Kotzur, Leander, Detlef Stolten, and Hermann-Josef Wagner.
Future grid load of the residential building sector. No. RWTH-2018-231872.
Lehrstuhl für Brennstoffzellen (FZ Jülich), 2019.
ID: http://hdl.handle.net/2128/21115
    http://nbn-resolving.org/resolver?verb=redirect&identifier=urn:nbn:de:0001-2019020614

The implementation of the tsib project can be found under the following
repository: https://github.com/FZJ-IEK3-VSA/tsib

The CEC module and inverter database was downloaded from:
https://github.com/NREL/SAM/tree/patch/deploy/libraries
"""

#: The name this producer files its artifact under: the ``{component}`` half of the cache key and the
#: prefix of the entry's filename. It names the calculation, not the component instance, so two
#: differently named PV components with the same geometry and weather share one entry. The binary
#: ``.npy`` serialization (:func:`serialize_pv_series` / :func:`deserialize_pv_series`) lives in this
#: producer module, so ``CacheKey.for_producer`` hashes it into the code fingerprint automatically:
#: retired CSV entries filed before this codec landed have a different key and cannot be read back
#: as binary data, and any future byte-format edit invalidates old entries without manual versioning.
ARTIFACT_KIND: str = "pv_series"


@unique
class PvSeriesColumn(str, Enum):
    """The columns of the produced frame and of its binary cache entry; one row per simulated timestep.

    ``AC_POWER_RATIO`` is the AC power of the array divided by its peak power. ``DC_POWER_RATIO`` is the DC power
    of the modules at their maximum power point less the system losses, the power the inverter receives, divided by
    the same peak power; without an inverter (``integrate_inverter`` false) it equals the AC power ratio. ``SOLAR_POWER_ON_MODULES_RATIO``
    is the solar power on the modules, the global plane-of-array irradiance times the modules' area, divided by the
    same peak power (W per W peak). For example, 1000 W/m² on a 1.98 m² module of 435.16 W peak gives 4.55: the
    sun brings 4.55 W for every watt peak of the array. The component multiplies all three by the array's peak
    power.
    """

    AC_POWER_RATIO = "output_power"
    DC_POWER_RATIO = "dc_power_ratio"
    SOLAR_POWER_ON_MODULES_RATIO = "solar_power_on_modules_ratio"


#: NumPy dtype kinds allowed in cached PV series columns (float, signed int, unsigned int).
#: Rejects object, bool, datetime64, timedelta64, string and void dtypes on both write and read.
_NUMERIC_DTYPE_KINDS: Tuple[str, ...] = ("f", "i", "u")


def _validate_pv_series_records(records: np.ndarray, context: str) -> None:
    """Validate that a structured NumPy array carries the exact PV columns with numeric dtypes.

    Args:
        records: Structured array about to be written or just loaded from a binary cache entry.
        context: File path or description quoted in error messages.

    Raises:
        ValueError: If column names/order do not match :class:`PvSeriesColumn` or any field dtype
            is not a numeric float/integer kind.
    """
    expected_columns = tuple(column.value for column in PvSeriesColumn)
    found_columns = records.dtype.names
    if found_columns != expected_columns:
        raise ValueError(
            f"The PV cache entry {context!r} holds the columns {found_columns!r}, expected {expected_columns!r}. "
            "Only a structured array of the three PV series can be cached."
        )
    fields = records.dtype.fields
    assert fields is not None
    bad_dtypes = [
        (name, fields[name][0]) for name in expected_columns if fields[name][0].kind not in _NUMERIC_DTYPE_KINDS
    ]
    if bad_dtypes:
        raise ValueError(
            f"The PV cache entry {context!r} has non-numeric column dtypes {bad_dtypes!r}; "
            "only float/integer numeric columns can be cached without pickle."
        )


def validate_pv_series_frame(pv_series: pd.DataFrame, context: str = "pv_series") -> np.ndarray:
    """Convert a PV series DataFrame into a validated structured NumPy array ready for binary caching.

    Args:
        pv_series: The produced frame, one row per timestep and the columns of :class:`PvSeriesColumn`.
        context: File path or description quoted in error messages.

    Returns:
        Structured NumPy array with exact column names, order and numeric dtypes.

    Raises:
        ValueError: If columns/order do not match :class:`PvSeriesColumn` or any column is non-numeric.
    """
    expected_columns = tuple(column.value for column in PvSeriesColumn)
    found_columns = tuple(pv_series.columns)
    if found_columns != expected_columns:
        raise ValueError(
            f"The PV series for {context!r} has columns {found_columns!r}, expected {expected_columns!r}."
        )
    records: np.ndarray = np.asarray(pv_series.to_records(index=False))
    _validate_pv_series_records(records, context)
    return records


def serialize_pv_series(pv_series: pd.DataFrame, stream: BinaryIO, context: str = "<stream>") -> None:
    """Write the three PV ratio series into a binary stream as one structured ``.npy`` array.

    Args:
        pv_series: The produced frame, one row per timestep and the columns of :class:`PvSeriesColumn`.
        stream: Writable binary stream (owned by the caller).
        context: File path or description quoted in error messages.

    Raises:
        ValueError: If columns/order do not match :class:`PvSeriesColumn` or any column is non-numeric.
    """
    records = validate_pv_series_frame(pv_series, context=context)
    np.lib.format.write_array(stream, records, allow_pickle=False)


def deserialize_pv_series(stream: BinaryIO, source: str = "<stream>") -> pd.DataFrame:
    """Read the three PV ratio series from a binary ``.npy`` stream with ``allow_pickle=False``.

    Args:
        stream: Readable binary stream (owned by the caller).
        source: File path or description quoted in error messages.

    Returns:
        DataFrame with exact column names, order, dtypes and float64 bit patterns.

    Raises:
        ValueError: If the stream is corrupt, empty, not an ``ndarray`` (e.g. ``.npz``), CSV text,
            or does not carry the exact numeric :class:`PvSeriesColumn` schema.
    """
    try:
        loaded = np.load(stream, allow_pickle=False)
    except (ValueError, EOFError, OSError) as err:
        raise ValueError(
            f"The PV cache entry {source!r} is not a valid binary NumPy PV series: {err}"
        ) from err
    if not isinstance(loaded, np.ndarray):
        if hasattr(loaded, "close"):
            loaded.close()
        raise ValueError(
            f"The PV cache entry {source!r} holds {type(loaded).__name__}, expected a single structured NumPy array."
        )
    _validate_pv_series_records(loaded, source)
    return pd.DataFrame.from_records(loaded)


class ArrayPowerRatios(NamedTuple):
    """The DC and the AC power of the array per timestep, each divided by the module's peak power.

    What a performance model (:func:`simulate_cec`, :func:`simulate_sandia`) returns. The DC power is the modules'
    output at their maximum power point less the system losses, the AC power what the inverter makes of it. For
    example, at noon of a clear June day the default rooftop array, which loses 14 % to dirt, shade, cables and faults,
    gives about 0.77 W DC and 0.75 W AC per watt peak; at dawn, when the DC power is below a named microinverter's
    start-up power, the AC power is its small negative standby draw. Both arrays are NaN-free.
    """

    #: The DC power ratio per timestep, 0.0 where pvlib gives NaN (at night).
    dc_power_ratios: np.ndarray
    #: The AC power ratio per timestep, 0.0 where pvlib gives NaN (at night).
    ac_power_ratios: np.ndarray


#: What one weather series may arrive as: the component reads lists out of the repository, a caller
#: without a simulation (the prewarm CLI, a test) has arrays. Both are turned into float64 arrays by
#: :meth:`PvWeatherSeries.of`, so the calculation sees exactly one of the two.
SeriesLike = Union[Sequence[float], np.ndarray]

#: The cell-temperature model parameters each performance model runs with: PVsyst for the CEC single
#: diode, SAPM for the Sandia model, each with the mounting preset this calculation has always used.
#: They are paired with their model rather than chosen by the module database, because the database is
#: what picks the model in the first place -- so the two can no longer drift apart, and the keyword
#: arguments at each call site match the function they are passed to.
PVSYST_CELL_PARAMETERS: Mapping[str, float] = pvlib.temperature.TEMPERATURE_MODEL_PARAMETERS["pvsyst"][
    "freestanding"
]
SAPM_CELL_PARAMETERS: Mapping[str, float] = pvlib.temperature.TEMPERATURE_MODEL_PARAMETERS["sapm"][
    "open_rack_glass_glass"
]

#: Reflection coefficient of the ground around the array. Not a configuration field: it has always been
#: the pvlib default of this calculation, and it is part of the producer's source, hence of its
#: fingerprint. Making it configurable is a wire-format change and belongs in its own commit.
ALBEDO: float = 0.2


@unique
class GenericInverter(str, Enum):
    """An inverter model that needs no database row, selected by writing its value into ``inverter_name``.

    The value is deliberately not a row name of any inverter database. The rooftop preset names
    :attr:`PVWATTS`: the array's whole DC power goes through one generic inverter
    (:func:`pvwatts_ac_power_ratios`), sized from the array's peak power at :attr:`PvWattsInverter.DC_AC_RATIO`.
    """

    PVWATTS = "Generic PVWatts V5 inverter"


class PvWattsInverter:
    """The parameters of the generic PVWatts V5 inverter, with their sources.

    The curve and the sizing come from A. P. Dobos, "PVWatts Version 5 Manual", NREL, Technical Report
    NREL/TP-6A20-62641, 2014. Section 12 (p. 11): the efficiency curve was fitted to the CEC data of the most
    typical inverter built since 2010; "The reference inverter efficiency ηref from the CEC data for the actual
    most typical inverter is 0.9637 (Pac0/Pdc0), and AC nameplate rating Pac0 is determined from the DC rating of
    the system and the DC-to-AC ratio." Eqn. 10 scales that curve to the nominal efficiency ηnom and sets the
    inverter's DC input limit Pdc0 = Pac0 / ηnom. Table 2 (p. 3) lists the default "DC/AC ratio 1.1", and p. 4
    gives the example "For a 4 kW DC system, this would result in a 3.63 kW AC inverter rating." pvlib's
    ``pvlib.inverter.pvwatts`` implements Eqn. 10 and has the manual's ηref as its default.

    The nominal efficiency is not the manual's default of 0.96 (p. 11; Table 2, "Inverter efficiency 96 %"),
    which dates from 2014 and is conservative. It is 0.968, the median of ``Paco / Pdco`` (rated AC over rated
    DC power) over the 936 rows of the bundled CEC inverter file
    ``hisim/inputs/photovoltaic/data_processed/cec_inverters.csv`` with 3 kW <= ``Paco`` <= 30 kW, the sizes
    of household inverters (median 0.96798, quartiles 0.9626 and 0.9723; owner decision of 2026-12-14 on PR
    #1378). It is a constant, not computed at runtime; ``tests/test_pv_series_producer.py`` recomputes it.

    The model has no standby or night-time consumption: its AC power is 0 whenever the DC power is (Eqn. 11),
    and pvlib also clamps the slightly negative efficiency of a DC load below 0.6 % of Pdc0 to 0 W.
    """

    #: ηnom, the nominal efficiency; also the ratio of the AC rating to the DC input limit.
    NOMINAL_EFFICIENCY: ClassVar[float] = 0.968
    #: ηref, the reference efficiency of the typical CEC inverter the curve was fitted to.
    REFERENCE_EFFICIENCY: ClassVar[float] = 0.9637
    #: The array's DC peak power over the inverter's AC rating Pac0.
    DC_AC_RATIO: ClassVar[float] = 1.1

    @classmethod
    def rated_ac_power_in_watt(cls, array_peak_power_in_watt: float) -> float:
        """Return the inverter's AC rating Pac0 for an array: its peak power over the DC/AC ratio, in W.

        For example, a 10 000 W array gets a 9 090.91 W inverter, and the manual's 4 kW system one of 3.64 kW
        (the manual rounds it down to 3.63 kW).

        Args:
            array_peak_power_in_watt: the array's installed DC peak power, in W.

        Returns:
            float: the AC rating, in W.
        """
        return array_peak_power_in_watt / cls.DC_AC_RATIO


class NamedInverterRow:
    """The rules for an inverter named by its database row: a microinverter, one per module.

    The per-module calculation feeds one module's DC power at one module's voltage into the row and scales
    the result to the array, which is right for a microinverter and wrong for a string inverter.
    """

    #: The columns pvlib's Sandia inverter model reads. A row with a blank one would give NaN, which becomes
    #: 0 W AC, so :func:`read_inverter` refuses it.
    MODEL_COLUMNS: ClassVar[Tuple[str, ...]] = ("Paco", "Pdco", "Vdco", "Pso", "C0", "C1", "C2", "C3", "Pnt")

    #: The largest rated AC power a named row may have, as a multiple of one module's peak power. A row rated
    #: at more than twice the module never runs above half load in the per-module calculation and is a string
    #: inverter, not a microinverter. Microinverter rows sit near one: the Enphase IQ8P has 475 W per 435.16 W
    #: module (1.09), the Sandia ABB MICRO-0.25 250 W per 236.01 W Hanwha module (1.06).
    MAX_PACO_PER_MODULE_PEAK_POWER: ClassVar[float] = 2.0


@unique
class PVLibModuleAndInverterEnum(str, Enum):
    """Module and inverter database options.

    Class to determine what pvlib database for phtotovoltaic modules
    and inverters should be used. Every member carries its own name as its
    value so that a serialized PV configuration names the database explicitly;
    the pvlib database keys themselves are hard-coded at the call sites in
    :func:`read_module` and :func:`read_inverter`, so no ordinal is needed.

    https://pvlib-python.readthedocs.io/en/v0.9.0/generated/pvlib.pvsystem.retrieve_sam.html.

    It lives in the producer module because the database choice decides both the parameters and the
    model the calculation runs, and its value is key material; the package ``__init__`` re-exports it,
    so ``generic_pv_system.PVLibModuleAndInverterEnum`` keeps working for configurations and system
    setups.
    """

    SANDIA_MODULE_DATABASE = "SANDIA_MODULE_DATABASE"
    SANDIA_INVERTER_DATABASE = "SANDIA_INVERTER_DATABASE"
    CEC_MODULE_DATABASE = "CEC_MODULE_DATABASE"
    CEC_INVERTER_DATABASE = "CEC_INVERTER_DATABASE"
    ANTON_DRIESSE_INVERTER_DATABASE = "ANTON_DRIESSE_INVERTER_DATABASE"


#: Which bundled database file each database is read from when ``load_module_data`` is false, named by
#: its key in ``hisim.utils.HISIMPATH["photovoltaic"]``. The mapping lives here because which file
#: belongs to which database is part of the calculation; resolving the key to a path on this machine is
#: the component's job, because ``HISIMPATH`` is component-layer knowledge. A database that is missing
#: from this mapping has no bundled file and can only be read online -- :func:`read_module` and
#: :func:`read_inverter` then refuse it, as they always have.
DATABASE_FILE_KEYS: Mapping[PVLibModuleAndInverterEnum, str] = {
    PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE: "sandia_modules_new",
    PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE: "cec_modules",
    PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE: "sandia_inverters",
    PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE: "cec_inverters",
}

#: How much of a database file is read at a time by :func:`content_hash`. A chunked read costs nothing
#: and keeps the five-megabyte CEC module table from being held in memory twice.
HASH_BLOCK_SIZE: int = 1 << 20


def content_hash(path: Optional[str]) -> Optional[str]:
    """Hash the contents of a database file, so that the key names the data and not the machine.

    Spec §3.1: an input data file enters a key by its content hash. The path differs between a
    checkout, a container and the cluster while naming the same bytes, so hashing the path would mean
    no shared entry ever hits; hashing the contents means an edited database invalidates every series
    computed from it, with no version discipline anywhere.

    Args:
        path: the file to hash, or ``None`` when the databases are fetched from pvlib online instead of
            read from a bundled file. In that case what decides the parameters is the pvlib version,
            which the key's third-party fingerprint already pins.

    Returns:
        Optional[str]: the sha256 hex digest of the file's bytes, or ``None`` for ``None``.

    Raises:
        FileNotFoundError: if the path names no file. A silently skipped hash would file two different
            databases under one key.
    """
    if path is None:
        return None
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"The photovoltaic database {path!r} names no file that exists, so its contents cannot "
            "enter the cache key that stands for them."
        )
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(HASH_BLOCK_SIZE), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True, eq=False)
class PvWeatherSeries:
    """The eight weather series the calculation consumes, already cut to the simulated period.

    This is the payload half of the Merkle reference: the numbers the producer computes from, paired
    with :attr:`PvSeriesInputs.weather_artifact_key`, which is what identifies them in the key. The
    component fills both from the same weather component, which is the invariant spec §3.1 states and
    the author has to keep.

    Equality is switched off (``eq=False``): comparing two of these would compare numpy arrays with
    ``==`` and raise on the ambiguous truth value of an array. Nothing needs it -- the key material is
    what compares, and these fields are not key material.
    """

    #: Extraterrestrial direct normal irradiance per timestep, W/m².
    dni_extra: np.ndarray

    #: Direct normal irradiance per timestep, W/m².
    dni: np.ndarray

    #: Diffuse horizontal irradiance per timestep, W/m².
    dhi: np.ndarray

    #: Global horizontal irradiance per timestep, W/m².
    ghi: np.ndarray

    #: Solar azimuth per timestep, degrees.
    azimuth: np.ndarray

    #: Apparent solar zenith per timestep, degrees.
    apparent_zenith: np.ndarray

    #: Air temperature per timestep, °C.
    temperature: np.ndarray

    #: Wind speed per timestep, m/s.
    wind_speed: np.ndarray

    @classmethod
    def of(
        cls,
        dni_extra: SeriesLike,
        dni: SeriesLike,
        dhi: SeriesLike,
        ghi: SeriesLike,
        azimuth: SeriesLike,
        apparent_zenith: SeriesLike,
        temperature: SeriesLike,
        wind_speed: SeriesLike,
    ) -> "PvWeatherSeries":
        """Build the payload from eight sequences, as float64 arrays.

        Args:
            dni_extra: extraterrestrial direct normal irradiance per timestep.
            dni: direct normal irradiance per timestep.
            dhi: diffuse horizontal irradiance per timestep.
            ghi: global horizontal irradiance per timestep.
            azimuth: solar azimuth per timestep.
            apparent_zenith: apparent solar zenith per timestep.
            temperature: air temperature per timestep.
            wind_speed: wind speed per timestep.

        Returns:
            PvWeatherSeries: the payload.
        """
        return cls(
            dni_extra=np.asarray(dni_extra, dtype=float),
            dni=np.asarray(dni, dtype=float),
            dhi=np.asarray(dhi, dtype=float),
            ghi=np.asarray(ghi, dtype=float),
            azimuth=np.asarray(azimuth, dtype=float),
            apparent_zenith=np.asarray(apparent_zenith, dtype=float),
            temperature=np.asarray(temperature, dtype=float),
            wind_speed=np.asarray(wind_speed, dtype=float),
        )


@dataclass(frozen=True)
class PvSeriesInputs:
    """Everything :func:`produce_pv_series` depends on, and nothing else.

    Every field except the three payload ones at the end is key material: two runs whose inputs render
    to the same canonical JSON (:class:`hisim.caching.keys.CanonicalJson`) produce the same series, on
    any machine.

    What is deliberately *not* here, although ``PVSystemConfig`` carries it: the peak power and the
    share of the rooftop potential (the series is a ratio, and the component multiplies), the ``time``
    field, the component identity -- and
    ``weather_identity``, whose whole purpose was to get the weather into the old configuration-JSON key
    and which :attr:`weather_artifact_key` now does properly.

    The simulated year and the timestep length are not fields either: they reach this key through
    :attr:`weather_artifact_key`, which covers both, and what remains of the simulated span is
    :attr:`number_of_timesteps` and :attr:`window_start`.
    """

    #: The identity of the weather series this run consumes: the digest of the weather producer's cache
    #: key, published by the weather component under
    #: :attr:`hisim.components.weather.Weather.SERIES_ARTIFACT_KEY`. Key material, and the link that
    #: makes the keys compose Merkle-style -- everything the weather depends on, its own code included,
    #: is already inside this string.
    weather_artifact_key: str

    #: Which module database the module parameters come from; also decides the cell-temperature model
    #: and which of the two performance models runs.
    module_database: PVLibModuleAndInverterEnum

    #: The module's name in that database.
    module_name: str

    #: Which inverter database the inverter parameters come from.
    inverter_database: PVLibModuleAndInverterEnum

    #: The inverter's name in that database, or the value of a :class:`GenericInverter` member.
    inverter_name: str

    #: Whether the inverter's efficiency is part of the result. False means the module's DC power is
    #: divided by the module's peak power and no inverter is consulted.
    integrate_inverter: bool

    #: Whether module and inverter parameters are fetched from pvlib online instead of being read from
    #: the bundled database files. Decides which of the two readers runs, so it is key material even
    #: though both are meant to yield the same parameters.
    load_module_data: bool

    #: :func:`content_hash` of the bundled module database, or ``None`` when it is fetched online.
    module_database_content_hash: Optional[str]

    #: :func:`content_hash` of the bundled inverter database, or ``None`` when it is fetched online.
    inverter_database_content_hash: Optional[str]

    #: Tilt of the array against the horizontal, in degrees.
    tilt_in_degrees: float

    #: Azimuth of the array from north, in degrees; 180 is south.
    azimuth_in_degrees: float

    #: The share of the modules' DC power that dirt, shade, cables and faults cost before the inverter, in percent.
    #: Key material, because the inverter limits and converts the reduced power, so the loss changes the shape of the
    #: AC series and not only its height.
    system_loss_in_percent: float

    #: How many timesteps the produced series covers. The weather series always spans the full year
    #: while a run may span a day or a week, so this is what decides the artifact's length -- and the
    #: resolution behind it is already carried by :attr:`weather_artifact_key`.
    number_of_timesteps: int

    #: The run's first instant, ISO 8601 without a time zone, for example ``"2021-07-01T00:00:00"``.
    #: The weather publishes its series over the run's window, which starts there, so two runs over
    #: the same weather and the same number of timesteps but different windows -- a January week and a
    #: July week -- compute different series and must not share an entry. The weather artifact key
    #: cannot tell them apart: it names the weather's whole year.
    window_start: str

    #: Where the module database is on this machine, or ``None`` when it is fetched online. Payload, not
    #: key material: it pairs with :attr:`module_database_content_hash`, which identifies the bytes.
    module_database_path: Optional[str] = field(metadata=KeyMaterial.PAYLOAD)

    #: Where the inverter database is on this machine, or ``None``. Payload, paired with
    #: :attr:`inverter_database_content_hash`.
    inverter_database_path: Optional[str] = field(metadata=KeyMaterial.PAYLOAD)

    #: The weather numbers themselves, cut to the simulated period. Payload, paired with
    #: :attr:`weather_artifact_key`.
    weather_series: PvWeatherSeries = field(metadata=KeyMaterial.PAYLOAD)

    #: The databases that carry module parameters, as opposed to inverter parameters. Used to refuse a
    #: configuration that names an inverter database where a module database belongs.
    MODULE_DATABASES: ClassVar[Tuple[PVLibModuleAndInverterEnum, ...]] = (
        PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE,
        PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE,
    )


def produce_pv_series(inputs: PvSeriesInputs) -> pd.DataFrame:
    """Produce the AC, the DC and the solar power ratio of the array for every timestep of the simulated period.

    Reads the module parameters and, for a named inverter row with the inverter simulated, the row, which is
    refused when it is no microinverter; the generic PVWatts inverter and an array without an inverter read
    no row. Then it computes the plane-of-array irradiance once (:func:`calculate_irradiance`). From it, the
    performance model the module database implies gives the DC power ratio, less the system losses, and the AC
    power ratio in one vectorized pvlib call, and the global irradiance times the module area over the module
    peak power gives the solar power ratio; night timesteps, whose irradiance is NaN, give 0.0. All three
    go into the frame the cache stores. The result is a pure function of ``inputs``.

    Args:
        inputs: the calculation's inputs.

    Returns:
        pd.DataFrame: one row per timestep, with the columns of :class:`PvSeriesColumn`: the AC power, the DC
            power and the solar power on the modules, each divided by the array's peak power.

    Raises:
        ValueError: if the weather payload does not cover exactly the requested number of timesteps --
            the artifact's length is key material, so producing a shorter or longer one would file a
            series under a key that promises another --, or if a named inverter row is far larger than one
            module (:func:`refuse_a_named_row_larger_than_a_microinverter`) or has a blank model parameter.
        KeyError: if the module database is not one this producer implements, or a module or inverter
            name is not in its database.
    """
    weather = inputs.weather_series
    if len(weather.dni) != inputs.number_of_timesteps:
        raise ValueError(
            f"The weather series handed to the PV producer holds {len(weather.dni)} values, but the "
            f"artifact is keyed for {inputs.number_of_timesteps} timesteps. The component cuts the "
            "weather to the simulated period before building the inputs; these two must agree."
        )
    module = read_module(inputs)
    inverter: Any = None
    if inputs.integrate_inverter and not is_generic_inverter(inputs.inverter_name):
        inverter = read_inverter(inputs)
        refuse_a_named_row_larger_than_a_microinverter(inputs, module, inverter)
    if inputs.module_database == PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE:
        simulate_fct = simulate_cec
    elif inputs.module_database == PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE:
        simulate_fct = simulate_sandia
    else:
        raise KeyError(
            f"""The module database '{inputs.module_database}'
                    is not available."""
        )

    with np.errstate(invalid="ignore", divide="ignore"):
        irradiance = calculate_irradiance(inputs, weather)

    # one vectorized pvlib run over the entire simulation period
    power_ratios = simulate_fct(inputs=inputs, weather=weather, module=module, inverter=inverter, irradiance=irradiance)
    module_area_in_square_meter, module_peak_power_in_watt = module_area_and_peak_power(inputs.module_database, module)
    poa_global_in_watt_per_square_meter = np.nan_to_num(np.asarray(irradiance[0]["poa_global"], dtype=float), nan=0.0)
    solar_power_ratios = poa_global_in_watt_per_square_meter * module_area_in_square_meter / module_peak_power_in_watt
    return pd.DataFrame(
        {
            PvSeriesColumn.AC_POWER_RATIO.value: list(power_ratios.ac_power_ratios),
            PvSeriesColumn.DC_POWER_RATIO.value: list(power_ratios.dc_power_ratios),
            PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: list(solar_power_ratios),
        },
        columns=[column.value for column in PvSeriesColumn],
    )


def module_area_and_peak_power(module_database: PVLibModuleAndInverterEnum, module: Any) -> Tuple[float, float]:
    """Return the area and the peak power of one module, as its database states them.

    The peak power is the denominator of both ratios of the produced frame: the performance models divide the
    AC power by it (:func:`simulate_cec`, :func:`simulate_sandia`), :func:`produce_pv_series` the solar power.
    For example, the CEC module "Trina Solar TSM-435NE09RC.05" has 1.98 m² and 9.89 A times 44 V, 435.16 W.

    Args:
        module_database: the database the module comes from, which names the parameters.
        module: the module parameters from :func:`read_module`.

    Returns:
        Tuple[float, float]: the module's area in m² and its peak power in W.

    Raises:
        KeyError: if the module database is not one this producer implements.
    """
    if module_database == PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE:
        return float(module["A_c"]), float(module["I_mp_ref"] * module["V_mp_ref"])
    if module_database == PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE:
        return float(module["Area"]), float(module["Impo"] * module["Vmpo"])
    raise KeyError(f"The module database '{module_database}' is not available.")


def read_module(inputs: PvSeriesInputs) -> Any:
    """Get the module parameters from the pvlib database named by the inputs.

    Args:
        inputs: the calculation's inputs; supplies the database, the module name and, for the bundled
            files, the path to read.

    Returns:
        Any: the module parameters, as a mapping of pvlib's parameter names to numbers.

    Raises:
        KeyError: if the database is not one this producer implements, or holds no module of that name.
    """
    return read_module_of_database(
        module_database=inputs.module_database,
        module_name=inputs.module_name,
        load_module_data=inputs.load_module_data,
        module_database_path=inputs.module_database_path,
    )


def read_module_of_database(
    *, module_database: PVLibModuleAndInverterEnum, module_name: str, load_module_data: bool, module_database_path: Optional[str]
) -> Any:
    """Get the parameters of one module from a pvlib database, for example the 1.98 m² of "Trina Solar TSM-435NE09RC.05".

    Args:
        module_database: the database that holds the module.
        module_name: the module's name in that database.
        load_module_data: whether the database is fetched from pvlib instead of read from the bundled file.
        module_database_path: the bundled file to read, or ``None`` when it is fetched from pvlib.

    Returns:
        Any: the module parameters, as a mapping of pvlib's parameter names to numbers.

    Raises:
        KeyError: if the database is not one this producer implements, or holds no module of that name.
    """
    # get modules from pvlib database online
    # (TODO: test if this works, it has not been fully tested yet)
    if load_module_data is True:
        if module_database == PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE:
            modules = pvlib.pvsystem.retrieve_sam(name="SandiaMod")
        elif module_database == PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE:
            modules = pvlib.pvsystem.retrieve_sam(name="CECMod")
        else:
            raise KeyError(
                f"""The module database {module_database} is not integrated
                    in the PV component here."""
            )

        # choose module from modules database
        module = modules[module_name]

    # get modules from input data csv files
    else:
        if module_database not in PvSeriesInputs.MODULE_DATABASES or module_database_path is None:
            raise KeyError(
                f"""The module database {module_database} is not integrated
                    in the PV component here."""
            )
        modules = pd.read_csv(module_database_path)

        # choose module from modules database
        module = modules.loc[modules["Name"] == module_name].copy()

        # transform column object types to numeric types
        for column in module.columns:
            if column == "Name":
                continue
            module[column] = pd.to_numeric(module[column], errors="coerce")

        # transform module dataframe to dict
        if len(module) != 1:
            raise KeyError(
                f"""No module {module_name} found in database
                    {module_database}."""
            )

        module = module.to_dict(orient="records")[0]

    return module


def read_inverter(inputs: PvSeriesInputs) -> Any:
    """Get the inverter parameters from the pvlib database named by the inputs.

    Args:
        inputs: the calculation's inputs; supplies the database, the inverter name and, for the bundled
            files, the path to read.

    Returns:
        Any: the inverter parameters.

    Raises:
        KeyError: if the database is not one this producer implements, or holds no inverter of that name.
        ValueError: if a column the Sandia inverter model reads is blank in that row
            (:func:`refuse_blank_inverter_parameters`).
    """
    inverter_database = inputs.inverter_database
    inverter_name = inputs.inverter_name

    # get inverters from pvlib database online
    if inputs.load_module_data is True:
        if inverter_database in (
            PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE,
            PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE,
        ):
            # get inverter data (for both sandia and cec inverters the same
            # database is taken):
            # see docs: https://pvlib-python.readthedocs.io/en/v0.9.0/generated/pvlib.pvsystem.retrieve_sam.html
            inverters = pvlib.pvsystem.retrieve_sam("CECInverter")
            inverter = inverters[inverter_name]
        elif inverter_database == PVLibModuleAndInverterEnum.ANTON_DRIESSE_INVERTER_DATABASE:
            inverters = pvlib.pvsystem.retrieve_sam("ADRInverter")
            inverter = inverters[inverter_name]
        else:
            raise KeyError(
                f"""The inverter database {inverter_database} is not
                    integrated in the PV component here."""
            )

    # get inverters from input data csv files
    else:
        if inputs.inverter_database_path is None:
            # The component resolves a path for every database that has a bundled file; none means
            # this database is an online-only one, which is the same refusal as the branch below.
            raise KeyError(
                f"""The inverter database {inverter_database} is not
                    integrated in the PV component here."""
            )

        # this is the old csv file used in hisim
        if inverter_database == PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE:
            inverters = pd.read_csv(inputs.inverter_database_path, index_col=0)
            # choose inverter from inverters database
            inverter = inverters[inverter_name]
            # transform to numeric types
            inverter = pd.to_numeric(inverter, errors="coerce")

        # this would be the new one, but not tested yet
        elif inverter_database == PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE:
            inverters = pd.read_csv(inputs.inverter_database_path)
            # choose inverter from inverters database
            inverter = inverters.loc[inverters["Name"] == inverter_name].copy()

            # transform column object types to numeric types
            for column in inverter.columns:
                if column == "Name":
                    continue
                inverter[column] = pd.to_numeric(inverter[column], errors="coerce")

            # transform inverter dataframe to dict
            if len(inverter) != 1:
                raise KeyError(
                    f"""The inverter database {inverter_database} lists the inverter {inverter_name!r}
                        {len(inverter)} times; it must list it exactly once."""
                )

            inverter = inverter.to_dict(orient="records")[0]

        else:
            raise KeyError(
                f"""The inverter database {inverter_database} is not
                    integrated in the PV component here."""
            )

    refuse_blank_inverter_parameters(inverter_name, inverter)
    return inverter


def refuse_blank_inverter_parameters(name: str, parameters: Mapping[str, Any]) -> None:
    """Refuse an inverter row whose Sandia-model columns are not all finite numbers.

    pvlib's Sandia inverter model turns a NaN parameter into a NaN AC power, which the producer maps to 0 W, so a
    blank ``C0`` in the database would silently give a year without output. For example, a row whose ``Pnt`` cell
    is empty is refused with the row's name and the column.

    Args:
        name: the row's name in its database, for the message.
        parameters: the row's parameters, by column.

    Raises:
        ValueError: if a column of :attr:`NamedInverterRow.MODEL_COLUMNS` is missing, blank or not finite.
    """
    blank: list[str] = []
    for column in NamedInverterRow.MODEL_COLUMNS:
        if column not in parameters:
            blank.append(column)
            continue
        try:
            value = float(parameters[column])
        except (TypeError, ValueError):
            blank.append(column)
            continue
        if not np.isfinite(value):
            blank.append(column)
    if blank:
        raise ValueError(f"The inverter row {name!r} has no finite value in {blank}; the inverter model needs every one of them.")


def is_generic_inverter(inverter_name: str) -> bool:
    """Return whether a configuration's inverter name selects a :class:`GenericInverter` rather than a database row.

    Args:
        inverter_name: the value of :attr:`PvSeriesInputs.inverter_name`.

    Returns:
        bool: True for the value of a :class:`GenericInverter` member, False for a database row name.
    """
    return inverter_name in {member.value for member in GenericInverter}


def refuse_a_named_row_larger_than_a_microinverter(inputs: PvSeriesInputs, module: Any, inverter: Mapping[str, Any]) -> None:
    """Refuse a named inverter row whose rated AC power is far above one module's peak power.

    A named row runs the per-module calculation: one module's DC power at one module's voltage into the row,
    scaled to the array. That is right for a microinverter, one per module, and wrong for a string inverter,
    which would run at a few percent of its load and lose a quarter of the energy. A row with ``Paco`` above
    :attr:`NamedInverterRow.MAX_PACO_PER_MODULE_PEAK_POWER` times the module's peak power is therefore refused,
    and the message points to the generic inverter. For example, "SMA America: STP20000TL-US-10 [480V]"
    (20 000 W) behind a 435.16 W module is refused; the Enphase IQ8P (475 W) passes.

    Args:
        inputs: the calculation's inputs; supplies the inverter's and the module's names and database.
        module: the module parameters from :func:`read_module`.
        inverter: the named row's parameters from :func:`read_inverter`.

    Raises:
        ValueError: if the row's ``Paco`` exceeds the limit; the message names the row, its ``Paco`` and the
            module's peak power.
    """
    _, module_peak_power_in_watt = module_area_and_peak_power(inputs.module_database, module)
    if not np.isfinite(module_peak_power_in_watt) or module_peak_power_in_watt <= 0.0:
        raise ValueError(
            f"The module {inputs.module_name!r} has non-positive or non-finite peak power {module_peak_power_in_watt!r} W."
        )
    rated_ac_power_in_watt = float(inverter["Paco"])
    # Guard for 1-module microinverters compared against the database module peak power (Impo * Vmpo).
    limit = NamedInverterRow.MAX_PACO_PER_MODULE_PEAK_POWER
    if rated_ac_power_in_watt > limit * module_peak_power_in_watt:
        raise ValueError(
            f"The named inverter row {inputs.inverter_name!r} has Paco {rated_ac_power_in_watt:.1f} W, more than "
            f"{limit:g} times the {module_peak_power_in_watt:.2f} W peak power of the module {inputs.module_name!r}. "
            f"A named row is a microinverter, one per module; for an inverter of the whole array name "
            f"{GenericInverter.PVWATTS.value!r} instead."
        )


def pvwatts_ac_power_ratios(dc_power_ratios: np.ndarray) -> np.ndarray:
    """Return the AC power of the generic PVWatts V5 inverter per watt peak of the array, from the DC power per watt peak.

    The inverter is sized from the array: its AC rating Pac0 is the peak power over
    :attr:`PvWattsInverter.DC_AC_RATIO` and its DC input limit Pdc0 is Pac0 over ηnom (the manual's Eqn. 10).
    pvlib's ``pvlib.inverter.pvwatts`` gives η = ηnom / ηref · (-0.0162 ζ - 0.0059 / ζ + 0.9858) with
    ζ = Pdc / Pdc0, and clips the AC power at Pac0. Both powers scale with the array, so computing per watt
    peak (Pac0 = 1 / 1.1 = 0.909, Pdc0 = 0.909 / 0.968 = 0.939) gives the same ratio as computing in watts for
    any array size. For example, a DC power of 0.5 W per watt peak (ζ = 0.532) gives η = 0.9704 and 0.4852 W AC;
    0.1 W (ζ = 0.106) gives η = 0.9328 and 0.0933 W; 1.0 W is clipped at 0.909 W. A DC power of 0 -- at night --
    gives 0 W, and so does one below 0.6 % of Pdc0, where the curve's efficiency turns negative: the model has
    no standby consumption.

    Args:
        dc_power_ratios: the array's DC power per watt peak, per timestep; NaN-free and not negative.

    Returns:
        np.ndarray: the AC power per watt peak, per timestep, between 0 and Pac0.
    """
    rated_ac_power_ratio = PvWattsInverter.rated_ac_power_in_watt(1.0)
    dc_input_limit_ratio = rated_ac_power_ratio / PvWattsInverter.NOMINAL_EFFICIENCY
    return np.asarray(
        pvlib.inverter.pvwatts(
            np.asarray(dc_power_ratios, dtype=float),
            dc_input_limit_ratio,
            eta_inv_nom=PvWattsInverter.NOMINAL_EFFICIENCY,
            eta_inv_ref=PvWattsInverter.REFERENCE_EFFICIENCY,
        ),
        dtype=float,
    )


def simulate_sandia(
    inputs: PvSeriesInputs,
    weather: PvWeatherSeries,
    module: Any,
    inverter: Any,
    irradiance: Tuple[Dict[str, Any], np.ndarray, np.ndarray],
) -> ArrayPowerRatios:
    """Simulates with the Sandia PV Array Performance Model, vectorized.

    All weather parameters are numpy arrays covering the whole simulation
    period; the function is called exactly once per produced artifact and
    returns the DC and the AC power ratio (power divided by the module peak load)
    for every timestep (:func:`dc_and_ac_power_ratios`). Night timesteps carry NaN
    through the pvlib chain (the relative airmass is undefined for zenith angles
    beyond 90 degrees) and are mapped to a power ratio of 0.0 at the end, exactly
    like the scalar per-timestep implementation this replaced.

    The implementation is done in accordance with following tutorial:
    https://github.com/pvlib/pvlib-python/blob/master/docs/tutorials/tmy_to_power.ipynb
    https://pvlib-python.readthedocs.io/en/stable/reference/generated/pvlib.pvsystem.sapm.html#pvlib.pvsystem.sapm

    Based on the tsib project @[tsib-kotzur] (Check header)

    Args:
        inputs: the calculation's inputs; supplies the module database and whether the inverter counts.
        weather: the weather series, one value per timestep.
        module: the module parameters from :func:`read_module`.
        inverter: the named row's parameters from :func:`read_inverter`, or None for the generic inverter and
            without an inverter.
        irradiance: the plane-of-array irradiance components, the relative airmass and the angle of
            incidence from :func:`calculate_irradiance`, computed once by :func:`produce_pv_series`.

    Returns:
        ArrayPowerRatios: the DC and the AC power ratio per timestep, NaN-free.
    """
    poa_irrad, airmass, aoi = irradiance
    _, module_peak_power_in_watt = module_area_and_peak_power(inputs.module_database, module)
    with np.errstate(invalid="ignore", divide="ignore"):
        pvtemps = pvlib.temperature.sapm_cell(
            poa_irrad["poa_global"],
            weather.temperature,
            weather.wind_speed,
            **SAPM_CELL_PARAMETERS,
        )

        # calculate effective irradiance on pv module
        sapm_irr = pvlib.pvsystem.sapm_effective_irradiance(
            module=module,
            poa_direct=poa_irrad["poa_direct"],
            poa_diffuse=poa_irrad["poa_diffuse"],
            airmass_absolute=airmass,
            aoi=aoi,
        )
        # calculate pv performance
        sapm_out = pvlib.pvsystem.sapm(
            sapm_irr,
            module=module,
            temp_cell=pvtemps,
        )
        return dc_and_ac_power_ratios(
            inputs=inputs,
            inverter=inverter,
            dc_voltage_in_volt=np.asarray(sapm_out["v_mp"], dtype=float),
            dc_power_in_watt=np.asarray(sapm_out["p_mp"], dtype=float),
            module_peak_power_in_watt=module_peak_power_in_watt,
        )


def dc_and_ac_power_ratios(
    inputs: PvSeriesInputs,
    inverter: Any,
    dc_voltage_in_volt: np.ndarray,
    dc_power_in_watt: np.ndarray,
    module_peak_power_in_watt: float,
) -> ArrayPowerRatios:
    """Return the DC and the AC power ratio of the array from one module's maximum power point, NaN-free.

    The system losses come off the module's DC power first, because dirt, shade and cables lower the power that
    reaches the inverter. The array can therefore deliver up to its inverter's rating, and the inverter works at the
    lower load. pvlib's ``ModelChain`` takes the PVWatts losses off at the same place, between the module and the
    inverter model. The voltage is not reduced. For example, of 380 W at a loss of 14 % the inverter receives 326.8 W.

    The DC power ratio is this reduced DC power over the module's peak power, which is also the array's DC power over
    the array's peak power. The AC power ratio depends on the inverter:

    - ``integrate_inverter`` false: the DC power ratio itself, so the system losses are off it too; without an
      inverter nothing is lost between the two.
    - the generic PVWatts inverter: :func:`pvwatts_ac_power_ratios` of the DC power ratio, the array's whole DC
      power through one inverter sized from the array. For example, 0.873 W DC per watt peak gives 0.846 W AC.
    - a named row: what pvlib's Sandia inverter model makes of one module's DC power and voltage, over the same
      peak power, one microinverter per module. For example, 380 W DC after the system losses, at 40 V into an
      Enphase IQ8P, give 0.873 DC and 0.850 AC per watt peak of a 435.16 W module; below the inverter's start-up
      power (1.87 W DC) the AC power is its standby draw, -0.045 W, so the AC ratio is slightly below 0.

    NaN, which pvlib gives at night, becomes 0.0. When an inverter clips at its rated AC power, the DC power
    is still the maximum power point less the system losses, so the clipped energy counts as inverter loss rather
    than as module loss.

    Args:
        inputs: the calculation's inputs; supplies the system losses, whether the inverter counts and which one.
        inverter: the named row's parameters from :func:`read_inverter`, or None for the generic inverter and
            without an inverter.
        dc_voltage_in_volt: the module's voltage at its maximum power point per timestep, in V.
        dc_power_in_watt: the module's power at its maximum power point per timestep, before the system losses, in W.
        module_peak_power_in_watt: the module's peak power, in W, which both ratios divide by.

    Returns:
        ArrayPowerRatios: the DC and the AC power ratio per timestep.
    """
    with np.errstate(invalid="ignore", divide="ignore"):
        dc_power_after_system_losses_in_watt = dc_power_in_watt * (1.0 - inputs.system_loss_in_percent / 100.0)
        dc_power_ratio = dc_power_after_system_losses_in_watt / module_peak_power_in_watt
        dc_power_ratio = np.where(np.isnan(dc_power_ratio), 0.0, dc_power_ratio)
        if not inputs.integrate_inverter:
            return ArrayPowerRatios(dc_power_ratios=dc_power_ratio, ac_power_ratios=dc_power_ratio.copy())
        if is_generic_inverter(inputs.inverter_name):
            return ArrayPowerRatios(dc_power_ratios=dc_power_ratio, ac_power_ratios=pvwatts_ac_power_ratios(dc_power_ratio))
        inverter_load_in_watt = np.asarray(
            pvlib.inverter.sandia(inverter=inverter, v_dc=dc_voltage_in_volt, p_dc=dc_power_after_system_losses_in_watt), dtype=float
        )
        # if inverter load is nan, make it zero otherwise ac_power_ratio will be nan also
        inverter_load_in_watt = np.where(np.isnan(inverter_load_in_watt), 0.0, inverter_load_in_watt)
        ac_power_ratio = inverter_load_in_watt / module_peak_power_in_watt
    return ArrayPowerRatios(
        dc_power_ratios=dc_power_ratio, ac_power_ratios=np.where(np.isnan(ac_power_ratio), 0.0, ac_power_ratio)
    )


def simulate_cec(
    inputs: PvSeriesInputs,
    weather: PvWeatherSeries,
    module: Any,
    inverter: Any,
    irradiance: Tuple[Dict[str, Any], np.ndarray, np.ndarray],
) -> ArrayPowerRatios:
    """Simulates a defined PV array using the single-diode model.

    This simulation works with data from the CEC database. It returns the DC and the AC power ratio
    (power divided by the module peak load) for every timestep (:func:`dc_and_ac_power_ratios`); a
    timestep whose global irradiance is undefined (at night) gives 0.0 in both.
    The implementation is done in accordance with following tutorial:
    https://github.com/pvlib/pvlib-python/blob/master/docs/tutorials/tmy_to_power.ipynb
    https://pvlib-python.readthedocs.io/en/stable/reference/generated/pvlib.pvsystem.sapm.html#pvlib.pvsystem.sapm

    Args:
        inputs: the calculation's inputs; supplies the module database and whether the inverter counts.
        weather: the weather series, one value per timestep.
        module: the module parameters from :func:`read_module`.
        inverter: the named row's parameters from :func:`read_inverter`, or None for the generic inverter and
            without an inverter.
        irradiance: the plane-of-array irradiance components, the relative airmass and the angle of
            incidence from :func:`calculate_irradiance`, computed once by :func:`produce_pv_series`. Only
            the irradiance components are used.

    Returns:
        ArrayPowerRatios: the DC and the AC power ratio per timestep, NaN-free.
    """
    poa_irrad = irradiance[0]
    _, module_peak_power_in_watt = module_area_and_peak_power(inputs.module_database, module)
    with np.errstate(invalid="ignore", divide="ignore"):
        # Calculate cell temperature
        pvtemps = pvlib.temperature.pvsyst_cell(
            poa_irrad["poa_global"],
            weather.temperature,
            weather.wind_speed,
            **PVSYST_CELL_PARAMETERS,
        )

        # Calculate maximum power point
        d = {
            k: module[k]
            for k in [
                "alpha_sc",
                "a_ref",
                "I_L_ref",
                "I_o_ref",
                "R_sh_ref",
                "R_s",
                "Adjust",
            ]
        }

        # Where the global irradiation is undefined (typically at night,
        # when the relative airmass and hence the Perez sky-diffuse model
        # yield NaN), the PV output is zero. Restricting the single-diode
        # solve to the defined timesteps both reproduces the scalar
        # behavior (which returned 0.0 for NaN irradiance) and skips the
        # expensive brentq root search for roughly half of all timesteps.
        poa_global = np.asarray(poa_irrad["poa_global"], dtype=float)
        pvtemps = np.asarray(pvtemps, dtype=float)
        dc_power_ratio = np.zeros(len(poa_global))
        ac_power_ratio = np.zeros(len(poa_global))
        valid = ~np.isnan(poa_global)

        if np.any(valid):
            (
                photocurrent,
                saturation_current,
                resistance_series,
                resistance_shunt,
                n_ns_v_th,
            ) = pvlib.pvsystem.calcparams_cec(
                effective_irradiance=poa_global[valid],
                temp_cell=pvtemps[valid],
                **d,
            )

            # The vectorized newton solver is ~60x faster than brentq here
            # (1 s instead of 58 s for a minutely year) and agrees with it
            # to below 1e-11 W on a 10 kW system over a full year of
            # weather data.
            mp = pvlib.pvsystem.max_power_point(
                photocurrent,
                saturation_current,
                resistance_series,
                resistance_shunt,
                n_ns_v_th,
                d2mutau=0,
                NsVbi=np.inf,
                method="newton",
            )

            valid_power_ratios = dc_and_ac_power_ratios(
                inputs=inputs,
                inverter=inverter,
                dc_voltage_in_volt=np.asarray(mp["v_mp"], dtype=float),
                dc_power_in_watt=np.asarray(mp["p_mp"], dtype=float),
                module_peak_power_in_watt=module_peak_power_in_watt,
            )
            dc_power_ratio[valid] = valid_power_ratios.dc_power_ratios
            ac_power_ratio[valid] = valid_power_ratios.ac_power_ratios

    return ArrayPowerRatios(dc_power_ratios=dc_power_ratio, ac_power_ratios=ac_power_ratio)


def calculate_irradiance(
    inputs: PvSeriesInputs,
    weather: PvWeatherSeries,
) -> Tuple[Dict[str, Any], np.ndarray, np.ndarray]:
    """Calculate the plane-of-array irradiance for all timesteps at once.

    Takes the whole-period solar position and irradiance arrays and returns
    the plane-of-array irradiance components (as a mapping with the keys
    ``poa_global``, ``poa_direct`` and ``poa_diffuse``), the relative
    airmass, and the angle of incidence, each as an array over all
    timesteps. At night the relative airmass — and consequently the Perez
    sky-diffuse model and the global plane-of-array irradiance — is NaN;
    :func:`produce_pv_series` and the performance models translate those
    timesteps into zero power.

    Args:
        inputs: the calculation's inputs; supplies the array's tilt and azimuth.
        weather: the weather series, one value per timestep.

    Returns:
        Tuple[Dict[str, Any], np.ndarray, np.ndarray]: the plane-of-array irradiance components, the
            relative airmass and the angle of incidence.
    """
    surface_tilt = inputs.tilt_in_degrees
    surface_azimuth = inputs.azimuth_in_degrees
    dni = np.asarray(weather.dni, dtype=np.float64)

    # calculate airmass
    airmass = pvlib.atmosphere.get_relative_airmass(weather.apparent_zenith)

    # calculate diffuse irradiance
    poa_sky_diffuse = pvlib.irradiance.perez(
        surface_tilt,
        surface_azimuth,
        weather.dhi,
        dni,
        weather.dni_extra,
        weather.apparent_zenith,
        weather.azimuth,
        airmass,
    )

    # calculate ground diffuse with specified albedo
    poa_ground_diffuse = pvlib.irradiance.get_ground_diffuse(surface_tilt, weather.ghi, albedo=ALBEDO)
    # calculate angle of incidence
    aoi = pvlib.irradiance.aoi(surface_tilt, surface_azimuth, weather.apparent_zenith, weather.azimuth)
    # calculate plane of array irradiance
    poa_irrad = pvlib.irradiance.poa_components(aoi, dni, poa_sky_diffuse, poa_ground_diffuse)

    return poa_irrad, airmass, aoi

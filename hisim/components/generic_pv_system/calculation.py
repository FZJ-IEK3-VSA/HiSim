"""Produces the AC power ratio series that :mod:`hisim.components.generic_pv_system` simulates from.

What this module produces is one artifact: the AC power of the array divided by its peak power, one
value per simulated timestep, computed in a single vectorized pvlib run over the whole simulation
period; beside it the DC power of the modules divided by the same peak power, the power the inverter
receives; and the solar power on the modules divided by the same peak power, which the component
publishes as the sun's input to the array's energy balance (complete Sankey spec, Q-D). All three come
from one plane-of-array irradiance: :func:`produce_pv_series` computes it once
(:func:`calculate_irradiance`), hands it to the performance model (:func:`simulate_cec` or
:func:`simulate_sandia`) for the DC and the AC power, and multiplies it by the module area for the solar
power. The component splits the array's loss with them: the sun minus the DC power is lost in the
modules, the DC minus the AC power in the inverter (bead hisim-device-location-820d.5). It is the second producer under
``roadmap/cache_service_spec.md`` (§3, §12), after the weather series it consumes, which is why it is a
module of its own inside the component's package rather than a section of the component.

**The array behind a string inverter.** The rooftop preset names a family of CEC-listed string
inverters, not one database row. :func:`string_array_layout` derives the model, the number of
inverters and the modules per string from the array's peak power, so pvlib's Sandia inverter model
sees the *array's* DC power and the *string's* MPP voltage rather than one module's. A configuration
that names one database row explicitly names a microinverter, one per module -- for example the Sandia
setup of ``air_conditioned_house`` -- and keeps the per-module calculation; a row far larger than one
module is refused (:func:`refuse_a_named_row_larger_than_a_microinverter`). The array's peak power
therefore enters the DTO as key material when a family is simulated, and only then: it decides which
inverters the series was computed with.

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
share of the rooftop potential the array was sized with, its cost, CO2, display and identity fields are
not fields here: the series is a *ratio*, which the component multiplies by the peak power in
``i_simulate``, so repricing a fuel or renaming a component no longer invalidates a physics result. The
peak power itself is a field, but it is ``None`` unless a string-inverter family is simulated
(:func:`peak_power_decides_the_series`).

**The layering rule.** This module may import numpy, pandas, pvlib and plain values; it may not import
the component base class, the simulator or a repository (:class:`hisim.caching.keys.ProducerLayering`
checks it, and ``tests/test_pv_series_producer.py`` runs the check). Two reasons: the producer stays
callable without a running HiSim, so the prewarm CLI of the spec can fill the cache without simulating;
and every module in the closure is hashed into the key, so importing a frequently edited registry like
``loadtypes`` would throw the PV cache away on every enum addition. Anything a calculation needs from the
component's world is passed as a plain value through the DTO instead -- which is why
:class:`PVLibModuleAndInverterEnum` lives here rather than in ``config.py`` (whose ``hisim.config`` import
reaches the component machinery), and why the component, not this module, resolves a database enum to a
path under ``hisim/inputs``.

**Where the parameters come from.** The module and inverter parameters come from the bundled CEC or
Sandia databases (or pvlib's online copies). A string inverter's MPPT window, maximum DC voltage and
nominal DC voltage are database columns; the hot-cell design temperature is the hottest cell
temperature this producer's own cell-temperature model gives over the weather year; the sizing
constants that are not in a database are written down with their source in :class:`StringInverterDesign`.
"""

import hashlib
import math
import os
from dataclasses import dataclass, field
from enum import Enum, unique
from typing import Any, ClassVar, Dict, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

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
#: differently named PV components with the same geometry and weather share one entry.
ARTIFACT_KIND: str = "pv_series"


@unique
class PvSeriesColumn(str, Enum):
    """The columns of the produced frame, which the cached CSV is read back by; one row per simulated timestep.

    ``AC_POWER_RATIO`` is the AC power of the array divided by its peak power. ``DC_POWER_RATIO`` is the DC power
    of the modules at their maximum power point, the power the inverter receives, divided by the same peak power;
    without an inverter (``integrate_inverter`` false) it equals the AC power ratio. ``SOLAR_POWER_ON_MODULES_RATIO``
    is the solar power on the modules, the global plane-of-array irradiance times the modules' area, divided by the
    same peak power (W per W peak). For example, 1000 W/m² on a 1.98 m² module of 435.16 W peak gives 4.55: the
    sun brings 4.55 W for every watt peak of the array. The component multiplies all three by the array's peak
    power.
    """

    AC_POWER_RATIO = "output_power"
    DC_POWER_RATIO = "dc_power_ratio"
    SOLAR_POWER_ON_MODULES_RATIO = "solar_power_on_modules_ratio"


class ArrayPowerRatios(NamedTuple):
    """The DC and the AC power of the array per timestep, each divided by the module's peak power.

    What a performance model (:func:`simulate_cec`, :func:`simulate_sandia`) returns. The DC power is the modules'
    output at their maximum power point, the AC power what the inverter makes of it. For example, at noon of a clear
    June day the default rooftop module gives about 0.90 W DC and 0.88 W AC per watt peak; at dawn, when the DC power
    is below the inverter's start-up power, the AC power is the inverter's small negative standby draw. Both arrays
    are NaN-free.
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
class StringInverterFamily(str, Enum):
    """A family of string inverters whose model is chosen from the array's peak power.

    A member's value is what a configuration writes into ``inverter_name``. It is deliberately not a
    row name of the CEC database: one family covers many sizes, and the row is a derived value of
    :func:`string_array_layout`. The database rows are US models, and the file carries no European 400 V
    household row (its six 400 V rows are all above 100 kW). The family therefore takes the US rows
    nearest to European practice: the three-phase 480 V Sunny Tripower rows from 12 to 30 kW, the
    three-phase Fronius Symo 10.0-3 at 10 kW (its 480 V row, whose 800 V DC limit matches the Tripower
    rows; the file's only Symo below 12 kW, beside 208/240 V variants of the same size), and the
    single-phase 240 V Sunny Boy rows from 3.0 to 7.7 kW, below which the file has no three-phase
    480 V row at all.
    """

    HOUSEHOLD_STRING_INVERTERS = "CEC household string inverters (SMA Sunny Boy, Fronius Symo, SMA Sunny Tripower)"


@unique
class InverterPhases(str, Enum):
    """Whether an inverter feeds one phase of the grid connection or all three.

    The layout rule prefers a three-phase inverter over a single-phase one of the same count (owner
    decision of 2026-12-14 on PR #1378). The CEC file has no phase column, so :attr:`StringInverterDesign.FAMILY_MODELS`
    states each row's phases from its model name: a Sunny Boy ("1SP") is single-phase, a Sunny Tripower
    or a Symo ("-3") three-phase.
    """

    SINGLE_PHASE = "single-phase"
    THREE_PHASE = "three-phase"


class FamilyModel(NamedTuple):
    """One CEC row of a string-inverter family, with the number of phases it feeds."""

    name: str
    phases: InverterPhases


class InverterModelRating(NamedTuple):
    """One family model as the inverter choice sees it: its row name, rated AC power ``Paco`` in W, and phases."""

    name: str
    rated_ac_power_in_watt: float
    phases: InverterPhases


class InverterChoice(NamedTuple):
    """The model and number of inverters :func:`choose_inverters` picked for one array.

    ``dc_ac_ratio`` is the array's peak power over the inverters' summed ``Paco``, and
    ``inside_window`` says whether it lies between :attr:`StringInverterDesign.MIN_DC_AC_RATIO` and
    :attr:`StringInverterDesign.MAX_DC_AC_RATIO`.
    """

    inverter_name: str
    number_of_inverters: int
    dc_ac_ratio: float
    phases: InverterPhases
    inside_window: bool

    def sentence(self, array_peak_power_in_watt: float) -> str:
        """Return the one log line that records this choice for a run.

        It names the array's power, the model, the count, the phases and the ratio, and when the ratio lies
        outside the window it says so and why the layout was still taken. For example: "PV string inverters
        for 4747.20 W of modules: 1 x SMA America: SB3.8-1SP-US-40 [240V] (single-phase), DC/AC ratio 1.249.
        No layout of the family reaches a DC/AC ratio between 1.0 and 1.2, so the one closest to 1.1 is used."

        Args:
            array_peak_power_in_watt: the array's peak power the choice was made for, in W.

        Returns:
            str: the log line.
        """
        design = StringInverterDesign
        sentence = (
            f"PV string inverters for {array_peak_power_in_watt:.2f} W of modules: {self.number_of_inverters} x "
            f"{self.inverter_name} ({self.phases.value}), DC/AC ratio {self.dc_ac_ratio:.3f}."
        )
        if self.inside_window:
            return sentence
        return (
            f"{sentence} No layout of the family reaches a DC/AC ratio between {design.MIN_DC_AC_RATIO} and "
            f"{design.MAX_DC_AC_RATIO}, so the one closest to {design.TARGET_DC_AC_RATIO} is used."
        )


class PVStringLayoutError(ValueError):
    """Raised when no string of the array's modules fits the chosen inverter's DC-voltage window.

    The message names the MPPT window, ``Vdcmax`` and the module's design voltages, so the author can
    see which of the three limits makes the array impossible. A DC/AC ratio outside the design window
    is never refused: :func:`choose_inverters` then takes the layout closest to the target and logs it.
    """


class StringInverterDesign:
    """The sizing and voltage rules of a rooftop array behind CEC-listed string inverters.

    The target DC/AC ratio of 1.1, with 1.0 to 1.2 preferred, is an owner-set default of 2026-11-08
    (the brief of bead hisim-pv-string-inverter-71ad). No external design guide was reachable in the
    offline checkout, so it is marked as an owner-set value rather than given a false citation; it
    agrees with the usual slight DC oversizing of a household array. An array no layout of the family
    can bring into the window gets the layout closest to 1.1 (owner decision of 2026-12-14 on PR #1378). A 25 °C
    cell temperature is the standard test condition of the module databases (IEC 60904-1); -10 °C is the
    cold-design temperature the brief asks for. The hot-cell design temperature is not a constant: it is
    the hottest cell temperature of the weather year (:func:`hottest_cell_temperature_in_celsius`,
    owner decision of 2026-12-14 on PR #1378).
    """

    #: Target, lower and upper limit of installed DC power over the inverters' rated AC power.
    TARGET_DC_AC_RATIO: ClassVar[float] = 1.1
    MIN_DC_AC_RATIO: ClassVar[float] = 1.0
    MAX_DC_AC_RATIO: ClassVar[float] = 1.2

    #: Cell temperatures the string voltage is designed against, in °C.
    STC_CELL_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 25.0
    COLD_CELL_TEMPERATURE_IN_CELSIUS: ClassVar[float] = -10.0

    #: The largest rated AC power a named (per-module) inverter row may have, as a multiple of one module's
    #: peak power. The per-module calculation feeds one module's DC power into the row, so a row rated at more
    #: than twice the module never runs above half load there and is a string inverter, not a
    #: microinverter. Microinverter rows sit near one: the Enphase IQ8P has 475 W per 435.16 W module (1.09),
    #: the Sandia ABB MICRO-0.25 250 W per 250 W module (1.0).
    MAX_NAMED_ROW_PACO_PER_MODULE_PEAK_POWER: ClassVar[float] = 2.0

    #: The CEC columns pvlib's Sandia inverter model reads; a row with a blank one would give NaN, which
    #: becomes 0 W AC, so every row read must have all of them finite.
    INVERTER_MODEL_COLUMNS: ClassVar[Tuple[str, ...]] = ("Paco", "Pdco", "Vdco", "Pso", "C0", "C1", "C2", "C3", "Pnt")

    #: The CEC columns the string layout reads besides the model's; a family row must have them finite.
    VOLTAGE_WINDOW_COLUMNS: ClassVar[Tuple[str, ...]] = ("Mppt_low", "Mppt_high", "Vdcmax")

    #: The CEC rows of each family, smallest to largest, with their phases. Their ``Paco``, ``Vdco``,
    #: ``Vdcmax`` and MPPT window are read from the database, never duplicated here.
    FAMILY_MODELS: ClassVar[Mapping[StringInverterFamily, Tuple[FamilyModel, ...]]] = {
        StringInverterFamily.HOUSEHOLD_STRING_INVERTERS: (
            FamilyModel("SMA America: SB3.0-1SP-US-40 [240V]", InverterPhases.SINGLE_PHASE),
            FamilyModel("SMA America: SB3.8-1SP-US-40 [240V]", InverterPhases.SINGLE_PHASE),
            FamilyModel("SMA America: SB5.0-1SP-US-40 [240V]", InverterPhases.SINGLE_PHASE),
            FamilyModel("SMA America: SB6.0-1SP-US-40 [240V]", InverterPhases.SINGLE_PHASE),
            FamilyModel("SMA America: SB7.0-1SP-US-40 [240V]", InverterPhases.SINGLE_PHASE),
            FamilyModel("SMA America: SB7.7-1SP-US-40 [240V]", InverterPhases.SINGLE_PHASE),
            FamilyModel("Fronius International GmbH: Fronius Symo 10.0-3 480 [480V]", InverterPhases.THREE_PHASE),
            FamilyModel("SMA America: STP12000TL-US-10 [480V]", InverterPhases.THREE_PHASE),
            FamilyModel("SMA America: STP15000TL-US-10 [480V]", InverterPhases.THREE_PHASE),
            FamilyModel("SMA America: STP20000TL-US-10 [480V]", InverterPhases.THREE_PHASE),
            FamilyModel("SMA America: STP24000TL-US-10 [480V]", InverterPhases.THREE_PHASE),
            FamilyModel("SMA America: STP30000TL-US-10 [480V]", InverterPhases.THREE_PHASE),
        )
    }


class ModuleVoltagesInVolt(NamedTuple):
    """The module's MPP and open-circuit voltages a string layout is checked against, in V.

    Three voltages are enough for a design check: the string voltage is a multiple of the module's, so
    all three scale together with the number of modules in series.
    """

    mpp_at_stc_in_volt: float
    mpp_at_hot_cells_in_volt: float
    open_circuit_at_cold_in_volt: float


class StringArrayLayout(NamedTuple):
    """The inverters and the series wiring of one array, derived from its peak power.

    It is built once per produced series, not once per timestep, and carries the selected database row
    beside the voltages the layout was checked against and the hot-cell temperature they were computed
    at. The ratios the producer returns are divided by the array's peak power that this layout was
    derived from, which it carries as ``array_peak_power_in_watt``.
    """

    array_peak_power_in_watt: float
    inverter_name: str
    inverter: Mapping[str, float]
    number_of_inverters: int
    phases: InverterPhases
    modules_per_string: int
    dc_ac_ratio: float
    hottest_cell_temperature_in_celsius: float
    string_mpp_at_stc_in_volt: float
    string_mpp_at_hot_cells_in_volt: float
    string_open_circuit_at_cold_in_volt: float
    mppt_low_in_volt: float
    mppt_high_in_volt: float
    max_dc_voltage_in_volt: float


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

    What is deliberately *not* here, although ``PVSystemConfig`` carries it: the share of the rooftop
    potential the array was sized with, the source weight, the location label, the ``time`` field, the
    predictive-control flag and its horizon (they decide what the component publishes, not what it
    computes), every cost, CO2, lifetime and subsidy field, the component identity -- and
    ``weather_identity``, whose whole purpose was to get the weather into the old configuration-JSON
    key and which :attr:`weather_artifact_key` now does properly. The peak power itself is a field,
    but it holds a number only when a string-inverter family is simulated: then it decides the inverter
    model, the number of inverters and the string voltage, and with them the AC power. The series stays
    a *ratio*, which the component multiplies by the peak power in ``i_simulate``, so repricing a fuel
    or renaming a component still invalidates no physics result.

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

    #: The inverter's name in that database, or the value of a :class:`StringInverterFamily` member.
    inverter_name: str

    #: The array's installed peak power, in W, when it decides the series, and ``None`` otherwise
    #: (:func:`peak_power_decides_the_series`). A string-inverter family derives the model, the count
    #: and the string voltage from it; the per-module calculation of a named row, and an array without
    #: an inverter, do not read it, so it stays out of their key and arrays of every size share one entry.
    array_peak_power_in_watt: Optional[float]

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

    #: The same eight series over the weather's whole year, at the run's resolution. Payload, paired with
    #: :attr:`weather_artifact_key`, which names the whole year. A string layout reads the hottest cell
    #: temperature from it (:func:`hottest_cell_temperature_in_celsius`), so a January week designs its
    #: strings against the same summer as a full-year run.
    year_weather_series: PvWeatherSeries = field(metadata=KeyMaterial.PAYLOAD)

    #: The databases that carry module parameters, as opposed to inverter parameters. Used to refuse a
    #: configuration that names an inverter database where a module database belongs.
    MODULE_DATABASES: ClassVar[Tuple[PVLibModuleAndInverterEnum, ...]] = (
        PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE,
        PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE,
    )


def produce_pv_series(inputs: PvSeriesInputs) -> pd.DataFrame:
    """Produce the AC, the DC and the solar power ratio of the array for every timestep of the simulated period.

    Reads the module parameters and resolves the inverter first: a string-inverter family is checked
    against the database fields, a named row is read and refused when it is no microinverter. Then the
    string-inverter layout is derived when a family is simulated, and the plane-of-array irradiance is
    computed once (:func:`calculate_irradiance`). From it, the performance model the module database
    implies gives the DC and the AC power ratio in one vectorized pvlib call, and the global irradiance
    times the module area over the module peak power gives the solar power ratio; night timesteps, whose
    irradiance is NaN, give 0.0. All three go into the frame the cache stores. The result is a pure
    function of ``inputs``.

    An array of a family whose peak power is zero has no modules and no inverter: a rooftop share of zero
    is a valid configuration, so the three ratios are zero and no string-inverter layout is derived. The
    names are checked before that shortcut, so a misspelt module fails at every size.

    Args:
        inputs: the calculation's inputs.

    Returns:
        pd.DataFrame: one row per timestep, with the columns of :class:`PvSeriesColumn`: the AC power, the DC
            power and the solar power on the modules, each divided by the array's peak power.

    Raises:
        ValueError: if the weather payload does not cover exactly the requested number of timesteps --
            the artifact's length is key material, so producing a shorter or longer one would file a
            series under a key that promises another --, if the array's peak power is invalid
            (:func:`checked_array_peak_power_in_watt`), if a family names the wrong inverter database
            (:func:`refuse_a_family_outside_the_bundled_cec_file`), or if a named row is far larger
            than one module (:func:`refuse_a_named_row_larger_than_a_microinverter`).
        PVStringLayoutError: if no string of the modules fits the chosen inverter's voltage window.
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
    array_peak_power_in_watt = checked_array_peak_power_in_watt(inputs)
    module = read_module(inputs)
    inverter: Any = None
    if inputs.integrate_inverter and string_inverter_family_of(inputs.inverter_name) is not None:
        refuse_a_family_outside_the_bundled_cec_file(inputs)
    elif inputs.integrate_inverter:
        inverter = read_inverter(inputs)
        refuse_a_named_row_larger_than_a_microinverter(inputs, module, inverter)
    if array_peak_power_in_watt == 0.0:
        zeros = np.zeros(inputs.number_of_timesteps)
        return pd.DataFrame(
            {column.value: zeros.copy() for column in PvSeriesColumn},
            columns=[column.value for column in PvSeriesColumn],
        )
    layout = string_array_layout(inputs, module) if array_peak_power_in_watt is not None else None
    if layout is not None:
        inverter = layout.inverter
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
    power_ratios = simulate_fct(
        inputs=inputs, weather=weather, module=module, inverter=inverter, irradiance=irradiance, layout=layout
    )
    module_area_in_square_meter, module_peak_power_in_watt = module_area_and_peak_power(inputs, module)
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


def module_area_and_peak_power(inputs: PvSeriesInputs, module: Any) -> Tuple[float, float]:
    """Return the area and the peak power of one module, as its database states them.

    The peak power is the denominator of both ratios of the produced frame: the performance models divide the
    AC power by it (:func:`simulate_cec`, :func:`simulate_sandia`), :func:`produce_pv_series` the solar power.
    For example, the CEC module "Trina Solar TSM-435NE09RC.05" has 1.98 m² and 9.89 A times 44 V, 435.16 W.

    Args:
        inputs: the calculation's inputs; supplies the module database, which names the parameters.
        module: the module parameters from :func:`read_module`.

    Returns:
        Tuple[float, float]: the module's area in m² and its peak power in W.

    Raises:
        KeyError: if the module database is not one this producer implements.
    """
    if inputs.module_database == PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE:
        return float(module["A_c"]), float(module["I_mp_ref"] * module["V_mp_ref"])
    if inputs.module_database == PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE:
        return float(module["Area"]), float(module["Impo"] * module["Vmpo"])
    raise KeyError(f"The module database '{inputs.module_database}' is not available.")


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
    module_database = inputs.module_database
    module_name = inputs.module_name

    # get modules from pvlib database online
    # (TODO: test if this works, it has not been fully tested yet)
    if inputs.load_module_data is True:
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
        if module_database not in PvSeriesInputs.MODULE_DATABASES or inputs.module_database_path is None:
            raise KeyError(
                f"""The module database {module_database} is not integrated
                    in the PV component here."""
            )
        modules = pd.read_csv(inputs.module_database_path)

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


def cec_inverter_parameters(
    inputs: PvSeriesInputs, names: Sequence[str], required_columns: Sequence[str]
) -> Dict[str, Dict[str, float]]:
    """Return the named rows of the bundled CEC inverter CSV as numeric parameter mappings, in W and V.

    The file lists one inverter per row with a ``Name`` column. Reading the family's rows here rather
    than duplicating their sizes keeps the layout on the same numbers the inverter model later runs
    on. pvlib's online copy uses different row names and cannot stand in for this file. Each name must
    occur exactly once, and each required column must be a finite number: a blank cell would become NaN
    and then a year of 0 W AC.

    Args:
        inputs: the calculation's inputs; supplies the bundled file's path.
        names: the database row names to read.
        required_columns: the columns that must hold a finite number in every row read, for example
            :attr:`StringInverterDesign.INVERTER_MODEL_COLUMNS`.

    Returns:
        Dict[str, Dict[str, float]]: one parameter mapping per name. Non-numeric database columns that are
            not required, such as the CEC test date, become NaN, as they do in :func:`read_inverter`.

    Raises:
        KeyError: if the bundled file is unavailable, or a name is missing from it or listed twice.
        ValueError: if a required column of a row read is blank or not a number.
    """
    if inputs.inverter_database_path is None:
        raise KeyError(
            f"The CEC inverter rows {list(names)} are read from the bundled CEC inverter CSV, and no path to it "
            f"was given (inverter_database {inputs.inverter_database.value}, load_module_data "
            f"{inputs.load_module_data})."
        )
    frame = pd.read_csv(inputs.inverter_database_path)
    rows = frame.loc[frame["Name"].isin(names)].copy()
    counts = rows["Name"].value_counts()
    missing = sorted(set(names) - set(counts.index))
    duplicated = sorted(str(name) for name, count in counts.items() if count > 1)
    if missing or duplicated:
        raise KeyError(
            f"The inverter database {inputs.inverter_database_path} must list each of these rows exactly once; "
            f"missing: {missing}, listed more than once: {duplicated}."
        )
    for column in rows.columns:
        if column != "Name":
            rows[column] = pd.to_numeric(rows[column], errors="coerce")
    parameters = {
        str(record.pop("Name")): {key: float(value) for key, value in record.items()}
        for record in rows.to_dict(orient="records")
    }
    for name, row in parameters.items():
        refuse_blank_inverter_parameters(name, row, required_columns)
    return parameters


def refuse_blank_inverter_parameters(name: str, parameters: Mapping[str, Any], required_columns: Sequence[str]) -> None:
    """Refuse an inverter row whose required columns are not all finite numbers.

    pvlib's Sandia inverter model turns a NaN parameter into a NaN AC power, which the producer maps to 0 W,
    so a blank ``C0`` in the database would silently give a year without output. For example, a row whose
    ``Pnt`` cell is empty is refused with the row's name and the column.

    Args:
        name: the row's name in its database, for the message.
        parameters: the row's parameters, by column.
        required_columns: the columns that must hold a finite number.

    Raises:
        ValueError: if a required column is missing, blank or not finite.
    """
    blank = [column for column in required_columns if column not in parameters or not np.isfinite(float(parameters[column]))]
    if blank:
        raise ValueError(f"The inverter row {name!r} has no finite value in {blank}; the inverter model needs every one of them.")


def read_inverter(inputs: PvSeriesInputs) -> Any:
    """Get the inverter parameters from the pvlib database named by the inputs.

    Args:
        inputs: the calculation's inputs; supplies the database, the inverter name and, for the bundled
            files, the path to read.

    Returns:
        Any: the inverter parameters.

    Raises:
        KeyError: if the database is not one this producer implements, or holds no inverter of that name.
        ValueError: if a column the inverter model reads is blank in that row.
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
            # see docs: https://pvlib-python.readthedocs.io/en/v0.9.0/generated/pvlib.pvsystem.retrieve_sam.html  # noqa: E501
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

        elif inverter_database == PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE:
            inverter = cec_inverter_parameters(inputs, [inverter_name], StringInverterDesign.INVERTER_MODEL_COLUMNS)[
                inverter_name
            ]

        else:
            raise KeyError(
                f"""The inverter database {inverter_database} is not
                    integrated in the PV component here."""
            )

    refuse_blank_inverter_parameters(inverter_name, inverter, StringInverterDesign.INVERTER_MODEL_COLUMNS)
    return inverter


def string_inverter_family_of(inverter_name: str) -> Optional[StringInverterFamily]:
    """Return the string-inverter family a configuration name selects, or None for a database row.

    Args:
        inverter_name: the value of :attr:`PvSeriesInputs.inverter_name`.

    Returns:
        Optional[StringInverterFamily]: the family, or None when the name is a row of the inverter
            database and the per-module calculation applies.
    """
    for family in StringInverterFamily:
        if family.value == inverter_name:
            return family
    return None


def peak_power_decides_the_series(inverter_name: str, integrate_inverter: bool) -> bool:
    """Return whether the array's peak power changes the produced ratios, and so belongs in the key.

    Only a simulated string-inverter family reads it: the model, the number of inverters and the string
    voltage follow from it. A named row is one microinverter per module, and without an inverter the AC
    ratio is the module's DC ratio; in both cases the ratio is the same for every array size. The component
    passes ``None`` as the peak power whenever this is false, so arrays of all sizes share one cache entry.

    Args:
        inverter_name: the value of :attr:`PvSeriesInputs.inverter_name`.
        integrate_inverter: the value of :attr:`PvSeriesInputs.integrate_inverter`.

    Returns:
        bool: True for a family with the inverter simulated, False otherwise.
    """
    return integrate_inverter and string_inverter_family_of(inverter_name) is not None


def checked_array_peak_power_in_watt(inputs: PvSeriesInputs) -> Optional[float]:
    """Return the array's peak power after checking that it is present exactly when it decides the series.

    When :func:`peak_power_decides_the_series` is true the peak power must be a finite number of at least
    0 W; otherwise it must be ``None``, because a number there would split one cache entry into one per
    array size. A NaN typed into a configuration would otherwise die later in ``math.ceil`` without naming
    the field.

    Args:
        inputs: the calculation's inputs.

    Returns:
        Optional[float]: the peak power in W, or None when it does not decide the series.

    Raises:
        ValueError: if the peak power is missing for a family, given for a named row or without an inverter,
            negative, or not finite.
    """
    peak_power_in_watt = inputs.array_peak_power_in_watt
    if not peak_power_decides_the_series(inputs.inverter_name, inputs.integrate_inverter):
        if peak_power_in_watt is not None:
            raise ValueError(
                f"The array's peak power ({peak_power_in_watt} W) does not decide the series of inverter "
                f"{inputs.inverter_name!r} with integrate_inverter {inputs.integrate_inverter}, so it must be None "
                "to keep it out of the cache key."
            )
        return None
    if peak_power_in_watt is None:
        raise ValueError(
            f"The string-inverter family {inputs.inverter_name!r} derives its inverters from the array's peak power, "
            "so array_peak_power_in_watt must be a number, not None."
        )
    if not math.isfinite(peak_power_in_watt):
        raise ValueError(f"The array's peak power must be a finite number of watts, not {peak_power_in_watt}.")
    if peak_power_in_watt < 0.0:
        raise ValueError(f"The array's peak power cannot be negative: {peak_power_in_watt} W.")
    return peak_power_in_watt


def refuse_a_family_outside_the_bundled_cec_file(inputs: PvSeriesInputs) -> None:
    """Refuse a string-inverter family combined with another inverter database or with online data.

    A family's rows are rows of the bundled CEC inverter CSV, so the configuration must say
    ``inverter_database: CEC_INVERTER_DATABASE`` and ``load_module_data: false``. Any other combination
    used to fail with a bare ``KeyError: 'Name'`` (the Sandia file has no such column) or with a message
    blaming the wrong field.

    Args:
        inputs: the calculation's inputs; supplies the inverter name, database and ``load_module_data``.

    Raises:
        ValueError: if the inputs name a family and either field has another value; the message names both.
    """
    if string_inverter_family_of(inputs.inverter_name) is None:
        return
    if inputs.inverter_database != PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE or inputs.load_module_data:
        raise ValueError(
            f"The string-inverter family {inputs.inverter_name!r} is read from the bundled CEC inverter CSV, so it "
            f"needs inverter_database {PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE.value} and load_module_data "
            f"false; this configuration has inverter_database {inputs.inverter_database.value} and "
            f"load_module_data {inputs.load_module_data}."
        )


def refuse_a_named_row_larger_than_a_microinverter(inputs: PvSeriesInputs, module: Any, inverter: Mapping[str, Any]) -> None:
    """Refuse a named inverter row whose rated AC power is far above one module's peak power.

    A named row runs the per-module calculation: one module's DC power at one module's voltage into the
    row, scaled to the array. That is right for a microinverter, one per module, and wrong for a string
    inverter, which would run at a few percent of its load and lose a quarter of the energy. A row with
    ``Paco`` above :attr:`StringInverterDesign.MAX_NAMED_ROW_PACO_PER_MODULE_PEAK_POWER` times the module's
    peak power is therefore refused, and the message points to the string-inverter family. For example,
    "SMA America: STP20000TL-US-10 [480V]" (20 000 W) behind a 435.16 W module is refused; the Enphase
    IQ8P (475 W) passes.

    Args:
        inputs: the calculation's inputs; supplies the inverter's and the module's names and database.
        module: the module parameters from :func:`read_module`.
        inverter: the named row's parameters from :func:`read_inverter`.

    Raises:
        ValueError: if the row's ``Paco`` exceeds the limit; the message names the row, its ``Paco`` and
            the module's peak power.
    """
    _, module_peak_power_in_watt = module_area_and_peak_power(inputs, module)
    rated_ac_power_in_watt = float(inverter["Paco"])
    limit_in_watt = StringInverterDesign.MAX_NAMED_ROW_PACO_PER_MODULE_PEAK_POWER * module_peak_power_in_watt
    if rated_ac_power_in_watt > limit_in_watt:
        raise ValueError(
            f"The named inverter row {inputs.inverter_name!r} has Paco {rated_ac_power_in_watt:.1f} W, more than "
            f"{StringInverterDesign.MAX_NAMED_ROW_PACO_PER_MODULE_PEAK_POWER:g} times the {module_peak_power_in_watt:.2f} W "
            f"peak power of the module {inputs.module_name!r}. A named row is a microinverter, one per module; for a "
            f"string inverter name the family {StringInverterFamily.HOUSEHOLD_STRING_INVERTERS.value!r} instead."
        )


def cell_temperature_in_celsius(inputs: PvSeriesInputs, weather: PvWeatherSeries, poa_global: Any) -> np.ndarray:
    """Return the modules' cell temperature per timestep, in °C, from the cell-temperature model of the module database.

    The CEC single-diode model runs with the PVsyst cell temperature (:data:`PVSYST_CELL_PARAMETERS`), the
    Sandia model with the SAPM one (:data:`SAPM_CELL_PARAMETERS`). Both read the plane-of-array global
    irradiance, the air temperature and the wind speed; night timesteps, whose irradiance is NaN, give NaN.

    Args:
        inputs: the calculation's inputs; names the module database.
        weather: the weather series, one value per timestep.
        poa_global: the plane-of-array global irradiance per timestep, in W/m².

    Returns:
        np.ndarray: the cell temperature per timestep, in °C.

    Raises:
        KeyError: if the module database is not one this producer implements.
    """
    with np.errstate(invalid="ignore", divide="ignore"):
        if inputs.module_database == PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE:
            return np.asarray(
                pvlib.temperature.pvsyst_cell(poa_global, weather.temperature, weather.wind_speed, **PVSYST_CELL_PARAMETERS),
                dtype=float,
            )
        if inputs.module_database == PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE:
            return np.asarray(
                pvlib.temperature.sapm_cell(poa_global, weather.temperature, weather.wind_speed, **SAPM_CELL_PARAMETERS),
                dtype=float,
            )
    raise KeyError(f"The module database '{inputs.module_database}' is not available.")


def hottest_cell_temperature_in_celsius(inputs: PvSeriesInputs) -> float:
    """Return the hottest cell temperature of the weather year, in °C: the hot-cell design temperature of a string.

    The string's MPP voltage is lowest when its cells are hottest, and it must stay above the inverter's
    lower MPPT limit then. Rather than a constant, this takes the producer's own cell-temperature model
    (:func:`cell_temperature_in_celsius`) over the whole weather year (:attr:`PvSeriesInputs.year_weather_series`),
    so a run over a January week designs against the same summer as a full-year run. For example, the
    default rooftop array on the Aachen test reference year reaches about 60 °C.

    Args:
        inputs: the calculation's inputs; supplies the array's orientation, the module database and the
            year's weather.

    Returns:
        float: the highest cell temperature of the year, in °C.

    Raises:
        ValueError: if the year's weather has no daylight timestep, so no cell temperature exists.
    """
    year = inputs.year_weather_series
    with np.errstate(invalid="ignore", divide="ignore"):
        poa_global = np.asarray(calculate_irradiance(inputs, year)[0]["poa_global"], dtype=float)
    temperatures_in_celsius = cell_temperature_in_celsius(inputs, year, poa_global)
    if not np.isfinite(temperatures_in_celsius).any():
        raise ValueError("The weather year handed to the PV producer has no daylight timestep, so no cell temperature exists.")
    return float(np.nanmax(temperatures_in_celsius))


def module_mpp_voltage_at_cell_temperature_in_volt(
    inputs: PvSeriesInputs, module: Any, temperature_in_celsius: Any
) -> np.ndarray:
    """Return a module's MPP voltage at a cell temperature, in V, from its database's voltage coefficient.

    The Sandia database gives ``Vmpo`` at 25 °C and ``Bvmpo``, the MPP voltage's coefficient in V/°C. The CEC
    database gives ``V_mp_ref`` at 25 °C but no MPP voltage coefficient, so the open-circuit voltage's
    ``beta_oc`` in V/°C stands in for it (the usual design approximation; the CEC module table of NREL's SAM
    is the source of both values). For the default Trina module (44 V, -0.1318 V/°C) this gives 38.07 V at
    70 °C and 48.61 V at -10 °C, against 37.35 V and 49.21 V from the module's own single-diode model at
    1000 W/m² (+1.9 % and -1.2 %). A scalar temperature gives a zero-dimensional array that converts to a
    float; a series of temperatures gives one voltage per timestep.

    Args:
        inputs: the calculation's inputs; names the module database.
        module: the module parameters from :func:`read_module`.
        temperature_in_celsius: one cell temperature or an array of them, in °C.

    Returns:
        The MPP voltage in V, an array matching the temperature.

    Raises:
        KeyError: if the module database is not one this producer implements.
    """
    design = StringInverterDesign
    difference_in_kelvin = np.asarray(temperature_in_celsius, dtype=float) - design.STC_CELL_TEMPERATURE_IN_CELSIUS
    if inputs.module_database == PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE:
        return float(module["V_mp_ref"]) + float(module["beta_oc"]) * difference_in_kelvin
    if inputs.module_database == PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE:
        return float(module["Vmpo"]) + float(module["Bvmpo"]) * difference_in_kelvin
    raise KeyError(f"The module database '{inputs.module_database}' is not available.")


def module_voltages_in_volt(inputs: PvSeriesInputs, module: Any, hot_cell_temperature_in_celsius: float) -> ModuleVoltagesInVolt:
    """Return the module voltages a string has to fit, at the three design cell temperatures, in V.

    The MPP voltage is checked at standard test conditions and at the hottest cell temperature of the
    weather year; the open-circuit voltage is checked at the cold-design temperature, where it is highest.
    The CEC database gives ``V_oc_ref`` and ``beta_oc`` in V/°C, the Sandia database ``Voco`` and ``Bvoco``.

    Args:
        inputs: the calculation's inputs; names the module database.
        module: the module parameters from :func:`read_module`.
        hot_cell_temperature_in_celsius: the hot-cell design temperature, in °C
            (:func:`hottest_cell_temperature_in_celsius`).

    Returns:
        ModuleVoltagesInVolt: the MPP voltage at 25 °C and at the hot cells, and the open-circuit voltage at
            -10 °C, in V.

    Raises:
        KeyError: if the module database is not one this producer implements.
    """
    design = StringInverterDesign
    mpp_at_stc_in_volt = float(module_mpp_voltage_at_cell_temperature_in_volt(inputs, module, design.STC_CELL_TEMPERATURE_IN_CELSIUS))
    mpp_at_hot_cells_in_volt = float(module_mpp_voltage_at_cell_temperature_in_volt(inputs, module, hot_cell_temperature_in_celsius))
    cold_difference_in_kelvin = design.COLD_CELL_TEMPERATURE_IN_CELSIUS - design.STC_CELL_TEMPERATURE_IN_CELSIUS
    if inputs.module_database == PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE:
        open_circuit_at_stc_in_volt, beta_oc = float(module["V_oc_ref"]), float(module["beta_oc"])
    elif inputs.module_database == PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE:
        open_circuit_at_stc_in_volt, beta_oc = float(module["Voco"]), float(module["Bvoco"])
    else:
        raise KeyError(f"The module database '{inputs.module_database}' is not available.")
    return ModuleVoltagesInVolt(
        mpp_at_stc_in_volt=mpp_at_stc_in_volt,
        mpp_at_hot_cells_in_volt=mpp_at_hot_cells_in_volt,
        open_circuit_at_cold_in_volt=open_circuit_at_stc_in_volt + beta_oc * cold_difference_in_kelvin,
    )


def modules_per_string_in_array(*, module_voltages: ModuleVoltagesInVolt, inverter: Mapping[str, float]) -> int:
    """Return how many modules fit in one string of an inverter's DC-voltage window.

    A string is valid when its MPP voltage at the hottest cells is at or above ``Mppt_low``, at 25 °C at or
    below ``Mppt_high``, and its open-circuit voltage at -10 °C at or below ``Vdcmax``. Of the valid lengths
    the one whose STC voltage is closest to ``Vdco`` is chosen: the Sandia inverter model's efficiency
    is fitted at that voltage. For example, a 44 V module (38.1 V hot, 56.8 V open-circuit cold) on a
    380 to 800 V, 800 V inverter with ``Vdco`` of 695 V admits 10 to 14 modules and gives 14; on a 100 to
    480 V inverter with ``Vdco`` of 370 V it admits 3 to 8 and gives 8.

    Args:
        module_voltages: the module's design voltages, in V.
        inverter: the inverter parameters, with ``Mppt_low``, ``Mppt_high``, ``Vdcmax`` and ``Vdco`` in V.

    Returns:
        int: the number of modules in series.

    Raises:
        PVStringLayoutError: if no string length satisfies all three limits; the message names the limits.
    """
    mppt_low_in_volt, mppt_high_in_volt = float(inverter["Mppt_low"]), float(inverter["Mppt_high"])
    max_dc_voltage_in_volt, nominal_dc_voltage_in_volt = float(inverter["Vdcmax"]), float(inverter["Vdco"])
    shortest = math.ceil(mppt_low_in_volt / module_voltages.mpp_at_hot_cells_in_volt)
    longest = min(
        math.floor(mppt_high_in_volt / module_voltages.mpp_at_stc_in_volt),
        math.floor(max_dc_voltage_in_volt / module_voltages.open_circuit_at_cold_in_volt),
    )
    if shortest > longest:
        raise PVStringLayoutError(
            f"No string of these modules fits the inverter's DC-voltage window: at the hottest cells one module gives "
            f"{module_voltages.mpp_at_hot_cells_in_volt:.2f} V, so {shortest} modules are needed for "
            f"Mppt_low {mppt_low_in_volt:.2f} V; at 25 °C and -10 °C at most {longest} modules fit "
            f"Mppt_high {mppt_high_in_volt:.2f} V and Vdcmax {max_dc_voltage_in_volt:.2f} V "
            f"(open-circuit cold {module_voltages.open_circuit_at_cold_in_volt:.2f} V per module)."
        )
    target = nominal_dc_voltage_in_volt / module_voltages.mpp_at_stc_in_volt
    return min(range(shortest, longest + 1), key=lambda count: abs(count - target))


def choose_inverters(peak_power_in_watt: float, models: Sequence[InverterModelRating]) -> InverterChoice:
    """Return the model and number of inverters for an array, by the owner's rule of 2026-12-14 (PR #1378).

    Among the layouts whose DC/AC ratio (peak power over the inverters' summed ``Paco``) lies inside 1.0 to
    1.2, the rule takes the fewest inverters, then a three-phase model over a single-phase one, then the
    ratio closest to 1.1. When no layout of the family lies inside the window, it takes the one whose ratio
    is closest to 1.1 (then fewer inverters, then three-phase), so no array size is ever refused. For
    example, 10 kWp gets one Fronius Symo 10.0-3 at 1.0005, 4 747.2 W one Sunny Boy 3.8 at 1.249 (outside
    the window), and 2 kWp one Sunny Boy 3.0 at 0.667.

    Args:
        peak_power_in_watt: the array's peak power, in W; positive.
        models: the family's models with their ``Paco`` and phases.

    Returns:
        InverterChoice: the model, the count, the realized ratio, the phases and whether the ratio lies
            inside the window.

    Raises:
        ValueError: if the peak power is not positive or no model is given.
    """
    if not peak_power_in_watt > 0.0 or not models:
        raise ValueError(f"An inverter choice needs a positive peak power and at least one model, not {peak_power_in_watt} W and {len(models)}.")
    design = StringInverterDesign
    smallest_in_watt = min(model.rated_ac_power_in_watt for model in models)
    largest_in_watt = max(model.rated_ac_power_in_watt for model in models)
    first_count = max(1, math.ceil(peak_power_in_watt / (design.MAX_DC_AC_RATIO * largest_in_watt)))
    last_count = max(first_count, math.ceil(peak_power_in_watt / (design.MIN_DC_AC_RATIO * smallest_in_watt)))

    def ratio(model: InverterModelRating, count: int) -> float:
        return peak_power_in_watt / (count * model.rated_ac_power_in_watt)

    def single_phase(model: InverterModelRating) -> bool:
        return model.phases is InverterPhases.SINGLE_PHASE

    for count in range(first_count, last_count + 1):
        fitting = [model for model in models if design.MIN_DC_AC_RATIO <= ratio(model, count) <= design.MAX_DC_AC_RATIO]
        if fitting:
            best = min(fitting, key=lambda model: (single_phase(model), abs(ratio(model, count) - design.TARGET_DC_AC_RATIO)))
            return InverterChoice(best.name, count, ratio(best, count), best.phases, True)
    layouts = [(model, count) for count in range(1, last_count + 1) for model in models]
    best, count = min(
        layouts,
        key=lambda layout: (abs(ratio(*layout) - design.TARGET_DC_AC_RATIO), layout[1], single_phase(layout[0])),
    )
    return InverterChoice(best.name, count, ratio(best, count), best.phases, False)


def family_parameters_and_choice(
    inputs: PvSeriesInputs, family: StringInverterFamily, peak_power_in_watt: float
) -> Tuple[Dict[str, Dict[str, float]], InverterChoice]:
    """Read a family's rows from the bundled CEC file and choose the model and count for an array.

    Every row must carry finite inverter-model and voltage-window columns. The choice is
    :func:`choose_inverters` over the rows' ``Paco`` and the phases :attr:`StringInverterDesign.FAMILY_MODELS`
    states.

    Args:
        inputs: the calculation's inputs; supplies the bundled file's path.
        family: the family to read.
        peak_power_in_watt: the array's peak power, in W; positive.

    Returns:
        Tuple[Dict[str, Dict[str, float]], InverterChoice]: the family's rows by name, and the choice.

    Raises:
        KeyError: if the file is unavailable, or lacks a family row or lists it twice.
        ValueError: if a family row has a blank column the layout or the inverter model reads.
    """
    design = StringInverterDesign
    family_models = design.FAMILY_MODELS[family]
    parameters = cec_inverter_parameters(
        inputs, [model.name for model in family_models], design.INVERTER_MODEL_COLUMNS + design.VOLTAGE_WINDOW_COLUMNS
    )
    ratings = [InverterModelRating(model.name, parameters[model.name]["Paco"], model.phases) for model in family_models]
    return parameters, choose_inverters(peak_power_in_watt, ratings)


def inverter_choice_of(inputs: PvSeriesInputs) -> Optional[InverterChoice]:
    """Return the inverters a run's array gets, without simulating it, or None when no layout is derived.

    The component calls this on every preparation, cache hit or miss, and logs :meth:`InverterChoice.sentence`,
    so every run records which inverters it used. It reads only the inverter file, not the module or the
    weather. No layout is derived for a named row, without an inverter, or for an array of 0 W.

    Args:
        inputs: the calculation's inputs.

    Returns:
        Optional[InverterChoice]: the choice, or None.

    Raises:
        ValueError: as :func:`checked_array_peak_power_in_watt` and
            :func:`refuse_a_family_outside_the_bundled_cec_file` do, or for a blank family row.
        KeyError: if the file is unavailable, or lacks a family row or lists it twice.
    """
    peak_power_in_watt = checked_array_peak_power_in_watt(inputs)
    family = string_inverter_family_of(inputs.inverter_name)
    if peak_power_in_watt is None or peak_power_in_watt == 0.0 or family is None:
        return None
    refuse_a_family_outside_the_bundled_cec_file(inputs)
    return family_parameters_and_choice(inputs, family, peak_power_in_watt)[1]


def string_array_layout(inputs: PvSeriesInputs, module: Any) -> StringArrayLayout:
    """Return the inverters and the series wiring of one array, derived from its peak power.

    The family's rows are read from the bundled CEC file, :func:`choose_inverters` picks the model and the
    count (:func:`family_parameters_and_choice`), and :func:`modules_per_string_in_array` the string length,
    checked at the hottest cell temperature of the weather year (:func:`hottest_cell_temperature_in_celsius`).
    The component logs the choice (:func:`inverter_choice_of`), as a warning when the DC/AC ratio lies outside
    1.0 to 1.2. An array with no modules at all has no inverter to lay out: :func:`produce_pv_series` returns
    its zero ratios before calling this function.

    Args:
        inputs: the calculation's inputs; supplies the family, the array's peak power, the database and the
            year's weather.
        module: the module parameters from :func:`read_module`.

    Returns:
        StringArrayLayout: the model, its count, the realized DC/AC ratio and the voltages.

    Raises:
        PVStringLayoutError: if the peak power is not positive, or no string of the modules fits the chosen
            inverter's voltage window; each message names the numbers.
        KeyError: if the inputs name no family, or the database lacks a family model or lists it twice.
        ValueError: if a family row has a blank column the layout or the inverter model reads.
    """
    family = string_inverter_family_of(inputs.inverter_name)
    if family is None:
        raise KeyError(f"The inverter name {inputs.inverter_name!r} names no string-inverter family.")
    peak_power_in_watt = inputs.array_peak_power_in_watt
    if peak_power_in_watt is None or not peak_power_in_watt > 0.0:
        raise PVStringLayoutError(f"A string-inverter array needs a positive peak power, not {peak_power_in_watt} W.")
    parameters, choice = family_parameters_and_choice(inputs, family, peak_power_in_watt)
    inverter = parameters[choice.inverter_name]
    hottest_in_celsius = hottest_cell_temperature_in_celsius(inputs)
    module_voltages = module_voltages_in_volt(inputs, module, hottest_in_celsius)
    modules_per_string = modules_per_string_in_array(module_voltages=module_voltages, inverter=inverter)
    return StringArrayLayout(
        array_peak_power_in_watt=peak_power_in_watt,
        inverter_name=choice.inverter_name,
        inverter=inverter,
        number_of_inverters=choice.number_of_inverters,
        phases=choice.phases,
        modules_per_string=modules_per_string,
        dc_ac_ratio=choice.dc_ac_ratio,
        hottest_cell_temperature_in_celsius=hottest_in_celsius,
        string_mpp_at_stc_in_volt=modules_per_string * module_voltages.mpp_at_stc_in_volt,
        string_mpp_at_hot_cells_in_volt=modules_per_string * module_voltages.mpp_at_hot_cells_in_volt,
        string_open_circuit_at_cold_in_volt=modules_per_string * module_voltages.open_circuit_at_cold_in_volt,
        mppt_low_in_volt=float(inverter["Mppt_low"]),
        mppt_high_in_volt=float(inverter["Mppt_high"]),
        max_dc_voltage_in_volt=float(inverter["Vdcmax"]),
    )


def array_dc_and_ac_power_ratios(
    *,
    layout: StringArrayLayout,
    inverter: Mapping[str, float],
    module_peak_power_in_watt: float,
    string_voltage_in_volt: np.ndarray,
    module_dc_power_in_watt: np.ndarray,
) -> ArrayPowerRatios:
    """Return the DC and AC power ratio of an array behind its string inverters, NaN-free.

    One module's MPP power is scaled by the array's number of modules and split equally over the
    inverters; the string's MPP voltage is the voltage at their DC input. pvlib's Sandia inverter
    model therefore sees the array's DC power at the string's voltage, and its ``Paco`` clips the AC
    power. The AC power of every inverter, standby draw included, is summed before dividing by the
    array's peak power. NaN, which pvlib gives at night, becomes 0.0. A layout exists only when the
    inverter is simulated, so the inverter model always runs here.

    Args:
        layout: the derived inverter count and string length, and the array's peak power.
        inverter: the selected inverter's parameters.
        module_peak_power_in_watt: one module's peak power, in W.
        string_voltage_in_volt: the string's MPP voltage per timestep, in V.
        module_dc_power_in_watt: one module's DC power per timestep, in W.

    Returns:
        ArrayPowerRatios: the DC and the AC power ratio per timestep.
    """
    number_of_modules = layout.array_peak_power_in_watt / module_peak_power_in_watt
    dc_power_in_watt = np.asarray(module_dc_power_in_watt, dtype=float) * number_of_modules
    dc_power_ratio = np.nan_to_num(dc_power_in_watt / layout.array_peak_power_in_watt, nan=0.0, posinf=0.0, neginf=0.0)
    dc_power_per_inverter_in_watt = dc_power_in_watt / layout.number_of_inverters
    ac_power_per_inverter_in_watt = np.asarray(
        pvlib.inverter.sandia(
            inverter=inverter, v_dc=np.asarray(string_voltage_in_volt, dtype=float), p_dc=dc_power_per_inverter_in_watt
        ),
        dtype=float,
    )
    ac_power_in_watt = (
        np.nan_to_num(ac_power_per_inverter_in_watt, nan=0.0, posinf=0.0, neginf=0.0) * layout.number_of_inverters
    )
    return ArrayPowerRatios(dc_power_ratios=dc_power_ratio, ac_power_ratios=ac_power_in_watt / layout.array_peak_power_in_watt)


def inverter_input_voltage_in_volt(
    inputs: PvSeriesInputs,
    module: Any,
    layout: Optional[StringArrayLayout],
    cell_temperatures_in_celsius: Any,
    module_mpp_voltage_in_volt: np.ndarray,
) -> np.ndarray:
    """Return the DC voltage at the inverter's input per timestep, in V.

    The performance model's own MPP voltage is used for an explicitly named inverter. A string
    inverter is fed the string's voltage from the rule its string was designed with
    (:func:`module_mpp_voltage_at_cell_temperature_in_volt`), times the modules per string. The rule
    follows the cell temperature but not the irradiance; using the single-diode MPP voltage instead
    changes the clear-sky day's AC energy of the 10 and 22 kWp arrays by 0.02 %.

    Args:
        inputs: the calculation's inputs; names the module database.
        module: the module parameters from :func:`read_module`.
        layout: the array layout, or None for one module per explicitly named inverter.
        cell_temperatures_in_celsius: the module's cell temperature per timestep, in °C.
        module_mpp_voltage_in_volt: the performance model's module MPP voltage per timestep, in V.

    Returns:
        np.ndarray: the DC voltage per timestep, in V.
    """
    if layout is None:
        return np.asarray(module_mpp_voltage_in_volt, dtype=float)
    module_voltage_in_volt = np.asarray(
        module_mpp_voltage_at_cell_temperature_in_volt(inputs, module, cell_temperatures_in_celsius), dtype=float
    )
    return module_voltage_in_volt * layout.modules_per_string


def simulate_sandia(
    inputs: PvSeriesInputs,
    weather: PvWeatherSeries,
    module: Any,
    inverter: Any,
    irradiance: Tuple[Dict[str, Any], np.ndarray, np.ndarray],
    layout: Optional[StringArrayLayout] = None,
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
        inverter: the inverter parameters from :func:`read_inverter`.
        irradiance: the plane-of-array irradiance components, the relative airmass and the angle of
            incidence from :func:`calculate_irradiance`, computed once by :func:`produce_pv_series`.
        layout: the string-inverter layout, or None for an explicitly named per-module inverter.

    Returns:
        ArrayPowerRatios: the DC and the AC power ratio per timestep, NaN-free.
    """
    poa_irrad, airmass, aoi = irradiance
    _, module_peak_power_in_watt = module_area_and_peak_power(inputs, module)
    pvtemps = cell_temperature_in_celsius(inputs, weather, poa_irrad["poa_global"])
    with np.errstate(invalid="ignore", divide="ignore"):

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
            dc_voltage_in_volt=inverter_input_voltage_in_volt(
                inputs, module, layout, pvtemps, np.asarray(sapm_out["v_mp"], dtype=float)
            ),
            dc_power_in_watt=np.asarray(sapm_out["p_mp"], dtype=float),
            module_peak_power_in_watt=module_peak_power_in_watt,
            layout=layout,
        )


def dc_and_ac_power_ratios(
    inputs: PvSeriesInputs,
    inverter: Any,
    dc_voltage_in_volt: np.ndarray,
    dc_power_in_watt: np.ndarray,
    module_peak_power_in_watt: float,
    layout: Optional[StringArrayLayout] = None,
) -> ArrayPowerRatios:
    """Return the DC and the AC power ratio of one module or of a whole array, NaN-free.

    Without a layout this is one module behind an explicitly named inverter: the DC power ratio is the
    module's DC power over its peak power, and the AC power ratio is what pvlib's Sandia inverter model
    makes of that DC power and voltage, over the same peak power. For example, 380 W DC at 40 V into an
    Enphase IQ8P give 0.873 DC and 0.850 AC per watt peak of a 435.16 W module; below the inverter's
    start-up power (1.87 W DC) the AC power is its standby draw, -0.045 W. With a layout the array's DC
    power and string voltage go to :func:`array_dc_and_ac_power_ratios` instead; a layout exists only with the
    inverter simulated. Without one, ``integrate_inverter`` false makes AC equal DC. NaN, which pvlib gives at
    night, becomes 0.0 in both cases.
    When the inverter clips at its rated AC power, pvlib still reports the maximum power point as the DC
    power, so the clipped energy counts as inverter loss rather than as module loss.

    Args:
        inputs: the calculation's inputs; supplies whether the inverter counts.
        inverter: the inverter parameters from :func:`read_inverter`, or None without an inverter.
        dc_voltage_in_volt: the DC voltage at the inverter's input per timestep, in V; one module's MPP
            voltage without a layout, the string's voltage with one.
        dc_power_in_watt: one module's power at its maximum power point per timestep, in W.
        module_peak_power_in_watt: the module's peak power, in W, which both ratios divide by.
        layout: the array's string-inverter layout, or None for the per-module calculation.

    Returns:
        ArrayPowerRatios: the DC and the AC power ratio per timestep.
    """
    if layout is not None:
        return array_dc_and_ac_power_ratios(
            layout=layout,
            inverter=inverter,
            module_peak_power_in_watt=module_peak_power_in_watt,
            string_voltage_in_volt=dc_voltage_in_volt,
            module_dc_power_in_watt=dc_power_in_watt,
        )
    with np.errstate(invalid="ignore", divide="ignore"):
        dc_power_ratio = dc_power_in_watt / module_peak_power_in_watt
        dc_power_ratio = np.where(np.isnan(dc_power_ratio), 0.0, dc_power_ratio)
        if not inputs.integrate_inverter:
            return ArrayPowerRatios(dc_power_ratios=dc_power_ratio, ac_power_ratios=dc_power_ratio.copy())
        inverter_load_in_watt = np.asarray(
            pvlib.inverter.sandia(inverter=inverter, v_dc=dc_voltage_in_volt, p_dc=dc_power_in_watt), dtype=float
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
    layout: Optional[StringArrayLayout] = None,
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
        inverter: the inverter parameters from :func:`read_inverter`.
        irradiance: the plane-of-array irradiance components, the relative airmass and the angle of
            incidence from :func:`calculate_irradiance`, computed once by :func:`produce_pv_series`. Only
            the irradiance components are used.
        layout: the string-inverter layout, or None for an explicitly named per-module inverter.

    Returns:
        ArrayPowerRatios: the DC and the AC power ratio per timestep, NaN-free.
    """
    poa_irrad = irradiance[0]
    _, module_peak_power_in_watt = module_area_and_peak_power(inputs, module)
    pvtemps = cell_temperature_in_celsius(inputs, weather, poa_irrad["poa_global"])
    with np.errstate(invalid="ignore", divide="ignore"):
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
                dc_voltage_in_volt=inverter_input_voltage_in_volt(
                    inputs, module, layout, pvtemps[valid], np.asarray(mp["v_mp"], dtype=float)
                ),
                dc_power_in_watt=np.asarray(mp["p_mp"], dtype=float),
                module_peak_power_in_watt=module_peak_power_in_watt,
                layout=layout,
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

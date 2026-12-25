"""Numeric bounds table and derived-bound checks for RenoVisor calculation requests (D35).

Holds :class:`Bound`, :class:`BoundsTable`, and the derived-quantity range checks (summed
photovoltaic face-record power and summed solar-thermal collector area) so ``request.py`` stays
below its file-size ceiling while keeping ``Bound`` and ``Bounds`` re-exported from
:mod:`hisim.renovisor.request`.
"""

import math
from dataclasses import dataclass
from typing import Any, Callable, ClassVar, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union, cast

from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.pv_arrays import ArrayWork, PvArray, PvInstallation


def is_number(value: Any) -> bool:
    """Return whether a value is an int or a float, a boolean never being one."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def as_float(value: Union[int, float]) -> float:
    """Return a number of the request as a float, an integer too large for one as infinity of its sign.

    Example: ``as_float(3)`` is ``3.0``, ``as_float(-10**400)`` is ``-inf``.
    Python reads any number of digits into an ``int``, and ``float()`` raises ``OverflowError`` on one
    of more than about 308 digits; the checks that read a number refuse a non-finite one instead.
    """
    try:
        return float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf


def leaves(value: Any, prefix: str) -> Iterator[Tuple[str, Any]]:
    """Yield ``(path, value)`` for every leaf of a nested JSON-like structure, ``[i]`` for list indices."""
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield from leaves(child, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from leaves(item, f"{prefix}[{index}]")
    else:
        yield prefix, value


@dataclass(frozen=True)
class Bound:
    """One numeric bound of HiSim's own table, with the reason it is there.

    Args:
        low: The lowest accepted value, or ``None`` for no lower bound.
        high: The highest accepted value, or ``None`` for no upper bound.
        low_exclusive: Whether *low* itself is refused (a U-value above 0).
        high_exclusive: Whether *high* itself is refused.
        origin: Where the bound comes from, in a phrase: a catalogue note, v1's request schema,
            an owner decision.
    """

    low: Optional[float]
    high: Optional[float]
    low_exclusive: bool = False
    high_exclusive: bool = False
    origin: str = "v1's request schema"

    def holds(self, value: Union[int, float]) -> bool:
        """Return whether a number lies within the bound.

        Infinity, ``NaN`` and an integer too large for a float never do: none of them is a number the
        translator can compute with, whatever the bound.
        """
        number = as_float(value)
        if not math.isfinite(number):
            return False
        if self.low is not None and (number < self.low or (self.low_exclusive and number == self.low)):
            return False
        if self.high is not None and (number > self.high or (self.high_exclusive and number == self.high)):
            return False
        return True

    def describe(self) -> str:
        """Return the bound as a person reads it, e.g. ``0 < x <= 10`` or ``x >= 1``."""
        parts: List[str] = []
        if self.low is not None:
            parts.append(f"{self.low:g} {'<' if self.low_exclusive else '<='} ")
        parts.append("x")
        if self.high is not None:
            parts.append(f" {'<' if self.high_exclusive else '<='} {self.high:g}")
        return "".join(parts)

    def published(self) -> Dict[str, float]:
        """Return the bound as the capability document publishes it: JSON Schema's four keywords.

        Example: ``Bound(0, 10, low_exclusive=True).published()`` is ``{"exclusiveMinimum": 0, "maximum": 10}``.
        """
        bounds: Dict[str, float] = {}
        if self.low is not None:
            bounds["exclusiveMinimum" if self.low_exclusive else "minimum"] = self.low
        if self.high is not None:
            bounds["exclusiveMaximum" if self.high_exclusive else "maximum"] = self.high
        return bounds


class BoundsTable:
    """HiSim's table of numeric bounds (calculation-request.md §6 step 4), enforced and published.

    Two halves. :attr:`BY_PATH` bounds the inventory leaves outside ``already_performed_measures``,
    by request path (``[]`` standing for every record of a list). :attr:`BY_ITEM` bounds measure
    options by measure item (``measure.option`` or ``measure.option.field`` for a record field): a
    stage-0 occurrence and a planned measure are one object (route E), so one bound holds for both,
    except where :attr:`STAGE_ZERO_ITEM` gives the building's occurrence its own (an existing
    insulation layer may be 1 mm thick, a planned one at least 10 mm).
    """

    #: Every installation year: v1's bound.
    YEAR: ClassVar[Bound] = Bound(1900, 2100)

    #: A U-value: above 0, at most 10 W/(m²K).
    U_VALUE: ClassVar[Bound] = Bound(0, 10, low_exclusive=True)

    #: An area: not negative.
    AREA: ClassVar[Bound] = Bound(0, None)

    #: A percentage of 0 to 100.
    PERCENT: ClassVar[Bound] = Bound(0, 100)

    #: The inventory leaves outside ``already_performed_measures``.
    BY_PATH: ClassVar[Dict[str, Bound]] = {
        InventoryPaths.CONSTRUCTION_YEAR: Bound(1700, 2100),
        # The conditioned floor areas HiSim simulates, both ends inclusive and for every typology
        # (renovisorissues #75, owner decisions of 2026-09-28 and 2026-09-29): outside it the
        # generator and the hot-water storage sized from the area leave what their models hold for.
        InventoryPaths.CONDITIONED_FLOOR_AREA: Bound(20, 1000, origin="renovisorissues #75"),
        InventoryPaths.NUMBER_OF_STOREYS: Bound(1, 6),
        # A dwelling nobody lives in states 0 since contract a2dc2f4; every household HiSim simulates has
        # at least one resident, so 0 stays refused.
        InventoryPaths.RESIDENTS: Bound(1, 12, origin="v1's request schema; HiSim simulates an occupied dwelling"),
        **{
            f"{InventoryPaths.ENVELOPE}.{block}.u_value_in_watt_per_m2_per_kelvin": Bound(0, 10, low_exclusive=True)
            for block in ("roof", "facade", "floor")
        },
        **{f"{InventoryPaths.ENVELOPE}.{block}.installation_year": Bound(1900, 2100) for block in ("roof", "facade", "floor")},
        **{
            f"{InventoryPaths.ENVELOPE}.{block}.area_in_m2": Bound(0, None)
            for block in ("roof", "facade", "floor", "window", "door")
        },
    }

    #: The measures whose layer goes on an envelope element and whose thickness the table bounds.
    INSULATION_MEASURES: ClassVar[Tuple[str, ...]] = (
        "external_insulation", "internal_dry_lining_insulation", "internal_thermal_plaster_insulation",
        "cavity_wall_insulation", "basement_ceiling_insulation", "basement_internal_insulation",
        "basement_external_insulation", "external_foundation_insulation", "solid_ground_floor_insulation",
        "suspended_ground_floor_insulation", "warm_roof_insulation", "rafter_insulation", "room_in_roof_insulation",
        "rolled_out_attic_insulation", "top_floor_ceiling_insulation",
    )

    #: The insulation measures that state a layer's thickness: all but the cavity fill, whose
    #: thickness is the cavity's width times its ``fill_extent_in_percent`` (contract ``7df3b02``).
    LAYER_THICKNESS_MEASURES: ClassVar[Tuple[str, ...]] = tuple(
        measure_id for measure_id in INSULATION_MEASURES if measure_id != "cavity_wall_insulation"
    )

    #: The measures whose ``faces`` records name a face of ``roof.faces`` (contract ``a2dc2f4``).
    FACE_MEASURES: ClassVar[Tuple[str, ...]] = ("photovoltaic_system", "solar_thermal_system")

    #: A face record's azimuth, from the catalogue's note: from 0 to below 360 degrees.
    FACE_AZIMUTH: ClassVar[Bound] = Bound(0, 360, high_exclusive=True, origin="the catalogue's note")

    #: A face record's tilt, from the catalogue's note: from 0 (flat) to 90 degrees.
    FACE_TILT: ClassVar[Bound] = Bound(0, 90, origin="the catalogue's note")

    #: A face record's share of its face's area, from the catalogue's note: from 0.1 to 100 percent.
    FACE_SHARE: ClassVar[Bound] = Bound(0.1, 100, origin="the catalogue's note")

    #: One photovoltaic face record's peak power, the power a plan adds to one, and the summed power of an installation:
    #: the assembly range of ``pv/array.power_in_watt``, whose lower end keeps the battery AUTO
    #: sizing laws (0.5 W/Wp and 1 kWh/kWp) inside their assembly ranges (D35).
    PV_FACE_POWER_IN_WATT: ClassVar[Bound] = Bound(
        200,
        100000,
        origin="the catalogue's note; the array assembly's power box keeps battery AUTO sizing in range (D35)",
    )

    #: The collector area a set of collector face records derives (each record's share of its face's
    #: area, summed): the assembly range of ``heating/solar_thermal.area_in_m2`` (D35). A face's
    #: area has no positive maximum in the contract, so the derived sum is validated here.
    COLLECTOR_AREA_IN_M2: ClassVar[Bound] = Bound(
        0.01,
        100,
        origin="measured against the collector assembly's area range (D35)",
    )

    #: The room temperature above which the house is cooled. Room air conditioners usually cannot be set below 16 °C, and
    #: nobody cools a room to more than 35 °C.
    COOLING_SET_POINT_IN_CELSIUS: ClassVar[Bound] = Bound(16, 35, origin="HiSim accepts cooling set temperatures from 16 to 35 °C")

    #: The outdoor temperature a cooling point is rated at. Below 15 °C the conversion of the efficiency to 35 °C
    #: does not hold, because a real unit keeps its condensing pressure up; above 55 °C no unit is rated.
    COOLING_POINT_OUTDOOR_TEMPERATURE_IN_CELSIUS: ClassVar[Bound] = Bound(
        15, 55, origin="HiSim accepts cooling points rated at 15 to 55 °C outdoors"
    )

    #: Measure options, for the building's occurrences and the plan's alike.
    BY_ITEM: ClassVar[Dict[str, Bound]] = {
        **{
            f"{measure_id}.thickness_in_mm": Bound(10, 500)
            for measure_id in LAYER_THICKNESS_MEASURES
        },
        **{
            f"{measure_id}.declared_thermal_conductivity_in_w_per_m_k": Bound(
                0, None, low_exclusive=True, origin="the catalogue's note"
            )
            for measure_id in INSULATION_MEASURES
        },
        "cavity_wall_insulation.fill_extent_in_percent": Bound(0, 100, low_exclusive=True, origin="the catalogue's note"),
        "windows.u_value_in_watt_per_m2_per_kelvin": U_VALUE,
        "external_doors.u_value_in_watt_per_m2_per_kelvin": U_VALUE,
        "temperature_setpoints.heating_setpoint_in_celsius": Bound(12, 28),
        "temperature_setpoints.cooling_setpoint_in_celsius": COOLING_SET_POINT_IN_CELSIUS,
        "heat_distribution_system.design_flow_temperature_in_celsius": Bound(20, 90),
        "heating_system.scop_en14825_w35": Bound(2.5, 10, origin="measured against the W35 assembly range (D35)"),
        "heating_system.scop_en14825_w55": Bound(2.0, 10, origin="measured against the W55 assembly range (D35)"),
        "heating_system.power_in_watt": Bound(2000, 40000, origin="HiSim: tested at the request's generator-power edges (D35)"),
        **{
            f"heating_system.{name}": Bound(
                1000,
                40000,
                origin="HiSim: keeps the 50 l/kW AUTO buffer at >= 50 l across the heat-pump power box (D35)",
            )
            for name in ("power_w35_in_watt", "power_w55_in_watt")
        },
        "heating_system.storage_volume_in_liter": Bound(50, 1000, origin="HiSim: tested at the request's buffer-volume edges (D35)"),
        "hot_water_system.storage_volume_in_liter": Bound(5, 500, origin="the catalogue's note"),
        "ventilation_system.heat_recovery_efficiency_in_percent": Bound(0, 100, origin="the catalogue's note"),
        "photovoltaic_system.faces.azimuth_in_degree": FACE_AZIMUTH,
        "photovoltaic_system.faces.tilt_in_degree": FACE_TILT,
        "photovoltaic_system.faces.used_area_in_percent": FACE_SHARE,
        "solar_thermal_system.faces.azimuth_in_degree": FACE_AZIMUTH,
        "solar_thermal_system.faces.tilt_in_degree": FACE_TILT,
        "solar_thermal_system.faces.used_area_in_percent": FACE_SHARE,
        "photovoltaic_system.faces.power_in_watt": PV_FACE_POWER_IN_WATT,
        "photovoltaic_system.faces.remaining_performance_in_percent": Bound(0, 100, low_exclusive=True, origin="the catalogue's note"),
        "battery_system.capacity_in_kwh": Bound(0.2, 200, origin="HiSim: tested at the request's capacity edges (D35)"),
        "battery_system.power_in_watt": Bound(100, 100000, origin="HiSim: tested at the request's power edges (D35)"),
        "battery_system.state_of_health_in_percent": Bound(
            4,
            100,
            origin="HiSim: keeps a rated 0.2 kWh battery's usable capacity at the measured 0.008 kWh minimum (D35)",
        ),
        "solar_thermal_system.faces.power_in_watt": Bound(1, None, origin="the catalogue's note"),
        "air_conditioners.cooling_rating_points.outdoor_temperature_in_celsius": COOLING_POINT_OUTDOOR_TEMPERATURE_IN_CELSIUS,
        "air_conditioners.cooling_rating_points.capacity_in_watt": Bound(0, 50000, low_exclusive=True),
        "air_conditioners.heating_rating_points.capacity_in_watt": Bound(0, 50000),
        "vehicles.cars.construction_year": YEAR,
    }

    #: The building's occurrences where its bound differs from the plan's.
    STAGE_ZERO_ITEM: ClassVar[Dict[str, Bound]] = {
        f"{measure_id}.thickness_in_mm": Bound(1, None, origin="the catalogue's note")
        for measure_id in LAYER_THICKNESS_MEASURES
    }

    @classmethod
    def of_item(cls, item: str, stage_zero: bool) -> Optional[Bound]:
        """Return the bound of one measure item, or ``None`` when the table has none.

        Every ``installation_year`` (an option or a record field) is bounded by :attr:`YEAR`.

        Args:
            item: ``measure.option`` or ``measure.option.field``.
            stage_zero: Whether the value is the building's occurrence rather than the plan's.
        """
        if stage_zero and item in cls.STAGE_ZERO_ITEM:
            return cls.STAGE_ZERO_ITEM[item]
        if item.endswith(".installation_year"):
            return cls.YEAR
        return cls.BY_ITEM.get(item)

    @classmethod
    def of_path(cls, path: str) -> Optional[Bound]:
        """Return the bound of one inventory path outside ``already_performed_measures``, or ``None``."""
        return cls.BY_PATH.get(InventoryPaths.INDEX.sub("[]", path))

    @classmethod
    def range_violations(cls, document: Mapping[str, Any]) -> List[Tuple[str, str]]:
        """Return ``(path, message)`` for every number outside its bound or non-finite."""
        violations: List[Tuple[str, str]] = []
        for path, value in leaves(document[InventoryPaths.ROOT], InventoryPaths.ROOT):
            if not is_number(value):
                continue
            item = InventoryPaths.measure_item(path)
            bound = cls.of_item(item, stage_zero=True) if item is not None else cls.of_path(path)
            violations.extend(cls._check_value(path, value, bound))
        for index, entry in enumerate(document[InventoryPaths.PACKAGE]["measures"]):
            prefix = f"{InventoryPaths.package_measure(index)}.options"
            for path, value in leaves(entry.get("options") or {}, prefix):
                if not is_number(value):
                    continue
                item = InventoryPaths.INDEX.sub("", f"{entry['id']}.{path[len(prefix) + 1:]}")
                violations.extend(cls._check_value(path, value, cls.of_item(item, stage_zero=False)))
        return violations

    @classmethod
    def _check_value(cls, path: str, value: Union[int, float], bound: Optional[Bound]) -> List[Tuple[str, str]]:
        """Return the one violation of a number outside its bound or not finite, or nothing."""
        number = as_float(value)
        if not math.isfinite(number):
            described = "an integer too large for a floating-point number" if isinstance(value, int) else f"{number}"
            return [(path, f"{path} is {described}; HiSim accepts only finite numbers")]
        if bound is None or bound.holds(number):
            return []
        return [(path, f"{path} is {number:g}, outside HiSim's bound {bound.describe()} ({bound.origin})")]


def _record_collector_area_in_m2(
    faces: Sequence[Mapping[str, Any]],
    record: Mapping[str, Any],
    face_finder: Callable[[Sequence[Mapping[str, Any]], Mapping[str, Any]], Optional[int]],
    share_key: str,
    area_key: str,
) -> Optional[float]:
    """Return one collector record's derived area in m2, or ``None`` if its share or face is invalid."""
    share = record.get(share_key)
    found = face_finder(faces, record)
    if not is_number(share) or found is None:
        return None
    share_in_percent = as_float(cast(Union[int, float], share))
    if not BoundsTable.FACE_SHARE.holds(share_in_percent):
        return None
    area = faces[found].get(area_key)
    if not is_number(area):
        return None
    area_in_m2 = as_float(cast(Union[int, float], area))
    if not math.isfinite(area_in_m2) or area_in_m2 <= 0.0:
        return None
    return share_in_percent / 100.0 * area_in_m2


def derived_collector_area_violations(
    faces: Sequence[Mapping[str, Any]],
    records: Any,
    path: str,
    face_finder: Callable[[Sequence[Mapping[str, Any]], Mapping[str, Any]], Optional[int]],
    share_key: str,
    area_key: str,
) -> List[Tuple[str, str]]:
    """Refuse a collector's summed face-record area outside the solar-thermal assembly's area range.

    The translator sums each record's share of its face's ``area_in_m2`` into one collector area
    (``MeasureRegistry.collector_faces``); a face's area has no positive maximum in the contract,
    so a sum of valid individual records can still leave the assembly range. If any record carries
    an invalid or out-of-bound share, or names a missing or non-positive face, the sum check stops
    so one individual fault does not also emit a spurious range error on a partial sum.
    """
    if not isinstance(records, list):
        return []
    areas: List[float] = []
    for record in records:
        if not isinstance(record, Mapping):
            return []
        if share_key not in record:
            continue
        derived = _record_collector_area_in_m2(faces, record, face_finder, share_key, area_key)
        if derived is None:
            return []
        areas.append(derived)
    if not areas:
        return []
    total_in_m2 = math.fsum(areas)
    bound = BoundsTable.COLLECTOR_AREA_IN_M2
    if bound.holds(total_in_m2):
        return []
    return [
        (
            path,
            f"the collector's face records cover {total_in_m2:g} m2, outside HiSim's bound "
            f"{bound.describe()} ({bound.origin})",
        )
    ]


def photovoltaic_sum_violations(
    found: Sequence[Tuple[str, Any]],
    field_name: str,
) -> List[Tuple[str, str]]:
    """Refuse a photovoltaic installation whose face records' powers sum outside the array range.

    Each record is an array of its own, but the sizing of the battery reads the power of all of them, and the array's
    range is chosen so that this sizing stays in its own range. Each record's own bound leaves a legal sum above it (two
    60 kW records make 120 kW), so the range is the bound for the sum too. A missing or individually out-of-bound power is reported on its
    own record and is not summed here, so one fault does not also produce a sum problem.
    """
    bound = BoundsTable.PV_FACE_POWER_IN_WATT
    violations: List[Tuple[str, str]] = []
    for path, records in found:
        if not isinstance(records, list) or not records:
            continue
        powers: List[float] = []
        for record in records:
            if not isinstance(record, Mapping):
                powers = []
                break
            power = record.get(field_name)
            if not is_number(power):
                powers = []
                break
            value_in_watt = as_float(cast(Union[int, float], power))
            if not bound.holds(value_in_watt):
                powers = []
                break
            powers.append(value_in_watt)
        if not powers:
            continue
        total_in_watt = math.fsum(powers)
        if bound.holds(total_in_watt):
            continue
        violations.append(
            (
                path,
                f"the photovoltaic face records sum to {total_in_watt:g} W, outside HiSim's bound "
                f"{bound.describe()} ({bound.origin})",
            )
        )
    return violations


def photovoltaic_repeated_faces(records: Sequence[Any], path: str) -> List[Tuple[str, str]]:
    """Refuse a second photovoltaic record on a roof face, and a second one that names no face.

    A face is one array, so the second record would take the place of the first and its modules would be lost. Example:
    south with 2,000 W and south with 3,000 W is refused; the house states south with 5,000 W. A record that names half
    a face or one that is no number is refused elsewhere and skipped here.

    Args:
        records: The face records of the building or of the plan.
        path: Their request path.

    Returns:
        One ``(request path of the later record, message)`` per repeated face; the message names the earlier record.
    """
    violations: List[Tuple[str, str]] = []
    first: Dict[Optional[Tuple[float, float]], int] = {}
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            continue
        azimuth, tilt = (record.get(name) for name in PvInstallation.ORIENTATION)
        if azimuth is None and tilt is None:
            face = None
        elif is_number(azimuth) and is_number(tilt):
            face = (as_float(cast(float, azimuth)), as_float(cast(float, tilt)))
        else:
            continue
        if face not in first:
            first[face] = index
            continue
        named = "two records name no face" if face is None else f"two records name the face azimuth {face[0]:g}°, tilt {face[1]:g}°"
        violations.append((f"{path}[{index}]", f"{named}, and one record states all modules of a face (beside {path}[{first[face]}])"))
    return violations


def photovoltaic_unnameable_angles(records: Sequence[Any], path: str) -> List[Tuple[str, str]]:
    """Refuse an azimuth or a tilt too close to 0 to be written in the name of the array, such as 0.00001 degrees.

    Args:
        records: The face records of the building or of the plan.
        path: Their request path.

    Returns:
        One ``(request path of the angle, message)`` per angle.
    """
    smallest = PvArray.SMALLEST_NAMED_ANGLE_IN_DEGREE
    return [
        (f"{path}[{index}].{name}", f"an array is named by the angles of its face, which are 0 or at least {smallest:g} degrees, got {record[name]!r}")
        for index, record in enumerate(records)
        if isinstance(record, Mapping)
        for name in PvInstallation.ORIENTATION
        if is_number(record.get(name)) and 0 < record[name] < smallest
    ]


def photovoltaic_extension_violations(occurrence: Any, planned_records: Any, path: str) -> List[Tuple[str, str]]:
    """Refuse a plan that adds less power to a roof face than one simulated array can have.

    Example: 3,000 W on the south face and a plan for 3,100 W there add an array of 100 W, half a module. Records with a
    face, a share or a power that is no number are refused elsewhere, and nothing is compared then.

    Args:
        occurrence: What the building states under ``photovoltaic_system``.
        planned_records: The plan's face records.
        path: Their request path.

    Returns:
        One ``(request path of the power, message)`` per extension that is too small or too large.
    """
    installed_records = occurrence.get(PvInstallation.FACES) if isinstance(occurrence, Mapping) else None
    for records in (installed_records or [], planned_records):
        if not isinstance(records, list) or not all(isinstance(record, Mapping) for record in records):
            return []
        if any(not is_number(record[name]) for record in records for name in PvInstallation.NUMBERS if record.get(name) is not None):
            return []
    bound = BoundsTable.PV_FACE_POWER_IN_WATT
    installation = PvInstallation.of(occurrence, {PvInstallation.FACES: planned_records}, path.removesuffix(f".{PvInstallation.FACES}"))
    return [
        (
            f"{array.record_path}.{PvInstallation.POWER}",
            f"the plan adds {array.power_in_watt:g} W to the modules on this face, outside HiSim's bound {bound.describe()} ({bound.origin})",
        )
        for array in installation.after
        if array.work is ArrayWork.EXTENSION and array.power_in_watt is not None and not bound.holds(array.power_in_watt)
    ]

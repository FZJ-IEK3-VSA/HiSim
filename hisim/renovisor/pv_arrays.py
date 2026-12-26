"""The solar arrays of a house, before and after a plan, one per face of the roof.

The request describes a photovoltaic installation as one record per roof face. This module turns the building's records
and a plan's records into the arrays the simulation runs and the costs are booked for, and says of every array whether
the house keeps it or the plan buys it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from hisim.renovisor.inventory import InventoryPaths

#: The azimuth and the tilt of a roof face in degrees, e.g. ``(180.0, 30.0)``.
RoofFace = Tuple[float, float]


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


class ArrayWork(str, Enum):
    """What a plan does with one array."""

    KEPT = "kept"
    EXTENSION = "extension"
    REPLACEMENT = "replacement"
    NEW = "new"


@dataclass(frozen=True)
class PvArray:
    """One array: modules on one face that were or are bought together.

    Example: a face with 3 kW of 2018 which a plan extends to 5 kW carries two arrays, the one of 3 kW that is kept and
    an extension of 2 kW.

    Args:
        face: The roof face, or None for modules whose face nobody knows.
        power_in_watt: The peak power, or None for an installation stated without records, which HiSim sizes.
        work: What the plan does with it.
        record_path: The request path of the record that describes it, or of the occurrence without records.
        installation_year: The year an array of the building was installed, where stated.
        record: The record that describes it as the request states it.
    """

    face: Optional[RoofFace]
    power_in_watt: Optional[float]
    work: ArrayWork
    record_path: str
    installation_year: Optional[int] = None
    record: Mapping[str, Any] = field(default_factory=dict, compare=False)

    #: The array whose face is not known: the name the composed house gives its one array.
    UNKNOWN_FACE_NAME: ClassVar[str] = "pv_system"

    #: What a name adds where the face also has, or had, an array of the building.
    NAME_SUFFIXES: ClassVar[Mapping[ArrayWork, str]] = {
        ArrayWork.KEPT: "", ArrayWork.NEW: "", ArrayWork.EXTENSION: "_extension", ArrayWork.REPLACEMENT: "_renewed",
    }

    #: The smallest angle above 0 a name can hold: Python writes a smaller one as 1e-05, and a name takes no minus sign.
    SMALLEST_NAMED_ANGLE_IN_DEGREE: ClassVar[float] = 0.0001

    #: The component of one array in the expanded energy system.
    COMPONENT: ClassVar[str] = "pv-{name}-PVSystem"

    @property
    def name(self) -> str:
        """Return the array's name in the energy-system file, which only its face and the work on it decide.

        The stages of a plan are matched by these names, so an array has the same name in every stage, whatever else is
        on the roof. Example: ``azimuth_180_tilt_30``; ``azimuth_180_tilt_30_extension`` for modules added beside it;
        a tilt of 32.5 degrees gives ``tilt_32_5``.
        """
        if self.face is None:
            base = self.UNKNOWN_FACE_NAME
        else:
            azimuth, tilt = (self._digits(angle_in_degree) for angle_in_degree in self.face)
            base = f"azimuth_{azimuth}_tilt_{tilt}"
        return base + self.NAME_SUFFIXES[self.work]

    @property
    def component(self) -> str:
        """Return the name of the simulated component, which its costs are booked under: ``pv-azimuth_180_tilt_30-PVSystem``."""
        return self.COMPONENT.format(name=self.name)

    @property
    def is_bought(self) -> bool:
        """Return whether the plan buys the array."""
        return self.work is not ArrayWork.KEPT

    @staticmethod
    def _digits(angle_in_degree: float) -> str:
        """Return an angle as a name can hold it: ``180``, ``32_5``."""
        return repr(int(angle_in_degree) if angle_in_degree.is_integer() else angle_in_degree).replace(".", "_")


@dataclass(frozen=True)
class PvInstallation:
    """The arrays of one house before its plan and after it.

    Two records are the same array when they name the same face; neither their order nor their power plays a part. The
    comparison follows the contract's note on ``faces``:

    - A record equal to the building's keeps the array.
    - One that differs only by a larger share of the face and a higher power keeps it and buys the difference.
    - Any other difference replaces the modules of the face. So a plan that keeps them states their year, their
      condition and their remaining performance as the building does: 3 kW in good condition where the building has 3 kW in bad condition
      are new modules, and are paid.
    - A record on a face without modules is a new array.
    - An array of the building whose face no record names is taken down.

    A building's record may leave out the share it covers, and is then compared without it.

    Args:
        before: The arrays of the building.
        after: The arrays with the plan; the building's where no plan acts on them.
    """

    before: Tuple[PvArray, ...]
    after: Tuple[PvArray, ...]

    MEASURE_ID: ClassVar[str] = "photovoltaic_system"
    #: The path the mapping report gives the options of the plan's measure.
    PLANNED_PATH: ClassVar[str] = "package.measures[id=photovoltaic_system].options"
    FACES: ClassVar[str] = "faces"
    POWER: ClassVar[str] = "power_in_watt"
    SHARE: ClassVar[str] = "used_area_in_percent"
    YEAR: ClassVar[str] = "installation_year"
    #: The fields that name the roof face, stated together or not at all.
    ORIENTATION: ClassVar[Tuple[str, str]] = ("azimuth_in_degree", "tilt_in_degree")
    #: The fields of a record this module calculates with.
    NUMBERS: ClassVar[Tuple[str, ...]] = (*ORIENTATION, SHARE, POWER)

    #: How a note says what happens to an array.
    FATES: ClassVar[Mapping[ArrayWork, str]] = {
        ArrayWork.KEPT: "is kept", ArrayWork.EXTENSION: "is added beside it", ArrayWork.NEW: "is new",
        ArrayWork.REPLACEMENT: "is new and replaces the modules on that face",
    }

    @classmethod
    def of(cls, occurrence: Any, planned_options: Optional[Mapping[str, Any]] = None, planned_path: str = PLANNED_PATH) -> "PvInstallation":
        """Return the installation of one house.

        Args:
            occurrence: What the building states under ``photovoltaic_system``: None, ``"none"``, ``{}`` or its records.
            planned_options: The options of the plan's measure, or None when no measure acts on the installation.
            planned_path: The request path of these options.

        Returns:
            The installation, its arrays ordered by face, so that the order of the records changes nothing.
        """
        path = InventoryPaths.occurrence(cls.MEASURE_ID)
        records = cls._records(occurrence)
        before = [cls._array(record, ArrayWork.KEPT, f"{path}.{cls.FACES}[{index}]") for index, record in enumerate(records)]
        if isinstance(occurrence, Mapping) and not records:
            before = [PvArray(None, None, ArrayWork.KEPT, path)]
        if planned_options is None:
            return cls(cls._ordered(before), cls._ordered(before))
        installed = {array.face: (array, record) for array, record in zip(before, records or [{}], strict=False)}
        after: List[PvArray] = []
        for index, planned in enumerate(cls._records(planned_options)):
            where = f"{planned_path}.{cls.FACES}[{index}]"
            old, old_record = installed.get(cls._face(planned), (None, {}))
            after.extend([cls._array(planned, ArrayWork.NEW, where)] if old is None else cls._compared(old, old_record, planned, where))
        return cls(cls._ordered(before), cls._ordered(after))

    @property
    def bought(self) -> Tuple[PvArray, ...]:
        """Return the arrays the plan buys."""
        return tuple(array for array in self.after if array.is_bought)

    def successor_of(self, old: PvArray) -> Optional[PvArray]:
        """Return the array that replaces one of the building's on its face, or None when it is kept or taken down."""
        return next((array for array in self.after if array.face == old.face and array.work is ArrayWork.REPLACEMENT), None)

    def replaced_by(self, new: PvArray) -> Optional[PvArray]:
        """Return the array of the building that one of the plan replaces, or None."""
        return next((old for old in self.before if self.successor_of(old) == new), None)

    @property
    def taken_down(self) -> Tuple[PvArray, ...]:
        """Return the building's arrays whose face no array of the plan is on."""
        faces = {array.face for array in self.after}
        return tuple(old for old in self.before if old.face not in faces)

    @classmethod
    def _compared(cls, old: PvArray, old_record: Mapping[str, Any], planned: Mapping[str, Any], where: str) -> List[PvArray]:
        """Return the arrays of a face the building and the plan both name."""
        before, now = cls._stated(old_record), cls._stated(planned)
        if cls.SHARE not in before:
            now.pop(cls.SHARE, None)
        if old.power_in_watt is not None and before == now:
            return [old]
        differing = {name for name in {*before, *now} if before.get(name) != now.get(name)}
        added_power_in_watt = as_float(now.get(cls.POWER) or 0.0) - (old.power_in_watt or 0.0)
        is_larger = as_float(planned.get(cls.SHARE) or 0.0) > as_float(before.get(cls.SHARE) or 0.0)
        if old.power_in_watt is None or not differing <= {cls.SHARE, cls.POWER} or added_power_in_watt <= 0.0 or not is_larger:
            return [cls._array(planned, ArrayWork.REPLACEMENT, where)]
        return [old, PvArray(old.face, added_power_in_watt, ArrayWork.EXTENSION, where, record=planned)]

    @classmethod
    def _array(cls, record: Mapping[str, Any], work: ArrayWork, path: str) -> PvArray:
        """Return the array of one record; only an array of the building has a year, a bought one is bought in the plan's."""
        power, year = record.get(cls.POWER), record.get(cls.YEAR)
        return PvArray(
            face=cls._face(record), power_in_watt=None if power is None else as_float(power), work=work, record_path=path,
            installation_year=int(year) if work is ArrayWork.KEPT and year is not None else None,
            record=record,
        )

    @classmethod
    def _records(cls, options: Any) -> List[Mapping[str, Any]]:
        """Return the face records of an occurrence or a measure; none for an installation nobody has described."""
        records = options.get(cls.FACES) if isinstance(options, Mapping) else None
        return [record for record in records or [] if isinstance(record, Mapping)]

    @staticmethod
    def _face(record: Mapping[str, Any]) -> Optional[RoofFace]:
        """Return the face a record names, or None; the request check has refused a record naming half of one."""
        azimuth, tilt = record.get("azimuth_in_degree"), record.get("tilt_in_degree")
        return None if azimuth is None or tilt is None else (as_float(azimuth), as_float(tilt))

    @staticmethod
    def _stated(record: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the fields a record states; a null states nothing."""
        return {name: value for name, value in record.items() if value is not None}

    @staticmethod
    def _ordered(arrays: Sequence[PvArray]) -> Tuple[PvArray, ...]:
        """Return the arrays by azimuth and tilt, the one of an unknown face last."""
        return tuple(sorted(arrays, key=lambda array: (array.face is None, array.face or (0.0, 0.0), array.name)))

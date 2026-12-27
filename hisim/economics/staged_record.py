"""The economics stage record: what a staged plan needs to know about one stage beyond its stored inputs.

`python -m hisim.economics staged` prices a plan out of stage directories. Each directory carries the stage's stored
inputs (`economic_inputs.json`) and a mapping report written by the translator that produced the stage. The
translator states, inside that report under the key `economics_stage`, one plain JSON record:

* which catalogue measures the stage carries out (`measures`, in catalogue order);
* which measure created which cost subject (`subjects`), which subjects have no price (`unpriced_subjects`), which
  cost nothing (`costless_subjects`), the note each subject's row carries (`subject_notes`) and which reference
  subjects each measure subject replaces (`replaces_subjects`);
* which of the measures change energy use without HiSim simulating it (`energy_effect_not_simulated`), so that
  effect is missing from every figure the energy enters (schema version 2);
* for every device whose subject name and asset class alone do not distinguish two installations (the heat generator,
  the battery, each solar array), which device the stage carries (`devices`, schema version 3), so `staged` compares
  consecutive stages and books a new purchase where a later stage exchanges the device for another one of the same class;
* the translator's tables a reader's price quote is checked against (`catalogue`): every catalogue measure id, the
  measures that cost nothing, and per measure the rule that names the subject a quote prices.

Example::

    {"schema_version": 3,
     "measures": ["heating_system", "hydraulic_balancing"],
     "subjects": {"HeatPump": "heating_system", "GenericBoiler": null, "hydraulic_balancing": "hydraulic_balancing"},
     "unpriced_subjects": ["hydraulic_balancing"], "costless_subjects": [], "subject_notes": {},
     "replaces_subjects": {"HeatPump": ["GenericBoiler"]},
     "energy_effect_not_simulated": ["hydraulic_balancing"],
     "devices": {"HeatPump": {"kind": "heat_generator", "type_of_system": "air_source_heat_pump"}},
     "catalogue": {"measure_ids": ["heating_system", "..."],
                   "costless_measure_ids": ["temperature_setpoints"],
                   "main_subjects": {"heating_system": {"rule": "asset_class", "asset_classes": ["HeatPump"]}}}}

The format belongs to the cost engine, which reads it; the translator (`hisim.renovisor`) builds and writes it. The
engine therefore never imports the translator: the translator sits on top of the engine, not below it. The record
lives inside the mapping report because the report is the file a backend already copies into every stage
directory.
"""

import enum
import math
from dataclasses import dataclass, field
from typing import Any, ClassVar, Container, Dict, FrozenSet, List, Mapping, Optional, Tuple, Union

from hisim.loadtypes import ComponentType


class StageRecordError(ValueError):
    """A mapping report whose economics stage record is missing, of an unknown version or malformed.

    The staged command turns it into a refused plan (exit 2 with a `problems.json`) naming the stage.
    """


class MainSubjectError(RuntimeError):
    """A quoted measure's main subject cannot be determined from the stage it is quoted for.

    The subject a reader's quote prices is decided by a `MainSubjectRule` the translator declared, never guessed. A
    measure without a rule, or a stage whose subjects for the measure match the rule zero or several times, is a
    translator or table defect, not a bad plan: the staged command exits 3 on it.
    """


class MainSubjectRuleKind(str, enum.Enum):
    """How a measure's main subject is found among the subjects it created in one stage.

    `NAMED_BY_MEASURE`: the subject whose name is the measure id (an envelope measure, a measure HiSim holds no price
    for). `ASSET_CLASS`: the one subject priced as one of the rule's asset classes (the generator of
    `heating_system`, not the buffer installed with it).
    """

    NAMED_BY_MEASURE = "named_by_measure"
    ASSET_CLASS = "asset_class"


@dataclass(frozen=True)
class MainSubjectRule:
    """Which cost subject a reader's quote for one measure prices: its main subject.

    A quote is an installed total for one measure. It replaces the year-0 investment of the measure's main subject in
    the quoted stage; the measure's other subjects there are bought at zero.

    Example::

        rule = MainSubjectRule(MainSubjectRuleKind.ASSET_CLASS, frozenset({ComponentType.HEAT_PUMP}))
        rule.resolve("heating_system", 1, {"HeatPump": ComponentType.HEAT_PUMP, "Buffer": None})
        # -> ("HeatPump", ("Buffer",))

    Args:
        kind: How the main subject is found.
        asset_classes: For `ASSET_CLASS`, the classes the main subject may be priced as; empty otherwise.
        may_buy_several: Whether the measure may buy several units of its class in one stage. The first one by name
            that the stage buys then carries the whole quote. Example: solar arrays on two faces of a roof.
    """

    kind: MainSubjectRuleKind
    asset_classes: FrozenSet[ComponentType] = frozenset()
    may_buy_several: bool = False

    #: The JSON keys of one rule.
    RULE_KEY: ClassVar[str] = "rule"
    ASSET_CLASSES_KEY: ClassVar[str] = "asset_classes"
    MAY_BUY_SEVERAL_KEY: ClassVar[str] = "may_buy_several"

    #: What an unresolvable quote is refused with.
    UNRESOLVED_MESSAGE: ClassVar[str] = (
        "the quote for {measure_id!r} in stage {stage} cannot be placed: {reason} The main subject a "
        "quote prices is declared in MainSubjects (hisim/renovisor/economics.py) and never guessed."
    )

    @classmethod
    def undeclared(cls, measure_id: str, stage: int) -> MainSubjectError:
        """Return the error for a quoted measure that has no rule at all.

        Args:
            measure_id: The quoted measure.
            stage: The stage it is quoted for, for the message.

        Returns:
            The error, for the caller to raise.
        """
        return MainSubjectError(
            cls.UNRESOLVED_MESSAGE.format(
                measure_id=measure_id, stage=stage, reason="the measure has no main subject declared."
            )
        )

    def resolve(
        self, measure_id: str, stage: int, subjects: Mapping[str, Optional[ComponentType]], bought: Container[str] = ()
    ) -> Tuple[str, Tuple[str, ...]]:
        """Return the main subject of one quoted measure in one stage, and the measure's other subjects.

        Args:
            measure_id: The quoted measure.
            stage: The stage it is quoted for, for the message.
            subjects: Every subject the translator stamped with the measure among those the stage has -> its asset
                class, or None for a subject the stage holds no cost facts for (a measure-only subject).
            bought: The subjects the stage pays for, which a rule with `may_buy_several` chooses from.

        Returns:
            `(main subject, the measure's other subjects in the stage, sorted)`.

        Raises:
            MainSubjectError: If the stage's subjects do not single out exactly one main subject.
        """
        if self.kind is MainSubjectRuleKind.NAMED_BY_MEASURE:
            if measure_id not in subjects:
                raise MainSubjectError(
                    self.UNRESOLVED_MESSAGE.format(
                        measure_id=measure_id,
                        stage=stage,
                        reason=f"its subject is named by the measure id, and the stage has no subject {measure_id!r}.",
                    )
                )
            main = measure_id
        else:
            matching = sorted(
                subject for subject, asset_class in subjects.items() if asset_class in self.asset_classes
            )
            if self.may_buy_several and matching:
                matching = ([subject for subject in matching if subject in bought] or matching)[:1]
            if len(matching) != 1:
                raise MainSubjectError(
                    self.UNRESOLVED_MESSAGE.format(
                        measure_id=measure_id,
                        stage=stage,
                        reason=(
                            f"{len(matching)} of the stage's subjects of the measure ({', '.join(matching) or 'none'}) "
                            f"are priced as {', '.join(sorted(item.value for item in self.asset_classes))}, and a "
                            "quote prices exactly one."
                        ),
                    )
                )
            main = matching[0]
        return main, tuple(sorted(subject for subject in subjects if subject != main))

    def to_json(self) -> Dict[str, Any]:
        """Return the rule as plain JSON: `{"rule": ...}`, plus the sorted `asset_classes` for an asset-class rule."""
        document: Dict[str, Any] = {self.RULE_KEY: self.kind.value}
        if self.kind is MainSubjectRuleKind.ASSET_CLASS:
            document[self.ASSET_CLASSES_KEY] = sorted(item.value for item in self.asset_classes)
        if self.may_buy_several:
            document[self.MAY_BUY_SEVERAL_KEY] = True
        return document

    @classmethod
    def from_json(cls, raw: Any, path: str) -> "MainSubjectRule":
        """Read one rule back from `to_json`'s shape.

        Args:
            raw: The parsed rule.
            path: Where it sits in the record, for the message.

        Returns:
            The rule.

        Raises:
            StageRecordError: If the rule is not an object, names an unknown kind or asset class, is an `ASSET_CLASS`
                rule with no asset classes (it could single out no subject), or is a `NAMED_BY_MEASURE` rule with
                asset classes (they would be dropped unread).
        """
        if not isinstance(raw, dict):
            raise StageRecordError(f"{path} is not an object.")
        try:
            kind = MainSubjectRuleKind(raw.get(cls.RULE_KEY))
        except ValueError:
            raise StageRecordError(
                f"{path}.{cls.RULE_KEY} is {raw.get(cls.RULE_KEY)!r}, not one of "
                f"{', '.join(item.value for item in MainSubjectRuleKind)}."
            ) from None
        if kind is MainSubjectRuleKind.NAMED_BY_MEASURE:
            if raw.get(cls.ASSET_CLASSES_KEY):
                raise StageRecordError(
                    f"{path}.{cls.ASSET_CLASSES_KEY} is set on a {kind.value!r} rule, whose main subject is "
                    "named by the measure id; asset classes belong to an "
                    f"{MainSubjectRuleKind.ASSET_CLASS.value!r} rule."
                )
            return cls(kind)
        names = StageRecordFields.strings(raw.get(cls.ASSET_CLASSES_KEY), f"{path}.{cls.ASSET_CLASSES_KEY}")
        if not names:
            raise StageRecordError(
                f"{path}.{cls.ASSET_CLASSES_KEY} is empty, and an {kind.value!r} rule needs at least one asset "
                "class to find the main subject by."
            )
        try:
            return cls(kind, frozenset(ComponentType(name) for name in names), raw.get(cls.MAY_BUY_SEVERAL_KEY) is True)
        except ValueError as error:
            raise StageRecordError(f"{path}.{cls.ASSET_CLASSES_KEY} names an unknown asset class ({error}).") from None


@dataclass(frozen=True)
class StageCatalogue:
    """The translator's measure tables, which a reader's price quotes are checked against.

    The same in every stage a single translator produced; a plan whose stages disagree about them is refused.

    Args:
        measure_ids: Every catalogue measure id, in catalogue order.
        costless_measure_ids: The measures that cost nothing to carry out, so take no quote.
        main_subjects: Measure id -> the rule naming the subject a quote for it prices.
    """

    measure_ids: Tuple[str, ...]
    costless_measure_ids: Tuple[str, ...]
    main_subjects: Mapping[str, MainSubjectRule]

    #: The JSON keys of the catalogue block.
    MEASURE_IDS_KEY: ClassVar[str] = "measure_ids"
    COSTLESS_MEASURE_IDS_KEY: ClassVar[str] = "costless_measure_ids"
    MAIN_SUBJECTS_KEY: ClassVar[str] = "main_subjects"

    def to_json(self) -> Dict[str, Any]:
        """Return the block as plain JSON, `main_subjects` sorted by measure id."""
        return {
            self.MEASURE_IDS_KEY: list(self.measure_ids),
            self.COSTLESS_MEASURE_IDS_KEY: list(self.costless_measure_ids),
            self.MAIN_SUBJECTS_KEY: {
                measure_id: self.main_subjects[measure_id].to_json() for measure_id in sorted(self.main_subjects)
            },
        }

    @classmethod
    def from_json(cls, raw: Any, path: str) -> "StageCatalogue":
        """Read the block back from `to_json`'s shape.

        Args:
            raw: The parsed block.
            path: Where it sits in the record, for the message.

        Returns:
            The catalogue.

        Raises:
            StageRecordError: If a key is missing or of the wrong type.
        """
        if not isinstance(raw, dict):
            raise StageRecordError(f"{path} is not an object.")
        rules = raw.get(cls.MAIN_SUBJECTS_KEY)
        if not isinstance(rules, dict):
            raise StageRecordError(f"{path}.{cls.MAIN_SUBJECTS_KEY} is not an object.")
        return cls(
            measure_ids=StageRecordFields.strings(raw.get(cls.MEASURE_IDS_KEY), f"{path}.{cls.MEASURE_IDS_KEY}"),
            costless_measure_ids=StageRecordFields.strings(
                raw.get(cls.COSTLESS_MEASURE_IDS_KEY), f"{path}.{cls.COSTLESS_MEASURE_IDS_KEY}"
            ),
            main_subjects={
                str(measure_id): MainSubjectRule.from_json(rule, f"{path}.{cls.MAIN_SUBJECTS_KEY}.{measure_id}")
                for measure_id, rule in rules.items()
            },
        )


class StageRecordFields:
    """Type checks for the record's plain JSON values, each raising `StageRecordError` with the value's path."""

    @staticmethod
    def strings(raw: Any, path: str) -> Tuple[str, ...]:
        """Return a list of strings as a tuple.

        Raises:
            StageRecordError: If the value is not a list of strings.
        """
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise StageRecordError(f"{path} is not a list of strings.")
        return tuple(raw)

    @staticmethod
    def string_map(raw: Any, path: str, nullable: bool) -> Dict[str, Any]:
        """Return an object whose values are strings (or null, when `nullable`).

        Raises:
            StageRecordError: If the value is not such an object.
        """
        if not isinstance(raw, dict) or not all(
            isinstance(value, str) or (nullable and value is None) for value in raw.values()
        ):
            kind = "strings or null" if nullable else "strings"
            raise StageRecordError(f"{path} is not an object of {kind}.")
        return dict(raw)

    @classmethod
    def string_lists(cls, raw: Any, path: str) -> Dict[str, List[str]]:
        """Return an object whose values are lists of strings.

        Raises:
            StageRecordError: If the value is not such an object.
        """
        if not isinstance(raw, dict):
            raise StageRecordError(f"{path} is not an object.")
        return {str(key): list(cls.strings(value, f"{path}.{key}")) for key, value in raw.items()}

    @staticmethod
    def positive_number(raw: Any, path: str) -> float:
        """Return a positive finite number as a float, refusing booleans, strings and non-positive values.

        Raises:
            StageRecordError: If the value is not a positive finite number.
        """
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw <= 0.0:
            raise StageRecordError(f"{path} is {raw!r}, not a positive finite number.")
        return float(raw)

    @staticmethod
    def non_empty_string(raw: Any, path: str) -> str:
        """Return a non-empty string.

        Raises:
            StageRecordError: If the value is not a non-empty string.
        """
        if not isinstance(raw, str) or not raw:
            raise StageRecordError(f"{path} is {raw!r}, not a non-empty string.")
        return raw


class DeviceKind(str, enum.Enum):
    """Which family of device identity one entry of `EconomicsStageRecord.devices` describes."""

    HEAT_GENERATOR = "heat_generator"
    BATTERY = "battery"
    PV_ARRAY = "pv_array"


@dataclass(frozen=True)
class HeatGeneratorDevice:
    """Identity of one stage's heat generator: its catalogue system type.

    Distinguishes generators that share one component name and asset class, e.g. an air-source heat pump and a
    ground-source heat pump (both `HEAT_PUMP` at `heating-HeatPump`), or a conventional and condensing gas boiler.

    Args:
        type_of_system: The generator type in the catalogue's spelling, e.g. ``"air_source_heat_pump"``.
    """

    type_of_system: str

    KIND: ClassVar[DeviceKind] = DeviceKind.HEAT_GENERATOR
    TYPE_KEY: ClassVar[str] = "type_of_system"

    def continued_by(self, other: "StageDevice") -> bool:
        """Return whether `other` describes the same heat generator kind as this one."""
        return isinstance(other, HeatGeneratorDevice) and self.type_of_system == other.type_of_system

    def to_json(self) -> Dict[str, Any]:
        """Return the device identity as plain JSON."""
        return {StageDevices.KIND_KEY: self.KIND.value, self.TYPE_KEY: self.type_of_system}

    @classmethod
    def from_json(cls, raw: Mapping[str, Any], path: str) -> "HeatGeneratorDevice":
        """Read one heat-generator identity back from `to_json`'s shape."""
        return cls(type_of_system=StageRecordFields.non_empty_string(raw.get(cls.TYPE_KEY), f"{path}.{cls.TYPE_KEY}"))


@dataclass(frozen=True)
class BatteryDevice:
    """Identity of one stage's battery: its rated capacity in kWh and charging/discharging power in W.

    Distinguishes two batteries of the same capacity that differ in inverter power, e.g. 5 kWh / 2,500 W and
    5 kWh / 5,000 W, which share one asset class (`BATTERY`) and one sizing quantity (5 kWh).

    Args:
        capacity_in_kwh: The battery's rated capacity, in kWh.
        power_in_watt: The battery's charging and discharging power, in W.
    """

    capacity_in_kwh: float
    power_in_watt: float

    KIND: ClassVar[DeviceKind] = DeviceKind.BATTERY
    CAPACITY_KEY: ClassVar[str] = "capacity_in_kwh"
    POWER_KEY: ClassVar[str] = "power_in_watt"

    def continued_by(self, other: "StageDevice") -> bool:
        """Return whether `other` describes the same battery (equal rated capacity and power)."""
        return (
            isinstance(other, BatteryDevice)
            and self.capacity_in_kwh == other.capacity_in_kwh
            and self.power_in_watt == other.power_in_watt
        )

    def to_json(self) -> Dict[str, Any]:
        """Return the battery identity as plain JSON."""
        return {
            StageDevices.KIND_KEY: self.KIND.value,
            self.CAPACITY_KEY: self.capacity_in_kwh,
            self.POWER_KEY: self.power_in_watt,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any], path: str) -> "BatteryDevice":
        """Read one battery identity back from `to_json`'s shape."""
        return cls(
            capacity_in_kwh=StageRecordFields.positive_number(raw.get(cls.CAPACITY_KEY), f"{path}.{cls.CAPACITY_KEY}"),
            power_in_watt=StageRecordFields.positive_number(raw.get(cls.POWER_KEY), f"{path}.{cls.POWER_KEY}"),
        )


@dataclass(frozen=True)
class PvArrayDevice:
    """Identity of one stage's solar PV array: the face record as the request states it.

    Two records on the same roof face describe the same array when their stated fields agree, or an extension of it
    when only `used_area_in_percent` and `power_in_watt` change and both strictly grow. Any other change (smaller
    roof share, more power on the same share, different condition or year) is another array, bought whole.

    Args:
        face: The stated (non-null) fields of the array's face record; empty for an installation without records.
    """

    face: Mapping[str, Any]

    KIND: ClassVar[DeviceKind] = DeviceKind.PV_ARRAY
    FACE_KEY: ClassVar[str] = "face"
    SHARE_KEY: ClassVar[str] = "used_area_in_percent"
    POWER_KEY: ClassVar[str] = "power_in_watt"

    def continued_by(self, other: "StageDevice") -> bool:
        """Return whether `other` keeps or extends this array rather than replacing its modules."""
        if not isinstance(other, PvArrayDevice):
            return False
        before = {name: value for name, value in self.face.items() if value is not None}
        now = {name: value for name, value in other.face.items() if value is not None}
        now_compared = {name: value for name, value in now.items() if name != self.SHARE_KEY} if self.SHARE_KEY not in before else now
        if before == now_compared:
            return True
        before_power, now_power = self._number(before.get(self.POWER_KEY)), self._number(now.get(self.POWER_KEY))
        before_share, now_share = self._number(before.get(self.SHARE_KEY, 0.0)), self._number(now.get(self.SHARE_KEY, 0.0))
        if before_power is None or now_power is None or before_share is None or now_share is None:
            return False
        differing = {name for name in {*before, *now_compared} if before.get(name) != now_compared.get(name)}
        return differing <= {self.SHARE_KEY, self.POWER_KEY} and now_power > before_power and now_share > before_share

    @staticmethod
    def _number(value: Any) -> Optional[float]:
        """Return `value` as a finite float, or None for booleans and non-numeric values."""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        return float(value)

    def to_json(self) -> Dict[str, Any]:
        """Return the PV-array identity as plain JSON, face keys sorted."""
        return {
            StageDevices.KIND_KEY: self.KIND.value,
            self.FACE_KEY: {key: self.face[key] for key in sorted(self.face) if self.face[key] is not None},
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any], path: str) -> "PvArrayDevice":
        """Read one PV-array identity back from `to_json`'s shape."""
        face = raw.get(cls.FACE_KEY)
        if not isinstance(face, dict):
            raise StageRecordError(f"{path}.{cls.FACE_KEY} is not an object.")
        return cls(face={str(key): value for key, value in face.items() if value is not None})


StageDevice = Union[HeatGeneratorDevice, BatteryDevice, PvArrayDevice]


class StageDevices:
    """Serialization and parsing for `EconomicsStageRecord.devices`, dispatched by `DeviceKind`."""

    KIND_KEY: ClassVar[str] = "kind"

    @classmethod
    def from_json(cls, raw: Any, path: str) -> StageDevice:
        """Read one `StageDevice` back from its plain JSON object.

        Raises:
            StageRecordError: If `raw` is not an object, has an unknown `kind`, or fails its kind's validation.
        """
        if not isinstance(raw, dict):
            raise StageRecordError(f"{path} is not an object.")
        try:
            kind = DeviceKind(raw.get(cls.KIND_KEY))
        except ValueError:
            raise StageRecordError(
                f"{path}.{cls.KIND_KEY} is {raw.get(cls.KIND_KEY)!r}, not one of "
                f"{', '.join(member.value for member in DeviceKind)}."
            ) from None
        if kind is DeviceKind.HEAT_GENERATOR:
            return HeatGeneratorDevice.from_json(raw, path)
        if kind is DeviceKind.BATTERY:
            return BatteryDevice.from_json(raw, path)
        return PvArrayDevice.from_json(raw, path)

    @classmethod
    def map_from_json(cls, raw: Any, path: str) -> Dict[str, StageDevice]:
        """Read a subject -> `StageDevice` mapping from its plain JSON object.

        Raises:
            StageRecordError: If `raw` is not an object or any entry is malformed.
        """
        if not isinstance(raw, dict):
            raise StageRecordError(f"{path} is not an object.")
        return {str(subject): cls.from_json(entry, f"{path}.{subject}") for subject, entry in raw.items()}

    @staticmethod
    def map_to_json(devices: Mapping[str, StageDevice]) -> Dict[str, Dict[str, Any]]:
        """Serialize a subject -> `StageDevice` mapping as plain JSON sorted by subject."""
        return {subject: devices[subject].to_json() for subject in sorted(devices)}


@dataclass(frozen=True)
class EconomicsStageRecord:
    """One stage's economics stage record, as the translator wrote it into the stage's mapping report.

    See the module docstring for the JSON shape. `KEY` is where the record sits in the mapping report.

    Args:
        measures: The catalogue measures the stage carries out, in catalogue order. For a RenoVisor stage this
            includes the measures of earlier stages its package repeats.
        subjects: Cost subject -> the measure that created it, or None for a subject that was already in the house.
        unpriced_subjects: The subjects with no price behind them.
        costless_subjects: The subjects of a measure that costs nothing to carry out.
        subject_notes: Subject -> the sentence its `by_subject` row carries as `note`.
        replaces_subjects: Measure subject -> the reference subjects it replaces.
        energy_effect_not_simulated: The measures of `measures` that change energy use without HiSim simulating it:
            their cost is counted and that effect is not.
        catalogue: The translator's measure tables.
        devices: Cost subject -> device identity (`StageDevice`) for every device whose subject name and asset class
            alone do not tell two installations apart (heat generator, battery, solar PV arrays).
    """

    measures: Tuple[str, ...]
    subjects: Mapping[str, Optional[str]]
    unpriced_subjects: Tuple[str, ...]
    costless_subjects: Tuple[str, ...]
    subject_notes: Mapping[str, str]
    replaces_subjects: Mapping[str, List[str]]
    energy_effect_not_simulated: Tuple[str, ...]
    catalogue: StageCatalogue
    devices: Mapping[str, StageDevice] = field(default_factory=dict)

    #: The key of the record inside the mapping report.
    KEY: ClassVar[str] = "economics_stage"

    #: The one version of the record this engine reads and the translator writes. Version 2 added
    #: `energy_effect_not_simulated`; version 3 added `devices` so `staged` detects exchanged devices of the same class.
    SCHEMA_VERSION: ClassVar[int] = 3

    #: The JSON keys of the record.
    SCHEMA_VERSION_KEY: ClassVar[str] = "schema_version"
    MEASURES_KEY: ClassVar[str] = "measures"
    SUBJECTS_KEY: ClassVar[str] = "subjects"
    UNPRICED_SUBJECTS_KEY: ClassVar[str] = "unpriced_subjects"
    COSTLESS_SUBJECTS_KEY: ClassVar[str] = "costless_subjects"
    SUBJECT_NOTES_KEY: ClassVar[str] = "subject_notes"
    REPLACES_SUBJECTS_KEY: ClassVar[str] = "replaces_subjects"
    ENERGY_EFFECT_NOT_SIMULATED_KEY: ClassVar[str] = "energy_effect_not_simulated"
    DEVICES_KEY: ClassVar[str] = "devices"
    CATALOGUE_KEY: ClassVar[str] = "catalogue"

    #: What a mapping report without a record is refused with.
    MISSING_MESSAGE: ClassVar[str] = (
        "it carries no {key!r} record, which says which measures the stage carries out and which cost "
        "subjects they created. The report was written by a translator older than the record; translate "
        "the stage again with this image."
    )

    #: What a record of another version is refused with.
    VERSION_MESSAGE: ClassVar[str] = (
        "its {key!r} record has schema version {found!r}, and this engine reads version {expected}. "
        "Translate the stage again with this image."
    )

    def __post_init__(self) -> None:
        """Refuse a measure whose energy effect is said to be missing that the stage does not carry out.

        Raises:
            StageRecordError: Naming the first such measure.
        """
        for measure_id in self.energy_effect_not_simulated:
            if measure_id not in self.measures:
                raise StageRecordError(
                    f"{self._path(self.ENERGY_EFFECT_NOT_SIMULATED_KEY)} names {measure_id!r}, which is not one of "
                    f"the stage's {self._path(self.MEASURES_KEY)}."
                )

    def to_json(self) -> Dict[str, Any]:
        """Return the record as plain JSON, maps sorted by key, ready to be written into the mapping report."""
        return {
            self.SCHEMA_VERSION_KEY: self.SCHEMA_VERSION,
            self.MEASURES_KEY: list(self.measures),
            self.SUBJECTS_KEY: {subject: self.subjects[subject] for subject in sorted(self.subjects)},
            self.UNPRICED_SUBJECTS_KEY: list(self.unpriced_subjects),
            self.COSTLESS_SUBJECTS_KEY: list(self.costless_subjects),
            self.SUBJECT_NOTES_KEY: {subject: self.subject_notes[subject] for subject in sorted(self.subject_notes)},
            self.REPLACES_SUBJECTS_KEY: {
                subject: list(self.replaces_subjects[subject]) for subject in sorted(self.replaces_subjects)
            },
            self.ENERGY_EFFECT_NOT_SIMULATED_KEY: list(self.energy_effect_not_simulated),
            self.DEVICES_KEY: StageDevices.map_to_json(self.devices),
            self.CATALOGUE_KEY: self.catalogue.to_json(),
        }

    @classmethod
    def from_report(cls, report: Any) -> "EconomicsStageRecord":
        """Read the record out of a parsed mapping report.

        Args:
            report: The parsed `mapping_report.json`.

        Returns:
            The record.

        Raises:
            StageRecordError: If the report has no record, the record's `schema_version` is not `SCHEMA_VERSION`, or a
                key is missing or of the wrong type. The message is one sentence fragment saying which.
        """
        raw = report.get(cls.KEY) if isinstance(report, dict) else None
        if raw is None:
            raise StageRecordError(cls.MISSING_MESSAGE.format(key=cls.KEY))
        if not isinstance(raw, dict):
            raise StageRecordError(f"its {cls.KEY!r} record is not an object.")
        found = raw.get(cls.SCHEMA_VERSION_KEY)
        if found != cls.SCHEMA_VERSION or isinstance(found, bool):
            raise StageRecordError(cls.VERSION_MESSAGE.format(key=cls.KEY, found=found, expected=cls.SCHEMA_VERSION))
        return cls(
            measures=StageRecordFields.strings(raw.get(cls.MEASURES_KEY), cls._path(cls.MEASURES_KEY)),
            subjects=StageRecordFields.string_map(raw.get(cls.SUBJECTS_KEY), cls._path(cls.SUBJECTS_KEY), True),
            unpriced_subjects=StageRecordFields.strings(
                raw.get(cls.UNPRICED_SUBJECTS_KEY), cls._path(cls.UNPRICED_SUBJECTS_KEY)
            ),
            costless_subjects=StageRecordFields.strings(
                raw.get(cls.COSTLESS_SUBJECTS_KEY), cls._path(cls.COSTLESS_SUBJECTS_KEY)
            ),
            subject_notes=StageRecordFields.string_map(
                raw.get(cls.SUBJECT_NOTES_KEY), cls._path(cls.SUBJECT_NOTES_KEY), False
            ),
            replaces_subjects=StageRecordFields.string_lists(
                raw.get(cls.REPLACES_SUBJECTS_KEY), cls._path(cls.REPLACES_SUBJECTS_KEY)
            ),
            energy_effect_not_simulated=StageRecordFields.strings(
                raw.get(cls.ENERGY_EFFECT_NOT_SIMULATED_KEY), cls._path(cls.ENERGY_EFFECT_NOT_SIMULATED_KEY)
            ),
            catalogue=StageCatalogue.from_json(raw.get(cls.CATALOGUE_KEY), cls._path(cls.CATALOGUE_KEY)),
            devices=StageDevices.map_from_json(raw.get(cls.DEVICES_KEY), cls._path(cls.DEVICES_KEY)),
        )

    @classmethod
    def _path(cls, key: str) -> str:
        """Return how one key of the record is named in a refusal, e.g. `economics_stage.measures`."""
        return f"{cls.KEY}.{key}"

"""The in-memory form of an assembly file (``*.assembly.yaml``), lean v1.

An assembly (``assemblies_spec.md`` §2.1, §13.1) holds ordinary component entries whose names are
local to it, parameters with units, descriptions, defaults and ranges, ``exactly_one_of`` and
``all_or_none_of`` constraints, parameter-selected internal variants, an interface of ports and its test contract
(§9.4). The models hold exactly what the file says and know nothing about component classes; a value
a parameter or the import instance supplies is kept as the raw ``{$param: <name>}`` or ``{$derived: <name>}``
mapping the file wrote.
"""

from __future__ import annotations

import datetime
import enum
import re
from typing import Any, ClassVar, Dict, Mapping, Optional, Pattern, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hisim.config import NameSyntax
from hisim.energy_system.imports_model import Port
from hisim.energy_system.model import ComponentEntry, EnergySystemFile


class ParameterType(enum.Enum):
    """The type of an assembly parameter (§2.6)."""

    FLOAT = "float"
    INT = "int"
    BOOL = "bool"
    ENUM = "enum"
    STRING = "string"
    #: A list of mappings, such as the rating points of a unit. The config class of the member it feeds checks the mappings.
    RECORDS = "records"

    @property
    def is_numeric(self) -> bool:
        """Whether the parameter is a number, which is what carries a unit and a range."""
        return self in (ParameterType.FLOAT, ParameterType.INT)

    def written(self, value: Any) -> Any:
        """The value a written spelling stands for: ``none`` is "no value" (``None``), except for a string."""
        return None if value == "none" and self != ParameterType.STRING else value


class NoDefault:
    """Marks a parameter declared without a default, which the library check refuses."""

    def __repr__(self) -> str:
        """How messages and ``describe`` show the absence of a default."""
        return "<no default>"


#: The one instance of :class:`NoDefault`.
NO_DEFAULT = NoDefault()


class ParameterDeclaration(BaseModel):
    """One parameter of an assembly (§2.6, D24).

    Attributes:
        name: The parameter's key.
        type: Its type.
        unit: A member name of ``lt.Units`` (numeric parameters only).
        description: What it means.
        default: Its default; ``AUTO`` for a value a member's sizing law owns, ``None`` for "no
            value" (written ``none``), or :data:`NO_DEFAULT`.
        values: The allowed values of an ``enum``.
        range: ``(min, max)`` of a numeric parameter, the box the assembly is tested over.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    #: The keys a parameter declaration may carry.
    KEYS: ClassVar[Tuple[str, ...]] = ("type", "unit", "default", "values", "range", "description")

    name: str
    type: ParameterType
    unit: Optional[str] = None
    description: Optional[str] = None
    default: Any = NO_DEFAULT
    values: Optional[Tuple[Any, ...]] = None
    range: Optional[Tuple[float, float]] = None

    @property
    def has_default(self) -> bool:
        """Whether the parameter declares a default."""
        return not isinstance(self.default, NoDefault)

    @property
    def allowed_values(self) -> Optional[Tuple[Any, ...]]:
        """The closed set of values, if the parameter has one: its ``values``, or both booleans."""
        if self.values is not None:
            return self.values
        return (True, False) if self.type == ParameterType.BOOL else None

    def admits(self, value: Any) -> bool:
        """Whether a ``when:`` or condition value is one of the closed set; a bool admits only ``true``/``false``."""
        allowed = self.allowed_values
        if allowed is None or value not in allowed:
            return False
        return self.type != ParameterType.BOOL or isinstance(value, bool)


class ConstraintKind(enum.Enum):
    """The kinds of constraint across parameters an assembly may declare (§2.6).

    ``exactly_one_of`` states one member and leaves the others unstated, as the PV array's peak power
    or its share of the roof. ``all_or_none_of`` states every member or none of them, as the battery's
    capacity and inverter power, which its component sizes together (D31).
    """

    EXACTLY_ONE_OF = "exactly_one_of"
    ALL_OR_NONE_OF = "all_or_none_of"


class ParameterConstraint(BaseModel):
    """One entry of an assembly's ``constraints:`` list: its kind and the parameters it names.

    Attributes:
        kind: Which rule the constraint imposes.
        names: The parameters it names, two or more, as written.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ConstraintKind
    names: Tuple[str, ...]

    @property
    def text(self) -> str:
        """The constraint in one line, ``all_or_none_of [a, b]``.

        It is the spelling the import check's and the sampler's messages use for a constraint;
        ``describe`` lists the constraints with a colon after the kind, ``all_or_none_of: [a, b]``.
        """
        return f"{self.kind.value} [{', '.join(self.names)}]"


class MemberTemplate(BaseModel):
    """One member of an assembly: a component entry with local names, before expansion.

    Attributes:
        entry: The entry as written; its ``inputs`` and ``sizing_sources`` name other members, its
            ``config`` and constructor arguments may hold ``{$param: …}`` and ``{$derived: …}`` values, and
            its ``placeholders`` mark where the needs that lower into it land.
        preset_parameter: When the preset is written ``{$param: <name>}``, the parameter naming it.
        display: The English display template over the parameters (§2.4), or ``None``.
        source_path: The key path of the member's block in its file, for its line.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry: ComponentEntry
    preset_parameter: Optional[str] = None
    display: Optional[str] = None
    source_path: Tuple[str, ...] = ()

    @property
    def name(self) -> str:
        """The member's name, local to its assembly."""
        return self.entry.name


class VariantOption(BaseModel):
    """One option of an internal variant: the selector's values it covers and its own members."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    when: Tuple[Any, ...]
    components: Mapping[str, MemberTemplate] = Field(default_factory=dict)


class InternalVariant(BaseModel):
    """A parameter-selected internal variant (§2.6, §5.3): ``selected_by`` and its options."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    selected_by: str
    options: Mapping[str, VariantOption] = Field(default_factory=dict)

    def option_for(self, value: Any) -> Optional[VariantOption]:
        """The option whose ``when:`` covers a value of the selecting parameter."""
        return next((option for option in self.options.values() if value in option.when), None)


class MonotoneDirection(enum.Enum):
    """The direction a ``tests.monotone`` declaration expects (§9.4)."""

    INCREASING = "increasing"
    DECREASING = "decreasing"
    CONSTANT = "constant"


class BoundsDeclaration(BaseModel):
    """``tests.bounds``: an output (``Member.Output`` with its unit) or a KPI in a band."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    output: Optional[str] = None
    kpi: Optional[str] = None
    member: Optional[str] = None
    unit: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None


class MonotoneDeclaration(BaseModel):
    """``tests.monotone``: one parameter rises, a KPI of a member (or a derived KPI) moves one way.

    ``applies_when`` restricts the entry to the base samples whose parameters meet a conjunctive
    ``{parameter: [values]}`` condition, written like a port's ``required_when``; ``none`` and ``AUTO``
    name a parameter left unstated or to its sizing law. Example: the sweep of a heat pump's W35 SCOP
    with ``applies_when: {scop_en14825_w55: [none]}`` runs only from the bases that state no W55 SCOP,
    because with a W55 rating held fixed the calibrated COP near the W55 line's outlet temperatures
    does not move with the W35 rating. An empty mapping applies the entry to every base.

    An ``increasing`` or ``decreasing`` entry has to move its KPI from at least one of the regular starting points;
    a ``constant`` one states that the KPI does not react to the parameter.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    parameter: str
    kpi: str
    member: Optional[str] = None
    direction: MonotoneDirection
    applies_when: Mapping[str, Tuple[Any, ...]] = Field(default_factory=dict)

    @property
    def statement(self) -> str:
        """What the entry claims: ``area_in_m2 rises: Total thermal energy delivered of Collector increasing``."""
        return f"{self.parameter} rises: {self.kpi} of {self.member or 'the building (derived)'} {self.direction.value}"

    def unmet_condition(self, values: Mapping[str, Any], parameters: Mapping[str, ParameterDeclaration]) -> Optional[str]:
        """Return the first ``applies_when`` condition a parameter set does not meet, as text, or ``None``.

        Each listed value is read as its parameter's type writes it (:meth:`ParameterType.written`), so
        ``none`` matches a parameter whose value is ``None``. Example: with ``{scop_en14825_w55: [none]}``
        and W55 at 3.49 the text is ``scop_en14825_w55 is 3.49, and the entry applies only at none``.

        Args:
            values: The resolved parameter set of a base sample.
            parameters: The assembly's parameter declarations; the library check holds every name to one.

        Returns:
            The unmet condition, or ``None`` when every condition holds (always for an empty mapping).
        """
        for name, allowed in self.applies_when.items():
            written = [parameters[name].type.written(value) for value in allowed]
            value = values.get(name)
            if value not in written:
                listed = ", ".join(str(item) for item in allowed)
                return f"{name} is {'none' if value is None else value}, and the entry applies only at {listed}"
        return None


class ExpectDeclaration(BaseModel):
    """``tests.expect``: a KPI at the assembly's defaults lies in a band on the test weather."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kpi: str
    member: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None


class TestContract(BaseModel):
    """The test contract an assembly carries in its own file (§9.4, D24).

    Example: ``day: "2021-03-15"`` runs a solar collector's test on a day whose sun starts its pump, which 1 January does not.

    Attributes:
        day: The day the isolation run simulates, midnight to midnight: a day of 2021 (:attr:`DAY_PATTERN`).
        partners: Test partners the isolation run holds besides those the ports need, each named once, by their names
            in the library's ``test_partners.yaml``: a PV array and a heat pump beside an energy manager, which
            otherwise has nothing to control. The isolation run refuses a name the library does not register.
        bounds: The outputs and KPIs that stay in a band on every sample.
        monotone: The KPIs that rise, fall or stay constant as a parameter rises.
        expect: The KPIs that lie in a band at the defaults.
    """

    # The name starts with "Test", which pytest would collect from a test module that imports it.
    __test__: ClassVar[bool] = False

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The keys of the ``tests:`` block that hold a list of entries.
    ENTRY_KEYS: ClassVar[Tuple[str, ...]] = ("bounds", "monotone", "expect")

    #: The keys of the ``tests:`` block.
    KEYS: ClassVar[Tuple[str, ...]] = ("day", "partners", *ENTRY_KEYS)

    #: The day of an assembly that names none.
    DEFAULT_DAY: ClassVar[datetime.date] = datetime.date(2021, 1, 1)

    #: A day of 2021 written as YYYY-MM-DD, and nothing else: the reader and the JSON schema both use it. A run stays
    #: within one calendar year, and 2021 is the year of the stored household profiles. The weather files have 365 days, so
    #: that a leap year would read the weather of the wrong day from 29 February on.
    DAY_PATTERN: ClassVar[Pattern[str]] = re.compile(
        "^2021-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|1[0-9]|2[0-8]))$"
    )

    day: datetime.date = DEFAULT_DAY
    partners: Tuple[str, ...] = ()
    bounds: Tuple[BoundsDeclaration, ...] = ()
    monotone: Tuple[MonotoneDeclaration, ...] = ()
    expect: Tuple[ExpectDeclaration, ...] = ()

    @field_validator("day", mode="before")
    @classmethod
    def day_of_the_test_year(cls, value: Any) -> datetime.date:
        """Return the day a text or a date names, such as ``2021-07-05``; refuse anything :attr:`DAY_PATTERN` does not match."""
        # The text of a datetime, which is a date too, carries the time of day and is refused.
        text = value.isoformat() if isinstance(value, datetime.date) else value
        if not isinstance(text, str) or cls.DAY_PATTERN.fullmatch(text) is None:
            raise ValueError("a day of 2021 written as YYYY-MM-DD, such as 2021-07-05")
        return datetime.date.fromisoformat(text)

    @field_validator("partners", mode="before")
    @classmethod
    def distinct_partners(cls, value: Any) -> Tuple[str, ...]:
        """Return the names of a list such as ``[PVArray, HeatPump]``; refuse no list, a name twice and what is no name."""
        names = tuple(value) if isinstance(value, (list, tuple)) else (None,)
        if not all(NameSyntax.is_identifier(name) for name in names) or len(set(names)) < len(names):
            raise ValueError("a list of the names of test partners, each once")
        return names


class AssemblyFile(BaseModel):
    """A whole assembly file as read.

    Attributes:
        name: The assembly's library path as the file states it (``pv/array``).
        description: What it is.
        parameters: Its parameters, in written order.
        constraints: Its constraints, in written order.
        components: Its members outside every internal variant.
        variants: Its internal variants.
        ports: Its interface, every section's ports in one namespace.
        tests: Its test contract, or ``None`` when the file carries none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The schema version an assembly file is written in: the one of the energy-system files.
    SCHEMA_VERSION: ClassVar[int] = EnergySystemFile.SCHEMA_VERSION

    #: The value of ``kind`` that marks an assembly file.
    KIND: ClassVar[str] = "assembly"

    #: The grammar of a library path, ``<family>/<name>``: identifiers joined by ``/``.
    LIBRARY_PATH_PATTERN: ClassVar[Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(/[A-Za-z_][A-Za-z0-9_]*)+$")

    #: The top-level keys, in canonical order.
    TOP_LEVEL_KEYS: ClassVar[Tuple[str, ...]] = (
        "schema_version",
        "kind",
        "name",
        "description",
        "parameters",
        "constraints",
        "components",
        "variants",
        "interface",
        "tests",
    )

    #: The sections of the interface.
    INTERFACE_SECTIONS: ClassVar[Tuple[str, ...]] = ("needs", "provides", "observes")

    name: str
    description: Optional[str] = None
    parameters: Mapping[str, ParameterDeclaration] = Field(default_factory=dict)
    constraints: Tuple[ParameterConstraint, ...] = ()
    components: Mapping[str, MemberTemplate] = Field(default_factory=dict)
    variants: Mapping[str, InternalVariant] = Field(default_factory=dict)
    ports: Mapping[str, Port] = Field(default_factory=dict)
    tests: Optional[TestContract] = None

    @property
    def exactly_one_of(self) -> Tuple[Tuple[str, ...], ...]:
        """The parameters of every ``exactly_one_of`` constraint, in written order."""
        return tuple(item.names for item in self.constraints if item.kind == ConstraintKind.EXACTLY_ONE_OF)

    @property
    def all_or_none_of(self) -> Tuple[Tuple[str, ...], ...]:
        """The parameters of every ``all_or_none_of`` constraint, in written order."""
        return tuple(item.names for item in self.constraints if item.kind == ConstraintKind.ALL_OR_NONE_OF)

    def all_members(self) -> Tuple[MemberTemplate, ...]:
        """Every member template the file writes, each option's included, in written order."""
        members = list(self.components.values())
        for variant in self.variants.values():
            for option in variant.options.values():
                members.extend(option.components.values())
        return tuple(members)

    def member_names(self) -> Dict[str, str]:
        """Every member name, to the class path it is written with first."""
        names: Dict[str, str] = {}
        for member in self.all_members():
            names.setdefault(member.name, member.entry.class_path)
        return names

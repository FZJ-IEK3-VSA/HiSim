"""An import's parameters checked and resolved, its internal variants selected, its ports' states decided.

``assemblies_spec.md`` §2.6, §3.1. The resolved parameter set of one import (or instance) is the
assembly's defaults overridden by the values the import writes. Every value is checked against its
declaration — the type, the allowed values, the range of a numeric parameter — and the
``exactly_one_of`` and ``all_or_none_of`` constraints are checked on the resolved set. Nothing is
converted and nothing is defaulted beyond the declarations: a value that does not fit is a load
error naming the import, the parameter and what would fit.

A parameter is *stated* for a constraint when its resolved value is neither ``none``, nor ``AUTO``,
nor ``false``; ``0`` is a stated value. Stating one member of an ``exactly_one_of`` unstates the
others' defaults (D27): when the import writes one member, the others resolve to ``none`` whatever
their defaults; an import writing two members is refused. Written nothing, the defaults stand, and
the library check has made sure exactly one of them is stated. An ``all_or_none_of`` (D31) states
every member or none: an import stating some of its members and leaving others unstated is refused,
nothing is filled in for it.

:func:`resolve_selection` records every value that does not fit and every violated constraint of one
import for the assembly rules (``hisim/energy_system/rules/assemblies.py``, ``EF-76``, ``EF-77``) instead of
raising the first; :func:`select` raises the first, for a caller that selects one import alone.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from hisim.config.presets import presets_of
from hisim.config.sizing import AutoSize, sizable_fields
from hisim.energy_system.assemblies.model import AssemblyFile, MemberTemplate, ParameterDeclaration, ParameterType
from hisim.energy_system.errors import EnergySystemAssemblyError, EnergySystemErrorId, ImportRefusal
from hisim.energy_system.imports_model import Port, PortState, ValuePlaceholder


class ParameterChecks:
    """The value checks a parameter declaration imposes, and the constraint rule."""

    #: The spelling of a value a member's sizing law computes.
    AUTO_SPELLING: str = AutoSize.WIRE_SPELLING

    @classmethod
    def problem(  # pylint: disable=too-many-return-statements  # one return per rule a value can break
        cls, declaration: ParameterDeclaration, value: Any
    ) -> Optional[str]:
        """Names what is wrong with a value for a parameter, or ``None`` when it fits.

        ``none`` (Python ``None``) is "no value" and fits every parameter; ``AUTO`` fits a numeric
        or ``records`` parameter, leaving the field it feeds to its law.
        """
        if value is None or (value == cls.AUTO_SPELLING and (declaration.type.is_numeric or declaration.type == ParameterType.RECORDS)):
            return None
        kind = declaration.type
        if kind.is_numeric:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"{value!r} is not a number"
            if kind == ParameterType.INT and not isinstance(value, int):
                return f"{value!r} is not an integer"
            if declaration.range is not None and not declaration.range[0] <= value <= declaration.range[1]:
                return f"{value!r} lies outside the range [{declaration.range[0]}, {declaration.range[1]}]"
        elif kind == ParameterType.BOOL and not isinstance(value, bool):
            return f"{value!r} is not true or false"
        elif kind in (ParameterType.ENUM, ParameterType.STRING) and not isinstance(value, str):
            return f"{value!r} is not a string"
        elif kind == ParameterType.RECORDS and not (
            isinstance(value, (list, tuple)) and value and all(isinstance(record, Mapping) for record in value)
        ):
            return f"{value!r} is not a list of at least one mapping"
        if declaration.values is not None and value not in declaration.values:
            return f"{value!r} is not one of {', '.join(repr(item) for item in declaration.values)}"
        return None

    @classmethod
    def condition_value_fits(cls, declaration: ParameterDeclaration, value: Any) -> bool:
        """Whether a condition value has the shape its parameter's type allows, before reachability.

        A numeric parameter's condition names ``none`` or ``AUTO``; a string parameter takes any
        string; an enum or boolean takes one of its closed set or ``none``/``AUTO`` (§9.4).
        """
        if declaration.type.is_numeric:
            return value in ("none", cls.AUTO_SPELLING)
        if declaration.type == ParameterType.STRING:
            return isinstance(value, str)
        return value in ("none", cls.AUTO_SPELLING) or declaration.admits(value)

    @classmethod
    def unstated_field_problem(
        cls,
        member: MemberTemplate,
        config_class: type,
        field_name: str,
        value: Any,
        resolved: Mapping[str, Any],
    ) -> Optional[str]:
        """Describes why an unstated numeric parameter value cannot feed ``config_class.field_name``, or ``None``."""
        return _unstated_field_problem(member, config_class, field_name, value, resolved)

    @classmethod
    def carries_value(cls, value: Any) -> bool:
        """Whether a parameter's resolved value is one a field takes, neither ``none`` nor ``AUTO`` (G9: those write no line)."""
        return value is not None and value != cls.AUTO_SPELLING

    @classmethod
    def is_stated(cls, value: Any) -> bool:
        """Whether a resolved value counts for a constraint; by identity, so ``0`` is stated and ``false`` is not."""
        return value is not None and value is not False and value != cls.AUTO_SPELLING

    @classmethod
    def written_alone(cls, names: Tuple[str, ...], given: Mapping[str, Any], values: Dict[str, Any]) -> Optional[str]:
        """Applies one ``exactly_one_of`` to the values an import writes (D27), or names why it cannot.

        The one member the import states unstates the others' defaults: they resolve to ``none``. A member the
        import writes as ``none`` (or ``AUTO``/``false``) is an explicit unstatement, not a written member.

        Args:
            names: The constraint's members.
            given: The values the import writes.
            values: The resolved parameter set, updated in place.

        Returns:
            ``None``, or the violation when the import writes two or more members.
        """
        written = [name for name in names if name in given and cls.is_stated(given[name])]
        if len(written) > 1:
            return (
                f"the import states {len(written)} of them ({', '.join(written)}); state one, and the others "
                "resolve to none"
            )
        if written:
            values.update({name: None for name in names if name not in written})
        return None

    @classmethod
    def violation(cls, names: Tuple[str, ...], values: Mapping[str, Any]) -> Optional[str]:
        """Names how a resolved parameter set violates one ``exactly_one_of``, or ``None``."""
        stated = [name for name in names if cls.is_stated(values.get(name))]
        if len(stated) == 1:
            return None
        return f"exactly one of {', '.join(names)} is stated, but {len(stated)} are ({', '.join(stated) or 'none'})"

    @classmethod
    def partly_stated(cls, names: Tuple[str, ...], values: Mapping[str, Any]) -> Optional[str]:
        """Names how a resolved parameter set violates one ``all_or_none_of``, or ``None`` (D31).

        Example: ``capacity_in_kwh: 10`` with ``power_in_watt: AUTO`` gives "capacity_in_kwh = 10 is
        stated but power_in_watt is not; state both or neither".
        """
        stated = [name for name in names if cls.is_stated(values.get(name))]
        if not stated or len(stated) == len(names):
            return None
        unstated = [name for name in names if name not in stated]
        remedy = "state both or neither" if len(names) == 2 else "state all of them or none"
        return (
            ", ".join(f"{name} = {values.get(name)!r}" for name in stated)
            + f" {'is' if len(stated) == 1 else 'are'} stated but {', '.join(unstated)} "
            + f"{'is' if len(unstated) == 1 else 'are'} not; {remedy}"
        )


#: Sentinel indicating a member configured via a named constructor, whose static field origin is unknown.
_CONSTRUCTOR_ORIGIN: object = object()


def _field_origin_value(
    member: MemberTemplate, config_class: type, field_name: str, resolved: Mapping[str, Any]
) -> Any:
    """The value a member's preset (or the field's default) gives one config field.

    Args:
        member: The member whose preset may set the field.
        config_class: The member's configuration class.
        field_name: The top-level config field.
        resolved: The instance's resolved parameter set, for a parametrised preset.

    Returns:
        The preset's or field's default value, ``_CONSTRUCTOR_ORIGIN`` for a named constructor, or ``None``.
    """
    if member.entry.constructor is not None:
        return _CONSTRUCTOR_ORIGIN
    preset_name = member.entry.preset
    if member.preset_parameter is not None:
        preset_name = resolved.get(member.preset_parameter)
    if isinstance(preset_name, str):
        builder = presets_of(config_class).get(preset_name)
        if builder is not None:
            return getattr(builder.build(member.name), field_name)
    for field in dataclasses.fields(config_class):
        if field.name != field_name:
            continue
        if field.default is not dataclasses.MISSING:
            return field.default
        if field.default_factory is not dataclasses.MISSING:
            return field.default_factory()
        return None
    return None


def _unstated_field_problem(
    member: MemberTemplate, config_class: type, field_name: str, value: Any, resolved: Mapping[str, Any]
) -> Optional[str]:
    """Describes why an unstated numeric parameter value cannot feed ``config_class.field_name``, or ``None``."""
    is_sizable = field_name in sizable_fields(config_class)
    if value == ParameterChecks.AUTO_SPELLING:
        return (
            None
            if is_sizable
            else f"{config_class.__name__}.{field_name} (member '{member.name}') declares no sizing law, so "
            "nothing would fill an AUTO in"
        )
    origin = _field_origin_value(member, config_class, field_name, resolved)
    if origin is None:
        return None
    if origin is _CONSTRUCTOR_ORIGIN:
        ctor_name = member.entry.constructor.name if member.entry.constructor is not None else "constructor"
        return (
            f"{config_class.__name__}.{field_name} (member '{member.name}') is set by constructor "
            f"'{ctor_name}', so none would leave it unchanged"
        )
    if is_sizable:
        detail = (
            "is sized automatically when omitted (AUTO), so none would size it instead of disabling it"
            if isinstance(origin, AutoSize)
            else f"has default {origin!r}, so none would leave it unchanged"
        )
        return (
            f"{config_class.__name__}.{field_name} (member '{member.name}') {detail}; "
            "write AUTO to size it or an explicit value"
        )
    return (
        f"{config_class.__name__}.{field_name} (member '{member.name}') is a fixed field whose value "
        f"is {origin!r}, so none would leave it unchanged"
    )


def _unstated_parameter_refusals(
    assembly: AssemblyFile,
    members: Iterable[MemberTemplate],
    values: Mapping[str, Any],
    label: str,
    where: str,
) -> List[ImportRefusal]:
    """Refuse ``AUTO`` and ``none`` on numeric parameters whose fed config fields cannot honour them (G9, §2.6).

    ``AUTO`` asks a member's sizing law to fill the field in, so it is refused on a field with no law. ``none`` writes
    no line, so it is refused on a field whose preset or default is not ``None`` (including sizable fields that default
    to ``AUTO``), where it would silently leave that value or sizing law in place; an optional field already ``None``
    keeps its meaning, and ``exactly_one_of`` members keep ``none`` as explicit unstatement (D27).
    """
    exactly_one = {name for names in assembly.exactly_one_of for name in names}
    unstated = {
        name
        for name, value in values.items()
        if value == ParameterChecks.AUTO_SPELLING or (value is None and name not in exactly_one)
    }
    if not unstated:
        return []
    from hisim.energy_system.classes import ClassBinder  # pylint: disable=import-outside-toplevel  # avoid collection-time component-base import

    configs: Dict[str, type] = {}
    refusals: List[ImportRefusal] = []
    for member in members:
        for parameter, path in ValuePlaceholder.parameters(member.entry.config):
            declaration = assembly.parameters.get(parameter)
            if parameter not in unstated or declaration is None or not (declaration.type.is_numeric or declaration.type == ParameterType.RECORDS):
                continue
            value = values[parameter]
            spelling = "none" if value is None else str(value)
            if len(path) != 1:
                refusals.append(
                    ImportRefusal(
                        EnergySystemErrorId.PARAMETER_INVALID,
                        where,
                        f"the import sets the {declaration.type.value} parameter '{parameter}' of '{label}' to "
                        f"{spelling}, but it feeds the nested config value '{'.'.join(path)}' of member "
                        f"'{member.name}', which declares no top-level config field with a unit or sizing law.",
                    )
                )
                continue
            field_name = path[0]
            config_class = configs.get(member.name)
            if config_class is None:
                config_class = ClassBinder.config_class_of(member.name, member.entry)
                configs[member.name] = config_class
            if field_name not in getattr(config_class, "__dataclass_fields__", {}):
                continue
            problem = _unstated_field_problem(member, config_class, field_name, value, values)
            if problem is not None:
                refusals.append(
                    ImportRefusal(
                        EnergySystemErrorId.PARAMETER_INVALID,
                        where,
                        f"the import sets the {declaration.type.value} parameter '{parameter}' of '{label}' to "
                        f"{spelling}, but {problem}.",
                    )
                )
    return refusals


@dataclass(frozen=True)
class Selection:
    """The parameters of one import or instance resolved, and what they select.

    Attributes:
        given: The values the import wrote, as written.
        resolved: Every declared parameter's value after the defaults and the given values.
        variants: Internal variant to the option the parameters select.
        members: The members of the selected world, in written order.
        dropped: The names of members only an unselected option writes.
        parameters: The assembly's parameter declarations, for reading condition values as their type writes them.
    """

    given: Mapping[str, Any]
    resolved: Mapping[str, Any]
    variants: Mapping[str, str]
    members: Mapping[str, MemberTemplate]
    dropped: Tuple[str, ...]
    parameters: Mapping[str, ParameterDeclaration] = dataclasses.field(default_factory=dict)

    def state(self, port: Port) -> PortState:
        """A port's requirement state for these parameters (§3.1); a site entry's port has none to read."""
        if port.active_when and not self.holds(port.active_when):
            return PortState.INACTIVE
        if port.is_provision:
            return PortState.PROVIDED
        if port.required_when:
            return PortState.REQUIRED if self.holds(port.required_when) else PortState.INACTIVE
        return PortState.OPTIONAL if port.optional else PortState.REQUIRED

    def holds(self, conditions: Mapping[str, Tuple[Any, ...]]) -> bool:
        """Whether a conjunctive ``{parameter: [values]}`` condition holds.

        Each condition value is read as its parameter's type writes it, as
        ``MonotoneDeclaration.unmet_condition`` does, so ``none`` matches a non-string parameter
        whose resolved value is ``None`` and a string parameter only its literal ``"none"``.
        """
        for parameter, allowed in conditions.items():
            declaration = self.parameters.get(parameter)
            written = [declaration.type.written(value) for value in allowed] if declaration is not None else allowed
            if self.resolved.get(parameter) not in written:
                return False
        return True


#: The selection of a site entry: no parameters, no variants.
SITE = Selection(given={}, resolved={}, variants={}, members={}, dropped=(), parameters={})


def select(assembly: AssemblyFile, label: str, given: Mapping[str, Any], where: str) -> Selection:
    """Resolves and checks one import's parameters and selects its internal variants, raising the first refusal.

    The isolation harness selects the parameters of one sample this way; the expansion of a file calls
    :func:`resolve_selection`, which records every refusal. Example: ``select(model, "test/base.assembly.yaml",
    {"volume_in_liter": 900}, "import 'tank'")`` raises ``EF-76`` naming the range [50, 500].

    Args:
        assembly: The assembly imported, which the library check has accepted.
        label: Its file label, for messages.
        given: The parameter values the import (or instance) writes.
        where: The import (and instance) and its line, for messages.

    Returns:
        The selection.

    Raises:
        EnergySystemAssemblyError: The first refusal :func:`resolve_selection` records.
    """
    selection, refusals = resolve_selection(assembly, label, given, where)
    if selection is None:
        raise refusals[0].error(EnergySystemAssemblyError)
    return selection


def resolve_selection(
    assembly: AssemblyFile, label: str, given: Mapping[str, Any], where: str
) -> Tuple[Optional[Selection], Tuple[ImportRefusal, ...]]:
    """Resolves and checks one import's parameters and selects its internal variants, recording what does not fit.

    Every value the import writes is checked, and every refusal is recorded; the constraints are checked only on a
    resolved set whose values all fit, and the variants selected only once the constraints hold, since each reads
    what the step before resolved. Example: an import writing an unknown parameter and a value outside its range
    gets two ``EF-76`` refusals and no selection.

    Args:
        assembly: The assembly imported, which the library check has accepted.
        label: Its file label, for messages.
        given: The parameter values the import (or instance) writes.
        where: The import (and instance) and its line, for messages.

    Returns:
        The selection, or ``None`` with what was refused: ``EF-76`` for an unknown parameter, a value that does not
        fit or a variant selector left at no value, ``EF-77`` for a violated ``exactly_one_of`` or one the import
        writes two members of, and for an ``all_or_none_of`` stated in part.
    """
    declarations = assembly.parameters
    refusals: List[ImportRefusal] = []
    values: Dict[str, Any] = {name: declaration.default for name, declaration in declarations.items()}
    for name, value in given.items():
        declaration = declarations.get(name)
        if declaration is None:
            refusals.append(
                ImportRefusal(
                    EnergySystemErrorId.PARAMETER_INVALID,
                    where,
                    f"the import sets '{name}', which is not a parameter of '{label}'.",
                    alternatives=tuple(declarations),
                    alternatives_label="parameters",
                    offending_value=str(name),
                )
            )
            continue
        written = declaration.type.written(value)
        problem = ParameterChecks.problem(declaration, written)
        if problem is not None:
            refusals.append(
                ImportRefusal(
                    EnergySystemErrorId.PARAMETER_INVALID,
                    where,
                    f"the import sets the {declaration.type.value} parameter '{name}' of '{label}' to {problem}.",
                )
            )
            continue
        values[name] = written
    if refusals:
        return None, tuple(refusals)
    for names in assembly.exactly_one_of:
        violation = ParameterChecks.written_alone(names, given, values) or ParameterChecks.violation(names, values)
        if violation is not None:
            refusals.append(
                ImportRefusal(
                    EnergySystemErrorId.CONSTRAINT_VIOLATED,
                    where,
                    f"the parameters violate the constraint exactly_one_of [{', '.join(names)}] of '{label}': {violation}.",
                )
            )
    for names in assembly.all_or_none_of:
        violation = ParameterChecks.partly_stated(names, values)
        if violation is not None:
            refusals.append(
                ImportRefusal(
                    EnergySystemErrorId.CONSTRAINT_VIOLATED,
                    where,
                    f"the parameters violate the constraint all_or_none_of [{', '.join(names)}] of '{label}': {violation}.",
                )
            )
    if refusals:
        return None, tuple(refusals)
    members: Dict[str, MemberTemplate] = dict(assembly.components)
    variants: Dict[str, str] = {}
    offered: Set[str] = set()
    for variant in assembly.variants.values():
        option = variant.option_for(values[variant.selected_by])
        if option is None:
            refusals.append(
                ImportRefusal(
                    EnergySystemErrorId.PARAMETER_INVALID,
                    where,
                    f"the parameter '{variant.selected_by}' of '{label}' selects the variant '{variant.name}', but it "
                    f"resolves to {values[variant.selected_by]!r}, which no option covers.",
                    alternatives=tuple(repr(value) for option in variant.options.values() for value in option.when),
                    alternatives_label=f"values of '{variant.selected_by}'",
                )
            )
            continue
        variants[variant.name] = option.name
        members.update(option.components)
        for other in variant.options.values():
            offered.update(other.components)
    if refusals:
        return None, tuple(refusals)
    ordered = {member.name: member for member in assembly.all_members() if member.name in members}
    selected_members = {name: members[name] for name in ordered}
    refusals.extend(_unstated_parameter_refusals(assembly, selected_members.values(), values, label, where))
    if refusals:
        return None, tuple(refusals)
    selection = Selection(
        given=dict(given),
        resolved=values,
        variants=variants,
        members=selected_members,
        dropped=tuple(sorted(offered - set(members))),
        parameters=declarations,
    )
    return selection, ()

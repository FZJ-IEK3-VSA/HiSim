"""Rendering what the command line prints: one configuration class, and one file's facts.

Two of the ``energy-system`` verbs answer a question by describing something at length, and the
describing is most of their code. Keeping it here rather than beside the verbs leaves that module
about the shape of the command line — which words there are, what they take and where each of them
goes — and puts the layout of a page of output where a change to it can be read on its own.

Both renderers share one convention, which is what the small :class:`Report` base holds: a heading,
an item and a labelled detail, indented consistently, written to a stream the caller owns. Nothing
here decides anything and nothing here reads a file; they are handed the answer and lay it out.
"""

from __future__ import annotations

import dataclasses
import enum
import json
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO, Tuple

from hisim import log
from hisim.cli_exit import ExitCodes
from hisim.config.context import SizingContext
from hisim.config.introspection import ConfigDescription, ConstructorInfo, FieldInfo
from hisim.energy_system.bindings import facts_read_by
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.errors import EnergySystemError
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.record import ImportRecord
from hisim.energy_system.groups import expand_groups
from hisim.energy_system.loader import parse_energy_system, run_load_rules
from hisim.postprocessing.kpi_computation.kpi_address import ALL_KPIS_FILE_NAME


class Report:
    """The shared shape of the blocks this command line prints: headings, items and details.

    Both reports are the same kind of document — a title, then named sections, each holding items
    that may carry labelled details — so the indentation and the separation of a heading from what
    precedes it are decided once here. Keeping it a base class rather than a formatting function
    means a subclass can widen a column without re-stating the rest.
    """

    #: Indentation, in spaces, of a heading, of an item under it, and of an item's own details.
    HEADING_INDENT: int = 2
    CONTENT_INDENT: int = 4
    DETAIL_INDENT: int = 6

    @classmethod
    def _heading(cls, title: str, stream: TextIO) -> None:
        """Writes one section heading, preceded by a blank line separating it from the last."""
        log.console(f"\n{' ' * cls.HEADING_INDENT}{title}", stream=stream)

    @classmethod
    def _item(cls, text: str, stream: TextIO) -> None:
        """Writes one item of the current section."""
        log.console(f"{' ' * cls.CONTENT_INDENT}{text}", stream=stream)

    @classmethod
    def _detail(cls, label: str, value: str, stream: TextIO) -> None:
        """Writes one labelled detail line under the item it belongs to."""
        log.console(f"{' ' * cls.DETAIL_INDENT}{label}: {value}", stream=stream)


class DescriptionRenderer(Report):
    """Renders one configuration class as the block ``describe`` prints.

    Everything shown comes from :func:`~hisim.config.introspection.describe_config`, so the
    command is a rendering and nothing else: it cannot show a preset the executor would not
    accept, or omit one it would. The five sections follow the order an author needs them in —
    what can be set, what sets it for me, what I have to supply myself, what the system computes,
    and what this class computes for everybody else.
    """

    #: Width the field column is padded to, chosen so the longest HiSim field names still leave
    #: room for a type on an eighty-column terminal.
    FIELD_WIDTH: int = 44

    #: What is printed where a field or a parameter has no default at all, as opposed to one
    #: whose default happens to be ``None``.
    NO_DEFAULT: str = "(required)"

    #: How a union annotation opens, and the short spelling a sizable field's union is folded
    #: back into for display.
    UNION_PREFIX: str = "Union["
    SIZABLE_SPELLING: str = "Sizable"

    #: Label of the line listing what a preset sets on the plain fields, and the separator
    #: between two of its assignments. The label's width decides where a continuation line
    #: starts, so that a second assignment lines up under the first.
    SETS_LABEL: str = "sets"
    SETS_SEPARATOR: str = ","

    @classmethod
    def render(cls, description: ConfigDescription, steps: Sequence[Any], stream: TextIO) -> None:
        """Writes the whole description.

        Args:
            description: The description to render.
            steps: The class's preparation steps (:meth:`hisim.preparation.step.PreparationStep.steps_of`).
            stream: Where to write it.
        """
        log.console(description.config_class_name, stream=stream)
        cls._fields(description, stream)
        cls._presets(description, stream)
        cls._constructors(description, stream)
        cls._sizable(description, stream)
        cls._facts(description, stream)
        cls._preparation(steps, stream)

    @classmethod
    def _fields(cls, description: ConfigDescription, stream: TextIO) -> None:
        """Writes the settable fields with their types, defaults and sizability."""
        cls._heading("fields", stream)
        for field in description.fields:
            marker = "  [sizable]" if field.sizable else ""
            name = f"{field.name} ({cls.type_of(field)})".ljust(cls.FIELD_WIDTH)
            cls._item(f"{name} = {cls.value_of(field.default)}{marker}", stream)

    @classmethod
    def value_of(cls, value: Any) -> str:
        """Renders one configuration value — a field default, or what a preset sets it to.

        The one place a value becomes text in this report, so a default and the preset value
        that overrides it are never spelled two different ways. An enum is shown by member
        name, which is the spelling the declarative format itself reads and writes and so the
        one a reader can type back into a file; everything else is shown as its ``repr``, which
        keeps a float a float and puts quotes around a string.

        Example: ``FluidMediaType.PROPYLEN_GLYCOL`` renders as ``PROPYLEN_GLYCOL``, ``5000.0``
        as ``5000.0``, and a mandatory field's absent default as ``(required)``.

        Args:
            value: The value to render, or ``dataclasses.MISSING`` for a field with no default.

        Returns:
            The value as one short string.
        """
        if value is dataclasses.MISSING:
            return cls.NO_DEFAULT
        if isinstance(value, enum.Enum):
            return value.name
        return repr(value)

    @classmethod
    def type_of(cls, field: FieldInfo) -> str:
        """Renders a field's type the way the format's own documentation spells it.

        A sizable field is annotated as the union of its value type with the sizing sentinel and
        the law type, which is how the kernel expresses "this may be left to be sized" and is a
        mouthful nobody needs to read three times per class. It is folded back into the
        ``Sizable[T]`` spelling the source itself uses; every other type is shown as written.

        Args:
            field: The field to render.

        Returns:
            The type as one short string.
        """
        if not field.sizable or not field.type_name.startswith(cls.UNION_PREFIX):
            return field.type_name
        inner = field.type_name[len(cls.UNION_PREFIX):].split(",")[0].strip()
        return f"{cls.SIZABLE_SPELLING}[{inner}]"

    @classmethod
    def _presets(cls, description: ConfigDescription, stream: TextIO) -> None:
        """Writes each preset with the sizable fields it pins, leaves open, and computes its own way.

        A field the preset resolves by a law of its own gets a third line, ``law``, carrying that
        law rather than the one declared at the field: the ``sizable fields`` section below always
        prints the declared law, which for such a field is another preset's arithmetic.

        The ``sets`` line above them is the plain half: what this preset makes of the fields the
        sizing never touches. A preset that accepts every plain default has no such line at all,
        which is most of them and is the honest rendering — there is nothing to say.
        """
        cls._heading("presets", stream)
        if not description.presets:
            cls._item("(none)", stream)
            return
        for preset in description.presets:
            canonical = "  (canonical)" if preset.canonical else ""
            cls._item(f"{preset.name}{canonical}", stream)
            cls._sets(preset.sets, stream)
            cls._detail("pinned", ", ".join(preset.pinned) or "(nothing sizable)", stream)
            cls._detail("AUTO", ", ".join(preset.auto) or "(nothing left open)", stream)
            for field_name, law in preset.laws:
                cls._detail("law", f"{field_name} = {law}", stream)
            if preset.note:
                cls._detail("note", preset.note, stream)

    @classmethod
    def _sets(cls, assignments: Sequence[Any], stream: TextIO) -> None:
        """Writes the ``sets`` line of one preset: one assignment per line, aligned under the label.

        One field per line rather than as many as fit a guessed terminal width, because the list
        is short, because a reader scans it for a field name, and because a layout that never
        depends on the length of the values is the same layout in every run and in every diff of
        two runs. Every line but the last ends in a comma, so that the block reads as the one
        list it is::

              sets: heat_source_type = CONSTANT_THERMAL_POWER,
                    power_th_in_watt = 5000.0

        Args:
            assignments: The ``(field name, value)`` pairs the preset changes, in declaration
                order; nothing is written for an empty sequence.
            stream: Where to write them.
        """
        if not assignments:
            return
        indent = " " * (cls.DETAIL_INDENT + len(cls.SETS_LABEL) + len(": "))
        rendered = [f"{name} = {cls.value_of(value)}" for name, value in assignments]
        for position, line in enumerate(rendered):
            tail = cls.SETS_SEPARATOR if position < len(rendered) - 1 else ""
            if position == 0:
                cls._detail(cls.SETS_LABEL, f"{line}{tail}", stream)
            else:
                log.console(f"{indent}{line}{tail}", stream=stream)

    @classmethod
    def _constructors(cls, description: ConfigDescription, stream: TextIO) -> None:
        """Writes each named constructor as the call an author would write."""
        cls._heading("constructors", stream)
        if not description.constructors:
            cls._item("(none)", stream)
            return
        for entry in description.constructors:
            cls._item(cls.signature(entry), stream)
            if entry.note:
                cls._detail("note", entry.note, stream)

    @classmethod
    def signature(cls, entry: ConstructorInfo) -> str:
        """Renders one named constructor as ``name(parameter: type, other: type = default)``.

        Args:
            entry: The constructor to render.

        Returns:
            The one-line signature, the instance name omitted because the executor supplies it
            from the entry's own key and an author never writes it.
        """
        parameters = []
        for parameter in entry.parameters:
            rendered = f"{parameter.name}: {parameter.type_name}"
            if parameter.default is not dataclasses.MISSING:
                rendered = f"{rendered} = {parameter.default!r}"
            parameters.append(rendered)
        return f"{entry.name}({', '.join(parameters)})"

    @classmethod
    def _sizable(cls, description: ConfigDescription, stream: TextIO) -> None:
        """Writes each sizable field with its law, the facts it reads and where its value comes from."""
        cls._heading("sizable fields", stream)
        if not description.sizable_fields:
            cls._item("(none)", stream)
            return
        for field in description.sizable_fields:
            cls._item(field.name, stream)
            cls._detail("law", field.law, stream)
            facts = ", ".join(f"{fact} ({cardinality})" for fact, cardinality in field.facts_read)
            cls._detail("facts", facts or "(none)", stream)
            if field.fields_read:
                cls._detail("fields", ", ".join(field.fields_read), stream)
            cls._detail("kind", field.kind.explain(), stream)
            if field.note:
                cls._detail("note", field.note, stream)

    @classmethod
    def _facts(cls, description: ConfigDescription, stream: TextIO) -> None:
        """Writes the facts the class contributes to the rest of an energy system."""
        cls._heading("facts provided", stream)
        for fact in description.facts_provided or ("(none)",):
            cls._item(fact, stream)

    @classmethod
    def _preparation(cls, steps: Sequence[Any], stream: TextIO) -> None:
        """Writes the preparation steps: each kind, the kinds it reads and whether its results are filed in the cache."""
        cls._heading("preparation steps", stream)
        if not steps:
            cls._item("(none)", stream)
        for step in steps:
            cls._item(step.kind.name, stream)
            cls._detail("reads", ", ".join(kind.name for kind in step.reads) or "(none)", stream)
            filed = ", ".join(request_type.__name__ for request_type in step.filed_request_types)
            cls._detail("cached", f"the results of {filed}" if filed else "nothing; held in memory", stream)


class FactsRenderer(Report):
    """Renders the sizing resolution of a whole file: who provides what, and who reads it from whom.

    This is the report an author wants *before* a run, because it answers the two questions a
    sizing failure raises after one: which components could have supplied a fact, and which one
    a given consumer actually read it from. Both halves are printed even when resolution fails,
    with the kernel's own refusal underneath, so that a file which does not resolve still shows
    how far it got.

    The report opens with the file's knobs, which is what a consumer of a checked-in energy
    system edits: one boolean per group and one option name per variant. The two are listed
    together because they are one surface to whoever is configuring a run, even though they are
    two constructs — an independent add-on and an exclusive choice — to whoever authored it.
    """

    #: Width the fact column is padded to before the list of components: the longest fact name
    #: (a field of :class:`SizingContext`) and two spaces, so no fact runs into its components; and
    #: the wider width the resolution section needs because its left column carries a component name as well.
    FACT_WIDTH: int = max(len(field.name) for field in dataclasses.fields(SizingContext)) + 2
    CONSUMER_WIDTH: int = 54

    #: Width the knob names are padded to before their value, wide enough for the dotted
    #: ``variants.<name>`` spelling a caller edits.
    KNOB_WIDTH: int = 46

    @classmethod
    def render(cls, path: Path, stream: TextIO) -> int:
        """Loads a file, resolves its sizing without building anything, and writes the report.

        Args:
            path: The ``*.energy_system.yaml`` file to inspect.
            stream: Where to write the report.

        Returns:
            The exit code: zero when the file resolves, and the file-rejected code when it does
            not, the refusal having been written to the report itself.
        """
        authored = parse_energy_system(path)
        flat, imports = expand_imports(authored)
        expanded, _ = expand_groups(flat)
        run_load_rules(expanded, {}, None)
        log.console(f"{expanded.name} ({path})", stream=stream)
        cls._knobs(authored, imports, stream)
        bindings = validate_classes(expanded)
        cls._provided(bindings, stream)
        cls._consumed(bindings, stream)
        try:
            configured = configure_energy_system(expanded, bindings=bindings)
        except EnergySystemError as error:
            cls._heading("resolution", stream)
            for line in str(error).splitlines():
                cls._item(line, stream)
            return ExitCodes.FILE_REJECTED
        cls._resolved(configured, stream)
        cls._warnings(configured.warnings, stream)
        return ExitCodes.OK

    @classmethod
    def _knobs(cls, authored: Any, imports: ImportRecord, stream: TextIO) -> None:
        """Writes the switches of the authored file: a flag per group, an option per variant, an import's knobs.

        The authored file is read rather than the expanded one, because expansion is exactly
        what removes the knobs: a switched-off group is gone from it and a variant is resolved
        into the top level. Every option a variant offers is listed after the selected one, so
        the line says both what is set and what may be set instead. An import's knobs — its
        parameters as given and as resolved, and the option each internal variant selects — come
        from the import record the expansion wrote; a file without imports has none.

        Args:
            authored: The parsed file, before expansion.
            imports: The import record of its expansion.
            stream: Where to write the section.
        """
        cls._heading("knobs", stream)
        if not authored.groups and not authored.variants and imports.is_empty:
            cls._item("(none)", stream)
        for name, group in authored.groups.items():
            cls._item(f"{f'groups.{name}'.ljust(cls.KNOB_WIDTH)}{str(group.enabled).lower()}", stream)
        for name, variant in authored.variants.items():
            alternatives = ", ".join(option for option in variant.options if option != variant.selected)
            knob = f"variants.{name}".ljust(cls.KNOB_WIDTH)
            cls._item(f"{knob}{variant.selected}  (or {alternatives or '<nothing else>'})", stream)
        for record in imports.instances:
            knob = f"imports.{record.import_key}" + (f".{record.instance}" if record.instance is not None else "")
            cls._item(f"{knob.ljust(cls.KNOB_WIDTH)}{record.assembly}", stream)
            for label, values in (("given", record.parameters_given), ("resolved", record.parameters_resolved)):
                cls._detail(label, ", ".join(f"{key}={value!r}" for key, value in values.items()) or "(none)", stream)
            for variant, option in record.variants.items():
                cls._detail(f"variant {variant}", option, stream)

    @classmethod
    def _provided(cls, bindings: Any, stream: TextIO) -> None:
        """Writes every fact the file's components contribute, with the components providing it."""
        cls._heading("facts provided", stream)
        providers: dict = {}
        for name in bindings.names():
            for fact in bindings[name].description.facts_provided:
                providers.setdefault(fact, []).append(name)
        if not providers:
            cls._item("(none)", stream)
        for fact in sorted(providers):
            cls._item(f"{fact.ljust(cls.FACT_WIDTH)}{', '.join(providers[fact])}", stream)

    @classmethod
    def _consumed(cls, bindings: Any, stream: TextIO) -> None:
        """Writes every fact the file's components read, with the components reading it."""
        cls._heading("facts consumed", stream)
        consumers: dict = {}
        for name in bindings.names():
            for fact in facts_read_by(bindings[name].config_class):
                consumers.setdefault(fact, []).append(name)
        if not consumers:
            cls._item("(none)", stream)
        for fact in sorted(consumers):
            cls._item(f"{fact.ljust(cls.FACT_WIDTH)}{', '.join(consumers[fact])}", stream)

    @classmethod
    def _resolved(cls, configured: Any, stream: TextIO) -> None:
        """Writes one line per fact that was actually read, naming the provider and the rule."""
        cls._heading("resolution", stream)
        lookups = configured.report.lookups
        if not lookups:
            cls._item("(nothing was sized)", stream)
        for lookup in lookups:
            consumer = f"{lookup.consumer}.{lookup.fact}".ljust(cls.CONSUMER_WIDTH)
            candidates = ""
            if len(lookup.candidates) > 1:
                candidates = f"  of {', '.join(sorted(lookup.candidates))}"
            cls._item(f"{consumer}<- {lookup.source}  [{lookup.mode}]{candidates}", stream)

    @classmethod
    def _warnings(cls, warnings: Sequence[str], stream: TextIO) -> None:
        """Writes the warnings a run would print, which are never a reason to refuse a file."""
        cls._heading("warnings", stream)
        for warning in warnings or ("(none)",):
            cls._item(warning, stream)


class KpiAddressRenderer:
    """Lists the KPIs of a collection, one ``<dotted address> = <value> <unit>`` per line (``hisim kpis list``).

    The dotted form is the one the golden references use, ``<building>.<tag>.<key>``, so the part
    before `` = `` can be pasted into a golden diff search as it stands. The value is written as
    JSON (``null`` for a value that was not computed, a quoted string for a descriptive KPI), the
    unit as the entry carries it, and nothing after the value when the unit is empty. The entries
    come from
    :class:`~hisim.postprocessing.kpi_computation.kpi_address.KpiFinder`, which reads each entry's
    source from the entry and refuses a collection whose keys disagree with their entries.
    """

    #: The file a result directory holds the KPI collection in.
    FILE_NAME: str = ALL_KPIS_FILE_NAME

    @classmethod
    def document_path(cls, path: Path) -> Path:
        """The ``all_kpis.json`` a caller means: the file itself, or the one in a result directory.

        Raises:
            FileNotFoundError: If the path is neither such a file nor a directory holding one.
        """
        candidate = path / cls.FILE_NAME if path.is_dir() else path
        if not candidate.is_file():
            raise FileNotFoundError(
                f"No KPI collection at {candidate}: pass a result directory or its {cls.FILE_NAME}."
            )
        return candidate

    @classmethod
    def line(cls, address: Any, entry: Mapping[str, Any]) -> str:
        """The line of one KPI: ``<dotted address> = <value> <unit>``."""
        value = json.dumps(entry["value"], ensure_ascii=False)
        unit = entry.get("unit")
        return f"{address.dotted} = {value} {unit}" if unit else f"{address.dotted} = {value}"

    @classmethod
    def render(cls, entries: Sequence[Tuple[Any, Mapping[str, Any]]], stream: TextIO) -> None:
        """Writes one ``<dotted address> = <value> <unit>`` line per ``(address, entry)``, in collection order."""
        for address, entry in entries:
            log.console(cls.line(address, entry), stream=stream)

"""The readable English label of an input the cost engine records, built from committed name tables.

An *input* is one record of the provenance ledger: one number or choice a calculation used, named by its `parameter`,
a dotted path such as ``devices_IE.PV@2026.specific_investment``. `economics_result.json` and `result.json` list every
input behind a published value, and each carries a `label` beside its parameter, e.g. "Photovoltaics, price per kW",
so that a reader can show it without a lookup file.

A label is built from the parameter and the tables of ``input_names.json`` alone, never from text written per
calculation: one text per field, one name per asset class, energy carrier and catalogue measure, and the subsidy
schemes' own short names from their catalogue. A parameter the tables cannot name raises `InputLabelError`, so no
input is published under a bare identifier. The tables are keyed by the segments of the parameter as the ledger spells
them, so that a reader can translate the tables and rebuild every label in another language.
"""

from __future__ import annotations

import enum
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, ClassVar, Mapping, Optional, Pattern, Sequence, Tuple

from hisim.contracts.provenance import ParameterProvenance
from hisim.economics.codec import SchemaVersions
from hisim.loadtypes import ComponentType


class InputLabelError(ValueError):
    """An input the name tables cannot name: an unknown kind of parameter, or a row, field, scheme or subject without a name.

    Raised while a document is written, so a missing name fails the calculation instead of publishing an identifier.
    """


class NameTable(str, enum.Enum):
    """One table of ``input_names.json``; the value is its key in the file.

    Every table maps one segment of a parameter, as the ledger spells it, to its English text. `TEMPLATES` holds the
    patterns that join the parts of a label, e.g. "{asset_class}, {device_field}".
    """

    TEMPLATES = "templates"
    ASSET_CLASSES = "asset_classes"
    CARRIERS = "carriers"
    DEVICE_FIELDS = "device_fields"
    PER_UNITS = "per_units"
    ENERGY_PRICE_FIELDS = "energy_price_fields"
    CO2_PRICE_PATHS = "co2_price_paths"
    ALLOCATION_RULES = "allocation_rules"
    SUBSIDY_BENEFIT_TERMS = "subsidy_benefit_terms"
    SUBSIDY_CONTEXT_FIELDS = "subsidy_context_fields"
    PARAMETERS = "parameters"
    LOAN_TERMS = "loan_terms"
    ECONOMIC_CONTEXT = "economic_context"
    EXISTING_ASSET_FIELDS = "existing_asset_fields"
    SIMULATED_QUANTITIES = "simulated_quantities"
    TARIFF_TERMS = "tariff_terms"
    SUBJECT_FIELDS = "subject_fields"
    MEASURES = "measures"
    MATERIAL_FIELDS = "material_fields"
    ENVELOPE_ELEMENTS = "envelope_elements"
    ENVELOPE_FIELDS = "envelope_fields"


class LabelTemplate(str, enum.Enum):
    """One pattern of the `TEMPLATES` table: how the parts of one kind of parameter join into a label."""

    DEVICE_FIELD = "device_field"
    ENERGY_PRICE_FIELD = "energy_price_field"
    ESCALATION_RATE = "escalation_rate"
    CO2_PRICE = "co2_price"
    SUBSIDY_AMOUNT = "subsidy_amount"
    SUBSIDY_BENEFIT_KIND = "subsidy_benefit_kind"
    SUBSIDY_BENEFIT_TERM = "subsidy_benefit_term"
    SUBSIDY_CONTEXT = "subsidy_context"
    LOAN_TERM = "loan_term"
    EXISTING_ASSET = "existing_asset"
    TARIFF_TERM = "tariff_term"
    SUBJECT_FIELD = "subject_field"
    MATERIAL_FIELD = "material_field"
    ENVELOPE_FIELD = "envelope_field"


@dataclass(frozen=True)
class InputNames:
    """The committed English name tables of the inputs, read from ``input_names.json``.

    Example: ``InputNames.load().text(NameTable.CARRIERS, "ELECTRICITY")`` is "electricity". A text is written as it
    reads inside a label; `InputLabels` capitalises the first letter of the finished label.

    An entry of the asset classes' table states, beside its name, the value ``economics_result.json`` publishes for the
    class, because a parameter spells the heat pump ``HEAT_PUMP`` and a ``by_subject`` row ``HeatPump``. Only readers of
    the document need that value; the labels need the name, so `tables` holds the names.

    Args:
        tables: Every table of `NameTable`, each a mapping of a parameter segment to its text.
    """

    tables: Mapping[NameTable, Mapping[str, str]]

    #: The file the tables are read from, beside this module.
    FILE_PATH: ClassVar[Path] = Path(__file__).with_name("input_names.json")
    #: The version of the file's layout this module reads.
    SCHEMA_VERSION: ClassVar[int] = 1
    #: The keys of the file that are not tables.
    FILE_KEYS_BESIDE_TABLES: ClassVar[Tuple[str, ...]] = ("comment", "schema_version")
    #: The two keys of an entry of the asset classes' table: the name, and the value a published result states.
    ASSET_CLASS_NAME_KEY: ClassVar[str] = "name"
    ASSET_CLASS_RESULT_VALUE_KEY: ClassVar[str] = "result_value"

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "InputNames":
        """Read and check the name tables: every table of `NameTable` present, every text a non-empty string.

        Args:
            path: The file to read; None for `FILE_PATH`.

        Returns:
            The tables.

        Raises:
            ValueError: If the file has another schema version, lacks a table or has an unknown one, a table holds
                something other than non-empty strings, or an asset class does not state its name and its value in results.
        """
        file_path = cls.FILE_PATH if path is None else path
        with file_path.open(encoding="utf-8") as handle:
            raw = json.load(handle)
        if not SchemaVersions.is_stated(raw, cls.SCHEMA_VERSION):
            raise ValueError(f"{file_path} does not state the {SchemaVersions.KEY} {cls.SCHEMA_VERSION} this code reads.")
        known = {table.value for table in NameTable}
        unknown = sorted(set(raw) - known - set(cls.FILE_KEYS_BESIDE_TABLES))
        missing = sorted(known - set(raw))
        if unknown or missing:
            raise ValueError(f"{file_path}: unknown tables {unknown}, missing tables {missing}.")
        asset_classes = raw[NameTable.ASSET_CLASSES.value]
        keys = {cls.ASSET_CLASS_NAME_KEY, cls.ASSET_CLASS_RESULT_VALUE_KEY}
        incomplete = sorted(row for row, entry in asset_classes.items() if not isinstance(entry, dict) or set(entry) != keys)
        if incomplete:
            raise ValueError(f"{file_path}: the asset classes {incomplete} must each state exactly {sorted(keys)}.")
        raw[NameTable.ASSET_CLASSES.value] = {row: entry[cls.ASSET_CLASS_NAME_KEY] for row, entry in asset_classes.items()}
        tables = {}
        for table in NameTable:
            entries = raw[table.value]
            if not isinstance(entries, dict) or not all(isinstance(text, str) and text.strip() for text in entries.values()):
                raise ValueError(f"{file_path}: the table {table.value!r} must map each key to a non-empty text.")
            tables[table] = dict(entries)
        return cls(tables=tables)

    def text(self, table: NameTable, key: str) -> str:
        """Return the text of one key of one table.

        Example: ``InputNames.load().text(NameTable.DEVICE_FIELDS, "service_life_in_years")`` is "service life".

        Raises:
            InputLabelError: If the table has no text for the key.
        """
        entries = self.tables[table]
        if key not in entries:
            raise InputLabelError(f"The name table {table.value!r} of {self.FILE_PATH.name} has no text for {key!r}; add one.")
        return entries[key]

    def compose(self, template: LabelTemplate, **parts: str) -> str:
        """Return one template of `TEMPLATES` filled with the named parts, e.g. "heat pump, service life".

        Raises:
            InputLabelError: If the template has no entry or names a part that was not given.
        """
        pattern = self.text(NameTable.TEMPLATES, template.value)
        try:
            return pattern.format(**parts)
        except KeyError as missing:
            raise InputLabelError(f"The template {template.value!r} names the part {missing} that its parameter does not give.") from missing


@dataclass(frozen=True)
class SubjectNaming:
    """What each cost subject of an evaluation is priced as, so that an input of one subject can be named.

    A *cost subject* is one thing that costs money over the horizon, e.g. the component "PVSystem" or the envelope
    measure "external_insulation"; its inputs are named ``<subject>.<field>``, e.g. ``PVSystem.size``. A subject is
    named after the asset class it is priced as ("photovoltaics"), and a subject without one, a measure HiSim holds no
    price for, after its catalogue measure ("hot water tank and pipe insulation").

    Args:
        asset_classes: Subject -> the asset class its cost facts price it as.
        measure_ids: Subject -> the catalogue measure that created it.
    """

    asset_classes: Mapping[str, ComponentType]
    measure_ids: Mapping[str, str]

    def name(self, names: InputNames, subject: str) -> str:
        """Return the name of one subject: its asset class's name, else its measure's name.

        Raises:
            InputLabelError: If the subject has neither, or the table has no name for them.
        """
        asset_class = self.asset_classes.get(subject)
        if asset_class is not None:
            return names.text(NameTable.ASSET_CLASSES, asset_class.name)
        measure_id = self.measure_ids.get(subject)
        if measure_id is not None:
            return names.text(NameTable.MEASURES, measure_id)
        raise InputLabelError(f"The cost subject {subject!r} has no asset class and no catalogue measure to be named after.")

    def subjects(self) -> Sequence[str]:
        """Return every subject this naming knows, each once."""
        return sorted(set(self.asset_classes) | set(self.measure_ids))


class InputLabels:
    """Builds the English label of one input of the cost ledger from its parameter.

    Example::

        labels = InputLabels(InputNames.load(), SubjectNaming({"PVSystem": ComponentType.PV}, {}), {})
        labels.label(record)  # devices_IE.PV@2026.specific_investment, EUR/kW -> "Photovoltaics, price per kW"

    The first segments of a parameter say what kind of input it is (a device row, a subsidy scheme, a parameter of
    the evaluation, ...); each kind is named by its own rule. A parameter of no known kind is a field of a cost
    subject, ``<subject>.<field>``.

    Args:
        names: The name tables.
        subjects: What the evaluation's cost subjects are priced as.
        scheme_names: Subsidy scheme id -> the scheme's name in a label (`SubsidyScheme.short_label`).
        material_names: Insulation material id (`asp_id`) -> the contract's own name of the material (`name` in
            ``materials.yaml``), for the inputs of result.json's embodied carbon; empty where no material is named.
    """

    #: A device or energy price row's field, e.g. ``devices_IE.PV@2026.specific_investment``. The year is part of every row.
    DATABASE_ROW: ClassVar[Pattern[str]] = re.compile(r"^(?P<file>devices|energy_prices)_[A-Z]{2}\.(?P<row>[A-Z0-9_]+)@\d{4}\.(?P<field>\w+)$")
    #: A rate of a country's escalation defaults, e.g. ``escalation_defaults_IE.carriers.ELECTRICITY``.
    ESCALATION: ClassVar[Pattern[str]] = re.compile(r"^escalation_defaults_[A-Z]{2}\.(?P<group>carriers|asset_classes)\.(?P<row>[A-Z0-9_]+)$")
    #: A point of a CO2 price path, e.g. ``co2_price_paths.IE.central@2030`` or ``co2_price_paths.eu_shared.ets2_central@2030``.
    CO2_PRICE: ClassVar[Pattern[str]] = re.compile(r"^co2_price_paths\.[^.]+\.(?P<path>[^.@]+)@(?P<year>\d{4})$")
    #: A value of a rent allocation file, e.g. ``allocation_DE_2024.modernization_levy.levy_rate_per_year``.
    ALLOCATION: ClassVar[Pattern[str]] = re.compile(r"^allocation_[A-Z]{2}_\d{4}\.(?P<rule>[\w.]+)$")
    #: A subsidy scheme's award, or one value of its benefit, e.g. ``subsidy.DE_KFW_358_LOAN_2024.benefit.term``.
    SUBSIDY: ClassVar[Pattern[str]] = re.compile(r"^subsidy\.(?P<scheme>[^.]+)(?:\.benefit\.(?P<term>\w+))?$")
    #: A price or escalation rate the economic parameters state for one carrier.
    STATED_ENERGY_PRICE: ClassVar[Pattern[str]] = re.compile(r"^energy_prices\.(?P<carrier>[A-Z_]+)\.(?P<field>\w+)$")
    STATED_ESCALATION_RATE: ClassVar[Pattern[str]] = re.compile(r"^energy_price_escalation_rates\.(?P<carrier>[A-Z_]+)$")
    #: A field of an asset of the existing-asset register, e.g. ``existing_assets.GAS_HEATER.installation_year``.
    EXISTING_ASSET: ClassVar[Pattern[str]] = re.compile(r"^existing_assets\.(?P<row>[A-Z0-9_]+)\.(?P<field>\w+)$")
    #: A quantity the simulation computed, of one carrier or of the whole house, e.g. ``simulation.ELECTRICITY.energy_bought``.
    SIMULATED: ClassVar[Pattern[str]] = re.compile(r"^simulation\.(?:(?P<carrier>[A-Z_]+)\.)?(?P<quantity>\w+)$")
    #: A property of an insulation material as the calculation request states it, e.g.
    #: ``materials.eps_rigid_board.co2_footprint_a1_a3_c3_c4_kg_m2``.
    MATERIAL: ClassVar[Pattern[str]] = re.compile(r"^materials\.(?P<material>[^.]+)\.(?P<field>\w+)$")
    #: A quantity of one envelope element, e.g. ``envelope.facade.area_in_m2``.
    ENVELOPE: ClassVar[Pattern[str]] = re.compile(r"^envelope\.(?P<element>[a-z_]+)\.(?P<field>\w+)$")
    #: A term of an explicit tariff contract, e.g. ``tariffs.DE_DYNAMIC_SYNTHETIC_2024.standing_charge_in_euro_per_year``.
    TARIFF: ClassVar[Pattern[str]] = re.compile(r"^tariffs\.(?P<contract>[^.]+)\.(?P<term>.+)$")
    #: A tariff term priced per time band, whose band name is the contract's own.
    TARIFF_BAND: ClassVar[Pattern[str]] = re.compile(r"^supply\.bands\.(?P<band>[^.]+)\.price_in_euro_per_kwh$")
    #: The key of `TARIFF_TERMS` that names every band price.
    TARIFF_BAND_KEY: ClassVar[str] = "supply.bands.{band}.price_in_euro_per_kwh"
    #: The key of `PER_UNITS` for a value per whole device, whose unit has no denominator ("EUR", "kg").
    WHOLE_DEVICE_KEY: ClassVar[str] = "device"
    #: The unit of a subsidy amount; a categorical subsidy value is the scheme's kind of benefit.
    SUBSIDY_AMOUNT_UNIT: ClassVar[str] = "EUR"

    def __init__(self, names: InputNames, subjects: SubjectNaming, scheme_names: Mapping[str, str], material_names: Optional[Mapping[str, str]] = None) -> None:
        """Keep the tables, the subjects, the scheme and material names, and the rule of each kind of parameter by its prefix."""
        self._names = names
        self._subjects = subjects
        self._scheme_names = dict(scheme_names)
        self._material_names = dict(material_names or {})
        self._rules: Tuple[Tuple[str, Callable[[ParameterProvenance, str], str]], ...] = (
            ("devices_", self._database_row),
            ("energy_prices_", self._database_row),
            ("escalation_defaults_", self._escalation),
            ("co2_price_paths.", self._co2_price),
            ("allocation_", self._allocation),
            ("subsidy.", self._subsidy),
            ("subsidy_context.", self._subsidy_context),
            ("parameters.", self._parameter),
            ("financing.", self._loan_term),
            ("economic_context.", self._economic_context),
            ("existing_assets.", self._existing_asset),
            ("simulation.", self._simulated),
            ("tariffs.", self._tariff),
            ("materials.", self._material),
            ("envelope.", self._envelope),
        )

    def label(self, record: ParameterProvenance) -> str:
        """Return the label of one input, its first letter capitalised, e.g. "Photovoltaics, price per kW".

        Raises:
            InputLabelError: If the parameter is of no known kind, or a table has no text for one of its parts.
        """
        parameter = record.parameter
        rule = next((rule for prefix, rule in self._rules if parameter.startswith(prefix)), None)
        text = rule(record, parameter) if rule is not None else self._subject_field(parameter)
        return text[0].upper() + text[1:]

    @staticmethod
    def per_unit_key(unit: Optional[str]) -> str:
        """Return the key of `PER_UNITS` that names what a value is per: the unit's denominator, or a whole device.

        Example: "EUR/kW" gives "kW", "kg/liter" gives "liter", and "EUR", the price of a meter as a whole, gives
        "device".

        Raises:
            InputLabelError: If the value has no unit, so it is no price or mass per anything.
        """
        if unit is None:
            raise InputLabelError("A value per unit of size needs a unit to say what it is per; this one has none.")
        return unit.split("/", 1)[1] if "/" in unit else InputLabels.WHOLE_DEVICE_KEY

    @staticmethod
    def subject_of(parameter: str, subjects: Sequence[str]) -> Optional[str]:
        """Return the subject a parameter ``<subject>.<field>`` belongs to: the longest subject it starts with.

        Example: ``subject_of("Envelope.Windows.size", ["Envelope", "Envelope.Windows"])`` is "Envelope.Windows": a
        subject's name may contain dots, so the longest match decides.

        Returns:
            The subject, or None when the parameter starts with none of them.
        """
        matches = [subject for subject in subjects if parameter.startswith(subject + ".")]
        return max(matches, key=len) if matches else None

    @staticmethod
    def matched(pattern: Pattern[str], text: str) -> "re.Match[str]":
        """Return the match of a parameter, or a part of one, against the shape its prefix promises.

        Example: ``matched(InputLabels.EXISTING_ASSET, "existing_assets.GAS_HEATER.size")`` gives the row "GAS_HEATER"
        and the field "size"; ``"existing_assets.size"`` raises, since a parameter of that prefix always names its row.

        Raises:
            InputLabelError: If the text does not have the shape.
        """
        match = pattern.match(text)
        if match is None:
            raise InputLabelError(f"The parameter part {text!r} has not the shape {pattern.pattern!r} its prefix promises.")
        return match

    def _database_row(self, record: ParameterProvenance, parameter: str) -> str:
        """Name a device or energy price row's field: the row's name and the field's text, e.g. "heat pump, service life"."""
        match = self.matched(self.DATABASE_ROW, parameter)
        if match["file"] == "energy_prices":
            return self._names.compose(
                LabelTemplate.ENERGY_PRICE_FIELD,
                carrier=self._names.text(NameTable.CARRIERS, match["row"]),
                energy_price_field=self._names.text(NameTable.ENERGY_PRICE_FIELDS, match["field"]),
            )
        field_text = self._names.text(NameTable.DEVICE_FIELDS, match["field"])
        if "{per_unit}" in field_text:
            field_text = field_text.format(per_unit=self._names.text(NameTable.PER_UNITS, self.per_unit_key(record.unit)))
        return self._names.compose(
            LabelTemplate.DEVICE_FIELD, asset_class=self._names.text(NameTable.ASSET_CLASSES, match["row"]), device_field=field_text
        )

    def _escalation(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a rate of a country's escalation defaults: its carrier's or asset class's name."""
        match = self.matched(self.ESCALATION, parameter)
        table = NameTable.CARRIERS if match["group"] == "carriers" else NameTable.ASSET_CLASSES
        return self._names.compose(LabelTemplate.ESCALATION_RATE, row=self._names.text(table, match["row"]))

    def _co2_price(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a point of a CO2 price path: its year and the path's name, e.g. "CO2 price in 2030, central path"."""
        match = self.matched(self.CO2_PRICE, parameter)
        return self._names.compose(
            LabelTemplate.CO2_PRICE, year=match["year"], co2_price_path=self._names.text(NameTable.CO2_PRICE_PATHS, match["path"])
        )

    def _allocation(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a value of a rent allocation file by its rule's text."""
        return self._names.text(NameTable.ALLOCATION_RULES, self.matched(self.ALLOCATION, parameter)["rule"])

    def _subsidy(self, record: ParameterProvenance, parameter: str) -> str:
        """Name a subsidy scheme's award or benefit value: the scheme's short name and what the value is.

        An award is recorded once as the scheme's kind of benefit (a text such as "LUMP_SUM") and once as its amount in
        euro; a soft loan's terms are values of its benefit.
        """
        match = self.matched(self.SUBSIDY, parameter)
        scheme_id = match["scheme"]
        if scheme_id not in self._scheme_names:
            raise InputLabelError(f"The subsidy scheme {scheme_id!r} has no name in its catalogue.")
        scheme = self._scheme_names[scheme_id]
        if match["term"] is not None:
            term = self._names.text(NameTable.SUBSIDY_BENEFIT_TERMS, match["term"])
            return self._names.compose(LabelTemplate.SUBSIDY_BENEFIT_TERM, scheme=scheme, subsidy_benefit_term=term)
        if isinstance(record.value, str):
            return self._names.compose(LabelTemplate.SUBSIDY_BENEFIT_KIND, scheme=scheme)
        if record.unit == self.SUBSIDY_AMOUNT_UNIT:
            return self._names.compose(LabelTemplate.SUBSIDY_AMOUNT, scheme=scheme)
        raise InputLabelError(f"The subsidy value {parameter!r} in {record.unit!r} is neither a kind of benefit nor an amount in euro.")

    def _subsidy_context(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name an answer of the subsidy context, e.g. "grant eligibility, construction year of the building"."""
        field_text = self._names.text(NameTable.SUBSIDY_CONTEXT_FIELDS, parameter.split(".", 1)[1])
        return self._names.compose(LabelTemplate.SUBSIDY_CONTEXT, subsidy_context_field=field_text)

    def _parameter(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a parameter of the whole evaluation; a price or escalation rate it states for one carrier like a database one."""
        rest = parameter.split(".", 1)[1]
        price = self.STATED_ENERGY_PRICE.match(rest)
        if price is not None:
            return self._names.compose(
                LabelTemplate.ENERGY_PRICE_FIELD,
                carrier=self._names.text(NameTable.CARRIERS, price["carrier"]),
                energy_price_field=self._names.text(NameTable.ENERGY_PRICE_FIELDS, price["field"]),
            )
        rate = self.STATED_ESCALATION_RATE.match(rest)
        if rate is not None:
            return self._names.compose(LabelTemplate.ESCALATION_RATE, row=self._names.text(NameTable.CARRIERS, rate["carrier"]))
        return self._names.text(NameTable.PARAMETERS, rest)

    def _loan_term(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a term of the financing plan, e.g. "loan, interest rate"."""
        return self._names.compose(LabelTemplate.LOAN_TERM, loan_term=self._names.text(NameTable.LOAN_TERMS, parameter.split(".", 1)[1]))

    def _economic_context(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a fact of the economic context, e.g. "living area"."""
        return self._names.text(NameTable.ECONOMIC_CONTEXT, parameter.split(".", 1)[1])

    def _existing_asset(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a field of an existing asset, e.g. "existing gas boiler, installation year"."""
        match = self.matched(self.EXISTING_ASSET, parameter)
        return self._names.compose(
            LabelTemplate.EXISTING_ASSET,
            asset_class=self._names.text(NameTable.ASSET_CLASSES, match["row"]),
            existing_asset_field=self._names.text(NameTable.EXISTING_ASSET_FIELDS, match["field"]),
        )

    def _simulated(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a simulated quantity, e.g. "electricity bought per year" or "useful heat delivered per year"."""
        match = self.matched(self.SIMULATED, parameter)
        text = self._names.text(NameTable.SIMULATED_QUANTITIES, match["quantity"])
        carrier = self._names.text(NameTable.CARRIERS, match["carrier"]) if match["carrier"] is not None else None
        if ("{carrier}" in text) != (carrier is not None):
            raise InputLabelError(f"The simulated quantity {parameter!r} and its text {text!r} disagree on whether it is of one carrier.")
        return text.format(carrier=carrier) if carrier is not None else text

    def _tariff(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a term of an explicit tariff contract, e.g. "tariff, standing charge per year"."""
        term = self.matched(self.TARIFF, parameter)["term"]
        band = self.TARIFF_BAND.match(term)
        if band is not None:
            term_text = self._names.text(NameTable.TARIFF_TERMS, self.TARIFF_BAND_KEY).format(band=band["band"])
        else:
            term_text = self._names.text(NameTable.TARIFF_TERMS, term)
        return self._names.compose(LabelTemplate.TARIFF_TERM, tariff_term=term_text)

    def _material(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a property of an insulation material, e.g. "EPS Rigid board, CO2 footprint per m2".

        Raises:
            InputLabelError: If the material has no name.
        """
        match = self.matched(self.MATERIAL, parameter)
        if match["material"] not in self._material_names:
            raise InputLabelError(f"The material {match['material']!r} has no name in the contract's materials.yaml.")
        return self._names.compose(
            LabelTemplate.MATERIAL_FIELD,
            material=self._material_names[match["material"]],
            material_field=self._names.text(NameTable.MATERIAL_FIELDS, match["field"]),
        )

    def _envelope(self, _record: ParameterProvenance, parameter: str) -> str:
        """Name a quantity of an envelope element, e.g. "facade, area"."""
        match = self.matched(self.ENVELOPE, parameter)
        return self._names.compose(
            LabelTemplate.ENVELOPE_FIELD,
            envelope_element=self._names.text(NameTable.ENVELOPE_ELEMENTS, match["element"]),
            envelope_field=self._names.text(NameTable.ENVELOPE_FIELDS, match["field"]),
        )

    def _subject_field(self, parameter: str) -> str:
        """Name a field of a cost subject, ``<subject>.<field>``: the subject's name and the field's text.

        Raises:
            InputLabelError: If the parameter belongs to no known subject.
        """
        subject = self.subject_of(parameter, self._subjects.subjects())
        if subject is None:
            raise InputLabelError(f"The input {parameter!r} is of no known kind and belongs to no cost subject of the evaluation.")
        field_text = self._names.text(NameTable.SUBJECT_FIELDS, parameter[len(subject) + 1:])
        return self._names.compose(LabelTemplate.SUBJECT_FIELD, subject=self._subjects.name(self._names, subject), subject_field=field_text)

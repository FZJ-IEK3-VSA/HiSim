"""The refurbishment-variants document: what TABULA's usual and advanced refurbishment are for every selectable house.

A home inventory states ``building_config.general.retrofit_status`` -- ``unrenovated``, ``usual_refurb`` or
``advanced_refurb`` -- and HiSim simulates the house as TABULA's variant ``001``, ``002`` or ``003`` of its band.
This document says, once per image, what each answer stands for: per country, typology and band, the
three variants with the U-value HiSim simulates for each envelope element, the air infiltration rate and
the thermal-bridging surcharge, and what the refurbished variants did to each part of the envelope, as
occurrences of the contract's ``measures.yaml`` measures -- the form ``already_performed_measures`` takes::

    python -m hisim.renovisor variants --out refurbishment_variants.json

TABULA names what a variant did with a measure code per sub-element (``IE.Wall.Fill Bead10cm.01``,
``NL.Roof.Ins.02``). The mapping from a code to a measure is the file ``tabula_measures.yaml`` beside this
module (:class:`TabulaMeasures`): one entry per code, naming the measure or a rule that chooses it by the
row's roof type or cellar condition. The numbers of an occurrence come from the row: the thickness is
``d_Insulation_Measure`` (or the code's own figure), and the conductivity is the thickness over
``R_Measure``, so the occurrence reproduces the resistance TABULA added. A code that states a U-value only
gets the layer that, added to the unrenovated construction, gives the row's U-value (:class:`Occurrences`).

The document reads nothing but the image -- the TABULA table, the vendored contract files and the mapping
file -- and simulates nothing, so it builds in seconds, carries no timestamp and is byte-identical for one
commit. Before it is written it is validated against ``refurbishment-variants.schema.json`` of the interface
bundle, every variant's occurrences against the contract's expanded inventory schema, and the mapping file
against the table, the catalogue and ``materials.yaml`` in both directions; any failure raises, because the
backend must not register an image whose document is wrong.
"""

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple, cast

import yaml
from jsonschema import Draft202012Validator

import hisim
from hisim import utils
from hisim.components.building.tabula_corrections import TabulaCorrections
from hisim.hisim_commit import HiSimCommit
from hisim.renovisor import TRANSLATOR_VERSION
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.interface import InterfaceFiles
from hisim.renovisor.report import MappingReport
from hisim.renovisor.request import CatalogueTable, InventorySchema, MaterialTable, ProblemCode, Request, SemanticChecks
from hisim.renovisor.tabula import AgeBand, ArchetypeEnvelope, BuildingCodeSelector, TabulaIndex
from hisim.renovisor.vocabulary import Country, RetrofitStatus, TabulaBuildingType, ThermalElement


class VariantsError(Exception):
    """The refurbishment-variants document cannot be built as its rules require.

    Raised for a mapping-file problem (an unmapped or unused code, a measure the catalogue lacks, a
    thickness rule the row contradicts), for an occurrence the contract's inventory schema refuses and
    for a TABULA cell that is not a number. Each message names the code; a message about a row's figures also
    names the row, the part or the column where it has them.
    """


class SubElement(str, Enum):
    """One of TABULA's ten envelope parts, as its columns spell it (``A_Calc_Wall_1``, ``Code_Measure_Wall_1``).

    TABULA breaks each element into up to three parts, each with its own area, U-value and, on a
    refurbished variant, its own measure. The ``Building`` averages the parts' U-values by area.
    """

    ROOF_1 = "Roof_1"
    ROOF_2 = "Roof_2"
    WALL_1 = "Wall_1"
    WALL_2 = "Wall_2"
    WALL_3 = "Wall_3"
    FLOOR_1 = "Floor_1"
    FLOOR_2 = "Floor_2"
    WINDOW_1 = "Window_1"
    WINDOW_2 = "Window_2"
    DOOR_1 = "Door_1"

    @property
    def element(self) -> ThermalElement:
        """Return the envelope element the part belongs to; a ``Wall`` part is the facade."""
        return {
            "Roof": ThermalElement.ROOF,
            "Wall": ThermalElement.FACADE,
            "Floor": ThermalElement.FLOOR,
            "Window": ThermalElement.WINDOW,
            "Door": ThermalElement.DOOR,
        }[self.value.split("_", 1)[0]]

    @property
    def is_opening(self) -> bool:
        """Return whether the part is a window or a door, which take a U-value rather than an insulation layer."""
        return self.element in (ThermalElement.WINDOW, ThermalElement.DOOR)


class MappingRule(str, Enum):
    """How an entry of ``tabula_measures.yaml`` resolved a code, as the document's ``tabula.mapping_rule`` says."""

    CODE = "code"
    ROOF_TYPE = "roof_type"
    CELLAR_CONDITION = "cellar_condition"


class ThicknessOrigin(str, Enum):
    """Where an insulation occurrence's ``thickness_in_mm`` comes from, as ``tabula.thickness_origin`` says.

    ``TABULA_ROW`` is the row's ``d_Insulation_Measure`` column, ``MAPPING_FILE`` the code's own figure
    that the two-decimal column rounds away, stated in ``tabula_measures.yaml``, and
    ``DERIVED_FROM_RESISTANCE`` HiSim's figure for a code whose row states a U-value and no thickness.
    """

    TABULA_ROW = "tabula_row"
    MAPPING_FILE = "mapping_file"
    DERIVED_FROM_RESISTANCE = "derived_from_resistance"


class ThermalBridgingOrigin(str, Enum):
    """Where a variant's thermal-bridging surcharge comes from, as ``thermal_bridging_surcharge_origin`` says.

    ``TABULA_ROW`` is the row's ``delta_U_ThermalBridging``; ``HISIM_DEFAULT_FOR_ZERO_ROW`` is the
    ``Building``'s constant for a row that says 0, which every Dutch row does. A 0 that HiSim's corrections file
    confirms, as in the Spanish houses from 2007 on, is the row's own value.
    """

    TABULA_ROW = "tabula_row"
    HISIM_DEFAULT_FOR_ZERO_ROW = "hisim_default_for_zero_row"


class TabulaCell:
    """Reads one cell of the processed TABULA table, which writes every number with a decimal comma."""

    @staticmethod
    def decimal(row: Mapping[str, str], column: str) -> Decimal:
        """Return one numeric cell as a ``Decimal``, so arithmetic on it rounds as the decimal figure does.

        Example: the cell ``"0,320"`` is ``Decimal("0.320")``.

        Raises:
            VariantsError: When the row lacks the column or the cell is not a number.
        """
        raw = row.get(column)
        if raw is None or raw.strip() == "":
            raise VariantsError(f"{row.get(TabulaIndex.CODE_COLUMN)}: the TABULA row has no value in {column}")
        try:
            return Decimal(raw.strip().replace(",", "."))
        except ArithmeticError as error:
            raise VariantsError(f"{row.get(TabulaIndex.CODE_COLUMN)}: {column} is {raw!r}, not a number") from error


@dataclass(frozen=True)
class SubElementFigures:
    """What one refurbished row says about one sub-element: its code and the numbers beside it.

    Args:
        sub_element: The part.
        measure_code: ``Code_Measure_<part>``, verbatim; ``"0"`` where the variant did nothing.
        measure_type: ``Code_MeasureType_<part>``: ``Add``, ``Replace`` or ``ReplaceInsulation``; ``"0"`` where
            the row names a measure and no type, as many Spanish rows do.
        area_in_m2: ``A_Calc_<part>``, the row's reference area.
        insulation_thickness_in_m: ``d_Insulation_Measure_<part>``; ``None`` for a window or a door,
            which have no such column.
        added_thermal_resistance_in_m2_k_per_w: ``R_Measure_<part>``, the resistance TABULA added; on the row of a
            code that states a U-value only, 1 / ``U_Actual`` of the whole renovated part.
        u_value_in_watt_per_m2_per_kelvin: ``U_Actual_<part>``, the refurbished U-value.
        g_value: ``g_gl_n_Measure_<part>`` for a window; ``None`` otherwise.
    """

    sub_element: SubElement
    measure_code: str
    measure_type: str
    area_in_m2: Decimal
    insulation_thickness_in_m: Optional[Decimal]
    added_thermal_resistance_in_m2_k_per_w: Decimal
    u_value_in_watt_per_m2_per_kelvin: Decimal
    g_value: Optional[Decimal]

    #: The code a part carries when the variant did nothing to it.
    NOTHING_DONE: ClassVar[str] = "0"

    @classmethod
    def code_of(cls, row: Mapping[str, str], sub_element: SubElement) -> str:
        """Return the part's measure code, verbatim, ``"0"`` where nothing was done."""
        return str(row.get(f"Code_Measure_{sub_element.value}", ""))

    @classmethod
    def counts(cls, row: Mapping[str, str], sub_element: SubElement) -> bool:
        """Return whether a part carries an entry: it has a code and an area (a zero-area part weighs nothing)."""
        return cls.code_of(row, sub_element) != cls.NOTHING_DONE and TabulaCell.decimal(row, f"A_Calc_{sub_element.value}") != 0

    @classmethod
    def of(cls, row: Mapping[str, str], sub_element: SubElement) -> "SubElementFigures":
        """Read one part of one refurbished row.

        Raises:
            VariantsError: When a column the part needs is empty or not a number.
        """
        part = sub_element.value
        return cls(
            sub_element=sub_element,
            measure_code=cls.code_of(row, sub_element),
            measure_type=str(row.get(f"Code_MeasureType_{part}", "")),
            area_in_m2=TabulaCell.decimal(row, f"A_Calc_{part}"),
            insulation_thickness_in_m=None if sub_element.is_opening else TabulaCell.decimal(row, f"d_Insulation_Measure_{part}"),
            added_thermal_resistance_in_m2_k_per_w=TabulaCell.decimal(row, f"R_Measure_{part}"),
            u_value_in_watt_per_m2_per_kelvin=TabulaCell.decimal(row, f"U_Actual_{part}"),
            g_value=TabulaCell.decimal(row, f"g_gl_n_Measure_{part}") if sub_element.element is ThermalElement.WINDOW else None,
        )


@dataclass(frozen=True)
class TabulaMeasureEntry:
    """One entry of ``tabula_measures.yaml``: what one TABULA measure code stands for.

    Args:
        code: The TABULA measure code, verbatim.
        measure: A measure id of the vendored ``measures.yaml``, or one of the rules
            :attr:`TabulaMeasures.BY_ROOF_TYPE` and :attr:`TabulaMeasures.BY_CELLAR_CONDITION`.
        material: The ``materials.yaml`` ``asp_id`` the code names, or ``None``.
        options: The option values the code's words fix, e.g. ``{"glazing_panes": 3}``.
        thickness_in_mm: The code's own thickness where the table's two-decimal column rounds it
            away, or ``None``.
        derive_thickness: Whether the code states a U-value only (its rows have ``d`` = 0), so the
            thickness is derived from the row's U-value and the unrenovated one
            (:meth:`Occurrences.derived_thickness_in_mm`).
    """

    code: str
    measure: str
    material: Optional[str] = None
    options: Mapping[str, Any] = field(default_factory=dict)
    thickness_in_mm: Optional[int] = None
    derive_thickness: bool = False


class TabulaMeasures:
    """The mapping file ``tabula_measures.yaml``: TABULA measure code -> contract measure.

    The roof and floor codes of the Netherlands and most Irish roof codes name no position, so their
    entries name a rule that the row decides: the roof by ``Code_RoofType``, the floor by
    ``Code_CellarCond``. :meth:`problems` holds the file to the table, the catalogue and
    ``materials.yaml`` in both directions, and the document's build fails on any problem.
    """

    #: The mapping file, beside this module.
    PATH: ClassVar[Path] = Path(__file__).resolve().parent / "tabula_measures.yaml"

    #: The keys an entry may carry; any other key is a typo the loader refuses.
    ENTRY_KEYS: ClassVar[Tuple[str, ...]] = ("measure", "material", "options", "thickness_in_mm", "derive_thickness")

    #: The rule that chooses a roof measure by the row's ``Code_RoofType``.
    BY_ROOF_TYPE: ClassVar[str] = "by_roof_type"

    #: The rule that chooses a floor measure by the row's ``Code_CellarCond``.
    BY_CELLAR_CONDITION: ClassVar[str] = "by_cellar_condition"

    #: ``Code_RoofType`` -> roof measure: an upper ceiling under an unheated attic, a flat roof, a tilted roof.
    ROOF_TYPE_MEASURES: ClassVar[Dict[str, str]] = {
        "UC": "rolled_out_attic_insulation",
        "FR": "warm_roof_insulation",
        "TR": "rafter_insulation",
    }

    #: ``Code_CellarCond`` -> floor measure: an unheated cellar or crawl space below, no cellar.
    CELLAR_CONDITION_MEASURES: ClassVar[Dict[str, str]] = {
        "N": "basement_ceiling_insulation",
        "-": "solid_ground_floor_insulation",
    }

    #: The row columns the two rules read.
    ROOF_TYPE_COLUMN: ClassVar[str] = "Code_RoofType"
    CELLAR_CONDITION_COLUMN: ClassVar[str] = "Code_CellarCond"

    @classmethod
    @lru_cache(maxsize=1)
    def entries(cls) -> Mapping[str, TabulaMeasureEntry]:
        """Return every entry of the mapping file by its code, read once per process.

        Raises:
            VariantsError: For an entry with a key outside :attr:`ENTRY_KEYS` or without ``measure``.
        """
        with cls.PATH.open(encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
        entries: Dict[str, TabulaMeasureEntry] = {}
        for code, body in raw["codes"].items():
            unknown = sorted(set(body) - set(cls.ENTRY_KEYS))
            if unknown or "measure" not in body:
                raise VariantsError(f"tabula_measures.yaml: the entry {code!r} has unknown keys {unknown} or no 'measure'")
            entries[str(code)] = TabulaMeasureEntry(
                code=str(code),
                measure=str(body["measure"]),
                material=body.get("material"),
                options=dict(body.get("options") or {}),
                thickness_in_mm=body.get("thickness_in_mm"),
                derive_thickness=bool(body.get("derive_thickness", False)),
            )
        return entries

    @classmethod
    def resolve(cls, entry: TabulaMeasureEntry, row: Mapping[str, str]) -> Tuple[str, MappingRule]:
        """Return the measure an entry stands for on one row, and how it was chosen.

        Example: ``NL.Floor.Ins.01`` on a row whose ``Code_CellarCond`` is ``N`` is
        ``("basement_ceiling_insulation", MappingRule.CELLAR_CONDITION)``.

        Raises:
            VariantsError: When a rule meets a roof type or cellar condition it has no measure for.
        """
        for rule, column, table in (
            (cls.BY_ROOF_TYPE, cls.ROOF_TYPE_COLUMN, cls.ROOF_TYPE_MEASURES),
            (cls.BY_CELLAR_CONDITION, cls.CELLAR_CONDITION_COLUMN, cls.CELLAR_CONDITION_MEASURES),
        ):
            if entry.measure != rule:
                continue
            value = str(row.get(column, ""))
            if value not in table:
                raise VariantsError(
                    f"{row.get(TabulaIndex.CODE_COLUMN)}: {column} is {value!r}, for which the rule {rule} of "
                    f"{entry.code!r} has no measure (it knows {sorted(table)})"
                )
            return table[value], MappingRule.ROOF_TYPE if rule == cls.BY_ROOF_TYPE else MappingRule.CELLAR_CONDITION
        return entry.measure, MappingRule.CODE

    @classmethod
    def selectable_refurbished_rows(cls) -> Tuple[Mapping[str, str], ...]:
        """Return every refurbished row (variant ``002`` or ``003``) of the countries the request schema knows, in code order.

        A country HiSim still refuses is included, so its codes are mapped and checked before it is accepted; the
        document itself lists the accepted countries only.
        """
        rows = TabulaIndex.rows_by_code()
        refurbished = (RetrofitStatus.USUAL_REFURB.variant, RetrofitStatus.ADVANCED_REFURB.variant)
        return tuple(
            rows[TabulaIndex.code(country, typology, band.band, variant)]
            for (country, typology), bands in sorted(TabulaIndex.bands().items())
            if country in {member.value for member in Country}
            for band in bands
            for variant in refurbished
            if variant in band.variants
        )

    @classmethod
    def problems(cls) -> Tuple[str, ...]:
        """Return every way the mapping file disagrees with the table, the catalogue or ``materials.yaml``.

        Checked: every code of a selectable refurbished row has an entry and every entry is used (two-way,
        zero-area parts included); every ``measure`` is a catalogue id (each one an inventory key since contract
        ``7df3b02``) or a rule; on
        each use, the measure resolves, belongs to the part's envelope element, takes every option the
        entry fixes with an admitted value, and lists the entry's ``material`` in its ``materials.yaml``
        row; ``derive_thickness`` is set exactly on the codes whose rows state ``d`` = 0 and names a target
        U-value in its words, and ``thickness_in_mm`` appears only where ``d`` > 0; an opening carries
        neither.

        Returns:
            One sentence per problem, sorted; empty when the file is right.
        """
        entries = cls.entries()
        catalogue = {str(measure["id"]): measure for measure in ContractFiles.measures()["measures"]}
        found: List[str] = []
        used: Dict[str, List[Tuple[Mapping[str, str], SubElement]]] = {}
        for row in cls.selectable_refurbished_rows():
            for sub_element in SubElement:
                code = SubElementFigures.code_of(row, sub_element)
                if code != SubElementFigures.NOTHING_DONE:
                    used.setdefault(code, []).append((row, sub_element))
        found.extend(f"{code!r}: used by a selectable refurbished row, and the mapping file has no entry" for code in set(used) - set(entries))
        found.extend(f"{code!r}: an entry no selectable refurbished row uses" for code in set(entries) - set(used))
        for code, uses in used.items():
            if code in entries:
                found.extend(cls._entry_problems(entries[code], uses, catalogue))
        return tuple(sorted(found))

    @classmethod
    def _entry_problems(
        cls,
        entry: TabulaMeasureEntry,
        uses: List[Tuple[Mapping[str, str], SubElement]],
        catalogue: Mapping[str, Mapping[str, Any]],
    ) -> List[str]:
        """Return the problems of one entry over every part that uses its code; see :meth:`problems`."""
        found: List[str] = []
        rules = (cls.BY_ROOF_TYPE, cls.BY_CELLAR_CONDITION)
        if entry.measure not in rules and entry.measure not in catalogue:
            return [f"{entry.code!r}: {entry.measure!r} is neither a catalogue measure nor one of the rules {list(rules)}"]
        zero_thickness = set()
        for row, sub_element in uses:
            where = f"{entry.code!r} on {row[TabulaIndex.CODE_COLUMN]} {sub_element.value}"
            try:
                measure_id, _ = cls.resolve(entry, row)
            except VariantsError as error:
                found.append(str(error))
                continue
            element = catalogue.get(measure_id, {}).get("envelope_element")
            if element != sub_element.element.value:
                found.append(f"{where}: {measure_id} insulates the {element}, not the {sub_element.element.value}")
            for name, value in entry.options.items():
                option = CatalogueTable.option(measure_id, name)
                if option is None:
                    found.append(f"{where}: {measure_id} takes no option {name!r}")
                elif option.values is not None and value not in option.values:
                    found.append(f"{where}: {value!r} is not a value of {measure_id}.{name} ({list(option.values)})")
            if entry.material is not None and entry.material not in MaterialTable.ids_for(measure_id):
                found.append(f"{where}: materials.yaml has no row {entry.material!r} that lists {measure_id}")
            if not sub_element.is_opening:
                zero_thickness.add(TabulaCell.decimal(row, f"d_Insulation_Measure_{sub_element.value}") == 0)
        openings = {sub_element.is_opening for _, sub_element in uses}
        if True in openings and (entry.derive_thickness or entry.thickness_in_mm is not None):
            found.append(f"{entry.code!r}: a window or door code carries derive_thickness or thickness_in_mm")
        if len(zero_thickness) > 1:
            found.append(f"{entry.code!r}: some rows state d = 0 and others d > 0")
        if entry.derive_thickness != (zero_thickness == {True}):
            found.append(f"{entry.code!r}: derive_thickness is {entry.derive_thickness}, but the rows state d {'= 0' if True in zero_thickness else '> 0'}")
        if entry.thickness_in_mm is not None and True in zero_thickness:
            found.append(f"{entry.code!r}: thickness_in_mm is stated, but the rows state d = 0")
        if entry.derive_thickness and Occurrences.target_u_value(entry.code) is None:
            found.append(f"{entry.code!r}: derive_thickness is set, but the code names no U-value")
        return found


class Occurrences:
    """Turns one part of a refurbished row into the document's measure entry: the occurrence and its provenance.

    An insulation part becomes a layer: ``thickness_in_mm`` and ``declared_thermal_conductivity_in_w_per_m_k``
    chosen so that the layer, added in series to the unrenovated construction, gives the row's refurbished
    U-value, which is what the contract's rule for an element's U-value needs. Where the row states a
    thickness, thickness over conductivity is the row's ``R_Measure``. A U-only code's row states none, and its
    ``R_Measure`` is the resistance of the whole renovated construction (1 / ``U_Actual``), not an added layer,
    so the layer is derived from the two U-values instead. A window or door becomes the opening in place, with
    the row's U-value.
    """

    #: The conductivity HiSim assumes to derive a thickness for a code that states a U-value only,
    #: typical of EPS and mineral wool (owner decision of 2026-12-05).
    ASSUMED_CONDUCTIVITY_IN_W_PER_M_K: ClassVar[Decimal] = Decimal("0.035")

    #: The places the conductivity is rounded to.
    CONDUCTIVITY_QUANTUM: ClassVar[Decimal] = Decimal("0.0001")

    #: Millimetres per metre.
    MILLIMETRES_PER_METRE: ClassVar[Decimal] = Decimal(1000)

    #: The pane rule for a window code that names none, by U-value: at most 1.0 triple, at most 3.0 double, else single.
    TRIPLE_GLAZING_MAXIMUM_U_VALUE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[Decimal] = Decimal("1.0")
    DOUBLE_GLAZING_MAXIMUM_U_VALUE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[Decimal] = Decimal("3.0")

    #: The coating rule for a window code that names none: low-E at most this U-value, which no
    #: uncoated double unit reaches; above it the coating is left unstated.
    LOW_EMISSIVITY_MAXIMUM_U_VALUE_IN_WATT_PER_M2_PER_KELVIN: ClassVar[Decimal] = Decimal("2.2")

    #: The U-value a code's words name, as in ``IE.Wall.Wall U = 0.14.01`` or ``IE.Window.Window U=0.7.01``.
    TARGET_U_VALUE_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"\bU\s*=\s*(?P<u_value>\d+\.\d+|\d+)")

    @classmethod
    def target_u_value(cls, code: str) -> Optional[float]:
        """Return the U-value a code names in its words, or ``None`` for a code that names none.

        Example: ``"IE.Roof.Roof U=0.10.00"`` gives ``0.1``; ``"IE.Roof.Insulation25cm.01"`` gives ``None``.
        """
        match = cls.TARGET_U_VALUE_PATTERN.search(code)
        return float(match.group("u_value")) if match is not None else None

    @classmethod
    def glazing_panes(cls, u_value_in_watt_per_m2_per_kelvin: Decimal) -> int:
        """Return the panes HiSim's rule gives a window whose code names none: 3 up to U 1.0, 2 up to 3.0, else 1."""
        if u_value_in_watt_per_m2_per_kelvin <= cls.TRIPLE_GLAZING_MAXIMUM_U_VALUE_IN_WATT_PER_M2_PER_KELVIN:
            return 3
        if u_value_in_watt_per_m2_per_kelvin <= cls.DOUBLE_GLAZING_MAXIMUM_U_VALUE_IN_WATT_PER_M2_PER_KELVIN:
            return 2
        return 1

    @staticmethod
    def rounded_half_up(value: Decimal, quantum: Decimal) -> Decimal:
        """Return *value* rounded to the places of *quantum*, halves away from zero as a person rounds.

        Example: ``rounded_half_up(Decimal("0.125"), Decimal("0.01"))`` is ``Decimal("0.13")``, where Python's
        ``round(0.125, 2)`` gives 0.12 by rounding half to even.
        """
        return value.quantize(quantum, rounding=ROUND_HALF_UP)

    @classmethod
    def derived_thickness_in_mm(
        cls, u_value_in_watt_per_m2_per_kelvin: Decimal, u_value_unrenovated_in_watt_per_m2_per_kelvin: Decimal
    ) -> int:
        """Return the thickness of a U-only code's layer: the one that, added to the unrenovated part, gives the row's U-value.

        The layer must add the resistance 1/U_row - 1/U_unrenovated. At :attr:`ASSUMED_CONDUCTIVITY_IN_W_PER_M_K`
        that is (1/U_row - 1/U_unrenovated) x 0.035 x 1000 mm, rounded half up to whole millimetres. The row's
        ``R_Measure`` cannot serve: on these rows it is 1/U_row, the resistance of the whole renovated part.

        Example: ``IE.N.SFH.10``'s ``003`` roof goes from U 0.16 to 0.13, so the layer adds 1.44 m2K/W, which
        is 50 mm at 0.035 W/(m K).

        Raises:
            VariantsError: When the row's U-value is not below the unrenovated one, so no layer reaches it.
        """
        added_resistance_in_m2_k_per_w = 1 / u_value_in_watt_per_m2_per_kelvin - 1 / u_value_unrenovated_in_watt_per_m2_per_kelvin
        if added_resistance_in_m2_k_per_w <= 0:
            raise VariantsError(
                f"the refurbished U-value {u_value_in_watt_per_m2_per_kelvin} is not below the unrenovated "
                f"{u_value_unrenovated_in_watt_per_m2_per_kelvin}, so no added layer reaches it"
            )
        return int(cls.rounded_half_up(added_resistance_in_m2_k_per_w * cls.ASSUMED_CONDUCTIVITY_IN_W_PER_M_K * cls.MILLIMETRES_PER_METRE, Decimal(1)))

    @staticmethod
    def leaves_part_unchanged(
        mapping: TabulaMeasureEntry, figures: SubElementFigures, u_value_unrenovated_in_watt_per_m2_per_kelvin: Decimal
    ) -> bool:
        """Return whether a U-only code's row keeps the part's unrenovated U-value, so the variant did nothing to it.

        Such a part gets no occurrence, because a layer that changes nothing has no thickness. It happens on one row:
        ``IE.N.SFH.10``'s ``003`` floor, whose code says ``Floor U=0.15`` while the row's ``U_Actual_Floor_1``
        keeps the existing 0.30.
        """
        return mapping.derive_thickness and figures.u_value_in_watt_per_m2_per_kelvin == u_value_unrenovated_in_watt_per_m2_per_kelvin

    @classmethod
    def entry(
        cls,
        mapping: TabulaMeasureEntry,
        figures: SubElementFigures,
        row: Mapping[str, str],
        u_value_unrenovated_in_watt_per_m2_per_kelvin: Decimal,
    ) -> Dict[str, Any]:
        """Return the document's measure entry for one part: ``id``, ``options`` and the ``tabula`` provenance.

        Args:
            mapping: The part's entry of the mapping file.
            figures: The part's figures on the refurbished row.
            row: The refurbished row, which the rules read.
            u_value_unrenovated_in_watt_per_m2_per_kelvin: The ``001`` row's ``U_Actual`` of the same part.

        Returns:
            The entry, ready for the document.

        Raises:
            VariantsError: When the mapping file's thickness rule and the row disagree.
        """
        measure_id, rule = TabulaMeasures.resolve(mapping, row)
        thickness_origin: Optional[ThicknessOrigin] = None
        if figures.sub_element.is_opening:
            options = cls._opening_options(mapping, figures)
        else:
            options, thickness_origin = cls._insulation_options(mapping, figures, measure_id, u_value_unrenovated_in_watt_per_m2_per_kelvin)
        thickness = figures.insulation_thickness_in_m
        return {
            "id": measure_id,
            "options": options,
            "tabula": {
                "sub_element": figures.sub_element.value,
                "measure_code": figures.measure_code,
                "measure_type": None if figures.measure_type == SubElementFigures.NOTHING_DONE else figures.measure_type,
                "mapping_rule": rule.value,
                "area_in_m2": float(figures.area_in_m2),
                "insulation_thickness_in_mm": None if thickness is None else int(thickness * cls.MILLIMETRES_PER_METRE),
                "thickness_origin": None if thickness_origin is None else thickness_origin.value,
                "added_thermal_resistance_in_m2_k_per_w": float(figures.added_thermal_resistance_in_m2_k_per_w),
                "u_value_unrenovated_in_watt_per_m2_per_kelvin": float(u_value_unrenovated_in_watt_per_m2_per_kelvin),
                "u_value_in_watt_per_m2_per_kelvin": float(figures.u_value_in_watt_per_m2_per_kelvin),
                "target_u_value_in_watt_per_m2_per_kelvin": cls.target_u_value(figures.measure_code),
                "g_value": None if figures.g_value is None else float(figures.g_value),
            },
        }

    @classmethod
    def _insulation_options(
        cls,
        mapping: TabulaMeasureEntry,
        figures: SubElementFigures,
        measure_id: str,
        u_value_unrenovated_in_watt_per_m2_per_kelvin: Decimal,
    ) -> Tuple[Dict[str, Any], ThicknessOrigin]:
        """Return an insulation layer's options and where its thickness comes from.

        The thickness is the code's own figure from the mapping file, else for a U-only code the one
        :meth:`derived_thickness_in_mm` gives at :attr:`ASSUMED_CONDUCTIVITY_IN_W_PER_M_K`, else ``d`` x 1000;
        the conductivity is that thickness over ``R``, rounded half up to four places (the assumed one for a
        derived thickness).
        A measure without ``thickness_in_mm`` -- the cavity fill, whose thickness the contract derives
        from the cavity's width and ``fill_extent_in_percent`` -- states the conductivity only.
        """
        resistance_in_m2_k_per_w = figures.added_thermal_resistance_in_m2_k_per_w
        row_thickness_in_m = cast(Decimal, figures.insulation_thickness_in_m)
        if mapping.derive_thickness:
            if row_thickness_in_m != 0:
                raise VariantsError(f"{mapping.code!r}: derive_thickness is set, but the row states d = {row_thickness_in_m}")
            try:
                thickness_in_mm = cls.derived_thickness_in_mm(figures.u_value_in_watt_per_m2_per_kelvin, u_value_unrenovated_in_watt_per_m2_per_kelvin)
            except VariantsError as error:
                raise VariantsError(f"{mapping.code!r} on {figures.sub_element.value}: {error}") from error
            origin = ThicknessOrigin.DERIVED_FROM_RESISTANCE
            conductivity_in_w_per_m_k = cls.ASSUMED_CONDUCTIVITY_IN_W_PER_M_K
        else:
            if row_thickness_in_m == 0:
                raise VariantsError(f"{mapping.code!r}: the row states d = 0, and the mapping file sets no derive_thickness")
            if mapping.thickness_in_mm is not None:
                thickness_in_mm, origin = int(mapping.thickness_in_mm), ThicknessOrigin.MAPPING_FILE
            else:
                thickness_in_mm, origin = int(row_thickness_in_m * cls.MILLIMETRES_PER_METRE), ThicknessOrigin.TABULA_ROW
            conductivity_in_w_per_m_k = cls.rounded_half_up(Decimal(thickness_in_mm) / cls.MILLIMETRES_PER_METRE / resistance_in_m2_k_per_w, cls.CONDUCTIVITY_QUANTUM)
        options: Dict[str, Any] = {}
        if mapping.material is not None:
            options["material"] = mapping.material
        if CatalogueTable.option(measure_id, "thickness_in_mm") is not None:
            options["thickness_in_mm"] = thickness_in_mm
        options.update(mapping.options)
        options["declared_thermal_conductivity_in_w_per_m_k"] = float(conductivity_in_w_per_m_k)
        return options, origin

    @classmethod
    def _opening_options(cls, mapping: TabulaMeasureEntry, figures: SubElementFigures) -> Dict[str, Any]:
        """Return a window's or door's options: what the code fixes, the U-value of the row and, for a window, the rules.

        A window code that names no panes gets them from :meth:`glazing_panes`, and one that names no coating
        is low-E up to :attr:`LOW_EMISSIVITY_MAXIMUM_U_VALUE_IN_WATT_PER_M2_PER_KELVIN`, unstated above it.
        """
        u_value = figures.u_value_in_watt_per_m2_per_kelvin
        options: Dict[str, Any] = dict(mapping.options)
        if figures.sub_element.element is ThermalElement.WINDOW:
            options.setdefault("glazing_panes", cls.glazing_panes(u_value))
            if "low_emissivity_coating" not in options and u_value <= cls.LOW_EMISSIVITY_MAXIMUM_U_VALUE_IN_WATT_PER_M2_PER_KELVIN:
                options["low_emissivity_coating"] = True
        options["u_value_in_watt_per_m2_per_kelvin"] = float(u_value)
        return options


@dataclass(frozen=True)
class RefurbishmentVariants:
    """The document ``GET /api/v1/hisim/{version}/refurbishment-variants`` serves for one engine version.

    Args:
        body: The document itself, ready to be written.
    """

    body: Dict[str, Any]

    #: The document's own schema version.
    SCHEMA_VERSION: ClassVar[int] = 1

    #: The engine name every document carries, as the capability document spells it.
    ENGINE: ClassVar[str] = "hisim"

    #: The conditioned floor area the envelope is read at. No element U-value depends on it -- each is
    #: averaged over the row's own reference areas -- and the document states none that does.
    FLOOR_AREA_IN_M2: ClassVar[float] = 100.0

    #: The year TABULA writes for the open end of the newest band, which the document writes as null.
    OPEN_END_YEAR: ClassVar[int] = 9999

    #: The sentence appended to an element's origin where the row states an area and a U-value of 0, which
    #: the ``Building`` takes as it is. No element of the document carries it today: the NL ``002`` doors it
    #: once described take the row's own ``U_Door_1`` since bead hisim-component-physics-4g9.133, and the
    #: roof, wall and window sub-elements of that kind (bead hisim-component-physics-4g9.134) are on no IE
    #: or NL row. It stays so that such an element is reported as the simulation uses it.
    ZERO_U_VALUE_NOTE: ClassVar[str] = (
        "; the row states an area for this element but a U-value of 0, which the Building takes as it is, so "
        "the element carries no heat loss in the simulation"
    )

    @classmethod
    def build(cls) -> "RefurbishmentVariants":
        """Check the mapping file, build the document and validate it.

        Returns:
            The document, validated against the schema of the interface bundle.

        Raises:
            VariantsError: When the mapping file has a problem (:meth:`TabulaMeasures.problems`) or a variant's
                occurrences fail the contract's inventory schema.
            jsonschema.ValidationError: When the document is not what its schema says.
        """
        problems = TabulaMeasures.problems()
        if problems:
            raise VariantsError("tabula_measures.yaml does not match the TABULA table:\n" + "\n".join(problems))
        accepted = SemanticChecks.accepted_countries()
        body = {
            "schema_version": cls.SCHEMA_VERSION,
            "engine": cls.ENGINE,
            # `or_unknown`: the schema types both commit fields as strings.
            "engine_version": f"{cls.ENGINE}-{HiSimCommit.or_unknown()}",
            "translator": cls.translator(),
            "countries": [cls.country(country) for country in accepted],
            "unsupported_countries": [
                {
                    "country_code": member.value,
                    "problem_code": ProblemCode.LOCATION_COUNTRY_UNSUPPORTED.value,
                    "note": SemanticChecks.unsupported_country_message(member.value),
                }
                for member in sorted(Country, key=lambda member: member.value)
                if member.value not in accepted
            ],
        }
        document = cls(body=body)
        document.validate()
        return document

    @classmethod
    def translator(cls) -> Dict[str, Any]:
        """Return the translator block: the mapping report's header, with the TABULA table's file and hash."""
        housing = Path(utils.HISIMPATH["housing"]).resolve()
        return {
            "version": TRANSLATOR_VERSION,
            "commit": HiSimCommit.or_unknown(),
            "hisim_commit": HiSimCommit.or_unknown(),
            "request_schema_version": Request.SCHEMA_VERSION,
            "contract": MappingReport.contract_block(),
            "tabula_dataset": {
                "file": housing.relative_to(Path(hisim.__file__).resolve().parent.parent).as_posix(),
                "sha256": f"{ContractFiles.VERSION_PREFIX}{hashlib.sha256(housing.read_bytes()).hexdigest()}",
            },
        }

    @classmethod
    def country(cls, country: str) -> Dict[str, Any]:
        """Return one country's entry: every typology it carries, in the inventory's order, each with its bands."""
        typologies = TabulaIndex.typologies(country)
        return {
            "country_code": country,
            **({"note": TabulaIndex.REGION_NOTES[country]} if country in TabulaIndex.REGION_NOTES else {}),
            "typologies": [
                {
                    "tabula_building_type": typology.value,
                    "bands": [cls.band(country, typology.value, band) for band in TabulaIndex.bands()[(country, typology.value)]],
                }
                for typology in TabulaBuildingType
                if typology.value in typologies
            ],
        }

    @classmethod
    def band(cls, country: str, typology: str, band: AgeBand) -> Dict[str, Any]:
        """Return one band's entry: its years, its code stem and the three variants keyed by retrofit status."""
        return {
            "band": band.band,
            "construction_year_from": band.year_start,
            "construction_year_to": None if band.year_end == cls.OPEN_END_YEAR else band.year_end,
            "tabula_code_stem": f"{TabulaIndex.stem(country, typology, band.band)}.Gen.ReEx.001",
            "variants": {status.value: cls.variant(country, typology, band, status) for status in RetrofitStatus},
        }

    @classmethod
    def variant(cls, country: str, typology: str, band: AgeBand, status: RetrofitStatus) -> Dict[str, Any]:
        """Return one variant: the row simulated, the fallback, the infiltration and surcharge, the elements and the flat object.

        The row is the one :meth:`BuildingCodeSelector.in_band` selects, so a band without the wanted variant
        carries its ``001`` row with the selector's note as ``fallback``, and no measures.

        Raises:
            VariantsError: When the variant's occurrences fail the contract's inventory schema.
        """
        selected = BuildingCodeSelector.in_band(country, typology, band, status)
        envelope = ArchetypeEnvelope.of(selected.code, cls.FLOOR_AREA_IN_M2)
        row = TabulaIndex.rows_by_code()[selected.code]
        unrenovated = TabulaIndex.rows_by_code()[TabulaIndex.code(country, typology, band.band, TabulaIndex.EXISTING_STATE)]
        measures: Dict[ThermalElement, List[Dict[str, Any]]] = {element: [] for element in ThermalElement}
        if selected.variant != TabulaIndex.EXISTING_STATE:
            entries = TabulaMeasures.entries()
            for sub_element in SubElement:
                if SubElementFigures.counts(row, sub_element):
                    figures = SubElementFigures.of(row, sub_element)
                    mapping = entries[figures.measure_code]
                    u_value_unrenovated = TabulaCell.decimal(unrenovated, f"U_Actual_{sub_element.value}")
                    if not Occurrences.leaves_part_unchanged(mapping, figures, u_value_unrenovated):
                        measures[sub_element.element].append(Occurrences.entry(mapping, figures, row, u_value_unrenovated))
        surcharge_column = "delta_U_ThermalBridging"
        surcharge_is_missing = TabulaCell.decimal(row, surcharge_column) == 0 and not TabulaCorrections.shipped().states(selected.code, surcharge_column)
        flat = cls.flat_measures(measures)
        cls.validate_occurrences(selected.code, flat)
        return {
            **({"tabula_row_notes": list(selected.row_notes)} if selected.row_notes else {}),
            "retrofit_status": status.value,
            "tabula_variant": selected.variant,
            "tabula_code": selected.code,
            "fallback": None if selected.variant_note is None else {"retrofit_status": RetrofitStatus.UNRENOVATED.value, "note": selected.variant_note},
            "air_infiltration_rate_per_hour": envelope.air_infiltration_rate_per_hour,
            "thermal_bridging_surcharge_in_watt_per_m2_per_kelvin": envelope.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin,
            "thermal_bridging_surcharge_origin": (
                ThermalBridgingOrigin.HISIM_DEFAULT_FOR_ZERO_ROW if surcharge_is_missing else ThermalBridgingOrigin.TABULA_ROW
            ).value,
            "elements": {element.value: cls.element(envelope, row, element, measures[element]) for element in ThermalElement},
            "already_performed_measures": flat,
        }

    @classmethod
    def element(
        cls, envelope: ArchetypeEnvelope, row: Mapping[str, str], element: ThermalElement, measures: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Return one element: the U-value the ``Building`` uses for it, the ``Building``'s origin sentence, and its measures.

        Where the row states an area for the element and the ``Building`` uses a U-value of 0, the origin says
        so (:attr:`ZERO_U_VALUE_NOTE`): the document reports what the simulation does, not a corrected value.
        """
        default = envelope.elements[element]
        origin = default.origin
        area_in_m2 = sum(
            (TabulaCell.decimal(row, f"A_Calc_{sub_element.value}") for sub_element in SubElement if sub_element.element is element),
            Decimal(0),
        )
        if default.u_value_in_watt_per_m2_per_kelvin == 0 and area_in_m2 > 0:
            origin += cls.ZERO_U_VALUE_NOTE
        return {
            "u_value_in_watt_per_m2_per_kelvin": default.u_value_in_watt_per_m2_per_kelvin,
            "u_value_origin": origin,
            "measures": measures,
        }

    @staticmethod
    def flat_measures(measures: Mapping[ThermalElement, List[Dict[str, Any]]]) -> Dict[str, Any]:
        """Return the inventory-shaped object: one key per measure id, the occurrence of its largest part.

        Example: ``IE.N.SFH.04``'s usual refurbishment puts ``external_insulation`` on ``Wall_1`` (100 mm EPS,
        the larger area) and ``Wall_2`` (70 mm cladding); the key takes ``Wall_1``'s occurrence. Two
        different ids on one element are two keys. On equal areas the earlier part wins.

        Args:
            measures: Each element's measure entries, in part order.

        Returns:
            Measure id -> occurrence, in element order and then in the order each id first appears.
        """
        flat: Dict[str, Any] = {}
        areas: Dict[str, float] = {}
        for entries in measures.values():
            for entry in entries:
                area = entry["tabula"]["area_in_m2"]
                if entry["id"] not in flat or area > areas[entry["id"]]:
                    flat[entry["id"]] = entry["options"]
                    areas[entry["id"]] = area
        return flat

    @classmethod
    def validate_occurrences(cls, code: str, flat: Mapping[str, Any]) -> None:
        """Validate a variant's occurrences against the contract's expanded inventory schema.

        The occurrences go into a copy of the vendored mockup's home inventory, over its own
        ``already_performed_measures``, so the inventory is complete and only the occurrences can fail.

        Raises:
            VariantsError: Naming each problem, when the schema refuses an occurrence.
        """
        inventory = copy.deepcopy(ContractFiles.request_mockup()["home_inventory"])
        inventory["already_performed_measures"] = {**inventory["already_performed_measures"], **copy.deepcopy(dict(flat))}
        problems = InventorySchema.problems(inventory)
        if problems:
            raise VariantsError(f"{code}: the contract's inventory schema refuses the variant's occurrences: {[problem.message for problem in problems]}")

    def validate(self) -> None:
        """Check the document against ``refurbishment-variants.schema.json`` of the interface bundle.

        Raises:
            jsonschema.ValidationError: On the first way the document is not what its schema says.
        """
        Draft202012Validator(InterfaceFiles.variants_schema()).validate(self.body)

    def to_json(self) -> str:
        """Return the document as the file holds it: indented JSON, UTF-8 characters kept, a final newline."""
        return json.dumps(self.body, indent=2, ensure_ascii=False) + "\n"

    def write(self, path: Path) -> int:
        """Validate the document and write it as JSON.

        Args:
            path: Where to write it.

        Returns:
            ``0``; the command line returns it as the exit code. Every way of failing is an exception,
            because a wrong document must not be published quietly.
        """
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")
        return 0

"""The corrections HiSim applies to the published TABULA table, read from ``inputs/housing/tabula_corrections.yaml``.

A few rows of the table contradict themselves: a roof whose named insulation covers 0 % of it, windows that are
stated by direction but not in total. The table itself stays as published. The corrections file names each wrong
cell with the table's value, the corrected one, a reason and a source, and :class:`TabulaCorrections` puts the
corrected values into the table as it is read. No code knows a single row.
"""

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Mapping, Tuple

import pandas as pd
import yaml

from hisim import utils


class TabulaCorrectionError(ValueError):
    """The corrections file does not fit the TABULA table, or two of its corrections name the same cell."""


@dataclass(frozen=True)
class CorrectedCell:
    """One cell of the TABULA table and what HiSim reads instead.

    Args:
        building_code: The row, e.g. ``"ES.ME.SFH.04.Gen.ReEx.001.003"``.
        column: The column, e.g. ``"U_Actual_Roof_1"``.
        table_value: The value the published table has, in the column's own unit.
        corrected_value: The value HiSim reads. Equal to ``table_value``, it confirms the table's value where HiSim
            would otherwise take it as missing.
    """

    building_code: str
    column: str
    table_value: float
    corrected_value: float


@dataclass(frozen=True)
class RowNote:
    """One sentence about some rows of the table: a correction of their cells, or a remark on values that are kept.

    Args:
        identifier: The entry's ``id`` in the file.
        note: The sentence a report shows.
        building_codes: The rows it is about.
    """

    identifier: str
    note: str
    building_codes: Tuple[str, ...]


@dataclass(frozen=True)
class TabulaCorrections:
    """The corrected cells of the TABULA table and the notes that explain them.

    Example: the roof of ``ES.ME.SFH.04.Gen.ReEx.001.003`` has 4.17 W/(m2 K) in the table and 0.46 W/(m2 K) in
    HiSim, and :meth:`notes_of` that row says that its insulation is applied to the whole roof.

    Args:
        cells: Every corrected cell, in the file's order.
        notes: The corrections' notes, then the remarks', in the file's order.
    """

    cells: Tuple[CorrectedCell, ...]
    notes: Tuple[RowNote, ...]

    @classmethod
    @lru_cache(maxsize=1)
    def shipped(cls) -> "TabulaCorrections":
        """Return the corrections of the file HiSim ships, read once per process."""
        with open(os.path.join(utils.hisim_inputs, "housing", "tabula_corrections.yaml"), encoding="utf-8") as handle:
            return cls.from_document(yaml.safe_load(handle))

    @staticmethod
    def from_document(document: Mapping[str, Any]) -> "TabulaCorrections":
        """Return the corrections a parsed corrections file states.

        Args:
            document: The file's content: a list ``corrections`` and a list ``remarks``.

        Returns:
            The corrected cells and the notes.

        Raises:
            TabulaCorrectionError: If a correction or remark lacks its note, reason, source or rows, or two
                corrections name the same cell.
        """
        cells = []
        notes = []
        seen = set()
        for kind, required in (("corrections", ("note", "reason", "source", "columns")), ("remarks", ("note", "source", "rows"))):
            for entry in document[kind]:
                missing = [key for key in required if not entry.get(key)]
                if missing:
                    raise TabulaCorrectionError(f"the entry {entry.get('id')!r} of {kind} states no {', '.join(missing)}")
                codes = dict.fromkeys(entry.get("rows", ()))
                for column, rows in entry.get("columns", {}).items():
                    for code, values in rows.items():
                        if (code, column) in seen:
                            raise TabulaCorrectionError(f"two corrections name {column} of {code}")
                        seen.add((code, column))
                        codes[code] = None
                        cells.append(CorrectedCell(code, column, float(values["table"]), float(values["corrected"])))
                notes.append(RowNote(entry["id"], " ".join(entry["note"].split()), tuple(codes)))
        return TabulaCorrections(tuple(cells), tuple(notes))

    def applied_to(self, table: pd.DataFrame) -> pd.DataFrame:
        """Return a copy of the TABULA table with every corrected value in place.

        Args:
            table: The table as published, one row per ``Code_BuildingVariant``.

        Returns:
            The corrected copy; the argument is not changed.

        Raises:
            TabulaCorrectionError: If a corrected row is not in the table exactly once, a corrected column is not in it,
                or the table has another value there than the corrections file states. A new export of the table is then to be compared
                with the file before it is used.
        """
        corrected = table.copy()
        index_of_code = {code: index for index, code in table["Code_BuildingVariant"].items()}
        repeated_codes = set(table.loc[table["Code_BuildingVariant"].duplicated(), "Code_BuildingVariant"])
        for cell in self.cells:
            where = f"{cell.column} of {cell.building_code}"
            if cell.building_code not in index_of_code or cell.column not in table.columns:
                raise TabulaCorrectionError(f"the TABULA table has no {where}, which the corrections file corrects")
            if cell.building_code in repeated_codes:
                raise TabulaCorrectionError(f"the TABULA table has several rows {cell.building_code}, so {where} is ambiguous")
            found = float(table.at[index_of_code[cell.building_code], cell.column])
            if found != cell.table_value:
                raise TabulaCorrectionError(
                    f"the TABULA table states {found} in {where}, the corrections file expects {cell.table_value}; "
                    "compare the new table with the file before using it"
                )
            corrected.at[index_of_code[cell.building_code], cell.column] = cell.corrected_value
        return corrected

    def states(self, building_code: str, column: str) -> bool:
        """Return whether the file states the value of one cell, so that a 0 in it is a value and not a gap.

        Example: the thermal-bridge surcharge of ``ES.ME.SFH.06.Gen.ReEx.001.003`` is 0 in the table, and the file
        confirms the 0; for every other row a 0 there means that the table states none.
        """
        return any(cell.building_code == building_code and cell.column == column for cell in self.cells)

    def notes_of(self, building_code: str) -> Tuple[str, ...]:
        """Return the sentences about one row of the table, in the file's order; empty for a row without any."""
        return tuple(entry.note for entry in self.notes if building_code in entry.building_codes)

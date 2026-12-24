"""How the installed price of an insulation layer grows with its thickness.

A price per square metre holds for one thickness. Used for every thickness it makes a thicker layer free, so the
thickest one always looks best. This module turns a price at its reference thickness into the price at the installed
thickness: a fixed part (scaffolding, fixing, finish), which stays, plus an amount per centimetre, which grows.

The best estimate grows by the amount in euro; the lower and the upper end are multiplied by their own ratio, which keeps
the lower end of a thin layer above zero.

The amounts stand in `insulation_price_growth.yaml` beside this module, one row per measure and group of materials,
in euro per square metre without VAT::

    vat_rate_by_country: {IE: 0.135, NL: 0.21}
    rows:
    - measure: rafter_insulation
      materials: [stone_wool, glass_wool]
      fixed_in_euro_per_m2: 83.6
      amount_per_cm_in_euro_per_m2: {min: 1.2, best_estimate: 1.43, max: 1.8}
      from_a_price_series: true
      basis: "RVO WB230 105.56 at 14 cm, WB264 109.86 at 17 cm."
      provenance: {evidence_class: derived, author: ai, band_basis: judgement, source_ids: [src_...]}

`from_a_price_series` is false for an amount one AI agent estimated because no source prices the job at two
thicknesses, or its two prices contradict each other; those amounts still need a second, blind estimate.
"""

from __future__ import annotations

import functools
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Sequence, Tuple

import yaml

from hisim.economics.catalog_entries import CostDataError
from hisim.economics.database import CostDatabase
from hisim.economics.sources import EvidenceStatement, FieldEvidence, SourceRegistry
from hisim.economics.uncertainty import UncertainValue
from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.request import MaterialTable
from hisim.renovisor.vocabulary import Country


@dataclass(frozen=True)
class PriceGrowth:
    """The price of one layer at its reference thickness, split into what stays and what grows with the thickness.

    Example: 262 EUR/m2 at 120 mm with 3.1 EUR/m2 per cm costs 262 + 12 x 3.1 = 299 EUR/m2 at 240 mm, a factor of 1.14.

    Attributes:
        reference_thickness_in_mm: The thickness the price holds for.
        price_at_reference_in_euro_per_m2: The whole price there.
        amount_per_cm_in_euro_per_m2: What each further centimetre adds.
        from_a_price_series: Whether that amount comes from prices at several thicknesses; else one AI agent estimated it.
    """

    reference_thickness_in_mm: float
    price_at_reference_in_euro_per_m2: float
    amount_per_cm_in_euro_per_m2: UncertainValue
    from_a_price_series: bool

    #: Millimetres in one centimetre.
    MM_PER_CM: ClassVar[float] = 10.0

    def __post_init__(self) -> None:
        """Refuse a price whose growing part alone, at the upper amount per centimetre, is at least the whole price.

        Raises:
            CostDataError: If nothing would be left for the fixed part, so that a thin layer would cost less than nothing.
        """
        growing = self.amount_per_cm_in_euro_per_m2.maximum * self.reference_thickness_in_mm / self.MM_PER_CM
        if growing >= self.price_at_reference_in_euro_per_m2:
            raise CostDataError(
                f"{self.amount_per_cm_in_euro_per_m2.maximum:g} EUR/m2 per cm over {self.reference_thickness_in_mm:g} mm is {growing:g} EUR/m2, "
                f"which leaves no fixed part of the {self.price_at_reference_in_euro_per_m2:g} EUR/m2 the layer costs."
            )

    def factor(self, thickness_in_mm: float) -> UncertainValue:
        """Return the price at a thickness over the price at the reference thickness, 1 at the reference itself.

        The best estimate uses the best amount per centimetre; the band spans the lower and the upper amount.
        """
        extra_in_cm = (thickness_in_mm - self.reference_thickness_in_mm) / self.MM_PER_CM
        amount = self.amount_per_cm_in_euro_per_m2
        ends = [1.0 + extra_in_cm * end / self.price_at_reference_in_euro_per_m2 for end in (amount.minimum, amount.maximum)]
        best = 1.0 + extra_in_cm * amount.best_estimate / self.price_at_reference_in_euro_per_m2
        return UncertainValue(best_estimate=best, minimum=min(ends), maximum=max(ends))

    def price_at(self, band_in_euro_per_m2: UncertainValue, thickness_in_mm: float) -> UncertainValue:
        """Return a price band that holds for the reference thickness, at another one: each end times its end of :meth:`factor`.

        Example: 25 / 43 / 66 EUR/m2 for mineral wool below a Dutch basement ceiling hold for 115 mm. At 230 mm the best
        estimate is 21 EUR higher, 64; the lower end is 25 x 1.39 = 35 and the upper end 66 x 1.61 = 107.
        """
        return band_in_euro_per_m2.multiply_band(self.factor(thickness_in_mm))


@dataclass(frozen=True)
class PriceGrowthRow:
    """One row of the file: the fixed part and the amount per centimetre of one measure for a group of materials.

    Attributes:
        measure_id: The insulation measure.
        material_ids: The materials of `materials.yaml` the row holds for.
        fixed_in_euro_per_m2: The fixed part of the whole job, without VAT; only its ratio to the amount is used, for
            a price whose own fixed part is not known (:meth:`InsulationPriceGrowth.of_stated_price`).
        amount_per_cm_in_euro_per_m2: What each centimetre adds, without VAT.
        from_a_price_series: Whether a source prices the job at two or more thicknesses; else one agent estimated it.
        basis: The figures the amount comes from.
        statement: The row's provenance block.
    """

    measure_id: str
    material_ids: Tuple[str, ...]
    fixed_in_euro_per_m2: float
    amount_per_cm_in_euro_per_m2: UncertainValue
    from_a_price_series: bool
    basis: str
    statement: EvidenceStatement


class InsulationPriceGrowth:
    """The rows of `insulation_price_growth.yaml`, and the growth of a price they give.

    Example: ``InsulationPriceGrowth.shipped().of_row_price(Country.NL, "rafter_insulation", "glass_wool", 128.0, 155)`` is
    the growth of a Dutch price of 128 EUR/m2 that holds for 155 mm: 1.43 x 1.21 = 1.73 EUR/m2 per centimetre.
    """

    #: The shipped file's name, beside this module.
    FILENAME: ClassVar[str] = "insulation_price_growth.yaml"
    #: The keys of the file.
    KEYS: ClassVar[FrozenSet[str]] = frozenset({"vat_rate_by_country", "rows"})
    #: The keys of a row, every one required.
    ROW_KEYS: ClassVar[FrozenSet[str]] = frozenset(
        {"measure", "materials", "fixed_in_euro_per_m2", "amount_per_cm_in_euro_per_m2", "from_a_price_series", "basis", "provenance"}
    )

    def __init__(self, vat_rate_by_country: Mapping[Country, float], rows: Sequence[PriceGrowthRow]) -> None:
        """Hold checked rows; :meth:`load` builds them from a file.

        Raises:
            CostDataError: Unless the rows name every material of every insulation measure exactly once, and nothing else.
        """
        self.vat_rate_by_country: Dict[Country, float] = dict(vat_rate_by_country)
        self.rows: Tuple[PriceGrowthRow, ...] = tuple(rows)
        named = [(row.measure_id, material_id) for row in rows for material_id in row.material_ids]
        needed = [(measure_id, material_id) for measure_id in MeasureRegistry.INSULATION for material_id in MaterialTable.ids_for(measure_id)]
        if sorted(named) != sorted(needed):
            wrong = sorted(pair for pair in set(named) | set(needed) if named.count(pair) != needed.count(pair))
            raise CostDataError(f"{self.FILENAME} must name every material of every insulation measure exactly once; wrong: {wrong}.")

    @classmethod
    @functools.lru_cache(maxsize=1)
    def shipped(cls) -> "InsulationPriceGrowth":
        """Return the table shipped beside this module, loaded once per process."""
        return cls.load(Path(__file__).with_name(cls.FILENAME))

    @classmethod
    def load(cls, path: Path) -> "InsulationPriceGrowth":
        """Read and check a file.

        Raises:
            CostDataError: If the file is not a mapping of `KEYS`, or a row is invalid (:meth:`row_of`) or missing.
        """
        with open(path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
        if not isinstance(raw, dict) or set(raw) != cls.KEYS:
            raise CostDataError(f"{path} must be a mapping of exactly {sorted(cls.KEYS)}.")
        sources = SourceRegistry.load(os.path.join(CostDatabase.DEFAULT_PATH, "sources.json"))
        rows: List[PriceGrowthRow] = [cls.row_of(item, f"{cls.FILENAME}[{index}]", sources) for index, item in enumerate(raw["rows"])]
        return cls({Country(name): float(rate) for name, rate in raw["vat_rate_by_country"].items()}, rows)

    @classmethod
    def row_of(cls, raw: Any, context: str, sources: SourceRegistry) -> PriceGrowthRow:
        """Read and check one row.

        Args:
            raw: The row as the file holds it.
            context: Its location, quoted in the errors.
            sources: The registry its source ids resolve against.

        Returns:
            The row.

        Raises:
            CostDataError: If the keys differ from `ROW_KEYS`, the fixed part or the lower amount is not positive, the
                basis is empty, or the provenance block is invalid or cites an unknown source.
        """
        if not isinstance(raw, Mapping) or set(raw) != cls.ROW_KEYS:
            raise CostDataError(f"{context} must be a mapping of exactly {sorted(cls.ROW_KEYS)}, got {raw!r}.")
        amount_raw = raw["amount_per_cm_in_euro_per_m2"]
        try:
            amount = UncertainValue.from_json(amount_raw, context=f"{context}.amount_per_cm_in_euro_per_m2")
        except ValueError as err:
            raise CostDataError(f"{context}: {err}") from err
        if amount.minimum <= 0 or not raw["fixed_in_euro_per_m2"] > 0:
            raise CostDataError(f"{context}: the fixed part and the amount per centimetre must be positive, got {raw!r}.")
        if not str(raw["basis"]).strip():
            raise CostDataError(f"{context}: the basis must say which figures the amount comes from.")
        statement = FieldEvidence.block_statement(raw["provenance"], amount_raw, f"{context}.provenance")
        statement.check_sources(sources.resolve(statement.source_ids, f"{context}.provenance"), f"{context}.provenance")
        return PriceGrowthRow(
            measure_id=raw["measure"],
            material_ids=tuple(raw["materials"]),
            fixed_in_euro_per_m2=float(raw["fixed_in_euro_per_m2"]),
            amount_per_cm_in_euro_per_m2=amount,
            from_a_price_series=bool(raw["from_a_price_series"]),
            basis=str(raw["basis"]),
            statement=statement,
        )

    def row_for(self, measure_id: str, material_id: str) -> PriceGrowthRow:
        """Return the row of one measure and material; the constructor made sure there is exactly one."""
        return next(row for row in self.rows if row.measure_id == measure_id and material_id in row.material_ids)

    def of_row_price(
        self, country: Country, measure_id: str, material_id: str, price_in_euro_per_m2: float, reference_thickness_in_mm: float
    ) -> PriceGrowth:
        """Return how a price of HiSim's own overlay grows: by the row's amount in euro, with the country's VAT.

        The overlay states whole jobs, some with much work beside the insulation, so the amount is added in euro and
        everything else stays. Example: the Dutch floor of 135 EUR/m2, which holds taking up the old floor, grows by
        2.42 EUR per centimetre of XPS, VAT included, and not by a share of its 135.

        Raises:
            CostDataError: If the country has no VAT rate here or the amount leaves no fixed part (:class:`PriceGrowth`).
        """
        if country not in self.vat_rate_by_country:
            raise CostDataError(f"{self.FILENAME} states no VAT rate for {country.value}, so the amount per centimetre has no price there.")
        row = self.row_for(measure_id, material_id)
        amount = row.amount_per_cm_in_euro_per_m2
        gross = 1.0 + self.vat_rate_by_country[country]
        return PriceGrowth(
            reference_thickness_in_mm=reference_thickness_in_mm,
            price_at_reference_in_euro_per_m2=price_in_euro_per_m2,
            amount_per_cm_in_euro_per_m2=UncertainValue(
                best_estimate=amount.best_estimate * gross, minimum=amount.minimum * gross, maximum=amount.maximum * gross
            ),
            from_a_price_series=row.from_a_price_series,
        )

    def of_stated_price(self, measure_id: str, material_id: str, price_in_euro_per_m2: float, reference_thickness_in_mm: float) -> PriceGrowth:
        """Return how a price of unknown content grows: by the share of the row's job that grows with the thickness.

        The request's price does not say what it holds; some are far below a whole job. So the row's split between
        fixed part and amount is applied to it: price x (fixed + amount x t) / (fixed + amount x t_reference), the VAT
        falling out. The lower and the upper amount each give their own split, so a fixed part is always left.
        Example: 60 EUR/m2 for 100 mm of EPS on a facade, with a fixed part of 185.9 and 2.55 per centimetre, is
        60 x (185.9 + 30.6) / (185.9 + 25.5) = 61.4 EUR/m2 at 120 mm.
        """
        row = self.row_for(measure_id, material_id)
        amount = row.amount_per_cm_in_euro_per_m2
        reference_in_cm = reference_thickness_in_mm / PriceGrowth.MM_PER_CM
        minimum, best, maximum = (
            price_in_euro_per_m2 * end / (row.fixed_in_euro_per_m2 + end * reference_in_cm) for end in (amount.minimum, amount.best_estimate, amount.maximum)
        )
        return PriceGrowth(
            reference_thickness_in_mm=reference_thickness_in_mm,
            price_at_reference_in_euro_per_m2=price_in_euro_per_m2,
            amount_per_cm_in_euro_per_m2=UncertainValue(best_estimate=best, minimum=minimum, maximum=maximum),
            from_a_price_series=row.from_a_price_series,
        )

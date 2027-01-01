"""HiSim's envelope cost overlay: installed prices of envelope measures that neither the request nor the materials team states.

The RenoVisor frontend copies the materials team's prices (`materials.yaml` `measure_costs`) into a measure's `cost`
block, and the translator prices the measure's cost subject from that block. For a measure the team has not priced
the block is missing, and the subject used to stay unpriced. The overlay, `envelope_cost_overlay.yaml` beside this
module, fills that gap with HiSim's own estimates, each row rated and sourced like a row of the cost database. The materials
team's data wins: the request's block is used whenever it is there, and a row that prices anything the vendored
`materials.yaml` prices fails the load, so the contract refresh that brings the team's price deletes the row.

One row prices one measure in one country for a group of materials, in euro per square metre installed::

    - country: IE
      measure: basement_ceiling
      materials: [wood_fiber_rigid_board, hemp_semi_flexible_mats]   # null prices any material
      price_in_euro_per_m2: {min: 40, best_estimate: 55, max: 80}
      price_scope: installed
      provenance: {evidence_class: judgement, author: ai, band_basis: judgement, source_ids: [src_ai_estimates]}
      offered_in: "renovisorissues #150"

`materials` is a list, as in `materials.yaml`, so that materials of one price are one row.
"""

from __future__ import annotations

import functools
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, FrozenSet, List, Mapping, Optional, Sequence, Tuple

import yaml

from hisim.economics.catalog_entries import CostDataError
from hisim.economics.database import CostDatabase
from hisim.economics.evidence_vocabulary import PriceScope
from hisim.economics.provenance import ParameterOrigin, StatedDataEntry, StatedProvenance
from hisim.economics.sources import EvidenceStatement, FieldEvidence, SourceRegistry
from hisim.economics.uncertainty import UncertainValue
from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.cost_origins import RequestCostBand
from hisim.renovisor.economics_assets import EnvelopeAssets
from hisim.renovisor.request import MaterialTable
from hisim.renovisor.vocabulary import Country


@dataclass(frozen=True)
class EnvelopePrice:
    """The installed price per square metre an envelope measure's cost subject is priced with, and where it came from.

    Example: a band of 50 to 70 EUR/m2 from the request's cost block prices 140 m2 of facade at 7000 to 9800 EUR, best
    estimate 8400 EUR, and the investment is recorded as REQUEST citing the block's `source`. The same measure priced
    from an overlay row is recorded as a DATABASE_ENTRY with the row's location, sources, class and author.

    Attributes:
        band_in_euro_per_m2: The price band per square metre.
        statement: The origin the ledger records the investment with.
        origin_text: Where the price stands, in words, for the subject's `override_source`.
    """

    band_in_euro_per_m2: UncertainValue
    statement: StatedProvenance
    origin_text: str

    def investment_in_euro(self, area_in_m2: float) -> UncertainValue:
        """Return the band times the area, e.g. 50 / 60 / 70 EUR/m2 over 140 m2 is 7000 / 8400 / 9800 EUR."""
        band = self.band_in_euro_per_m2
        return UncertainValue(best_estimate=band.best_estimate * area_in_m2, minimum=band.minimum * area_in_m2, maximum=band.maximum * area_in_m2)

    def override_source(self, area_origin: str) -> str:
        """Return the subject's `override_source`: where the price stands and what area it is multiplied with."""
        return f"{self.origin_text}, over {area_origin}"

    @classmethod
    def chosen(cls, band: Optional[RequestCostBand], measure_id: str, measure_path: str, row: Optional["OverlayRow"]) -> Optional["EnvelopePrice"]:
        """Return the price of one envelope measure: the request's band when it has one, else the overlay row, else None.

        The request's band wins because the frontend copies it from the materials team's table, and the team that
        owns the prices knows them better than HiSim's estimates do. Its best estimate is the midpoint of its two ends, as the
        request states no other. Example: a measure with a band and an overlay row is priced from the band; a measure
        with only a row from the row; a measure with neither stays unpriced.

        Args:
            band: The request's band for the measure (`RequestCostBand.of_block`), or None.
            measure_id: The catalogue measure.
            measure_path: The request path of the measure, e.g. ``package.measures[2]``, for the band's pointer.
            row: The overlay row for the measure's country and material (`EnvelopeCostOverlay.row_for`), or None.

        Returns:
            The price, or None when neither states one.
        """
        if band is not None:
            minimum, maximum = band.minimum_in_euro_per_m2, band.maximum_in_euro_per_m2
            return cls(
                band_in_euro_per_m2=UncertainValue(best_estimate=(minimum + maximum) / 2.0, minimum=minimum, maximum=maximum),
                statement=band.investment_provenance(measure_path),
                origin_text=f"the request's measures[{measure_id}].cost block",
            )
        if row is not None:
            band_of_row = row.price_in_euro_per_m2
            return cls(
                band_in_euro_per_m2=band_of_row,
                statement=row.investment_provenance(),
                origin_text=(
                    f"HiSim's envelope cost overlay, {row.key}: {band_of_row.minimum:g} to {band_of_row.maximum:g} EUR/m2 installed, "
                    f"best estimate {band_of_row.best_estimate:g}"
                ),
            )
        return None


@dataclass(frozen=True)
class OverlayRow:
    """One row of the overlay: the installed price of one measure in one country for a group of materials.

    Attributes:
        country: The country the price holds for.
        measure_id: The catalogue measure it prices.
        material_ids: The `materials.yaml` ids it prices, or None for any material of the measure.
        price_in_euro_per_m2: The installed price band per square metre.
        statement: The row's provenance block, its sources resolved against the cost database's registry.
        offered_in: The renovisorissues issue that offers the row to the materials team.
    """

    country: Country
    measure_id: str
    material_ids: Optional[Tuple[str, ...]]
    price_in_euro_per_m2: UncertainValue
    statement: EvidenceStatement
    offered_in: str

    @property
    def key(self) -> str:
        """Return the row's name in its file and in the ledger, e.g. ``IE.basement_ceiling[wood_fiber_rigid_board]``, ``IE.windows[any]``."""
        return f"{self.country.value}.{self.measure_id}[{','.join(self.material_ids) if self.material_ids is not None else 'any'}]"

    def prices(self, material_id: Optional[str]) -> bool:
        """Return whether the row names this material; a row for any material names none, so it answers False."""
        return self.material_ids is not None and material_id in self.material_ids

    def investment_provenance(self) -> StatedProvenance:
        """Return the origin of an investment priced from this row: a DATABASE_ENTRY with the row's location, rating and scope.

        The scope is always `installed`, the only one a row may state (`EnvelopeCostOverlay.row_of`).

        It states no detail, so the record's detail is the subject's `override_source`, which names the row, its band
        per square metre and the area the band is multiplied with (`EnvelopePrice.override_source`).
        """
        entry = StatedDataEntry(
            data_file=f"{EnvelopeCostOverlay.FILENAME}#{self.key}",
            source_ids=self.statement.source_ids,
            evidence_class=self.statement.evidence_class,
            author=self.statement.authorship.author,
            band_basis=self.statement.band_basis,
            checked=self.statement.authorship.checked,
            price_scope=PriceScope.INSTALLED,
        )
        return StatedProvenance(ParameterOrigin.DATABASE_ENTRY, data_entry=entry)


class EnvelopeCostOverlay:
    """The overlay's rows, loaded and checked, and the lookup the translator prices an envelope measure with.

    Example: ``EnvelopeCostOverlay.shipped().row_for(Country.IE, "external_insulation", "eps_rigid_board")`` returns the
    row naming EPS for that measure in Ireland if there is one, else the row for any material, else None.
    """

    #: The shipped overlay's file name, beside this module.
    FILENAME: ClassVar[str] = "envelope_cost_overlay.yaml"

    #: The keys of a row, every one required.
    ROW_KEYS: ClassVar[FrozenSet[str]] = frozenset({"country", "measure", "materials", "price_in_euro_per_m2", "price_scope", "provenance", "offered_in"})

    #: The keys of a price band.
    PRICE_KEYS: ClassVar[FrozenSet[str]] = frozenset({"min", "best_estimate", "max"})

    #: The measures a row may price: those whose cost subject is priced per square metre of its element, the insulation
    #: measures, which add a layer, and the two unit replacements. The request's cost block prices these and two
    #: economics-only measures whose own price is a row of the cost database.
    MEASURES: ClassVar[FrozenSet[str]] = frozenset((*MeasureRegistry.INSULATION, *EnvelopeAssets.UNIT_REPLACEMENTS))

    #: How a row names the issue that offers it to the materials team.
    OFFERED_IN_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(r"^renovisorissues #[1-9][0-9]*$")

    def __init__(self, rows: Sequence[OverlayRow]) -> None:
        """Hold checked rows; :meth:`load` builds them from a file.

        Raises:
            CostDataError: If two rows of one country and measure name a common material, or both price any material.
        """
        overlaps = self.overlaps(rows)
        if overlaps:
            raise CostDataError(f"{self.FILENAME}: rows overlap, so a measure would have two prices: {overlaps}.")
        self.rows: Tuple[OverlayRow, ...] = tuple(rows)

    @classmethod
    @functools.lru_cache(maxsize=1)
    def shipped(cls) -> "EnvelopeCostOverlay":
        """Return the overlay shipped beside this module, loaded once per process."""
        return cls.load(Path(__file__).with_name(cls.FILENAME))

    @classmethod
    def load(cls, path: Path, sources: Optional[SourceRegistry] = None) -> "EnvelopeCostOverlay":
        """Read and check an overlay file.

        Every row is checked (:meth:`row_of`), the rows against each other (:meth:`overlaps`) and against the vendored
        `materials.yaml`: a row its `measure_costs` covers fails the load (:meth:`team_rows_covering`), because the
        materials team's price wins and the overlay must not hold a second one.

        Args:
            path: The file, a YAML list of rows.
            sources: The registry the rows' source ids resolve against; the cost database's `sources.json` when None.

        Returns:
            The overlay.

        Raises:
            CostDataError: If the file is not a list, a row is invalid, rows overlap or the materials team covers a row.
        """
        with open(path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
        if not isinstance(raw, list):
            raise CostDataError(f"{path} must hold a list of rows, got {type(raw).__name__}.")
        registry = sources if sources is not None else SourceRegistry.load(os.path.join(CostDatabase.DEFAULT_PATH, "sources.json"))
        rows = [cls.row_of(item, f"{cls.FILENAME}[{index}]", registry) for index, item in enumerate(raw)]
        measure_costs = ContractFiles.materials().get("measure_costs") or {}
        covered = {row.key: labels for row in rows for labels in [cls.team_rows_covering(row, measure_costs)] if labels}
        if covered:
            raise CostDataError(
                f"{cls.FILENAME}: the materials team prices these rows in materials.yaml measure_costs, so their overlay rows "
                f"must be deleted, or name only materials the team does not price: {covered}."
            )
        return cls(rows)

    @classmethod
    def row_of(cls, raw: Any, context: str, sources: SourceRegistry) -> OverlayRow:
        """Read and check one row.

        Example: the row of the module docstring becomes an `OverlayRow` for Ireland, `basement_ceiling` and two
        materials, priced 40 / 55 / 80 EUR/m2, rated judgement by an AI.

        Args:
            raw: The row as the file holds it.
            context: Its location, quoted in the errors.
            sources: The registry its source ids resolve against.

        Returns:
            The row.

        Raises:
            CostDataError: If the row is not a mapping or its keys differ from `ROW_KEYS`; if the country is none a
                request may name, the measure is not one of `MEASURES`, `materials` is not null or a non-empty list of
                distinct materials the measure takes; if the price is not a band of `PRICE_KEYS` with a positive
                minimum; if the price scope is not `installed`; if the provenance block is invalid, states a
                derivation or cites an unknown source; or if `offered_in` does not name a renovisorissues issue.
        """
        if not isinstance(raw, Mapping) or set(raw) != cls.ROW_KEYS:
            keys = sorted(map(str, raw)) if isinstance(raw, Mapping) else type(raw).__name__
            raise CostDataError(f"{context} must be a mapping of exactly {sorted(cls.ROW_KEYS)}, got {keys}.")
        country = cls._country(raw["country"], context)
        measure_id = raw["measure"]
        if not isinstance(measure_id, str) or measure_id not in cls.MEASURES:
            raise CostDataError(f"{context}: measure {measure_id!r} is no envelope measure priced per m2; expected one of {sorted(cls.MEASURES)}.")
        price_raw = raw["price_in_euro_per_m2"]
        price = cls.price_band(price_raw, f"{context}.price_in_euro_per_m2")
        if raw["price_scope"] != PriceScope.INSTALLED.value:
            raise CostDataError(
                f"{context}: price_scope must be {PriceScope.INSTALLED.value!r}, got {raw['price_scope']!r}; the translator books no "
                "installation beside an envelope price, so a price without labour would be too low."
            )
        statement = FieldEvidence.block_statement(raw["provenance"], price_raw, f"{context}.provenance")
        if statement.derivation is not None:
            raise CostDataError(f"{context}.provenance states a derivation, which no check of the overlay recomputes yet; state the arithmetic in a source.")
        statement.check_sources(sources.resolve(statement.source_ids, f"{context}.provenance"), f"{context}.provenance")
        offered_in = raw["offered_in"]
        if not isinstance(offered_in, str) or not cls.OFFERED_IN_PATTERN.match(offered_in):
            raise CostDataError(f"{context}: offered_in must name the issue that offers the row, as 'renovisorissues #<n>', got {offered_in!r}.")
        return OverlayRow(
            country=country,
            measure_id=measure_id,
            material_ids=cls.material_ids(raw["materials"], measure_id, f"{context}.materials"),
            price_in_euro_per_m2=price,
            statement=statement,
            offered_in=offered_in,
        )

    def row_for(self, country: Country, measure_id: str, material_id: Optional[str]) -> Optional[OverlayRow]:
        """Return the row that prices one measure: the one naming its material, else the one for any material, else None.

        Args:
            country: The request's country.
            measure_id: The catalogue measure.
            material_id: The material of the measure's layer, or None for a measure without one (windows, doors).

        Returns:
            The row, or None.
        """
        rows = [row for row in self.rows if row.country is country and row.measure_id == measure_id]
        return next((row for row in rows if row.prices(material_id)), next((row for row in rows if row.material_ids is None), None))

    @staticmethod
    def _country(raw: Any, context: str) -> Country:
        """Return the row's country, one a request may name.

        Raises:
            CostDataError: If it is none.
        """
        names = [item.value for item in Country]
        if raw not in names:
            raise CostDataError(f"{context}: country {raw!r} is none a request may name; expected one of {names}.")
        return Country(raw)

    @staticmethod
    def price_band(raw: Any, context: str) -> UncertainValue:
        """Return a row's price band, e.g. ``{min: 40, best_estimate: 55, max: 80}``.

        Raises:
            CostDataError: If it is not a mapping of exactly min, best_estimate and max, an end is not a finite number,
                the ends are out of order, or the minimum is not positive.
        """
        if not isinstance(raw, Mapping) or set(raw) != EnvelopeCostOverlay.PRICE_KEYS:
            raise CostDataError(f"{context} must be a band {{min, best_estimate, max}}, got {raw!r}.")
        for name in sorted(EnvelopeCostOverlay.PRICE_KEYS):
            # The size is compared before any conversion: an integer beyond the largest float cannot become one.
            if isinstance(raw[name], bool) or not isinstance(raw[name], (int, float)) or not abs(raw[name]) <= sys.float_info.max:
                raise CostDataError(f"{context}.{name} is no finite number.")
        try:
            band = UncertainValue(best_estimate=float(raw["best_estimate"]), minimum=float(raw["min"]), maximum=float(raw["max"]))
        except ValueError as err:
            raise CostDataError(f"{context}: {err}") from err
        if band.minimum <= 0:
            raise CostDataError(f"{context}: an installed price is positive, got the minimum {band.minimum}.")
        return band

    @staticmethod
    def material_ids(raw: Any, measure_id: str, context: str) -> Optional[Tuple[str, ...]]:
        """Return a row's materials: None for `null`, which prices any material, else the listed ids.

        Example: ``[eps_rigid_board]`` on `external_insulation` is accepted; the same list on `windows` is refused,
        since windows take no material.

        Raises:
            CostDataError: If the value is neither null nor a list, the list is empty, holds something else than text or
                repeats an id, or an id is no material `materials.yaml` lets the measure take.
        """
        if raw is None:
            return None
        if not isinstance(raw, list) or not raw:
            raise CostDataError(f"{context} must be null (any material) or a non-empty list of material ids, got {raw!r}.")
        if not all(isinstance(item, str) for item in raw):
            raise CostDataError(f"{context} holds an item that is no material id: {raw!r}.")
        if len(set(raw)) != len(raw):
            raise CostDataError(f"{context} names a material twice: {raw!r}.")
        allowed = MaterialTable.ids_for(measure_id)
        unknown = [item for item in raw if item not in allowed]
        if unknown:
            raise CostDataError(f"{context}: {unknown} are no materials materials.yaml lets {measure_id} take; it takes {list(allowed)}.")
        return tuple(raw)

    @staticmethod
    def overlaps(rows: Sequence[OverlayRow]) -> List[str]:
        """Return the pairs of rows that would give one measure two prices, as ``"<key> and <key>"``.

        Two rows of one country and measure overlap when they name a common material or both price any material. A
        row naming materials and one for any material do not: the named row wins for its materials (:meth:`row_for`).
        """
        found = []
        for index, first in enumerate(rows):
            for second in rows[index + 1:]:
                if (first.country, first.measure_id) != (second.country, second.measure_id):
                    continue
                if first.material_ids is None and second.material_ids is None:
                    found.append(f"{first.key} and {second.key}")
                elif first.material_ids is not None and second.material_ids is not None and set(first.material_ids) & set(second.material_ids):
                    found.append(f"{first.key} and {second.key}")
        return found

    @staticmethod
    def team_rows_covering(row: OverlayRow, measure_costs: Mapping[str, Any]) -> List[str]:
        """Return the materials team's price rows that cover an overlay row, as ``"<category> / <label>"``.

        A team row covers an overlay row of its country and measure when both price a common material; a row without
        materials prices every material of the measure. Example: the Irish team row "External Wall Insulation / Mineral
        wool" names no material, so it covers every Irish overlay row of `external_insulation`. The team row "PIR
        boards" covers an overlay row of `warm_roof_insulation` for any material too, which would price a PIR roof at
        HiSim's estimate; an overlay row beside it names the other materials.

        Args:
            row: The overlay row.
            measure_costs: The `measure_costs` section of `materials.yaml`: per country a list of categories, each with
                its `costs` rows.

        Returns:
            The covering team rows; empty when none covers the overlay row.
        """
        labels = []
        for category in measure_costs.get(row.country.value) or []:
            for cost in category.get("costs") or []:
                if row.measure_id not in (cost.get("measures") or []):
                    continue
                team_materials = cost.get("materials")
                if not team_materials or row.material_ids is None or set(team_materials) & set(row.material_ids):
                    labels.append(f"{category.get('category')} / {cost.get('label')}")
        return labels

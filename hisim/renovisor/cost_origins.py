"""Where the values the translator hands the cost engine come from: the request, or the Building's simulation.

The cost engine records every value it prices with in its provenance ledger (``cost_provenance.json``), and only the
translator knows where the values of the economic context come from: a floor area, an element's area and a price band
the request states are REQUEST values, an area the Building scales from its TABULA row is a simulation output. This
module states those origins (`hisim.economics.provenance.StatedProvenance`) and reads the request's per-measure price
band with the `source` the contract requires beside it, which the ledger records as the band's source text (cost
provenance spec §4.5, D13: a value HiSim did not source shows its origin and the source text the request carries).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, Dict, Mapping, Optional

from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.renovisor.inventory import InventoryPaths


@dataclass(frozen=True)
class RequestCostBand:
    """One measure's installed-price band as the request carries it, in euro per square metre, with its source.

    Example: ``{"min_in_euro_per_m2": 100, "max_in_euro_per_m2": 200, "source": "materials.yaml measure_costs"}`` on
    ``external_insulation`` is the band 100 to 200 EUR/m2 citing "materials.yaml measure_costs".

    Attributes:
        minimum_in_euro_per_m2: The cheap end.
        maximum_in_euro_per_m2: The expensive end.
        source: The block's `source`, which the request schema requires.
    """

    minimum_in_euro_per_m2: float
    maximum_in_euro_per_m2: float
    source: str

    #: The block's two price fields and the provenance string beside them (calculation-request.md §3.4).
    MINIMUM_KEY: ClassVar[str] = "min_in_euro_per_m2"
    MAXIMUM_KEY: ClassVar[str] = "max_in_euro_per_m2"
    SOURCE_KEY: ClassVar[str] = "source"

    @classmethod
    def of_block(cls, block: Any) -> Optional["RequestCostBand"]:
        """Return the band a raw ``cost`` block states in euro per square metre, or None when it states none.

        A block of photovoltaic_system states euro per kWp instead, and a measure may carry no block; both give None,
        and the measure stays unpriced. The request schema has checked the block's shape, its `source` included, so a
        block with both ends and no string `source` is refused here as a broken validation.

        Args:
            block: The ``cost`` value of one measure of the request, or None.

        Returns:
            The band, or None.

        Raises:
            ValueError: If the block states both ends but no `source` string.
        """
        if not isinstance(block, Mapping):
            return None
        minimum, maximum = block.get(cls.MINIMUM_KEY), block.get(cls.MAXIMUM_KEY)
        if (
            isinstance(minimum, bool)
            or isinstance(maximum, bool)
            or not isinstance(minimum, (int, float))
            or not isinstance(maximum, (int, float))
        ):
            return None
        source = block.get(cls.SOURCE_KEY)
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"a cost block with {cls.MINIMUM_KEY} and {cls.MAXIMUM_KEY} must state its {cls.SOURCE_KEY}, got {block!r}")
        return cls(minimum_in_euro_per_m2=float(minimum), maximum_in_euro_per_m2=float(maximum), source=source)

    def investment_provenance(self) -> StatedProvenance:
        """Return the origin of the investment this band prices: the request, citing the band's own `source`.

        Example: the statement is REQUEST with the source text "materials.yaml measure_costs". It states no detail, so
        the record's detail is the subject's `override_source`, which names the request's cost block of the measure
        and the area the band is multiplied with.
        """
        return StatedProvenance(ParameterOrigin.REQUEST, source_text=self.source)


class RequestCostOrigins:
    """The origins of the economic context's values that the translator reads from the request or the simulation.

    Example: the conditioned floor area, which also stands in for the living area, is a REQUEST value whose source text
    names its request field; an element's area the request leaves out is the Building's simulated TABULA area.
    """

    #: The source text of a REQUEST value: the request field it was read from.
    REQUEST_FIELD: ClassVar[str] = "the calculation request ({path})"
    #: What the living area's record says: the contract has no such field.
    LIVING_AREA_DETAIL: ClassVar[str] = "the conditioned floor area stands in for the living area, which the contract does not state"
    #: The source text of a battery's rated capacity, the size it is bought at.
    BATTERY_CAPACITY: ClassVar[str] = (
        "the calculation request: the battery's rated capacity, its simulated usable capacity divided by the "
        "state_of_health_in_percent it states"
    )

    @classmethod
    def element_area(cls, stated: bool, path: str, origin_text: str) -> StatedProvenance:
        """Return the origin of an envelope subject's size, its element's area.

        Example: an area the request states at ``home_inventory.building_config.envelope_details.walls.area_in_m2`` is
        a REQUEST value citing that field; an area the request leaves out is the SIMULATION_OUTPUT of the Building,
        which scales its TABULA row to the conditioned floor area.

        Args:
            stated: Whether the request states the area.
            path: The request field of the area.
            origin_text: What the subject's `override_source` says about the area, the record's detail.

        Returns:
            The statement.
        """
        if stated:
            return StatedProvenance(ParameterOrigin.REQUEST, source_text=cls.REQUEST_FIELD.format(path=path), detail=origin_text)
        return StatedProvenance(ParameterOrigin.SIMULATION_OUTPUT, detail=origin_text)

    @classmethod
    def context(cls, has_purchased_sizes: bool) -> Dict[str, StatedProvenance]:
        """Return the origins of the economic context's facts the translator fills (`EconomicContext.stated_origins`).

        The heated floor area and the living area are the request's conditioned floor area, a field every request
        states; a purchased size is the battery's rated capacity the request states.

        Args:
            has_purchased_sizes: Whether the context declares a purchased size.

        Returns:
            Context field name -> its origin.
        """
        floor_area = cls.REQUEST_FIELD.format(path=InventoryPaths.CONDITIONED_FLOOR_AREA)
        origins = {
            "heated_floor_area_in_m2": StatedProvenance(ParameterOrigin.REQUEST, source_text=floor_area),
            "living_area_in_m2": StatedProvenance(ParameterOrigin.REQUEST, source_text=floor_area, detail=cls.LIVING_AREA_DETAIL),
        }
        if has_purchased_sizes:
            origins["purchased_sizes_by_subject"] = StatedProvenance(ParameterOrigin.REQUEST, source_text=cls.BATTERY_CAPACITY)
        return origins

"""Where the values the translator hands the cost engine come from: the request, or the Building's simulation.

The cost engine records every value it prices with in its provenance ledger (``cost_provenance.json``), and only the
translator knows where the values of the economic context come from: a floor area, an element's area and a price band
the request states are REQUEST values, an area the Building scales from its TABULA row is a simulation output. This
module states those origins (`hisim.economics.provenance.StatedProvenance`) and reads the request's per-measure price
band with the `source` the contract requires beside it, which the ledger records as the band's source text (cost
provenance spec §4.5, D13: a value HiSim did not source shows its origin and the source text the request carries). A
REQUEST value read from one field of the request also states that field's JSON Pointer (`StatedProvenance.request_pointer`),
so a reader of the cost inputs can show it where the user entered it.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, ClassVar, Dict, Iterable, Mapping, Optional, Tuple, TypedDict

from hisim.economics.calculators.context_resolution import RegisterStatement
from hisim.economics.facts import InstallationYearOrigin
from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.vocabulary import ThermalElement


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

    def investment_provenance(self, measure_path: str) -> StatedProvenance:
        """Return the origin of the investment this band prices: the request, citing the band's own `source`.

        Example: the statement is REQUEST with the source text "materials.yaml measure_costs" and the request pointer
        ``/package/measures/2/cost`` of the band. It states no detail, so the record's detail is the subject's
        `override_source`, which names the request's cost block of the measure and the area the band is multiplied with.

        Args:
            measure_path: The request path of the measure carrying the band, e.g. ``package.measures[2]``.

        Returns:
            The statement.
        """
        pointer = InventoryPaths.pointer(f"{measure_path}.{RequestCostOrigins.COST_KEY}")
        return StatedProvenance(ParameterOrigin.REQUEST, source_text=self.source, request_pointer=pointer)


class InstallationYearStatement(TypedDict):
    """Where a register entry's installation year came from: the two `ExistingAsset` fields that say so.

    Example: a heating block stating 2008 gives REQUEST and the JSON Pointer of its ``installation_year``; a year the
    request leaves out gives MID_LIFE_DEFAULT and None.
    """

    installation_year_origin: InstallationYearOrigin
    installation_year_request_pointer: Optional[str]


class RequestCostOrigins:
    """The origins of the economic context's values that the translator reads from the request or the simulation.

    Example: the conditioned floor area, which also stands in for the living area, is a REQUEST value whose source text
    names its request field; an element's area the request leaves out is the Building's simulated TABULA area; the
    applicant's answers and the building's facts the subsidy conditions read are REQUEST values naming their fields.
    """

    #: The source text of a REQUEST value: the request field it was read from.
    REQUEST_FIELD: ClassVar[str] = "the calculation request ({path})"
    #: The key of a package measure's price band (calculation-request.md §3.4).
    COST_KEY: ClassVar[str] = "cost"
    #: The answers below the existing heat generator that its ``type_of_system`` decides, which the subsidy context
    #: states one by one so that each carries the pointer of that field.
    EXISTING_HEATING_ANSWERS: ClassVar[Tuple[str, ...]] = ("building.existing_heating.asset_class", "building.existing_heating.energy_carrier")
    #: What the living area's record says: the contract has no such field.
    LIVING_AREA_DETAIL: ClassVar[str] = "the conditioned floor area stands in for the living area, which the contract does not state"
    #: The request field holding one envelope element's area. The translator writes a stated one onto the ``Building``
    #: config, which is where the economic context reads it.
    ELEMENT_AREA_KEY: ClassVar[str] = "area_in_m2"
    #: The two origins of an envelope subject's size, which its ``override_source`` names beside the cost block
    #: (renovisorissues #61). ``{path}`` is the request's area leaf.
    AREA_STATED_ORIGIN: ClassVar[str] = "the element's area as the request states it ({path})"
    AREA_TABULA_ORIGIN: ClassVar[str] = (
        "the element's area as the Building simulates it: absent from the request ({path}), so the "
        "TABULA row's area scaled to the conditioned floor area"
    )
    #: The source text of the technical attributes the subsidy conditions read of a subject.
    TECHNICAL_ATTRIBUTES: ClassVar[str] = (
        "the calculation request as translated: the build-up position of the applied layer, the achieved U-value the "
        "translator writes onto the Building config, the peak power of the array the request pins"
    )
    #: The request key of the applicant's role, which the subsidy context answers as ``applicant.actor``; every other
    #: key of the request's ``applicant`` block is the field of the same name.
    APPLICANT_ROLE_KEY: ClassVar[str] = "role"
    #: The subsidy context's building answers the translator reads from the request, by condition field, with the
    #: request field each is read from and what its record says beside it.
    BUILDING_ANSWERS: ClassVar[Mapping[str, Tuple[str, Optional[str]]]] = MappingProxyType({
        "building.construction_year": (InventoryPaths.CONSTRUCTION_YEAR, None),
        "building.dwelling_type": (
            InventoryPaths.TABULA_BUILDING_TYPE, "the dwelling-type band the request's TABULA building type falls in",
        ),
        "building.heated_floor_area_in_m2": (InventoryPaths.CONDITIONED_FLOOR_AREA, None),
        "building.residential_floor_area_in_m2": (
            InventoryPaths.CONDITIONED_FLOOR_AREA, "the whole conditioned floor area is residential",
        ),
        "building.existing_heating": (
            InventoryPaths.occurrence_option("heating_system", "type_of_system"),
            "the existing heat generator of the house as it was, the one the package replaces",
        ),
    })
    #: The source text of a battery's rated capacity, the size it is bought at.
    BATTERY_CAPACITY: ClassVar[str] = (
        "the calculation request: the battery's rated capacity, its simulated usable capacity divided by the "
        "state_of_health_in_percent it states"
    )

    @classmethod
    def area_origin(cls, element: ThermalElement, stated: bool) -> str:
        """Return where one element's area came from, in the words a subject's ``override_source`` carries.

        Example: a facade area the request states is "the element's area as the request states it
        (home_inventory.building_config.envelope_details.facade.area_in_m2)".

        Args:
            element: The envelope element.
            stated: Whether the request states its area.

        Returns:
            The text, naming the request's area field.
        """
        path = InventoryPaths.element_field(element, cls.ELEMENT_AREA_KEY)
        return (cls.AREA_STATED_ORIGIN if stated else cls.AREA_TABULA_ORIGIN).format(path=path)

    @classmethod
    def element_area(cls, element: ThermalElement, stated: bool) -> StatedProvenance:
        """Return the origin of an envelope subject's size, its element's area.

        Example: an area the request states at ``home_inventory.building_config.envelope_details.facade.area_in_m2`` is
        a REQUEST value citing that field; an area the request leaves out is the SIMULATION_OUTPUT of the Building,
        which scales its TABULA row to the conditioned floor area. Either way the detail is `area_origin`.

        Args:
            element: The envelope element.
            stated: Whether the request states its area.

        Returns:
            The statement.
        """
        detail = cls.area_origin(element, stated)
        if stated:
            return cls.request_field(InventoryPaths.element_field(element, cls.ELEMENT_AREA_KEY), detail)
        return StatedProvenance(ParameterOrigin.SIMULATION_OUTPUT, detail=detail)

    @classmethod
    def request_field(cls, path: str, detail: Optional[str] = None) -> StatedProvenance:
        """Return the statement of a value read from one request field: REQUEST, naming the field and pointing at it.

        Example: ``request_field("applicant.main_residence")`` is REQUEST with the source text "the calculation request
        (applicant.main_residence)" and the request pointer ``/applicant/main_residence``.

        Args:
            path: The request path of the field (`InventoryPaths`).
            detail: What the record says beside the value, or None.

        Returns:
            The statement.
        """
        return StatedProvenance(
            ParameterOrigin.REQUEST, source_text=cls.REQUEST_FIELD.format(path=path), detail=detail, request_pointer=InventoryPaths.pointer(path)
        )

    @staticmethod
    def year_pointer(document: Mapping[str, Any], path: str) -> str:
        """Return the JSON Pointer of the installation year a register asset is dated by, read from the request.

        A path with ``[]`` names one year per record, e.g. ``…photovoltaic_system.faces[].installation_year``; the
        oldest record's year dates the asset, so the pointer names that record (the first of equal years).

        Example: faces stating 2015 and 2009 give ``/home_inventory/already_performed_measures/photovoltaic_system/faces/1/installation_year``.

        Args:
            document: The request as read.
            path: The request path of the year (`EconomicContextBuilder.year_path`).

        Returns:
            The pointer.

        Raises:
            ValueError: If a record-dated path finds no record stating a year.
        """
        if "[]" not in path:
            return InventoryPaths.pointer(path)
        records_path, field_name = path.split("[].", 1)
        records: Any = document
        for key in records_path.split("."):
            records = records.get(key) if isinstance(records, Mapping) else None
        years = [
            (record[field_name], index)
            for index, record in enumerate(records if isinstance(records, list) else [])
            if isinstance(record, Mapping) and isinstance(record.get(field_name), (int, float)) and not isinstance(record.get(field_name), bool)
        ]
        if not years:
            raise ValueError(f"no record of {records_path} states its {field_name}, yet the asset is dated by one")
        return InventoryPaths.pointer(f"{records_path}[{min(years)[1]}].{field_name}")

    @classmethod
    def subsidy_context(
        cls,
        applicant_keys: Iterable[str],
        existing_heating_year_origin: Optional[InstallationYearOrigin] = None,
    ) -> Dict[str, StatedProvenance]:
        """Return the origins of the subsidy context's answers the translator fills (`SubsidyContext.stated_origins`).

        Every answer is a REQUEST value naming its request field: the keys the request's ``applicant`` block states,
        its ``role`` as ``applicant.actor``, and the building facts of `BUILDING_ANSWERS`. When the existing heating's
        installation year was assumed by the translator (e.g. `MID_LIFE_DEFAULT` or `CONSTRUCTION_YEAR_DEFAULT`), that
        sub-field is recorded as `CONFIG_OVERRIDE` instead of inheriting `REQUEST`. An applicant key the block
        omits gets no statement: its answer stays unanswered, or for the role, the context's default. Each statement
        points at its request field; the answers `EXISTING_HEATING_ANSWERS` are stated one by one with the pointer of
        the generator's ``type_of_system``, and a stated installation year of it shares the statement of
        ``building.existing_heating`` without a pointer (`SubsidyContext.stated_origin`).

        Example: ``subsidy_context(["main_residence"])["applicant.main_residence"]`` is REQUEST with the source text
        "the calculation request (applicant.main_residence)" and the request pointer ``/applicant/main_residence``.

        Args:
            applicant_keys: The keys the request's ``applicant`` block states.
            existing_heating_year_origin: Where the existing heating's installation year came from, if any.

        Returns:
            Condition field -> its origin.
        """
        origins: Dict[str, StatedProvenance] = {}
        for key in applicant_keys:
            name = "actor" if key == cls.APPLICANT_ROLE_KEY else key
            origins[f"{InventoryPaths.APPLICANT}.{name}"] = cls.request_field(f"{InventoryPaths.APPLICANT}.{key}")
        for name, (path, detail) in cls.BUILDING_ANSWERS.items():
            origins[name] = cls.request_field(path, detail)
        heating = origins["building.existing_heating"]
        origins.update({name: heating for name in cls.EXISTING_HEATING_ANSWERS})
        origins["building.existing_heating"] = heating.for_another_value()
        if existing_heating_year_origin not in (None, InstallationYearOrigin.REQUEST):
            origins["building.existing_heating.installation_year"] = StatedProvenance(
                ParameterOrigin.CONFIG_OVERRIDE,
                source_text=RegisterStatement.SOURCE_TEXT,
                detail=RegisterStatement.YEAR_DETAILS[existing_heating_year_origin],
            )
        return origins

    @classmethod
    def context(cls, has_purchased_sizes: bool) -> Dict[str, StatedProvenance]:
        """Return the origins of the economic context's facts the translator fills (`EconomicContext.stated_origins`).

        The heated floor area and the living area are the request's conditioned floor area, a field every request
        states, and point at it; a purchased size is the battery's rated capacity the request states; the technical
        attributes are the translator's reading of the request (`TECHNICAL_ATTRIBUTES`). Neither of the last two is
        one field of the request, so they carry no request pointer and their source text says what they are read from.

        Args:
            has_purchased_sizes: Whether the context declares a purchased size.

        Returns:
            Context field name -> its origin.
        """
        origins = {
            "heated_floor_area_in_m2": cls.request_field(InventoryPaths.CONDITIONED_FLOOR_AREA),
            "living_area_in_m2": cls.request_field(InventoryPaths.CONDITIONED_FLOOR_AREA, cls.LIVING_AREA_DETAIL),
            "technical_attributes_by_subject": StatedProvenance(ParameterOrigin.REQUEST, source_text=cls.TECHNICAL_ATTRIBUTES),
        }
        if has_purchased_sizes:
            origins["purchased_sizes_by_subject"] = StatedProvenance(ParameterOrigin.REQUEST, source_text=cls.BATTERY_CAPACITY)
        return origins

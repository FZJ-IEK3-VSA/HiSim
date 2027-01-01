"""Where a value lives in a calculation request of schema version 2, and what the request cannot say.

A request is a thin wrapper around the RenoVisor contract (calculation-request.md §3): its
``home_inventory`` is the contract's home inventory, its ``package.measures`` the contract's
measure occurrences. Every request path the translator, the mapping report, the problem list and
the capability document name is spelled here once (:class:`InventoryPaths`), so that a key the
contract moves is a change in one class::

    InventoryPaths.occurrence_option("heating_system", "type_of_system")
    # 'home_inventory.already_performed_measures.heating_system.type_of_system'
    InventoryPaths.measure_item("home_inventory.already_performed_measures.photovoltaic_system.faces[1].tilt_in_degree")
    # 'photovoltaic_system.faces.tilt_in_degree'

The second half is the list of inputs the v1 request carried and the contract does not
(:class:`MissingFromContract`, calculation-request.md §5): HiSim simulates each at its documented
default and says so in every mapping report, with the flag ``missing_from_contract``, until the
contract carries it (bead hisim-route-e-missing-inputs-db0d).
"""

import re
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, Mapping, Optional, Tuple

from hisim.renovisor.vocabulary import ThermalElement


class InventoryPaths:
    """The dotted request paths of schema version 2, with ``[i]`` for a list index.

    A path is spelled as the problem list and the mapping report spell it: from the request root,
    ``home_inventory.…``, ``package.measures[2].options.material``, ``applicant.…``. The windows' and
    the doors' U-values, panes, frames and years live in their occurrences under
    ``already_performed_measures`` (``windows``, ``external_doors``), their areas in
    ``building_config.envelope_details`` beside the other three elements' blocks (contract
    ``12da9bb``).
    """

    #: The four top-level blocks the report accounts for leaf by leaf, and the package.
    SCHEMA_VERSION: ClassVar[str] = "schema_version"
    CONTRACT: ClassVar[str] = "contract"
    ROOT: ClassVar[str] = "home_inventory"
    APPLICANT: ClassVar[str] = "applicant"
    PACKAGE: ClassVar[str] = "package"
    PACKAGE_MEASURES: ClassVar[str] = "package.measures"

    #: ``location``.
    LOCATION: ClassVar[str] = "home_inventory.location"
    COUNTRY: ClassVar[str] = "home_inventory.location.country_code"
    POSTCODE: ClassVar[str] = "home_inventory.location.eircode_or_postcode"

    #: ``building_config.general``.
    GENERAL: ClassVar[str] = "home_inventory.building_config.general"
    TABULA_BUILDING_TYPE: ClassVar[str] = "home_inventory.building_config.general.tabula_building_type"
    CONSTRUCTION_YEAR: ClassVar[str] = "home_inventory.building_config.general.construction_year"
    CONDITIONED_FLOOR_AREA: ClassVar[str] = "home_inventory.building_config.general.conditioned_floor_area_in_m2"
    NUMBER_OF_APARTMENTS: ClassVar[str] = "home_inventory.building_config.general.number_of_apartments"
    NUMBER_OF_STOREYS: ClassVar[str] = "home_inventory.building_config.general.number_of_storeys"
    RETROFIT_STATUS: ClassVar[str] = "home_inventory.building_config.general.retrofit_status"

    #: ``building_config.envelope_details``.
    ENVELOPE: ClassVar[str] = "home_inventory.building_config.envelope_details"
    ROOF_SHAPE: ClassVar[str] = "home_inventory.building_config.envelope_details.roof.shape"
    #: The faces that could carry PV modules or collectors, each named by its azimuth and tilt (contract ``a2dc2f4``).
    ROOF_FACES: ClassVar[str] = "home_inventory.building_config.envelope_details.roof.faces"

    #: ``occupancy_config``.
    RESIDENTS: ClassVar[str] = "home_inventory.occupancy_config.residents_count"
    TRAVEL_ROUTE_SET: ClassVar[str] = "home_inventory.occupancy_config.travel_route_set"

    #: ``already_performed_measures``, one key per catalogue measure (contract ``7df3b02``).
    MEASURES: ClassVar[str] = "home_inventory.already_performed_measures"

    #: The occurrence keys that carry an envelope opening's fields, by HiSim's element name.
    OPENING_OCCURRENCES: ClassVar[Dict[ThermalElement, str]] = {
        ThermalElement.WINDOW: "windows",
        ThermalElement.DOOR: "external_doors",
    }

    #: The envelope block of each element in ``building_config.envelope_details``.
    ENVELOPE_BLOCKS: ClassVar[Dict[ThermalElement, str]] = {
        ThermalElement.ROOF: "roof",
        ThermalElement.FACADE: "facade",
        ThermalElement.FLOOR: "floor",
        ThermalElement.WINDOW: "window",
        ThermalElement.DOOR: "door",
    }

    #: A list index inside a path, which a measure item drops: every record of an array option is
    #: one item of the not-implemented list.
    INDEX: ClassVar["re.Pattern[str]"] = re.compile(r"\[\d+\]")

    #: One segment of a dotted request path: a key and the list indices after it, e.g. ``measures[2]``.
    SEGMENT: ClassVar["re.Pattern[str]"] = re.compile(r"(?P<key>[^.\[\]]+)(?P<indices>(?:\[\d+\])*)")

    @classmethod
    def occurrence(cls, measure_id: str) -> str:
        """Return the path of one ``already_performed_measures`` key, e.g. ``…already_performed_measures.windows``."""
        return f"{cls.MEASURES}.{measure_id}"

    @classmethod
    def occurrence_option(cls, measure_id: str, option: str) -> str:
        """Return the path of one option of one stage-0 occurrence."""
        return f"{cls.occurrence(measure_id)}.{option}"

    @classmethod
    def element_field(cls, element: ThermalElement, field_name: str) -> str:
        """Return the path of one field of one envelope element, wherever the contract keeps it.

        An opening's U-value, panes, frame, coating and year are options of its occurrence; its
        area, and every field of the roof, the facade and the floor, are in the element's block of
        ``envelope_details``. Example: ``element_field(ThermalElement.WINDOW,
        "u_value_in_watt_per_m2_per_kelvin")`` is ``…already_performed_measures.windows.u_value_in_watt_per_m2_per_kelvin``,
        ``element_field(ThermalElement.WINDOW, "area_in_m2")`` is ``…envelope_details.window.area_in_m2``.

        Args:
            element: The element, by HiSim's name.
            field_name: The field, by the contract's name.

        Returns:
            The request path.
        """
        if element in cls.OPENING_OCCURRENCES and field_name != "area_in_m2":
            return cls.occurrence_option(cls.OPENING_OCCURRENCES[element], field_name)
        return f"{cls.ENVELOPE}.{cls.ENVELOPE_BLOCKS[element]}.{field_name}"

    @classmethod
    def measure_item(cls, path: str) -> Optional[str]:
        """Return the not-implemented list's measure item a stage-0 occurrence path stands for, or ``None``.

        A stage-0 occurrence is the same object as a planned one (route E), so its options take
        the list's ``measure:`` entries: ``…already_performed_measures.heating_system.condition`` is
        the item ``heating_system.condition``, a record field ``…photovoltaic_system.faces[0].condition``
        is ``photovoltaic_system.faces.condition``, and the key itself is the measure id.

        Args:
            path: A request path.

        Returns:
            The measure item, or ``None`` for a path outside ``already_performed_measures``.
        """
        prefix = f"{cls.MEASURES}."
        if not path.startswith(prefix):
            return None
        return cls.INDEX.sub("", path[len(prefix):])

    @classmethod
    def package_measure(cls, index: int) -> str:
        """Return the path of one measure of the package, e.g. ``package.measures[2]``."""
        return f"{cls.PACKAGE_MEASURES}[{index}]"

    @classmethod
    def package_measure_of(cls, document: Mapping[str, Any], measure_id: str) -> str:
        """Return the path of the package's measure of one id in a request, e.g. ``package.measures[2]``.

        The request checks refuse a package naming a measure twice (``measure.duplicate``), so the id names one entry.

        Args:
            document: The request as read.
            measure_id: The catalogue measure.

        Returns:
            The path of its entry.

        Raises:
            ValueError: If the package has no entry of that id, or more than one.
        """
        measures = document.get(cls.PACKAGE, {}).get("measures", [])
        indices = [index for index, raw in enumerate(measures) if isinstance(raw, Mapping) and raw.get("id") == measure_id]
        if len(indices) != 1:
            raise ValueError(f"the request's package has {len(indices)} entries of the measure {measure_id!r}, not one")
        return cls.package_measure(indices[0])

    @classmethod
    def pointer(cls, path: str) -> str:
        """Return the RFC 6901 JSON Pointer of a dotted request path, which the cost inputs name a request field by.

        Example: ``pointer("package.measures[2].cost")`` is ``/package/measures/2/cost``. A "~" in a key is written
        "~0" and a "/" is written "~1", as RFC 6901 escapes them.

        Args:
            path: A request path as this class spells it, every list index stated.

        Returns:
            The pointer.

        Raises:
            ValueError: If a segment is no key with list indices, e.g. ``faces[]``, which names every record and no
                field.
        """
        tokens = []
        for segment in path.split("."):
            match = cls.SEGMENT.fullmatch(segment)
            if match is None:
                raise ValueError(f"the request path {path!r} has the segment {segment!r}, which names no one field")
            tokens += [match["key"], *re.findall(r"\d+", match["indices"])]
        return "".join("/" + token.replace("~", "~0").replace("/", "~1") for token in tokens)


@dataclass(frozen=True)
class MissingInput:
    """One input the v1 request carried and the contract revision HiSim vendors does not.

    Args:
        path: The input's v1 path, the only name it has (calculation-request.md §5, §8).
        contract_file: The vendored contract file it would belong in (``measures.yaml`` or
            ``homeinventory.yaml``), which the report note names with its version.
        counterpart: Where the input would fit, as a measure item of ``measures.yaml``
            (``heating_system.seasonal_efficiency_in_percent``, a record field as
            ``vehicles.cars.charging_power_in_watt``, or a bare measure id, ``secondary_heating``,
            which since contract ``7df3b02`` is also the measure's key in the inventory) or an
            inventory path relative to ``home_inventory``; ``tests/renovisor/test_inventory.py``
            fails as soon as the vendored contract has it, so the list shrinks only by the contract
            growing.
        value: The default HiSim simulates meanwhile, as the report's ``value``.
        note: What the input was for and what HiSim does meanwhile, the second half of the note.
    """

    path: str
    contract_file: str
    counterpart: str
    value: Any
    note: str


class MissingFromContract:
    """The inputs of calculation-request.md §5 the contract still lacks, verified against contract ``a2dc2f4`` (unchanged since ``7df3b02``).

    Every mapping report carries one ``defaulted`` line per input with ``missing_from_contract:
    true`` (§8), whatever the request: the request cannot state them, so the default is always the
    value simulated. None of them is on the not-implemented list (§7.8): they are not in the
    request at all. Four of §5's thirteen left the list with contract ``7df3b02``, which gave every
    measure an inventory key: whether the household already shifts its loads into the sunshine
    (``optimize_behaviour_for_self_consumption_of_pv``), the heating control
    (``temperature_control_system``), how far the envelope was sealed
    (``diy_sealing_of_air_leaks``, ``shallow_air_tightness_measures``) and the white appliances
    (``white_appliances``) are now the building's occurrences of those measures.
    """

    #: The nine inputs, in §5's order.
    INPUTS: ClassVar[Tuple[MissingInput, ...]] = (
        MissingInput(
            "house.heating.seasonal_efficiency_in_percent", "measures.yaml",
            "heating_system.seasonal_efficiency_in_percent", None,
            "a boiler's Ecodesign seasonal efficiency has no option on heating_system; the boiler type's "
            "efficiency curve is used unscaled, by the decade of its installation_year",
        ),
        MissingInput(
            "house.occupancy.home_office_days_per_week", "homeinventory.yaml",
            "occupancy_config.home_office_days_per_week", None,
            "the days worked at home have no field; no LoadProfileGenerator parameter read them either",
        ),
        MissingInput(
            "house.heating.secondary", "measures.yaml", "secondary_heating", None,
            "a secondary heater has no key; HiSim has no component for one either",
        ),
        MissingInput(
            "house.heating.cooking_range", "measures.yaml", "heating_system.cooking_range", False,
            "whether the generator is a range cooker has no option; HiSim has no component for one either",
        ),
        MissingInput(
            "house.building.living_area_in_m2", "homeinventory.yaml", "building_config.general.living_area_in_m2", None,
            "the living area has no field; the conditioned floor area stands in for it in the cost lines "
            "that scale with the living area",
        ),
        MissingInput(
            "house.building.building_type", "homeinventory.yaml", "building_config.general.dwelling_type", None,
            "whether the dwelling is detached, semi-detached, terraced or an apartment has no field; the "
            "dwelling band of a subsidy that pays by house type follows from tabula_building_type (SFH "
            "detached, AB and MFH apartment, TH undetermined)",
        ),
        MissingInput(
            "house.electric_vehicles.charging_power_in_watt", "measures.yaml",
            "vehicles.cars.charging_power_in_watt", 11000,
            "a wallbox's power has no field; 11 kW is assumed, and the vehicles are not simulated yet",
        ),
        MissingInput(
            "house.solar_thermal_system.collector_type", "measures.yaml", "solar_thermal_system.collector_type",
            "flat_plate",
            "a collector's type has no option; every solar-thermal twin records the flat-plate preset",
        ),
        MissingInput(
            "house.building.tabula_building_code", "homeinventory.yaml", "building_config.general.tabula_building_code",
            None,
            "the TABULA code cannot be named; it is always derived from the country, the typology, the "
            "construction year and the retrofit status",
        ),
    )

    #: The flag a missing input's report line carries (calculation-request.md §8).
    FLAG: ClassVar[str] = "missing_from_contract"

    @classmethod
    def note_of(cls, missing: MissingInput, versions: Dict[str, str]) -> str:
        """Return the report note of one missing input, naming the contract file and its version.

        Example: ``"Not in contract sha256:eb0eda3e… (measures.yaml): a boiler's Ecodesign seasonal
        efficiency has no option on heating_system; …"``.

        Args:
            missing: The input.
            versions: The contract triple the release implements (``ContractFiles.contract_versions``).

        Returns:
            The sentence.
        """
        field = next(name for name, filename in cls.VERSION_FIELDS.items() if filename == missing.contract_file)
        return f"Not in contract {versions[field]} ({missing.contract_file}): {missing.note}"

    #: The ``contract`` block field naming each contract file a missing input would belong in.
    VERSION_FIELDS: ClassVar[Dict[str, str]] = {
        "home_inventory_version": "homeinventory.yaml",
        "measures_version": "measures.yaml",
    }

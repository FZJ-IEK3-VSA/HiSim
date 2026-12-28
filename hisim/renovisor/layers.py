"""The insulation layers a package added, with the element area each of them covers.

One figure of the result payload is an integral over this set of objects: the embodied carbon of
a renovation (decision Q22). Under rule 5 of the contract the request carries the material's
properties rather than its id, so the footprint travels on the layer itself and no database is
read here::

    layers = EnvelopeLayers.of(applied.layers, areas, measure_paths)
    layers.total_embodied_co2_in_kg()      # 3 010.8

Where an area comes from: the area the ``Building`` of the realized energy-system record
simulates. The record states the building as a description, whose five elements carry their areas
(:meth:`ElementAreas.from_description`): the request's area where it states one, otherwise the
TABULA row's area scaled to the conditioned floor area. A configuration without a description
follows :class:`SimulatedEnvelope`, the one rule the economic context sizes its envelope cost
subjects with too. Only when the record cannot be read do the areas come from the request alone. An element whose area is zero leaves its layer
*unresolved* rather than assumed. An unresolved layer makes the field that needs it absent, with
the reason named, because half a building's insulation is not a smaller answer to "how much
carbon did this cost", it is a wrong one.

The two basement measures cover more than the floor element their layer is simulated on, and the request states no
size of the basement. :class:`BasementInsulationArea` assumes one, for the cost and for the embodied carbon alike.
"""

import copy
import dataclasses
import math
import threading
from dataclasses import dataclass, replace
from enum import Enum
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.renovisor.apply_types import AddedLayer
from hisim.renovisor.cost_origins import RequestCostOrigins
from hisim.renovisor.envelope import UValueComposer
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import House, Material
from hisim.renovisor.vocabulary import ThermalElement

if TYPE_CHECKING:
    # The building package brings the TABULA table and pandas with it; only the annotations need it here.
    from hisim.components.building import BuildingConfig, BuildingModelParameters


class SimulatedEnvelope:
    """The envelope areas the ``Building`` simulates, from a mapping of its configuration fields.

    The one rule for an element's area (renovisorissues #61): the ``<element>_area_in_m2`` the
    config carries, which is the request's stated area the translator wrote, and where the config
    carries none the TABULA row's area scaled to the conditioned floor area, as the Building's own
    :class:`~hisim.components.building.BuildingModelParameters` computes it -- never re-derived. The
    economic context sizes its envelope cost subjects with it; the result payload reads the same areas
    from the realized record's description.

    Args:
        building_config: The ``Building`` configuration fields: the translator's config merged with
            its ``for_tabula_code`` arguments, which carries the TABULA archetype under
            ``building_code``. A realized record states a description instead (:meth:`ElementAreas.from_description`).
        heating_reference_temperature_in_celsius: The outside design temperature, which decides
            the design heat load only; ``None`` keeps whatever the mapping carries.
    """

    #: The suffix of a ``BuildingConfig`` envelope area field.
    AREA_SUFFIX: ClassVar[str] = "_area_in_m2"

    #: The elements whose areas add up to the outer surface of all storeys above the ground.
    OUTER_SURFACE_ELEMENTS: ClassVar[Tuple[ThermalElement, ...]] = (ThermalElement.FACADE, ThermalElement.WINDOW, ThermalElement.DOOR)

    #: The field naming the TABULA archetype, a ``for_tabula_code`` constructor argument.
    BUILDING_CODE_KEY: ClassVar[str] = "building_code"

    #: Its dwelling-unit count, the second constructor argument.
    APARTMENTS_KEY: ClassVar[str] = "number_of_apartments"

    #: The conditioned floor area every TABULA area is scaled to, the third.
    FLOOR_AREA_KEY: ClassVar[str] = "absolute_conditioned_floor_area_in_m2"

    #: The three constructor arguments, which the mapping must not overwrite afterwards.
    CONSTRUCTOR_KEYS: ClassVar[Tuple[str, ...]] = (BUILDING_CODE_KEY, APARTMENTS_KEY, FLOOR_AREA_KEY)

    #: The name the rebuilt ``BuildingConfig`` carries. It never reaches a file.
    BUILDING_COMPONENT: ClassVar[str] = "Building"

    #: The computed ``BuildingModelParameters`` by the frozen configuration mapping and design temperature.
    #: A shared-cache hit gives the calling envelope its own deep copy, matching a fresh computation;
    #: within one envelope :meth:`information` also memoizes the result in ``_information``. The cache
    #: is bounded: inserting past :attr:`INFORMATION_CACHE_CAPACITY` evicts its oldest entry (FIFO).
    _INFORMATION: ClassVar[Dict[Tuple[Any, Any], "BuildingModelParameters"]] = {}

    #: Guards reads, writes, and FIFO eviction on :attr:`_INFORMATION`.
    _INFORMATION_LOCK: ClassVar[threading.Lock] = threading.Lock()

    #: The most entries :attr:`_INFORMATION` keeps; zero disables the shared cache. A negative or
    #: non-integer value raises on the next :meth:`information` call.
    INFORMATION_CACHE_CAPACITY: ClassVar[int] = 256

    def __init__(
        self, building_config: Mapping[str, Any], heating_reference_temperature_in_celsius: Optional[float] = None
    ) -> None:
        """Store the configuration; the Building is computed on first use."""
        self._config = dict(building_config)
        self._temperature = heating_reference_temperature_in_celsius
        self._information: Optional["BuildingModelParameters"] = None

    @classmethod
    def config_field(cls, element: ThermalElement) -> str:
        """Return the ``BuildingConfig`` field holding one element's area."""
        return f"{element.value}{cls.AREA_SUFFIX}"

    def building_code(self) -> Optional[str]:
        """Return the TABULA archetype the configuration names, or ``None``."""
        code = self._config.get(self.BUILDING_CODE_KEY)
        return code if isinstance(code, str) and code else None

    @classmethod
    def _freeze(cls, value: Any) -> Any:
        """Return a type-tagged hashable representation of one configuration value.

        The tags keep values Python compares equal but the building treats apart: ``True``, ``1``
        and ``1.0``; a list and a tuple; a set and a frozenset; and mapping keys such as ``1`` and
        ``"1"``. A mapping becomes a frozenset of frozen key/value pairs so key order does not
        matter. A value of an unsupported type raises ``TypeError`` rather than falling back to
        its ``repr``, which could collide with another value.
        """
        if value is None:
            frozen: Any = ("none",)
        elif isinstance(value, Enum):
            frozen = ("enum", type(value).__module__, type(value).__qualname__, cls._freeze(value.value))
        elif isinstance(value, float):
            frozen = ("float_nan",) if math.isnan(value) else (type(value).__name__, value)
        elif isinstance(value, (bool, int, str, bytes)):
            frozen = (type(value).__name__, value)
        elif dataclasses.is_dataclass(value) and not isinstance(value, type):
            frozen = (
                "dataclass",
                type(value).__module__,
                type(value).__qualname__,
                tuple(
                    (field.name, cls._freeze(getattr(value, field.name)))
                    for field in dataclasses.fields(value)
                ),
            )
        elif isinstance(value, Mapping):
            frozen = (
                "mapping",
                frozenset((cls._freeze(key), cls._freeze(child)) for key, child in value.items()),
            )
        elif isinstance(value, list):
            frozen = ("list", tuple(cls._freeze(child) for child in value))
        elif isinstance(value, tuple):
            frozen = ("tuple", tuple(cls._freeze(child) for child in value))
        elif isinstance(value, (set, frozenset)):
            frozen = (
                "frozenset" if isinstance(value, frozenset) else "set",
                frozenset(cls._freeze(child) for child in value),
            )
        else:
            raise TypeError(
                f"SimulatedEnvelope cannot freeze a configuration value of type {type(value).__name__}"
            )
        return frozen

    @classmethod
    def _information_cache_capacity(cls) -> int:
        """Return the validated shared-cache capacity; zero disables the cache."""
        capacity = cls.INFORMATION_CACHE_CAPACITY
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise TypeError(
                "SimulatedEnvelope.INFORMATION_CACHE_CAPACITY must be an int, "
                f"got {type(capacity).__name__}"
            )
        if capacity < 0:
            raise ValueError(
                f"SimulatedEnvelope.INFORMATION_CACHE_CAPACITY must be zero or positive, got {capacity}"
            )
        return capacity

    def building_config(self) -> "BuildingConfig":
        """Return the rebuilt :class:`~hisim.components.building.BuildingConfig` of this envelope.

        Raises:
            ValueError: If the mapping names no archetype, which a caller checks with :meth:`building_code`, or the
                configuration refuses a value, such as a description beside the archetype.
            TypeError: If the mapping has a key that is no field of the configuration.
        """
        code = self.building_code()
        if code is None:
            raise ValueError(f"the Building configuration names no {self.BUILDING_CODE_KEY}")
        # Function-local: the building package pulls the TABULA table and pandas in with it, and
        # the modules importing this one are translation tables a test drives without them.
        from hisim.components.building import BuildingConfig  # pylint: disable=import-outside-toplevel

        config = BuildingConfig.for_tabula_code(
            name=self.BUILDING_COMPONENT,
            building_code=code,
            number_of_apartments=positive_number(self._config.get(self.APARTMENTS_KEY)),
            absolute_conditioned_floor_area_in_m2=positive_number(self._config.get(self.FLOOR_AREA_KEY)),
        )
        fields = {name: value for name, value in self._config.items() if name not in self.CONSTRUCTOR_KEYS}
        if self._temperature is not None:
            fields["heating_reference_temperature_in_celsius"] = float(self._temperature)
        return replace(config, **fields)

    def information(self) -> "BuildingModelParameters":
        """Return the ``BuildingModelParameters`` the run's ``Building`` computes, built once.

        The configuration is rebuilt the way the run builds it: ``for_tabula_code`` with the
        archetype, the apartment count and the floor area, then every other field of the mapping
        on top, then the design temperature when one was given. The result is memoized by that
        rebuilt configuration in the process-wide cache and by this envelope; a cache hit gives
        this envelope an independent copy, since the computation is pure.

        Raises:
            ValueError: If the mapping names no archetype; a caller checks :meth:`building_code`,
                or if ``INFORMATION_CACHE_CAPACITY`` is negative.
            TypeError: If ``INFORMATION_CACHE_CAPACITY`` is not an integer.
        """
        capacity = type(self)._information_cache_capacity()
        cache = type(self)._INFORMATION
        lock = type(self)._INFORMATION_LOCK
        with lock:
            while len(cache) > capacity:
                del cache[next(iter(cache))]
        if self._information is not None:
            return self._information
        temperature_key: Any = (
            None
            if self._temperature is None
            else (("float_nan",) if math.isnan(self._temperature) else float(self._temperature))
        )
        key = (self._freeze(self._config), temperature_key)
        with lock:
            cached = cache.get(key)
        if cached is not None:
            self._information = copy.deepcopy(cached)
            return self._information
        config = self.building_config()
        self._information = config.model_parameters()
        if capacity > 0:
            copied = copy.deepcopy(self._information)
            with lock:
                if key not in cache:
                    while len(cache) >= capacity:
                        del cache[next(iter(cache))]
                cache[key] = copied
        return self._information

    def stated_area(self, element: ThermalElement) -> Optional[float]:
        """Return the area the configuration itself carries for one element, or ``None``."""
        return positive_number(self._config.get(self.config_field(element)))

    def exposed_edge_length_in_m(self, number_of_storeys: Optional[int]) -> float:
        """Return the length of the outer walls along the ground: the outer surface of all storeys over their height.

        The surface is the facade with its windows and doors. TABULA counts no wall to a neighbouring house, so a terraced
        house gets its two exposed sides only. The surface and the storeys must describe one shape: with a stated facade
        area and a stated number of storeys both are the house's own, otherwise both are the TABULA archetype's, scaled
        to the floor area as the Building scales it. The room height is the archetype's.

        Example: the Irish mid-terrace house IE.N.TH.08 has 51.5 m2 of outer surface on 2 storeys of 2.5 m, so 10.3 m are
        exposed. A free-standing square house on its 41 m2 would have 25.7 m.

        Args:
            number_of_storeys: The full storeys the request states, or None.

        Returns:
            The length in metres.

        Raises:
            ValueError: If the building has no TABULA archetype.
        """
        own_shape = number_of_storeys is not None and self.stated_area(ThermalElement.FACADE) is not None
        envelope = self if own_shape else SimulatedEnvelope(
            {name: value for name, value in self._config.items() if name in self.CONSTRUCTOR_KEYS or not name.endswith(self.AREA_SUFFIX)},
            self._temperature,
        )
        tabula_facts = envelope.information().tabula_facts
        if tabula_facts is None:
            raise ValueError("The outer walls along the ground need the room height of a TABULA archetype, and the building has none.")
        storeys = float(number_of_storeys) if own_shape and number_of_storeys is not None else tabula_facts.number_of_storeys_of_the_envelope
        surface_in_m2 = sum(envelope.area_of(element) or 0.0 for element in self.OUTER_SURFACE_ELEMENTS)
        return surface_in_m2 / (storeys * tabula_facts.room_height_in_m)

    def area_of(self, element: ThermalElement) -> Optional[float]:
        """Return one element's area as the Building simulates it.

        Returns:
            The stated area, else the Building's scaled TABULA area; ``None`` only when that is
            zero -- a TABULA row without windows, say.
        """
        stated = self.stated_area(element)
        if stated is not None:
            return stated
        return positive_number(getattr(self.information(), self.config_field(element)))


def positive_number(value: Any) -> Optional[float]:
    """Return a raw request or config value as a positive float, or ``None``.

    A JSON value is a number, is not a boolean (``True`` is an ``int`` in Python and would
    otherwise pass as a size of one), and is greater than zero, because none of the quantities
    read with it -- an area, a capacity, a peak power -- is meaningfully zero or negative.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


@dataclass(frozen=True)
class BasementInsulationArea:
    """The area a basement insulation measure covers, assumed from the house's outer walls and its ground floor.

    The simulation puts the layer on the floor element, since HiSim's building has no basement walls. The work covers the
    walls too, so a price per square metre needs their area, and the request has no field for it. The assumption is a
    basement under the whole ground floor whose outer walls stand below those of the house and are :attr:`WALL_HEIGHT_IN_M`
    high. A wall to a neighbouring house does not count, because the neighbour's basement lies behind it. Insulation on the
    inside covers walls and floor, insulation on the outside the walls only: so the cost estimates define them.

    Example: a detached house of 100 m2 with 40 m of outer walls has 88 m2 of basement wall, so the inside measure covers
    188 m2 and the outside one 88 m2. A mid-terrace house of 60 m2 with 12 m has 26.4 m2 of wall.

    Args:
        area_in_m2: The assumed area.
        note: How it was assumed, for the mapping report and the subject's note.
    """

    #: The assumed height of a basement's walls, in metres.
    WALL_HEIGHT_IN_M: ClassVar[float] = 2.2
    #: The measures sized this way -> whether they cover the basement's floor beside its walls.
    COVERS_THE_FLOOR: ClassVar[Dict[str, bool]] = {"basement_internal_insulation": True, "basement_external_insulation": False}

    area_in_m2: float
    note: str

    @classmethod
    def of(cls, measure_id: str, ground_floor_area_in_m2: float, outer_walls_in_m: float) -> "BasementInsulationArea":
        """Return the assumed area of one of the measures in :attr:`COVERS_THE_FLOOR`.

        Args:
            measure_id: The catalogue measure.
            ground_floor_area_in_m2: The floor element's area as the Building simulates it: the request's own when stated.
            outer_walls_in_m: The length of the outer walls (:meth:`SimulatedEnvelope.exposed_edge_length_in_m`).

        Returns:
            The area with its note.
        """
        covers_the_floor = cls.COVERS_THE_FLOOR[measure_id]
        walls_in_m2 = outer_walls_in_m * cls.WALL_HEIGHT_IN_M
        area_in_m2 = walls_in_m2 + (ground_floor_area_in_m2 if covers_the_floor else 0.0)
        covered = f"walls and floor ({ground_floor_area_in_m2:.1f} m2)" if covers_the_floor else "the walls only"
        return cls(area_in_m2, (
            f"the area is assumed, because the request states no size of the basement: walls {cls.WALL_HEIGHT_IN_M:g} m high below the house's "
            f"{outer_walls_in_m:.1f} m of outer walls have {walls_in_m2:.1f} m2, and the measure covers {covered}, {area_in_m2:.1f} m2"
        ))

    @staticmethod
    def report_path(measure_id: str) -> str:
        """Return the mapping report's path for the assumed area; it is no field of the request, so it gets one of its own."""
        return f"house.building.basement.{measure_id}_area_in_m2"

    def origin_text(self) -> str:
        """Return the area with its note, as a price names what it is multiplied with: "188.0 m2: the area is assumed, because ..."."""
        return f"{self.area_in_m2:.1f} m2: {self.note}"

    def statement(self) -> StatedProvenance:
        """Return where the area came from, as the ledger records it: the translator's computation, with the note as its detail."""
        return replace(RequestCostOrigins.translator_computation("the insulated area of the basement"), detail=self.note)


class ElementAreas:
    """The area of each envelope element, resolved from the run and from the request.

    The five elements of the request's ``house.building`` are the five envelope fields of
    :class:`hisim.components.building.config.BuildingConfig`, named identically apart from the
    element's own case: ``facade`` is ``facade_area_in_m2``. That correspondence is what
    :meth:`config_field` states. A description names its elements itself (:attr:`DESCRIPTION_ELEMENTS`), the facade ``wall``.

    Args:
        areas: Area in square metres per element, for every element a number was found for.
        statements: Where each of those numbers came from: REQUEST naming the request field for an area the request
            states (`InventoryPaths.element_field`), SIMULATION_OUTPUT for the Building's scaled TABULA area; the
            detail of each is the phrase naming the file and field it was read from.
        outer_walls_in_m: Returns the length of the outer walls along the ground
            (:meth:`SimulatedEnvelope.exposed_edge_length_in_m`), which sizes the basement measures and is worked out only
            for them; None when neither a TABULA code nor a stated number of storeys gives it.
    """

    #: The suffix a ``BuildingConfig`` envelope area field carries.
    AREA_SUFFIX: ClassVar[str] = SimulatedEnvelope.AREA_SUFFIX

    #: The component of the energy-system file whose config carries the areas.
    BUILDING_COMPONENT: ClassVar[str] = "Building"

    #: The request block holding the same five areas.
    REQUEST_BLOCK: ClassVar[str] = "house.building"

    #: The field of the record's ``Building`` config that states the building as a description.
    DESCRIPTION_KEY: ClassVar[str] = "description"

    #: The field of the record's ``Building`` config with the outside design temperature, which the translated one leaves to the sizing.
    DESIGN_TEMPERATURE_KEY: ClassVar[str] = "heating_reference_temperature_in_celsius"

    #: The element of the description that holds each element's area: its own name, but ``facade`` is ``wall``.
    DESCRIPTION_ELEMENTS: ClassVar[Mapping[ThermalElement, str]] = {
        ThermalElement.ROOF: "roof",
        ThermalElement.FACADE: "wall",
        ThermalElement.FLOOR: "floor",
        ThermalElement.WINDOW: "window",
        ThermalElement.DOOR: "door",
    }

    def __init__(
        self, areas: Mapping[ThermalElement, float], statements: Mapping[ThermalElement, StatedProvenance],
        outer_walls_in_m: Optional[Callable[[], float]] = None,
    ) -> None:
        """Store the resolved areas, the statement of where each came from and the length of the outer walls."""
        self._areas = dict(areas)
        self._statements = dict(statements)
        self.outer_walls_in_m = outer_walls_in_m

    @classmethod
    def config_field(cls, element: ThermalElement) -> str:
        """Return the ``BuildingConfig`` field holding one element's area."""
        return f"{element.value}{cls.AREA_SUFFIX}"

    @classmethod
    def request_path(cls, element: ThermalElement) -> str:
        """Return the request path holding one element's area."""
        return f"{cls.REQUEST_BLOCK}.{element.value}.area_in_m2"

    @classmethod
    def resolve(cls, building_config: Mapping[str, Any], house: House, translated_config: Optional[Mapping[str, Any]] = None) -> "ElementAreas":
        """Resolve every element's area as the realized record's Building simulates it.

        A record states its Building as a description, whose element areas are the ones the run
        simulates (:meth:`from_description`). A config without one follows
        :class:`SimulatedEnvelope`'s rule: the config's own area, else the Building's scaled TABULA
        area. Only a config with neither a description nor an archetype -- a record that could not
        be read -- falls back to the areas the request states.

        Args:
            building_config: The ``config`` block of the realized record's ``Building``
                component; an empty mapping when the record has no such component.
            house: The renovated house, read for the areas and the number of storeys the request stated.
            translated_config: The ``Building`` configuration the run was started from, which still names the TABULA
                code a record's description no longer has. It only gives the length of the outer walls.

        Returns:
            The resolved areas. An element without one (a zero area, or no record and no
            stated area) is absent from the result, which :meth:`area_of` reports as ``None``.
        """
        description = building_config.get(cls.DESCRIPTION_KEY)
        if description is not None:
            design_temperature_in_celsius = building_config.get(cls.DESIGN_TEMPERATURE_KEY)
            return cls.from_description(description, house, SimulatedEnvelope(translated_config or {}, design_temperature_in_celsius))
        areas: Dict[ThermalElement, float] = {}
        statements: Dict[ThermalElement, StatedProvenance] = {}
        envelope = SimulatedEnvelope(building_config)
        code = envelope.building_code()
        for element in ThermalElement:
            field_name = cls.config_field(element)
            stated = envelope.stated_area(element)
            if stated is not None or code is not None:
                area = envelope.area_of(element)
                if area is None:
                    continue
                areas[element] = area
                # A stated config area is the request's, which the translator wrote; otherwise the Building computed it.
                statements[element] = (
                    cls.request_area(element, f"realized.energy_system.yaml: Building.config.{field_name}")
                    if stated is not None
                    else StatedProvenance(
                        ParameterOrigin.SIMULATION_OUTPUT,
                        detail=f"realized.energy_system.yaml: the Building's {field_name}, the TABULA row "
                        f"{code}'s area scaled to the conditioned floor area (the request states none)",
                    )
                )
                continue
            from_request = house.element(element.value).area_in_m2
            if from_request is not None:
                areas[element] = float(from_request)
                statements[element] = cls.request_area(element, f"the request: {cls.request_path(element)}")
        return cls(
            areas=areas, statements=statements,
            outer_walls_in_m=None if code is None else lambda: envelope.exposed_edge_length_in_m(house.building.number_of_storeys),
        )

    @staticmethod
    def request_area(element: ThermalElement, detail: str) -> StatedProvenance:
        """Return the statement of an element area the request states: REQUEST, naming its field and pointing at it.

        Example: the facade's area is REQUEST with the source text
        ``home_inventory.building_config.envelope_details.facade.area_in_m2`` and the request pointer
        ``/home_inventory/building_config/envelope_details/facade/area_in_m2``.

        Args:
            element: The envelope element.
            detail: Where the area was read, e.g. the realized record's Building field.

        Returns:
            The statement.
        """
        path = InventoryPaths.element_field(element, "area_in_m2")
        return StatedProvenance(ParameterOrigin.REQUEST, source_text=path, detail=detail, request_pointer=InventoryPaths.pointer(path))

    @classmethod
    def from_description(cls, description: Mapping[str, Any], house: House, translated: SimulatedEnvelope) -> "ElementAreas":
        """Return the areas of a Building stated as a description: each element's ``area_in_m2``.

        For example, ``{"wall": {"area_in_m2": 160.2, ...}, ...}`` gives the facade 160.2 m², read at
        ``realized.energy_system.yaml: Building.config.description.wall.area_in_m2``. It is the request's area when the
        house states that very number, and otherwise one the Building computed; the detail then says what the request states.

        Args:
            description: The ``description`` mapping of the record's ``Building`` config.
            house: The renovated house, for the areas and the number of storeys the request states.
            translated: The envelope of the ``Building`` configuration the run was started from; its TABULA code gives
                the length of the outer walls. Without a code the length follows from the description and the stated number of
                storeys, and there is none when the house states no storeys.

        Returns:
            The areas; an element of zero area is absent, as a zero TABULA area is.
        """
        areas: Dict[ThermalElement, float] = {}
        statements: Dict[ThermalElement, StatedProvenance] = {}
        for element, key in cls.DESCRIPTION_ELEMENTS.items():
            area = positive_number(description[key]["area_in_m2"])
            if area is None:
                continue
            areas[element] = area
            detail = f"realized.energy_system.yaml: Building.config.{cls.DESCRIPTION_KEY}.{key}.area_in_m2"
            requested = house.element(element.value).area_in_m2
            if requested == area:
                statements[element] = cls.request_area(element, detail)
            else:
                said = "none" if requested is None else f"{requested:g} m2"
                statements[element] = StatedProvenance(
                    ParameterOrigin.SIMULATION_OUTPUT, detail=f"{detail}, from {description['source']} (the request states {said})"
                )
        storeys = house.building.number_of_storeys
        outer_walls_in_m: Optional[Callable[[], float]] = None
        if translated.building_code() is not None:
            outer_walls_in_m = partial(translated.exposed_edge_length_in_m, storeys)
        elif storeys is not None:
            outer_walls_in_m = partial(cls.outer_walls_of_description_in_m, description, storeys)
        return cls(areas=areas, statements=statements, outer_walls_in_m=outer_walls_in_m)

    @classmethod
    def outer_walls_of_description_in_m(cls, description: Mapping[str, Any], number_of_storeys: int) -> float:
        """Return the length of the outer walls of a stated building: its outer surface over the height of its storeys.

        It is the rule of :meth:`SimulatedEnvelope.exposed_edge_length_in_m` with the numbers of the description: the
        outer surface is wall, window and door, and the room height the air volume per floor area.

        For example, 150 m² of outer surface on two storeys of a house with 300 m³ of air over 120 m² of floor, which
        is 2.5 m of room height, give 30 m.
        """
        surface_in_m2 = sum(float(description[cls.DESCRIPTION_ELEMENTS[element]]["area_in_m2"]) for element in SimulatedEnvelope.OUTER_SURFACE_ELEMENTS)
        room_height_in_m = float(description["conditioned_air_volume_in_m3"]) / float(description["conditioned_floor_area_in_m2"])
        return surface_in_m2 / (number_of_storeys * room_height_in_m)

    def area_of(self, element: ThermalElement) -> Optional[float]:
        """Return one element's area in square metres, or ``None`` when neither source had it."""
        return self._areas.get(element)

    def source_of(self, element: ThermalElement) -> str:
        """Return the phrase naming where one element's area came from, or a stated absence."""
        statement = self._statements.get(element)
        return (statement.detail or "") if statement is not None else f"no area for {element.value}"

    def statement_of(self, element: ThermalElement) -> Optional[StatedProvenance]:
        """Return the statement of where one element's area came from, or ``None`` when it has no area."""
        return self._statements.get(element)


@dataclass(frozen=True)
class EnvelopeLayer:
    """One insulation layer of a package, with everything a per-area figure needs.

    Args:
        element: The thermal element the layer sits on.
        material: The material's properties as the request carried them.
        thickness_in_mm: How thick the layer is, as the measure resolved it.
        area_in_m2: The element's area as the Building simulates it (:class:`ElementAreas`), for a basement
            measure the assumed one (:class:`BasementInsulationArea`), or ``None`` when it has none.
        area_source: Where that area came from, as a phrase for the payload's ``source``.
        measure_id: The catalogue measure that added the layer.
        area_statement: Where that area came from, as the origin its ledger record states (`ElementAreas`), or
            ``None`` when it has none.
        material_pointer: The JSON Pointer of the request field naming the layer's material, e.g.
            ``/package/measures/2/options/material``, which the footprint's record points at.
        thickness_pointer: The one of the field stating its thickness, or ``None`` when the translator chose the thickness.
    """

    #: The unit of the footprint and of the area records.
    FOOTPRINT_UNIT: ClassVar[str] = "kg/m2"
    AREA_UNIT: ClassVar[str] = "m2"
    #: The unit of the two thickness records.
    THICKNESS_UNIT: ClassVar[str] = "cm"
    #: The source text of the footprint: the request field naming the material, and where its footprint is read.
    FOOTPRINT_SOURCE_TEXT: ClassVar[str] = (
        "package.measures[id={measure_id}].options.material = {asp_id}: co2_footprint_a1_a3_c3_c4_kg_m2 of that "
        "material's row in the contract's materials.yaml"
    )
    #: The source text of an installed thickness the request states, and what the translator did to choose one it leaves open.
    THICKNESS_SOURCE_TEXT: ClassVar[str] = "package.measures[id={measure_id}].options.thickness_in_mm"
    THICKNESS_COMPUTATION: ClassVar[str] = (
        "the thickness of the layer of package.measures[id={measure_id}], which states none: the default the mapping report names, or the filled cavity"
    )
    #: The request paths of the fields naming a layer's material and its thickness, below its measure's path ``package.measures[i]``.
    MATERIAL_PATH: ClassVar[str] = "{measure_path}.options.material"
    THICKNESS_PATH: ClassVar[str] = "{measure_path}.options.thickness_in_mm"

    element: ThermalElement
    material: Material
    thickness_in_mm: int
    area_in_m2: Optional[float]
    area_source: str
    measure_id: str
    area_statement: Optional[StatedProvenance] = None
    material_pointer: Optional[str] = None
    thickness_pointer: Optional[str] = None

    def volume_in_m3(self) -> Optional[float]:
        """Return the installed volume in cubic metres, or ``None`` when the area is unknown."""
        if self.area_in_m2 is None:
            return None
        return self.thickness_in_mm / 1000.0 * self.area_in_m2

    def embodied_co2_in_kg(self) -> Optional[float]:
        """Return the layer's embodied carbon, or ``None`` when a factor is missing.

        The material's row states ``co2_footprint_a1_a3_c3_c4_kg_m2``, an EN 15804+A2 figure **per square metre** of a
        layer of ``thickness_for_u_0_3_cm``, so the layer's own is that figure times its thickness over that one.
        Example: 30 mm of thermal plaster, 65.2 kg/m2 at 225 mm, hold 8.7 kg/m2.
        """
        footprint = self.footprint_in_kg_per_m2()
        return None if self.area_in_m2 is None or footprint is None else footprint * self.area_in_m2

    def footprint_in_kg_per_m2(self) -> Optional[float]:
        """Return the footprint of one square metre of the installed layer, or ``None`` when the material's row lacks a figure."""
        return self.footprint_of(self.material, self.thickness_in_mm)

    @classmethod
    def footprint_of(cls, material: Material, thickness_in_mm: float) -> Optional[float]:
        """Return the footprint in kg of one square metre of a material at a thickness, or ``None`` when its row lacks a figure.

        Example: 120 mm of EPS, 21.2 kg/m2 at 118.3 mm, hold 21.5 kg/m2.
        """
        footprint, thickness_in_cm = material.co2_footprint_a1_a3_c3_c4_kg_m2, material.thickness_for_u_0_3_cm
        if footprint is None or thickness_in_cm is None:
            return None
        return footprint * thickness_in_mm / (thickness_in_cm * UValueComposer.MM_PER_CM)

    def footprint_record(self) -> Optional[ParameterProvenance]:
        """Return the record of the material's CO2 footprint per square metre, or ``None`` when the request states none.

        Example: an EPS layer of the measure ``external_insulation`` is ``materials.eps_rigid_board.co2_footprint_a1_a3_c3_c4_kg_m2``
        = 11.42 kg/m2, REQUEST, with the source text naming ``package.measures[id=external_insulation].options.material``
        and the request pointer of that field (`material_pointer`): the request names the material, whose row states
        the footprint.
        """
        footprint = self.material.co2_footprint_a1_a3_c3_c4_kg_m2
        if footprint is None:
            return None
        statement = StatedProvenance(
            ParameterOrigin.REQUEST,
            source_text=self.FOOTPRINT_SOURCE_TEXT.format(measure_id=self.measure_id, asp_id=self.material.asp_id),
            request_pointer=self.material_pointer,
        )
        return statement.record(f"materials.{self.material.asp_id}.co2_footprint_a1_a3_c3_c4_kg_m2", float(footprint), self.FOOTPRINT_UNIT)

    def thickness_records(self) -> Tuple[ParameterProvenance, ...]:
        """Return the records of the thickness the footprint holds for and of the installed one; none when the row lacks a figure.

        Example: 120 mm of EPS are ``materials.eps_rigid_board.thickness_for_u_0_3_cm`` = 11.83 cm, REQUEST, read like the
        footprint, and ``materials.eps_rigid_board.installed_thickness_in_cm`` = 12 cm, REQUEST, pointing at the
        measure's ``thickness_in_mm``. A thickness the translator chose is a CONFIG_OVERRIDE without a pointer.
        """
        if self.footprint_in_kg_per_m2() is None or self.material.thickness_for_u_0_3_cm is None:
            return ()
        text = self.FOOTPRINT_SOURCE_TEXT.format(measure_id=self.measure_id, asp_id=self.material.asp_id)
        reference = StatedProvenance(
            ParameterOrigin.REQUEST, source_text=text.replace("co2_footprint_a1_a3_c3_c4_kg_m2", "thickness_for_u_0_3_cm"), request_pointer=self.material_pointer
        )
        installed = RequestCostOrigins.translator_computation(self.THICKNESS_COMPUTATION.format(measure_id=self.measure_id))
        if self.thickness_pointer is not None:
            installed = StatedProvenance(
                ParameterOrigin.REQUEST, source_text=self.THICKNESS_SOURCE_TEXT.format(measure_id=self.measure_id), request_pointer=self.thickness_pointer
            )
        return (
            reference.record(f"materials.{self.material.asp_id}.thickness_for_u_0_3_cm", float(self.material.thickness_for_u_0_3_cm), self.THICKNESS_UNIT),
            installed.record(f"materials.{self.material.asp_id}.installed_thickness_in_cm", self.thickness_in_mm / UValueComposer.MM_PER_CM, self.THICKNESS_UNIT),
        )

    def area_record(self) -> Optional[ParameterProvenance]:
        """Return the record of the area the layer covers, or ``None`` when it has no area or no statement.

        Example: a facade area the request states is ``envelope.facade.area_in_m2`` = 173 m2, REQUEST, with the source
        text ``home_inventory.building_config.envelope_details.facade.area_in_m2``; one the Building scaled from its
        TABULA row is a SIMULATION_OUTPUT. The assumed area of a basement measure is not the floor's, so it is the
        measure's own size, ``basement_internal_insulation.size``, a CONFIG_OVERRIDE.
        """
        if self.area_in_m2 is None or self.area_statement is None:
            return None
        assumed = self.measure_id in BasementInsulationArea.COVERS_THE_FLOOR
        parameter = f"{self.measure_id}.size" if assumed else f"envelope.{self.element.value}.area_in_m2"
        return self.area_statement.record(parameter, float(self.area_in_m2), self.AREA_UNIT)

    def describe(self) -> str:
        """Return one phrase naming the layer, for a ``source`` string.

        Returns:
            E.g. ``"facade eps_rigid_board 120 mm x 173 m2 (external_insulation)"``.
        """
        area = "unknown area" if self.area_in_m2 is None else f"{self.area_in_m2:g} m2"
        return (
            f"{self.element.value} {self.material.asp_id} {self.thickness_in_mm} mm x {area} "
            f"({self.measure_id})"
        )


@dataclass(frozen=True)
class LayerCarbon:
    """The embodied CO2 the economics book for an insulation layer: its material's at its thickness, as result.json states it.

    The cost class has a figure too, for one material and one thickness; the material's at its installed thickness is
    booked instead, so both documents state the same.

    Example: 120 mm of EPS over 140 m2 are 3,011 kg in both. A window has no layer, and for three materials the contract's
    table states no footprint per m2 (:attr:`NO_FOOTPRINT_NOTE`); for these the cost class's figure stays. The insulated
    strip along the outer walls is a layer that is priced and not simulated, so the economics count it and result.json does not.

    Args:
        mass_in_kg: The layer's embodied CO2, or ``None`` where the cost class's figure stands.
        stated: The origin of that mass, keyed by the field of the cost facts it is booked in; empty without one.
        note: What the layer's figure counts, or why it is the cost class's; ``None`` for a unit.
    """

    #: The field of the cost facts the mass is booked in.
    FIELD: ClassVar[str] = "embodied_co2_override_in_kg"
    #: Where the mass comes from.
    COMPUTATION: ClassVar[str] = (
        "the layer's embodied CO2, {asp_id}'s co2_footprint_a1_a3_c3_c4_kg_m2 x {thickness_in_cm:g} cm installed / its thickness_for_u_0_3_cm "
        "x {area_in_m2:.1f} m2"
    )
    #: The same with its numbers, the detail of the mass's record.
    ARITHMETIC: ClassVar[str] = "{footprint:g} kg/m2 x {thickness_in_cm:g} cm / {reference_in_cm:g} cm x {area_in_m2:.1f} m2 = {mass_in_kg:.1f} kg"
    #: What the figure counts, said beside it in result.json and in the economics. The rest of the job is not counted yet.
    MATERIAL_ONLY: ClassVar[str] = "the insulation material alone, without render, plasterboard or fixings"
    #: The note on a layer with a figure of its own.
    MATERIAL_ONLY_NOTE: ClassVar[str] = f"its embodied CO2 counts {MATERIAL_ONLY}"
    #: The note on a layer whose material states no footprint.
    NO_FOOTPRINT_NOTE: ClassVar[str] = (
        "its embodied CO2 is the cost class's figure, because the contract's material table states no co2_footprint_a1_a3_c3_c4_kg_m2, or not the "
        "thickness_for_u_0_3_cm it holds for, for {asp_id}"
    )

    mass_in_kg: Optional[float]
    stated: Mapping[str, StatedProvenance]
    note: Optional[str] = None

    @classmethod
    def of(cls, layer: Optional[AddedLayer], area_in_m2: float) -> "LayerCarbon":
        """Return the CO2 of one measure's layer over the area its cost covers.

        It has no mass without a layer, which is a unit replacement, and where the material's row lacks a figure.
        """
        return cls(None, {}) if layer is None else cls.of_material(layer.material, layer.thickness_in_mm, area_in_m2)

    @classmethod
    def of_material(cls, material: Material, thickness_in_mm: float, area_in_m2: float) -> "LayerCarbon":
        """Return the CO2 of a material at a thickness over an area.

        Example: 100 mm of XPS, 25.68 kg/m2 at 116.7 mm, over 59.34 m2 hold 1,306 kg.

        Args:
            material: The material, with the footprint of its row.
            thickness_in_mm: The installed thickness.
            area_in_m2: The area the cost covers.

        Returns:
            The mass with its origin and a note, or no mass and the note why when the material's row lacks a figure.
        """
        footprint = EnvelopeLayer.footprint_of(material, thickness_in_mm)
        if footprint is None:
            return cls(None, {}, cls.NO_FOOTPRINT_NOTE.format(asp_id=material.asp_id))
        thickness_in_cm, mass_in_kg = thickness_in_mm / UValueComposer.MM_PER_CM, footprint * area_in_m2
        what = cls.COMPUTATION.format(asp_id=material.asp_id, thickness_in_cm=thickness_in_cm, area_in_m2=area_in_m2)
        detail = cls.ARITHMETIC.format(
            footprint=material.co2_footprint_a1_a3_c3_c4_kg_m2, reference_in_cm=material.thickness_for_u_0_3_cm,
            thickness_in_cm=thickness_in_cm, area_in_m2=area_in_m2, mass_in_kg=mass_in_kg,
        )
        statement = replace(RequestCostOrigins.translator_computation(what), detail=detail)
        return cls(mass_in_kg, {cls.FIELD: statement}, cls.MATERIAL_ONLY_NOTE)

    def note_beside(self, note: Optional[str]) -> Optional[str]:
        """Return a measure's note with this one added behind it, joined by a semicolon; the note alone when there is none to add."""
        return "; ".join(text for text in (note, self.note) if text) or None


class EnvelopeLayers:
    """Every insulation layer of one package, resolved onto areas.

    The collection exists so that "this package has no envelope measure" is one question with
    one answer: an empty collection, which decision R8 turns into an absent field rather than a
    zero.

    Args:
        layers: The layers, in the order the measures added them.
    """

    def __init__(self, layers: Sequence[EnvelopeLayer]) -> None:
        """Store the layers in the order they were added."""
        self._layers = tuple(layers)

    @classmethod
    def of(cls, additions: Sequence[AddedLayer], areas: ElementAreas, measure_paths: Mapping[str, str]) -> "EnvelopeLayers":
        """Build the collection from the package's recorded layers.

        Args:
            additions: The layers ``apply`` produced, in order.
            areas: The resolved element areas.
            measure_paths: Measure id -> its request path, ``package.measures[i]`` (`InventoryPaths.package_measure_of`),
                for every measure that added a layer; the records point at the measure's material and thickness fields.

        Returns:
            One :class:`EnvelopeLayer` per addition, each carrying the area it covers: its element's, or a basement
            measure's assumed one, which is unknown without the length of the outer walls.
        """
        layers = []
        for addition in additions:
            area_in_m2, area_source, area_statement = (
                areas.area_of(addition.element), areas.source_of(addition.element), areas.statement_of(addition.element)
            )
            if addition.measure_id in BasementInsulationArea.COVERS_THE_FLOOR:
                if area_in_m2 is None or areas.outer_walls_in_m is None:
                    area_in_m2, area_source, area_statement = None, "no outer walls to assume the basement's from", None
                else:
                    basement = BasementInsulationArea.of(addition.measure_id, area_in_m2, areas.outer_walls_in_m())
                    area_in_m2, area_source, area_statement = basement.area_in_m2, basement.note, basement.statement()
            layers.append(
                EnvelopeLayer(
                    element=addition.element,
                    material=addition.material,
                    thickness_in_mm=addition.thickness_in_mm,
                    area_in_m2=area_in_m2,
                    area_source=area_source,
                    measure_id=addition.measure_id,
                    area_statement=area_statement,
                    material_pointer=InventoryPaths.pointer(
                        EnvelopeLayer.MATERIAL_PATH.format(measure_path=measure_paths[addition.measure_id])
                    ),
                    thickness_pointer=None if addition.thickness_defaulted else InventoryPaths.pointer(
                        EnvelopeLayer.THICKNESS_PATH.format(measure_path=measure_paths[addition.measure_id])
                    ),
                )
            )
        return cls(layers)

    def all(self) -> Tuple[EnvelopeLayer, ...]:
        """Return every layer, in the order the measures added them."""
        return self._layers

    def is_empty(self) -> bool:
        """Return whether the package added no insulation layer at all."""
        return not self._layers

    def unresolved(self) -> Tuple[EnvelopeLayer, ...]:
        """Return the layers whose element area neither source supplied."""
        return tuple(layer for layer in self._layers if layer.area_in_m2 is None)

    def without_footprint(self) -> Tuple[EnvelopeLayer, ...]:
        """Return the layers whose material states no CO2 footprint, or not the thickness it holds for."""
        return tuple(
            layer for layer in self._layers if layer.footprint_in_kg_per_m2() is None
        )

    def total_volume_in_m3(self) -> Optional[float]:
        """Return the installed volume over every layer, or ``None`` when one is unresolved."""
        total = 0.0
        for layer in self._layers:
            volume = layer.volume_in_m3()
            if volume is None:
                return None
            total += volume
        return total

    def total_embodied_co2_in_kg(self) -> Optional[float]:
        """Return the embodied carbon over every layer, or ``None`` when one cannot be computed.

        A partial sum over some of a building's insulation would read as the whole building's
        carbon, so one unresolved layer makes the whole figure absent.
        """
        total = 0.0
        for layer in self._layers:
            contribution = layer.embodied_co2_in_kg()
            if contribution is None:
                return None
            total += contribution
        return total

    def record_embodied_co2_inputs(self, ledger: ProvenanceLedger) -> Tuple[int, ...]:
        """Record the inputs of the embodied-carbon figure and return their ids (cost provenance spec D21).

        The figure is the sum over the layers of footprint x installed thickness / the footprint's thickness x area, so
        its inputs are each layer's footprint and thickness records and its area record; two layers on one
        element share the area record, and a basement measure has one of its own. The records are request values,
        simulation outputs and what the translator chose, not cost database values, so they go into a ledger of the KPI block's own, whose records
        `KpiBlock.inputs` carries into the payload's input list.

        Example: one EPS layer on a facade of 173 m2, recorded into an empty ledger, gives four records: the footprint
        (REQUEST, 21.2 kg/m2), the thickness it holds for (11.83 cm), the installed one and the area (REQUEST, 173 m2).

        Args:
            ledger: The ledger to record into.

        Returns:
            The ids of the figure's inputs, ascending.

        Raises:
            ValueError: If a layer lacks its footprint or its area or the area's statement, i.e. the figure could not
                have been computed from recorded inputs; the caller asks only for a figure it publishes.
        """
        ids: List[int] = []
        for layer in self._layers:
            footprint, area = layer.footprint_record(), layer.area_record()
            if footprint is None or area is None:
                raise ValueError(f"the embodied carbon of {layer.describe()} has no recorded footprint or area")
            ids += [ledger.record(record) for record in (footprint, *layer.thickness_records(), area)]
        return ProvenanceLedger.union_of_ids([ids])

    def describe_terms(self) -> str:
        """Return the arithmetic of the embodied-carbon sum, term by term."""
        return "; ".join(
            f"{layer.describe()} = {layer.area_in_m2:g} m2 x "
            f"{layer.material.co2_footprint_a1_a3_c3_c4_kg_m2:g} kg/m2 x {layer.thickness_in_mm / UValueComposer.MM_PER_CM:g} cm / "
            f"{layer.material.thickness_for_u_0_3_cm:g} cm"
            for layer in self._layers
            if layer.area_in_m2 is not None and layer.footprint_in_kg_per_m2() is not None
        )

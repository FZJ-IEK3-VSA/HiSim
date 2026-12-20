"""Applying measure occurrences to one house -- the building's own and the plan's -- and saying what each did.

``apply(request, measures)`` writes every measure into a **deep copy** of the request's house model,
in list order, and returns the renovated house together with one report line per measure and per
option. The original is never touched, which is what lets a test deep-diff the two and what lets
the capability document run hundreds of probes off one anchor request.

The house model itself is built the same way (:class:`InventoryHouse`, route E). The home
inventory states what a building already has as occurrences of the catalogue's measures under
``already_performed_measures``; each is written into the house by the very function that writes a
planned measure of that id, flagged as a stage-0 occurrence (:attr:`Measure.stage_zero`). So there
is one reader for "the house has a condensing gas boiler" and "the plan installs one". Where the two
differ the function says so: a planned generator drops the facts of the one it replaces, the
building's keeps its year and its rated SCOP; a planned window without an expert U-value takes the
translator's table, the building's keeps the TABULA row's.

Three things are worth stating beyond the table of §7.7 of the calculation-request specification:

*Applying a measure is a plain overwrite.* The occurrence's option and the house field it changes
share one vocabulary, so ``heating_system.type_of_system = air_source_heat_pump`` is written into
``heating.type_of_system`` verbatim. The few value maps that bridge the catalogue and HiSim's house
model live on :class:`MeasureRegistry` (``HOT_WATER_SUPPLY_BY_TYPE``, ``GENERATOR_STAND_INS``), and
a value the house model has no word for is not written.

*Insulation layers stack.* ``added_insulation`` is a list on the element, and each layer is
applied to the result of the one before it, so external insulation followed by cavity fill is
one wall with two layers. The element's U-value is recomputed as each layer lands, which is what
makes list order matter and what the note shows with its numbers. A layer the building already
has is not applied (the contract's DRAFT rule, §3.3.3, is not implemented): a stated U-value
includes it, and without one the TABULA variant's stands.

*Nothing is refused here.* Every former refusal of this layer is now either a plain write or an
entry of ``not_implemented_yet.yaml``. A measure this translator has no model for
(:attr:`MeasureRegistry.NOT_MODELLED`) writes nothing, and a measure whose value the house model
has no word for writes only what the model can hold; either gets its note from the list. A
measure, option or value that is neither mapped nor listed fails the translator's build, and the
question is asked once, at the end, against the renovated house -- because whether a separate
hot-water heat pump can be modelled depends on the generator the *package* installs.
"""

import copy
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, cast

from hisim.renovisor.constants import (
    BatteryLaw,
    LayerDefaults,
    OpeningUValues,
    Placement,
)
from hisim.renovisor.envelope import LayerNote, UValueComposer
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.request import (
    AccessLevel,
    CatalogueTable,
    FaceRecords,
    Material,
    Measure,
    Request,
    SemanticChecks,
    _as_float,
    emitter_type_written_by_plan,
)
from hisim.renovisor.tabula import ArchetypeEnvelope, BuildingCode, BuildingCodeSelector
from hisim.renovisor.vocabulary import (
    HeatGenerator,
    HotWaterSupply,
    ReportStatus,
    SolarThermalSupplies,
    TemperatureControl,
    ThermalElement,
    VentilationType,
)
from hisim.renovisor.whitelist import TranslatorError, Unmapped, Whitelist, WhitelistEntry


class HousePaths:
    """The dotted paths inside ``house`` that measures and the translator both name.

    Held once so that a measure function, the report and the whitelist cannot disagree about
    where a value lives. A path here is relative to ``house``; the report prefixes ``house.``.
    """

    #: The building block and the five elements under it.
    BUILDING: ClassVar[str] = "building"
    SET_HEATING_TEMPERATURE: ClassVar[str] = "building.set_heating_temperature_in_celsius"

    #: The blocks a measure writes into, each of which a request may leave out entirely.
    OCCUPANCY: ClassVar[str] = "occupancy"
    HEATING: ClassVar[str] = "heating"
    HEAT_DISTRIBUTION: ClassVar[str] = "heat_distribution"
    #: The emitters' type, which only the ``heat_distribution_system`` measure writes: a package that
    #: wrote it has new emitters (emitter spec D3), one that did not keeps the base case's (D2).
    EMITTER_TYPE: ClassVar[str] = "heat_distribution.type_of_system"
    HOT_WATER: ClassVar[str] = "hot_water"
    #: How the hot water is made, which the ``hot_water_system`` measure writes or removes.
    HOT_WATER_SUPPLY: ClassVar[str] = "hot_water.supply"
    VENTILATION: ClassVar[str] = "ventilation"
    TEMPERATURE_CONTROL: ClassVar[str] = "temperature_control"
    AIR_CONDITIONING: ClassVar[str] = "air_conditioning"
    APPLIANCES: ClassVar[str] = "appliances"
    PV_SYSTEM: ClassVar[str] = "pv_system"
    BATTERY: ClassVar[str] = "battery"
    SOLAR_THERMAL: ClassVar[str] = "solar_thermal_system"
    #: The roof's faces as the inventory lists them, which a face record names (contract ``a2dc2f4``).
    ROOF_FACES: ClassVar[str] = "building.roof.faces"

    #: The key an insulation layer is appended to on an element.
    ADDED_INSULATION: ClassVar[str] = "added_insulation"

    #: The element key carrying the value the physics reads.
    U_VALUE: ClassVar[str] = "u_value_in_watt_per_m2_per_kelvin"

    #: The facade's stated cavity width, which a planned cavity fill fills to its extent.
    CAVITY_WIDTH: ClassVar[str] = "building.facade.cavity_width_in_mm"

    @classmethod
    def element(cls, element: ThermalElement) -> str:
        """Return the path of one envelope element's block, e.g. ``building.facade``."""
        return f"{cls.BUILDING}.{element.value}"

    @classmethod
    def u_value(cls, element: ThermalElement) -> str:
        """Return the path of one envelope element's U-value."""
        return f"{cls.element(element)}.{cls.U_VALUE}"


@dataclass(frozen=True)
class AddedLayer:
    """One insulation layer a measure added, as the effect log records it.

    Args:
        element: The element the layer sits on.
        placement: The ``building_components`` value naming where in the build-up it sits.
        thickness_in_mm: How thick it is, from the request or from the default table.
        material: Its properties, from the request: every insulation measure declares a
            ``material`` option since contract PR #10, and the translator requires it of every
            package entry (:meth:`hisim.renovisor.request.CatalogueTable.required`), so a request that
            reaches the translator always carries one.
        measure_id: The measure that added it.
        thickness_defaulted: Whether the thickness came from the table rather than the request.
    """

    element: ThermalElement
    placement: str
    thickness_in_mm: int
    material: Material
    measure_id: str
    thickness_defaulted: bool = False

    def to_house(self) -> Dict[str, Any]:
        """Return the layer as the renovated house carries it under ``added_insulation``."""
        material: Dict[str, Any] = {
            "asp_id": self.material.asp_id,
            "thermal_conductivity_w_mk": self.material.thermal_conductivity_w_mk,
        }
        for name in ("heat_capacity_j_kgk", "density_kg_m3", "co2_footprint_a1_a3_c3_c4_kg_m2", "lifespan_years"):
            value = getattr(self.material, name)
            if value is not None:
                material[name] = value
        return {
            "placement": self.placement,
            "thickness_in_mm": self.thickness_in_mm,
            "material": material,
        }


@dataclass
class OptionLine:
    """What one measure option came to, as the mapping report's ``measures[].options`` carries it.

    It is mutable because a line can be written before its note is known: a ``not_implemented_yet``
    line's note comes from the whitelist, asked once, at the end, against the renovated house; a
    planned generator's rating line gets the translator's sentence with the house's numbers (an
    output below the heating load, an output not written), which only exist once the twin is
    written (``translate._generator_ratings``). Nothing else ever changes a line after it is recorded.

    Args:
        name: The option's name in the catalogue.
        status: What the translator did with it.
        note: The sentence explaining it, or ``None`` when the status says everything.
    """

    name: str
    status: ReportStatus
    note: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        """Return the line as the mapping report writes it."""
        row: Dict[str, Any] = {"name": self.name, "status": self.status.value}
        if self.note is not None:
            row["note"] = self.note
        return row


@dataclass
class MeasureLine:
    """What one measure came to, as the mapping report's ``measures[]`` carries it.

    Args:
        id: The catalogue id.
        status: The measure's own status, derived from its ``basic`` options and from whether
            the measure itself is on the whitelist.
        options: One line per option the request carried, plus one per option the translator
            defaulted.
        targets: The HiSim components and fields this measure caused to be written.
        note: The whitelist entry's note when the measure is listed, or the approximation's own
            sentence, or ``None``.
    """

    id: str
    status: ReportStatus = ReportStatus.USED
    options: List[OptionLine] = field(default_factory=list)
    targets: List[str] = field(default_factory=list)
    note: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        """Return the entry as the mapping report writes it."""
        row: Dict[str, Any] = {
            "id": self.id,
            "status": self.status.value,
            "options": [option.to_json() for option in self.options],
            "targets": sorted(set(self.targets)),
        }
        if self.note is not None:
            row["note"] = self.note
        return row


class SelectsNothing:
    """The sentences of the values that agree with what every twin simulates, and select nothing.

    ``used`` means the translator wrote or selected something from a value. Some values name
    exactly what every twin already simulates -- the generator making the hot water, the collector
    feeding only the hot-water storage -- while every other value of the same leaf is on the list
    and runs the same twin. Such a value changes nothing, so it is ``approximated`` with a sentence
    saying what HiSim simulates whatever the request states (hisim-7hq9, hisim-l56w). The house
    paths and the measure options carry the same sentence, which is why it lives here; none of
    them says "modelled as", because the run simulates what was asked and is no substitution.
    """

    #: ``hot_water.supply`` = ``together_with_heating_system``, and the two ``hot_water_system``
    #: types that state it (``from_space_heating_combi``, ``from_space_heating_cylinder``).
    HOT_WATER_TOGETHER: ClassVar[str] = (
        "every twin makes the hot water on the generator that heats the rooms, which is what this "
        "value states; the value selects nothing"
    )

    #: ``hot_water_system.type_of_system`` = ``from_space_heating_combi``: the twin heats a store,
    #: a combi boiler heats the tap water as it flows, so it is a stand-in and says "modelled as".
    HOT_WATER_COMBI: ClassVar[str] = (
        "modelled as a cylinder the space-heating generator heats; HiSim has no combi boiler without a "
        "store yet"
    )

    #: ``separate_heat_pump`` on a heat-pump house: a stand-in, so it does say "modelled as".
    HOT_WATER_SEPARATE_HEAT_PUMP: ClassVar[str] = (
        "modelled as the space-heating heat pump making the hot water too; HiSim has no separate "
        "domestic-hot-water heat pump"
    )

    #: ``solar_thermal_system.supplies`` = ``dhw_only``, on the house and on the measure.
    SOLAR_THERMAL_DHW_ONLY: ClassVar[str] = (
        "every solar-thermal twin feeds the collector into the hot-water storage only, which is "
        "what this value states; the value selects nothing"
    )

    @classmethod
    def hot_water_supply(cls, supply: Any) -> str:
        """Return the sentence of one hot-water supply the list does not carry."""
        if supply == "separate_heat_pump":
            return cls.HOT_WATER_SEPARATE_HEAT_PUMP
        return cls.HOT_WATER_TOGETHER


@dataclass(frozen=True)
class RatingLine:
    """What one rating option of ``heating_system`` comes to on the generator the renovated house has.

    Args:
        status: ``used`` or ``approximated``.
        note: The sentence the report line carries, or ``None`` when the status says everything.
        target: The component and field the value is written to, for the report, or ``None`` when
            the value agrees with what the twin simulates and nothing is written.
    """

    status: ReportStatus
    note: Optional[str] = None
    target: Optional[str] = None


class GeneratorRatings:
    """The rating options of ``heating_system``: the house field each writes, and what each generator makes of it.

    Seven options describe the heat generator beyond its type (contract ``12da9bb``): the rated
    output (``power_in_watt``, or a heat pump's ``power_w35_in_watt`` and ``power_w55_in_watt``),
    the heat pump's two rated SCOPs, the space-heating buffer's volume and whether an electric
    backup heater stands beside it. The building's occurrence and a planned one write the same
    house fields (:attr:`HOUSE_FIELDS`); a planned generator first removes the old one's.
    :meth:`line` says, from the generator and, for ``electric_backup_heater``, the value, whether
    HiSim acts on a value and with what status: the measure function reports a plan's option with
    it, and the translator writes the value and completes the line with the house's numbers. A
    value no generator of its kind takes -- a heat
    pump's ``power_in_watt``, which has no rating condition, a boiler's W35 output, a buffer
    beside district heating, a backup heater beside a boiler -- has no line and is asked of
    ``not_implemented_yet.yaml``, whose entries carry the condition.

    Example: ``line("power_w55_in_watt", HeatGenerator.AIR_SOURCE_HEAT_PUMP, 8000)`` is
    ``approximated``, written as the machine's rated output; on ``CONDENSING_GAS_HEATING`` it is ``None``.
    """

    #: Option -> the field of the house model's ``heating`` block it writes.
    HOUSE_FIELDS: ClassVar[Dict[str, str]] = {
        "power_in_watt": "power_in_watt",
        "power_w35_in_watt": "power_w35_in_watt",
        "power_w55_in_watt": "power_w55_in_watt",
        "scop_en14825_w35": "heatpump_scop_en14825_w35",
        "scop_en14825_w55": "heatpump_scop_en14825_w55",
        "storage_volume_in_liter": "buffer_storage_volume_in_liter",
        "electric_backup_heater": "electric_backup_heater",
    }

    #: A heat pump's two rated outputs, each with the water temperature of its application in °C: the
    #: low- (W35) and medium-temperature (W55) application of Regulation (EU) No 813/2013, rated at
    #: :attr:`RATED_OUTDOOR_TEMPERATURE_IN_CELSIUS` (the catalogue's notes on both options).
    HEAT_PUMP_OUTPUTS: ClassVar[Dict[str, float]] = {"power_w35_in_watt": 35.0, "power_w55_in_watt": 55.0}

    #: The outdoor temperature a heat pump's rated output is declared at, in °C: the reference design
    #: condition of the average climate, Regulation (EU) No 813/2013, Annex III.
    RATED_OUTDOOR_TEMPERATURE_IN_CELSIUS: ClassVar[float] = -10.0

    #: The two rated-SCOP options, each with the field of the heat pump it calibrates.
    SCOPS: ClassVar[Dict[str, str]] = {
        "scop_en14825_w35": "MoreAdvancedHeatPumpHPLib.config.standardized_scop_en14825_w35",
        "scop_en14825_w55": "MoreAdvancedHeatPumpHPLib.config.standardized_scop_en14825_w55",
    }

    #: The rated output of a boiler: HiSim's field is the maximal burner (fuel) power, which its
    #: sizing law sets from the heating load, an output, as well (hisim-component-physics-4g9.29).
    BOILER_OUTPUT_NOTE: ClassVar[str] = (
        "written as the boiler's maximal burner power, which HiSim's sizing law also sets from a heat output; "
        "the boiler delivers its efficiency times that power (hisim-component-physics-4g9.29)"
    )

    #: A heat pump's rated output: the translator rates the machine at the house's design temperature and the flow
    #: temperature the translator rates it at, not at the fiche's -10 °C and 35 or 55 °C water.
    HEAT_PUMP_OUTPUT_NOTE: ClassVar[str] = (
        "the fiche's output at -10 °C outside is written as the rated output at the house's design "
        "temperature and the flow temperature the heat pump is rated at; of two ratings, the one whose "
        "water temperature lies nearer that flow temperature is written, and the relative capacity law gives "
        "the output elsewhere (interim fit tracked in hisim-heat-pump-keymark-raw-laws-9k4m)"
    )

    #: ``electric_backup_heater`` beside a heat pump, true and false: true is the rod the twin carries,
    #: so nothing is written; false writes the rod's power as 0 W.
    BACKUP_ROD_NOTE: ClassVar[str] = "the heat pump keeps the twin's backup heating rod, 9 kW or its rated output, the smaller; nothing is written"
    NO_BACKUP_ROD_NOTE: ClassVar[str] = "the heat pump is simulated without its backup heating rod"
    #: ``electric_backup_heater`` = false beside any other generator, which is what every other twin simulates.
    NO_BACKUP_HEATER_NOTE: ClassVar[str] = "no electric backup heater, which is what the twin simulates; the value selects nothing"

    #: The target strings of the report, by option, for a generator that takes the value.
    HEAT_PUMP_POWER_TARGET: ClassVar[str] = "MoreAdvancedHeatPumpHPLib.config.set_thermal_output_power_in_watt"
    GENERATOR_POWER_TARGET: ClassVar[str] = "the generator's rated thermal power, which HiSim otherwise sizes"
    BUFFER_TARGET: ClassVar[str] = "SimpleHotWaterStorage.config.volume_heating_water_storage_in_liter"
    BACKUP_ROD_TARGET: ClassVar[str] = "MoreAdvancedHeatPumpHPLib.config.heating_rod_rated_electrical_power_in_watt"

    @classmethod
    def line(cls, option: str, generator: HeatGenerator, value: Any) -> Optional[RatingLine]:
        """Return what one rating option comes to on one generator, or ``None`` when HiSim does not act on it.

        Args:
            option: A key of :attr:`HOUSE_FIELDS`.
            generator: The generator of the renovated house.
            value: The value stated, which only ``electric_backup_heater`` depends on.

        Returns:
            The status, the sentence and the target, or ``None`` for a value the list carries.

        Raises:
            KeyError: For an option that is not a rating option.
        """
        heat_pump = generator in HeatGenerator.heat_pumps()
        if option == "power_in_watt":
            return None if heat_pump else cls._output_line(generator)
        if option in cls.HEAT_PUMP_OUTPUTS or option in cls.SCOPS:
            return cls._heat_pump_line(option, generator) if heat_pump else None
        if option == "storage_volume_in_liter":
            return RatingLine(ReportStatus.USED, None, cls.BUFFER_TARGET) if heat_pump or generator in HeatGenerator.boilers() else None
        if option == "electric_backup_heater":
            return cls._backup_line(heat_pump, bool(value))
        raise KeyError(f"{option!r} is not a rating option of heating_system")

    @classmethod
    def _output_line(cls, generator: HeatGenerator) -> RatingLine:
        """Return the line of ``power_in_watt`` on a generator that is no heat pump: a boiler's approximated, the rest used."""
        if generator in HeatGenerator.boilers():
            return RatingLine(ReportStatus.APPROXIMATED, cls.BOILER_OUTPUT_NOTE, cls.GENERATOR_POWER_TARGET)
        return RatingLine(ReportStatus.USED, None, cls.GENERATOR_POWER_TARGET)

    @classmethod
    def _heat_pump_line(cls, option: str, generator: HeatGenerator) -> RatingLine:
        """Return the line of a rated output or SCOP on a heat pump.

        A SCOP is used on an air-source unit and approximated on a ground-source or hybrid one, whose
        rating calibrates the air machine (:meth:`air_machine_note`). An output is approximated on
        every heat pump, since the machine is rated at another rating point (:attr:`HEAT_PUMP_OUTPUT_NOTE`).
        """
        air = cls.air_machine_note(generator)
        if option in cls.SCOPS:
            return RatingLine(ReportStatus.USED if air is None else ReportStatus.APPROXIMATED, air, cls.SCOPS[option])
        note = cls.HEAT_PUMP_OUTPUT_NOTE + ("" if air is None else f"; {air}")
        return RatingLine(ReportStatus.APPROXIMATED, note, cls.HEAT_PUMP_POWER_TARGET)

    @classmethod
    def _backup_line(cls, heat_pump: bool, stated: bool) -> Optional[RatingLine]:
        """Return the line of ``electric_backup_heater``: a heat pump keeps or loses its rod, any other generator has none."""
        if heat_pump:
            return RatingLine(ReportStatus.USED, cls.BACKUP_ROD_NOTE) if stated else RatingLine(ReportStatus.USED, cls.NO_BACKUP_ROD_NOTE, cls.BACKUP_ROD_TARGET)
        return None if stated else RatingLine(ReportStatus.USED, cls.NO_BACKUP_HEATER_NOTE)

    @classmethod
    def air_machine_note(cls, generator: HeatGenerator) -> Optional[str]:
        """Return why a heat pump's rating only approximates its unit, or ``None`` when it is exact.

        The heat-pump twin's machine is air/water (group 1). A ground-source unit's rating was
        measured with brine entering at 0 °C, and a hybrid unit's heat pump works beside a boiler the
        twin does not have; either rating still calibrates the air machine, whose temperature
        dependence across the season is the air fit's.

        Args:
            generator: A heat pump.

        Returns:
            The sentence for a ground-source or hybrid heat pump, ``None`` for an air-source one.
        """
        if generator is HeatGenerator.GROUND_SOURCE_HEAT_PUMP:
            return "the rating calibrates the air/water law; the twin has no brine/water machine yet (hisim-ztt7)"
        if generator is HeatGenerator.HYBRID_HEAT_PUMP:
            return (
                "the rating calibrates the air/water law, which heats alone; the twin has no hybrid "
                "heat pump and boiler yet"
            )
        return None

    @classmethod
    def written_output(cls, stated_in_watt: Mapping[str, float], rating_flow_temperature_in_celsius: float) -> str:
        """Return which of a heat pump's stated rated outputs the machine is rated with: the one nearest its flow temperature.

        The translator rates the machine with one output at one flow temperature; of two ratings the one whose
        application water temperature lies nearer the flow temperature it is rated at describes the
        machine there best. For example, W35 and W55 stated and a 55 °C rating give W55, a 35 °C rating give W35;
        W35 alone gives W35 whatever the flow temperature.

        Args:
            stated_in_watt: The stated outputs, by option (:attr:`HEAT_PUMP_OUTPUTS`); at least one.
            rating_flow_temperature_in_celsius: The flow temperature the heat pump is rated at, in °C.

        Returns:
            The option whose value is written.

        Raises:
            ValueError: When no output is stated.
        """
        if not stated_in_watt:
            raise ValueError("a heat pump's written rated output is chosen from at least one stated output")
        return min(
            stated_in_watt,
            key=lambda option: abs(cls.HEAT_PUMP_OUTPUTS[option] - rating_flow_temperature_in_celsius),
        )


class Effects:
    """The closed set of things a measure may do to a house, and the log of what it did.

    A registry function never touches the house dictionary: it calls one of the five methods
    below. That closure is what makes the measure layer reviewable -- a reader can see at a
    glance that no measure reaches into a HiSim component -- and what lets the capability
    document report a measure's targets without running a simulation.

    Writes land immediately, because list order is part of the contract: the second layer on a
    wall is applied to the result of the first, and the second measure writing one field wins.

    Args:
        house: The working copy of the request's house. It is mutated in place; the caller has
            already deep-copied it.
        archetype: The envelope of the TABULA row the house is simulated as. An element the
            request gives no U-value starts from the row's (§7.6's ``U_existing``); ``None`` while
            the house model is built from the inventory.
    """

    def __init__(self, house: Dict[str, Any], archetype: Optional[ArchetypeEnvelope]) -> None:
        """Store the working house and remember every element's U-value before any measure.

        Args:
            house: The working copy of the house model.
            archetype: The TABULA row's envelope; ``None`` while the house model is being built from
                the inventory (:class:`InventoryHouse`), whose occurrences add no layer.
        """
        self._house = house
        self._archetype = archetype
        self._layers: List[AddedLayer] = []
        self._original_u_values: Dict[ThermalElement, float] = {}
        self._original_origins: Dict[ThermalElement, str] = {}
        self._written: List[str] = []
        self._removed: List[str] = []
        for element in ThermalElement:
            value = self.read(HousePaths.u_value(element))
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self._original_u_values[element] = float(value)
            elif archetype is not None:
                self._original_u_values[element] = archetype.u_value(element)
                self._original_origins[element] = (
                    f"not in the request: TABULA {archetype.code}, {archetype.elements[element].origin}"
                )

    @property
    def house(self) -> Dict[str, Any]:
        """Return the working house, as far as the measures have written it."""
        return self._house

    def layers(self) -> Tuple[AddedLayer, ...]:
        """Return every insulation layer the package added, in the order it added them."""
        return tuple(self._layers)

    def written_paths(self) -> Tuple[str, ...]:
        """Return every house path a measure wrote, in write order, with repeats."""
        return tuple(self._written)

    def removed_paths(self) -> Tuple[str, ...]:
        """Return every house path a measure removed, in removal order."""
        return tuple(self._removed)

    def original_u_value(self, element: ThermalElement) -> float:
        """Return one element's U-value before any layer: the request's, else the TABULA row's."""
        return self._original_u_values[element]

    def read(self, path: str) -> Any:
        """Return the value at one dotted house path, or ``None`` when the house lacks it."""
        current: Any = self._house
        for part in path.split("."):
            if not isinstance(current, Mapping) or part not in current:
                return None
            current = current[part]
        return current

    def set(self, path: str, value: Any) -> None:
        """Write one value into the house, creating the blocks on the way.

        Args:
            path: A dotted path relative to ``house``, e.g. ``heating.type_of_system``.
            value: The value to write, which is the catalogue's own string for every enum.
        """
        parts = path.split(".")
        current: Dict[str, Any] = self._house
        for part in parts[:-1]:
            child = current.get(part)
            if not isinstance(child, dict):
                child = {}
                current[part] = child
            current = child
        current[parts[-1]] = value
        self._written.append(path)

    def replace_block(self, path: str, value: Dict[str, Any]) -> None:
        """Replace a whole block of the house, dropping whatever it carried before.

        Used by the three measures whose effect is "this device is now a different device":
        the photovoltaic array, the battery and the vehicle fleet describe the new total, not an
        addition to the old one (§4.2).
        """
        self._house[path] = value
        self._written.append(path)

    def remove(self, path: str) -> bool:
        """Remove one value from the house and say whether it was there.

        Args:
            path: A dotted path relative to ``house``.

        Returns:
            ``True`` when the house carried the value and it is now gone.
        """
        parts = path.split(".")
        current: Any = self._house
        for part in parts[:-1]:
            if not isinstance(current, dict) or part not in current:
                return False
            current = current[part]
        if not isinstance(current, dict) or parts[-1] not in current:
            return False
        del current[parts[-1]]
        self._removed.append(path)
        return True

    def add_layer(self, layer: AddedLayer) -> float:
        """Append one insulation layer to its element and recompute the element's U-value.

        Args:
            layer: The layer, with its thickness and its material already resolved.

        Returns:
            The element's U-value after the layer, in W/(m²·K).

        Raises:
            ValueError: When the element's U-value or the material's conductivity is not
                positive, which a validated request cannot produce.
        """
        element = self._element_block(layer.element)
        element.setdefault(HousePaths.ADDED_INSULATION, [])
        existing = element[HousePaths.ADDED_INSULATION]
        if isinstance(existing, dict):
            existing = [existing]
        existing.append(layer.to_house())
        element[HousePaths.ADDED_INSULATION] = existing
        current = element.get(HousePaths.U_VALUE)
        if not isinstance(current, (int, float)) or isinstance(current, bool):
            current = self._original_u_values[layer.element]
        composed = UValueComposer.compose(
            float(current),
            [UValueComposer.resistance(layer.thickness_in_mm, layer.material.thermal_conductivity_w_mk)],
        )
        element[HousePaths.U_VALUE] = composed
        self._layers.append(layer)
        self._written.append(HousePaths.u_value(layer.element))
        return composed

    def note_for(self, element: ThermalElement) -> str:
        """Return the arithmetic note for one element that layers were added to.

        Returns:
            The sentence showing the starting U-value, every layer and the result, as
            :class:`hisim.renovisor.envelope.LayerNote` builds it.
        """
        existing = self._original_u_values[element]
        layers = [
            (layer.measure_id, float(layer.thickness_in_mm), layer.material.asp_id,
             layer.material.thermal_conductivity_w_mk)
            for layer in self._layers
            if layer.element is element
        ]
        composed = float(self._element_block(element)[HousePaths.U_VALUE])
        return LayerNote.of(existing, layers, composed, origin=self._original_origins.get(element))

    def _element_block(self, element: ThermalElement) -> Dict[str, Any]:
        """Return the mutable block of one envelope element."""
        building: Dict[str, Any] = self._house.setdefault(HousePaths.BUILDING, {})
        block: Dict[str, Any] = building.setdefault(element.value, {})
        return block


@dataclass
class MeasureContext:
    """Everything one registry function is given, and everything it hands back.

    Args:
        measure: The measure as the request carried it.
        effects: The accumulator it writes through.
        line: Its report line, which it fills in as it goes.
        unmapped: The items it could not map, asked of the whitelist once the package is done.
        no_target_declared: Whether the function said that this occurrence leaves every HiSim
            target as it was (:meth:`declare_no_target`).
    """

    measure: Measure
    effects: Effects
    line: MeasureLine
    unmapped: List[Tuple[Unmapped, OptionLine]] = field(default_factory=list)
    no_target_declared: bool = False

    def option(self, name: str) -> Any:
        """Return one option value the request carried, or ``None`` when it did not."""
        return self.measure.options.get(name)

    @property
    def stage_zero(self) -> bool:
        """Return whether the occurrence is what the building already has, rather than what a plan installs."""
        return self.measure.stage_zero

    def record(self, name: str, status: ReportStatus, note: Optional[str] = None) -> None:
        """Add one option line to the measure's report entry."""
        self.line.options.append(OptionLine(name=name, status=status, note=note))

    def target(self, *targets: str) -> None:
        """Record the HiSim components and fields this measure caused to be written."""
        self.line.targets.extend(targets)

    def declare_no_target(self) -> None:
        """Say that this occurrence leaves every HiSim target as it was, on purpose.

        A measure that records no target fails the build unless the list carries it at measure
        level (:func:`_resolve`), so that a forgotten target cannot drop a measure silently. Some
        occurrences change no target by design: a ``temperature_setpoints`` entry without a heating
        setpoint keeps the setpoint by the catalogue's own rule, and a hot-water type the house
        block has no supply value for has its option line narrowed by the list. Their functions
        call this instead of naming a target they did not write; the option lines say why.
        """
        self.no_target_declared = True

    def defer(self, item: str, value: Any, name: str) -> None:
        """Record an option the translator has no target for, to be matched against the list.

        Args:
            item: The measure item the whitelist is asked about, e.g.
                ``heating_system.installation_year``.
            value: The value the request carried, which an entry's ``except`` is tested against.
            name: The option's name, for the report line the answer fills in.
        """
        line = OptionLine(name=name, status=ReportStatus.NOT_IMPLEMENTED_YET)
        self.line.options.append(line)
        self.unmapped.append((Unmapped.measure(item, value), line))


@dataclass(frozen=True)
class InsulationSpec:
    """Where one insulation measure puts its layer, per the §4.2 table.

    Args:
        element: The envelope element the layer sits on.
        placement: The ``materials.yaml`` ``building_components`` value naming the build-up
            position. It does not enter the U-value arithmetic; it selects the cost-database asset
            class the layer is priced under and its anyway share, and it is published as the
            subject's ``placement`` technical attribute
            (:attr:`hisim.renovisor.economics.EconomicContextBuilder.PLACEMENT_ATTRIBUTE`), which
            subsidy conditions read: the SEAI internal-wall grants, for example, are paid for a
            wall layer whose placement is not ``external_wall_cavity``.
        stand_in_note: Why the layer on *element* only stands in for the measure, which makes the
            measure ``approximated`` with this note; ``None`` when the element is where the
            measure puts its layer.
    """

    element: ThermalElement
    placement: str
    stand_in_note: Optional[str] = None


class MeasureRegistry:
    """One function per catalogue measure, keyed by the catalogue id.

    A measure function reads its options off the context, writes through the effects, and adds
    one option line per option it saw. It never names a HiSim component or a config field: the
    ``targets`` it records are strings for the report and the capability document, and the
    actual writing into an energy-system file is :mod:`hisim.renovisor.translate`'s job. That
    separation is what makes a HiSim rename a change in one binding rather than in 50 functions.

    ``BY_ID`` is checked against the frozen catalogue table at import time by
    :meth:`assert_complete`, so a measure added to the catalogue and forgotten here is a failing
    test rather than a silently ignored request.
    """

    #: The note of the two basement wall measures. The catalogue gives them ``envelope_element: none``
    #: (the basement walls have no block), and HiSim's ``Building`` has no basement-wall element
    #: either, so their layer goes on the floor, which separates the same heated rooms from the
    #: ground; bead hisim-component-physics-4g9.135 asks for a basement-wall model.
    BASEMENT_WALL_NOTE: ClassVar[str] = (
        "modelled as a layer on the floor: HiSim's building has no basement-wall element, and the "
        "catalogue gives the basement walls no envelope block (envelope_element: none)"
    )

    #: Where each insulation measure's layer goes (calculation-request.md §4.2).
    INSULATION: ClassVar[Dict[str, InsulationSpec]] = {
        "external_insulation": InsulationSpec(
            ThermalElement.FACADE, Placement.EXTERNAL_WALL_EXTERNAL.value
        ),
        "internal_dry_lining_insulation": InsulationSpec(
            ThermalElement.FACADE, Placement.EXTERNAL_WALL_INTERNAL.value
        ),
        # A thermal plaster is a layer on the inside of the external wall, as a dry lining is
        # (measures.yaml: envelope_element facade, subcategory wall insulation).
        "internal_thermal_plaster_insulation": InsulationSpec(
            ThermalElement.FACADE, Placement.EXTERNAL_WALL_INTERNAL.value
        ),
        "cavity_wall_insulation": InsulationSpec(
            ThermalElement.FACADE, Placement.EXTERNAL_WALL_CAVITY.value
        ),
        "basement_ceiling_insulation": InsulationSpec(
            ThermalElement.FLOOR, Placement.BASEMENT_CEILING.value
        ),
        "basement_internal_insulation": InsulationSpec(
            ThermalElement.FLOOR, Placement.BASEMENT_FLOOR_AND_WALLS_INSIDE.value, BASEMENT_WALL_NOTE
        ),
        "basement_external_insulation": InsulationSpec(
            ThermalElement.FLOOR, Placement.BASEMENT_FLOOR_AND_WALLS_OUTSIDE.value, BASEMENT_WALL_NOTE
        ),
        "solid_ground_floor_insulation": InsulationSpec(
            ThermalElement.FLOOR, Placement.FLOOR_AND_CEILING.value
        ),
        "suspended_ground_floor_insulation": InsulationSpec(
            ThermalElement.FLOOR, Placement.FLOOR_AND_CEILING.value
        ),
        "warm_roof_insulation": InsulationSpec(
            ThermalElement.ROOF, Placement.ROOF_EXTERNAL_RAFTER.value
        ),
        "rafter_insulation": InsulationSpec(
            ThermalElement.ROOF, Placement.ROOF_BETWEEN_RAFTER.value
        ),
        # A room in the roof insulated as one measure: its sloping ceilings, knee walls, flat ceiling
        # and gable walls (measures.yaml, after PAS 2035:2023 Figure D.1; envelope_element roof).
        "room_in_roof_insulation": InsulationSpec(
            ThermalElement.ROOF,
            Placement.ROOF_BETWEEN_RAFTER.value,
            stand_in_note=(
                "modelled as one layer on the whole roof element, the TABULA row's roof or upper ceiling: the "
                "room in the roof's gable and knee walls, where the row counts them as facade, keep the facade's "
                "U-value. The layer is priced as insulation between the rafters (RoofInsulationBetweenJoists), "
                "the nearest asset class of the cost database, which has none for a room in the roof"
            ),
        ),
        "rolled_out_attic_insulation": InsulationSpec(
            ThermalElement.ROOF, Placement.TOP_FLOOR_CEILING.value
        ),
        "top_floor_ceiling_insulation": InsulationSpec(
            ThermalElement.ROOF, Placement.TOP_FLOOR_CEILING.value
        ),
    }

    #: The note every ``material`` option carries: the row's conductivity is physics, the rest is data.
    MATERIAL_NOTE: ClassVar[str] = (
        "the materials.yaml row's conductivity used; heat capacity, density, CO2 footprint and lifespan recorded only"
    )

    #: The note of a ``material`` option beside a declared conductivity, which overrides the row's.
    DECLARED_MATERIAL_NOTE: ClassVar[str] = (
        "the declared conductivity used instead of the row's; heat capacity, density, CO2 footprint and lifespan "
        "of the materials.yaml row recorded only"
    )

    #: The heating facts that described the generator a heating_system measure replaces: its flow
    #: temperature, its year and every rating (:attr:`GeneratorRatings.HOUSE_FIELDS`). The rated SCOP is
    #: among them: it rates the unit in the house, and a new pump keeps the pooled law unless the measure
    #: states its own.
    SUPERSEDED_BY_NEW_GENERATOR: ClassVar[Tuple[str, ...]] = (
        "heating.flow_temperature_in_celsius",
        "heating.installation_year",
        *(f"{HousePaths.HEATING}.{name}" for name in GeneratorRatings.HOUSE_FIELDS.values()),
    )

    #: The options of the building's own generator the house model keeps, with the house field each
    #: writes: its year (the economics and the boiler's efficiency row read it) and its ratings
    #: (:class:`GeneratorRatings`). A planned generator writes its ratings too, but not its year.
    STAGE_ZERO_HEATING: ClassVar[Dict[str, str]] = {
        "installation_year": "heating.installation_year",
        **{option: f"{HousePaths.HEATING}.{name}" for option, name in GeneratorRatings.HOUSE_FIELDS.items()},
    }

    #: The options of the building's own windows and doors the house model keeps: the U-value the
    #: physics reads, the year the economics reads, and the panes, frame and coating as provenance.
    STAGE_ZERO_OPENING: ClassVar[Tuple[str, ...]] = (
        "u_value_in_watt_per_m2_per_kelvin", "glazing_panes", "frame_material", "low_emissivity_coating", "installation_year",
    )

    @classmethod
    def function_for(cls, measure_id: str) -> Callable[[MeasureContext], None]:
        """Return the function that applies one measure.

        Args:
            measure_id: A catalogue id.

        Returns:
            The function; for the insulation measures of :attr:`INSULATION` a closure over the layer table.

        Raises:
            KeyError: When no function is registered, which :meth:`assert_complete` rules out.
        """
        if measure_id in cls.INSULATION:
            return cls._insulation
        return cls.BY_ID[measure_id]

    @classmethod
    def assert_complete(cls) -> None:
        """Raise when the registry and the frozen catalogue table do not name the same measures.

        Raises:
            AssertionError: Naming the measures that are in one and not the other. The message
                is the whole point: a catalogue edit has to be a deliberate change here.
        """
        registered = set(cls.INSULATION) | set(cls.BY_ID)
        catalogue = set(CatalogueTable.ids())
        missing = sorted(catalogue - registered)
        extra = sorted(registered - catalogue)
        if missing or extra:
            raise AssertionError(
                f"the measure registry and the catalogue disagree: no function for {missing}, "
                f"functions for measures the catalogue does not have: {extra}"
            )

    # ------------------------------------------------------------------ envelope: insulation

    @classmethod
    def _insulation(cls, context: MeasureContext) -> None:
        """Add one insulation layer to its element, defaulting the thickness and the material.

        A measure whose layer only stands in on its element (:attr:`InsulationSpec.stand_in_note`,
        the two basement wall measures) is ``approximated`` with that note.
        """
        if context.stage_zero:
            # A layer the building already has is not applied: a stated U-value of the element
            # includes it, and without one the TABULA variant's stands (the DRAFT rule of §3.3.3 is
            # not implemented); the whole key is an entry of not_implemented_yet.yaml.
            return
        measure_id = context.measure.id
        spec = cls.INSULATION[measure_id]
        material = cls._material_of(context)
        thickness, defaulted = cls._thickness_of(context, measure_id)
        layer = AddedLayer(
            element=spec.element,
            placement=spec.placement,
            thickness_in_mm=thickness,
            material=material,
            measure_id=measure_id,
            thickness_defaulted=defaulted,
        )
        context.effects.add_layer(layer)
        context.target(f"Building.config.{spec.element.value}_u_value_in_watt_per_m2_per_kelvin")
        if spec.stand_in_note is not None:
            context.line.status = ReportStatus.APPROXIMATED
            context.line.note = spec.stand_in_note

    @classmethod
    def _material_of(cls, context: MeasureContext) -> Material:
        """Return the layer's material, which the request carries for every insulation measure.

        The option is found by its type, :attr:`ValueType.MATERIAL`, like everywhere else in the
        package, and never by its name.

        Raises:
            TranslatorError: When the measure declares no material option or the request's value
                is not a material object, which the request's semantic checks refuse
                (``measure.option.missing`` or an invalid material) before the translator runs;
                reaching this is a bug, not a bad request, so it is exit 3.
        """
        spec = CatalogueTable.material_option(context.measure.id)
        given = context.option(spec.name) if spec is not None else None
        if spec is None or not isinstance(given, Material):
            raise TranslatorError(
                f"{context.measure.id} reached the translator without a material row "
                f"(got {given!r}); the request checks should have refused it"
            )
        if given.conductivity_declared:
            context.record(spec.name, ReportStatus.USED, cls.DECLARED_MATERIAL_NOTE)
            context.record(
                Measure.DECLARED_CONDUCTIVITY,
                ReportStatus.USED,
                f"{given.thermal_conductivity_w_mk:g} W/(m K) overrides the typical conductivity of {given.asp_id}",
            )
        else:
            context.record(spec.name, ReportStatus.USED, cls.MATERIAL_NOTE)
        return given

    #: The option of a planned cavity fill that says how far the fill fills the cavity, in percent of its width.
    FILL_EXTENT: ClassVar[str] = "fill_extent_in_percent"

    #: Percent in a whole, for turning a fill extent into a share.
    PERCENT: ClassVar[float] = 100.0

    #: The thinnest layer a fill writes, in mm: the catalogue's "at least 1" for a fill's thickness.
    MINIMUM_FILL_IN_MM: ClassVar[int] = 1

    @classmethod
    def _thickness_of(cls, context: MeasureContext, measure_id: str) -> Tuple[int, bool]:
        """Return the layer's thickness and whether the translator supplied it.

        A supplied thickness is always a ``defaulted`` line naming the value, since rule 6 forbids
        using a default silently. Every insulation measure but the cavity fill offers
        ``thickness_in_mm`` as an ``advanced`` option, so the line is the ordinary used/defaulted
        pair for them; an ``advanced`` option never changes the measure's own status
        (:class:`MeasureStatusRules`). A default the specification proposes for review
        (:attr:`LayerDefaults.PROPOSED_FOR_REVIEW`) says so on its line. A cavity fill states no
        thickness since contract ``7df3b02``: its layer is the cavity's width times its extent
        (:meth:`_cavity_fill_of`).
        """
        if measure_id == "cavity_wall_insulation":
            return cls._cavity_fill_of(context), True
        given = context.option("thickness_in_mm")
        if isinstance(given, int) and not isinstance(given, bool):
            context.record("thickness_in_mm", ReportStatus.USED)
            return given, False
        default = LayerDefaults.thickness_of(measure_id)
        note = f"absent from the request; the translator's default for {measure_id} is {default} mm"
        if measure_id in LayerDefaults.PROPOSED_FOR_REVIEW:
            note = f"{note} ({LayerDefaults.PROPOSED_FOR_REVIEW[measure_id]})"
        context.record("thickness_in_mm", ReportStatus.DEFAULTED, note)
        return default, True

    @classmethod
    def _cavity_fill_of(cls, context: MeasureContext) -> int:
        """Return the thickness of a planned cavity fill: the cavity's width times the fill's share.

        The catalogue (contract ``7df3b02``) states no thickness for a cavity fill: "the fill's
        thickness is the share of that width ``fill_extent_in_percent`` states", the width being the
        inventory's ``facade.cavity_width_in_mm``, and "a plan that leaves it unset fills the
        cavity". The width is the facade's stated one (:attr:`HousePaths.CAVITY_WIDTH`), else the
        translator's default for ``cavity_wall_insulation``, which stands for a full cavity. The
        product is rounded to the millimetre, at least :attr:`MINIMUM_FILL_IN_MM`, the catalogue's
        "at least 1", so a fill is never a layer of nothing. The layer is a series layer like every
        other (:class:`hisim.renovisor.envelope.UValueComposer`). The extent's line says which width
        and share made the layer, and is ``used`` whether the plan states the share or leaves it to
        the catalogue's own reading of its absence, a full cavity, as the plan says; a width the
        translator supplies is named in the note, as the thickness line did before ``7df3b02``, and
        the layer is marked :attr:`AddedLayer.thickness_defaulted`. Example: a 150 mm cavity filled to 50 % is a 75 mm layer, a 60 mm
        one 30 mm; without an extent a 150 mm cavity is a 150 mm layer; the default 100 mm at 0.4 %
        is 1 mm.

        Args:
            context: The measure, whose ``fill_extent_in_percent`` line this writes.

        Returns:
            The layer's thickness in millimetres.
        """
        stated_width = context.effects.read(HousePaths.CAVITY_WIDTH)
        if _is_number(stated_width):
            width = _as_float(cast(float, stated_width))
            basis = f"the facade's stated cavity_width_in_mm, {width:g} mm"
        else:
            width = float(LayerDefaults.thickness_of("cavity_wall_insulation"))
            basis = f"the translator's default cavity width for cavity_wall_insulation, {width:g} mm (no cavity_width_in_mm stated)"
        stated_extent = context.option(cls.FILL_EXTENT)
        if not _is_number(stated_extent):
            filled = max(cls.MINIMUM_FILL_IN_MM, int(round(width)))
            context.record(
                cls.FILL_EXTENT, ReportStatus.USED,
                f"absent from the request, so the plan fills the cavity (the catalogue's note): {basis}, a {filled} mm layer",
            )
            return filled
        extent = _as_float(cast(float, stated_extent))
        filled = max(cls.MINIMUM_FILL_IN_MM, int(round(width * extent / cls.PERCENT)))
        context.record(
            cls.FILL_EXTENT, ReportStatus.USED,
            f"the fill takes up {extent:g} % of the cavity's width, {basis}: {width:g} mm x {extent:g} / 100 = {filled} mm, "
            f"at least {cls.MINIMUM_FILL_IN_MM} mm, a series layer like every other",
        )
        return filled

    # ------------------------------------------------------------------ envelope: openings

    #: The note on a window's coating when its pane count and coating have no row in the
    #: translator's table and no expert U-value was given: single glazing with a coating, which the
    #: source of the single-glazing row gives no value for. ``{value}`` is the uncoated row the
    #: translator writes in its place.
    COATED_SINGLE_PANE_NOTE: ClassVar[str] = (
        "with 1 pane it selects the uncoated single-pane U-value {value:g} W/(m2K) as a stand-in: SEAI DEAP Table 2.28, "
        "the source of the translator's single-glazing row, gives no coated single pane, and a coating only lowers the "
        "U-value, so for a wood or PVC-U frame {value:g} W/(m2K) is an upper bound; the frame selects no row yet "
        "(hisim-hxaj); state u_value_in_watt_per_m2_per_kelvin to set one"
    )

    @classmethod
    def windows(cls, context: MeasureContext) -> None:
        """Replace the windows: panes, frame, coating, and the U-value the three imply.

        Single glazing (``glazing_panes`` 1, a value of contract ``12da9bb``) without a coating has a
        row in :class:`OpeningUValues`; with a coating it has none, because the row's source, SEAI
        DEAP Table 2.28, gives none. Without an expert U-value such a window takes the uncoated row as
        a stand-in (for a wood or PVC-U frame an upper bound, since a coating only lowers the U-value;
        the frame selects no row yet, hisim-hxaj), and the coating's line,
        approximated, says so. Example: ``glazing_panes: 1`` writes the window U-value 4.8 W/(m2K),
        approximated, with or without a coating; a stated ``u_value_in_watt_per_m2_per_kelvin`` wins.
        """
        if context.stage_zero:
            cls._building_opening(context, ThermalElement.WINDOW)
            return
        panes = int(context.option("glazing_panes"))
        coating = bool(context.option("low_emissivity_coating"))
        in_words = "1 pane" if panes == 1 else f"{panes} panes"
        context.effects.set("building.window.glazing_panes", panes)
        context.effects.set("building.window.frame_material", context.option("frame_material"))
        context.effects.set("building.window.low_emissivity_coating", coating)
        context.record("glazing_panes", ReportStatus.USED)
        context.defer(f"{context.measure.id}.frame_material", context.option("frame_material"), "frame_material")
        expert = context.option("u_value_in_watt_per_m2_per_kelvin")
        if isinstance(expert, (int, float)) and not isinstance(expert, bool):
            context.effects.set(HousePaths.u_value(ThermalElement.WINDOW), float(expert))
            context.record("u_value_in_watt_per_m2_per_kelvin", ReportStatus.USED)
            context.record("low_emissivity_coating", ReportStatus.USED)
        else:
            if (panes, coating) in OpeningUValues.WINDOW:
                value = OpeningUValues.window(panes, coating)
                note = (
                    f"with {in_words} it selects the whole-window U-value {value:g} W/(m2K) from the "
                    "translator's table; no expert u_value_in_watt_per_m2_per_kelvin was given"
                )
            else:
                value = OpeningUValues.window(panes, False)
                note = cls.COATED_SINGLE_PANE_NOTE.format(value=value)
            context.effects.set(HousePaths.u_value(ThermalElement.WINDOW), value)
            context.record("low_emissivity_coating", ReportStatus.APPROXIMATED, note)
            context.line.status = ReportStatus.worst_of(context.line.status, ReportStatus.APPROXIMATED)
        context.target("Building.config.window_u_value_in_watt_per_m2_per_kelvin")

    @classmethod
    def external_doors(cls, context: MeasureContext) -> None:
        """Replace the door: panes, frame, and the U-value the panes imply.

        Every pane count the catalogue offers has a row in :class:`OpeningUValues`, the single-glazed
        door (``glazing_panes`` 1, a value of contract ``12da9bb``) included. Example:
        ``glazing_panes: 1`` writes the door U-value 4.8 W/(m2K), approximated.
        """
        if context.stage_zero:
            cls._building_opening(context, ThermalElement.DOOR)
            return
        panes = int(context.option("glazing_panes"))
        context.effects.set("building.door.glazing_panes", panes)
        context.effects.set("building.door.frame_material", context.option("frame_material"))
        context.record("glazing_panes", ReportStatus.USED)
        context.defer(f"{context.measure.id}.frame_material", context.option("frame_material"), "frame_material")
        expert = context.option("u_value_in_watt_per_m2_per_kelvin")
        if isinstance(expert, (int, float)) and not isinstance(expert, bool):
            context.effects.set(HousePaths.u_value(ThermalElement.DOOR), float(expert))
            context.record("u_value_in_watt_per_m2_per_kelvin", ReportStatus.USED)
        else:
            value = OpeningUValues.door(panes)
            context.effects.set(HousePaths.u_value(ThermalElement.DOOR), value)
            context.line.status = ReportStatus.worst_of(context.line.status, ReportStatus.APPROXIMATED)
            context.line.note = (
                f"no expert U-value was given, so the whole-door U-value of a {panes}-pane door, "
                f"{value:g} W/(m2K), comes from the translator's table"
            )
        context.target("Building.config.door_u_value_in_watt_per_m2_per_kelvin")

    @classmethod
    def _building_opening(cls, context: MeasureContext, element: ThermalElement) -> None:
        """Write the building's own windows or doors: every option it states, as stated, and nothing else.

        Without a stated U-value the element keeps the TABULA row's, which the translator reports
        ``defaulted`` (§3.3.6): the translator's table of new windows applies to a plan only.
        Example: ``windows: {glazing_panes: 2, u_value_in_watt_per_m2_per_kelvin: 3.7}`` writes
        ``building.window.glazing_panes: 2`` and ``building.window.u_value_in_watt_per_m2_per_kelvin: 3.7``.
        """
        for name in cls.STAGE_ZERO_OPENING:
            value = context.option(name)
            if value is not None:
                context.effects.set(f"{HousePaths.element(element)}.{name}", value)

    #: The prefix the ``window_shading`` types share that sit outside the glass, which is what the
    #: house block's ``building.window.outside_shading`` states.
    OUTSIDE_SHADING_PREFIX: ClassVar[str] = "outside_"

    @classmethod
    def window_shading(cls, context: MeasureContext) -> None:
        """Fit shading to the windows; ``Building`` has no shading parameter.

        It replaces the former ``outside_shading`` measure (contract ``12da9bb``). A shading type
        outside the glass sets ``building.window.outside_shading`` as that measure did; one inside
        it, or no type, writes nothing, because the house block has no word for it. Example:
        ``type_of_system: outside_manual_exterior`` writes ``outside_shading: true``.
        """
        shading = context.option("type_of_system")
        if isinstance(shading, str) and shading.startswith(cls.OUTSIDE_SHADING_PREFIX):
            context.effects.set("building.window.outside_shading", True)

    @classmethod
    def not_modelled(cls, context: MeasureContext) -> None:
        """Apply a measure HiSim has no model for: write nothing, and leave every option to the list.

        The measures that describe something no request field and no HiSim parameter holds -- the
        assessments and surveys, a chimney removed, a dehumidifier, the household's cars -- are
        listed in ``not_implemented_yet.yaml`` at measure level, which is what their report line says.
        """
        del context

    @classmethod
    def window_thermal_covers(cls, context: MeasureContext) -> None:
        """Fit removable night covers to the windows; ``Building`` has no parameter for them."""
        context.effects.set("building.window.thermocover", True)

    # ------------------------------------------------------------------ ventilation and shallow

    @classmethod
    def ventilation_system(cls, context: MeasureContext) -> None:
        """Install a ventilation system; HiSim reads the air-change rate from the TABULA row.

        A type the house block has no word for (``intermittent_extract_ventilation``,
        ``passive_stack_ventilation``, contract ``12da9bb``) is not written; the measure is listed.
        """
        ventilation = context.option("type_of_system")
        if ventilation in {member.value for member in VentilationType}:
            context.effects.set("ventilation.type_of_system", ventilation)
        context.defer(f"{context.measure.id}.type_of_system", ventilation, "type_of_system")

    @classmethod
    def shallow_air_tightness_measures(cls, context: MeasureContext) -> None:
        """Seal the envelope professionally; ``Building`` has no infiltration parameter."""
        context.effects.set("ventilation.air_tightness", "professionally_sealed")

    @classmethod
    def diy_sealing_of_air_leaks(cls, context: MeasureContext) -> None:
        """Seal the obvious draughts; ``Building`` has no infiltration parameter."""
        context.effects.set("ventilation.air_tightness", "diy_sealed")

    @classmethod
    def hot_water_tank_and_pipe_insulation(cls, context: MeasureContext) -> None:
        """Insulate the hot-water tank and its pipes; the tank's loss coefficient is halved."""
        context.effects.set("hot_water.tank_and_pipe_insulated", True)
        context.line.status = ReportStatus.APPROXIMATED
        context.line.note = (
            "the storage's heat transfer coefficient is halved; the pipe losses have no HiSim "
            "parameter and are not modelled"
        )
        context.target(
            "DHWStorage.config.heat_transfer_coefficient_in_watt_per_m2_per_kelvin"
        )

    # ------------------------------------------------------------------ heating

    #: The ``heating_system`` values the house block has no word for, each with the generator the
    #: house is written with in its place. ``electric_storage_heater`` (contract ``12da9bb``) turns
    #: electricity into heat at the point of use as direct electric heating does; its off-peak
    #: charging and its tariff are the difference, and the list says so on the value's line.
    #: ``micro_chp`` has no stand-in and is refused (``SemanticChecks.UNSUPPORTED_GENERATORS``).
    GENERATOR_STAND_INS: ClassVar[Dict[str, str]] = {"electric_storage_heater": "electric_heating"}

    @classmethod
    def heating_system(cls, context: MeasureContext) -> None:
        """Replace the heat generator, and drop the facts that described the old one.

        The generator is written verbatim, or as its stand-in of :attr:`GENERATOR_STAND_INS`:
        ``electric_storage_heater`` writes ``heating.type_of_system: electric_heating``. The
        building's own generator keeps its year and its ratings (:attr:`STAGE_ZERO_HEATING`), which
        the translator reports. A planned one drops what described the generator it replaces, then
        writes the ratings the new generator takes and reports each as :meth:`GeneratorRatings.line`
        says; a rating no generator of its kind takes is deferred to the list and not written. For example,
        a planned ``air_source_heat_pump`` with ``power_w55_in_watt: 8000`` writes
        ``heating.power_w55_in_watt: 8000``, reported ``approximated``.
        """
        generator = context.option("type_of_system")
        context.effects.set("heating.type_of_system", cls.GENERATOR_STAND_INS.get(generator, generator))
        context.record("type_of_system", ReportStatus.USED)
        context.target("the base file selected by heating.type_of_system")
        if context.stage_zero:
            for name, path in cls.STAGE_ZERO_HEATING.items():
                if context.option(name) is not None:
                    context.effects.set(path, context.option(name))
            return
        removed = [path for path in cls.SUPERSEDED_BY_NEW_GENERATOR if context.effects.remove(path)]
        if removed:
            context.line.note = (
                "removed the house's " + ", ".join(path for path in removed)
                + ": they described the generator this measure replaces"
            )
        cls._planned_ratings(context, HeatGenerator(context.effects.read("heating.type_of_system")))

    @classmethod
    def _planned_ratings(cls, context: MeasureContext, generator: HeatGenerator) -> None:
        """Write the ratings a planned generator takes and record each option's line; defer the rest to the list.

        A rating the new generator does not take (:meth:`GeneratorRatings.line` gives ``None``) is not
        written to the house, so nothing downstream reads it as the new generator's: a planned heat
        pump's ``power_in_watt`` leaves ``heating.power_in_watt`` unset. The translator completes each
        recorded line with the house's numbers once the twin is written.
        """
        for option, name in GeneratorRatings.HOUSE_FIELDS.items():
            value = context.option(option)
            if value is None:
                continue
            line = GeneratorRatings.line(option, generator, value)
            if line is None:
                context.defer(f"{context.measure.id}.{option}", value, option)
                continue
            context.effects.set(f"{HousePaths.HEATING}.{name}", value)
            context.record(option, line.status, line.note)
            if line.target is not None:
                context.target(line.target)

    @classmethod
    def heat_distribution_system(cls, context: MeasureContext) -> None:
        """Replace the emitters, which is what the heat distribution controller is told.

        ``warm_air_heating`` (contract ``12da9bb``) has no HiSim emitter and no word in the house
        model: a plan's is written as new emitters of the type the house has, which is what the cost
        engine buys for any emitter measure, and the list narrows the value's line to
        ``not_implemented_yet`` with that sentence; a building's is refused by the request checks.
        The building's ``design_flow_temperature_in_celsius`` describes how its circuit is run and
        is kept as the generator's flow temperature, v1's ``heating.flow_temperature_in_celsius``.
        """
        emitter = emitter_type_written_by_plan(
            context.option("type_of_system"), context.effects.read(HousePaths.EMITTER_TYPE)
        )
        context.effects.set(HousePaths.EMITTER_TYPE, emitter)
        context.record("type_of_system", ReportStatus.USED)
        context.target("HeatDistributionController.config.heating_system")
        flow = context.option("design_flow_temperature_in_celsius")
        if context.stage_zero and flow is not None:
            context.effects.set("heating.flow_temperature_in_celsius", flow)

    @classmethod
    def air_conditioners(cls, context: MeasureContext) -> None:
        """Install air conditioning; the measure is listed, and nothing is written.

        The rating points (contract ``12da9bb``) would size the unit by the cooling capacity nearest
        35 °C (§3.3.6); no twin has an air-conditioner group yet, so the whole measure is
        ``not_implemented_yet``, on the building and in a plan.
        """
        del context

    #: ``hot_water_system.type_of_system`` (contract ``12da9bb``) -> the ``hot_water.supply`` of the
    #: house model that states the same thing, v1's three-way supply (calculation-request.md
    #: §3.3.6): the two systems the space-heating
    #: generator heats are ``together_with_heating_system``, the three heat pump water heaters a
    #: ``separate_heat_pump``, the electric storage water heater ``separate_direct_electric``. The
    #: other six -- gas and oil storage, electric, gas and LPG instantaneous, district heating -- have
    #: no supply value and are not written; the list carries each of them.
    HOT_WATER_SUPPLY_BY_TYPE: ClassVar[Dict[str, HotWaterSupply]] = {
        "from_space_heating_combi": HotWaterSupply.TOGETHER_WITH_HEATING_SYSTEM,
        "from_space_heating_cylinder": HotWaterSupply.TOGETHER_WITH_HEATING_SYSTEM,
        "outdoor_air_heat_pump_water_heater": HotWaterSupply.SEPARATE_HEAT_PUMP,
        "indoor_air_heat_pump_water_heater": HotWaterSupply.SEPARATE_HEAT_PUMP,
        "exhaust_air_heat_pump_water_heater": HotWaterSupply.SEPARATE_HEAT_PUMP,
        "electric_storage_water_heater": HotWaterSupply.SEPARATE_DIRECT_ELECTRIC,
    }

    @classmethod
    def hot_water_system(cls, context: MeasureContext) -> None:
        """Change how domestic hot water is made.

        The type is written as the house block's supply (:attr:`HOT_WATER_SUPPLY_BY_TYPE`):
        ``outdoor_air_heat_pump_water_heater`` writes ``hot_water.supply: separate_heat_pump``.
        Every twin makes the hot water on its generator, so no value selects anything; the values
        the translator has no component for are narrowed to the list's entries afterwards. A type
        with no supply value, e.g. ``gas_storage_water_heater``, is deferred to the list by itself
        and names no target: it removes the house's old ``hot_water.supply``, which described the
        system the measure replaces. The building's store volume is kept as the hot-water storage's
        (v1's ``hot_water.volume_heating_water_storage_in_liter``); a plan's is listed.
        """
        system = context.option("type_of_system")
        volume = context.option("storage_volume_in_liter")
        if context.stage_zero and volume is not None:
            context.effects.set("hot_water.volume_heating_water_storage_in_liter", volume)
        supply = cls.HOT_WATER_SUPPLY_BY_TYPE.get(system)
        if supply is None:
            context.defer(f"{context.measure.id}.type_of_system={system}", system, "type_of_system")
            if context.effects.remove(HousePaths.HOT_WATER_SUPPLY):
                context.line.note = (
                    f"removed the house's {HousePaths.HOT_WATER_SUPPLY}: it described the hot-water system this measure replaces"
                )
            context.declare_no_target()
            return
        context.effects.set(HousePaths.HOT_WATER_SUPPLY, supply.value)
        note = (
            SelectsNothing.HOT_WATER_COMBI
            if system == "from_space_heating_combi"
            else SelectsNothing.hot_water_supply(supply.value)
        )
        context.record("type_of_system", ReportStatus.APPROXIMATED, note)
        context.target("the generator's with_domestic_hot_water_preparation")

    @classmethod
    def temperature_control_system(cls, context: MeasureContext) -> None:
        """Install a heating control; the recorded base files have no night-setback group.

        A type the house block has no word for (``energy_management_system``, contract
        ``12da9bb``) is not written; the measure is listed either way.
        """
        control = context.option("type_of_system")
        if control in {member.value for member in TemperatureControl}:
            context.effects.set("temperature_control.type_of_system", control)
        context.defer(f"{context.measure.id}.type_of_system", control, "type_of_system")

    # ------------------------------------------------------------------ appliances and renewables

    @classmethod
    def white_appliances(cls, context: MeasureContext) -> None:
        """Replace the large appliances; the precomputed profile has a fixed intensity."""
        context.effects.set("appliances.white_appliances", "new_efficient")

    #: The fields of a PV face record the house model takes: the power is summed, and the largest record
    #: that names a face orients the system; the building's oldest year dates the asset.
    PV_RECORD_FIELDS: ClassVar[Tuple[str, ...]] = ("power_in_watt", "azimuth_in_degree", "tilt_in_degree")

    #: The note on ``faces`` when several records become one PV system (§3.3.6, until the twins carry
    #: one ``PVSystem`` per face, bead hisim-pv-system-per-array-3e71); ``faces`` names each record's face.
    FACES_SUMMED_NOTE: ClassVar[str] = (
        "{count} face records ({faces}) are simulated as one PV system of their summed power, {power}, oriented as the "
        "largest record that names a face; one PVSystem per face is not implemented yet"
    )

    #: The note on ``faces`` when the one record names no face: the orientation is the default one.
    UNKNOWN_FACE_NOTE: ClassVar[str] = (
        "the record names no face, so the PV system is simulated facing due south at the tilt of the roof's shape"
    )

    #: The record fields that decide between face records of equal size, compared in this order
    #: (:meth:`largest_record_index`).
    RECORD_TIE_BREAK_FIELDS: ClassVar[Tuple[str, ...]] = ("azimuth_in_degree", "tilt_in_degree", "installation_year")

    @classmethod
    def photovoltaic_system(cls, context: MeasureContext) -> None:
        """Write the photovoltaic installation the occurrence describes, replacing any existing one.

        The records of ``faces`` are the whole installation (contract ``a2dc2f4``): their summed power
        pins the PV system, and the largest record that names a face orients it (owner decision of
        2026-12-14) -- for one record on a face, exactly that face's modules. A record that names no
        face (an installation known only by its kWp) joins the sum and orients nothing; alone, it
        leaves the orientation to the translator's default, due south at the roof's tilt. A building's
        occurrence without records (``{}``) leaves the power to HiSim's roof-area law. A record's
        share of its face, remaining performance and condition have no target, nor has the face's
        shading; the building's oldest record year dates the asset.
        Example: ``faces: [{azimuth_in_degree: 180, tilt_in_degree: 35, used_area_in_percent: 60, power_in_watt: 4000}]``
        writes ``pv_system: {power_in_watt: 4000, azimuth: 180, tilt: 35}``.
        """
        records = [record for record in (context.option("faces") or []) if isinstance(record, Mapping)]
        block = cls._pv_faces(context, records) if records else {}
        context.effects.replace_block(HousePaths.PV_SYSTEM, block)
        context.target("PVSystem.config.power_in_watt")
        if records:
            context.target("PVSystem.config.azimuth", "PVSystem.config.tilt")

    @classmethod
    def power_of(cls, record: Mapping[str, Any]) -> float:
        """Return the ``power_in_watt`` one face record states, 0 when it states none.

        Example: ``power_of({"power_in_watt": 2500})`` is 2500.0, ``power_of({"tilt_in_degree": 30})`` is 0.0.
        """
        power = record.get("power_in_watt")
        return float(cast(float, power)) if _is_number(power) else 0.0

    @classmethod
    def largest_record_index(cls, records: Sequence[Any], size: Optional[Callable[[Mapping[str, Any]], float]] = None) -> int:
        """Return the position of the largest face record: the one that orients the summed system.

        That is the record with the largest *size* -- its power (:meth:`power_of`) unless another
        measure of size is given, such as a collector record's area. Among records of equal size it is
        the one with the smallest azimuth, then the smallest tilt, then the earliest installation year;
        a record that does not state one of these values comes after every record that does. An entry
        that is not a mapping counts as a record stating nothing.
        Example: ``[{power_in_watt: 4000, azimuth_in_degree: 270}, {power_in_watt: 4000,
        azimuth_in_degree: 90}]`` gives 1, the east-facing record; listed the other way round, it gives 0,
        the same record.
        The contract declares ``faces`` unordered, so the choice must not depend on the order of the
        list: the same records in another order are the same home inventory and give the same system.

        Args:
            records: The face records, at least one.
            size: How large one record is; :meth:`power_of` when omitted.

        Returns:
            The index of the largest record in ``records``.

        Raises:
            ValueError: When ``records`` is empty.
        """
        measure = size if size is not None else cls.power_of

        def rank(index: int) -> Tuple[Any, ...]:
            """Return the sort key of the record at ``index``: the smallest key is the largest record."""
            record = records[index] if isinstance(records[index], Mapping) else {}
            stated = [record.get(name) for name in cls.RECORD_TIE_BREAK_FIELDS]
            return (-measure(record), *((0, float(cast(float, value))) if _is_number(value) else (1, 0.0) for value in stated))

        return min(range(len(records)), key=rank)

    @classmethod
    def orienting_record(
        cls, records: Sequence[Mapping[str, Any]], size: Optional[Callable[[Mapping[str, Any]], float]] = None
    ) -> Optional[int]:
        """Return the position of the record that orients the summed system, or ``None`` when no record names a face.

        It is the largest (:meth:`largest_record_index`) of the records that name a face: a record
        whose face is unknown joins the sum and never orients it (owner decision of 2026-12-14), even
        when it is the largest. Example: ``[{power_in_watt: 5000}, {azimuth_in_degree: 90,
        tilt_in_degree: 30, power_in_watt: 2000}]`` gives 1.
        """
        named = [index for index, record in enumerate(records) if FaceRecords.face_of(record) is not None]
        if not named:
            return None
        return named[cls.largest_record_index([records[index] for index in named], size)]

    @classmethod
    def describe_face(cls, record: Mapping[str, Any]) -> str:
        """Return how a note names the face of one record: ``azimuth 180°, tilt 30°``, or ``no face named``."""
        named = FaceRecords.face_of(record)
        return "no face named" if named is None else f"azimuth {named[0]:g}°, tilt {named[1]:g}°"

    @classmethod
    def _pv_faces(cls, context: MeasureContext, records: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        """Return the house model's PV system for the records of ``faces``, recording the option's line.

        Args:
            context: The occurrence's context.
            records: The records, each a mapping of the catalogue's record fields, at least one.

        Returns:
            ``power_in_watt`` (the records' summed power; every record states one, which
            :meth:`hisim.renovisor.request.SemanticChecks._record_powers` enforces), ``azimuth`` and
            ``tilt`` (of the record :meth:`orienting_record` picks, where one names a face) and, for the
            building, ``installation_year``.
        """
        block: Dict[str, Any] = {"power_in_watt": float(sum(cls.power_of(record) for record in records))}
        orienting = cls.orienting_record(records)
        if orienting is not None:
            block["azimuth"] = records[orienting]["azimuth_in_degree"]
            block["tilt"] = records[orienting]["tilt_in_degree"]
        years = [record["installation_year"] for record in records if _is_number(record.get("installation_year"))]
        if context.stage_zero and years:
            block["installation_year"] = min(years)
        if len(records) > 1:
            faces = ", ".join(cls.describe_face(record) for record in records)
            power = f"{block['power_in_watt']:g} W"
            context.record("faces", ReportStatus.APPROXIMATED, cls.FACES_SUMMED_NOTE.format(count=len(records), faces=faces, power=power))
        elif orienting is None:
            context.record("faces", ReportStatus.DEFAULTED, cls.UNKNOWN_FACE_NOTE)
        else:
            context.record("faces", ReportStatus.USED)
        cls._defer_record_fields(context, records, cls.PV_RECORD_FIELDS)
        return block

    @classmethod
    def _defer_record_fields(cls, context: MeasureContext, records: Sequence[Mapping[str, Any]], read: Tuple[str, ...]) -> None:
        """Defer every face-record field the translator does not read to the list, one item per field name.

        The building's records keep their year, which dates the asset, so a stage-0 ``installation_year``
        is read rather than deferred.
        """
        unread = sorted(
            {str(name) for record in records for name in record if name not in read}
            - ({"installation_year"} if context.stage_zero else set())
        )
        for name in unread:
            values = [record[name] for record in records if name in record]
            context.defer(f"{context.measure.id}.faces.{name}", values[0], f"faces.{name}")

    #: The ``battery`` keys the measure writes: the request schema's own capacity field (HiSim's
    #: config field verbatim), a power the schema's house block does not offer yet, and the
    #: days-to-cover sizing the schema does offer, for a measure that states neither number.
    BATTERY_CAPACITY_KEY: ClassVar[str] = "custom_battery_capacity_generic_in_kilowatt_hour"
    BATTERY_POWER_KEY: ClassVar[str] = "power_in_watt"
    BATTERY_DAYS_KEY: ClassVar[str] = "days_to_cover"
    #: The ``battery`` key of the state of health, which the translator applies to the rated capacity.
    BATTERY_HEALTH_KEY: ClassVar[str] = "state_of_health_in_percent"

    @classmethod
    def battery_system(cls, context: MeasureContext) -> None:
        """Install a battery of a stated capacity and power, replacing any existing one.

        Since contract 882a8c1 the measure states the battery itself, ``capacity_in_kwh`` and
        ``power_in_watt``; the frontend converts its days-to-cover question into them. An absent
        power follows the catalogue's rule, 0.5 C of the capacity, which the translator applies;
        an absent capacity is read back from a stated power by the same rule; a measure stating
        neither is sized as the frontend would size it, one day of the simulated household's
        electricity (:attr:`BatteryLaw.DAYS_TO_COVER_WHEN_UNSIZED`), and is ``approximated``.
        A stated ``state_of_health_in_percent`` goes into the block beside the rated capacity; the
        translator writes the usable capacity, rated capacity times the share (``translate._usable_capacity``),
        and the cost engine prices the rated one (``EconomicContextBuilder._purchased_sizes``).
        """
        rate = BatteryLaw.INVERTER_WATT_PER_KILOWATT_HOUR
        capacity = context.option("capacity_in_kwh")
        power = context.option("power_in_watt")
        block: Dict[str, Any] = {}
        if _is_number(capacity):
            block[cls.BATTERY_CAPACITY_KEY] = float(capacity)
            context.record("capacity_in_kwh", ReportStatus.USED)
        elif _is_number(power):
            block[cls.BATTERY_CAPACITY_KEY] = float(power) / rate
            context.record(
                "capacity_in_kwh",
                ReportStatus.DEFAULTED,
                f"absent from the request; the stated {float(power):g} W at the catalogue's 0.5 C "
                f"({rate:g} W per kWh) is {float(power) / rate:.4g} kWh",
            )
        else:
            days = BatteryLaw.DAYS_TO_COVER_WHEN_UNSIZED
            block[cls.BATTERY_DAYS_KEY] = days
            context.record(
                "capacity_in_kwh",
                ReportStatus.DEFAULTED,
                f"absent from the request, and so is power_in_watt; sized as the frontend sizes a "
                f"battery, {days} day(s) of the household electricity this run simulates",
            )
            context.line.status = ReportStatus.APPROXIMATED
            context.line.note = (
                "the request states no capacity, so the translator sizes the battery from the "
                "precomputed CHR01 profile the run itself uses; the formula and its numbers are in "
                "the field's note"
            )
        if context.stage_zero and _is_number(context.option("installation_year")):
            block["installation_year"] = context.option("installation_year")
        health = context.option(cls.BATTERY_HEALTH_KEY)
        if _is_number(health):
            block[cls.BATTERY_HEALTH_KEY] = float(health)
            context.record(cls.BATTERY_HEALTH_KEY, ReportStatus.USED, cls.HEALTH_NOTE)
        if _is_number(power):
            block[cls.BATTERY_POWER_KEY] = float(power)
            context.record("power_in_watt", ReportStatus.USED)
        else:
            context.record(
                "power_in_watt",
                ReportStatus.DEFAULTED,
                f"absent from the request; the catalogue's rule, 0.5 C of the capacity ({rate:g} W per "
                "kWh), which is also HiSim's battery's own",
            )
        context.effects.replace_block(HousePaths.BATTERY, block)
        context.target(
            "Battery.config.custom_battery_capacity_generic_in_kilowatt_hour",
            "Battery.config.custom_pv_inverter_power_generic_in_watt",
        )

    #: The note of a stated ``state_of_health_in_percent``: what it scales, and what it leaves alone.
    HEALTH_NOTE: ClassVar[str] = (
        "the usable capacity is the rated capacity times this share, as the catalogue defines the state of health; "
        "the charging and discharging power stays that of the rated battery, and the cost engine prices the rated "
        "capacity, the size bought"
    )

    #: The fields of a collector face record the house model takes: the share of the face's area sizes
    #: the collector, and the largest record that names a face orients it.
    COLLECTOR_RECORD_FIELDS: ClassVar[Tuple[str, ...]] = ("used_area_in_percent", "azimuth_in_degree", "tilt_in_degree")

    #: The house fields the collector's records write, which are also the ``SolarThermalSystem``
    #: config fields the translator writes them into. The catalogue states the orientation in degrees
    #: clockwise from north, 180 being south, which is the component's own convention.
    COLLECTOR_KEYS: ClassVar[Tuple[str, ...]] = ("area_m2", "azimuth", "tilt")

    @classmethod
    def solar_thermal_system(cls, context: MeasureContext) -> None:
        """Install a solar thermal collector, keeping whatever the house said about it and the measure leaves out.

        The records of ``faces`` are the whole collector field (contract ``a2dc2f4``). A record that names
        a face and states its share of it gives that share of the face's ``area_in_m2`` (the face the
        building's ``roof.faces`` lists, :class:`hisim.renovisor.request.FaceRecords`); the collector's
        area is the sum over the records that give one, and the largest of them that names a face
        orients it (:meth:`collector_faces`). A planned collector without records keeps the building's
        area and orientation; where nobody states them the twin's law sizes the area and the translator
        faces the collector south at the roof's tilt. A record's rated thermal power has no target: the
        twin's flat-plate collector is sized by area. Example: ``faces: [{azimuth_in_degree: 135,
        tilt_in_degree: 30, used_area_in_percent: 20}]`` on a face of 30 m² writes ``solar_thermal_system:
        {area_m2: 6, azimuth: 135, tilt: 30}``. A planned collector's unset ``supplies`` is the catalogue's
        ``default``, ``dhw_only`` ("Unset, it is read as dhw_only", contract ``12da9bb``): it is written as
        such and reported ``defaulted``. The building's collector without one keeps none, and the
        translator reports what the twin wires.
        """
        existing = context.effects.read(HousePaths.SOLAR_THERMAL)
        block: Dict[str, Any] = dict(existing) if isinstance(existing, Mapping) else {}
        supplies = context.option("supplies")
        if supplies is not None:
            block["supplies"] = supplies
            # dhw_only is what every solar-thermal twin wires; dhw_and_space_heating is on the list.
            context.record("supplies", ReportStatus.APPROXIMATED, SelectsNothing.SOLAR_THERMAL_DHW_ONLY)
        elif not context.stage_zero:
            block["supplies"] = SolarThermalSupplies.DHW_ONLY.value
            context.record("supplies", ReportStatus.DEFAULTED, cls.SOLAR_THERMAL_DEFAULT_NOTE.format(default=block["supplies"]))
        records = [record for record in (context.option("faces") or []) if isinstance(record, Mapping)]
        if records:
            for key in cls.COLLECTOR_KEYS:
                block.pop(key, None)
            faces = context.effects.read(HousePaths.ROOF_FACES)
            written, status, note = cls.collector_faces(records, faces if isinstance(faces, list) else [])
            block.update(written)
            context.record("faces", status, note)
            context.target(*(f"SolarThermalSystem.config.{key}" for key in written))
            if context.stage_zero:
                years = [record["installation_year"] for record in records if _is_number(record.get("installation_year"))]
                if years:
                    block["installation_year"] = min(years)
            cls._defer_record_fields(context, records, cls.COLLECTOR_RECORD_FIELDS)
        context.effects.replace_block(HousePaths.SOLAR_THERMAL, block)
        context.target("groups.solar_thermal.enabled")

    @classmethod
    def record_area_in_m2(cls, record: Mapping[str, Any], faces: Sequence[Mapping[str, Any]]) -> Optional[float]:
        """Return the area one collector record covers: its share of the face it names, or ``None`` when that is unknown.

        Example: ``{azimuth_in_degree: 180, tilt_in_degree: 30, used_area_in_percent: 20}`` on the face
        ``{azimuth_in_degree: 180, tilt_in_degree: 30, area_in_m2: 30}`` covers 6.0 m². A record that names
        no face, states no share, or names a face whose area is not stated gives ``None``.
        """
        share = record.get(FaceRecords.SHARE)
        found = FaceRecords.find(faces, record)
        if not _is_number(share) or found is None:
            return None
        area = faces[found].get(FaceRecords.FACE_AREA)
        return _as_float(cast(float, share)) / 100.0 * _as_float(cast(float, area)) if _is_number(area) else None

    @classmethod
    def collector_faces(
        cls, records: Sequence[Mapping[str, Any]], faces: Sequence[Mapping[str, Any]]
    ) -> Tuple[Dict[str, Any], ReportStatus, Optional[str]]:
        """Return the collector a set of face records describes, with the status and note of the ``faces`` line.

        The area is the sum of the areas the records give (:meth:`record_area_in_m2`); when none gives
        one it is left to the twin's sizing law. The record that orients the collector is the largest
        by area of those naming a face (:meth:`orienting_record`); when none names a face the
        translator's default orientation stands. The line is ``used`` for one record that gives its area
        and names its face, ``approximated`` when several records are summed or a record's area is
        unknown beside others that give one, ``defaulted`` when the area or the orientation is left to
        a default entirely.
        Example: one record on a 30 m² face at 20 % gives ``({"area_m2": 6.0, "azimuth": 180, "tilt": 30}, used, None)``.

        Args:
            records: The occurrence's face records, at least one.
            faces: The building's ``roof.faces``.

        Returns:
            The house fields to write (any of :attr:`COLLECTOR_KEYS`), the line's status and its note.
        """
        areas = [cls.record_area_in_m2(record, faces) for record in records]
        written: Dict[str, Any] = {}
        if any(area is not None for area in areas):
            written["area_m2"] = round(sum(area for area in areas if area is not None), 4)
        orienting = cls.orienting_record(records, lambda record: cls.record_area_in_m2(record, faces) or 0.0)
        if orienting is not None:
            written["azimuth"] = records[orienting]["azimuth_in_degree"]
            written["tilt"] = records[orienting]["tilt_in_degree"]
        notes: List[str] = []
        status = ReportStatus.USED
        unknown = [cls.describe_face(record) for record, area in zip(records, areas) if area is None]
        if "area_m2" not in written:
            status = ReportStatus.DEFAULTED
            notes.append(cls.COLLECTOR_AREA_UNKNOWN_NOTE)
        elif unknown:
            status = ReportStatus.APPROXIMATED
            notes.append(cls.COLLECTOR_AREA_PARTIAL_NOTE.format(records="; ".join(unknown)))
        if len(records) > 1:
            status = ReportStatus.worst_of(status, ReportStatus.APPROXIMATED)
            notes.append(cls.COLLECTOR_SUMMED_NOTE.format(count=len(records), faces="; ".join(cls.describe_face(record) for record in records)))
        if orienting is None:
            status = ReportStatus.worst_of(status, ReportStatus.DEFAULTED)
            notes.append(cls.COLLECTOR_UNKNOWN_FACE_NOTE)
        return written, status, "; ".join(notes) if notes else None

    #: The notes of the collector's ``faces`` line (:meth:`collector_faces`).
    COLLECTOR_AREA_UNKNOWN_NOTE: ClassVar[str] = (
        "no record states a share of a face whose area the roof states, so the twin's law sizes the collector area"
    )
    COLLECTOR_AREA_PARTIAL_NOTE: ClassVar[str] = (
        "the collector area sums the records whose share of a face with a stated area gives one; the records without "
        "one ({records}) add no area"
    )
    COLLECTOR_SUMMED_NOTE: ClassVar[str] = (
        "{count} face records ({faces}) are simulated as one collector of their summed area, oriented as the largest "
        "record that names a face; one collector per face is not implemented yet"
    )
    COLLECTOR_UNKNOWN_FACE_NOTE: ClassVar[str] = (
        "no record names a face, so the collector is simulated facing due south at the tilt of the roof's shape"
    )

    #: The note of a collector whose ``supplies`` the request leaves unset.
    SOLAR_THERMAL_DEFAULT_NOTE: ClassVar[str] = (
        "absent from the request; the catalogue reads an unset supplies as {default}, which is what every "
        "solar-thermal twin wires: the collector feeds the hot-water storage only"
    )

    # ------------------------------------------------------------------ behaviour

    @classmethod
    def temperature_setpoints(cls, context: MeasureContext) -> None:
        """Change the heating setpoint on the house's room thermostat.

        The cooling setpoint the measure may state as well (contract ``12da9bb``) has no target and
        is deferred to the list. A plan that leaves the heating setpoint unset keeps it in place, as
        the catalogue says: nothing is written, no target is named, and the option is reported
        ``defaulted`` with the setpoint the house keeps. The building's occurrence may leave it out
        as well: the ``RoomThermostat``'s own then stands, which the translator reports ``defaulted``.
        """
        _measure_id, option = SemanticChecks.ROOM_TEMPERATURE_MEASURE
        setpoint = context.option(option)
        if setpoint is None and not context.stage_zero:
            kept_in_celsius = context.effects.read(HousePaths.SET_HEATING_TEMPERATURE)
            note = cls.SETPOINT_KEPT_NOTE.format(kept=kept_in_celsius) if kept_in_celsius is not None else cls.SETPOINT_UNSTATED_NOTE
            context.record(option, ReportStatus.DEFAULTED, note)
            context.declare_no_target()
            return
        if setpoint is not None:
            context.effects.set(HousePaths.SET_HEATING_TEMPERATURE, setpoint)
            context.record(option, ReportStatus.USED)
        context.target("RoomThermostat.config.set_heating_temperature_in_celsius")

    #: The note of a ``temperature_setpoints`` entry that leaves the heating setpoint unset.
    SETPOINT_KEPT_NOTE: ClassVar[str] = (
        "absent from the request; a plan that leaves it unset keeps the heating setpoint in place, "
        "the house's {kept} °C"
    )

    #: The note of a ``temperature_setpoints`` entry that leaves the heating setpoint unset on a
    #: building that states none either.
    SETPOINT_UNSTATED_NOTE: ClassVar[str] = (
        "absent from the request; a plan that leaves it unset keeps the heating setpoint in place, and the "
        "building states none, so the thermostat's own stands"
    )

    @classmethod
    def optimize_behaviour_for_self_consumption_of_pv(cls, context: MeasureContext) -> None:
        """Shift the household's loads into the sunshine; the twins have no EMS without a battery."""
        context.effects.set("occupancy.pv_self_consumption_optimised", True)

    #: The measures HiSim has no model for: :meth:`not_modelled` applies each. ``vehicles`` (contract
    #: ``7df3b02``, every car of the household) is one of them: a car needs a driving profile the
    #: image cannot compute.
    NOT_MODELLED: ClassVar[Tuple[str, ...]] = (
        "external_foundation_insulation",
        "facade_surface",
        "roof_covering",
        "chimney_removal",
        "dehumidifier",
        "hydraulic_balancing",
        "radiator_reflector_panels",
        "low_energy_lighting",
        "consumer_unit",
        "other_electricity_generation",
        "vehicles",
        "hygrothermal_assessment",
        "ventilation_concept",
        "wooden_beam_end_survey",
        "airtightness_test",
        "overheating_risk_assessment",
        "electrical_grid_capacity_check",
    )

    #: catalogue id -> the function that applies it, for every measure that is not insulation.
    BY_ID: ClassVar[Dict[str, Callable[[MeasureContext], None]]] = {}


MeasureRegistry.BY_ID = {
    "windows": MeasureRegistry.windows,
    "window_shading": MeasureRegistry.window_shading,
    "external_doors": MeasureRegistry.external_doors,
    "window_thermal_covers": MeasureRegistry.window_thermal_covers,
    "ventilation_system": MeasureRegistry.ventilation_system,
    "shallow_air_tightness_measures": MeasureRegistry.shallow_air_tightness_measures,
    "diy_sealing_of_air_leaks": MeasureRegistry.diy_sealing_of_air_leaks,
    "hot_water_tank_and_pipe_insulation": MeasureRegistry.hot_water_tank_and_pipe_insulation,
    "heating_system": MeasureRegistry.heating_system,
    "heat_distribution_system": MeasureRegistry.heat_distribution_system,
    "air_conditioners": MeasureRegistry.air_conditioners,
    "hot_water_system": MeasureRegistry.hot_water_system,
    "temperature_control_system": MeasureRegistry.temperature_control_system,
    "white_appliances": MeasureRegistry.white_appliances,
    "photovoltaic_system": MeasureRegistry.photovoltaic_system,
    "battery_system": MeasureRegistry.battery_system,
    "solar_thermal_system": MeasureRegistry.solar_thermal_system,
    "temperature_setpoints": MeasureRegistry.temperature_setpoints,
    "optimize_behaviour_for_self_consumption_of_pv":
        MeasureRegistry.optimize_behaviour_for_self_consumption_of_pv,
    **{measure_id: MeasureRegistry.not_modelled for measure_id in MeasureRegistry.NOT_MODELLED},
}


@dataclass(frozen=True)
class AppliedPackage:
    """One house after its package, with everything the later steps and the report need.

    Args:
        house: The renovated house as plain dictionaries -- the request's own shape, so the
            translator reads it exactly as it reads an unrenovated one.
        measures: One line per measure, in package order.
        layers: Every insulation layer the package added, in order, for the embodied-carbon
            figure of ``result.json``.
        written_paths: Every house path a measure wrote, so the report can say which values are
            the package's rather than the request's.
        removed_paths: Every house path a measure removed.
        code: The TABULA code the house is simulated as, selected once from the request.
        archetype: That row's envelope, which every element without a U-value started from.
            occurrences: The measures the package acts on, in package order: the request's without
            those matched at measure level in the whitelist, or none for the house as it stands.
    """

    house: Dict[str, Any]
    measures: Tuple[MeasureLine, ...]
    layers: Tuple[AddedLayer, ...]
    written_paths: Tuple[str, ...]
    removed_paths: Tuple[str, ...]
    code: BuildingCode
    archetype: ArchetypeEnvelope
    occurrences: Tuple[Measure, ...] = ()

    def element_note(self, element: ThermalElement) -> Optional[str]:
        """Return the U-value arithmetic note for one element, or ``None`` when it got no layer."""
        return self._notes.get(element)

    #: Filled in by :func:`apply`; a mapping rather than a method because the arithmetic is done
    #: while the layers are added and the composer is gone by the time the report is written.
    _notes: Mapping[ThermalElement, str] = field(default_factory=dict)


class MeasureStatusRules:
    """How one measure's own status follows from its options and from the whitelist.

    The rule is §4.2's, with the access levels of contract ``a2dc2f4`` (owner decision of 2026-12-14):
    a measure is ``used`` when it is mapped and every ``basic`` option is ``used``; ``approximated``
    when it is mapped and a ``basic`` option is worse than that; and ``not_implemented_yet`` only when
    the measure *itself* is on the list. ``advanced`` and ``expert`` options and individual values
    carry their own status and never change the measure's, which is what keeps ``heating_system``
    ``used`` although six of its eighteen values are stood in for or listed and ``micro_chp`` is
    refused. A record field's line (``faces.condition``) is no option of the catalogue's and leaves
    the status alone; the record option's own line (``faces``) decides.
    """

    #: The access level whose options decide a measure's status (the role ``everyone`` had before).
    DECIDING_LEVEL: ClassVar[AccessLevel] = AccessLevel.BASIC

    @classmethod
    def of(cls, line: MeasureLine, base: ReportStatus) -> ReportStatus:
        """Return the measure's status from its option lines and the status the function set.

        Args:
            line: The measure's report entry, with every option line already recorded.
            base: The status the measure function set for itself, ``used`` unless it declared an
                approximation of its own.

        Returns:
            The measure's status, never ``defaulted`` and never ``not_implemented_yet`` (only a
            whitelist match at measure level produces that, and the caller applies it after).
        """
        status = base
        for option in line.options:
            spec = CatalogueTable.option(line.id, option.name)
            if spec is None or spec.access_level is not cls.DECIDING_LEVEL:
                continue
            if option.status is not ReportStatus.USED:
                status = ReportStatus.worst_of(status, ReportStatus.APPROXIMATED)
        return status


class InventoryHouse:
    """Builds HiSim's house model from one home inventory (calculation-request.md §3.3, route E).

    The blocks outside ``already_performed_measures`` map field by field: the TABULA typology, the
    construction year, the floor area, the storeys and the retrofit status of ``general``, the
    elements of ``envelope_details`` (an opening's area only) and the residents. Every stage-0
    occurrence, the household's cars (``vehicles``) among them since contract ``7df3b02``, is then written by the measure function a planned measure of that id runs
    (:class:`MeasureRegistry`), flagged :attr:`Measure.stage_zero`,
    in the request's own key order (no two of them write the same house path, so the order changes
    nothing). ``none`` and null write nothing: the translator says what HiSim takes for each (§4).

    Example: the mockup's ``heating_system: {type_of_system: conventional_gas_heating,
    installation_year: 2008}`` becomes ``heating: {type_of_system: conventional_gas_heating,
    installation_year: 2008}``, exactly v1's ``house.heating``.
    """

    #: ``building_config.general`` field -> the house model's ``building`` field.
    GENERAL_FIELDS: ClassVar[Dict[str, str]] = {
        "tabula_building_type": "tabula_building_type",
        "construction_year": "construction_year",
        "conditioned_floor_area_in_m2": "absolute_conditioned_floor_area_in_m2",
        "number_of_storeys": "number_of_storeys",
        "retrofit_status": "retrofit_status",
    }

    #: The ``envelope_details`` fields each element's block carries into the house model; ``faces`` is the
    #: roof's, which the face records of the PV system and the collector name (contract ``a2dc2f4``).
    ELEMENT_FIELDS: ClassVar[Tuple[str, ...]] = (
        "u_value_in_watt_per_m2_per_kelvin", "area_in_m2", "installation_year", "shape", "cavity_width_in_mm", "faces",
    )

    @classmethod
    def of(cls, inventory: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the house model of one validated inventory, as plain dictionaries.

        Args:
            inventory: The request's ``home_inventory``, which the request checks have accepted.

        Returns:
            The house model, which :class:`hisim.renovisor.request.House` types and ``apply`` copies.
        """
        house: Dict[str, Any] = {HousePaths.BUILDING: cls._building(inventory)}
        residents = (inventory.get("occupancy_config") or {}).get("residents_count")
        house[HousePaths.OCCUPANCY] = {"number_of_residents": residents}
        effects = Effects(house, None)
        MeasureRegistry.assert_complete()
        for measure_id, occurrence in (inventory.get("already_performed_measures") or {}).items():
            if not isinstance(occurrence, Mapping):
                continue
            measure = Measure.of_occurrence(str(measure_id), occurrence, stage_zero=True)
            context = MeasureContext(measure=measure, effects=effects, line=MeasureLine(id=measure.id))
            MeasureRegistry.function_for(measure.id)(context)
        return effects.house

    @classmethod
    def _building(cls, inventory: Mapping[str, Any]) -> Dict[str, Any]:
        """Return the ``building`` block: ``general``'s fields and each element's stated ones."""
        config = inventory.get("building_config") or {}
        general = config.get("general") or {}
        building: Dict[str, Any] = {
            target: general[source] for source, target in cls.GENERAL_FIELDS.items() if general.get(source) is not None
        }
        envelope = config.get("envelope_details") or {}
        for element, block_name in InventoryPaths.ENVELOPE_BLOCKS.items():
            block = envelope.get(block_name) or {}
            building[element.value] = {name: block[name] for name in cls.ELEMENT_FIELDS if block.get(name) is not None}
        return building


def apply(
    request: Request,
    measures: Sequence[Measure],
    whitelist: Whitelist,
    code: Optional[BuildingCode] = None,
) -> AppliedPackage:
    """Apply one package to one request's house and say what every measure and option came to.

    The house and its TABULA archetype both come from *request*, so they cannot come from two
    different requests: an insulation layer on an element without a stated U-value starts from
    that archetype's U-value (§7.6's ``U_existing``).

    Args:
        request: The validated request. Its house model is deep-copied and never mutated.
        measures: The package, in the order it is applied -- the request's own, or none for the
            house as it stands.
        whitelist: The parsed ``not_implemented_yet.yaml``, asked once at the end about every
            item no measure function could map.
        code: The TABULA code a caller has already selected for *request*, so a translation
            selects it once; ``None`` selects it here.

    Returns:
        The renovated house, the code and archetype it is simulated as, and the measure half of
        the mapping report.

    Raises:
        TranslatorError: When a measure, an option or a value is neither mapped nor listed. That
            is a fault in this package, not in the request: exit 3, never exit 2.
    """
    if code is None:
        code = building_code_of(request)
    archetype = archetype_of(request, code)
    MeasureRegistry.assert_complete()
    original = copy.deepcopy(dict(request.house_document))
    selected = list(enumerate(measures))
    lines: Dict[int, MeasureLine] = {}
    if not selected:
        working = copy.deepcopy(original)
        effects = Effects(working, archetype)
        acted_on: List[Tuple[int, Measure]] = []
    else:
        while True:
            working = copy.deepcopy(original)
            effects = Effects(working, archetype)
            contexts: List[Tuple[int, Measure, MeasureContext]] = []
            for index, measure in selected:
                line = MeasureLine(id=measure.id)
                context = MeasureContext(measure=measure, effects=effects, line=line)
                MeasureRegistry.function_for(measure.id)(context)
                _record_unseen_options(context)
                line.status = MeasureStatusRules.of(line, line.status)
                contexts.append((index, measure, context))
            _resolve([context for _index, _measure, context in contexts], effects.house, whitelist)
            remaining: List[Tuple[int, Measure]] = []
            for index, measure, context in contexts:
                lines[index] = context.line
                if context.line.status is not ReportStatus.NOT_IMPLEMENTED_YET:
                    remaining.append((index, measure))
            if len(remaining) == len(selected):
                acted_on = remaining
                break
            selected = remaining
            if not selected:
                working = copy.deepcopy(original)
                effects = Effects(working, archetype)
                acted_on = []
                break
    notes = {
        element: effects.note_for(element)
        for element in {layer.element for layer in effects.layers()}
    }
    return AppliedPackage(
        house=effects.house,
        measures=tuple(lines[index] for index in range(len(measures))),
        layers=effects.layers(),
        written_paths=effects.written_paths(),
        removed_paths=effects.removed_paths(),
        code=code,
        archetype=archetype,
        occurrences=tuple(measure for _index, measure in acted_on),
        _notes=notes,
    )


def building_code_of(request: Request) -> BuildingCode:
    """Return the TABULA code a validated request's house is simulated as."""
    building = request.house.building
    return BuildingCodeSelector.select(
        country=request.country.value,
        tabula_building_type=building.tabula_building_type,
        construction_year=building.construction_year,
        retrofit_status=building.retrofit_status,
    )


def archetype_of(request: Request, code: BuildingCode) -> ArchetypeEnvelope:
    """Return the envelope of *code*'s row for a request's floor area and door area."""
    building = request.house.building
    return ArchetypeEnvelope.for_code(
        code, building.absolute_conditioned_floor_area_in_m2, building.door.area_in_m2
    )


def _is_number(value: Any) -> bool:
    """Return whether an option value is a number, a boolean never being one."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _record_unseen_options(context: MeasureContext) -> None:
    """Add a line for every option the request carried that the measure function said nothing about.

    ``installation_year`` is the expected case -- most measures have it and none of them has a
    HiSim parameter for it -- but the rule is general: an option nobody recorded is deferred to
    the whitelist, so forgetting one in a measure function fails the build instead of dropping a
    value silently.
    """
    recorded = {option.name for option in context.line.options}
    for name in context.measure.options:
        if name in recorded:
            continue
        context.defer(f"{context.measure.id}.{name}", context.measure.options[name], name)


def _resolve(contexts: Sequence[MeasureContext], house: Mapping[str, Any], whitelist: Whitelist) -> None:
    """Ask the whitelist about everything the measures could not map, against the renovated house.

    Three questions per measure, in this order. Every deferred option gets its note or fails the
    build. Every measure that wrote no target, and every measure the list conditions on the
    renovated house, is asked at measure level; a measure with no target and no entry fails the
    build unless its function declared that the occurrence changes no target
    (:meth:`MeasureContext.declare_no_target`). Every option value is asked about last, because
    an unimplemented value narrows one run's report line without changing what the measure is.
    """
    for context in contexts:
        for unmapped, line in context.unmapped:
            line.note = whitelist.require(unmapped, house).note
        entry = whitelist.match(Unmapped.measure(context.measure.id), house)
        if entry is not None:
            context.line.status = ReportStatus.NOT_IMPLEMENTED_YET
            context.line.note = entry.note
            # A measure matched at measure level is acted on by nothing, so any target or option
            # status its function recorded before this check must not stay in the report and claim
            # it used or approximated something.
            context.line.targets.clear()
            for option in context.line.options:
                option.status = ReportStatus.NOT_IMPLEMENTED_YET
                option.note = entry.note
        elif not context.line.targets and not context.no_target_declared:
            raise _no_entry(context.measure.id)
        _resolve_values(context, house, whitelist)


def _resolve_values(context: MeasureContext, house: Mapping[str, Any], whitelist: Whitelist) -> None:
    """Narrow an option line to ``not_implemented_yet`` when the value it carried is listed.

    The value is asked with the item, so an entry's ``except`` holds as it does for the building's
    occurrence: ``electric_backup_heater: false`` beside a planned boiler is excepted from the entry
    that lists ``true`` there, and its line stays ``used``.
    """
    for line in context.line.options:
        if line.status is ReportStatus.NOT_IMPLEMENTED_YET:
            continue
        value = context.measure.options.get(line.name)
        if value is None or isinstance(value, Material):
            continue
        entry: Optional[WhitelistEntry] = whitelist.match(
            Unmapped.measure(f"{context.measure.id}.{line.name}={value}", value), house
        )
        if entry is not None:
            line.status = ReportStatus.NOT_IMPLEMENTED_YET
            line.note = entry.note


def _no_entry(measure_id: str) -> Exception:
    """Return the translator error for a measure that wrote nothing and is not on the list."""
    return TranslatorError(
        f"the measure '{measure_id}' writes no HiSim target and not_implemented_yet.yaml does not list it",
        "Either give the measure a target, add an entry with the sentence a user should read, or, for an "
        "occurrence that changes no target by design, call MeasureContext.declare_no_target.",
    )

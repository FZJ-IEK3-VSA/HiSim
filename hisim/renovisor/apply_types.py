"""Data models, path constants, and generator rating rules shared across RenoVisor measure application."""

from dataclasses import dataclass, field, fields
from enum import Enum
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

from hisim.components.room_thermostat import RoomThermostatConfig
from hisim.renovisor.request import Material
from hisim.renovisor.roles import ComposedNames, ComposedRoleTable, SystemNames, WriteRole
from hisim.renovisor.translate_editor import SystemEditor, config_with_constructor_args_of
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus, ThermalElement
from hisim.renovisor.whitelist import TranslatorError


class HousePaths:
    """The dotted paths inside ``house`` that measures and the translator both name.

    Held once so that a measure function, the report and the whitelist cannot disagree about
    where a value lives. A path here is relative to ``house``; the report prefixes ``house.``.
    """

    #: The building block and the five elements under it.
    BUILDING: ClassVar[str] = "building"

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


class RoomSetPoint(Enum):
    """The two room temperatures the measure ``temperature_setpoints`` sets on the room thermostat.

    ``HEATING`` is the temperature the rooms are heated to, ``COOLING`` the one they are cooled to. The value is the word
    of the option, of the field and of the sentences: ``heating`` gives ``heating_setpoint_in_celsius``.
    """

    HEATING = "heating"
    COOLING = "cooling"

    @property
    def option(self) -> str:
        """Return the measure's option, e.g. ``heating_setpoint_in_celsius``."""
        return f"{self.value}_setpoint_in_celsius"

    @property
    def field_name(self) -> str:
        """Return the field of the room thermostat, which is the key in the house's building block too."""
        return f"set_{self.value}_temperature_in_celsius"

    @property
    def house_path(self) -> str:
        """Return the path in the house model, e.g. ``building.set_heating_temperature_in_celsius``."""
        return f"{HousePaths.BUILDING}.{self.field_name}"

    @property
    def role(self) -> WriteRole:
        """Return the role the translator writes it by."""
        return WriteRole.SITE_ROOM_SET_TEMPERATURE if self is RoomSetPoint.HEATING else WriteRole.SITE_ROOM_COOLING_SET_TEMPERATURE

    def of_twin(self, editor: SystemEditor, names: SystemNames = ComposedNames.SHARED) -> Tuple[Any, bool]:
        """Return the set point a translated house's room thermostat runs with, in °C, and whether the house records it.

        The value is the one the editor holds now: after the translator's ``_set_points`` has run, a setpoint the request
        states has been written there, so every later stage reads the same number. A thermostat that records none runs
        with the ``RoomThermostatConfig`` default. For example, a house whose thermostat records 20.0 gives ``(20.0, True)``.

        Args:
            editor: The house being translated.
            names: Component names of the translated document.

        Returns:
            The set point, and ``True`` when the house's thermostat entry states it.

        Raises:
            TranslatorError: If the house has no ``RoomThermostat``; every site template carries one.
        """
        if not editor.has(names.room_thermostat):
            raise TranslatorError(f"The translated house has no {names.room_thermostat}, so nothing owns {self.field_name}.")
        recorded = config_with_constructor_args_of(editor.entry(names.room_thermostat)).get(self.field_name)
        if recorded is not None:
            return recorded, True
        return next(entry.default for entry in fields(RoomThermostatConfig) if entry.name == self.field_name), False

    def kept_note(self, kept_in_celsius: Optional[float]) -> str:
        """Return the sentence of a planned measure that leaves this setpoint unset.

        Args:
            kept_in_celsius: The setpoint the house has, or None when the inventory states none.
        """
        kept = f"the house's {kept_in_celsius} °C" if kept_in_celsius is not None else "and the building states none, so the thermostat's own stands"
        return f"absent from the request; a plan that leaves it unset keeps the {self.value} setpoint in place, {kept}"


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
        for name in ("heat_capacity_j_kgk", "density_kg_m3", "co2_footprint_a1_a3_c3_c4_kg_m2", "thickness_for_u_0_3_cm", "lifespan_years"):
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
    written (``translate._generator_ratings``); so does the line of a planned air conditioner that is sized
    for the house (``AirConditioning.translate``) and the type of a planned energy management system
    (``EnergyManagement.credit_the_heating_control``). Nothing else ever changes a line after it is recorded.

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
        energy_effect_not_simulated: Whether the measure changes energy use and HiSim does not simulate it, so the
            figures leave that effect out; set by the economics-only handler
            (:class:`~hisim.renovisor.economics_only.EconomicsOnly`). The line does not write it: the report lists
            the measures of the acted-on lines that state it under ``energy_effect_not_simulated``.
    """

    id: str
    status: ReportStatus = ReportStatus.USED
    options: List[OptionLine] = field(default_factory=list)
    targets: List[str] = field(default_factory=list)
    note: Optional[str] = None
    energy_effect_not_simulated: bool = False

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

    #: The note on a planned ``solar_thermal_system`` in the report's ``measures``. Unlike the other sentences here it belongs to
    #: the whole measure: what the package installs besides the collector.
    SOLAR_THERMAL_BIVALENT_CYLINDER_NOTE: ClassVar[str] = (
        "includes the bivalent stratified hot-water cylinder (StratifiedDHWStorage), replacing the existing cylinder"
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

    #: The two rated-SCOP options, each with the target of the heat pump it calibrates.
    SCOPS: ClassVar[Dict[str, str]] = {
        "scop_en14825_w35": ComposedRoleTable.composed_report_target(WriteRole.HEATING_SCOP_W35),
        "scop_en14825_w55": ComposedRoleTable.composed_report_target(WriteRole.HEATING_SCOP_W55),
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
    HEAT_PUMP_POWER_TARGET: ClassVar[str] = ComposedRoleTable.composed_report_target(WriteRole.HEATING_HEAT_PUMP_POWER)
    GENERATOR_POWER_TARGET: ClassVar[str] = "the generator's rated thermal power, which HiSim otherwise sizes"
    BUFFER_TARGET: ClassVar[str] = ComposedRoleTable.composed_report_target(WriteRole.HEATING_BUFFER_VOLUME)
    BACKUP_ROD_TARGET: ClassVar[str] = ComposedRoleTable.composed_report_target(WriteRole.HEATING_BACKUP_ROD_POWER)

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

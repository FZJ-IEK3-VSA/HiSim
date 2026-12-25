"""Role-based target mapping, system names, and writer for RenoVisor energy-system translations."""

from dataclasses import dataclass, replace
from enum import Enum
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Mapping, NamedTuple, Optional, Tuple, Union

from hisim.renovisor.translate_editor import (
    ConstructorSwap,
    ConstructorSwaps,
    DocumentPaths,
    Edit,
    EditKind,
    SystemEditor,
    TranslateError,
    default_assembly_resolver,
)
from hisim.renovisor.vocabulary import ThermalElement


class WriteOrigin(str, Enum):
    """How a value written into the translated energy system was obtained from the request."""

    REQUEST_DIRECT = "request_direct"
    REQUEST_CONVERTED = "request_converted"
    REQUEST_DEFAULT = "request_default"
    TRANSLATOR_CHOICE = "translator_choice"


class ProvenanceSpec(NamedTuple):
    """How a translation stage obtained one value it is about to write.

    Args:
        origin: Whether the value was copied, converted, defaulted, or chosen by the translator.
        sources: Request paths that fed the decision mapped to the values as sent (``None`` when unstated).
        rule: One sentence stating how the value was obtained from the sources.
    """

    origin: WriteOrigin
    sources: Mapping[str, Any]
    rule: str


@dataclass(frozen=True)
class WriteProvenance:
    """Provenance of one value written into the translated energy system.

    Args:
        field: Target string of the written field, constructor argument, or variant selection.
        value: Value as written into the energy-system document.
        origin: Whether the value was copied 1:1, converted, defaulted, or chosen by the translator.
        sources: Request paths that fed the decision mapped to the values as sent (``None`` when unstated).
        rule: One sentence stating how *value* was obtained from *sources*, naming the winner when sources compete.
    """

    field: str
    value: Any
    origin: WriteOrigin
    sources: Mapping[str, Any]
    rule: str

    def to_json(self) -> Dict[str, Any]:
        """Return the provenance record as a plain JSON-serialisable dictionary."""
        return {
            "field": self.field,
            "value": self.value,
            "origin": self.origin.value,
            "sources": dict(self.sources),
            "rule": self.rule,
        }


class WriteRole(str, Enum):
    """Logical roles a translation stage writes to, independent of base-file layout.

    Each member names one logical target in a dwelling's energy system -- a site building field,
    a heating parameter, a domestic hot-water parameter, a PV instance parameter, battery and
    control presence, or a solar-thermal parameter. A target table maps each role to the concrete
    component field, constructor swap, or variant option of the selected base file.
    """

    SITE_BUILDING_CONSTRUCTOR = "site.Building.for_tabula_code"
    SITE_WEATHER_CONSTRUCTOR = "site.Weather.for_location"
    SITE_OCCUPANCY_CONSTRUCTOR = "site.Household.for_household"

    SITE_BUILDING_ROOF_U_VALUE = "site.Building.roof_u_value_in_watt_per_m2_per_kelvin"
    SITE_BUILDING_FACADE_U_VALUE = "site.Building.facade_u_value_in_watt_per_m2_per_kelvin"
    SITE_BUILDING_FLOOR_U_VALUE = "site.Building.floor_u_value_in_watt_per_m2_per_kelvin"
    SITE_BUILDING_WINDOW_U_VALUE = "site.Building.window_u_value_in_watt_per_m2_per_kelvin"
    SITE_BUILDING_DOOR_U_VALUE = "site.Building.door_u_value_in_watt_per_m2_per_kelvin"

    SITE_BUILDING_ROOF_AREA = "site.Building.roof_area_in_m2"
    SITE_BUILDING_FACADE_AREA = "site.Building.facade_area_in_m2"
    SITE_BUILDING_FLOOR_AREA = "site.Building.floor_area_in_m2"
    SITE_BUILDING_WINDOW_AREA = "site.Building.window_area_in_m2"
    SITE_BUILDING_DOOR_AREA = "site.Building.door_area_in_m2"

    SITE_ROOM_SET_TEMPERATURE = "site.RoomThermostat.set_heating_temperature_in_celsius"
    SITE_EMITTER_HEATING_SYSTEM = "site.HeatDistributionController.heating_system"
    SITE_EMITTER_DESIGN_LOAD = "site.HeatDistributionController.emitter_design_load_in_watt"
    SITE_EMITTER_DESIGN_SUPPLY_CLASS = "site.HeatDistributionController.emitter_design_supply_class"

    GAS_METER_SUPPLY = "site.GasMeter.gas_supply"

    HEATING_BOILER_TYPE = "heating.boiler_type"
    HEATING_FLOW_TEMPERATURE = "heating.flow_temperature_in_celsius"
    HEATING_RATED_POWER = "heating.rated_power_in_watt"
    HEATING_HEAT_PUMP_POWER = "heating.heat_pump_power_in_watt"
    HEATING_SCOP_W35 = "heating.scop_en14825_w35"
    HEATING_SCOP_W55 = "heating.scop_en14825_w55"
    HEATING_BUFFER_VOLUME = "heating.buffer_volume_in_liter"
    HEATING_BACKUP_ROD_POWER = "heating.heating_rod_power_in_watt"
    HEATING_INSTALLATION_YEAR = "heating.installation_year"
    HEATING_DOMESTIC_HOT_WATER = "heating.domestic_hot_water"

    DHW_STORAGE_VOLUME = "dhw.storage_volume_in_liter"
    DHW_HEAT_TRANSFER_COEFFICIENT = "dhw.heat_transfer_coefficient_in_watt_per_m2_per_kelvin"

    PV_LOCATION = "pv.location"
    PV_PRESENT = "pv.present"
    PV_POWER = "pv.power_in_watt"
    PV_AZIMUTH = "pv.azimuth"
    PV_INSTALLATION_YEAR = "pv.installation_year"
    PV_TILT = "pv.tilt"

    BATTERY_PRESENT = "battery.present"
    BATTERY_CAPACITY = "battery.capacity_in_kwh"
    BATTERY_POWER = "battery.power_in_watt"

    SOLAR_AREA = "solar.area_m2"
    SOLAR_AZIMUTH = "solar.azimuth"
    SOLAR_TILT = "solar.tilt"

    @classmethod
    def element_u_value(cls, element: ThermalElement) -> "WriteRole":
        """Return the building U-value role for one envelope element."""
        return ElementRoles.U_VALUE[element]

    @classmethod
    def element_area(cls, element: ThermalElement) -> "WriteRole":
        """Return the building area role for one envelope element."""
        return ElementRoles.AREA[element]


class ElementRoles:
    """The write roles of each envelope element: its U-value and its area on the building."""

    U_VALUE: ClassVar[Mapping[ThermalElement, WriteRole]] = MappingProxyType(
        {
            ThermalElement.ROOF: WriteRole.SITE_BUILDING_ROOF_U_VALUE,
            ThermalElement.FACADE: WriteRole.SITE_BUILDING_FACADE_U_VALUE,
            ThermalElement.FLOOR: WriteRole.SITE_BUILDING_FLOOR_U_VALUE,
            ThermalElement.WINDOW: WriteRole.SITE_BUILDING_WINDOW_U_VALUE,
            ThermalElement.DOOR: WriteRole.SITE_BUILDING_DOOR_U_VALUE,
        }
    )

    AREA: ClassVar[Mapping[ThermalElement, WriteRole]] = MappingProxyType(
        {
            ThermalElement.ROOF: WriteRole.SITE_BUILDING_ROOF_AREA,
            ThermalElement.FACADE: WriteRole.SITE_BUILDING_FACADE_AREA,
            ThermalElement.FLOOR: WriteRole.SITE_BUILDING_FLOOR_AREA,
            ThermalElement.WINDOW: WriteRole.SITE_BUILDING_WINDOW_AREA,
            ThermalElement.DOOR: WriteRole.SITE_BUILDING_DOOR_AREA,
        }
    )


@dataclass(frozen=True)
class SystemNames:
    """Every component and subject name one translated energy system uses, spelled in one place.

    Centralising the names removes repeated string literals across the translator, economics
    context builder, emitter reach check, result builder, and package measure registry. For a
    grouped twin, ``SystemNames.for_twin(base_file_name)`` returns the recorded component keys
    (for example ``"CondensingGasBoiler"``, ``"PVSystem"``, ``"Battery"``).

    Args:
        building: Recorded component name of the building.
        room_thermostat: Recorded component name of the room thermostat.
        weather: Recorded component name of the weather component.
        occupancy: Recorded component name of the household occupancy component.
        heat_distribution_controller: Recorded component name of the heat-distribution controller.
        heating_curve_controller: Recorded component name of the heating-curve controller.
        generator: Recorded component name of the space-heating generator.
        buffer_storage: Recorded component name of the space-heating buffer storage.
        dhw_storage: Recorded component name of the domestic hot-water cylinder.
        pv: Recorded component name of the photovoltaic array.
        battery: Recorded component name of the home battery.
        solar_thermal: Recorded component name of the solar-thermal collector.
        gas_meter: Recorded component name of the gas meter, which only gas-fired systems carry.
    """

    #: Base-file suffix stripped when indexing generator names by twin stem.
    SUFFIX: ClassVar[str] = ".energy_system.yaml"

    #: Twin stem -> recorded component name of its heat generator.
    TWIN_GENERATOR_BY_STEM: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "household_gas_building_sizer.grouped": "CondensingGasBoiler",
            "household_gas_solar_thermal_building_sizer.grouped": "CondensingGasBoiler",
            "household_oil_building_sizer.grouped": "ConventionalOilBoiler",
            "household_pellets_building_sizer.grouped": "ConventionalPelletBoiler",
            "household_wood_chips_building_sizer.grouped": "ConventionalWoodChipBoiler",
            "household_hydrogen_boiler_building_sizer.grouped": "CondensingHydrogenBoiler",
            "household_heatpump_building_sizer.grouped": "MoreAdvancedHeatPumpHPLib",
            "household_heatpump_solar_thermal_building_sizer.grouped": "MoreAdvancedHeatPumpHPLib",
            "household_electric_heating_building_sizer.grouped": "ElectricHeating",
            "household_district_heating_building_sizer.grouped": "DistrictHeating",
        }
    )

    #: Composed base stem -> expanded member address of its heat generator.
    COMPOSED_GENERATOR_BY_STEM: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "household_gas_building_sizer.composed": "heating-Boiler",
            "household_gas_solar_thermal_building_sizer.composed": "heating-Boiler",
            "household_oil_building_sizer.composed": "heating-Boiler",
            "household_pellets_building_sizer.composed": "heating-Boiler",
            "household_wood_chips_building_sizer.composed": "heating-Boiler",
            "household_hydrogen_boiler_building_sizer.composed": "heating-Boiler",
            "household_heatpump_building_sizer.composed": "heating-HeatPump",
            "household_heatpump_solar_thermal_building_sizer.composed": "heating-HeatPump",
            "household_electric_heating_building_sizer.composed": "heating-Heater",
            "household_district_heating_building_sizer.composed": "heating-Generator",
        }
    )

    #: Default heat-pump component name used in static report targets before a twin is chosen.
    TWIN_HEAT_PUMP: ClassVar[str] = "MoreAdvancedHeatPumpHPLib"

    #: The composed file whose addresses stand for all of them where the heat generator does not matter.
    COMPOSED_WITH_HEAT_PUMP: ClassVar[str] = "household_heatpump_building_sizer.composed"

    building: str = "Building"
    room_thermostat: str = "RoomThermostat"
    weather: str = "Weather"
    occupancy: str = "Household"
    heat_distribution_controller: str = "HeatDistributionController"
    heating_curve_controller: str = "HeatingCurveController"
    generator: str = TWIN_HEAT_PUMP
    buffer_storage: str = "SimpleHotWaterStorage"
    dhw_storage: str = "DHWStorage"
    pv: str = "PVSystem"
    battery: str = "Battery"
    solar_thermal: str = "SolarThermalSystem"
    gas_meter: str = "GasMeter"

    @classmethod
    def twin_stem(cls, file_name: str) -> str:
        """Return a base file name without its ``.energy_system.yaml`` suffix."""
        return file_name[: -len(cls.SUFFIX)] if file_name.endswith(cls.SUFFIX) else file_name

    @classmethod
    def for_twin(cls, base_file_name: str) -> "SystemNames":
        """Return the component names of one recorded grouped twin.

        Args:
            base_file_name: The twin file name or stem, such as
                ``"household_gas_building_sizer.grouped.energy_system.yaml"``.

        Returns:
            A :class:`SystemNames` carrying that twin's generator component name and the shared
            twin component names.

        Raises:
            KeyError: When the twin stem has no entry in :attr:`TWIN_GENERATOR_BY_STEM`.
        """
        return cls(generator=cls.TWIN_GENERATOR_BY_STEM[cls.twin_stem(base_file_name)])

    @classmethod
    def for_composed(cls, base_file_name: str) -> "SystemNames":
        """Return the expanded component addresses of one composed base file."""
        stem = cls.twin_stem(base_file_name)
        return cls(
            generator=cls.COMPOSED_GENERATOR_BY_STEM[stem],
            buffer_storage="heating-Buffer",
            dhw_storage="dhw-DHWStorage",
            pv="pv-pv_system-PVSystem",
            battery="battery-battery-Battery",
            solar_thermal="solar-Collector",
            gas_meter="gas-GasMeter",
        )

    @classmethod
    def for_base(cls, base_file_name: str) -> "SystemNames":
        """Return component names for either a composed base file or a legacy grouped twin."""
        stem = cls.twin_stem(base_file_name)
        if stem in cls.COMPOSED_GENERATOR_BY_STEM:
            return cls.for_composed(base_file_name)
        return cls.for_twin(base_file_name)

    def with_generator(self, generator: str) -> "SystemNames":
        """Return a copy of these names with a different heat-generator component name."""
        return replace(self, generator=generator)

    def config_target(self, component: str, field_name: str) -> str:
        """Return the ``Component.config.field`` report target string for one config field."""
        return f"{component}.config.{field_name}"

    def constructor_target(self, component: str, constructor: str, argument: str) -> str:
        """Return the ``Component.constructor.name.argument`` report target string."""
        return f"{component}.constructor.{constructor}.{argument}"

    def device_component(self, measure_id: str) -> str:
        """Return the component name for a non-heating device measure id.

        Args:
            measure_id: One of ``"photovoltaic_system"``, ``"battery_system"``, or
                ``"solar_thermal_system"``.

        Returns:
            The component name in this naming scheme.

        Raises:
            KeyError: When *measure_id* is not one of the three inventory devices.
        """
        mapping = {
            "photovoltaic_system": self.pv,
            "battery_system": self.battery,
            "solar_thermal_system": self.solar_thermal,
        }
        return mapping[measure_id]


class TwinNames:
    """The component names all grouped twins share, for uses that do not depend on the heat generator."""

    #: The names, with the heat pump as the generator until a twin is chosen.
    SHARED: ClassVar[SystemNames] = SystemNames()


class ComposedNames:
    """The component addresses all composed base files share, for uses that do not depend on the heat generator."""

    #: The addresses, with the heat pump as the generator until a base file is chosen.
    SHARED: ClassVar[SystemNames] = SystemNames.for_composed(SystemNames.COMPOSED_WITH_HEAT_PUMP)


@dataclass(frozen=True)
class ImportParamTarget:
    """One assembly-import parameter target in a composed base file.

    Args:
        import_key: Top-level import key (e.g. ``"heating"``, ``"pv"``, ``"battery"``).
        parameter: Declared assembly parameter name.
        instance: Optional named instance key (e.g. ``"pv_system"``, ``"battery"``).
    """

    import_key: str
    parameter: str
    instance: Optional[str] = None

    def of_instance(self, instance: Optional[str]) -> "ImportParamTarget":
        """Return the same parameter of another instance; of this one when *instance* is None."""
        return self if instance is None else replace(self, instance=instance)

    def location(self) -> str:
        """Return the dotted document path and mapping-report target for this parameter."""
        return DocumentPaths.import_parameter(self.import_key, self.parameter, self.instance)


@dataclass(frozen=True)
class FieldTarget:
    """One component-config write target in a grouped twin.

    Args:
        component: The recorded component key in the twin.
        field_name: The HiSim configuration field name.
    """

    component: str
    field_name: str

    def report_target(self) -> str:
        """Return the ``Component.config.field`` string carried in mapping reports."""
        return f"{self.component}.config.{self.field_name}"


@dataclass(frozen=True)
class VariantTarget:
    """One variant-selection write target in a grouped twin.

    Args:
        variant: The variant name in the grouped twin.
        when_present: Option selected when the device is present.
        when_absent: Option selected when the device is absent.
    """

    variant: str
    when_present: str
    when_absent: str


class TwinRoleTable:
    """Single table mapping every :class:`WriteRole` to its target in a recorded grouped twin.

    Holding the mapping in one table means switching from grouped twins to composed assemblies
    replaces one table rather than thirty-five write sites across the translator.

    Args:
        names: Component names of the selected twin.
    """

    #: Config field holding rated thermal output for each generator component class.
    RATED_POWER_BY_CLASS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "GenericBoiler": "maximal_thermal_power_in_watt",
            "DistrictHeating": "connected_load_in_w",
            "ElectricHeating": "maximum_electric_power_w",
            "MoreAdvancedHeatPumpHPLib": "set_thermal_output_power_in_watt",
        }
    )

    #: Constructor swaps keyed by their role.
    CONSTRUCTORS: ClassVar[Mapping[WriteRole, ConstructorSwap]] = MappingProxyType(
        {
            WriteRole.SITE_BUILDING_CONSTRUCTOR: ConstructorSwaps.BUILDING,
            WriteRole.SITE_WEATHER_CONSTRUCTOR: ConstructorSwaps.WEATHER,
            WriteRole.SITE_OCCUPANCY_CONSTRUCTOR: ConstructorSwaps.OCCUPANCY,
        }
    )

    #: Variant presence toggles keyed by their role.
    VARIANTS: ClassVar[Mapping[WriteRole, VariantTarget]] = MappingProxyType(
        {
            WriteRole.BATTERY_PRESENT: VariantTarget(
                variant="electricity_management",
                when_present="ems_with_battery",
                when_absent="metered_directly",
            ),
        }
    )

    def __init__(self, names: SystemNames) -> None:
        """Build the role -> twin field target table for one twin's component names."""
        self._names = names
        self._fields: Dict[WriteRole, FieldTarget] = {
            WriteRole.SITE_BUILDING_ROOF_U_VALUE: FieldTarget(names.building, "roof_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_FACADE_U_VALUE: FieldTarget(names.building, "facade_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_FLOOR_U_VALUE: FieldTarget(names.building, "floor_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_WINDOW_U_VALUE: FieldTarget(names.building, "window_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_DOOR_U_VALUE: FieldTarget(names.building, "door_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_ROOF_AREA: FieldTarget(names.building, "roof_area_in_m2"),
            WriteRole.SITE_BUILDING_FACADE_AREA: FieldTarget(names.building, "facade_area_in_m2"),
            WriteRole.SITE_BUILDING_FLOOR_AREA: FieldTarget(names.building, "floor_area_in_m2"),
            WriteRole.SITE_BUILDING_WINDOW_AREA: FieldTarget(names.building, "window_area_in_m2"),
            WriteRole.SITE_BUILDING_DOOR_AREA: FieldTarget(names.building, "door_area_in_m2"),
            WriteRole.SITE_ROOM_SET_TEMPERATURE: FieldTarget(names.room_thermostat, "set_heating_temperature_in_celsius"),
            WriteRole.SITE_EMITTER_HEATING_SYSTEM: FieldTarget(names.heat_distribution_controller, "heating_system"),
            WriteRole.SITE_EMITTER_DESIGN_LOAD: FieldTarget(names.heat_distribution_controller, "emitter_design_load_in_watt"),
            WriteRole.SITE_EMITTER_DESIGN_SUPPLY_CLASS: FieldTarget(names.heat_distribution_controller, "emitter_design_supply_class"),
            WriteRole.GAS_METER_SUPPLY: FieldTarget(names.gas_meter, "gas_supply"),
            WriteRole.HEATING_BOILER_TYPE: FieldTarget(names.generator, "boiler_type"),
            WriteRole.HEATING_FLOW_TEMPERATURE: FieldTarget(names.generator, "flow_temperature_in_celsius"),
            WriteRole.HEATING_HEAT_PUMP_POWER: FieldTarget(names.generator, "set_thermal_output_power_in_watt"),
            WriteRole.HEATING_SCOP_W35: FieldTarget(names.generator, "standardized_scop_en14825_w35"),
            WriteRole.HEATING_SCOP_W55: FieldTarget(names.generator, "standardized_scop_en14825_w55"),
            WriteRole.HEATING_BUFFER_VOLUME: FieldTarget(names.buffer_storage, "volume_heating_water_storage_in_liter"),
            WriteRole.HEATING_BACKUP_ROD_POWER: FieldTarget(names.generator, "heating_rod_rated_electrical_power_in_watt"),
            WriteRole.HEATING_INSTALLATION_YEAR: FieldTarget(names.generator, "installation_year"),
            WriteRole.HEATING_DOMESTIC_HOT_WATER: FieldTarget(names.generator, "with_domestic_hot_water_preparation"),
            WriteRole.DHW_STORAGE_VOLUME: FieldTarget(names.dhw_storage, "volume_heating_water_storage_in_liter"),
            WriteRole.DHW_HEAT_TRANSFER_COEFFICIENT: FieldTarget(names.dhw_storage, "heat_transfer_coefficient_in_watt_per_m2_per_kelvin"),
            WriteRole.PV_LOCATION: FieldTarget(names.pv, "location"),
            WriteRole.PV_PRESENT: FieldTarget(names.pv, "power_in_watt"),
            WriteRole.PV_POWER: FieldTarget(names.pv, "power_in_watt"),
            WriteRole.PV_INSTALLATION_YEAR: FieldTarget(names.pv, "installation_year"),
            WriteRole.PV_AZIMUTH: FieldTarget(names.pv, "azimuth"),
            WriteRole.PV_TILT: FieldTarget(names.pv, "tilt"),
            WriteRole.BATTERY_CAPACITY: FieldTarget(names.battery, "custom_battery_capacity_generic_in_kilowatt_hour"),
            WriteRole.BATTERY_POWER: FieldTarget(names.battery, "custom_pv_inverter_power_generic_in_watt"),
            WriteRole.SOLAR_AREA: FieldTarget(names.solar_thermal, "area_m2"),
            WriteRole.SOLAR_AZIMUTH: FieldTarget(names.solar_thermal, "azimuth"),
            WriteRole.SOLAR_TILT: FieldTarget(names.solar_thermal, "tilt"),
        }

    @property
    def names(self) -> SystemNames:
        """Return the component names this table targets."""
        return self._names

    def field_target(self, role: WriteRole, *, generator_class: Optional[str] = None) -> FieldTarget:
        """Return the twin component and field name one role writes to.

        Args:
            role: The logical write role.
            generator_class: Component class name of the generator, required only for
                :attr:`WriteRole.HEATING_RATED_POWER`, whose HiSim field name depends on the
                generator class.

        Returns:
            The resolved :class:`FieldTarget`.

        Raises:
            KeyError: When *role* is not a field role or *generator_class* is unknown.
        """
        if role is WriteRole.HEATING_RATED_POWER:
            if generator_class is None:
                raise KeyError("HEATING_RATED_POWER requires generator_class to resolve its twin field")
            return FieldTarget(self._names.generator, self.RATED_POWER_BY_CLASS[generator_class])
        return self._fields[role]

    def constructor_target(self, role: WriteRole) -> ConstructorSwap:
        """Return the constructor swap one constructor role maps to."""
        return self.CONSTRUCTORS[role]

    def variant_target(self, role: WriteRole) -> VariantTarget:
        """Return the variant selection target one presence role maps to."""
        return self.VARIANTS[role]

    def target_of(
        self,
        role: WriteRole,
        *,
        argument: Optional[str] = None,
        generator_class: Optional[str] = None,
    ) -> str:
        """Return the mapping-report target string for one role."""
        if role in self.CONSTRUCTORS:
            swap = self.constructor_target(role)
            if argument is None:
                raise ValueError(f"constructor role {role.value!r} requires an argument name")
            return self._names.constructor_target(swap.component_key, swap.constructor, argument)
        if role in self.VARIANTS:
            return DocumentPaths.variant_selection(self.variant_target(role).variant)
        return self.field_target(role, generator_class=generator_class).report_target()

    @classmethod
    def twin_report_target(cls, role: WriteRole, *, argument: Optional[str] = None) -> str:
        """Return the grouped-twin mapping-report target string for one role."""
        return cls(TwinNames.SHARED).target_of(role, argument=argument)

    def all_roles(self) -> Tuple[WriteRole, ...]:
        """Return every role mapped by this table (field, dynamic-rated-power, constructor, variant)."""
        return tuple(
            list(self._fields.keys())
            + [WriteRole.HEATING_RATED_POWER]
            + list(self.CONSTRUCTORS.keys())
            + list(self.VARIANTS.keys())
        )


class ComposedRoleTable:
    """Maps every :class:`WriteRole` to its site field, constructor swap, or import target in a composed file."""

    CONSTRUCTORS: ClassVar[Mapping[WriteRole, ConstructorSwap]] = TwinRoleTable.CONSTRUCTORS
    RATED_POWER_BY_CLASS: ClassVar[Mapping[str, str]] = TwinRoleTable.RATED_POWER_BY_CLASS

    #: The import that holds the heat generator.
    HEATING_IMPORT: ClassVar[str] = "heating"

    #: (base heating assembly, boiler_type) -> replacement heating assembly.
    BOILER_ASSEMBLIES: ClassVar[Mapping[Tuple[str, str], str]] = MappingProxyType(
        {
            ("heating/gas_condensing_boiler", "CONVENTIONAL"): "heating/gas_conventional_boiler",
            ("heating/oil_boiler", "CONDENSING"): "heating/oil_condensing_boiler",
        }
    )

    #: Role -> its place in the import where that is neither a parameter nor the import's presence.
    IMPORT_PLACES: ClassVar[Mapping[WriteRole, str]] = MappingProxyType(
        {
            WriteRole.HEATING_BOILER_TYPE: DocumentPaths.import_assembly(HEATING_IMPORT),
            WriteRole.HEATING_INSTALLATION_YEAR: DocumentPaths.import_installation_year(HEATING_IMPORT),
            WriteRole.HEATING_DOMESTIC_HOT_WATER: DocumentPaths.import_assembly("dhw"),
            WriteRole.PV_LOCATION: DocumentPaths.import_presence("pv"),
            WriteRole.PV_INSTALLATION_YEAR: DocumentPaths.import_installation_year("pv", "pv_system"),
        }
    )

    #: Presence roles -> (primary import key, all import keys dropped when absent, option name when present, when absent).
    PRESENCE_IMPORTS: ClassVar[Mapping[WriteRole, Tuple[str, Tuple[str, ...], str, str]]] = MappingProxyType(
        {
            WriteRole.PV_PRESENT: ("pv", ("pv",), "present", "absent"),
            WriteRole.BATTERY_PRESENT: ("battery", ("battery", "control"), "ems_with_battery", "metered_directly"),
        }
    )

    IMPORT_PARAMS: ClassVar[Mapping[WriteRole, ImportParamTarget]] = MappingProxyType(
        {
            WriteRole.HEATING_FLOW_TEMPERATURE: ImportParamTarget("heating", "flow_temperature_in_celsius"),
            WriteRole.HEATING_RATED_POWER: ImportParamTarget("heating", "power_in_watt"),
            WriteRole.HEATING_HEAT_PUMP_POWER: ImportParamTarget("heating", "thermal_power_in_watt"),
            WriteRole.HEATING_SCOP_W35: ImportParamTarget("heating", "scop_en14825_w35"),
            WriteRole.HEATING_SCOP_W55: ImportParamTarget("heating", "scop_en14825_w55"),
            WriteRole.HEATING_BUFFER_VOLUME: ImportParamTarget("heating", "buffer_volume_in_liter"),
            WriteRole.HEATING_BACKUP_ROD_POWER: ImportParamTarget("heating", "heating_rod_power_in_watt"),
            WriteRole.DHW_STORAGE_VOLUME: ImportParamTarget("dhw", "volume_in_liter"),
            WriteRole.DHW_HEAT_TRANSFER_COEFFICIENT: ImportParamTarget(
                "dhw", "heat_transfer_coefficient_in_watt_per_m2_per_kelvin"
            ),
            WriteRole.PV_POWER: ImportParamTarget("pv", "power_in_watt", instance="pv_system"),
            WriteRole.PV_AZIMUTH: ImportParamTarget("pv", "azimuth_in_degree", instance="pv_system"),
            WriteRole.PV_TILT: ImportParamTarget("pv", "tilt_in_degree", instance="pv_system"),
            WriteRole.BATTERY_CAPACITY: ImportParamTarget("battery", "capacity_in_kwh", instance="battery"),
            WriteRole.BATTERY_POWER: ImportParamTarget("battery", "power_in_watt", instance="battery"),
            WriteRole.GAS_METER_SUPPLY: ImportParamTarget("gas", "gas_supply"),
            WriteRole.SOLAR_AREA: ImportParamTarget("solar", "area_in_m2"),
            WriteRole.SOLAR_AZIMUTH: ImportParamTarget("solar", "azimuth_in_degree"),
            WriteRole.SOLAR_TILT: ImportParamTarget("solar", "tilt_in_degree"),
        }
    )

    def __init__(self, names: SystemNames) -> None:
        """Build the composed role table for one composed base file's component addresses."""
        self._names = names
        self._site_fields: Dict[WriteRole, FieldTarget] = {
            WriteRole.SITE_BUILDING_ROOF_U_VALUE: FieldTarget(names.building, "roof_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_FACADE_U_VALUE: FieldTarget(names.building, "facade_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_FLOOR_U_VALUE: FieldTarget(names.building, "floor_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_WINDOW_U_VALUE: FieldTarget(names.building, "window_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_DOOR_U_VALUE: FieldTarget(names.building, "door_u_value_in_watt_per_m2_per_kelvin"),
            WriteRole.SITE_BUILDING_ROOF_AREA: FieldTarget(names.building, "roof_area_in_m2"),
            WriteRole.SITE_BUILDING_FACADE_AREA: FieldTarget(names.building, "facade_area_in_m2"),
            WriteRole.SITE_BUILDING_FLOOR_AREA: FieldTarget(names.building, "floor_area_in_m2"),
            WriteRole.SITE_BUILDING_WINDOW_AREA: FieldTarget(names.building, "window_area_in_m2"),
            WriteRole.SITE_BUILDING_DOOR_AREA: FieldTarget(names.building, "door_area_in_m2"),
            WriteRole.SITE_ROOM_SET_TEMPERATURE: FieldTarget(names.room_thermostat, "set_heating_temperature_in_celsius"),
            WriteRole.SITE_EMITTER_HEATING_SYSTEM: FieldTarget(names.heat_distribution_controller, "heating_system"),
            WriteRole.SITE_EMITTER_DESIGN_LOAD: FieldTarget(names.heat_distribution_controller, "emitter_design_load_in_watt"),
            WriteRole.SITE_EMITTER_DESIGN_SUPPLY_CLASS: FieldTarget(
                names.heat_distribution_controller, "emitter_design_supply_class"
            ),
        }
        self._realized_fields = TwinRoleTable(names)

    @property
    def names(self) -> SystemNames:
        """Return the expanded component addresses this table targets."""
        return self._names

    def field_target(self, role: WriteRole, *, generator_class: Optional[str] = None) -> FieldTarget:
        """Return the expanded component and config attribute name for reading realized configurations."""
        return self._realized_fields.field_target(role, generator_class=generator_class)

    def site_field_target(self, role: WriteRole) -> Optional[FieldTarget]:
        """Return the site component field target when *role* writes a top-level site component."""
        return self._site_fields.get(role)

    def import_param_target(self, role: WriteRole) -> Optional[ImportParamTarget]:
        """Return the import parameter target when *role* writes an assembly parameter."""
        return self.IMPORT_PARAMS.get(role)

    def constructor_target(self, role: WriteRole) -> ConstructorSwap:
        """Return the constructor swap one constructor role maps to."""
        return self.CONSTRUCTORS[role]

    def target_of(
        self,
        role: WriteRole,
        *,
        argument: Optional[str] = None,
        generator_class: Optional[str] = None,
        instance: Optional[str] = None,
    ) -> str:
        """Return the mapping-report target string for one role in a composed file, of one named instance where given.

        Example: the array ``azimuth_180_tilt_30`` takes its power at ``imports.pv.instances.azimuth_180_tilt_30.power_in_watt``.
        """
        del generator_class
        if role in self.CONSTRUCTORS:
            swap = self.constructor_target(role)
            if argument is None:
                raise ValueError(f"constructor role {role.value!r} requires an argument name")
            return self._names.constructor_target(swap.component_key, swap.constructor, argument)
        if role in self.PRESENCE_IMPORTS:
            return DocumentPaths.import_presence(self.PRESENCE_IMPORTS[role][0])
        if role is WriteRole.PV_INSTALLATION_YEAR and instance is not None:
            return DocumentPaths.import_installation_year("pv", instance)
        if role in self.IMPORT_PLACES:
            return self.IMPORT_PLACES[role]
        if role in self.IMPORT_PARAMS:
            return self.IMPORT_PARAMS[role].of_instance(instance).location()
        return self._site_fields[role].report_target()

    @classmethod
    def composed_report_target(cls, role: WriteRole, *, argument: Optional[str] = None, instance: Optional[str] = None) -> str:
        """Return the composed-file mapping-report target string for one role."""
        return cls(ComposedNames.SHARED).target_of(role, argument=argument, instance=instance)

    #: House-block field name -> composed report target for solar thermal collector faces.
    SOLAR_FIELD_TARGETS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "area_m2": IMPORT_PARAMS[WriteRole.SOLAR_AREA].location(),
            "azimuth": IMPORT_PARAMS[WriteRole.SOLAR_AZIMUTH].location(),
            "tilt": IMPORT_PARAMS[WriteRole.SOLAR_TILT].location(),
        }
    )

    def all_roles(self) -> Tuple[WriteRole, ...]:
        """Return every role mapped by this table."""
        return tuple(
            list(self._site_fields.keys())
            + list(self.IMPORT_PARAMS.keys())
            + list(self.CONSTRUCTORS.keys())
            + list(self.PRESENCE_IMPORTS.keys())
            + list(self.IMPORT_PLACES.keys())
        )


class RoleWriter:
    """Applies logical role writes to a :class:`SystemEditor` through a :class:`TwinRoleTable`.

    Translation stages call this writer with :class:`WriteRole` values instead of component keys
    and field names, keeping edits, report targets, and existence checks consistent in one place.

    Args:
        editor: Mutable working copy of the base energy-system document.
        base_file_name: File name of the base document, used in error messages.
        edits: Mutable edit log appended on every write, swap, or selection.
        table: Role-to-target mapping table; defaults to :class:`TwinRoleTable` for *base_file_name*.
    """

    def __init__(
        self,
        editor: SystemEditor,
        base_file_name: str,
        edits: List[Edit],
        table: Optional[Union[ComposedRoleTable, TwinRoleTable]] = None,
    ) -> None:
        """Store the editor, edit log, and target table (composed for ``.composed`` bases, twin otherwise)."""
        self._editor = editor
        self._base_file_name = base_file_name
        self._edits = edits
        self._table: Union[ComposedRoleTable, TwinRoleTable]
        if table is not None:
            self._table = table
        elif SystemNames.twin_stem(base_file_name) in SystemNames.COMPOSED_GENERATOR_BY_STEM:
            self._table = ComposedRoleTable(SystemNames.for_composed(base_file_name))
        else:
            self._table = TwinRoleTable(SystemNames.for_twin(base_file_name))
        self._writes: Dict[str, WriteProvenance] = {}

    def provenance(self) -> Tuple[WriteProvenance, ...]:
        """Return one :class:`WriteProvenance` per written field, constructor argument, or variant, sorted by field."""
        return tuple(self._writes[field] for field in sorted(self._writes))

    def _record_provenance(self, field: str, value: Any, provenance: ProvenanceSpec) -> None:
        """Store or overwrite the provenance record for one written target."""
        self._writes[field] = WriteProvenance(
            field=field,
            value=value,
            origin=provenance.origin,
            sources=MappingProxyType(dict(provenance.sources)),
            rule=provenance.rule,
        )

    @property
    def names(self) -> SystemNames:
        """Return the component names of the target system."""
        return self._table.names

    @property
    def table(self) -> Union[ComposedRoleTable, TwinRoleTable]:
        """Return the role-to-target mapping table."""
        return self._table

    def generator_class_name(self) -> str:
        """Return the short Python class name of the base file's heat generator component."""
        if isinstance(self._table, ComposedRoleTable):
            import_key, member = self._table.names.generator.split("-", 1)
            assembly = default_assembly_resolver().resolve(self._editor.import_entry(import_key).assembly, DocumentPaths.import_assembly(import_key))
            return assembly.model.components[member].entry.class_path.rsplit(".", 1)[-1]
        return self._editor.entry(self._table.names.generator).class_path.rsplit(".", 1)[-1]

    def field_target(self, role: WriteRole) -> FieldTarget:
        """Resolve one field role to its component and field name in this twin."""
        generator_class = self.generator_class_name() if role is WriteRole.HEATING_RATED_POWER else None
        return self._table.field_target(role, generator_class=generator_class)

    def target_of(self, role: WriteRole, *, argument: Optional[str] = None, instance: Optional[str] = None) -> str:
        """Return the mapping-report target string for one role.

        Args:
            role: The logical write role.
            argument: Constructor argument name when *role* is a constructor swap role.
            instance: The named instance of the import the role writes to, or None for the base file's one.

        Returns:
            The report target string, such as ``"Building.config.roof_area_in_m2"`` or
            ``"Weather.constructor.for_location.location"``.
        """
        generator_class = self.generator_class_name() if role is WriteRole.HEATING_RATED_POWER else None
        if isinstance(self._table, ComposedRoleTable):
            return self._table.target_of(role, argument=argument, generator_class=generator_class, instance=instance)
        return self._table.target_of(role, argument=argument, generator_class=generator_class)

    def write(
        self,
        role: WriteRole,
        value: Any,
        *,
        source: str,
        note: str,
        provenance: ProvenanceSpec,
        instance: Optional[str] = None,
    ) -> bool:
        """Write one config value by role, log the edit and provenance, and return whether the target exists.

        Args:
            role: The logical field role to write.
            value: The value to write into the component's config block.
            source: Request path or default description that asked for the edit.
            note: Human-readable explanation recorded on the edit.
            provenance: How the value was obtained from the request.
            instance: The named instance of the import that takes the value, or None for the base file's one.

        Returns:
            ``True`` when the target component exists in the selected world and was written;
            ``False`` when the base file has no such component.
        """
        if isinstance(self._table, ComposedRoleTable):
            return self._write_composed(self._table, role, value, source=source, note=note, provenance=provenance, instance=instance)
        target = self.field_target(role)
        if not self._editor.has(target.component):
            return False
        self._editor.set_config(target.component, target.field_name, value)
        self._edits.append(
            Edit(
                kind=EditKind.CONFIG_VALUE,
                location=DocumentPaths.config_field(target.component, target.field_name),
                value=value,
                source=source,
                note=note,
            )
        )
        self._record_provenance(target.report_target(), value, provenance)
        return True

    def _write_composed(
        self, table: ComposedRoleTable, role: WriteRole, value: Any, *, source: str, note: str, provenance: ProvenanceSpec, instance: Optional[str],
    ) -> bool:
        """Apply one role write to a composed document, as :meth:`write` describes it.

        Example: the heat pump's rated power becomes the parameter ``thermal_power_in_watt`` of the import ``heating``;
        the boiler's type becomes another heating assembly, since each assembly holds one type of boiler.
        """
        if role is WriteRole.PV_LOCATION:
            return False
        param, site_target = table.import_param_target(role), table.site_field_target(role)
        param = None if param is None else param.of_instance(instance)
        if site_target is not None:
            if not self._editor.has(site_target.component):
                return False
            self._editor.set_config(site_target.component, site_target.field_name, value)
            kind, location = EditKind.CONFIG_VALUE, DocumentPaths.config_field(site_target.component, site_target.field_name)
        elif not self._editor.has_import(param.import_key if param is not None else ComposedRoleTable.HEATING_IMPORT):
            return False
        elif param is not None:
            self._editor.set_import_parameter(param.import_key, param.parameter, value, instance_key=param.instance)
            kind, location = EditKind.IMPORT_PARAMETER, param.location()
        elif role is WriteRole.PV_INSTALLATION_YEAR:
            self._editor.set_import_installation_year("pv", int(value), instance_key=instance)
            kind, location = EditKind.IMPORT_INSTALLATION_YEAR, table.target_of(role, instance=instance)
        elif role is WriteRole.HEATING_INSTALLATION_YEAR:
            self._editor.set_import_installation_year(ComposedRoleTable.HEATING_IMPORT, int(value))
            kind, location = EditKind.IMPORT_INSTALLATION_YEAR, table.target_of(role)
        elif role is WriteRole.HEATING_BOILER_TYPE:
            value = ComposedRoleTable.BOILER_ASSEMBLIES[(self._editor.import_entry(ComposedRoleTable.HEATING_IMPORT).assembly, str(value))]
            self._editor.set_import_assembly(ComposedRoleTable.HEATING_IMPORT, value)
            kind, location = EditKind.IMPORT_ASSEMBLY, table.target_of(role)
        else:
            raise KeyError(f"a composed file has no value the role {role.value!r} is written to")
        self._edits.append(Edit(kind=kind, location=location, value=value, source=source, note=note))
        self._record_provenance(site_target.report_target() if site_target is not None else location, value, provenance)
        return True

    def write_or_fail(
        self,
        role: WriteRole,
        value: Any,
        *,
        option: str,
        note: str,
        provenance: ProvenanceSpec,
    ) -> str:
        """Write one heating rating role or raise :class:`TranslateError` if the target is absent.

        Args:
            role: The logical field role to write.
            value: The rating value to write.
            option: Catalogue option name under ``heating_system.<option>``.
            note: Human-readable explanation recorded on the edit.
            provenance: How the value was obtained from the request.

        Returns:
            The mapping-report target string of the written field.

        Raises:
            TranslateError: When the twin lacks the component promised for *role*.
        """
        source = f"heating_system.{option}"
        if not self.write(role, value, source=source, note=note, provenance=provenance):
            target_name = self.target_of(role)
            raise TranslateError(
                f"the base file {self._base_file_name} has no target {target_name} for {source}",
                "GeneratorRatings.line promises the component for this generator; give the base file one or change the line",
            )
        return self.target_of(role)

    def swap(
        self,
        role: WriteRole,
        arguments: Mapping[str, Any],
        *,
        source: str,
        note: str,
        provenance: Mapping[str, ProvenanceSpec],
    ) -> bool:
        """Replace a component's preset with its named constructor by role and log the edit and argument provenance.

        Args:
            role: The constructor role to swap.
            arguments: The constructor's arguments, by name.
            source: Request path that asked for the edit.
            note: Human-readable explanation recorded on the edit.
            provenance: How each argument was obtained from the request, by argument name.

        Returns:
            ``True`` when the target component exists and was swapped, ``False`` when the base file has none.

        Raises:
            KeyError: When an argument has no provenance.
        """
        swap = self._table.constructor_target(role)
        if not self._editor.has(swap.component_key):
            return False
        self._editor.swap_constructor(
            swap.component_key, swap.constructor, arguments, swap.removed_config_keys
        )
        self._edits.append(
            Edit(
                kind=EditKind.CONSTRUCTOR_SWAP,
                location=DocumentPaths.constructor_of(swap.component_key),
                value=dict(arguments),
                source=source,
                note=note,
            )
        )
        for arg_name, arg_value in arguments.items():
            self._record_provenance(self.target_of(role, argument=arg_name), arg_value, provenance[arg_name])
        return True

    def set_present(
        self,
        role: WriteRole,
        present: bool,
        *,
        source: str,
        note: str,
        provenance: ProvenanceSpec,
    ) -> str:
        """Select a presence variant option by role, log the edit and provenance, and return the chosen option.

        Args:
            role: A presence role such as :attr:`WriteRole.BATTERY_PRESENT`.
            present: ``True`` to enable the device's variant option, ``False`` to disable it.
            source: Request path that asked for the selection.
            note: Human-readable explanation recorded on the edit.
            provenance: How the value was obtained from the request.

        Returns:
            The selected option name in the grouped twin.
        """
        if isinstance(self._table, ComposedRoleTable):
            primary, dropped_keys, when_present, when_absent = self._table.PRESENCE_IMPORTS[role]
            option = when_present if present else when_absent
            if not present:
                self._editor.drop_imports(dropped_keys)
            loc = DocumentPaths.import_presence(primary)
            self._edits.append(Edit(kind=EditKind.IMPORT_PRESENCE, location=loc, value=option, source=source, note=note))
            self._record_provenance(loc, option, provenance)
            return option
        target = self._table.variant_target(role)
        option = target.when_present if present else target.when_absent
        self._editor.select_variant(target.variant, option)
        self._edits.append(
            Edit(
                kind=EditKind.VARIANT_SELECTION,
                location=DocumentPaths.variant_selection(target.variant),
                value=option,
                source=source,
                note=note,
            )
        )
        self._record_provenance(self.target_of(role), option, provenance)
        return option

    def rating_written_by(self, role: WriteRole) -> Optional[str]:
        """Return the ``heating_system.<option>`` name that wrote one field role, or ``None``."""
        if isinstance(self._table, ComposedRoleTable):
            location = self.target_of(role)
        else:
            target = self.field_target(role)
            location = DocumentPaths.config_field(target.component, target.field_name)
        prefix = "heating_system."
        for edit in self._edits:
            if edit.location == location and edit.source.startswith(prefix):
                return edit.source[len(prefix):]
        return None


class Targets:
    """HiSim component and config field names written by the translator, spelled once."""

    BUILDING: ClassVar[str] = ComposedNames.SHARED.building
    ROOM_THERMOSTAT: ClassVar[str] = ComposedNames.SHARED.room_thermostat
    WEATHER: ClassVar[str] = ComposedNames.SHARED.weather
    OCCUPANCY: ClassVar[str] = ComposedNames.SHARED.occupancy
    PV: ClassVar[str] = ComposedNames.SHARED.pv
    DHW_STORAGE: ClassVar[str] = ComposedNames.SHARED.dhw_storage

    HEAT_DISTRIBUTION_CONTROLLER: ClassVar[str] = ComposedNames.SHARED.heat_distribution_controller
    SOLAR_THERMAL: ClassVar[str] = ComposedNames.SHARED.solar_thermal
    BATTERY: ClassVar[str] = ComposedNames.SHARED.battery

    ELECTRICITY_MANAGEMENT: ClassVar[str] = TwinRoleTable.VARIANTS[WriteRole.BATTERY_PRESENT].variant
    WITH_BATTERY: ClassVar[str] = TwinRoleTable.VARIANTS[WriteRole.BATTERY_PRESENT].when_present
    METERED_DIRECTLY: ClassVar[str] = TwinRoleTable.VARIANTS[WriteRole.BATTERY_PRESENT].when_absent

    HEATING_SYSTEM: ClassVar[str] = "heating_system"
    SET_HEATING_TEMPERATURE: ClassVar[str] = "set_heating_temperature_in_celsius"
    POWER_IN_WATT: ClassVar[str] = "power_in_watt"
    AZIMUTH: ClassVar[str] = "azimuth"
    TILT: ClassVar[str] = "tilt"
    LOCATION: ClassVar[str] = "location"
    STORAGE_VOLUME: ClassVar[str] = "volume_heating_water_storage_in_liter"
    STORAGE_HEAT_TRANSFER: ClassVar[str] = "heat_transfer_coefficient_in_watt_per_m2_per_kelvin"
    BATTERY_CAPACITY: ClassVar[str] = "custom_battery_capacity_generic_in_kilowatt_hour"
    BATTERY_INVERTER: ClassVar[str] = "custom_pv_inverter_power_generic_in_watt"
    COLLECTOR_AREA: ClassVar[str] = "area_m2"
    FLOW_TEMPERATURE: ClassVar[str] = "flow_temperature_in_celsius"
    STANDARDIZED_SCOP_W35: ClassVar[str] = "standardized_scop_en14825_w35"
    STANDARDIZED_SCOP_W55: ClassVar[str] = "standardized_scop_en14825_w55"
    HEATING_ROD_POWER: ClassVar[str] = "heating_rod_rated_electrical_power_in_watt"
    BUFFER_STORAGE: ClassVar[str] = ComposedNames.SHARED.buffer_storage
    RATED_POWER_BY_CLASS: ClassVar[Mapping[str, str]] = TwinRoleTable.RATED_POWER_BY_CLASS
    INSTALLATION_YEAR: ClassVar[str] = "installation_year"
    BOILER_TYPE: ClassVar[str] = "boiler_type"
    DOMESTIC_HOT_WATER: ClassVar[str] = "with_domestic_hot_water_preparation"

    PERCENT: ClassVar[float] = 100.0

    @classmethod
    def element_u_value(cls, element: ThermalElement) -> str:
        """Return the ``Building`` config field carrying one element's U-value."""
        return f"{element.value}_u_value_in_watt_per_m2_per_kelvin"

    @classmethod
    def element_area(cls, element: ThermalElement) -> str:
        """Return the ``Building`` config field carrying one element's area."""
        return f"{element.value}_area_in_m2"

    @classmethod
    def describe(cls, component: str, field_name: str) -> str:
        """Return the ``Component.config.field`` string the mapping report carries as a target."""
        return f"{component}.config.{field_name}"

    @classmethod
    def describe_constructor(cls, component: str, constructor: str, argument: str) -> str:
        """Return the ``Component.constructor.name.argument`` string the report carries."""
        return f"{component}.constructor.{constructor}.{argument}"

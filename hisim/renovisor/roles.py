"""Role-based target mapping, system names, and writer for RenoVisor energy-system translations."""

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, ClassVar, Dict, List, Mapping, NamedTuple, Optional, Tuple

from hisim.renovisor.translate_editor import (
    ConstructorSwap,
    ConstructorSwaps,
    DocumentPaths,
    Edit,
    EditKind,
    SystemEditor,
    TranslateError,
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
    PV_POWER = "pv.power_in_watt"
    PV_AZIMUTH = "pv.azimuth"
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

    #: Default heat-pump component name used in static report targets before a twin is chosen.
    TWIN_HEAT_PUMP: ClassVar[str] = "MoreAdvancedHeatPumpHPLib"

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
            WriteRole.PV_POWER: FieldTarget(names.pv, "power_in_watt"),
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
        table: Optional[TwinRoleTable] = None,
    ) -> None:
        """Store the editor, edit log, and target table."""
        self._editor = editor
        self._base_file_name = base_file_name
        self._edits = edits
        self._table = table if table is not None else TwinRoleTable(SystemNames.for_twin(base_file_name))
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
    def table(self) -> TwinRoleTable:
        """Return the role-to-target mapping table."""
        return self._table

    def generator_class_name(self) -> str:
        """Return the short Python class name of the twin's heat generator component."""
        return self._editor.entry(self._table.names.generator).class_path.rsplit(".", 1)[-1]

    def field_target(self, role: WriteRole) -> FieldTarget:
        """Resolve one field role to its component and field name in this twin."""
        generator_class = self.generator_class_name() if role is WriteRole.HEATING_RATED_POWER else None
        return self._table.field_target(role, generator_class=generator_class)

    def target_of(self, role: WriteRole, *, argument: Optional[str] = None) -> str:
        """Return the mapping-report target string for one role.

        Args:
            role: The logical write role.
            argument: Constructor argument name when *role* is a constructor swap role.

        Returns:
            The report target string, such as ``"Building.config.roof_area_in_m2"`` or
            ``"Weather.constructor.for_location.location"``.
        """
        generator_class = self.generator_class_name() if role is WriteRole.HEATING_RATED_POWER else None
        return self._table.target_of(role, argument=argument, generator_class=generator_class)

    def write(
        self,
        role: WriteRole,
        value: Any,
        *,
        source: str,
        note: str,
        provenance: ProvenanceSpec,
    ) -> bool:
        """Write one config value by role, log the edit and provenance, and return whether the target exists.

        Args:
            role: The logical field role to write.
            value: The value to write into the component's config block.
            source: Request path or default description that asked for the edit.
            note: Human-readable explanation recorded on the edit.
            provenance: How the value was obtained from the request.

        Returns:
            ``True`` when the target component exists in the selected world and was written;
            ``False`` when the base file has no such component.
        """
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
        target = self.field_target(role)
        if not self.write(role, value, source=source, note=note, provenance=provenance):
            raise TranslateError(
                f"the twin {self._base_file_name} has no {target.component} for {source}",
                "GeneratorRatings.line promises the component for this generator; give the twin one or change the line",
            )
        return target.report_target()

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
        target = self.field_target(role)
        location = DocumentPaths.config_field(target.component, target.field_name)
        prefix = "heating_system."
        for edit in self._edits:
            if edit.location == location and edit.source.startswith(prefix):
                return edit.source[len(prefix):]
        return None


class Targets:
    """HiSim component and config field names written by the translator, spelled once."""

    BUILDING: ClassVar[str] = TwinNames.SHARED.building
    ROOM_THERMOSTAT: ClassVar[str] = TwinNames.SHARED.room_thermostat
    WEATHER: ClassVar[str] = TwinNames.SHARED.weather
    OCCUPANCY: ClassVar[str] = TwinNames.SHARED.occupancy
    PV: ClassVar[str] = TwinNames.SHARED.pv
    DHW_STORAGE: ClassVar[str] = TwinNames.SHARED.dhw_storage

    HEAT_DISTRIBUTION_CONTROLLER: ClassVar[str] = TwinNames.SHARED.heat_distribution_controller
    SOLAR_THERMAL: ClassVar[str] = TwinNames.SHARED.solar_thermal
    BATTERY: ClassVar[str] = TwinNames.SHARED.battery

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
    BUFFER_STORAGE: ClassVar[str] = TwinNames.SHARED.buffer_storage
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

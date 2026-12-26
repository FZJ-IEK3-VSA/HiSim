"""Contract tests over every config class in ``hisim.components`` that declares sizing.

These are repository-wide invariants rather than tests of one module: they scan every
component module, collect the config classes that declare a named builder or contribute
sizing facts, and check the promises that only break when two *different* modules disagree
— a fact name claimed by two unrelated classes, a preset that cannot be built, a sibling
read that names a field nobody declares, a preset name that is not in wire format.

A single module of ``hisim.components`` failing to import (an optional third-party
dependency, typically) must not silently shrink the scanned set, so the import failures are
collected and reported by their own test instead of being swallowed.
"""

import ast
import dataclasses
import importlib
import inspect
import pkgutil
import re
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Set, Tuple

import pytest

from hisim.config import (
    Cardinality,
    FactContribution,
    Size,
    SizingLaw,
    SizingLawFormatter,
    constructors_of,
    presets_of,
    sizable_fields,
)
from hisim.config.laws import _FunctionLaw
from hisim.config.sizing import _resolution_order  # the kernel's intra-config ordering check


class ComponentConfigScan:
    """The one scan of ``hisim.components`` these contract tests share.

    Importing every component module takes a moment and has import-time side effects
    (config classes assign their ``SIZING_CONTRIBUTIONS`` on import), so it happens once
    here and the results — the config classes found and the modules that refused to import
    — are handed to the individual tests.
    """

    #: Instance name handed to a preset builder purely to check that it builds and that it
    #: uses the argument; deliberately unmistakable, so a leak into a result is obvious.
    PROBE_NAME: str = "ContractProbe"

    #: Third-party packages HiSim does not require: a component module that imports one of
    #: them may legitimately be missing from the scan on a machine without it. Anything else
    #: failing to import is a defect, not an environment.
    OPTIONAL_DEPENDENCIES: Tuple[str, ...] = ("wetterdienst",)

    #: Rule 1 of the preset naming convention: a wire name is snake_case, lower-case words
    #: joined by single underscores. Checked separately from :attr:`RATING_SUFFIX` so that a
    #: capitalised name and a name full of digits fail with different messages.
    SNAKE_CASE: "re.Pattern[str]" = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")

    #: Rule 2: a wire name carries no digits except in one trailing rating suffix, which
    #: marks a concrete catalogue device (``oil_12kw``, ``standard_5kwh``). Anything else
    #: numeric in a name is a value that belongs in a field, not in the wire format.
    RATING_SUFFIX: "re.Pattern[str]" = re.compile(r"^[a-z]+(_[a-z]+)*(_[0-9]+[a-z]+)?$")

    #: Rule 2's one sanctioned exception, as ``"<ConfigClass>.<preset>"``: a preset named
    #: after a real catalogue device carries that device's designation, digits and all, and
    #: no rating suffix can spell it. ``vitocal_300_a`` is Viessmann's Vitocal 300-A, the one
    #: machine the generic heat pump's device database is keyed to in the fleet, and
    #: ``samsung_ac120`` is Samsung's AC120HBHFKH/SA - AC120HCAFKH/SA out of the smart-devices
    #: catalogue. Listing the exemption here is what keeps rule 2 strict: a number that is a
    #: *value* still fails, because it will not be in this tuple.
    CATALOGUE_DEVICE_PRESETS: Tuple[str, ...] = (
        "GenericHeatPumpConfig.vitocal_300_a",
        "AirConditionerConfig.samsung_ac120",
    )

    #: Rule 5 (with amendment A1 of the naming supplement): ``standard`` is reserved for a
    #: class with exactly one defensible preset, and survives a second one only when that
    #: sibling is its own rating variant, ``standard_<rating>``.
    STANDARD_NAME: str = "standard"

    @staticmethod
    def collect() -> Tuple[List[type], List[Tuple[str, str]]]:
        """Imports every component module and returns its sizing-declaring config classes.

        Returns:
            The config classes declaring a preset, a named constructor or a fact
            contribution, in a stable order, together with ``(module, error)`` pairs for the
            modules that could not be imported at all.
        """
        import hisim.components as components_package

        failures: List[Tuple[str, str]] = []
        modules = []
        for info in pkgutil.walk_packages(components_package.__path__, components_package.__name__ + "."):
            try:
                modules.append(importlib.import_module(info.name))
            except Exception as error:  # pylint: disable=broad-except
                failures.append((info.name, f"{type(error).__name__}: {error}"))
        found: Dict[str, type] = {}
        for module in modules:
            for _name, candidate in inspect.getmembers(module, inspect.isclass):
                if not dataclasses.is_dataclass(candidate):
                    continue
                if candidate.__module__ != module.__name__:
                    continue
                has_builders = bool(presets_of(candidate)) or bool(constructors_of(candidate))
                has_facts = bool(getattr(candidate, FactContribution.CLASS_ATTRIBUTE, ()))
                if has_builders or has_facts:
                    found[f"{candidate.__module__}.{candidate.__qualname__}"] = candidate
        return [found[key] for key in sorted(found)], failures

    @staticmethod
    def laws_of(config_class: type) -> Dict[str, SizingLaw]:
        """All laws that can govern a field of the class: the declared ones plus preset overrides.

        A preset may replace one field's law by assigning a ``SizingLaw`` as the field value,
        so checking only the class declarations would miss exactly the laws an author is
        most likely to get wrong.
        """
        laws = dict(sizable_fields(config_class))
        for name, builder in presets_of(config_class).items():
            instance = builder.build(ComponentConfigScan.PROBE_NAME)
            for field_name in sizable_fields(config_class):
                value = getattr(instance, field_name)
                if isinstance(value, SizingLaw):
                    laws[f"{field_name}@{name}"] = value
        return laws


class InterchangeableProviders:
    """The facts that more than one config class is *allowed* to declare, and by whom.

    Two classes declaring the same fact name is normally a collision: a scenario holding
    both would force every consumer to say which one it means, for two facts that only look
    alike. The exception is a family of interchangeable devices — a heating generator is a
    heating generator, whichever fuel it burns — and that exception must be written down
    here rather than discovered when a scenario stops resolving.
    """

    #: Fact name → the config classes sanctioned to declare it. The heating-generator
    #: family shares its power band because exactly one of its members is present in a
    #: scenario and every consumer of the band is indifferent to which. The fuel facts are
    #: shared for the same reason one step further on: the meter accounts whatever the one
    #: generator delivers, be that a burnt fuel or heat off a network. The design-supply class is
    #: shared by the generators with a water circuit: the heat-distribution controller designs its
    #: emitters for whichever one feeds it.
    ALLOWED: ClassVar[Dict[str, Set[str]]] = {
        "maximal_thermal_power_in_watt": {
            "GenericBoilerConfig",
            "MoreAdvancedHeatPumpHPLibConfig",
            "ElectricHeatingConfig",
            "DistrictHeatingConfig",
        },
        "minimal_thermal_power_in_watt": {"GenericBoilerConfig"},
        "energy_carrier": {"GenericBoilerConfig", "DistrictHeatingConfig"},
        "heating_value_of_fuel_in_kwh_per_liter": {"GenericBoilerConfig", "DistrictHeatingConfig"},
        "fuel_density_in_kg_per_m3": {"GenericBoilerConfig", "DistrictHeatingConfig"},
        "generator_design_supply_class": {
            "GenericBoilerConfig",
            "MoreAdvancedHeatPumpHPLibConfig",
            "DistrictHeatingConfig",
        },
        "storage_heat_capacity_in_joule_per_kelvin": {
            "SimpleHotWaterStorageConfig",
            "StratifiedHotWaterStorageConfig",
        },
    }


class PilotWireFormat:
    """The literal preset, constructor and fact names of the converted classes.

    Preset names, constructor names and fact names are wire format: a scenario file spells
    them out, so a rename is a breaking change for every file already written. Repeating them here as
    literals makes a rename fail loudly in one obvious place instead of silently changing
    what a stored scenario means.
    """

    #: Config class name → its preset names in declaration order, canonical first. Two
    #: different classes are both called ``CHPConfig`` -- the non-modulating generic CHP and
    #: the modulating fuel cell -- so those two are keyed by module and class together; every
    #: other name is unique in the repository and stays bare.
    PRESET_NAMES: ClassVar[Dict[str, Tuple[str, ...]]] = {
        "GenericBoilerConfig": (
            "condensing_gas",
            "condensing_gas_12kw",
            "oil",
            "oil_12kw",
            "pellets",
            "wood_chips",
            "hydrogen",
        ),
        "GenericBoilerControllerConfig": ("modulating", "on_off"),
        "HeatDistributionConfig": ("building_derived",),
        "HeatDistributionControllerConfig": ("building_derived",),
        "EMSConfig": ("optimize_own_consumption",),
        "BuildingConfig": ("german_single_family_home",),
        "WeatherConfig": ("aachen",),
        "LpgHouseholdConfig": ("couple_both_at_work",),
        "ElectricityMeterConfig": ("standard",),
        "PVSystemConfig": ("rooftop",),
        "BatteryConfig": ("sized_to_pv",),
        "GasMeterConfig": ("standard",),
        "FuelMeterConfig": ("standard",),
        "HeatingMeterConfig": ("standard",),
        "SimpleDHWStorageConfig": ("standard",),
        "StratifiedDHWStorageConfig": ("standard",),
        "SimpleHotWaterStorageConfig": ("buffer",),
        "StratifiedHotWaterStorageConfig": ("buffer",),
        "MoreAdvancedHeatPumpHPLibConfig": ("air_water",),
        "ElectricHeatingConfig": ("resistive",),
        "DistrictHeatingConfig": ("standard",),
        "GenericHeatPumpConfig": ("vitocal_300_a",),
        "GenericHeatPumpControllerConfig": ("standard",),
        "ElectricHeatingControllerConfig": ("standard",),
        "MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig": ("standard",),
        "MoreAdvancedHeatPumpHPLibControllerDHWConfig": ("standard",),
        "DistrictHeatingControllerConfig": ("standard",),
        "AirConditionerConfig": ("samsung_ac120",),
        "AirConditionerControllerConfig": ("standard",),
        "SimpleAirConditionerConfig": ("standard",),
        "SimpleAirConditionerControllerConfig": ("standard",),
        "SolarThermalSystemConfig": ("flat_plate",),
        "SolarThermalSystemControllerConfig": ("standard",),
        "NightSetbackConfig": ("standard",),
        "RoomThermostatConfig": ("reference_band",),
        "generic_chp.CHPConfig": ("gas", "hydrogen"),
        "advanced_fuel_cell.CHPConfig": ("hydrogen",),
        "L1CHPControllerConfig": ("gas", "hydrogen", "gas_with_buffer", "hydrogen_with_buffer"),
        "IdealizedHeaterConfig": ("standard",),
        "SimpleHeatSourceConfig": (
            "constant_thermal_power",
            "constant_temperature",
            "near_surface_brine",
        ),
        "SumBuilderConfig": ("standard",),
        "TransformerConfig": ("standard",),
        "CarConfig": ("electric", "diesel"),
        "CarDrivingConfig": (),
        "CarBatteryConfig": ("standard",),
        "CSVLoaderConfig": (),
        "ChargingStationConfig": (),
        "ElectrolyzerConfig": ("alkaline",),
        "ElectrolyzerControllerConfig": ("standard",),
        "PTXControllerConfig": (),
        "XTPControllerConfig": ("standard",),
        "FuelCellConfig": ("pem",),
        "FuelCellControllerConfig": ("pem",),
        "ElectrolyzerWithStorageConfig": ("standard",),
        "ElectrolyzerWithHydrogenStorageConfig": ("standard",),
        "ExampleComponentConfig": ("standard",),
        "ComponentNameConfig": ("standard",),
        "ExampleTransformerConfig": ("standard",),
        "SimpleStorageConfig": ("thermal",),
        "SimpleControllerConfig": ("standard",),
    }

    #: Config class name → its named constructors, in declaration order. A constructor's
    #: wire name is its full method name, so it is as much a breaking change to rename as a
    #: preset name is.
    CONSTRUCTOR_NAMES: ClassVar[Dict[str, Tuple[str, ...]]] = {
        "GenericBoilerConfig": (),
        "GenericBoilerControllerConfig": (),
        "HeatDistributionConfig": (),
        "HeatDistributionControllerConfig": (),
        "EMSConfig": (),
        "BuildingConfig": ("for_tabula_code",),
        "WeatherConfig": ("for_location", "for_data_file"),
        "LpgHouseholdConfig": ("for_household",),
        "ElectricityMeterConfig": (),
        "PVSystemConfig": (),
        "BatteryConfig": (),
        "GasMeterConfig": (),
        "FuelMeterConfig": (),
        "HeatingMeterConfig": (),
        "SimpleDHWStorageConfig": (),
        "StratifiedDHWStorageConfig": (),
        "SimpleHotWaterStorageConfig": (),
        "StratifiedHotWaterStorageConfig": (),
        "MoreAdvancedHeatPumpHPLibConfig": (),
        "ElectricHeatingConfig": (),
        "DistrictHeatingConfig": (),
        "GenericHeatPumpConfig": ("for_device",),
        "GenericHeatPumpControllerConfig": (),
        "ElectricHeatingControllerConfig": (),
        "MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig": (),
        "MoreAdvancedHeatPumpHPLibControllerDHWConfig": (),
        "DistrictHeatingControllerConfig": (),
        "AirConditionerConfig": ("for_device", "for_building_load"),
        "AirConditionerControllerConfig": (),
        "SimpleAirConditionerConfig": (),
        "SimpleAirConditionerControllerConfig": (),
        "SolarThermalSystemConfig": (),
        "SolarThermalSystemControllerConfig": (),
        "NightSetbackConfig": (),
        "RoomThermostatConfig": (),
        "generic_chp.CHPConfig": (),
        "advanced_fuel_cell.CHPConfig": (),
        "L1CHPControllerConfig": (),
        "IdealizedHeaterConfig": (),
        "SimpleHeatSourceConfig": (),
        "SumBuilderConfig": (),
        "TransformerConfig": (),
        "CarConfig": (),
        "CarDrivingConfig": ("for_car",),
        "CarBatteryConfig": (),
        "CSVLoaderConfig": ("for_csv_file",),
        "ChargingStationConfig": ("for_charging_station_set",),
        "ElectrolyzerConfig": ("for_device",),
        "ElectrolyzerControllerConfig": ("for_device",),
        "PTXControllerConfig": ("for_device",),
        "XTPControllerConfig": (),
        "FuelCellConfig": (),
        "FuelCellControllerConfig": (),
        "ElectrolyzerWithStorageConfig": (),
        "ElectrolyzerWithHydrogenStorageConfig": (),
        "ExampleComponentConfig": (),
        "ComponentNameConfig": (),
        "ExampleTransformerConfig": (),
        "SimpleStorageConfig": (),
        "SimpleControllerConfig": (),
    }

    #: The scanned classes that legitimately ship no preset at all. Zero presets is a legal
    #: state and this tuple is where that decision is recorded rather than discovered.
    #: ``CarDrivingConfig`` is one: a preset takes nothing but the instance name, and a car's driving
    #: cannot be configured without naming the occupancy and the car whose LoadProfileGenerator
    #: result it publishes, so its builder has to be a constructor
    #: (D-23, 2026-08-31). ``CSVLoaderConfig`` has no default profile — every field of it is a
    #: parameter of the file it reads — and ``ChargingStationConfig`` no default station, the
    #: rating in a station set's name being its identity (D-24, 2026-09-11).
    #: ``PTXControllerConfig`` joined them in B7: all four of its loads come out of one row of
    #: the electrolyzer manufacturer table, so there is no default plant to name.
    CLASSES_WITHOUT_PRESETS: Tuple[str, ...] = (
        "CSVLoaderConfig",
        "CarDrivingConfig",
        "ChargingStationConfig",
        "PTXControllerConfig",
    )

    #: Config class name → the facts it contributes, in declaration order.
    FACT_NAMES: ClassVar[Dict[str, Tuple[str, ...]]] = {
        "GenericBoilerConfig": (
            "maximal_thermal_power_in_watt",
            "minimal_thermal_power_in_watt",
            "energy_carrier",
            "heating_value_of_fuel_in_kwh_per_liter",
            "fuel_density_in_kg_per_m3",
            "generator_design_supply_class",
        ),
        "HeatDistributionControllerConfig": (
            "water_mass_flow_rate_in_kg_per_second",
            "emitter_design_load_in_watt",
            "heat_distribution_system_type",
            "heat_distribution_cooling_enabled",
            "emitter_design_supply_temperature_in_celsius",
            "emitter_design_return_temperature_in_celsius",
        ),
        "BuildingConfig": (
            "heating_load_in_watt",
            "number_of_apartments",
            "conditioned_floor_area_in_m2",
            "roof_area_in_m2",
            "technical_room_location",
        ),
        "PVSystemConfig": ("pv_peak_power_in_watt",),
        "MoreAdvancedHeatPumpHPLibConfig": (
            "maximal_thermal_power_in_watt",
            "generator_design_supply_class",
            "minimum_running_time_in_seconds",
            "minimum_idle_time_in_seconds",
        ),
        "ElectricHeatingConfig": ("maximal_thermal_power_in_watt",),
        "DistrictHeatingConfig": (
            "maximal_thermal_power_in_watt",
            "energy_carrier",
            "heating_value_of_fuel_in_kwh_per_liter",
            "fuel_density_in_kg_per_m3",
            "generator_design_supply_class",
        ),
        "BatteryConfig": (),
        "GasMeterConfig": (),
        "FuelMeterConfig": (),
        "HeatingMeterConfig": (),
        "SimpleDHWStorageConfig": (),
        "StratifiedDHWStorageConfig": (),
        "SimpleHotWaterStorageConfig": ("storage_heat_capacity_in_joule_per_kelvin",),
        "StratifiedHotWaterStorageConfig": ("storage_heat_capacity_in_joule_per_kelvin",),
        "WeatherConfig": ("heating_reference_temperature_in_celsius",),
        "LpgHouseholdConfig": ("household_electricity_consumption_in_kwh_per_year",),
        "ElectricityMeterConfig": (),
        "GenericBoilerControllerConfig": (),
        "GenericHeatPumpConfig": (),
        "GenericHeatPumpControllerConfig": (),
        "ElectricHeatingControllerConfig": (),
        "MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig": (),
        "MoreAdvancedHeatPumpHPLibControllerDHWConfig": (),
        "DistrictHeatingControllerConfig": (),
        "AirConditionerConfig": (),
        "AirConditionerControllerConfig": (),
        "SimpleAirConditionerConfig": (),
        "SimpleAirConditionerControllerConfig": (),
        "SolarThermalSystemConfig": (),
        "SolarThermalSystemControllerConfig": (),
        "NightSetbackConfig": (),
        "RoomThermostatConfig": ("set_heating_temperature_in_celsius",),
        "generic_chp.CHPConfig": (),
        "advanced_fuel_cell.CHPConfig": (),
        "L1CHPControllerConfig": (),
        "IdealizedHeaterConfig": (),
        "SimpleHeatSourceConfig": (),
        "SumBuilderConfig": (),
        "TransformerConfig": (),
        "ElectrolyzerConfig": (),
        "ElectrolyzerControllerConfig": (),
        "PTXControllerConfig": (),
        "XTPControllerConfig": (),
        "FuelCellConfig": (),
        "FuelCellControllerConfig": (),
        "ElectrolyzerWithStorageConfig": (),
        "ElectrolyzerWithHydrogenStorageConfig": (),
        "ExampleComponentConfig": (),
        "ComponentNameConfig": (),
        "ExampleTransformerConfig": (),
        "SimpleStorageConfig": (),
        "SimpleControllerConfig": (),
    }


@pytest.fixture(name="scan", scope="module")
def fixture_scan() -> Tuple[List[type], List[Tuple[str, str]]]:
    """Runs the component scan once for the whole module."""
    return ComponentConfigScan.collect()


@pytest.mark.base
def test_every_component_module_imports(scan):
    """No component module fails to import except for a missing optional dependency.

    Failure mode caught: a module whose import breaks (a syntax error, a renamed symbol, a
    stale import) dropping its config classes out of every contract check below, so those
    checks keep passing while covering less and less. A module that needs a third-party
    package HiSim does not require is tolerated, because its absence is an environment and
    not a defect.
    """
    _classes, failures = scan
    unexpected = [
        f"{name}: {error}"
        for name, error in failures
        if not any(dependency in error for dependency in ComponentConfigScan.OPTIONAL_DEPENDENCIES)
    ]
    assert unexpected == [], "component modules failed to import: " + "; ".join(unexpected)


@pytest.mark.base
def test_the_scan_finds_the_converted_classes(scan):
    """The scan really sees the classes it is supposed to check.

    Failure mode caught: a scan that quietly matches nothing — every other contract test in
    this module would then pass over an empty set and prove nothing at all.
    """
    classes, _failures = scan
    names = {config_class.__name__ for config_class in classes}
    assert {
        "GenericBoilerConfig",
        "GenericBoilerControllerConfig",
        "HeatDistributionConfig",
        "HeatDistributionControllerConfig",
        "EMSConfig",
        "BuildingConfig",
        "WeatherConfig",
        "LpgHouseholdConfig",
        "ElectricityMeterConfig",
        "PVSystemConfig",
        "BatteryConfig",
        "GasMeterConfig",
        "FuelMeterConfig",
        "HeatingMeterConfig",
        "SimpleDHWStorageConfig",
        "StratifiedDHWStorageConfig",
        "SimpleHotWaterStorageConfig",
        "StratifiedHotWaterStorageConfig",
    } <= names


@pytest.mark.base
def test_no_two_classes_declare_the_same_fact_unless_they_are_interchangeable(scan):
    """A fact name is owned by one class, or by an explicitly sanctioned family.

    Failure mode caught: two unrelated classes computing different things under one fact
    name. A consumer would then be forced to disambiguate between two facts that were never
    the same quantity, and a scenario holding only one of them would bind to the wrong one.
    """
    classes, _failures = scan
    declarers: Dict[str, Set[str]] = {}
    for config_class in classes:
        for contribution in getattr(config_class, FactContribution.CLASS_ATTRIBUTE, ()):
            for fact in contribution.facts:
                declarers.setdefault(fact, set()).add(config_class.__name__)
    collisions = {fact: names for fact, names in declarers.items() if len(names) > 1}
    for fact, names in collisions.items():
        allowed = InterchangeableProviders.ALLOWED.get(fact)
        assert allowed is not None, (
            f"'{fact}' is declared by {sorted(names)}; either rename one of them or list the "
            "fact in InterchangeableProviders.ALLOWED with the family that shares it."
        )
        assert names <= allowed, f"'{fact}' is declared by {sorted(names - allowed)}, which is not in the family"


@pytest.mark.base
def test_the_batch_one_facts_have_exactly_the_provider_they_were_added_for(scan):
    """Each fact R2.1 added is declared by the generator it was added for, and by no one else.

    Failure mode caught: a fact landing on the wrong config — the roof area on the PV rather
    than on the building, say — which binds silently today (nothing reads it yet) and becomes
    a wrong number or an ambiguity only once the batch that reads it lands.

    The three fuel facts name two classes because a house's heat comes from one generator and
    the meter accounts whatever that generator delivers: a burnt fuel from the boiler, or heat
    off a network from the district-heating connection, which has no fuel and says so.

    ``heating_reference_temperature_in_celsius`` is here for the same reason although it predates
    the batch: D-21 moved it from the building to the weather, so which class declares it is the
    one thing about it that could silently go wrong, and three components read it.
    """
    expected = {
        "heating_reference_temperature_in_celsius": {"WeatherConfig"},
        "roof_area_in_m2": {"BuildingConfig"},
        "pv_peak_power_in_watt": {"PVSystemConfig"},
        "energy_carrier": {"GenericBoilerConfig", "DistrictHeatingConfig"},
        "heating_value_of_fuel_in_kwh_per_liter": {"GenericBoilerConfig", "DistrictHeatingConfig"},
        "fuel_density_in_kg_per_m3": {"GenericBoilerConfig", "DistrictHeatingConfig"},
    }
    declarers: Dict[str, Set[str]] = {}
    for config_class in scan[0]:
        for contribution in getattr(config_class, FactContribution.CLASS_ATTRIBUTE, ()):
            for fact in contribution.facts:
                declarers.setdefault(fact, set()).add(config_class.__name__)
    for fact, providers in expected.items():
        assert declarers.get(fact) == providers, f"'{fact}' is declared by {sorted(declarers.get(fact) or ())}"


@pytest.mark.base
def test_no_law_reads_one_and_many_of_the_same_fact(scan):
    """A law never asks for a single provider of a fact and for all of them at once.

    Failure mode caught: a law whose two reads of one fact mean different things — the
    engine would have to bind the same name twice with different cardinalities, and the
    author almost certainly meant only one of them.
    """
    for config_class in scan[0]:
        for field_name, sizing_law in ComponentConfigScan.laws_of(config_class).items():
            cardinalities: Dict[str, Set[Cardinality]] = {}
            for fact, cardinality in sizing_law.facts_read():
                cardinalities.setdefault(fact, set()).add(cardinality)
            both = [fact for fact, kinds in cardinalities.items() if len(kinds) > 1]
            assert both == [], f"{config_class.__name__}.{field_name} reads {both} with two cardinalities"


@pytest.mark.base
def test_every_sibling_read_names_a_real_field_and_no_config_has_a_read_cycle(scan):
    """``Self("field")`` names an existing field, and sibling reads never form a cycle.

    Failure mode caught: a typo in a sibling field name, or two fields reading each other,
    both of which turn into a resolution-time error deep inside a simulation run instead of
    being found by a scan over the declarations.
    """
    for config_class in scan[0]:
        known: Set[str] = {field.name for field in dataclasses.fields(config_class)}
        laws = sizable_fields(config_class)
        variants: List[Dict[str, SizingLaw]] = [dict(laws)]
        for builder in presets_of(config_class).values():
            instance = builder.build(ComponentConfigScan.PROBE_NAME)
            variant = dict(laws)
            for field_name in laws:
                value = getattr(instance, field_name)
                if isinstance(value, SizingLaw):
                    variant[field_name] = value
            variants.append(variant)
        for variant in variants:
            # raises on an unknown sibling name and on a cycle, naming class and fields
            _resolution_order(config_class, variant, known)


@pytest.mark.base
def test_every_preset_builds_from_its_argument_and_names_the_instance(scan):
    """Each preset builds without error and takes its component_id name from its argument.

    Failure mode caught: a preset that still hard-codes a component name — two instances of
    that class in one scenario would then share a name and the engine could not tell them
    apart — or a builder that raises, which nothing else would notice until a setup used it.
    """
    checked = 0
    for config_class in scan[0]:
        for name, builder in presets_of(config_class).items():
            instance = builder.build(ComponentConfigScan.PROBE_NAME)
            assert isinstance(instance, config_class), (
                f"{config_class.__name__}.{builder.method_name} built a {type(instance)}"
            )
            assert instance.component_id.name == ComponentConfigScan.PROBE_NAME, (
                f"{config_class.__name__}.{builder.method_name} ignores its name argument"
            )
            assert builder.method_name == f"preset_{name}", (
                f"{config_class.__name__}.{builder.method_name} does not spell its wire name '{name}'"
            )
            checked += 1
    assert checked > 0


@pytest.mark.base
def test_every_named_constructor_is_prefixed_and_takes_the_instance_name_first(scan):
    """A constructor is spelled ``for_``/``from_`` and takes ``name`` before its parameters.

    Failure mode caught: a constructor whose call site does not say that it is building a
    config (``BuildingConfig.tabula(...)``), or one that cannot be called by a scenario
    loader because its instance name is somewhere in the middle of its parameters.
    """
    for config_class in scan[0]:
        for name, builder in constructors_of(config_class).items():
            assert name == builder.method_name, f"{config_class.__name__}: constructor wire name is its method name"
            assert name.startswith(("for_", "from_")), f"{config_class.__name__}.{name} lacks the for_/from_ prefix"
            parameters = list(inspect.signature(builder.function).parameters)
            assert parameters[:2] == ["cls", "name"], f"{config_class.__name__}.{name} takes {parameters[:2]} first"


@pytest.mark.base
def test_every_preset_wire_name_follows_the_naming_convention(scan):
    """Wire names are snake_case, carry digits only in a rating suffix, and guard ``standard``.

    Failure mode caught: a camelCase, hyphenated or capitalised preset name reaching a
    scenario file, where it becomes a permanent spelling nobody may change; a number baked
    into a name that belongs in a field; or ``standard`` surviving next to a real second
    variant, where it stops saying anything about the configuration it names.

    A preset named after a real catalogue device spells that device's designation and so may
    carry digits a rating suffix cannot; each such name is listed in
    :attr:`ComponentConfigScan.CATALOGUE_DEVICE_PRESETS` rather than loosening the rule.
    """
    offenders: List[str] = []
    for config_class in scan[0]:
        names = list(presets_of(config_class))
        for name in names:
            if not ComponentConfigScan.SNAKE_CASE.match(name):
                offenders.append(f"{config_class.__name__}.preset_{name} is not snake_case")
            elif (
                not ComponentConfigScan.RATING_SUFFIX.match(name)
                and f"{config_class.__name__}.{name}" not in ComponentConfigScan.CATALOGUE_DEVICE_PRESETS
            ):
                offenders.append(f"{config_class.__name__}.preset_{name} has digits outside a rating suffix")
        standard = ComponentConfigScan.STANDARD_NAME
        siblings = [name for name in names if name != standard]
        if standard in names and any(not name.startswith(f"{standard}_") for name in siblings):
            offenders.append(
                f"{config_class.__name__} keeps '{standard}' next to {siblings}; rename it after "
                "the variant it actually describes"
            )
    assert not offenders


@pytest.mark.base
def test_no_wire_name_collides_with_a_field_or_with_another_builder(scan):
    """A class's wire names are unique among themselves and distinct from its field names.

    Failure mode caught: a preset and a field of one name — the dataclass machinery would
    take the classmethod as that field's default — or two builders answering to one wire
    name, which would make a scenario file's reference ambiguous. The kernel rejects both at
    class creation; this scan proves it holds for every converted class in the repository.
    """
    for config_class in scan[0]:
        fields = {field.name for field in dataclasses.fields(config_class)}
        presets = presets_of(config_class)
        constructors = constructors_of(config_class)
        wire_names = list(presets) + list(constructors)
        assert len(wire_names) == len(set(wire_names)), f"{config_class.__name__} has duplicate wire names"
        clashes = sorted(set(wire_names) & fields)
        assert clashes == [], f"{config_class.__name__}: wire names {clashes} are also field names"
        methods = [builder.method_name for builder in list(presets.values()) + list(constructors.values())]
        method_clashes = sorted(set(methods) & fields)
        assert method_clashes == [], f"{config_class.__name__}: builder methods {method_clashes} are also fields"


@pytest.mark.base
def test_the_classes_without_a_preset_are_the_ones_known_to_have_none(scan):
    """Only the classes listed as preset-less have no preset at all.

    Zero presets is legal — a class that is only a fact provider, or one whose every
    instance is spelled out in the scenario, has no defensible default — but it should be a
    decision rather than an oversight. Failure mode caught: a converted class silently
    losing its presets, or a new preset-less class slipping in without anyone deciding that
    it should be one.
    """
    without = tuple(sorted(config_class.__name__ for config_class in scan[0] if not presets_of(config_class)))
    assert without == PilotWireFormat.CLASSES_WITHOUT_PRESETS


@pytest.mark.base
def test_the_preset_and_fact_names_are_the_stored_wire_format():
    """The converted classes' preset and fact names match the literals a stored scenario relies on.

    Failure mode caught: a rename that reads as harmless refactoring but silently
    invalidates every scenario file and every result column already written against the old
    spelling.
    """
    from hisim.components.advanced_battery_bslib import BatteryConfig
    from hisim.components.advanced_ev_battery_bslib import CarBatteryConfig
    from hisim.components.advanced_fuel_cell import CHPConfig as FuelCellCHPConfig
    from hisim.components.air_conditioner import AirConditionerConfig, AirConditionerControllerConfig
    from hisim.components.building import BuildingConfig
    from hisim.components.car_driving import CarDrivingConfig
    from hisim.components.controller_l1_electrolyzer_h2 import ElectrolyzerControllerConfig
    from hisim.components.controller_l1_example_controller import SimpleControllerConfig
    from hisim.components.controller_l1_fuel_cell import FuelCellControllerConfig
    from hisim.components.controller_l1_generic_ev_charge import ChargingStationConfig
    from hisim.components.controller_l2_energy_management_system import EMSConfig
    from hisim.components.controller_l2_ptx_energy_management_system import PTXControllerConfig
    from hisim.components.controller_l2_xtp_fuel_cell_ems import XTPControllerConfig
    from hisim.components.csvloader import CSVLoaderConfig
    from hisim.components.electricity_meter import ElectricityMeterConfig
    from hisim.components.example_component import ExampleComponentConfig
    from hisim.components.example_storage import SimpleStorageConfig
    from hisim.components.example_template import ComponentNameConfig
    from hisim.components.example_transformer import ExampleTransformerConfig
    from hisim.components.fuel_meter import FuelMeterConfig
    from hisim.components.gas_meter import GasMeterConfig
    from hisim.components.generic_boiler import GenericBoilerConfig, GenericBoilerControllerConfig
    from hisim.components.generic_car import CarConfig
    from hisim.components.generic_chp.chp import CHPConfig as GenericCHPConfig
    from hisim.components.generic_chp.controller import L1CHPControllerConfig
    from hisim.components.generic_district_heating import DistrictHeatingConfig, DistrictHeatingControllerConfig
    from hisim.components.generic_electric_heating import ElectricHeatingConfig, ElectricHeatingControllerConfig
    from hisim.components.generic_electrolyzer_and_h2_storage import ElectrolyzerWithHydrogenStorageConfig, ElectrolyzerWithStorageConfig
    from hisim.components.generic_electrolyzer_h2 import ElectrolyzerConfig
    from hisim.components.generic_fuel_cell import FuelCellConfig
    from hisim.components.generic_heat_pump import GenericHeatPumpConfig, GenericHeatPumpControllerConfig
    from hisim.components.generic_pv_system import PVSystemConfig
    from hisim.components.heat_distribution_system import HeatDistributionConfig, HeatDistributionControllerConfig
    from hisim.components.heating_meter import HeatingMeterConfig
    from hisim.components.idealized_electric_heater import IdealizedHeaterConfig
    from hisim.components.lpg_household import LpgHouseholdConfig
    from hisim.components.more_advanced_heat_pump.controller_dhw import MoreAdvancedHeatPumpHPLibControllerDHWConfig
    from hisim.components.more_advanced_heat_pump.controller_space_heating import MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig
    from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLibConfig
    from hisim.components.night_setback_controller import NightSetbackConfig
    from hisim.components.room_thermostat import RoomThermostatConfig
    from hisim.components.simple_air_conditioner import SimpleAirConditionerConfig, SimpleAirConditionerControllerConfig
    from hisim.components.simple_heat_source import SimpleHeatSourceConfig
    from hisim.components.simple_water_storage import SimpleDHWStorageConfig, SimpleHotWaterStorageConfig
    from hisim.components.stratified_dhw_storage.storage import StratifiedDHWStorageConfig
    from hisim.components.stratified_hot_water_storage.storage import StratifiedHotWaterStorageConfig
    from hisim.components.solar_thermal_system import SolarThermalSystemConfig, SolarThermalSystemControllerConfig
    from hisim.components.sumbuilder import SumBuilderConfig
    from hisim.components.transformer_rectifier import TransformerConfig
    from hisim.components.weather import WeatherConfig

    by_name: Dict[str, Any] = {
        "GenericBoilerConfig": GenericBoilerConfig,
        "GenericBoilerControllerConfig": GenericBoilerControllerConfig,
        "HeatDistributionConfig": HeatDistributionConfig,
        "HeatDistributionControllerConfig": HeatDistributionControllerConfig,
        "EMSConfig": EMSConfig,
        "BuildingConfig": BuildingConfig,
        "PVSystemConfig": PVSystemConfig,
        "WeatherConfig": WeatherConfig,
        "LpgHouseholdConfig": LpgHouseholdConfig,
        "ElectricityMeterConfig": ElectricityMeterConfig,
        "BatteryConfig": BatteryConfig,
        "GasMeterConfig": GasMeterConfig,
        "FuelMeterConfig": FuelMeterConfig,
        "HeatingMeterConfig": HeatingMeterConfig,
        "SimpleDHWStorageConfig": SimpleDHWStorageConfig,
        "StratifiedDHWStorageConfig": StratifiedDHWStorageConfig,
        "SimpleHotWaterStorageConfig": SimpleHotWaterStorageConfig,
        "StratifiedHotWaterStorageConfig": StratifiedHotWaterStorageConfig,
        "MoreAdvancedHeatPumpHPLibConfig": MoreAdvancedHeatPumpHPLibConfig,
        "ElectricHeatingConfig": ElectricHeatingConfig,
        "DistrictHeatingConfig": DistrictHeatingConfig,
        "GenericHeatPumpConfig": GenericHeatPumpConfig,
        "GenericHeatPumpControllerConfig": GenericHeatPumpControllerConfig,
        "ElectricHeatingControllerConfig": ElectricHeatingControllerConfig,
        "MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig": (
            MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig
        ),
        "MoreAdvancedHeatPumpHPLibControllerDHWConfig": MoreAdvancedHeatPumpHPLibControllerDHWConfig,
        "DistrictHeatingControllerConfig": DistrictHeatingControllerConfig,
        "AirConditionerConfig": AirConditionerConfig,
        "AirConditionerControllerConfig": AirConditionerControllerConfig,
        "SimpleAirConditionerConfig": SimpleAirConditionerConfig,
        "SimpleAirConditionerControllerConfig": SimpleAirConditionerControllerConfig,
        "SolarThermalSystemConfig": SolarThermalSystemConfig,
        "SolarThermalSystemControllerConfig": SolarThermalSystemControllerConfig,
        "NightSetbackConfig": NightSetbackConfig,
        "RoomThermostatConfig": RoomThermostatConfig,
        "generic_chp.CHPConfig": GenericCHPConfig,
        "advanced_fuel_cell.CHPConfig": FuelCellCHPConfig,
        "L1CHPControllerConfig": L1CHPControllerConfig,
        "IdealizedHeaterConfig": IdealizedHeaterConfig,
        "SimpleHeatSourceConfig": SimpleHeatSourceConfig,
        "SumBuilderConfig": SumBuilderConfig,
        "TransformerConfig": TransformerConfig,
        "CarConfig": CarConfig,
        "CarDrivingConfig": CarDrivingConfig,
        "CarBatteryConfig": CarBatteryConfig,
        "CSVLoaderConfig": CSVLoaderConfig,
        "ChargingStationConfig": ChargingStationConfig,
        "ElectrolyzerConfig": ElectrolyzerConfig,
        "ElectrolyzerControllerConfig": ElectrolyzerControllerConfig,
        "PTXControllerConfig": PTXControllerConfig,
        "XTPControllerConfig": XTPControllerConfig,
        "FuelCellConfig": FuelCellConfig,
        "FuelCellControllerConfig": FuelCellControllerConfig,
        "ElectrolyzerWithStorageConfig": ElectrolyzerWithStorageConfig,
        "ElectrolyzerWithHydrogenStorageConfig": ElectrolyzerWithHydrogenStorageConfig,
        "ExampleComponentConfig": ExampleComponentConfig,
        "ComponentNameConfig": ComponentNameConfig,
        "ExampleTransformerConfig": ExampleTransformerConfig,
        "SimpleStorageConfig": SimpleStorageConfig,
        "SimpleControllerConfig": SimpleControllerConfig,
    }
    for class_name, expected in PilotWireFormat.PRESET_NAMES.items():
        assert tuple(presets_of(by_name[class_name])) == expected
    for class_name, expected_constructors in PilotWireFormat.CONSTRUCTOR_NAMES.items():
        assert tuple(constructors_of(by_name[class_name])) == expected_constructors
    for class_name, expected_facts in PilotWireFormat.FACT_NAMES.items():
        declared = tuple(
            fact
            for contribution in getattr(by_name[class_name], FactContribution.CLASS_ATTRIBUTE, ())
            for fact in contribution.facts
        )
        assert declared == expected_facts


@pytest.mark.base
def test_hisim_config_exposes_public_sizing_names() -> None:
    """The AUTO predicate, sentinel type and sizable encoder are public names of ``hisim.config``.

    Failure mode caught: energy_system and setup_rules reaching into ``config.sizing`` for a
    leading-underscore name, which the module graph forbids across groups.
    """
    from hisim.config import AUTO, AutoSize, encode_sizable, is_auto, law

    assert isinstance(AUTO, AutoSize)
    assert AutoSize() is AUTO
    assert is_auto(AUTO)
    assert not is_auto(5.0)
    assert not is_auto(law(1.0))
    assert encode_sizable(AUTO) == AutoSize.WIRE_SPELLING
    assert encode_sizable(5) == 5


@pytest.mark.base
def test_no_hisim_module_outside_config_imports_a_private_config_name() -> None:
    """No module under ``hisim/`` outside ``hisim.config`` imports a private name of the config layer.

    Failure mode caught: a consumer importing an underscore helper from ``hisim.config`` or
    one of its submodules instead of the public spelling the config layer offers.
    """
    hisim_root = Path(__file__).resolve().parent.parent / "hisim"
    offenders = []
    for path in sorted(hisim_root.rglob("*.py")):
        relative = path.relative_to(hisim_root.parent)
        if relative.parts[:2] == ("hisim", "config"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.module is None:
                continue
            if node.module != "hisim.config" and not node.module.startswith("hisim.config."):
                continue
            for alias in node.names:
                if alias.name.startswith("_") and not alias.name.startswith("__"):
                    offenders.append(f"{relative}:{node.lineno} imports {alias.name}")
    assert not offenders


@pytest.mark.base
def test_every_size_term_and_sizing_law_renders_a_clean_readable_sentence(scan) -> None:
    """Every ``Size.*`` term has a clean label and every sizing law renders without raw AST tokens.

    Failure mode caught: a new ``Size`` fact added without a reader-facing label, a function law
    declared without plain-English wording, or a law rendering ``Size.*``, ``Self(...)`` or
    ``<lambda>`` into ``realized.audit.yaml``.
    """
    forbidden_tokens = ("Size.", "Self(", "<lambda>")
    size_terms = {name: getattr(Size, name) for name in vars(Size) if name.isupper()}
    assert size_terms, "expected at least one Size.* term"
    for name, term in sorted(size_terms.items()):
        assert term.label and term.label.strip(), f"Size.{name} has no clean label"
        assert term.label != name, f"Size.{name} label must not be its raw enum name"
        formatted = SizingLawFormatter.format(term)
        assert formatted == term.label
        for token in forbidden_tokens:
            assert token not in formatted, f"Size.{name} rendered with forbidden token {token!r}: {formatted!r}"

    checked = 0
    for config_class in scan[0]:
        for field_name, sizing_law in ComponentConfigScan.laws_of(config_class).items():
            location = f"{config_class.__name__}.{field_name}"
            if isinstance(sizing_law, _FunctionLaw):
                assert sizing_law.description and sizing_law.description.strip(), (
                    f"{location} is a function law without a declared description"
                )
            sentence = SizingLawFormatter.format(sizing_law)
            assert sentence and sentence.strip(), f"{location} rendered an empty sentence"
            for token in forbidden_tokens:
                assert token not in sentence, f"{location} leaked {token!r} in sentence: {sentence!r}"
            checked += 1
    assert checked > 0


@pytest.mark.base
def test_every_fact_contribution_declares_valid_provenance(scan) -> None:
    """Every production ``FactContribution`` declares explicit 1-step provenance over real fields.

    Failure mode caught: a new component adding a ``FactContribution`` without ``provenance``
    (leaving a dead end in ``realized.audit.yaml``'s ``computed_facts`` map) or declaring a
    static field name that does not exist on the configuration dataclass.
    """
    checked_classes = 0
    for config_class in scan[0]:
        contributions = getattr(config_class, FactContribution.CLASS_ATTRIBUTE, ()) or ()
        if not contributions:
            continue
        checked_classes += 1
        config_fields = {field.name for field in dataclasses.fields(config_class)}
        for contribution in contributions:
            assert contribution.provenance is not None, (
                f"{config_class.__name__} declares FactContribution for {contribution.facts} without provenance"
            )
            if isinstance(contribution.provenance, Mapping):
                assert set(contribution.provenance) == set(contribution.facts)
                for fact, field_names in contribution.provenance.items():
                    for field_name in field_names:
                        assert field_name in config_fields or field_name in contribution.reads, (
                            f"{config_class.__name__}.{fact} provenance references unknown field '{field_name}'"
                        )
    assert checked_classes >= 11

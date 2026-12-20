"""T-XLATE and T-DET: the file the translator writes, and that it writes the same one twice.

For every heat generator the dumped file loads back through ``load_energy_system``, the
generator entry is the twin's, and the diff against the twin carries nothing the rule forbids.
Every target of §3 of the contract receives its value, asserted on the model rather than on the
text. The report accounts for every leaf of the request exactly once. And two runs of the same
request produce identical bytes, whatever order the request's keys arrived in.

Decision D-D is under test here as much as the code is: the base files are the recorded grouped
twins, "no photovoltaics" is a zero-power pin on the array every twin carries, and a house
without a battery selects ``metered_directly`` rather than keeping the twin's default energy
management system, whose battery would size itself from an array producing nothing.
"""

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple, cast

import pytest

from hisim.components.generic_boiler import BoilerType, GenericBoilerConfig
from hisim.energy_system.loader import load_energy_system
from hisim.loadtypes import ComponentType
from hisim.renovisor.apply import MeasureRegistry, SelectsNothing, apply
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.constants import BuildingDefaults, DesignTemperatures, RoofDefaults, StorageDefaults
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import EconomicsStageRecords, RealizedTwin
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.layers import SimulatedEnvelope
from hisim.renovisor.report import MappingReport, ReportError
from hisim.renovisor.request import Request, RequestError, SemanticChecks

from hisim.renovisor.tabula import ArchetypeEnvelope
from hisim.renovisor.translate import BaseFiles, Targets, TranslatedSystem, Translator, _element, _TranslationState
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus, ThermalElement
from hisim.renovisor.whitelist import Whitelist

BASE_FILES = Path(__file__).resolve().parents[2] / "energy_systems"


def translate(document: Mapping[str, Any]) -> TranslatedSystem:
    """Validate, apply and translate one request document."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    return Translator(BASE_FILES, whitelist).translate(request, applied)


def baseline(inventory: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Return the mockup with an empty package and the given inventory paths overwritten.

    A key is a dotted path below ``home_inventory``, e.g. ``already_performed_measures.heating_system.type_of_system``;
    a missing object on the way is created, and a value of ``None`` removes the key.
    """
    document = copy.deepcopy(ContractFiles.request_mockup())
    document["package"]["measures"] = []
    for path, value in (inventory or {}).items():
        node: Any = document["home_inventory"]
        parts = path.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        if value is None:
            node.pop(parts[-1], None)
        else:
            node[parts[-1]] = value
    return document


def config_of(system: TranslatedSystem, component: str) -> Mapping[str, Any]:
    """Return one component's config out of the selected world of a translated model."""
    entry = _entry(system, component)
    return dict(entry.config) if entry is not None else {}


def constructor_of(system: TranslatedSystem, component: str) -> Optional[Mapping[str, Any]]:
    """Return one component's constructor arguments, or ``None`` when it has no constructor."""
    entry = _entry(system, component)
    call = getattr(entry, "constructor", None) if entry is not None else None
    return dict(call.arguments) if call is not None else None


def _entry(system: TranslatedSystem, component: str) -> Any:
    """Return one component entry from the top level, an enabled group or the selected option."""
    model = system.model
    if component in model.components:
        return model.components[component]
    for group in model.groups.values():
        if group.enabled and component in group.components:
            return group.components[component]
    for variant in model.variants.values():
        option = variant.options.get(variant.selected)
        if option is not None and component in option.components:
            return option.components[component]
    return None


@pytest.mark.base
class TestEveryGenerator:
    """Sixteen generators, eight base twins, and a file that loads for every one of them."""

    @pytest.mark.parametrize("generator", list(HeatGenerator))
    def test_the_file_loads_back_and_names_the_twins_generator(self, generator: HeatGenerator) -> None:
        """The self-check of §5.1 step 3, and the generator entry of §5.2."""
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": generator.value}))

        assert load_energy_system(system.yaml_text) is not None
        assert system.base_file_name == BaseFiles.select(generator, with_solar_thermal=False)
        assert _entry(system, BaseFiles.generator_component(system.base_file_name)) is not None

    @pytest.mark.parametrize("generator", list(HeatGenerator))
    def test_the_file_carries_no_placeholder_and_changes_nothing_forbidden(
        self, generator: HeatGenerator
    ) -> None:
        """The diff rule runs inside ``translate``; this is the claim it makes, written down."""
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": generator.value}))

        assert "RENOVISOR_PLACEHOLDER" not in system.yaml_text
        assert system.model.name.startswith("renovisor_")

    @pytest.mark.parametrize(
        "generator, boiler_type",
        [
            (HeatGenerator.CONVENTIONAL_GAS_HEATING, "CONVENTIONAL"),
            (HeatGenerator.CONDENSING_OIL_HEATING, "CONDENSING"),
            (HeatGenerator.CONDENSING_GAS_HEATING, None),
            (HeatGenerator.CONVENTIONAL_OIL_HEATING, None),
        ],
    )
    def test_a_twin_whose_boiler_is_of_the_other_kind_is_re_typed(
        self, generator: HeatGenerator, boiler_type: Optional[str]
    ) -> None:
        """One config override turns the gas twin's condensing boiler into a conventional one."""
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": generator.value}))

        config = config_of(system, BaseFiles.generator_component(system.base_file_name))
        assert config.get(Targets.BOILER_TYPE) == boiler_type

    @pytest.mark.parametrize("generator", HeatGenerator.boilers())
    def test_the_request_checks_boiler_table_is_the_translated_twins(self, generator: HeatGenerator) -> None:
        """``SemanticChecks.BOILER_FUEL_AND_TYPE`` names the fuel and type the twin's boiler gets.

        The translator reads the fuel to date the boiler's efficiency row by its installation year; read off the
        twin's preset and the re-typing, they must agree.
        """
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": generator.value}))

        entry = _entry(system, BaseFiles.generator_component(system.base_file_name))
        preset = getattr(GenericBoilerConfig, f"preset_{entry.preset}")("Boiler")
        boiler_type = BoilerType(dict(entry.config).get(Targets.BOILER_TYPE, preset.boiler_type.value))
        assert SemanticChecks.BOILER_FUEL_AND_TYPE[generator] == (preset.energy_carrier, boiler_type)

    @pytest.mark.parametrize(
        "generator", [member for member in HeatGenerator if member not in SemanticChecks.UNSUPPORTED_GENERATORS]
    )
    def test_the_request_checks_generators_without_a_water_circuit_are_the_translated_twins(
        self, generator: HeatGenerator
    ) -> None:
        """``SemanticChecks.GENERATORS_WITHOUT_WATER_CIRCUIT`` lists exactly the twins without a heat distribution controller.

        The set-point check skips those houses, because they have no emitters; it needs the set before anything is
        translated.
        """
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": generator.value}))

        has_water_circuit = _entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER) is not None
        assert has_water_circuit is (generator not in SemanticChecks.GENERATORS_WITHOUT_WATER_CIRCUIT)

    def test_a_solar_thermal_house_runs_the_twin_that_wires_a_collector(self) -> None:
        """Only gas and the heat pump have one, which is why the others are on the list."""
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                    "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"},
                }
            )
        )

        assert "solar_thermal" in system.base_file_name
        assert _entry(system, Targets.SOLAR_THERMAL) is not None

    def test_the_heat_pump_solar_translation_keeps_the_controllers_before_the_pump(self) -> None:
        """The re-recorded base file's order reaches RenoVisor unchanged (hisim-solar-thermal-composed-files-e271).

        The translator copies the base file in file order, which is the simulation's evaluation order, so pinning
        the translated component order keeps a future base-file reorder from silently moving translated results.
        """
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system.type_of_system": "air_source_heat_pump",
                    "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"},
                }
            )
        )

        assert system.base_file_name == BaseFiles.select(HeatGenerator.AIR_SOURCE_HEAT_PUMP, with_solar_thermal=True)
        assert list(system.model.components) == [
            "Building",
            "RoomThermostat",
            "UTSPConnector",
            "Weather",
            "PVSystem",
            "HeatDistributionController",
            "HeatingCurveController",
            "MoreAdvancedHeatPumpHPLibControllerSH",
            "HeatPumpControllerDHW",
            "MoreAdvancedHeatPumpHPLib",
            "SimpleHotWaterStorage",
            "HeatDistributionSystem",
            "SolarThermalSystem",
            "SolarThermalSystemController",
            "DHWStorage",
        ]


@pytest.mark.base
class TestEveryTargetReceivesItsValue:
    """§3's "Target" column, asserted on the model rather than on the text."""

    def test_the_building_is_swapped_onto_its_tabula_constructor(self) -> None:
        """A TABULA code is an identifier, not a variant, so the preset cannot express it."""
        system = translate(baseline())

        arguments = constructor_of(system, Targets.BUILDING)
        assert arguments is not None
        assert arguments["building_code"].startswith("IE.N.SFH.")
        assert arguments["absolute_conditioned_floor_area_in_m2"] == 140
        assert arguments["number_of_apartments"] == BuildingDefaults.NUMBER_OF_APARTMENTS
        assert "heating_reference_temperature_in_celsius" not in arguments

    def test_the_weather_carries_the_reviewed_design_temperature(self) -> None:
        """The weather owns the design condition (HiSim #771).

        It is the per-country reviewed constant, not TABULA's degree-day base of 12 °C.
        """
        system = translate(baseline())

        arguments = constructor_of(system, Targets.WEATHER)
        assert arguments is not None
        assert arguments["heating_reference_temperature_in_celsius"] == DesignTemperatures.BY_COUNTRY["IE"]

    @pytest.mark.parametrize("country", sorted(DesignTemperatures.BY_COUNTRY))
    def test_every_sized_reference_temperature_is_the_countrys(self, country: str) -> None:
        """Bead hisim-renovisor-design-temperature-8e0f: the twin's recorded -7 °C no longer overrides the country's.

        The weather, the building, the heating curve and the heat pump all size at the design temperature the
        mapping report names.
        """
        document = baseline()
        document["home_inventory"]["location"]["country_code"] = country
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]
        system = translate(document)
        configs = {name: config for name, _, config in RealizedTwin.of(system.model).components}
        expected = DesignTemperatures.BY_COUNTRY[country]

        assert "heating_reference_temperature_in_celsius" not in config_of(system, Targets.WEATHER)
        for name in ("Weather", "Building", "HeatingCurveController", "MoreAdvancedHeatPumpHPLib"):
            assert configs[name].heating_reference_temperature_in_celsius == expected, name
        line = system.report.line("house.building.heating_reference_temperature_in_celsius")
        assert line is not None and line.value == expected

    def test_the_recorded_weather_identity_is_removed(self) -> None:
        """Finding F1: a recorded value on a sized field pins it, and Aachen is not Dublin."""
        system = translate(baseline())

        assert "weather_identity" not in config_of(system, Targets.BUILDING)

    def test_the_weather_is_the_dwellings_own_country(self) -> None:
        """One station per country, chosen by its constructor rather than by a recorded path."""
        system = translate(baseline())

        assert constructor_of(system, Targets.WEATHER) == {
            "location": "IE",
            "heating_reference_temperature_in_celsius": DesignTemperatures.BY_COUNTRY["IE"],
        }
        assert "source_path" not in config_of(system, Targets.WEATHER)

    def test_the_occupancy_is_the_one_profile_the_image_ships(self) -> None:
        """Decision D-C, written explicitly so that no fallback chain is ever entered."""
        arguments = constructor_of(translate(baseline()), Targets.OCCUPANCY)

        assert arguments is not None
        assert arguments["data_acquisition_mode"] == "USE_PREDEFINED_PROFILE"
        assert arguments["household"]["Name"] == "CHR01 Couple both at Work"
        assert arguments["household"]["Guid"]["StrVal"]

    def test_every_element_u_value_lands_on_the_building(self) -> None:
        """Five elements, five config fields, each written verbatim from the inventory's envelope blocks and occurrences."""
        system = translate(baseline())

        config = config_of(system, Targets.BUILDING)
        assert config["facade_u_value_in_watt_per_m2_per_kelvin"] == 1.78
        assert config["roof_u_value_in_watt_per_m2_per_kelvin"] == 0.4
        assert config["floor_u_value_in_watt_per_m2_per_kelvin"] == 0.7
        assert config["window_u_value_in_watt_per_m2_per_kelvin"] == 3.7
        assert config["door_u_value_in_watt_per_m2_per_kelvin"] == 3.0

    def test_a_stated_area_pins_the_element_and_an_absent_one_does_not(self) -> None:
        """An absent area keeps the archetype's own, scaled to the conditioned floor area."""
        system = translate(baseline({"building_config.envelope_details.facade": {"u_value_in_watt_per_m2_per_kelvin": 1.1, "area_in_m2": 173}}))

        config = config_of(system, Targets.BUILDING)
        assert config["facade_area_in_m2"] == 173
        assert "roof_area_in_m2" not in config

    def test_the_emitters_reach_the_heat_distribution_controller(self) -> None:
        """The request's word becomes the HiSim member's name, which the controller reads."""
        system = translate(baseline({"already_performed_measures.heat_distribution_system": {"type_of_system": "surface_heating"}}))

        assert config_of(system, Targets.HEAT_DISTRIBUTION_CONTROLLER)[Targets.HEATING_SYSTEM] == "FLOORHEATING"

    def test_a_stated_room_set_point_reaches_the_room_thermostat(self) -> None:
        """The room thermostat owns the set point and contributes it as a sizing fact; the building has no such field."""
        system = translate(baseline({"already_performed_measures.temperature_setpoints.heating_setpoint_in_celsius": 23}))

        assert config_of(system, Targets.ROOM_THERMOSTAT)[Targets.SET_HEATING_TEMPERATURE] == 23
        assert Targets.SET_HEATING_TEMPERATURE not in config_of(system, Targets.BUILDING)

    def test_a_kept_heat_pumps_rated_scop_reaches_the_machine(self) -> None:
        """hisim-component-physics-4g9.15: both ratings land on the heat pump config, which calibrates its COP law."""
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system": {
                        "type_of_system": "air_source_heat_pump",
                        "scop_en14825_w35": 4.6,
                        "scop_en14825_w55": 3.4,
                    }
                }
            )
        )
        component = BaseFiles.generator_component(system.base_file_name)
        config = config_of(system, component)

        assert config[Targets.STANDARDIZED_SCOP_W35] == 4.6
        assert config[Targets.STANDARDIZED_SCOP_W55] == 3.4
        line = system.report.line("home_inventory.already_performed_measures.heating_system.scop_en14825_w55")
        assert line is not None and line.status is ReportStatus.USED

    def test_a_replaced_heat_pumps_rating_does_not_reach_the_new_one(self) -> None:
        """The SCOP rated the old unit; the heating_system measure's new pump keeps the pooled law."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "scop_en14825_w55": 3.4}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component).get(Targets.STANDARDIZED_SCOP_W55) is None
        line = system.report.line("home_inventory.already_performed_measures.heating_system.scop_en14825_w55")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and line.note.endswith("the pooled heat pump law")
        assert 1 < line.value < 3.4, "the line names the SCOP the new pump's generic fit has"

    def test_a_heat_pump_replaced_by_a_boiler_leaves_no_fit_to_keep(self) -> None:
        """The removed rating's note says the new generator is not a heat pump, not that it keeps a fit."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "scop_en14825_w35": 4.6}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating"}}]
        system = translate(document)

        line = system.report.line("home_inventory.already_performed_measures.heating_system.scop_en14825_w35")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and line.note.endswith("the new condensing_gas_heating has no SCOP, being no heat pump")
        assert line.value is None

    @pytest.mark.parametrize(
        "generator, note",
        [("ground_source_heat_pump", "no brine/water machine yet (hisim-ztt7)"), ("hybrid_heat_pump", "no hybrid")],
    )
    def test_a_ground_source_or_hybrid_rating_calibrates_the_air_machine(self, generator: str, note: str) -> None:
        """The twin's machine is air/water: the rating is written, and reported approximated."""
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system": {
                        "type_of_system": generator,
                        "scop_en14825_w35": 5.0,
                        "scop_en14825_w55": 3.8,
                    }
                }
            )
        )
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component)[Targets.STANDARDIZED_SCOP_W35] == 5.0
        for request_key in ("scop_en14825_w35", "scop_en14825_w55"):
            line = system.report.line(f"home_inventory.already_performed_measures.heating_system.{request_key}")
            assert line is not None and line.status is ReportStatus.APPROXIMATED
            assert line.note is not None and "calibrates the air/water law" in line.note and note in line.note

    def test_a_tank_insulation_measure_halves_the_storages_loss(self) -> None:
        """Half the class default, which is an approximation standing in for the pipes too."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = [{"id": "hot_water_tank_and_pipe_insulation"}]

        system = translate(document)

        config = config_of(system, Targets.DHW_STORAGE)
        assert config[Targets.STORAGE_HEAT_TRANSFER] == StorageDefaults.TANK_INSULATED_HEAT_TRANSFER


@pytest.mark.base
class TestTheSwitchesOfDecisionDD:
    """No ``pv`` group and no third EMS option: the twins as they stand, and what that means."""

    def test_a_house_without_photovoltaics_pins_the_array_to_zero(self) -> None:
        """No twin has a pv group, so absence is a zero-power array rather than a missing one."""
        system = translate(baseline())

        assert config_of(system, Targets.PV)[Targets.POWER_IN_WATT] == 0
        line = system.report.line("home_inventory.already_performed_measures.photovoltaic_system")
        assert line is not None and (line.status, line.value) == (ReportStatus.USED, 0)
        assert line.note is not None and line.note.startswith("the building has none")

    def test_an_installation_without_records_leaves_the_power_to_hisim(self) -> None:
        """``photovoltaic_system: {}`` says the building has PV and nothing more: HiSim's roof-area law sizes it, approximated."""
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {}}))

        assert Targets.POWER_IN_WATT not in config_of(system, Targets.PV)
        line = system.report.line("home_inventory.already_performed_measures.photovoltaic_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and line.note.startswith("the installation states no face records")

    def test_a_pv_system_no_record_of_which_names_a_face_is_oriented_from_the_roof(self) -> None:
        """A record of unknown face orients nothing: a pitched roof is 30 degrees and due south, both reported as defaults."""
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"faces": [{"power_in_watt": 3000}]}}))

        config = config_of(system, Targets.PV)
        assert (config[Targets.POWER_IN_WATT], config[Targets.AZIMUTH]) == (3000.0, RoofDefaults.AZIMUTH)
        assert config[Targets.TILT] == RoofDefaults.TILT_BY_ROOF_SHAPE["pitched"]
        for name in ("azimuth_in_degree", "tilt_in_degree"):
            line = system.report.line(f"home_inventory.already_performed_measures.photovoltaic_system.faces[].{name}")
            assert line is not None and line.status is ReportStatus.DEFAULTED, name

    def test_a_house_without_a_battery_is_metered_directly(self) -> None:
        """The fix of c02bc801: the twins' default battery sizes itself from a zero-power array."""
        system = translate(baseline())

        assert system.model.variants[Targets.ELECTRICITY_MANAGEMENT].selected == Targets.METERED_DIRECTLY

    def test_a_house_with_a_battery_selects_the_energy_management_system(self) -> None:
        """Capacity and inverter are pinned together, because the class's C-rate ties them."""
        system = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 8}}))

        assert system.model.variants[Targets.ELECTRICITY_MANAGEMENT].selected == Targets.WITH_BATTERY
        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == 8
        assert config[Targets.BATTERY_INVERTER] == pytest.approx(8 * 500.0)

    def test_a_battery_measures_stated_power_pins_the_inverter(self) -> None:
        """Contract 882a8c1: capacity and power map straight onto the two Battery fields."""
        document = baseline()
        document["package"]["measures"] = [{"id": "battery_system", "options": {"capacity_in_kwh": 10, "power_in_watt": 4000}}]
        system = translate(document)

        assert system.model.variants[Targets.ELECTRICITY_MANAGEMENT].selected == Targets.WITH_BATTERY
        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == 10
        assert config[Targets.BATTERY_INVERTER] == 4000
        assert system.report.line("home_inventory.already_performed_measures.battery_system.power_in_watt") is None

    def test_a_pv_measure_replaces_the_buildings_system_whole(self) -> None:
        """The plan's records are the installation after the measure: its power, its orientation, and the building's records replaced."""
        document = baseline(
            {"already_performed_measures.photovoltaic_system": {"faces": [{"power_in_watt": 3000, "azimuth_in_degree": 180, "tilt_in_degree": 30}]}}
        )
        document["package"]["measures"] = [{"id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 5000}]}}]
        system = translate(document)

        config = config_of(system, Targets.PV)
        assert (config[Targets.POWER_IN_WATT], config[Targets.AZIMUTH], config[Targets.TILT]) == (5000.0, RoofDefaults.AZIMUTH, 30.0)
        faces = system.report.to_json()["measures"][0]["options"][0]
        assert (faces["name"], faces["status"]) == ("faces", ReportStatus.DEFAULTED.value)
        line = system.report.line("home_inventory.already_performed_measures.photovoltaic_system.faces[0].azimuth_in_degree")
        assert line is not None and line.status is ReportStatus.APPROXIMATED and "replaced" in str(line.note)


@pytest.mark.base
class TestAStatedSizeReachesTheComponent:
    """hisim-component-physics-4g9.2: a size the request states is the size the run builds, not one the setup picks.

    The translator writes a battery's capacity and power onto the twin's two sized ``Battery``
    fields, which switches their sizing laws off, so the sizing kernel leaves them as written.
    A heat pump states its rated output as ``power_w35_in_watt`` or ``power_w55_in_watt``
    (:class:`TestTheGeneratorRatings`); its ``power_in_watt`` is listed, and a key the contract
    does not have is refused.
    """

    def test_a_battery_measures_capacity_and_power_reach_the_configured_battery_unchanged(self) -> None:
        """The values survive group expansion and the sizing kernel, the stages after the translator."""
        document = baseline()
        document["package"]["measures"] = [{"id": "battery_system", "options": {"capacity_in_kwh": 15, "power_in_watt": 6000}}]
        system = translate(document)

        configured = {name: config for name, _, config in RealizedTwin.of(system.model).components}
        battery = configured[Targets.BATTERY]
        assert battery.custom_battery_capacity_generic_in_kilowatt_hour == 15
        assert battery.custom_pv_inverter_power_generic_in_watt == 6000

    @pytest.mark.parametrize("key", ["thermal_power_in_watt", "set_thermal_output_power_in_watt"])
    def test_a_heat_pump_power_the_contract_does_not_have_is_refused_rather_than_dropped(self, key: str) -> None:
        """Stating a size under a key the contract lacks is a request error, not a silent auto-size."""
        with pytest.raises(RequestError) as caught:
            translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", key: 8000}}))

        assert [problem.code.value for problem in caught.value.problems] == ["key.unknown"]

    def test_a_heat_pumps_power_in_watt_is_listed_and_the_generator_stays_sized_by_the_load(self) -> None:
        """power_in_watt has no rating condition, which a heat pump's output needs: the line carries the list's sentence."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "power_in_watt": 8000}}))

        line = system.report.line("home_inventory.already_performed_measures.heating_system.power_in_watt")
        assert line is not None and (line.status, line.value) == (ReportStatus.NOT_IMPLEMENTED_YET, 8000)
        assert "Not read for a heat pump" in (line.note or "")
        component = BaseFiles.generator_component(system.base_file_name)
        assert "set_thermal_output_power_in_watt" not in config_of(system, component)


@pytest.mark.base
class TestTheGeneratorRatings:
    """The rating options of heating_system: a stated output, SCOP, buffer volume or backup heater reaches the twin."""

    #: The occurrence path of the building's generator.
    GENERATOR: ClassVar[str] = "home_inventory.already_performed_measures.heating_system"

    def line(self, system: TranslatedSystem, option: str) -> Any:
        """Return the report line of one option of the building's generator."""
        return system.report.line(f"{self.GENERATOR}.{option}")

    def test_a_heat_pumps_w55_output_is_its_rated_output(self) -> None:
        """The fiche's W55 output pins set_thermal_output_power_in_watt; the line says at which temperatures."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "power_w55_in_watt": 12000}}))
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component)["set_thermal_output_power_in_watt"] == 12000
        line = self.line(system, "power_w55_in_watt")
        assert line.status is ReportStatus.APPROXIMATED
        assert line.target == f"{component}.config.set_thermal_output_power_in_watt"
        assert "the 55 °C rating, 12000 W at -10 °C outside" in line.note
        assert f"design temperature {DesignTemperatures.BY_COUNTRY['IE']:g} °C" in line.note

    def test_of_two_outputs_the_one_nearer_the_rating_flow_temperature_is_written(self) -> None:
        """The heat pump is rated at its 58.9 °C T_dd, nearer 55 than 35: W55 is written and the W35 line says why it is not."""
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system": {
                        "type_of_system": "air_source_heat_pump", "power_w35_in_watt": 14000, "power_w55_in_watt": 12000,
                    }
                }
            )
        )
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component)["set_thermal_output_power_in_watt"] == 12000
        line = self.line(system, "power_w35_in_watt")
        assert (line.status, line.target) == (ReportStatus.APPROXIMATED, None)
        assert line.note.startswith("not written: the machine is rated with one output, the 55 °C rating")

    def test_a_w35_output_alone_is_written(self) -> None:
        """A low-temperature unit declares W35 only, which is then its rated output."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "power_w35_in_watt": 14000}}))
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component)["set_thermal_output_power_in_watt"] == 14000

    def test_an_output_below_the_heating_load_runs_and_says_so(self) -> None:
        """No refusal: a smaller generator heats as far as it reaches, and the note warns of the shortfall."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "power_w55_in_watt": 2000}}))

        assert "below the house's heating load" in self.line(system, "power_w55_in_watt").note

    @pytest.mark.parametrize(
        "generator, field_name, status",
        [
            ("condensing_gas_heating", "maximal_thermal_power_in_watt", ReportStatus.APPROXIMATED),
            ("pellet_heating", "maximal_thermal_power_in_watt", ReportStatus.APPROXIMATED),
            ("district_heating", "connected_load_in_w", ReportStatus.USED),
            ("electric_heating", "maximum_electric_power_w", ReportStatus.USED),
        ],
    )
    def test_power_in_watt_pins_the_generators_rated_power(self, generator: str, field_name: str, status: ReportStatus) -> None:
        """A boiler's field is its burner power, so its line is approximated; the substation and the heater take the output."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": generator, "power_in_watt": 15000}}))
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component)[field_name] == 15000
        line = self.line(system, "power_in_watt")
        assert (line.status, line.target) == (status, f"{component}.config.{field_name}")

    @pytest.mark.parametrize("option", ["power_w35_in_watt", "power_w55_in_watt"])
    def test_a_heat_pump_output_on_a_boiler_is_listed(self, option: str) -> None:
        """A boiler states power_in_watt; a heat pump's output on it is accepted and not read."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "condensing_gas_heating", option: 9000}}))

        line = self.line(system, option)
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "Not read for a generator that is no heat pump" in line.note

    def test_a_buffer_volume_pins_the_buffer_store(self) -> None:
        """storage_volume_in_liter is the space-heating buffer's, which every boiler and heat-pump twin carries."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "condensing_gas_heating", "storage_volume_in_liter": 300}}))

        assert config_of(system, Targets.BUFFER_STORAGE)[Targets.STORAGE_VOLUME] == 300
        assert self.line(system, "storage_volume_in_liter").status is ReportStatus.USED

    def test_a_buffer_volume_beside_district_heating_is_listed(self) -> None:
        """The district-heating twin has no buffer store to take it."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "district_heating", "storage_volume_in_liter": 300}}))

        assert self.line(system, "storage_volume_in_liter").status is ReportStatus.NOT_IMPLEMENTED_YET

    @pytest.mark.parametrize("backup, rod", [(False, 0.0), (True, None)])
    def test_a_heat_pumps_backup_heater_keeps_or_removes_its_rod(self, backup: bool, rod: Optional[float]) -> None:
        """A false value sets the rod to 0 W and names the field; true keeps the twin's rod, which its sizing law sizes, and names none."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "electric_backup_heater": backup}}))
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component).get(Targets.HEATING_ROD_POWER) == rod
        line = self.line(system, "electric_backup_heater")
        assert (line.status, line.target) == (ReportStatus.USED, None if backup else f"{component}.config.{Targets.HEATING_ROD_POWER}")

    @pytest.mark.parametrize("backup, status", [(False, ReportStatus.USED), (True, ReportStatus.NOT_IMPLEMENTED_YET)])
    def test_a_backup_heater_beside_a_boiler_is_listed_and_none_is_used(self, backup: bool, status: ReportStatus) -> None:
        """No twin but the heat pump's has an electric backup: false agrees with it, true is listed."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "condensing_gas_heating", "electric_backup_heater": backup}}))

        assert self.line(system, "electric_backup_heater").status is status

    def test_a_planned_heat_pumps_ratings_reach_the_new_machine(self) -> None:
        """The plan's output and SCOP are written and reported on its measure line; the old pump's SCOP says it was replaced."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "scop_en14825_w55": 3.2}})
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "power_w55_in_watt": 11000, "scop_en14825_w55": 3.6}}
        ]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        config = config_of(system, component)
        assert (config["set_thermal_output_power_in_watt"], config[Targets.STANDARDIZED_SCOP_W55]) == (11000, 3.6)
        options = {row["name"]: row["status"] for row in system.report.measures()[0]["options"]}
        assert options == {"type_of_system": "used", "power_w55_in_watt": "approximated", "scop_en14825_w55": "used"}
        line = self.line(system, "scop_en14825_w55")
        assert line.status is ReportStatus.APPROXIMATED and "the pooled law calibrated to the measure's scop_en14825_w55" in line.note
        assert line.value == pytest.approx(3.6, abs=0.01), "the calibrated machine's own SCOP is the measure's"

    def test_a_replaced_generators_output_does_not_reach_the_new_one(self) -> None:
        """A planned boiler stating no output is sized from the load; the building's output line names that size."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "condensing_gas_heating", "power_in_watt": 24000}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "condensing_oil_heating"}}]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        assert "maximal_thermal_power_in_watt" not in config_of(system, component)
        line = self.line(system, "power_in_watt")
        assert line.status is ReportStatus.APPROXIMATED and "replaced the generator this value described" in line.note
        assert line.target == f"{component}.config.maximal_thermal_power_in_watt"
        realized = next(config for name, _class, config in RealizedTwin.of(system.model).components if name == component)
        assert line.value == pytest.approx(realized.maximal_thermal_power_in_watt) and line.value != 24000
        assert "which HiSim sizes from the heating load" in line.note

    @pytest.mark.parametrize(
        "building, planned, option, sentence",
        [
            ("condensing_gas_heating", "air_source_heat_pump", "power_in_watt",
             "no power_in_watt, being a heat pump; its rated outputs are power_w35_in_watt and power_w55_in_watt"),
            ("air_source_heat_pump", "condensing_gas_heating", "power_w55_in_watt", "no power_w55_in_watt, being no heat pump; its rated output is power_in_watt"),
        ],
    )
    def test_a_replaced_output_the_new_generator_has_no_such_quantity_for_names_none(self, building: str, planned: str, option: str, sentence: str) -> None:
        """A heat pump has no power_in_watt and a boiler no W55 output: the line names no other quantity, such as the boiler's burner power."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": building, option: 9000}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": planned}}]

        line = self.line(translate(document), option)
        assert (line.status, line.value, line.target) == (ReportStatus.APPROXIMATED, None, None)
        assert line.note.endswith(f"the new {planned} has {sentence}")

    def test_a_replaced_output_names_the_plans_output_of_the_other_application(self) -> None:
        """The building's W35 output and a plan's W55 output: the twin is rated with the plan's, and the old W35 line says so."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "power_w35_in_watt": 9000}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "power_w55_in_watt": 11000}}]
        system = translate(document)

        line = self.line(system, "power_w35_in_watt")
        assert (line.status, line.value) == (ReportStatus.APPROXIMATED, 11000)
        assert line.note.endswith("the new air_source_heat_pump has a rated power of 11000 W, the measure's power_w55_in_watt")

    def test_a_replaced_output_the_new_generator_does_not_take_says_so(self) -> None:
        """A boiler's power_in_watt replaced by a heat pump stating power_in_watt: neither reaches the machine, and both lines say not read."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "condensing_gas_heating", "power_in_watt": 24000}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "power_in_watt": 9000}}]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        assert "set_thermal_output_power_in_watt" not in config_of(system, component)
        line = self.line(system, "power_in_watt")
        assert (line.value, line.target) == (None, None)
        assert "the new air_source_heat_pump has no power_in_watt, being a heat pump" in line.note
        assert "the measure's own power_in_watt is not read for it (its measure line says not_implemented_yet)" in line.note
        row = next(row for row in system.report.measures()[0]["options"] if row["name"] == "power_in_watt")
        assert row["status"] == "not_implemented_yet"

    def test_a_planned_output_below_the_load_and_a_dropped_output_say_so_on_the_measure_line(self) -> None:
        """The plan's lines carry the house's numbers: the written W55 is below the load, and the W35 says it is not written."""
        document = baseline()
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "power_w35_in_watt": 9000, "power_w55_in_watt": 2000}}
        ]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component)["set_thermal_output_power_in_watt"] == 2000
        options = {row["name"]: row for row in system.report.measures()[0]["options"]}
        assert options["power_w35_in_watt"]["note"].startswith("not written: the machine is rated with one output, the 55 °C rating")
        assert "below the house's heating load" in options["power_w55_in_watt"]["note"]
        assert "the 55 °C rating, 2000 W at -10 °C outside" in options["power_w55_in_watt"]["note"]

    def test_a_planned_boilers_output_below_the_load_says_so(self) -> None:
        """how_to_use: an output below the heating load runs and its line says so, a plan's as the building's."""
        document = baseline()
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating", "power_in_watt": 2000}}]
        system = translate(document)

        row = next(row for row in system.report.measures()[0]["options"] if row["name"] == "power_in_watt")
        assert "below the house's heating load" in row["note"]

    def test_a_planned_heat_pumps_backup_heater_true_names_no_target(self) -> None:
        """A true value keeps the twin's rod, so nothing is written and the measure claims no target for it."""
        document = baseline()
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "electric_backup_heater": True}}]
        system = translate(document)

        assert not [edit for edit in system.edits if edit.source.startswith("heating_system.")]
        assert Targets.HEATING_ROD_POWER not in " ".join(system.report.measures()[0]["targets"])

    def test_a_planned_heat_pumps_power_in_watt_is_listed_on_its_measure_line(self) -> None:
        """The plan's option has no target on a heat pump: the measure line carries the list's sentence."""
        document = baseline()
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "power_in_watt": 9000}}]
        system = translate(document)

        row = next(row for row in system.report.measures()[0]["options"] if row["name"] == "power_in_watt")
        assert row["status"] == "not_implemented_yet" and "Not read for a heat pump" in row["note"]

    def test_a_stated_null_is_the_twins_own_value(self) -> None:
        """A null option is not stated (rule 3): nothing is written, and the defaulted line names the size the run uses."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump"}}))
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump"}})
        document["home_inventory"]["already_performed_measures"]["heating_system"]["power_w55_in_watt"] = None
        stated_null = translate(document)

        line = self.line(stated_null, "power_w55_in_watt")
        component = BaseFiles.generator_component(stated_null.base_file_name)
        realized = next(config for name, _class, config in RealizedTwin.of(stated_null.model).components if name == component)
        assert (line.status, line.target) == (ReportStatus.DEFAULTED, f"{component}.config.set_thermal_output_power_in_watt")
        assert line.value == pytest.approx(realized.set_thermal_output_power_in_watt) and line.value > 0
        assert line.to_json()["value"] == line.value, "the value reaches the report's JSON"
        assert [(edit.location, edit.value) for edit in stated_null.edits if edit.location != "name"] == [
            (edit.location, edit.value) for edit in system.edits if edit.location != "name"
        ], "the same edits but the name, which hashes the request"

    @pytest.mark.parametrize(
        "generator, option, value",
        [
            ("air_source_heat_pump", "electric_backup_heater", True),
            ("condensing_gas_heating", "electric_backup_heater", False),
            ("district_heating", "storage_volume_in_liter", "none"),
            ("condensing_gas_heating", "scop_en14825_w35", "none"),
            ("condensing_gas_heating", "power_w35_in_watt", "none"),
            ("district_heating", "power_w55_in_watt", "none"),
            ("air_source_heat_pump", "power_in_watt", "none"),
        ],
    )
    def test_a_stated_null_names_what_the_generator_has(self, generator: str, option: str, value: Any) -> None:
        """A heat pump keeps its rod, a boiler has none, the substation no buffer, a boiler no SCOP or W35 output and a heat pump no power_in_watt."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": generator}})
        document["home_inventory"]["already_performed_measures"]["heating_system"][option] = None

        line = self.line(translate(document), option)
        assert (line.status, line.value) == (ReportStatus.DEFAULTED, value)
        assert line.note.startswith("not stated (null); the run's generator has ")
        if value == "none":
            assert line.target is None, "no field of the generator stands for a quantity it does not have"

    @pytest.mark.parametrize(
        "option, value",
        [("power_in_watt", "none"), ("storage_volume_in_liter", None), ("scop_en14825_w35", None)],
    )
    def test_a_stated_null_beside_a_plan_that_replaces_the_generator_is_a_null(self, option: str, value: Any) -> None:
        """Nobody stated a value the plan could replace: the line is defaulted with what the new heat pump runs with."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "condensing_gas_heating"}})
        document["home_inventory"]["already_performed_measures"]["heating_system"][option] = None
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]

        line = self.line(translate(document), option)
        assert line.status is ReportStatus.DEFAULTED
        assert line.note.startswith("not stated (null); the new air_source_heat_pump has ")
        assert "replaced" not in line.note
        if value is None:
            assert isinstance(line.value, float) and line.value > 0
        else:
            assert line.value == value

    def test_a_stated_null_scop_is_the_scop_of_the_pooled_law(self) -> None:
        """A null SCOP beside a stated one names the SCOP the calibrated machine has at the other application."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "scop_en14825_w35": 4.6}})
        document["home_inventory"]["already_performed_measures"]["heating_system"]["scop_en14825_w55"] = None

        line = self.line(translate(document), "scop_en14825_w55")
        assert line.status is ReportStatus.DEFAULTED and 1 < line.value < 4.6
        assert "the pooled law calibrated to the building's scop_en14825_w35" in line.note

    @pytest.mark.parametrize(
        "generator, ratings, asset_class, size_in_kw, option",
        [
            ("condensing_gas_heating", {"power_in_watt": 30000}, ComponentType.GAS_HEATER, 30.0, "power_in_watt"),
            ("air_source_heat_pump", {"power_w35_in_watt": 9000, "power_w55_in_watt": 8000}, ComponentType.HEAT_PUMP, 8.0, "power_w55_in_watt"),
            ("air_source_heat_pump", {"power_w35_in_watt": 9000}, ComponentType.HEAT_PUMP, 9.0, "power_w35_in_watt"),
        ],
    )
    def test_the_cost_register_sizes_the_replaced_generator_from_its_stated_output(
        self, generator: str, ratings: Dict[str, Any], asset_class: ComponentType, size_in_kw: float, option: str
    ) -> None:
        """Physics and costs size one machine: the register takes the output the run's generator takes, and its line says which."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": generator, **ratings}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "district_heating"}}]
        system = translate(document)

        assert system.economic_context is not None
        old = system.economic_context.existing_assets.find(asset_class)
        assert old is not None and old.size == pytest.approx(size_in_kw)
        line = system.report.line("house.heating.nominal_power_in_kw")
        assert line is not None and line.value == pytest.approx(size_in_kw)
        assert f"the rated output the request states, {option}" in (line.note or "")

    def test_the_cost_register_sizes_a_kept_heat_pump_from_the_plans_rating_flow_temperature(self) -> None:
        """A package that keeps the heat pump and adds floor heating writes W35 and sizes the register at 14 kW.

        The baseline twin's radiators rate the old machine at 58.9 °C (W55, 12 kW); the plan twin's floor heating
        rates the same kept machine at 35 °C (W35, 14 kW). Physics and the economic register must size one machine.
        """
        document = baseline(
            {
                "already_performed_measures.heating_system": {
                    "type_of_system": "air_source_heat_pump",
                    "power_w35_in_watt": 14000,
                    "power_w55_in_watt": 12000,
                }
            }
        )
        document["package"]["measures"] = [
            {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}}
        ]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)
        heat_pump = next(
            config for name, _class_name, config in RealizedTwin.of(system.model).components if name == component
        )
        context = system.economic_context
        assert context is not None
        old = context.existing_assets.find(ComponentType.HEAT_PUMP)
        line = system.report.line("house.heating.nominal_power_in_kw")

        assert heat_pump.flow_temperature_in_celsius == pytest.approx(35.0, abs=0.05)
        assert config_of(system, component)["set_thermal_output_power_in_watt"] == pytest.approx(14000.0)
        assert old is not None and old.size == pytest.approx(14.0)
        assert line is not None and line.value == pytest.approx(14.0)
        assert "the rated output the request states, power_w35_in_watt" in (line.note or "")
        assert "35.0 °C" in (line.note or "")

    @pytest.mark.parametrize("generator", list(HeatGenerator))
    def test_a_request_without_ratings_writes_none_of_their_fields(self, generator: HeatGenerator) -> None:
        """The behaviour rule: without a rating option no edit comes from one, and every sized field stays the law's."""
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": generator.value}))

        assert not [edit for edit in system.edits if edit.source.startswith("heating_system.")]
        component = BaseFiles.generator_component(system.base_file_name)
        config = config_of(system, component)
        assert not set(config) & {*Targets.RATED_POWER_BY_CLASS.values(), Targets.HEATING_ROD_POWER}
        assert Targets.STORAGE_VOLUME not in config_of(system, Targets.BUFFER_STORAGE)


@pytest.mark.base
class TestTheBuildingsCavityFill:
    """The fill a cavity already holds: its extent counts only through the DRAFT rule of §3.3.3, which is listed."""

    def test_the_buildings_fill_extent_is_listed_with_its_layer_and_leaves_the_facade_alone(self) -> None:
        """A planned fill reads the extent; the building's does not, and its line carries the list's sentence for the layer."""
        cavity = {"building_config.envelope_details.facade.cavity_wall_exists": True}
        filled = translate(baseline({**cavity, "already_performed_measures.cavity_wall_insulation": {
            "material": ProbeSet.material_for("cavity_wall_insulation"), "fill_extent_in_percent": 50}}))
        unfilled = translate(baseline({**cavity, "already_performed_measures.cavity_wall_insulation": "none"}))

        assert config_of(filled, Targets.BUILDING) == config_of(unfilled, Targets.BUILDING)
        line = filled.report.line("home_inventory.already_performed_measures.cavity_wall_insulation.fill_extent_in_percent")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "an existing layer counts only through the element's stated U-value" in (line.note or "")


@pytest.mark.base
class TestAPlannedCavityFill:
    """A planned fill without a stated thickness is the facade's cavity width times its extent (the catalogue's note)."""

    @staticmethod
    def _filled(width_in_mm: int) -> TranslatedSystem:
        """Translate a cavity wall of one stated width and a planned fill to 50 %."""
        document = baseline(
            {
                "building_config.envelope_details.facade.cavity_wall_exists": True,
                "building_config.envelope_details.facade.cavity_width_in_mm": width_in_mm,
            }
        )
        document["package"]["measures"] = [
            {"id": "cavity_wall_insulation", "options": {"material": ProbeSet.material_for("cavity_wall_insulation"), "fill_extent_in_percent": 50}}
        ]
        return translate(document)

    def test_the_extent_of_a_wide_cavity_is_a_thicker_layer_than_of_a_narrow_one(self) -> None:
        """150 mm x 50 % is a 75 mm layer and 60 mm x 50 % a 30 mm one, so the two facades differ."""
        wide, narrow = self._filled(150), self._filled(60)

        facade = Targets.element_u_value(ThermalElement.FACADE)
        assert config_of(wide, Targets.BUILDING)[facade] < config_of(narrow, Targets.BUILDING)[facade]
        line = wide.report.line("home_inventory.building_config.envelope_details.facade.cavity_width_in_mm")
        assert line is not None and (line.status, line.value) == (ReportStatus.USED, 150)
        assert line.target == Targets.describe(Targets.BUILDING, facade)


@pytest.mark.base
class TestTheNewInsulationMeasures:
    """Route E step 4g: the thermal plaster and the room in the roof add a layer, and act on nothing else."""

    #: The two measures the step models, each with a material its materials.yaml rows offer.
    MODELLED: ClassVar[Tuple[str, ...]] = ("internal_thermal_plaster_insulation", "room_in_roof_insulation")

    @pytest.mark.parametrize("measure_id, element", [
        ("internal_thermal_plaster_insulation", ThermalElement.FACADE), ("room_in_roof_insulation", ThermalElement.ROOF)])
    def test_a_planned_layer_lowers_its_elements_u_value_on_the_building(self, measure_id: str, element: ThermalElement) -> None:
        """The Building is simulated with the composed U-value the element's note shows."""
        document = baseline()
        document["package"]["measures"] = [ProbeSet.package(measure_id)]
        request = Request.parse(document)
        applied = apply(request, request.measures, Whitelist.load())

        system = translate(document)

        written = config_of(system, Targets.BUILDING)[f"{element.value}_u_value_in_watt_per_m2_per_kelvin"]
        assert written == pytest.approx(applied.house["building"][element.value]["u_value_in_watt_per_m2_per_kelvin"])
        assert written < config_of(translate(baseline()), Targets.BUILDING)[f"{element.value}_u_value_in_watt_per_m2_per_kelvin"]

    @pytest.mark.parametrize("measure_id", MODELLED)
    def test_the_buildings_own_layer_is_listed_and_leaves_the_building_alone(self, measure_id: str) -> None:
        """An existing layer counts through a stated U-value only (hisim-route-e-existing-layers-8b5d), as for the other twelve."""
        layer = {"material": ProbeSet.material_for(measure_id), "thickness_in_mm": 40}
        stated = translate(baseline({f"already_performed_measures.{measure_id}": layer}))
        unstated = translate(baseline({f"already_performed_measures.{measure_id}": "none"}))

        assert config_of(stated, Targets.BUILDING) == config_of(unstated, Targets.BUILDING)
        line = stated.report.line(f"home_inventory.already_performed_measures.{measure_id}.thickness_in_mm")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "an existing layer counts only through the element's stated U-value" in (line.note or "")

    @pytest.mark.parametrize(
        "package",
        [None, *sorted(set(MeasureRegistry.INSULATION).difference(MODELLED))],
    )
    def test_a_request_without_them_translates_as_before_they_were_modelled(self, package: Optional[str], monkeypatch) -> None:
        """The behaviour rule: the two rows act only on a request naming their measure.

        The mockup's own package (``None``) and every other insulation measure alone translate to the
        same file and the same mapping report with the two rows taken out again, as they were until
        step 4g: the measures back on ``MeasureRegistry.not_modelled``.
        """
        document = copy.deepcopy(ContractFiles.request_mockup())
        if package is not None:
            document["package"]["measures"] = [ProbeSet.package(package)]
        modelled = translate(document)
        for measure_id in self.MODELLED:
            monkeypatch.delitem(MeasureRegistry.INSULATION, measure_id)
            monkeypatch.setitem(MeasureRegistry.BY_ID, measure_id, MeasureRegistry.not_modelled)

        unmodelled = translate(document)

        assert modelled.yaml_text == unmodelled.yaml_text
        assert modelled.report.to_json() == unmodelled.report.to_json()


@pytest.mark.base
class TestTheBuildingsDevices:
    """The building's own array, battery and air conditioner, as ``already_performed_measures`` states them."""

    #: The occurrence path of the building's array.
    ARRAY: ClassVar[str] = "home_inventory.already_performed_measures.photovoltaic_system"

    def test_a_house_batterys_stated_power_pins_the_inverter(self) -> None:
        """``battery_system.power_in_watt`` lands on custom_pv_inverter_power_generic_in_watt, reported used."""
        system = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 8, "power_in_watt": 3000}}))

        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == 8
        assert config[Targets.BATTERY_INVERTER] == 3000
        line = system.report.line("home_inventory.already_performed_measures.battery_system.power_in_watt")
        assert line is not None and line.status is ReportStatus.USED and line.value == 3000

    def test_a_house_battery_without_a_power_is_half_a_c_reported_as_a_default(self) -> None:
        """Absent: 0.5 C of the capacity, the catalogue's rule and the class's own."""
        system = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 8}}))

        line = system.report.line("home_inventory.already_performed_measures.battery_system.power_in_watt")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value == pytest.approx(8 * 500.0)

    def test_a_house_batterys_state_of_health_scales_the_usable_capacity_and_not_the_power(self) -> None:
        """10 kWh at 80 %: Battery holds 8 kWh, its inverter stays the rated battery's 0.5 C, and the line shows the product."""
        system = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 10, "state_of_health_in_percent": 80}}))

        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == pytest.approx(8.0)
        assert config[Targets.BATTERY_INVERTER] == pytest.approx(10 * 500.0)
        line = system.report.line("home_inventory.already_performed_measures.battery_system.state_of_health_in_percent")
        assert line is not None and (line.status, line.value) == (ReportStatus.USED, 80)
        assert "10 kWh rated x 80 / 100 = 8 kWh" in (line.note or "")
        assert "the cost engine prices the rated 10 kWh" in (line.note or "")

    def test_a_house_batterys_capacity_line_carries_the_usable_capacity_the_file_holds(self) -> None:
        """FieldLine.value of a used line is the value written when it is not the value sent: 8, not 10."""
        system = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 10, "state_of_health_in_percent": 80}}))

        line = system.report.line("home_inventory.already_performed_measures.battery_system.capacity_in_kwh")
        assert line is not None and (line.status, line.value) == (ReportStatus.USED, pytest.approx(8.0))
        assert line.target == Targets.describe(Targets.BATTERY, Targets.BATTERY_CAPACITY)
        assert "rated capacity times the state of health: 10 kWh rated x 80 / 100 = 8 kWh" in (line.note or "")

    def test_a_house_batterys_state_of_health_stated_as_null_is_a_battery_as_new(self) -> None:
        """A null states no fade: the run holds the rated capacity, and the line is defaulted with 100, not a translator error."""
        system = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 8, "state_of_health_in_percent": None}}))

        assert config_of(system, Targets.BATTERY)[Targets.BATTERY_CAPACITY] == 8
        line = system.report.line("home_inventory.already_performed_measures.battery_system.state_of_health_in_percent")
        assert line is not None and (line.status, line.value) == (ReportStatus.DEFAULTED, 100.0)
        assert (line.note or "").startswith("not stated (null)")

    def test_a_planned_batterys_state_of_health_scales_its_usable_capacity_and_not_its_power(self) -> None:
        """A plan's 10 kWh at 80 %: Battery holds 8 kWh, and its inverter stays the rated battery's 5000 W."""
        document = baseline()
        document["package"]["measures"] = [{"id": "battery_system", "options": {"capacity_in_kwh": 10, "state_of_health_in_percent": 80}}]
        system = translate(document)

        config = config_of(system, Targets.BATTERY)
        assert config[Targets.BATTERY_CAPACITY] == pytest.approx(8.0)
        assert config[Targets.BATTERY_INVERTER] == pytest.approx(5000.0)

    def test_a_planned_battery_replaces_the_buildings_faded_one_with_one_as_new(self) -> None:
        """The measure describes the new battery: without a state of health it holds its whole capacity."""
        document = baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 5, "state_of_health_in_percent": 70}})
        document["package"]["measures"] = [{"id": "battery_system", "options": {"capacity_in_kwh": 10}}]
        system = translate(document)

        assert config_of(system, Targets.BATTERY)[Targets.BATTERY_CAPACITY] == 10
        line = system.report.line("home_inventory.already_performed_measures.battery_system.state_of_health_in_percent")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert "replaced the device" in (line.note or "")

    def test_a_battery_as_new_writes_what_a_battery_without_a_state_of_health_writes(self) -> None:
        """100 % is the rated capacity, so the file is the same; the name is the request's hash and differs."""
        stated = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 8, "state_of_health_in_percent": 100}}))
        unstated = translate(baseline({"already_performed_measures.battery_system": {"capacity_in_kwh": 8}}))

        assert stated.yaml_text.split("\n", 2)[2] == unstated.yaml_text.split("\n", 2)[2]

    #: The roof faces the device tests name: the mockup's south face and two more, by azimuth and tilt.
    FACES: ClassVar[List[Dict[str, Any]]] = [
        {"azimuth_in_degree": 180, "tilt_in_degree": 30, "area_in_m2": 76.0, "shading_losses_in_percent": 5},
        {"azimuth_in_degree": 260, "tilt_in_degree": 20, "area_in_m2": 20.0},
        {"azimuth_in_degree": 90, "tilt_in_degree": 45, "area_in_m2": 40.0},
    ]

    #: The path of the roof's faces.
    ROOF_FACES: ClassVar[str] = "building_config.envelope_details.roof.faces"

    def test_the_buildings_collector_area_and_orientation_reach_the_collector(self) -> None:
        """The record's share of its face is the area and the face its orientation; the record's leaves and the face's are used."""
        record = {"azimuth_in_degree": 90, "tilt_in_degree": 45, "used_area_in_percent": 15}
        system = translate(
            baseline(
                {
                    self.ROOF_FACES: self.FACES,
                    "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                    "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only", "faces": [record]},
                }
            )
        )

        config = config_of(system, Targets.SOLAR_THERMAL)
        assert (config[Targets.COLLECTOR_AREA], config[Targets.AZIMUTH], config[Targets.TILT]) == (pytest.approx(6.0), 90, 45)
        for name, value in (("used_area_in_percent", 6.0), ("azimuth_in_degree", 90), ("tilt_in_degree", 45)):
            line = system.report.line(f"home_inventory.already_performed_measures.solar_thermal_system.faces[0].{name}")
            assert line is not None and (line.status, line.value) == (ReportStatus.USED, pytest.approx(value)), name
        for name in ("area_in_m2", "azimuth_in_degree", "tilt_in_degree"):
            line = system.report.line(f"home_inventory.{self.ROOF_FACES}[2].{name}")
            assert line is not None and line.status is ReportStatus.USED, name
        shading = system.report.line(f"home_inventory.{self.ROOF_FACES}[0].shading_losses_in_percent")
        assert shading is not None and shading.status is ReportStatus.NOT_IMPLEMENTED_YET

    def test_a_planned_collector_states_its_own_faces_and_the_buildings_records_are_approximated(self) -> None:
        """The measure's records and supplies describe the new collector; the building's records and supplies describe the one it replaced."""
        document = baseline(
            {
                self.ROOF_FACES: self.FACES,
                "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                "already_performed_measures.solar_thermal_system": {
                    "supplies": "dhw_and_space_heating",
                    "faces": [{"azimuth_in_degree": 90, "tilt_in_degree": 45, "used_area_in_percent": 10}],
                },
            }
        )
        document["package"]["measures"] = [
            {"id": "solar_thermal_system", "options": {"supplies": "dhw_only", "faces": [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 10}]}}
        ]
        system = translate(document)

        config = config_of(system, Targets.SOLAR_THERMAL)
        assert (config[Targets.COLLECTOR_AREA], config[Targets.AZIMUTH], config[Targets.TILT]) == (pytest.approx(7.6), 180, 30)
        for name in ("used_area_in_percent", "azimuth_in_degree", "tilt_in_degree"):
            line = system.report.line(f"home_inventory.already_performed_measures.solar_thermal_system.faces[0].{name}")
            assert line is not None and line.status is ReportStatus.APPROXIMATED, name
        supplies = system.report.line("home_inventory.already_performed_measures.solar_thermal_system.supplies")
        assert supplies is not None and (supplies.status, supplies.value) == (ReportStatus.APPROXIMATED, "dhw_and_space_heating")
        assert "replaces the building's collector" in (supplies.note or "")
        area = system.report.line(f"home_inventory.{self.ROOF_FACES}[0].area_in_m2")
        assert area is not None and area.status is ReportStatus.USED

    def test_a_planned_collector_with_dhw_and_space_heating_does_not_claim_it_was_simulated_on_the_building_line(self) -> None:
        """When the plan states dhw_and_space_heating, the measure reports NIY and the building line only notes replacement."""
        document = baseline(
            {
                "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"},
            }
        )
        document["package"]["measures"] = [
            {"id": "solar_thermal_system", "options": {"supplies": "dhw_and_space_heating"}}
        ]
        system = translate(document)

        building_line = system.report.line("home_inventory.already_performed_measures.solar_thermal_system.supplies")
        assert building_line is not None and (building_line.status, building_line.value) == (ReportStatus.APPROXIMATED, "dhw_only")
        assert "simulated with" not in (building_line.note or "")
        measure_supplies = [
            option
            for measure in system.report.measures()
            if measure["id"] == "solar_thermal_system"
            for option in measure["options"]
            if option["name"] == "supplies"
        ]
        assert len(measure_supplies) == 1 and measure_supplies[0]["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value

    def test_an_explicit_null_building_supplies_defaults_instead_of_crashing(self) -> None:
        """Explicit supplies: null is treated as unstated rather than crashing with TranslatorError."""
        document = baseline(
            {
                "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                "already_performed_measures.solar_thermal_system": {"supplies": None},
            }
        )
        system = translate(document)

        line = system.report.line("home_inventory.already_performed_measures.solar_thermal_system.supplies")
        assert line is not None and (line.status, line.value) == (ReportStatus.DEFAULTED, "dhw_only")

    def test_a_planned_collector_leaving_supplies_unset_reports_the_buildings_stated_supplies(self) -> None:
        """The building's line names what the building stated, not the planned default that replaced it."""
        document = baseline(
            {
                "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                "already_performed_measures.solar_thermal_system": {"supplies": "dhw_and_space_heating"},
            }
        )
        document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {}}]
        system = translate(document)

        line = system.report.line("home_inventory.already_performed_measures.solar_thermal_system.supplies")
        assert line is not None and (line.status, line.value) == (ReportStatus.NOT_IMPLEMENTED_YET, "dhw_and_space_heating")

    def test_a_collector_whose_records_give_no_area_is_sized_by_the_twins_law(self) -> None:
        """A record stating only its power gives no area and no face: the area stays AUTO and the record's power is listed."""
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                    "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only", "faces": [{"power_in_watt": 3000}]},
                }
            )
        )

        config = config_of(system, Targets.SOLAR_THERMAL)
        assert Targets.COLLECTOR_AREA not in config
        assert (config[Targets.AZIMUTH], config[Targets.TILT]) == (RoofDefaults.AZIMUTH, RoofDefaults.TILT_BY_ROOF_SHAPE["pitched"])
        line = system.report.line("home_inventory.already_performed_measures.solar_thermal_system.faces[0].power_in_watt")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET

    def test_a_collector_on_the_south_face_at_the_roofs_tilt_is_oriented_as_one_naming_no_face(self) -> None:
        """The translator's own orientation is due south at the roof's tilt, so naming that face moves nothing but the area."""
        heating = {"already_performed_measures.heating_system.type_of_system": "condensing_gas_heating"}
        named = translate(
            baseline({**heating, "already_performed_measures.solar_thermal_system": {"faces": [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "power_in_watt": 3000}]}})
        )
        unnamed = translate(baseline({**heating, "already_performed_measures.solar_thermal_system": {"faces": [{"power_in_watt": 3000}]}}))

        assert config_of(named, Targets.SOLAR_THERMAL) == config_of(unnamed, Targets.SOLAR_THERMAL)

    def test_one_face_record_is_the_pv_system_simulated(self) -> None:
        """A single record's power, azimuth and tilt pin the PV system and are reported used, each at its own path."""
        record = {"power_in_watt": 3000, "azimuth_in_degree": 260, "tilt_in_degree": 20}
        system = translate(baseline({self.ROOF_FACES: self.FACES, "already_performed_measures.photovoltaic_system": {"faces": [record]}}))

        config = config_of(system, Targets.PV)
        assert (config[Targets.POWER_IN_WATT], config[Targets.AZIMUTH], config[Targets.TILT]) == (3000, 260, 20)
        for name, value in record.items():
            line = system.report.line(f"{self.ARRAY}.faces[0].{name}")
            assert line is not None and (line.status, line.value) == (ReportStatus.USED, value), name
        face = system.report.line(f"home_inventory.{self.ROOF_FACES}[1].azimuth_in_degree")
        assert face is not None and (face.status, face.target) == (ReportStatus.USED, Targets.describe(Targets.PV, Targets.AZIMUTH))

    def test_several_face_records_are_one_pv_system_of_their_summed_power_oriented_as_the_largest(self) -> None:
        """Until a twin carries one PVSystem per face: every power is approximated, and every orientation but the largest's."""
        records = [
            {"power_in_watt": 1000, "azimuth_in_degree": 260, "tilt_in_degree": 20},
            {"power_in_watt": 3000, "azimuth_in_degree": 90, "tilt_in_degree": 45},
        ]
        system = translate(baseline({self.ROOF_FACES: self.FACES, "already_performed_measures.photovoltaic_system": {"faces": records}}))

        config = config_of(system, Targets.PV)
        assert (config[Targets.POWER_IN_WATT], config[Targets.AZIMUTH], config[Targets.TILT]) == (4000, 90, 45)
        statuses = {
            (index, name): system.report.line(f"{self.ARRAY}.faces[{index}].{name}").status  # type: ignore[union-attr]
            for index in (0, 1)
            for name in records[0]
        }
        assert statuses == {
            (0, "power_in_watt"): ReportStatus.APPROXIMATED,
            (0, "azimuth_in_degree"): ReportStatus.APPROXIMATED,
            (0, "tilt_in_degree"): ReportStatus.APPROXIMATED,
            (1, "power_in_watt"): ReportStatus.APPROXIMATED,
            (1, "azimuth_in_degree"): ReportStatus.USED,
            (1, "tilt_in_degree"): ReportStatus.USED,
        }
        note = system.report.line(f"{self.ARRAY}.faces[0].power_in_watt").note  # type: ignore[union-attr]
        assert note is not None and "2 face records (azimuth 260°, tilt 20°, azimuth 90°, tilt 45°) are simulated as one PV system" in note

    def test_face_records_of_equal_power_give_one_pv_system_and_one_report_in_either_order(self) -> None:
        """``faces`` is unordered: listed both ways, the system is the same and each record gets the same lines."""
        east = {"power_in_watt": 4000, "azimuth_in_degree": 90, "tilt_in_degree": 45}
        west = {"power_in_watt": 4000, "azimuth_in_degree": 260, "tilt_in_degree": 20}
        systems = []
        lines = []
        for records in ([east, west], [west, east]):
            system = translate(baseline({self.ROOF_FACES: self.FACES, "already_performed_measures.photovoltaic_system": {"faces": records}}))
            config = config_of(system, Targets.PV)
            systems.append((config[Targets.POWER_IN_WATT], config[Targets.AZIMUTH], config[Targets.TILT]))
            lines.append(
                {
                    (record["azimuth_in_degree"], name): (line.status, line.value, line.note)
                    for index, record in enumerate(records)
                    for name in record
                    for line in [system.report.line(f"{self.ARRAY}.faces[{index}].{name}")]
                    if line is not None
                }
            )

        assert systems[0] == systems[1] == (8000, 90, 45)
        assert lines[0][(90, "azimuth_in_degree")][0] is ReportStatus.USED
        assert lines[0][(260, "azimuth_in_degree")][0] is ReportStatus.APPROXIMATED
        assert {key: value[:2] for key, value in lines[0].items()} == {key: value[:2] for key, value in lines[1].items()}

    def test_the_oldest_face_record_dates_the_pv_system(self) -> None:
        """Each record states its year, and every year is a used line of the economics stage."""
        records = [{"power_in_watt": 3000, "installation_year": 2018}, {"power_in_watt": 1000, "azimuth_in_degree": 180, "tilt_in_degree": 30, "installation_year": 2012}]
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"faces": records}}))

        array = system.economic_context.existing_assets.find(ComponentType.PV)  # type: ignore[union-attr]
        assert array is not None and array.installation_year == 2012
        for index, record in enumerate(records):
            line = system.report.line(f"{self.ARRAY}.faces[{index}].installation_year")
            assert line is not None and (line.status, line.value) == (ReportStatus.USED, record["installation_year"])
            assert line.target == Translator.ECONOMICS_TARGET

    def test_a_device_stated_as_present_is_simulated_and_booked_at_one_size(self) -> None:
        """``{}`` for the array and the battery: the costs book the size the run simulates, and the report states it.

        The roof-area law sizes the array and one day of the household's electricity the battery
        (owner decision of 2026-12-05); the register used to book 1 kW and 1 kWh beside them.
        """
        system = translate(
            baseline({"already_performed_measures.photovoltaic_system": {}, "already_performed_measures.battery_system": {}})
        )
        twin = RealizedTwin.of(system.model)
        register = system.economic_context.existing_assets  # type: ignore[union-attr]

        for component, asset_class in ((Targets.PV, ComponentType.PV), (Targets.BATTERY, ComponentType.BATTERY)):
            facts = twin.facts_of_component(component)
            asset = register.find(asset_class)
            assert facts is not None and asset is not None
            assert asset.size == pytest.approx(facts.size) and facts.size > 1.0, component
            line = system.report.line(f"economic_context.existing_assets.{component}")
            assert line is not None and line.status is ReportStatus.APPROXIMATED
            assert line.value["size"] == pytest.approx(facts.size), component
        capacity = system.report.line("home_inventory.already_performed_measures.battery_system.capacity_in_kwh")
        assert capacity is not None and capacity.value == pytest.approx(register.find(ComponentType.BATTERY).size)
        array = system.report.line(self.ARRAY)
        assert array is not None and "economic_context.existing_assets.PVSystem" in (array.note or "")

    def test_a_house_pv_records_share_of_its_face_has_no_target(self) -> None:
        """The power sizes the PV system; the record's share of its face is listed, deliberately."""
        record = {"power_in_watt": 4200, "azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 25}
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"faces": [record]}}))

        assert config_of(system, Targets.PV)[Targets.POWER_IN_WATT] == 4200
        share = system.report.line(f"{self.ARRAY}.faces[0].used_area_in_percent")
        assert share is not None and share.status is ReportStatus.NOT_IMPLEMENTED_YET
        power = system.report.line(f"{self.ARRAY}.faces[0].power_in_watt")
        assert power is not None and power.status is ReportStatus.USED

    def test_a_faces_shading_loss_is_not_implemented_at_its_path(self) -> None:
        """The PV model has no shading loss; the face's leaf carries the list's sentence, also where a record orients by the face."""
        system = translate(
            baseline(
                {
                    self.ROOF_FACES: self.FACES,
                    "already_performed_measures.photovoltaic_system": {"faces": [{"power_in_watt": 3000, "azimuth_in_degree": 180, "tilt_in_degree": 30}]},
                }
            )
        )

        line = system.report.line(f"home_inventory.{self.ROOF_FACES}[0].shading_losses_in_percent")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "unshaded" in (line.note or "")
        unread = system.report.line(f"home_inventory.{self.ROOF_FACES}[1].azimuth_in_degree")
        assert unread is not None and unread.status is ReportStatus.NOT_IMPLEMENTED_YET, "no simulated record names that face"

    def test_every_leaf_of_the_air_conditioners_is_accounted_for_with_the_block(self) -> None:
        """The whole occurrence is not_implemented_yet; every leaf, rating-point fields included, carries the block's sentence."""
        unit = {
            "type_of_system": "split",
            "installation_year": 2012,
            "cooling_rating_points": [{"outdoor_temperature_in_celsius": 35, "efficiency": 3.0, "capacity_in_watt": 3000}],
        }
        document = baseline({"already_performed_measures.air_conditioners": unit})
        system = translate(document)

        system.report.assert_complete(document)
        for leaf in MappingReport.request_leaves(document):
            if leaf.startswith("home_inventory.already_performed_measures.air_conditioners"):
                line = system.report.line(leaf)
                assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET, leaf

    @pytest.mark.parametrize(
        "key, occurrence, measure, superseded",
        [
            (
                "photovoltaic_system", {"faces": [{"power_in_watt": 3000}]},
                {"id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 5000}]}}, ("faces[0].power_in_watt",),
            ),
            (
                "battery_system", {"capacity_in_kwh": 5, "power_in_watt": 2000},
                {"id": "battery_system", "options": {"capacity_in_kwh": 10}}, ("capacity_in_kwh", "power_in_watt"),
            ),
        ],
    )
    def test_a_value_of_the_device_a_measure_replaces_is_reported_rather_than_a_translator_error(
        self, key: str, occurrence: Dict[str, Any], measure: Dict[str, Any], superseded: Tuple[str, ...]
    ) -> None:
        """The measure describes the new device; the old one's sizing has nothing left to size."""
        document = baseline({f"already_performed_measures.{key}": occurrence})
        document["package"]["measures"] = [measure]
        system = translate(document)

        system.report.assert_complete(document)
        for name in superseded:
            line = system.report.line(f"home_inventory.already_performed_measures.{key}.{name}")
            assert line is not None and line.status is ReportStatus.APPROXIMATED, name
            assert f"the {measure['id']} measure replaced" in (line.note or ""), name


@pytest.mark.base
class TestAValueThatSelectsNothingIsNotUsed:
    """hisim-7hq9 and hisim-l56w: a value the twin simulates whatever the request says is approximated.

    Each of these leaves has one value that describes what every twin already simulates and
    others that are on the list and run the same twin. So the value that agrees writes nothing
    and selects nothing: its line is ``approximated``, with a sentence that is not a substitution,
    and the file is the same whichever value the request carried.
    """

    #: (the agreeing statement, the path of its line, a listed statement, the path of its line); a statement is
    #: one ``already_performed_measures`` key and its value.
    CASES: ClassVar[List[Tuple[Dict[str, Any], str, Dict[str, Any], str]]] = [
        (
            {"ventilation_system": "none"}, "home_inventory.already_performed_measures.ventilation_system",
            {"ventilation_system": {"type_of_system": "mechanical_extract"}},
            "home_inventory.already_performed_measures.ventilation_system.type_of_system",
        ),
        (
            {"hot_water_system": {"type_of_system": "from_space_heating_cylinder"}},
            "home_inventory.already_performed_measures.hot_water_system.type_of_system",
            {"hot_water_system": {"type_of_system": "electric_storage_water_heater"}},
            "home_inventory.already_performed_measures.hot_water_system.type_of_system",
        ),
        (
            {"solar_thermal_system": {"supplies": "dhw_only"}}, "home_inventory.already_performed_measures.solar_thermal_system.supplies",
            {"solar_thermal_system": {"supplies": "dhw_and_space_heating"}},
            "home_inventory.already_performed_measures.solar_thermal_system.supplies",
        ),
    ]

    @pytest.mark.parametrize("agreeing, path, listed, listed_path", CASES, ids=[case[1] for case in CASES])
    def test_the_agreeing_value_is_approximated_and_the_file_does_not_move(
        self, agreeing: Dict[str, Any], path: str, listed: Dict[str, Any], listed_path: str
    ) -> None:
        """The agreeing value and a listed one translate to the same energy system."""
        agreeing_system = translate(baseline({f"already_performed_measures.{key}": value for key, value in agreeing.items()}))
        other = translate(baseline({f"already_performed_measures.{key}": value for key, value in listed.items()}))

        line = agreeing_system.report.line(path)
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert "selects nothing" in (line.note or "")
        assert "modelled as" not in (line.note or "")
        other_line = other.report.line(listed_path)
        assert other_line is not None and other_line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert agreeing_system.model.components == other.model.components

    def test_a_separate_heat_pump_on_a_heat_pump_house_is_the_space_heating_one(self) -> None:
        """The heat pump makes the hot water too, which stands in for a separate one."""
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system.type_of_system": "air_source_heat_pump",
                    "already_performed_measures.hot_water_system": {"type_of_system": "outdoor_air_heat_pump_water_heater"},
                }
            )
        )

        line = system.report.line("home_inventory.already_performed_measures.hot_water_system.type_of_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note == SelectsNothing.HOT_WATER_SEPARATE_HEAT_PUMP

    def test_a_supply_the_plan_removed_explains_the_new_system_not_the_old(self) -> None:
        """A planned type with no supply value replaces the building's; the line explains the planned one.

        Example: the air-source heat-pump house with an outdoor-air heat-pump water heater installs a
        ``gas_storage_water_heater``. The line no longer explains the removed heat pump water heater but carries the
        planned type's list note, and the energy system is the one the heat-pump house with its cylinder runs.
        """
        heat_pump = {"already_performed_measures.heating_system.type_of_system": "air_source_heat_pump"}
        document = baseline(
            {**heat_pump, "already_performed_measures.hot_water_system.type_of_system": "outdoor_air_heat_pump_water_heater"}
        )
        document["package"]["measures"] = [{"id": "hot_water_system", "options": {"type_of_system": "gas_storage_water_heater"}}]

        system = translate(document)

        line = system.report.line(InventoryPaths.occurrence_option("hot_water_system", "type_of_system"))
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.value == "gas_storage_water_heater"
        assert line.note is not None and "heat pump" not in line.note
        unstated = translate(baseline(heat_pump))
        assert system.model.components == unstated.model.components


@pytest.mark.base
class TestTheEmitterOnDirectElectricHeating:
    """hisim-vdbp: a stated emitter beside direct electric heating, which has no water circuit for it."""

    NOTE = "The emitter is not used because direct electric heating has no water circuit."

    @pytest.mark.parametrize(
        "emitter",
        [
            "surface_heating",
            "low_temperature_radiator",
            "conventional_radiator",
        ],
    )
    def test_every_emitter_is_reported_as_not_used(self, emitter: str) -> None:
        """Including the low-temperature radiator, whose surface-heating substitution does not apply here."""
        document = baseline(
            {
                "already_performed_measures.heating_system": {"type_of_system": "electric_heating"},
                "already_performed_measures.heat_distribution_system": {"type_of_system": emitter},
            }
        )
        system = translate(document)

        system.report.assert_complete(document)
        line = system.report.line("home_inventory.already_performed_measures.heat_distribution_system.type_of_system")
        assert line is not None
        assert (line.status, line.value, line.note) == (ReportStatus.NOT_IMPLEMENTED_YET, emitter, self.NOTE)
        assert not config_of(system, Targets.HEAT_DISTRIBUTION_CONTROLLER)

    @pytest.mark.parametrize(
        "emitter, member", [("surface_heating", "FLOORHEATING"), ("conventional_radiator", "RADIATOR")]
    )
    def test_a_heat_pump_still_uses_it(self, emitter: str, member: str) -> None:
        """A generator with a water circuit is unchanged."""
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump"},
                    "already_performed_measures.heat_distribution_system": {"type_of_system": emitter},
                }
            )
        )

        line = system.report.line("home_inventory.already_performed_measures.heat_distribution_system.type_of_system")
        assert line is not None and (line.status, line.value) == (ReportStatus.USED, member)


@pytest.mark.base
class TestAnEmitterMeasureOnDirectElectricHeating:
    """Emitters beside direct electric heating: a plan installing them is refused, so the translator sees only the rest.

    The refusal itself (``heat_distribution.no_water_circuit``) is tested in ``test_request.py``. Here: the heat pump
    that brings the first water circuit keeps the measure used, and the building's emitters stated as ``{}`` are not used.
    """

    @pytest.mark.parametrize("generator", ["electric_heating", "electric_storage_heater"])
    def test_the_buildings_empty_emitters_are_not_used(self, generator: str) -> None:
        """``{}`` states emitters of no type; beside direct electric heating or a storage heater they carry nothing."""
        document = baseline(
            {
                "already_performed_measures.heating_system": {"type_of_system": generator},
                "already_performed_measures.hot_water_system": {"type_of_system": "electric_storage_water_heater"},
                "already_performed_measures.heat_distribution_system": {},
            }
        )
        system = translate(document)
        system.report.assert_complete(document)

        line = system.report.line("home_inventory.already_performed_measures.heat_distribution_system")
        assert line is not None
        assert (line.status, line.value, line.note) == (
            ReportStatus.NOT_IMPLEMENTED_YET, {}, "The emitters are not used because direct electric heating has no water circuit."
        )
        assert not config_of(system, Targets.HEAT_DISTRIBUTION_CONTROLLER)

    def test_the_buildings_empty_emitters_beside_a_boiler_are_the_default_radiators(self) -> None:
        """The list's entry is conditioned on electric heating, so a gas house's ``{}`` keeps the default emitters."""
        document = baseline({"already_performed_measures.heat_distribution_system": {}})
        system = translate(document)

        line = system.report.line("home_inventory.already_performed_measures.heat_distribution_system")
        assert line is not None
        assert (line.status, line.value) == (ReportStatus.DEFAULTED, {"type_of_system": "conventional_radiator"})

    def test_the_lists_emitter_conditions_name_the_generators_without_a_water_circuit(self) -> None:
        """Each conditioned emitter entry spells ``electric_heating``; it must be exactly what ``without_water_circuit`` names.

        A generator added there without these entries would leave its emitters ``used`` beside a twin without them.
        """
        without = {generator.value for generator in HeatGenerator.without_water_circuit()}
        conditioned = {
            entry.item: entry.when for entry in Whitelist.load().entries() if entry.item.startswith("heat_distribution_system") and entry.when is not None
        }

        assert set(conditioned) == {
            "heat_distribution_system", "heat_distribution_system.type_of_system", "heat_distribution_system.type_of_system=low_temperature_radiator"
        }
        assert {(when.field, frozenset(when.values)) for when in conditioned.values()} == {("heating.type_of_system", frozenset(without))}

    def test_a_heat_pump_bringing_the_first_water_circuit_still_uses_the_measure(self) -> None:
        """A wet generator in the package must keep the emitter measure used and priced, not listed."""
        document = baseline(
            {"already_performed_measures.heating_system": {"type_of_system": "electric_heating"}}
        )
        document["package"]["measures"] = [
            {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}},
            {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}},
        ]
        system = translate(document)
        system.report.assert_complete(document)

        line = next(row for row in system.report.measures() if row["id"] == "heat_distribution_system")
        assert line["status"] == ReportStatus.USED.value
        assert config_of(system, Targets.HEAT_DISTRIBUTION_CONTROLLER)

        record = EconomicsStageRecords.of_report(system.report.to_json())
        assert record.measures == ("heating_system", "heat_distribution_system")
        assert record.subjects.get("HeatDistributionSystem") == "heat_distribution_system"
        assert record.subjects.get("MoreAdvancedHeatPumpHPLib") == "heating_system"


@pytest.mark.base
class TestTheBoilersInstallationYear:
    """hisim-component-physics-4g9.66: the existing boiler's year picks its efficiency row; a new boiler is current."""

    PATH = "home_inventory.already_performed_measures.heating_system.installation_year"

    def test_the_existing_boilers_year_reaches_the_boiler_and_its_line_says_so(self) -> None:
        """The mockup's gas boiler of 1995, kept, takes the 1990s row; the line stays the economics stage's."""
        system = translate(baseline({"already_performed_measures.heating_system.installation_year": 1995}))

        config = config_of(system, BaseFiles.generator_component(system.base_file_name))
        assert config[Targets.INSTALLATION_YEAR] == 1995
        line = system.report.line(self.PATH)
        assert line is not None and line.status is ReportStatus.USED
        assert line.target == Translator.ECONOMICS_TARGET
        assert line.note is not None and "efficiency row" in line.note

    @pytest.mark.parametrize("generator", ["pellet_heating", "biomass_heating", "woodchip_heating"])
    def test_a_wood_boilers_line_says_the_year_does_not_change_its_efficiency(self, generator: str) -> None:
        """A pellet or wood-chip boiler takes its product data whatever the year; no IWU decade row is claimed."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": generator, "installation_year": 1995}}))

        line = system.report.line(self.PATH)
        assert line is not None and line.note is not None
        assert "whatever the year" in line.note and "IWU" not in line.note

    def test_a_replaced_boiler_leaves_no_year_on_the_new_one(self) -> None:
        """A heating_system measure that installs a condensing gas boiler makes it a current boiler."""
        document = baseline({"already_performed_measures.heating_system.installation_year": 1995})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating"}}]
        system = translate(document)

        assert system.base_file_name == BaseFiles.select(HeatGenerator.CONDENSING_GAS_HEATING, with_solar_thermal=False)
        component = BaseFiles.generator_component(system.base_file_name)
        assert _entry(system, component) is not None  # the boiler is there
        assert Targets.INSTALLATION_YEAR not in config_of(system, component)


@pytest.mark.base
class TestBiomass:
    """renovisorissues #76 point 1: logs run on the pellet twin, and their line says what that means."""

    def test_logs_say_they_are_priced_and_emitted_as_pellets(self) -> None:
        """biomass_heating keeps the pellet twin, and its note says what that means for cost and CO2."""
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": "biomass_heating"}))

        assert system.base_file_name == BaseFiles.select(HeatGenerator.PELLET_HEATING, with_solar_thermal=False)
        line = system.report.line("home_inventory.already_performed_measures.heating_system.type_of_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and "priced and their CO2 counted as wood pellets" in line.note


@pytest.mark.base
class TestElectricHeating:
    """Electric heating is a direct-acting heater at the all-day rate, and its line says so (renovisorissues #100)."""

    def test_the_house_line_is_approximated_with_the_tariff_sentence(self) -> None:
        """The electric-heating twin runs, and the generator's line names what it does not model."""
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": "electric_heating"}))

        assert system.base_file_name == BaseFiles.select(HeatGenerator.ELECTRIC_HEATING, with_solar_thermal=False)
        line = system.report.line("home_inventory.already_performed_measures.heating_system.type_of_system")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note == "direct-acting electric heating at the all-day rate; night-storage heaters are not modelled"


@pytest.mark.base
class TestHydrogenHeating:
    """Hydrogen is counted at 0 kg CO2 per kWh, and its line says green hydrogen is assumed (renovisorissues #91)."""

    def test_the_house_line_is_used_with_the_green_hydrogen_sentence(self) -> None:
        """The hydrogen-boiler twin runs as asked, so the line stays used and carries the assumption."""
        system = translate(baseline({"already_performed_measures.heating_system.type_of_system": "hydrogen_heating"}))

        assert system.base_file_name == BaseFiles.select(HeatGenerator.HYDROGEN_HEATING, with_solar_thermal=False)
        line = system.report.line("home_inventory.already_performed_measures.heating_system.type_of_system")
        assert line is not None and line.status is ReportStatus.USED
        assert line.note == "green hydrogen assumed: 0 kg CO2 per kWh"

    def test_a_gas_boiler_line_carries_no_assumption(self) -> None:
        """The sentence is hydrogen's alone: the mockup's gas boiler keeps a used line with no note."""
        system = translate(baseline())

        line = system.report.line("home_inventory.already_performed_measures.heating_system.type_of_system")
        assert line is not None and line.status is ReportStatus.USED
        assert line.note is None


#: The five elements, by their request names.
ELEMENTS = tuple(element.value for element in ThermalElement)

#: The U-value config field of each element on the ``Building``.
U_FIELDS = {element: f"{element}_u_value_in_watt_per_m2_per_kelvin" for element in ELEMENTS}


def undescribed(inventory: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Return the mockup's baseline with every element U-value removed and the given inventory paths set.

    The Irish detached house of 1975 whose household knows nothing about its walls: the case
    ``retrofit_status`` exists for. The roof, facade and floor U-values are in their envelope blocks,
    the windows' and the doors' in their occurrences.
    """
    document = baseline(inventory)
    for block in document["home_inventory"]["building_config"]["envelope_details"].values():
        block.pop("u_value_in_watt_per_m2_per_kelvin", None)
    for key in InventoryPaths.OPENING_OCCURRENCES.values():
        document["home_inventory"]["already_performed_measures"][key].pop("u_value_in_watt_per_m2_per_kelvin", None)
    return document


def u_value_path(element: str) -> str:
    """Return the request path of one element's U-value, e.g. ``…already_performed_measures.windows.u_value_in_watt_per_m2_per_kelvin``."""
    return InventoryPaths.element_field(ThermalElement(element), "u_value_in_watt_per_m2_per_kelvin")


def realized_building(system: TranslatedSystem) -> Any:
    """Return the ``BuildingInformation`` the run would build from a translated file, without simulating.

    The loader's group expansion, class binding and sizing kernel resolve the Building's config
    (:class:`hisim.renovisor.economics.RealizedTwin`), and the Building derives its envelope from it.
    """
    from hisim.components.building import BuildingInformation  # pylint: disable=import-outside-toplevel

    twin = RealizedTwin.of(system.model)
    config = next(config for _, class_name, config in twin.components if class_name == "Building")
    return BuildingInformation(config)


@pytest.mark.base
class TestTheRetrofitStatus:
    """``building_config.general.retrofit_status`` selects the TABULA variant, a whole row (!24 and !25)."""

    STATES = ("unrenovated", "usual_refurb", "advanced_refurb")

    def test_three_states_give_three_envelopes_that_fall_from_unrenovated_to_advanced(self) -> None:
        """The spec's done-when: the translated Building points at the variant, and its U-values fall."""
        systems = [translate(undescribed({"building_config.general.retrofit_status": state})) for state in self.STATES]

        codes = [constructor_of(system, Targets.BUILDING)["building_code"] for system in systems]  # type: ignore[index]
        assert codes == [f"IE.N.SFH.05.Gen.ReEx.001.{variant}" for variant in ("001", "002", "003")]
        for system in systems:
            config = config_of(system, Targets.BUILDING)
            assert not set(U_FIELDS.values()) & set(config), "an undescribed element leaves its field unset"
        buildings = [realized_building(system) for system in systems]
        for element in ("facade", "roof", "window"):
            values = [getattr(building, U_FIELDS[element]) for building in buildings]
            assert values[0] > values[1] >= values[2], (element, values)
        conductances = [building.heat_conductance_ventilation_in_watt_per_kelvin for building in buildings]
        assert conductances[0] > conductances[1] > conductances[2]

    @pytest.mark.parametrize("state, variant", [("usual_refurb", "002"), ("advanced_refurb", "003")])
    def test_an_undescribed_element_is_defaulted_to_the_variants_u_value(self, state: str, variant: str) -> None:
        """The line names the value the Building uses, and the row it came from."""
        system = translate(undescribed({"building_config.general.retrofit_status": state}))
        building = realized_building(system)

        for element in ELEMENTS:
            line = system.report.line(u_value_path(element))
            assert line is not None and line.status is ReportStatus.DEFAULTED, element
            assert line.value == pytest.approx(getattr(building, U_FIELDS[element])), element
            assert f"IE.N.SFH.05.Gen.ReEx.001.{variant}" in str(line.note), element

    def test_an_undescribed_door_reports_the_estimated_door_not_the_rows_zero(self) -> None:
        """``IE.N.SFH.05`` states a door U-value of 0; the Building's estimate is what is reported."""
        system = translate(undescribed())

        line = system.report.line("home_inventory.already_performed_measures.external_doors.u_value_in_watt_per_m2_per_kelvin")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value > 0
        assert line.value == pytest.approx(realized_building(system).door_u_value_in_watt_per_m2_per_kelvin)
        assert "mean U_Actual_Door_1" in str(line.note)

    @pytest.mark.parametrize("key", ["windows", "external_doors"])
    def test_the_buildings_single_glazing_is_provenance_and_keeps_the_variants_u_value(self, key: str) -> None:
        """The translator's table of new openings applies to a plan only (§3.3.6): one pane on the building writes what two do."""
        single = translate(undescribed({f"already_performed_measures.{key}.glazing_panes": 1}))
        double = translate(undescribed({f"already_performed_measures.{key}.glazing_panes": 2}))

        assert config_of(single, Targets.BUILDING) == config_of(double, Targets.BUILDING)
        # The file's name is the request's hash, so it differs; nothing else does.
        assert single.yaml_text.split("\n", 2)[2] == double.yaml_text.split("\n", 2)[2]
        line = single.report.line(f"home_inventory.already_performed_measures.{key}.glazing_panes")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET

    def test_stated_u_values_override_the_variant_but_the_row_still_changes_the_house(self) -> None:
        """Every U-value stated: the config carries them whatever the variant, and the code and the air change."""
        unrenovated = translate(baseline())
        advanced = translate(baseline({"building_config.general.retrofit_status": "advanced_refurb"}))

        assert constructor_of(advanced, Targets.BUILDING)["building_code"].endswith(".003")  # type: ignore[index]
        for element in ELEMENTS:
            field = U_FIELDS[element]
            assert config_of(advanced, Targets.BUILDING)[field] == config_of(unrenovated, Targets.BUILDING)[field]
        line = advanced.report.line("home_inventory.building_config.general.retrofit_status")
        assert line is not None and line.status is ReportStatus.USED
        assert "variant 003" in str(line.note)
        assert "air infiltration 0.1 1/h" in str(line.note)
        assert "thermal-bridge surcharge 0.1 W/(m2K)" in str(line.note)
        before, after = realized_building(unrenovated), realized_building(advanced)
        assert after.facade_u_value_in_watt_per_m2_per_kelvin == before.facade_u_value_in_watt_per_m2_per_kelvin
        assert (
            after.heat_conductance_ventilation_in_watt_per_kelvin
            < before.heat_conductance_ventilation_in_watt_per_kelvin
        )

    def test_an_absent_status_is_reported_defaulted_with_the_rows_infiltration(self) -> None:
        """Absent: unrenovated, variant 001, and the row's two numbers named."""
        line = translate(baseline()).report.line("home_inventory.building_config.general.retrofit_status")

        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert line.value == "unrenovated"
        assert "variant 001" in str(line.note)
        assert "air infiltration 0.4 1/h" in str(line.note)
        assert "thermal-bridge surcharge 0.15 W/(m2K)" in str(line.note)

    def test_a_band_without_the_variant_falls_back_to_the_existing_state_approximated(self) -> None:
        """An Irish detached house of 2015 has no 002: 001, approximated, with the gap named."""
        system = translate(undescribed({"building_config.general.construction_year": 2015, "building_config.general.retrofit_status": "usual_refurb"}))

        code = constructor_of(system, Targets.BUILDING)["building_code"]  # type: ignore[index]
        assert code == "IE.N.SFH.10.Gen.ReEx.001.001"
        line = system.report.line("home_inventory.building_config.general.retrofit_status")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert "no variant 002 (usual_refurb)" in str(line.note)
        year = system.report.line("home_inventory.building_config.general.construction_year")
        assert year is not None and year.status is ReportStatus.USED

    def test_insulation_on_an_undescribed_facade_starts_from_the_variants_u_value(self) -> None:
        """§4.3's U_existing is the row's: 0.32 W/(m2K) for IE.N.SFH.05's variant 002, by hand.

        120 mm of EPS at 0.0355 W/mK: 1 / (1/0.32 + 0.12/0.0355) = 1 / (3.125 + 3.380282) = 0.153721.
        """
        document = undescribed({"building_config.general.retrofit_status": "usual_refurb"})
        document["package"]["measures"] = [
            measure for measure in ContractFiles.request_mockup()["package"]["measures"] if measure["id"] == "external_insulation"
        ]

        system = translate(document)

        facade = config_of(system, Targets.BUILDING)[U_FIELDS["facade"]]
        assert facade == pytest.approx(1 / (1 / 0.32 + 0.12 / 0.0355))
        assert facade == pytest.approx(0.153721, abs=1e-6)
        line = system.report.line("home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin")
        assert line is not None and line.status is ReportStatus.DEFAULTED
        assert "not in the request: TABULA IE.N.SFH.05.Gen.ReEx.001.002" in str(line.note)
        assert "fixes its transmission adjustment factor" in str(line.note)
        assert "the factor switches from the row's 1 to the fixed 1" in str(line.note)

    def test_a_defaulted_mixed_b_element_reports_the_weighted_factor(self) -> None:
        """DE.N.SFH.05's facade mixes b=1 and b=0; the report quotes the weighted 0.946893, not the max 1.

        The request surface accepts IE and NL only, so this drives the translator's element renderer
        with a German row directly to assert the weighted factor a mixed-b element carries.
        """
        block = SimpleNamespace(
            u_value_in_watt_per_m2_per_kelvin=None,
            area_in_m2=None,
            shape=None,
        )
        state = cast(
            _TranslationState,
            SimpleNamespace(
                house=SimpleNamespace(element=lambda name: block),
                applied=SimpleNamespace(element_note=lambda element: None),
                report=MappingReport(2, "IE"),
            ),
        )

        _element(state, ThermalElement.FACADE, ArchetypeEnvelope.of("DE.N.SFH.05.Gen.ReEx.001.002", 140))

        line = state.report.line(u_value_path("facade"))
        assert line is not None and line.status == ReportStatus.DEFAULTED
        assert "with the row's transmission adjustment factor 0.946893" in str(line.note)
        assert "transmission adjustment factor 1" not in str(line.note)

    def test_every_leaf_of_an_undescribed_house_is_accounted_for(self) -> None:
        """No U-value in, a line for every element out."""
        document = undescribed({"building_config.general.retrofit_status": "advanced_refurb"})

        system = translate(document)

        system.report.assert_complete(document)
        for element in ELEMENTS:
            assert system.report.has(u_value_path(element))


@pytest.mark.base
class TestTheReportAccountsForTheRequest:
    """Every leaf exactly once, every default with its value, every note from the list."""

    def test_the_report_covers_every_leaf_of_the_mockup(self) -> None:
        """The completeness check runs inside ``translate``; this is the claim written down."""
        document = copy.deepcopy(ContractFiles.request_mockup())

        system = translate(document)

        system.report.assert_complete(document)
        paths = {line.path for line in system.report.lines()}
        for leaf in MappingReport.request_leaves(document):
            assert any(leaf == path or leaf.startswith(f"{path}.") for path in paths), leaf

    def test_every_leaf_of_the_mockup_has_exactly_one_line(self) -> None:
        """A leaf is accounted for by one line, its own path or the one occurrence or block it lies in, never by two."""
        document = copy.deepcopy(ContractFiles.request_mockup())

        system = translate(document)

        paths = {line.path for line in system.report.lines()}
        for leaf in MappingReport.request_leaves(document):
            covering = [path for path in paths if leaf == path or leaf.startswith(f"{path}.") or leaf.startswith(f"{path}[")]
            assert len(covering) == 1, (leaf, covering)

    def test_the_mockups_leaves_are_spelled_as_the_request_spells_them(self) -> None:
        """Every request line is a v2 path; only the derived lines and the inputs the contract lacks keep v1's ``house.`` spelling."""
        system = translate(copy.deepcopy(ContractFiles.request_mockup()))

        roots = (InventoryPaths.SCHEMA_VERSION, InventoryPaths.CONTRACT, InventoryPaths.ROOT, InventoryPaths.APPLICANT, InventoryPaths.PACKAGE, "economic_context")
        derived = {
            "house.building.heating_reference_temperature_in_celsius",
            "house.heat_distribution.emitter_design_load_in_watt",
            "house.heating.design_day_supply_temperature_in_celsius",
            "house.heating.nominal_power_in_kw",
        }
        for line in system.report.lines():
            if line.path.startswith("house."):
                assert line.missing_from_contract or line.path in derived, line.path
            else:
                assert line.path.split(".")[0].split("[")[0] in roots, line.path

    def test_every_measure_appears_once_with_its_options(self) -> None:
        """Five measures in, five entries out, in package order."""
        document = copy.deepcopy(ContractFiles.request_mockup())

        system = translate(document)

        entries = system.report.to_json()["measures"]
        assert [entry["id"] for entry in entries] == [measure["id"] for measure in document["package"]["measures"]]

    def test_every_default_carries_the_value_it_applied(self) -> None:
        """A default without its value is a sentence nobody can check; an input the contract lacks may default to none."""
        system = translate(baseline())

        for line in system.report.lines():
            if line.status is ReportStatus.DEFAULTED and not line.missing_from_contract:
                assert line.value is not None, line.path

    @pytest.mark.parametrize("with_array_measure", [False, True], ids=["empty package", "the package installs an array"])
    def test_a_key_nobody_stated_is_defaulted_to_none_with_its_value(self, with_array_measure: bool) -> None:
        """A null occurrence key is ``defaulted`` with the value HiSim takes, also when the package installs the measure.

        The report refuses a ``defaulted`` line without a value (:meth:`MappingReport.field`), so the
        translation itself is the first check; the lines name the value they applied.
        """
        keys = ("air_conditioners", "battery_system", "ventilation_system", "solar_thermal_system", "photovoltaic_system",
                "hot_water_tank_and_pipe_insulation")
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["package"]["measures"] = [
            measure for measure in document["package"]["measures"] if with_array_measure and measure["id"] == "photovoltaic_system"
        ]
        for key in keys:
            document["home_inventory"]["already_performed_measures"][key] = None

        system = translate(document)

        for key in keys:
            line = system.report.line(InventoryPaths.occurrence(key))
            # `none`, or what none selects: the array pinned to 0 W, the plain meter for no battery.
            assert line is not None and line.status is ReportStatus.DEFAULTED and line.value is not None, (key, line)
        for line in system.report.lines():
            if line.status is ReportStatus.DEFAULTED and not line.missing_from_contract:
                assert line.value is not None, line.path

    def test_a_defaulted_line_without_a_value_is_refused_by_the_report(self) -> None:
        """The report itself holds the rule, so a stage that forgets the value fails its own build."""
        report = MappingReport(request_schema_version=2)

        with pytest.raises(ReportError, match="names no value"):
            report.defaulted("home_inventory.already_performed_measures.air_conditioners", None, "nobody has said")

    def test_a_not_implemented_line_carries_its_entry_note_and_nothing_else(self) -> None:
        """Only the list may produce that status, and the note is the list's, verbatim."""
        system = translate(baseline())

        line = system.report.line("home_inventory.occupancy_config.residents_count")
        assert line is not None
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.note == (
            "Every household is simulated as a working couple (CHR01) until the "
            "LoadProfileGenerator is in the image."
        )

    def test_the_report_names_the_twin_and_the_file(self) -> None:
        """A stored report has to say what it was a report of."""
        system = translate(baseline())

        body = system.report.to_json()
        assert body["base_file"] == system.base_file_name
        assert body["energy_system_file"] == system.file_name
        assert body["translator"]["request_schema_version"] == 2
        assert body["translator"]["contract"] == {"commit": ContractFiles.contract_commit(), **ContractFiles.contract_versions()}


@pytest.mark.base
class TestTheEconomicsOnlyLeaves:
    """The request leaves that feed the economic context and no simulation component."""

    def test_the_dated_boiler_is_reported_used_with_its_year(self) -> None:
        """The mockup dates its boiler, reported as an int (an integral float is refused since contract a2dc2f4)."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        expected = int(document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"])

        line = translate(document).report.line("home_inventory.already_performed_measures.heating_system.installation_year")

        assert line is not None
        assert line.status is ReportStatus.USED
        assert line.target == Translator.ECONOMICS_TARGET
        assert line.value == expected and isinstance(line.value, int)

    def test_every_leaf_of_an_applicant_block_is_reported_used(self) -> None:
        """The completeness check covers the block, so each of its leaves has a line of its own."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["applicant"] = {
            "role": "landlord",
            "receives_means_tested_benefit": True,
            "first_time_buyer": False,
            "managed_full_retrofit": True,
            "taxable_household_income_in_euro": 61000.0,
            "household_size": 4,
            "main_residence": True,
        }

        system = translate(document)

        assert {leaf for leaf in MappingReport.request_leaves(document) if leaf.startswith("applicant.")} == {
            f"applicant.{key}" for key in document["applicant"]
        }
        for key, value in document["applicant"].items():
            line = system.report.line(f"applicant.{key}")
            assert line is not None, key
            assert line.status is ReportStatus.USED
            assert line.target == Translator.ECONOMICS_TARGET
            assert line.value == value

    @pytest.mark.parametrize(
        "element, measure, has_area, status",
        [
            ("facade", True, True, ReportStatus.USED),
            # hisim-ryw1: the kept facade is a subject of its own, renewed from this year.
            ("facade", False, True, ReportStatus.USED),
            # The mockup states no roof area; the Building's own TABULA area gives it a row (#851).
            ("roof", False, True, ReportStatus.USED),
            # An element with no area anywhere has no register row, so its year dates nothing.
            ("roof", False, False, ReportStatus.APPROXIMATED),
        ],
    )
    def test_an_envelope_year_is_used_wherever_the_element_has_a_row(
        self, element: str, measure: bool, has_area: bool, status: ReportStatus, monkeypatch
    ) -> None:
        """hisim-glv7/ryw1: a year is used wherever the element has an area, and only there."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        document["home_inventory"]["building_config"]["envelope_details"].setdefault(element, {})["installation_year"] = 1995
        if not measure:
            document["package"]["measures"] = [m for m in document["package"]["measures"] if m["id"] != "external_insulation"]
        if not has_area:
            # The mockup states no roof area, so a Building roof area of zero leaves it none at all.
            assert "area_in_m2" not in document["home_inventory"]["building_config"]["envelope_details"][element]
            simulated = SimulatedEnvelope.information

            def without_the_area(envelope: SimulatedEnvelope) -> Any:
                information = copy.copy(simulated(envelope))
                setattr(information, SimulatedEnvelope.config_field(ThermalElement(element)), 0.0)
                return information

            monkeypatch.setattr(SimulatedEnvelope, "information", without_the_area)

        line = translate(document).report.line(InventoryPaths.element_field(ThermalElement(element), "installation_year"))

        assert line is not None
        assert line.status is status
        assert line.value == 1995

    def test_an_omitted_applicant_role_is_reported_defaulted(self) -> None:
        """hisim-p6uq: the mockup names no role, and the schema's default is a line, not silence."""
        system = translate(copy.deepcopy(ContractFiles.request_mockup()))

        line = system.report.line("applicant.role")

        assert line is not None
        assert line.status is ReportStatus.DEFAULTED
        assert line.value == "owner_occupier"
        assert all(
            system.report.line(f"applicant.{key}") is None
            for key in ("taxable_household_income_in_euro", "household_size", "receives_means_tested_benefit")
        )

    def test_an_envelope_measures_cost_block_is_used(self) -> None:
        """The mockup prices its facade layer: the band is read into the economic context."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        index = next(i for i, measure in enumerate(document["package"]["measures"]) if measure["id"] == "external_insulation")

        line = translate(document).report.line(f"package.measures[{index}].cost")

        assert line is not None
        assert line.status is ReportStatus.USED
        assert line.target == Translator.ECONOMICS_TARGET
        assert line.value == document["package"]["measures"][index]["cost"]

    def test_a_cost_block_on_a_heating_system_measure_is_not_implemented_yet(self) -> None:
        """The heat pump is priced from HiSim's cost database, and the report says the block is unread."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        heating = next(measure for measure in document["package"]["measures"] if measure["id"] == "heating_system")
        heating["cost"] = {"min_in_euro_per_m2": 80, "max_in_euro_per_m2": 120, "source": "materials.yaml measure_costs IE, a test / a band"}
        index = document["package"]["measures"].index(heating)

        line = translate(document).report.line(f"package.measures[{index}].cost")

        assert line is not None
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.note == (
            "HiSim prices this measure from its cost database; a request's cost block is used for "
            "envelope measures only so far."
        )


@pytest.mark.base
class TestDeterminism:
    """T-DET: the same request is the same bytes and the same file name."""

    def test_translating_twice_produces_identical_bytes(self) -> None:
        """Nothing in the file carries a clock, a hostname or an iteration order."""
        first = translate(baseline())
        second = translate(baseline())

        assert first.yaml_text == second.yaml_text
        assert first.file_name == second.file_name

    def test_key_order_changes_neither_the_bytes_nor_the_name(self) -> None:
        """The content hash is over the canonical body, so formatting cannot split one job in two."""
        import json

        document = baseline()
        reordered = json.loads(json.dumps(document, sort_keys=True))

        assert translate(document).yaml_text == translate(reordered).yaml_text

    def test_the_mockup_with_its_package_translates_to_the_same_bytes_and_report_twice(self) -> None:
        """The whole request, package included: the file and the mapping report are byte-identical, whatever the key order."""
        import json

        document = copy.deepcopy(ContractFiles.request_mockup())
        reordered = json.loads(json.dumps(document, sort_keys=True))
        first, second = translate(document), translate(reordered)

        assert first.yaml_text == second.yaml_text
        assert first.file_name == second.file_name
        assert json.dumps(first.report.to_json(), sort_keys=True) == json.dumps(second.report.to_json(), sort_keys=True)

    def test_the_file_is_named_after_what_it_contains(self) -> None:
        """``renovisor_<hash>.energy_system.yaml``, with the same hash inside as a name."""
        system = translate(baseline())

        assert system.file_name.startswith("renovisor_")
        assert system.file_name.endswith(".energy_system.yaml")
        assert system.model.name == system.file_name[: -len(".energy_system.yaml")]


@pytest.mark.base
class TestTheStoreys:
    """renovisorissues #76 point 4: the storeys are not used, and the report says so in words (hisim-9b0m)."""

    def test_the_stated_storeys_are_not_implemented_with_the_lists_note(self) -> None:
        """number_of_storeys is not_implemented_yet, and the note says the archetype's shape is kept."""
        system = translate(baseline({"building_config.general.number_of_storeys": 1}))

        storeys = system.report.line("home_inventory.building_config.general.number_of_storeys")
        assert storeys is not None and storeys.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "keeps the shape of its TABULA archetype" in (storeys.note or "")
        assert "two houses that differ only in their storeys are simulated alike" in (storeys.note or "")

    def test_the_typology_is_used_verbatim(self) -> None:
        """The inventory states the TABULA typology itself, so its line is used and the code is of that typology."""
        system = translate(baseline({"building_config.general.tabula_building_type": "TH"}))

        line = system.report.line("home_inventory.building_config.general.tabula_building_type")
        assert line is not None and line.status is ReportStatus.USED
        assert str(line.value).startswith("IE.N.TH.")

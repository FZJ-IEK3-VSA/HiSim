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
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Tuple

import pytest

from hisim.components.generic_boiler import BoilerType, GenericBoilerConfig
from hisim.energy_system.loader import load_energy_system
from hisim.loadtypes import ComponentType
from hisim.renovisor.apply import MeasureRegistry, SelectsNothing, apply
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.constants import BuildingDefaults, DesignTemperatures, RoofDefaults, StorageDefaults
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.layers import SimulatedEnvelope
from hisim.renovisor.report import MappingReport
from hisim.renovisor.request import Request, RequestError, SemanticChecks

from hisim.renovisor.translate import BaseFiles, Targets, TranslatedSystem, Translator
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

    def test_a_stated_room_set_point_reaches_the_building(self) -> None:
        """It propagates to the heat distribution controller as a fact, which is why it is written."""
        system = translate(baseline({"already_performed_measures.temperature_setpoints.heating_setpoint_in_celsius": 23}))

        assert config_of(system, Targets.BUILDING)[Targets.SET_HEATING_TEMPERATURE] == 23

    def test_a_kept_heat_pumps_rated_scop_reaches_hplib(self) -> None:
        """hisim-component-physics-4g9.15: both ratings land on the hplib config, which calibrates its fit to them."""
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
        """The SCOP rated the old unit; the heating_system measure's new pump keeps hplib's fit."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "scop_en14825_w55": 3.4}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component).get(Targets.STANDARDIZED_SCOP_W55) is None
        line = system.report.line("home_inventory.already_performed_measures.heating_system.scop_en14825_w55")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and "the new heat pump keeps hplib's generic fit" in line.note

    def test_a_heat_pump_replaced_by_a_boiler_leaves_no_fit_to_keep(self) -> None:
        """The removed rating's note says the new generator is not a heat pump, not that it keeps a fit."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "scop_en14825_w35": 4.6}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating"}}]
        system = translate(document)

        line = system.report.line("home_inventory.already_performed_measures.heating_system.scop_en14825_w35")
        assert line is not None and line.status is ReportStatus.APPROXIMATED
        assert line.note is not None and "condensing_gas_heating is not a heat pump" in line.note
        assert "keeps hplib's generic fit" not in line.note

    @pytest.mark.parametrize(
        "generator, note",
        [("ground_source_heat_pump", "no brine/water machine yet (hisim-ztt7)"), ("hybrid_heat_pump", "no hybrid")],
    )
    def test_a_ground_source_or_hybrid_rating_calibrates_the_air_machine(self, generator: str, note: str) -> None:
        """The twin's hplib machine is air/water: the rating is written, and reported approximated."""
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
            assert line.note is not None and "calibrates hplib's air/water model" in line.note and note in line.note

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

    def test_a_share_of_the_roof_leaves_the_power_to_hisim(self) -> None:
        """The array then moves with the roof, which is what the share is for."""
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"size_in_percent_of_roof_area": 60}}))

        config = config_of(system, Targets.PV)
        assert config[Targets.SHARE_OF_ROOF] == pytest.approx(0.6)
        assert Targets.POWER_IN_WATT not in config

    def test_the_array_is_oriented_from_the_roof_when_the_request_says_nothing(self) -> None:
        """A pitched roof is 30 degrees and due south, both reported as defaults."""
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"size_in_percent_of_roof_area": 60}}))

        config = config_of(system, Targets.PV)
        assert config[Targets.AZIMUTH] == RoofDefaults.AZIMUTH
        assert config[Targets.TILT] == RoofDefaults.TILT_BY_ROOF_SHAPE["pitched"]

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

    def test_a_pv_measure_sizes_the_array_by_its_roof_share_and_keeps_the_orientation(self) -> None:
        """The measure's roof share sizes the new array, and the building's array keeps its azimuth and tilt."""
        document = baseline(
            {"already_performed_measures.photovoltaic_system": {"arrays": [{"power_in_watt": 3000, "azimuth_in_degree": 170, "tilt_in_degree": 35}]}}
        )
        document["package"]["measures"] = [{"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 60}}]
        system = translate(document)

        config = config_of(system, Targets.PV)
        assert config[Targets.SHARE_OF_ROOF] == pytest.approx(0.6)
        assert (config[Targets.AZIMUTH], config[Targets.TILT]) == (170, 35)
        share = system.report.to_json()["measures"][0]["options"][0]
        assert (share["name"], share["status"]) == ("size_in_percent_of_roof_area", ReportStatus.USED.value)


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

    def test_a_heat_pumps_w55_output_is_hplibs_rated_output(self) -> None:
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
        """The heat pump is rated at 52 °C or more, nearer 55 than 35: W55 is written and the W35 line says why it is not."""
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
        assert line.note.startswith("not written: hplib is rated with one output, the 55 °C rating")

    def test_a_w35_output_alone_is_written(self) -> None:
        """A low-temperature unit declares W35 only, which is then hplib's rated output."""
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
        """false sets the rod to 0 W; true keeps the twin's rod, which its sizing law sizes."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump", "electric_backup_heater": backup}}))
        component = BaseFiles.generator_component(system.base_file_name)

        assert config_of(system, component).get(Targets.HEATING_ROD_POWER) == rod
        assert self.line(system, "electric_backup_heater").status is ReportStatus.USED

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
        assert line.status is ReportStatus.APPROXIMATED and "takes the rating the measure states" in line.note

    def test_a_replaced_generators_output_does_not_reach_the_new_one(self) -> None:
        """A planned generator stating no output is sized from the load; the building's output line says so."""
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "condensing_gas_heating", "power_in_watt": 24000}})
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}]
        system = translate(document)
        component = BaseFiles.generator_component(system.base_file_name)

        assert "set_thermal_output_power_in_watt" not in config_of(system, component)
        line = self.line(system, "power_in_watt")
        assert line.status is ReportStatus.APPROXIMATED and "replaced the generator this value described" in line.note

    def test_a_planned_heat_pumps_power_in_watt_is_listed_on_its_measure_line(self) -> None:
        """The plan's option has no target on a heat pump: the measure line carries the list's sentence."""
        document = baseline()
        document["package"]["measures"] = [{"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "power_in_watt": 9000}}]
        system = translate(document)

        row = next(row for row in system.report.measures()[0]["options"] if row["name"] == "power_in_watt")
        assert row["status"] == "not_implemented_yet" and "Not read for a heat pump" in row["note"]

    def test_a_stated_null_is_the_twins_own_value(self) -> None:
        """A null option is not stated (rule 3): the line is defaulted and nothing is written."""
        system = translate(baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump"}}))
        document = baseline({"already_performed_measures.heating_system": {"type_of_system": "air_source_heat_pump"}})
        document["home_inventory"]["already_performed_measures"]["heating_system"]["power_w55_in_watt"] = None
        stated_null = translate(document)

        assert self.line(stated_null, "power_w55_in_watt").status is ReportStatus.DEFAULTED
        assert [(edit.location, edit.value) for edit in stated_null.edits if edit.location != "name"] == [
            (edit.location, edit.value) for edit in system.edits if edit.location != "name"
        ], "the same edits but the name, which hashes the request"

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

    def test_the_buildings_collector_area_and_orientation_reach_the_collector(self) -> None:
        """The three values pin SolarThermalSystem and are reported used, each at its own path."""
        stated = {"collector_area_in_m2": 6, "azimuth_in_degree": 135, "tilt_in_degree": 45}
        system = translate(
            baseline(
                {
                    "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                    "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only", **stated},
                }
            )
        )

        config = config_of(system, Targets.SOLAR_THERMAL)
        assert (config[Targets.COLLECTOR_AREA], config[Targets.AZIMUTH], config[Targets.TILT]) == (6, 135, 45)
        for name, value in stated.items():
            line = system.report.line(f"home_inventory.already_performed_measures.solar_thermal_system.{name}")
            assert line is not None and (line.status, line.value) == (ReportStatus.USED, value), name

    def test_a_planned_collector_states_its_own_area_and_the_buildings_is_approximated(self) -> None:
        """The measure's area sizes the new collector; the building's orientation, which it leaves out, still stands."""
        document = baseline(
            {
                "already_performed_measures.heating_system.type_of_system": "condensing_gas_heating",
                # No supplies: the building's is not reported once a plan writes the collector (hisim-planned-collector-beside-stated-supplies-c566).
                "already_performed_measures.solar_thermal_system": {"collector_area_in_m2": 4, "azimuth_in_degree": 200},
            }
        )
        document["package"]["measures"] = [{"id": "solar_thermal_system", "options": {"supplies": "dhw_only", "collector_area_in_m2": 8}}]
        system = translate(document)

        config = config_of(system, Targets.SOLAR_THERMAL)
        assert (config[Targets.COLLECTOR_AREA], config[Targets.AZIMUTH]) == (8, 200)
        prefix = "home_inventory.already_performed_measures.solar_thermal_system"
        area = system.report.line(f"{prefix}.collector_area_in_m2")
        assert area is not None and area.status is ReportStatus.APPROXIMATED
        azimuth = system.report.line(f"{prefix}.azimuth_in_degree")
        assert azimuth is not None and azimuth.status is ReportStatus.USED

    def test_a_collector_stating_south_at_the_roofs_tilt_writes_what_one_stating_neither_writes(self) -> None:
        """The translator's own orientation is due south at the roof's tilt, so stating it changes nothing in the file."""
        heating = {"already_performed_measures.heating_system.type_of_system": "condensing_gas_heating"}
        orientation = {"azimuth_in_degree": RoofDefaults.AZIMUTH, "tilt_in_degree": RoofDefaults.TILT_BY_ROOF_SHAPE["pitched"]}
        stated = translate(baseline({**heating, "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only", **orientation}}))
        unstated = translate(baseline({**heating, "already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"}}))

        assert stated.yaml_text.split("\n", 2)[2] == unstated.yaml_text.split("\n", 2)[2]

    def test_one_array_record_is_the_array_simulated(self) -> None:
        """A single record's power, azimuth and tilt pin the array and are reported used, each at its own path."""
        record = {"power_in_watt": 3000, "azimuth_in_degree": 170, "tilt_in_degree": 35}
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"arrays": [record]}}))

        config = config_of(system, Targets.PV)
        assert (config[Targets.POWER_IN_WATT], config[Targets.AZIMUTH], config[Targets.TILT]) == (3000, 170, 35)
        for name, value in record.items():
            line = system.report.line(f"{self.ARRAY}.arrays[0].{name}")
            assert line is not None and (line.status, line.value) == (ReportStatus.USED, value), name

    def test_several_array_records_are_one_array_of_their_summed_power_oriented_as_the_largest(self) -> None:
        """Until a twin carries one PVSystem per array: every power is approximated, and every orientation but the largest's."""
        records = [
            {"power_in_watt": 1000, "azimuth_in_degree": 260, "tilt_in_degree": 20},
            {"power_in_watt": 3000, "azimuth_in_degree": 170, "tilt_in_degree": 35},
        ]
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"arrays": records}}))

        config = config_of(system, Targets.PV)
        assert (config[Targets.POWER_IN_WATT], config[Targets.AZIMUTH], config[Targets.TILT]) == (4000, 170, 35)
        statuses = {
            (index, name): system.report.line(f"{self.ARRAY}.arrays[{index}].{name}").status  # type: ignore[union-attr]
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
        note = system.report.line(f"{self.ARRAY}.arrays[0].power_in_watt").note  # type: ignore[union-attr]
        assert note is not None and "2 arrays are simulated as one of their summed power, 4000 W" in note

    def test_the_oldest_array_record_dates_the_array(self) -> None:
        """Each record states its year, and every year is a used line of the economics stage."""
        records = [{"power_in_watt": 3000, "installation_year": 2018}, {"power_in_watt": 1000, "installation_year": 2012}]
        system = translate(baseline({"already_performed_measures.photovoltaic_system": {"arrays": records}}))

        array = system.economic_context.existing_assets.find(ComponentType.PV)  # type: ignore[union-attr]
        assert array is not None and array.installation_year == 2012
        for index, record in enumerate(records):
            line = system.report.line(f"{self.ARRAY}.arrays[{index}].installation_year")
            assert line is not None and (line.status, line.value) == (ReportStatus.USED, record["installation_year"])
            assert line.target == Translator.ECONOMICS_TARGET

    def test_a_house_array_with_power_and_share_is_sized_by_the_power(self) -> None:
        """Both may be given; the power sizes the array and the share is recorded, as for the measure."""
        system = translate(
            baseline({"already_performed_measures.photovoltaic_system": {"arrays": [{"power_in_watt": 4200}], "size_in_percent_of_roof_area": 60}})
        )

        config = config_of(system, Targets.PV)
        assert config[Targets.POWER_IN_WATT] == 4200
        assert config[Targets.SHARE_OF_ROOF] == pytest.approx(0.6)
        share = system.report.line(f"{self.ARRAY}.size_in_percent_of_roof_area")
        assert share is not None and "the arrays' power sizes the array" in (share.note or "")
        power = system.report.line(f"{self.ARRAY}.arrays[0].power_in_watt")
        assert power is not None and power.status is ReportStatus.USED

    def test_a_house_arrays_shading_loss_is_not_implemented_at_its_path(self) -> None:
        """The array model has no shading loss; the record's leaf carries the list's sentence."""
        system = translate(
            baseline({"already_performed_measures.photovoltaic_system": {"arrays": [{"power_in_watt": 3000, "shading_losses_in_percent": 5}]}})
        )

        line = system.report.line(f"{self.ARRAY}.arrays[0].shading_losses_in_percent")
        assert line is not None and line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "unshaded" in (line.note or "")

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
                "photovoltaic_system", {"arrays": [{"power_in_watt": 3000}]},
                {"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 50}}, ("arrays[0].power_in_watt",),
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

    def test_the_orientation_a_pv_measure_keeps_is_reported_used(self) -> None:
        """The measure states no orientation and the new array keeps the building's: its lines say used, as v1's did."""
        document = baseline(
            {"already_performed_measures.photovoltaic_system": {"arrays": [{"power_in_watt": 3000, "azimuth_in_degree": 170, "tilt_in_degree": 35}]}}
        )
        document["package"]["measures"] = [{"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 50}}]
        system = translate(document)

        assert (config_of(system, Targets.PV)[Targets.AZIMUTH], config_of(system, Targets.PV)[Targets.TILT]) == (170, 35)
        for name in ("azimuth_in_degree", "tilt_in_degree"):
            line = system.report.line(f"{self.ARRAY}.arrays[0].{name}")
            assert line is not None and line.status is ReportStatus.USED, name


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

    @pytest.mark.parametrize("stated", [None, 2008.0])
    def test_the_dated_boiler_is_reported_used_with_its_year(self, stated: Optional[float]) -> None:
        """The mockup dates its boiler; an integral float is the same year, reported as an int."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        if stated is not None:
            document["home_inventory"]["already_performed_measures"]["heating_system"]["installation_year"] = stated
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
